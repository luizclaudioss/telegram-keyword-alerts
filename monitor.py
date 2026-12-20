"""Monitor de palavras-chave no Telegram com notificações nativas no macOS."""

from __future__ import annotations

import argparse
import asyncio
import html
import json
import logging
import math
import os
import re
import shutil
import signal
import smtplib
import ssl
import subprocess
import sys
import time
import unicodedata
from collections.abc import Awaitable, Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime
from email.message import EmailMessage
from getpass import getpass
from pathlib import Path
from typing import Any, cast
from urllib.parse import quote, urlencode, urlsplit

from dotenv import load_dotenv
from telethon import TelegramClient, events
from telethon.tl.types import Channel, Chat, User

BASE_DIR = Path(__file__).resolve().parent
DEFAULT_CONFIG_PATH = BASE_DIR / "config.json"
DEFAULT_ENV_PATH = BASE_DIR / ".env"
DEFAULT_SESSION_PATH = BASE_DIR / "telegram_alerts"
LOGS_DIR = BASE_DIR / "logs"
ALERTS_LOG_PATH = LOGS_DIR / "alerts.log"

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger("telegram_alerts")

_ALLOWED_SMTP_SECURITY = {"starttls", "ssl", "none"}
_ALLOWED_LINK_SCHEMES = {"https", "http", "tg"}
_warned_missing_notifier: bool = False


@dataclass(frozen=True)
class TelegramLinks:
    """Links direto (tg://) e web (https://t.me/...) para uma mensagem no Telegram."""

    deep_link: str | None = None
    web_link: str | None = None


@dataclass
class EmailConfig:
    """Configuração de notificações por e-mail via SMTP."""

    enabled: bool = False
    smtp_host: str = ""
    smtp_port: int | None = None
    security: str | None = None
    username: str = ""
    password_env: str = "SMTP_PASSWORD"
    from_email: str = ""
    to_emails: list[str] = field(default_factory=list)
    subject_prefix: str = "[Telegram Alerta]"
    timeout_seconds: float = 15.0

    @classmethod
    def from_dict(cls, data: Any) -> "EmailConfig":
        """Constrói e valida uma instância de EmailConfig a partir de um dicionário."""
        if data is None:
            return cls()
        if not isinstance(data, dict):
            raise ValueError("Campo 'email' deve ser um objeto JSON.")

        def _optional_str(key: str, default: str = "") -> str:
            raw = data.get(key)
            if raw is None:
                return default
            if isinstance(raw, (bool, dict, list)):
                raise ValueError(f"Campo 'email.{key}' deve ser uma string.")
            return str(raw).strip()

        enabled_raw = data.get("enabled", False)
        if enabled_raw is None:
            enabled = False
        elif isinstance(enabled_raw, bool):
            enabled = enabled_raw
        else:
            raise ValueError("Campo 'email.enabled' deve ser booleano.")

        smtp_port_raw = data.get("smtp_port")
        smtp_port: int | None
        if smtp_port_raw is None or (isinstance(smtp_port_raw, str) and not smtp_port_raw.strip()):
            smtp_port = None
        else:
            if isinstance(smtp_port_raw, bool) or isinstance(smtp_port_raw, float):
                raise ValueError("Campo 'email.smtp_port' deve ser um inteiro entre 1 e 65535.")
            if isinstance(smtp_port_raw, int):
                smtp_port = smtp_port_raw
            elif isinstance(smtp_port_raw, str):
                try:
                    smtp_port = int(smtp_port_raw.strip())
                except ValueError as exc:
                    raise ValueError(
                        "Campo 'email.smtp_port' deve ser um inteiro entre 1 e 65535."
                    ) from exc
            else:
                raise ValueError("Campo 'email.smtp_port' deve ser um inteiro entre 1 e 65535.")
            if not (1 <= smtp_port <= 65535):
                raise ValueError("Campo 'email.smtp_port' deve estar entre 1 e 65535.")

        security_raw = data.get("security")
        security: str | None
        if security_raw is None or (isinstance(security_raw, str) and not security_raw.strip()):
            security = None
        elif isinstance(security_raw, str):
            security = security_raw.strip().lower()
            if security not in _ALLOWED_SMTP_SECURITY:
                raise ValueError(
                    "Campo 'email.security' deve ser 'starttls', 'ssl' ou 'none'."
                )
        else:
            raise ValueError("Campo 'email.security' deve ser 'starttls', 'ssl' ou 'none'.")

        to_raw = data.get("to_emails")
        to_emails: list[str]
        if to_raw is None:
            to_emails = []
        elif isinstance(to_raw, str):
            to_emails = [item.strip() for item in to_raw.split(",") if item.strip()]
        elif isinstance(to_raw, list):
            to_emails = []
            for item in to_raw:
                if isinstance(item, (bool, dict, list)) or item is None:
                    raise ValueError("Campo 'email.to_emails' deve conter apenas strings.")
                cleaned = str(item).strip()
                if cleaned:
                    to_emails.append(cleaned)
        else:
            raise ValueError(
                "Campo 'email.to_emails' deve ser uma lista de e-mails ou string separada por vírgula."
            )

        timeout_raw = data.get("timeout_seconds")
        if timeout_raw is None:
            timeout_seconds = 15.0
        else:
            if isinstance(timeout_raw, bool):
                raise ValueError("Campo 'email.timeout_seconds' deve ser um número positivo finito.")
            try:
                timeout_seconds = float(timeout_raw)
            except (TypeError, ValueError) as exc:
                raise ValueError(
                    "Campo 'email.timeout_seconds' deve ser um número positivo finito."
                ) from exc
            if not math.isfinite(timeout_seconds) or timeout_seconds <= 0:
                raise ValueError(
                    "Campo 'email.timeout_seconds' deve ser um número positivo finito."
                )

        password_env = _optional_str("password_env", "SMTP_PASSWORD") or "SMTP_PASSWORD"
        subject_prefix_raw = data.get("subject_prefix")
        if subject_prefix_raw is None:
            subject_prefix = "[Telegram Alerta]"
        elif isinstance(subject_prefix_raw, (bool, dict, list)):
            raise ValueError("Campo 'email.subject_prefix' deve ser uma string.")
        else:
            subject_prefix = str(subject_prefix_raw).strip()

        return cls(
            enabled=enabled,
            smtp_host=_optional_str("smtp_host"),
            smtp_port=smtp_port,
            security=security,
            username=_optional_str("username"),
            password_env=password_env,
            from_email=_optional_str("from_email"),
            to_emails=to_emails,
            subject_prefix=subject_prefix,
            timeout_seconds=timeout_seconds,
        )


@dataclass(frozen=True)
class ResolvedEmailSettings:
    """Configuração SMTP efetiva após mesclar config.json e variáveis de ambiente."""

    smtp_host: str
    smtp_port: int
    security: str
    username: str
    password: str
    from_email: str
    to_emails: list[str]
    subject_prefix: str
    timeout_seconds: float


@dataclass
class MonitorConfig:
    """Configuração carregada do config.json."""

    keywords: list[str] = field(default_factory=list)
    regex_keywords: list[str] = field(default_factory=list)
    case_sensitive: bool = False
    ignore_accents: bool = True
    whole_word: bool = False
    include_public_groups: bool = True
    include_public_channels: bool = False
    include_private_groups: bool = False
    include_private_channels: bool = False
    ignore_own_messages: bool = True
    allowed_chats: list[str] = field(default_factory=list)
    ignored_chats: list[str] = field(default_factory=list)
    sound: str = "Glass"
    cooldown_seconds: float = 0.0
    email: EmailConfig = field(default_factory=EmailConfig)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "MonitorConfig":
        """Constrói e valida uma instância de MonitorConfig a partir de um dicionário."""
        if not isinstance(data, dict):
            raise ValueError("config.json deve conter um objeto JSON na raiz.")

        def _str_list(key: str) -> list[str]:
            raw = data.get(key, [])
            if raw is None:
                return []
            if not isinstance(raw, list):
                raise ValueError(f"Campo '{key}' deve ser uma lista.")
            return [str(item) for item in raw]

        cooldown_raw = data.get("cooldown_seconds", 0)
        if isinstance(cooldown_raw, bool):
            raise ValueError("Campo 'cooldown_seconds' deve ser numérico.")
        try:
            cooldown = max(0.0, float(cooldown_raw))
        except (TypeError, ValueError) as exc:
            raise ValueError("Campo 'cooldown_seconds' deve ser numérico.") from exc
        if not math.isfinite(cooldown):
            raise ValueError("Campo 'cooldown_seconds' deve ser numérico.")

        sound_raw = data.get("sound", "Glass")
        sound = "" if sound_raw is None else str(sound_raw).strip()

        email_cfg = EmailConfig.from_dict(data.get("email"))

        return cls(
            keywords=_str_list("keywords"),
            regex_keywords=_str_list("regex_keywords"),
            case_sensitive=bool(data.get("case_sensitive", False)),
            ignore_accents=bool(data.get("ignore_accents", True)),
            whole_word=bool(data.get("whole_word", False)),
            include_public_groups=bool(data.get("include_public_groups", True)),
            include_public_channels=bool(data.get("include_public_channels", False)),
            include_private_groups=bool(data.get("include_private_groups", False)),
            include_private_channels=bool(data.get("include_private_channels", False)),
            ignore_own_messages=bool(data.get("ignore_own_messages", True)),
            allowed_chats=_str_list("allowed_chats"),
            ignored_chats=_str_list("ignored_chats"),
            sound=sound,
            cooldown_seconds=cooldown,
            email=email_cfg,
        )


def load_config(config_path: Path = DEFAULT_CONFIG_PATH) -> MonitorConfig:
    """Lê e valida o arquivo de configuração JSON."""
    with config_path.open("r", encoding="utf-8") as fp:
        raw = json.load(fp)
    return MonitorConfig.from_dict(raw)


class ConfigReloader:
    """Recarrega config.json automaticamente quando modificado no disco."""

    def __init__(self, config_path: Path = DEFAULT_CONFIG_PATH) -> None:
        self.config_path = config_path
        self._config: MonitorConfig | None = None
        self._mtime_ns: int | None = None

    def get(self) -> MonitorConfig:
        """Retorna a configuração atual, recarregando se o arquivo mudou."""
        try:
            stat = self.config_path.stat()
        except OSError as exc:
            if self._config is not None:
                logger.warning(
                    "Não foi possível acessar %s (%s); mantendo última configuração válida.",
                    self.config_path,
                    exc,
                )
                return self._config
            raise

        if self._config is not None and self._mtime_ns == stat.st_mtime_ns:
            return self._config

        try:
            loaded = load_config(self.config_path)
        except (OSError, json.JSONDecodeError, ValueError) as exc:
            if self._config is not None:
                logger.warning(
                    "Erro ao recarregar %s (%s); mantendo última configuração válida.",
                    self.config_path,
                    exc,
                )
                return self._config
            raise

        was_loaded = self._config is not None
        self._config = loaded
        self._mtime_ns = stat.st_mtime_ns
        if was_loaded:
            logger.info(
                "Configuração recarregada (%d palavra(s)-chave, %d regex).",
                len(loaded.keywords),
                len(loaded.regex_keywords),
            )
        return loaded


def normalize_text(text: str, *, case_sensitive: bool, ignore_accents: bool) -> str:
    """Normaliza texto removendo acentos e/ou diferenciando maiúsculas conforme configuração."""
    result = text
    if ignore_accents:
        decomposed = unicodedata.normalize("NFD", result)
        result = "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn")
    if not case_sensitive:
        result = result.casefold()
    return result


def find_matched_keywords(text: str, config: MonitorConfig) -> list[str]:
    """Retorna as palavras-chave e padrões regex encontrados no texto."""
    if not text:
        return []

    matches: list[str] = []
    seen: set[str] = set()

    norm_text = normalize_text(
        text,
        case_sensitive=config.case_sensitive,
        ignore_accents=config.ignore_accents,
    )

    for raw_kw in config.keywords:
        kw = raw_kw.strip()
        if not kw:
            continue
        norm_kw = normalize_text(
            kw,
            case_sensitive=config.case_sensitive,
            ignore_accents=config.ignore_accents,
        )
        if not norm_kw:
            continue

        if config.whole_word:
            pattern = rf"(?<!\w){re.escape(norm_kw)}(?!\w)"
            matched = re.search(pattern, norm_text) is not None
        else:
            matched = norm_kw in norm_text

        if matched and raw_kw not in seen:
            matches.append(raw_kw)
            seen.add(raw_kw)

    regex_target = (
        normalize_text(text, case_sensitive=True, ignore_accents=config.ignore_accents)
        if config.ignore_accents
        else text
    )
    flags = 0 if config.case_sensitive else re.IGNORECASE

    for raw_pattern in config.regex_keywords:
        pattern = raw_pattern.strip()
        if not pattern:
            continue
        try:
            compiled = re.compile(pattern, flags)
        except re.error as exc:
            logger.warning("Regex inválido ignorado (%r): %s", raw_pattern, exc)
            continue

        if compiled.search(regex_target) is not None and raw_pattern not in seen:
            matches.append(raw_pattern)
            seen.add(raw_pattern)

    return matches


def get_public_username(chat: Any) -> str | None:
    """Obtém o username público principal de um grupo/canal, se houver."""
    username = getattr(chat, "username", None)
    if username:
        return str(username)

    usernames = getattr(chat, "usernames", None)
    if usernames:
        for entry in usernames:
            if getattr(entry, "active", True):
                candidate = getattr(entry, "username", None)
                if candidate:
                    return str(candidate)
    return None


def _chat_identifiers(chat: Any, public_username: str | None) -> set[str]:
    """Gera identificadores normalizados de um chat para filtros allowed/ignored."""
    identifiers: set[str] = set()
    chat_id = getattr(chat, "id", None)
    if chat_id is not None:
        identifiers.add(str(chat_id).casefold())
        identifiers.add(f"-100{chat_id}".casefold())

    title = getattr(chat, "title", None)
    if title:
        identifiers.add(str(title).strip().casefold())

    if public_username:
        uname = public_username.lstrip("@").casefold()
        identifiers.add(uname)
        identifiers.add(f"@{uname}")

    return identifiers


def should_monitor_chat(chat: Any, config: MonitorConfig) -> bool:
    """Decide se mensagens de um chat devem ser monitoradas."""
    if chat is None or isinstance(chat, User):
        return False

    public_username = get_public_username(chat)

    if isinstance(chat, Channel):
        megagroup = bool(getattr(chat, "megagroup", False))
        broadcast = bool(getattr(chat, "broadcast", False))
        if megagroup:
            type_allowed = (
                bool(public_username) and config.include_public_groups
            ) or (not public_username and config.include_private_groups)
        elif broadcast:
            type_allowed = (
                bool(public_username) and config.include_public_channels
            ) or (not public_username and config.include_private_channels)
        else:
            type_allowed = False
    elif isinstance(chat, Chat):
        type_allowed = config.include_private_groups
    else:
        return False

    if not type_allowed:
        return False

    identifiers = _chat_identifiers(chat, public_username)

    for ignored in config.ignored_chats:
        norm = ignored.strip().casefold()
        if norm and norm in identifiers:
            return False

    if config.allowed_chats:
        allowed_norms = {item.strip().casefold() for item in config.allowed_chats if item.strip()}
        if allowed_norms and not (identifiers & allowed_norms):
            return False

    return True


def sanitize_notification_text(text: str, max_length: int = 180) -> str:
    """Compacta espaços/quebras de linha e limita o tamanho do texto da notificação."""
    collapsed = " ".join(text.split()).strip()
    if len(collapsed) <= max_length:
        return collapsed
    return collapsed[: max_length - 1].rstrip() + "…"


def build_telegram_links(chat: Any, message_id: int | None) -> TelegramLinks:
    """Gera links diretos (tg://) e web (https://t.me/...) para mensagens em canais/supergrupos."""
    msg_id = (
        message_id
        if isinstance(message_id, int) and not isinstance(message_id, bool) and message_id > 0
        else None
    )

    if not isinstance(chat, Channel):
        return TelegramLinks(deep_link=None, web_link=None)

    raw_username = get_public_username(chat)
    username = raw_username.strip().lstrip("@").strip() if raw_username else ""

    if username:
        if msg_id is not None:
            deep_link = f"tg://resolve?{urlencode({'domain': username, 'post': msg_id})}"
            web_link = f"https://t.me/{quote(username, safe='')}/{msg_id}"
        else:
            deep_link = f"tg://resolve?{urlencode({'domain': username})}"
            web_link = f"https://t.me/{quote(username, safe='')}"
        return TelegramLinks(deep_link=deep_link, web_link=web_link)

    chat_id = getattr(chat, "id", None)
    if (
        isinstance(chat_id, int)
        and not isinstance(chat_id, bool)
        and chat_id > 0
        and msg_id is not None
    ):
        deep_link = f"tg://privatepost?{urlencode({'channel': chat_id, 'post': msg_id})}"
        web_link = f"https://t.me/c/{chat_id}/{msg_id}"
        return TelegramLinks(deep_link=deep_link, web_link=web_link)

    return TelegramLinks(deep_link=None, web_link=None)


def find_terminal_notifier() -> str | None:
    """Localiza o binário terminal-notifier no PATH ou em caminhos padrão do Homebrew."""
    which_path = shutil.which("terminal-notifier")
    if which_path:
        return which_path

    for candidate in ("/opt/homebrew/bin/terminal-notifier", "/usr/local/bin/terminal-notifier"):
        if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    return None


def _guard_terminal_notifier_arg(value: str) -> str:
    """Evita que argumentos iniciados com '-' sejam interpretados como flags pelo NSUserDefaults."""
    return f"\u200b{value}" if value.startswith("-") else value


def _send_osascript_notification(
    safe_title: str,
    safe_subtitle: str,
    safe_message: str,
    sound: str,
) -> None:
    """Envia uma notificação nativa no macOS via /usr/bin/osascript."""
    args = [safe_title, safe_subtitle, safe_message]
    if sound:
        script = (
            "on run argv\n"
            "  display notification (item 3 of argv) "
            "with title (item 1 of argv) "
            "subtitle (item 2 of argv) "
            "sound name (item 4 of argv)\n"
            "end run"
        )
        args.append(sound)
    else:
        script = (
            "on run argv\n"
            "  display notification (item 3 of argv) "
            "with title (item 1 of argv) "
            "subtitle (item 2 of argv)\n"
            "end run"
        )

    try:
        result = subprocess.run(
            ["/usr/bin/osascript", "-e", script, "--", *args],
            check=False,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=10,
        )
        if result.returncode != 0:
            logger.warning(
                "Falha ao exibir notificação macOS (código %s): %s",
                result.returncode,
                result.stderr.strip(),
            )
    except (OSError, subprocess.SubprocessError) as exc:
        logger.warning("Erro ao executar osascript: %s", exc)


def send_macos_notification(
    title: str,
    subtitle: str,
    message: str,
    sound: str = "Glass",
    open_url: str | None = None,
) -> None:
    """Envia notificação nativa no macOS (terminal-notifier clicável com fallback para osascript)."""
    global _warned_missing_notifier

    if sys.platform != "darwin":
        logger.debug("Notificação macOS ignorada fora do macOS (plataforma=%s).", sys.platform)
        return

    safe_title = sanitize_notification_text(title, max_length=100)
    safe_subtitle = sanitize_notification_text(subtitle, max_length=120)
    safe_message = sanitize_notification_text(message, max_length=180)

    notifier = find_terminal_notifier()
    if notifier is not None:
        tn_message = safe_message or safe_subtitle or "(sem texto)"
        clean_sound = sound.strip() if sound else ""
        if clean_sound.startswith("-"):
            logger.warning("Som de notificação inválido ignorado no terminal-notifier: %r", clean_sound)
            clean_sound = ""

        clean_open_url = open_url.strip() if open_url else ""
        cmd = [
            notifier,
            "-title",
            _guard_terminal_notifier_arg(safe_title),
            "-subtitle",
            _guard_terminal_notifier_arg(safe_subtitle),
            "-message",
            _guard_terminal_notifier_arg(tn_message),
        ]
        if clean_sound:
            cmd.extend(["-sound", clean_sound])
        if clean_open_url and not clean_open_url.startswith("-"):
            cmd.extend(["-open", clean_open_url])

        try:
            result = subprocess.run(
                cmd,
                check=False,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=5,
            )
            if result.returncode == 0:
                return
            if result.returncode == 3:
                logger.warning(
                    "terminal-notifier sem permissão de notificação no macOS (código 3). "
                    "Para autorizar, execute: open -n \"$(brew --prefix terminal-notifier)/terminal-notifier.app\" "
                    "--args -title \"Telegram Alertas\" -message \"Ativar notificações\" "
                    "e ative Banners/Alertas em Ajustes do Sistema -> Notificações -> terminal-notifier; "
                    "usando fallback osascript."
                )
            else:
                logger.warning(
                    "Falha no terminal-notifier (código %s): %s; usando fallback osascript.",
                    result.returncode,
                    result.stderr.strip(),
                )
        except (OSError, subprocess.SubprocessError) as exc:
            logger.warning("Erro ao executar terminal-notifier (%s); usando fallback osascript.", exc)
    elif not _warned_missing_notifier:
        _warned_missing_notifier = True
        logger.warning(
            "terminal-notifier não encontrado; notificações via osascript não são clicáveis "
            "(instale com: brew install terminal-notifier)."
        )

    _send_osascript_notification(safe_title, safe_subtitle, safe_message, sound)


class CooldownTracker:
    """Controla intervalo mínimo entre alertas repetidos por grupo e palavra-chave."""

    def __init__(self) -> None:
        self._last_sent: dict[tuple[int, str], float] = {}

    def should_notify(
        self,
        chat_id: int,
        keyword: str,
        cooldown_seconds: float,
        now: float | None = None,
    ) -> bool:
        """Retorna True se o alerta puder ser enviado e atualiza o timestamp."""
        if cooldown_seconds <= 0:
            return True
        current = time.monotonic() if now is None else now
        key = (chat_id, keyword.casefold())
        previous = self._last_sent.get(key)
        if previous is not None and (current - previous) < cooldown_seconds:
            return False
        self._last_sent[key] = current
        return True


def format_sender_name(sender: Any) -> str:
    """Extrai um nome legível do remetente da mensagem."""
    if sender is None:
        return "Desconhecido"
    first = getattr(sender, "first_name", None) or ""
    last = getattr(sender, "last_name", None) or ""
    full = f"{first} {last}".strip()
    if full:
        return full
    username = getattr(sender, "username", None)
    if username:
        return f"@{username}"
    title = getattr(sender, "title", None)
    if title:
        return str(title)
    return "Desconhecido"


def log_alert(
    *,
    chat_title: str,
    public_username: str | None,
    matches: list[str],
    sender_name: str,
    message_text: str,
    message_id: int | None,
    log_path: Path = ALERTS_LOG_PATH,
    link: str | None = None,
) -> None:
    """Registra o alerta em arquivo de log local."""
    log_path.parent.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    group_ref = f"{chat_title} (@{public_username})" if public_username else chat_title
    if link is None:
        resolved_link = (
            f"https://t.me/{public_username}/{message_id}"
            if public_username and message_id
            else "-"
        )
    else:
        resolved_link = link or "-"
    snippet = sanitize_notification_text(message_text, max_length=240)
    line = (
        f"[{timestamp}] grupo={group_ref!r} | palavras={matches!r} | "
        f"remetente={sender_name!r} | link={resolved_link} | msg={snippet!r}\n"
    )
    with log_path.open("a", encoding="utf-8") as fp:
        fp.write(line)


def load_env_file(env_path: Path = DEFAULT_ENV_PATH) -> None:
    """Carrega variáveis de ambiente do .env sem sobrescrever variáveis já definidas."""
    if env_path.exists():
        load_dotenv(env_path, override=False)
    else:
        load_dotenv(override=False)


def resolve_email_settings(
    email_cfg: EmailConfig,
    environ: Mapping[str, str] = os.environ,
) -> ResolvedEmailSettings:
    """Resolve configurações SMTP combinando config.json (prioritário) e variáveis de ambiente."""
    smtp_host = email_cfg.smtp_host.strip() or environ.get("SMTP_HOST", "").strip()

    if email_cfg.smtp_port is not None:
        if isinstance(email_cfg.smtp_port, bool) or not (1 <= email_cfg.smtp_port <= 65535):
            raise ValueError("Porta SMTP inválida em config.json.")
        smtp_port = email_cfg.smtp_port
    else:
        raw_port = environ.get("SMTP_PORT", "").strip()
        if raw_port:
            try:
                smtp_port = int(raw_port)
            except ValueError as exc:
                raise ValueError("SMTP_PORT deve ser um inteiro entre 1 e 65535.") from exc
            if not (1 <= smtp_port <= 65535):
                raise ValueError("SMTP_PORT deve estar entre 1 e 65535.")
        else:
            smtp_port = 587

    if email_cfg.security is not None:
        security = email_cfg.security.strip().lower()
        if security not in _ALLOWED_SMTP_SECURITY:
            raise ValueError("Segurança SMTP deve ser 'starttls', 'ssl' ou 'none'.")
    else:
        raw_security = environ.get("SMTP_SECURITY", "").strip().lower()
        if raw_security:
            if raw_security not in _ALLOWED_SMTP_SECURITY:
                raise ValueError("SMTP_SECURITY deve ser 'starttls', 'ssl' ou 'none'.")
            security = raw_security
        else:
            security = "ssl" if smtp_port == 465 else "starttls"

    username = email_cfg.username.strip() or environ.get("SMTP_USERNAME", "").strip()
    from_email = (
        email_cfg.from_email.strip()
        or environ.get("SMTP_FROM", "").strip()
        or username
    )

    if email_cfg.to_emails:
        to_emails = [item.strip() for item in email_cfg.to_emails if item.strip()]
    else:
        to_emails = [item.strip() for item in environ.get("SMTP_TO", "").split(",") if item.strip()]

    password_env_name = email_cfg.password_env.strip() or "SMTP_PASSWORD"
    password = environ.get(password_env_name, "")
    if not password and password_env_name != "SMTP_PASSWORD":
        password = environ.get("SMTP_PASSWORD", "")

    return ResolvedEmailSettings(
        smtp_host=smtp_host,
        smtp_port=smtp_port,
        security=security,
        username=username,
        password=password,
        from_email=from_email,
        to_emails=to_emails,
        subject_prefix=email_cfg.subject_prefix,
        timeout_seconds=email_cfg.timeout_seconds,
    )


def _sanitize_header_value(value: str) -> str:
    """Remove quebras de linha e caracteres de controle para prevenir injeção de cabeçalho SMTP."""
    return re.sub(r"[\r\n\x00-\x1f\x7f]+", " ", str(value)).strip()


def _is_safe_link_scheme(url: str | None) -> bool:
    """Verifica se a URL usa esquema permitido para links em e-mails HTML."""
    if not url:
        return False
    return urlsplit(url).scheme.lower() in _ALLOWED_LINK_SCHEMES


def format_alert_email(
    *,
    chat_title: str,
    public_username: str | None,
    matches: list[str],
    sender_name: str,
    message_text: str,
    links: TelegramLinks,
    from_email: str,
    to_emails: list[str],
    subject_prefix: str = "[Telegram Alerta]",
    timestamp: datetime | None = None,
) -> EmailMessage:
    """Formata a mensagem multipart (texto + HTML) de alerta para envio via SMTP."""
    clean_from = _sanitize_header_value(from_email)
    clean_to = [_sanitize_header_value(addr) for addr in to_emails if _sanitize_header_value(addr)]
    clean_prefix = _sanitize_header_value(subject_prefix)
    clean_title = _sanitize_header_value(chat_title)
    clean_matches = _sanitize_header_value(", ".join(matches))

    subject_body = f"{clean_title}: {clean_matches}" if clean_matches else clean_title
    subject = _sanitize_header_value(f"{clean_prefix} {subject_body}".strip())

    msg = EmailMessage()
    msg["From"] = clean_from
    msg["To"] = ", ".join(clean_to)
    msg["Subject"] = subject

    ts_str = (timestamp or datetime.now()).strftime("%Y-%m-%d %H:%M:%S")
    group_label = f"{chat_title} (@{public_username})" if public_username else chat_title
    matches_str = ", ".join(matches)

    plain_lines = [
        f"Grupo/Canal: {group_label}",
        f"Palavras-chave: {matches_str}",
        f"Remetente: {sender_name}",
        f"Data/Hora: {ts_str}",
        "",
        "Mensagem:",
        message_text,
        "",
    ]
    if links.web_link:
        plain_lines.append(f"Link web: {links.web_link}")
    if links.deep_link:
        plain_lines.append(f"Abrir no app Telegram: {links.deep_link}")
    if not links.web_link and not links.deep_link:
        plain_lines.append("Sem link direto disponível para este tipo de chat.")

    msg.set_content("\n".join(plain_lines), charset="utf-8")

    esc_group = html.escape(group_label, quote=True)
    esc_matches = html.escape(matches_str, quote=True)
    esc_sender = html.escape(sender_name, quote=True)
    esc_ts = html.escape(ts_str, quote=True)
    esc_message = (
        html.escape(message_text, quote=True)
        .replace("\r\n", "\n")
        .replace("\r", "\n")
        .replace("\n", "<br>\n")
    )

    link_items: list[str] = []
    if _is_safe_link_scheme(links.web_link):
        esc_web = html.escape(links.web_link or "", quote=True)
        link_items.append(f'<a href="{esc_web}">Abrir na Web ({esc_web})</a>')
    if _is_safe_link_scheme(links.deep_link):
        esc_deep = html.escape(links.deep_link or "", quote=True)
        link_items.append(f'<a href="{esc_deep}">Abrir no App Telegram</a>')

    if link_items:
        links_html = "<p>" + " | ".join(link_items) + "</p>"
    else:
        links_html = "<p><em>Sem link direto disponível para este tipo de chat.</em></p>"

    html_body = (
        "<!DOCTYPE html>\n"
        '<html lang="pt-BR">\n'
        '<body style="font-family: -apple-system, BlinkMacSystemFont, sans-serif; color: #222;">\n'
        f"  <h3>Alerta Telegram</h3>\n"
        f"  <p><strong>Grupo:</strong> {esc_group}<br>\n"
        f"  <strong>Keyword:</strong> {esc_matches}<br>\n"
        f"  <strong>Remetente:</strong> {esc_sender}<br>\n"
        f"  <strong>Data/Hora:</strong> {esc_ts}</p>\n"
        f'  <blockquote style="border-left: 3px solid #2aabee; padding-left: 12px; margin: 12px 0;">{esc_message}</blockquote>\n'
        f"  {links_html}\n"
        "</body>\n"
        "</html>\n"
    )
    msg.add_alternative(html_body, subtype="html", charset="utf-8")
    return msg


def send_email_notification(
    email_cfg: EmailConfig,
    *,
    chat_title: str,
    public_username: str | None,
    matches: list[str],
    sender_name: str,
    message_text: str,
    links: TelegramLinks,
    raise_on_error: bool = False,
) -> bool:
    """Envia uma notificação de alerta por e-mail via SMTP."""
    if not email_cfg.enabled:
        return False

    try:
        settings = resolve_email_settings(email_cfg)
        if not settings.smtp_host:
            raise ValueError("Servidor SMTP não configurado (email.smtp_host ou SMTP_HOST).")
        if not settings.from_email or not _sanitize_header_value(settings.from_email):
            raise ValueError(
                "Remetente de e-mail não configurado (email.from_email, SMTP_FROM ou username)."
            )
        clean_recipients = [
            _sanitize_header_value(addr)
            for addr in settings.to_emails
            if _sanitize_header_value(addr)
        ]
        if not clean_recipients:
            raise ValueError("Destinatários de e-mail não configurados (email.to_emails ou SMTP_TO).")
        if settings.username and not settings.password:
            env_name = email_cfg.password_env.strip() or "SMTP_PASSWORD"
            raise ValueError(f"Senha SMTP ausente na variável de ambiente {env_name}.")

        msg = format_alert_email(
            chat_title=chat_title,
            public_username=public_username,
            matches=matches,
            sender_name=sender_name,
            message_text=message_text,
            links=links,
            from_email=settings.from_email,
            to_emails=clean_recipients,
            subject_prefix=settings.subject_prefix,
        )

        tls_context = ssl.create_default_context()
        if settings.security == "ssl":
            with smtplib.SMTP_SSL(
                settings.smtp_host,
                settings.smtp_port,
                timeout=settings.timeout_seconds,
                context=tls_context,
            ) as server:
                if settings.username and settings.password:
                    server.login(settings.username, settings.password)
                server.send_message(msg)
        elif settings.security == "starttls":
            with smtplib.SMTP(
                settings.smtp_host,
                settings.smtp_port,
                timeout=settings.timeout_seconds,
            ) as server:
                server.ehlo()
                server.starttls(context=tls_context)
                server.ehlo()
                if settings.username and settings.password:
                    server.login(settings.username, settings.password)
                server.send_message(msg)
        else:
            with smtplib.SMTP(
                settings.smtp_host,
                settings.smtp_port,
                timeout=settings.timeout_seconds,
            ) as server:
                server.ehlo()
                if settings.username and settings.password:
                    server.login(settings.username, settings.password)
                server.send_message(msg)

        return True
    except (OSError, smtplib.SMTPException, ValueError, ssl.SSLError) as exc:
        logger.warning("Falha ao enviar notificação por e-mail (%s): %s", type(exc).__name__, exc)
        if raise_on_error:
            raise
        return False


def load_telegram_credentials(env_path: Path = DEFAULT_ENV_PATH) -> tuple[int, str, str | None]:
    """Carrega TELEGRAM_API_ID, TELEGRAM_API_HASH e TELEGRAM_PHONE do .env/ambiente."""
    load_env_file(env_path)

    raw_api_id = os.getenv("TELEGRAM_API_ID", "").strip()
    api_hash = os.getenv("TELEGRAM_API_HASH", "").strip()
    phone = os.getenv("TELEGRAM_PHONE", "").strip() or None

    if not raw_api_id or not api_hash:
        raise RuntimeError(
            "Credenciais ausentes. Copie .env.example para .env e preencha "
            "TELEGRAM_API_ID e TELEGRAM_API_HASH (obtidos em https://my.telegram.org)."
        )

    try:
        api_id = int(raw_api_id)
    except ValueError as exc:
        raise RuntimeError("TELEGRAM_API_ID deve ser um número inteiro válido.") from exc

    return api_id, api_hash, phone


def _create_client(api_id: int, api_hash: str) -> TelegramClient:
    """Cria o cliente Telethon (deve ser chamado dentro de um event loop ativo)."""
    return TelegramClient(
        str(DEFAULT_SESSION_PATH),
        api_id,
        api_hash,
        auto_reconnect=True,
        connection_retries=-1,
        retry_delay=5,
    )


def _protect_session_file() -> None:
    """Restringe permissões do arquivo de sessão do Telegram para o usuário atual."""
    session_file = Path(f"{DEFAULT_SESSION_PATH}.session")
    if session_file.exists():
        try:
            os.chmod(session_file, 0o600)
        except OSError as exc:
            logger.warning("Não foi possível ajustar permissões de %s: %s", session_file, exc)


async def _print_monitored_groups(client: TelegramClient, config: MonitorConfig) -> None:
    """Lista grupos e canais da conta com status de monitoramento."""
    entries: list[tuple[str, str, str | None, int, bool]] = []
    async for dialog in client.iter_dialogs():
        entity = dialog.entity
        if isinstance(entity, Channel):
            username = get_public_username(entity)
            if bool(getattr(entity, "megagroup", False)):
                kind = "grupo público" if username else "grupo privado"
            elif bool(getattr(entity, "broadcast", False)):
                kind = "canal público" if username else "canal privado"
            else:
                continue
        elif isinstance(entity, Chat):
            username = None
            kind = "grupo privado"
        else:
            continue

        monitored = should_monitor_chat(entity, config)
        entries.append((dialog.name or "(sem título)", kind, username, entity.id, monitored))

    if not entries:
        print("Nenhum grupo ou canal encontrado na sua conta.")
        return

    monitored_entries = [item for item in entries if item[4]]
    ignored_entries = [item for item in entries if not item[4]]

    print(
        f"\nGrupos e canais encontrados ({len(entries)} no total; "
        f"{len(monitored_entries)} monitorado(s), {len(ignored_entries)} ignorado(s)):"
    )
    for title, kind, username, chat_id, monitored in monitored_entries:
        ref = f"@{username}, " if username else ""
        print(f"  - [{kind}] {title} ({ref}id={chat_id}) [MONITORADO]")

    if ignored_entries:
        print(f"\nIgnorados pelo config.json ({len(ignored_entries)}):")
        for title, kind, username, chat_id, _ in ignored_entries:
            ref = f"@{username}, " if username else ""
            print(f"  - [{kind}] {title} ({ref}id={chat_id}) [IGNORADO]")


async def run_login(config_path: Path) -> int:
    """Executa login interativo no Telegram e salva a sessão local."""
    api_id, api_hash, env_phone = load_telegram_credentials()
    reloader = ConfigReloader(config_path)
    config = reloader.get()

    client = _create_client(api_id, api_hash)

    def _phone_prompt() -> str:
        return env_phone or input("Digite seu número do Telegram (ex: +5511999999999): ").strip()

    await cast(
        Awaitable[TelegramClient],
        client.start(
            phone=_phone_prompt,
            password=lambda: getpass("Senha da verificação em duas etapas (2FA): "),
        ),
    )
    _protect_session_file()

    try:
        me = await client.get_me()
        username = f"@{me.username}" if getattr(me, "username", None) else "(sem @username)"
        print(f"Login concluído com sucesso: {format_sender_name(me)} {username}")
        print(f"Sessão salva em: {DEFAULT_SESSION_PATH}.session")
        await _print_monitored_groups(client, config)
    finally:
        await client.disconnect()

    return 0


async def run_list_groups(config_path: Path) -> int:
    """Lista grupos públicos usando uma sessão já autenticada."""
    api_id, api_hash, _ = load_telegram_credentials()
    reloader = ConfigReloader(config_path)
    config = reloader.get()

    client = _create_client(api_id, api_hash)
    await client.connect()
    try:
        if not await client.is_user_authorized():
            logger.error(
                "Sessão não autenticada. Execute './.venv/bin/python monitor.py --login' primeiro."
            )
            return 1
        await _print_monitored_groups(client, config)
        return 0
    finally:
        await client.disconnect()


async def dispatch_alert(
    config: MonitorConfig,
    chat: Any,
    sender: Any,
    message_text: str,
    message_id: int | None,
    matches: list[str],
    email_semaphore: asyncio.Semaphore | None = None,
    pending_tasks: set[asyncio.Task[Any]] | None = None,
) -> TelegramLinks:
    """Despacha notificação macOS, registro em log e tarefa assíncrona de e-mail para um alerta."""
    sender_name = format_sender_name(sender)
    chat_title = str(getattr(chat, "title", None) or "Grupo do Telegram")
    public_username = get_public_username(chat)
    links = build_telegram_links(chat, message_id)

    title = f"Telegram: {chat_title}"
    subtitle = f"Palavra-chave: {', '.join(matches)}"
    message = f"{sender_name}: {message_text}"

    logger.info(
        "Alerta em %s (@%s) | palavras=%s | remetente=%s",
        chat_title,
        public_username or "-",
        matches,
        sender_name,
    )
    send_macos_notification(
        title=title,
        subtitle=subtitle,
        message=message,
        sound=config.sound,
        open_url=links.deep_link,
    )
    log_alert(
        chat_title=chat_title,
        public_username=public_username,
        matches=matches,
        sender_name=sender_name,
        message_text=message_text,
        message_id=message_id,
        link=links.web_link or "-",
    )

    if config.email.enabled:
        async def _send_email_job() -> None:
            try:
                if email_semaphore is not None:
                    async with email_semaphore:
                        await asyncio.to_thread(
                            send_email_notification,
                            config.email,
                            chat_title=chat_title,
                            public_username=public_username,
                            matches=matches,
                            sender_name=sender_name,
                            message_text=message_text,
                            links=links,
                        )
                else:
                    await asyncio.to_thread(
                        send_email_notification,
                        config.email,
                        chat_title=chat_title,
                        public_username=public_username,
                        matches=matches,
                        sender_name=sender_name,
                        message_text=message_text,
                        links=links,
                    )
            except Exception as exc:
                logger.warning("Erro inesperado na tarefa de envio de e-mail: %s", exc)

        task = asyncio.create_task(_send_email_job())
        if pending_tasks is not None:
            pending_tasks.add(task)
            task.add_done_callback(pending_tasks.discard)

    return links


async def run_monitor(config_path: Path, *, disable_email: bool = False) -> int:
    """Inicia o monitor contínuo de mensagens em tempo real."""
    api_id, api_hash, _ = load_telegram_credentials()
    reloader = ConfigReloader(config_path)
    initial_config = reloader.get()
    cooldown = CooldownTracker()
    email_semaphore = asyncio.Semaphore(2)
    pending_tasks: set[asyncio.Task[Any]] = set()

    client = _create_client(api_id, api_hash)
    await client.connect()

    if not await client.is_user_authorized():
        logger.error(
            "Sessão do Telegram não autenticada. Execute interativamente no terminal:\n"
            "  ./.venv/bin/python monitor.py --login"
        )
        await client.disconnect()
        return 1

    _protect_session_file()

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, lambda s=sig: asyncio.create_task(_shutdown(client, s)))
        except NotImplementedError:
            pass

    @client.on(events.NewMessage)
    async def on_new_message(event: events.NewMessage.Event) -> None:
        config = reloader.get()
        if config.ignore_own_messages and event.out:
            return

        text = event.raw_text or ""
        if not text.strip():
            return

        chat = await event.get_chat()
        if not should_monitor_chat(chat, config):
            return

        matches = find_matched_keywords(text, config)
        if not matches:
            return

        chat_id = int(getattr(chat, "id", 0) or 0)
        allowed_matches = [
            kw for kw in matches if cooldown.should_notify(chat_id, kw, config.cooldown_seconds)
        ]
        if not allowed_matches:
            return

        sender = await event.get_sender()
        effective_config = (
            replace(config, email=replace(config.email, enabled=False))
            if disable_email
            else config
        )
        await dispatch_alert(
            config=effective_config,
            chat=chat,
            sender=sender,
            message_text=text,
            message_id=getattr(event.message, "id", None),
            matches=allowed_matches,
            email_semaphore=email_semaphore,
            pending_tasks=pending_tasks,
        )

    email_note = " (e-mail desativado via --no-email)" if disable_email else ""
    logger.info(
        "Monitor iniciado (%d palavra(s)-chave, %d regex)%s. Aguardando mensagens nos grupos e canais configurados...",
        len(initial_config.keywords),
        len(initial_config.regex_keywords),
        email_note,
    )

    try:
        await client.run_until_disconnected()
    finally:
        if pending_tasks:
            tasks_snapshot = list(pending_tasks)
            try:
                await asyncio.wait_for(
                    asyncio.gather(*tasks_snapshot, return_exceptions=True),
                    timeout=5.0,
                )
            except asyncio.TimeoutError:
                for task in tasks_snapshot:
                    if not task.done():
                        task.cancel()
                await asyncio.gather(*tasks_snapshot, return_exceptions=True)
        if client.is_connected():
            await client.disconnect()
        logger.info("Monitor encerrado.")
    return 0


async def _shutdown(client: TelegramClient, sig: signal.Signals) -> None:
    """Encerra a conexão do cliente Telethon de forma limpa ao receber sinal."""
    logger.info("Sinal %s recebido; encerrando monitor...", sig.name)
    if client.is_connected():
        await client.disconnect()


def build_arg_parser() -> argparse.ArgumentParser:
    """Cria o parser de argumentos de linha de comando."""
    parser = argparse.ArgumentParser(
        description="Monitora palavras-chave em grupos públicos do Telegram e gera alertas no macOS."
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=DEFAULT_CONFIG_PATH,
        help="Caminho para o arquivo config.json (padrão: ./config.json).",
    )
    parser.add_argument(
        "--no-email",
        action="store_true",
        help="Desativa o envio de notificações por e-mail mesmo quando email.enabled=true no config.json (útil ao rodar no Mac em conjunto com o NAS).",
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--login",
        action="store_true",
        help="Faz login interativo no Telegram e salva a sessão local.",
    )
    mode.add_argument(
        "--list-groups",
        action="store_true",
        help="Lista os grupos públicos da conta e se estão sendo monitorados.",
    )
    mode.add_argument(
        "--test-notification",
        action="store_true",
        help="Envia uma notificação de teste do macOS usando o som do config.json.",
    )
    mode.add_argument(
        "--test-email",
        action="store_true",
        help="Envia um e-mail de teste usando config.json e variáveis SMTP_* do .env.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """Ponto de entrada CLI do monitor."""
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    if args.test_notification:
        sound = "Glass"
        if args.config.exists():
            try:
                sound = load_config(args.config).sound
            except (OSError, json.JSONDecodeError, ValueError) as exc:
                logger.warning("Usando som padrão 'Glass' (erro ao ler config: %s)", exc)
        send_macos_notification(
            title="Telegram Alertas",
            subtitle="Teste de notificação",
            message="Clique para abrir o Telegram. Se você viu este aviso e ouviu o som, está tudo pronto!",
            sound=sound,
            open_url="tg://",
        )
        print("Notificação de teste enviada para o macOS.")
        return 0

    if args.test_email:
        load_env_file()
        if args.config.exists():
            try:
                cfg = load_config(args.config)
            except (OSError, json.JSONDecodeError, ValueError) as exc:
                logger.error("Erro ao carregar configuração (%s): %s", args.config, exc)
                print(f"Falha ao ler configuração {args.config}: {exc}")
                return 1
        else:
            cfg = MonitorConfig()

        test_email_cfg = replace(cfg.email, enabled=True)
        try:
            send_email_notification(
                test_email_cfg,
                chat_title="Teste de Monitoramento",
                public_username=None,
                matches=["teste"],
                sender_name="Telegram Alertas",
                message_text="Este é um e-mail de teste do monitor de palavras-chave no Telegram.",
                links=TelegramLinks(deep_link="tg://", web_link="https://t.me"),
                raise_on_error=True,
            )
        except (OSError, smtplib.SMTPException, ValueError, ssl.SSLError) as exc:
            print(f"Falha ao enviar e-mail de teste: {exc}")
            return 1

        print("E-mail de teste enviado com sucesso.")
        return 0

    try:
        if args.login:
            return asyncio.run(run_login(args.config))
        if args.list_groups:
            return asyncio.run(run_list_groups(args.config))
        return asyncio.run(run_monitor(args.config, disable_email=args.no_email))
    except RuntimeError as exc:
        logger.error("%s", exc)
        return 1
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    sys.exit(main())

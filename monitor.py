"""Monitor de palavras-chave no Telegram com notificações nativas no macOS."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import re
import signal
import subprocess
import sys
import time
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime
from getpass import getpass
from pathlib import Path
from typing import Any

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
        try:
            cooldown = max(0.0, float(cooldown_raw))
        except (TypeError, ValueError) as exc:
            raise ValueError("Campo 'cooldown_seconds' deve ser numérico.") from exc

        sound_raw = data.get("sound", "Glass")
        sound = "" if sound_raw is None else str(sound_raw).strip()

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


def send_macos_notification(
    title: str,
    subtitle: str,
    message: str,
    sound: str = "Glass",
) -> None:
    """Envia uma notificação nativa no macOS via osascript usando argv seguro."""
    safe_title = sanitize_notification_text(title, max_length=100)
    safe_subtitle = sanitize_notification_text(subtitle, max_length=120)
    safe_message = sanitize_notification_text(message, max_length=180)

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
) -> None:
    """Registra o alerta em arquivo de log local."""
    log_path.parent.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    group_ref = f"{chat_title} (@{public_username})" if public_username else chat_title
    link = (
        f"https://t.me/{public_username}/{message_id}"
        if public_username and message_id
        else "-"
    )
    snippet = sanitize_notification_text(message_text, max_length=240)
    line = (
        f"[{timestamp}] grupo={group_ref!r} | palavras={matches!r} | "
        f"remetente={sender_name!r} | link={link} | msg={snippet!r}\n"
    )
    with log_path.open("a", encoding="utf-8") as fp:
        fp.write(line)


def load_telegram_credentials(env_path: Path = DEFAULT_ENV_PATH) -> tuple[int, str, str | None]:
    """Carrega TELEGRAM_API_ID, TELEGRAM_API_HASH e TELEGRAM_PHONE do .env/ambiente."""
    if env_path.exists():
        load_dotenv(env_path)
    else:
        load_dotenv()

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

    await client.start(
        phone=_phone_prompt,
        password=lambda: getpass("Senha da verificação em duas etapas (2FA): "),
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


async def run_monitor(config_path: Path) -> int:
    """Inicia o monitor contínuo de mensagens em tempo real."""
    api_id, api_hash, _ = load_telegram_credentials()
    reloader = ConfigReloader(config_path)
    initial_config = reloader.get()
    cooldown = CooldownTracker()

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
        sender_name = format_sender_name(sender)
        chat_title = str(getattr(chat, "title", None) or "Grupo do Telegram")
        public_username = get_public_username(chat)

        title = f"Telegram: {chat_title}"
        subtitle = f"Palavra-chave: {', '.join(allowed_matches)}"
        message = f"{sender_name}: {text}"

        logger.info(
            "Alerta em %s (@%s) | palavras=%s | remetente=%s",
            chat_title,
            public_username or "-",
            allowed_matches,
            sender_name,
        )
        send_macos_notification(
            title=title,
            subtitle=subtitle,
            message=message,
            sound=config.sound,
        )
        log_alert(
            chat_title=chat_title,
            public_username=public_username,
            matches=allowed_matches,
            sender_name=sender_name,
            message_text=text,
            message_id=getattr(event.message, "id", None),
        )

    logger.info(
        "Monitor iniciado (%d palavra(s)-chave, %d regex). Aguardando mensagens nos grupos e canais configurados...",
        len(initial_config.keywords),
        len(initial_config.regex_keywords),
    )

    try:
        await client.run_until_disconnected()
    finally:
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
            message="Se você viu este aviso e ouviu o som, está tudo pronto!",
            sound=sound,
        )
        print("Notificação de teste enviada para o macOS.")
        return 0

    try:
        if args.login:
            return asyncio.run(run_login(args.config))
        if args.list_groups:
            return asyncio.run(run_list_groups(args.config))
        return asyncio.run(run_monitor(args.config))
    except RuntimeError as exc:
        logger.error("%s", exc)
        return 1
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    sys.exit(main())

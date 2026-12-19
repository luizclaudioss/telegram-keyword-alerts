"""Testes unitários para o monitor de palavras-chave do Telegram."""

from __future__ import annotations

import asyncio
import io
import json
import os
import smtplib
import ssl
import subprocess
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import MagicMock, patch

from telethon.tl.types import Channel, Chat, ChatPhotoEmpty, User, Username

import monitor


def make_channel(
    *,
    chat_id: int = 1001,
    title: str = "Grupo Público",
    username: str | None = None,
    usernames: list[Username] | None = None,
    megagroup: bool = True,
    broadcast: bool = False,
) -> Channel:
    return Channel(
        id=chat_id,
        title=title,
        photo=ChatPhotoEmpty(),
        date=None,
        megagroup=megagroup,
        broadcast=broadcast,
        username=username,
        usernames=usernames,
    )


def make_basic_chat(*, chat_id: int = 2001, title: str = "Grupo Privado") -> Chat:
    return Chat(
        id=chat_id,
        title=title,
        photo=ChatPhotoEmpty(),
        participants_count=5,
        date=None,
        version=1,
    )


class KeywordMatchingTests(unittest.TestCase):
    def test_case_and_accent_insensitive(self) -> None:
        cfg = monitor.MonitorConfig(
            keywords=["promocao", "Notebook"],
            case_sensitive=False,
            ignore_accents=True,
        )
        matches = monitor.find_matched_keywords("Grande PROMOÇÃO de notebook hoje!", cfg)
        self.assertEqual(matches, ["promocao", "Notebook"])

    def test_case_sensitive(self) -> None:
        cfg = monitor.MonitorConfig(
            keywords=["Alerta"],
            case_sensitive=True,
            ignore_accents=True,
        )
        self.assertEqual(monitor.find_matched_keywords("alerta geral", cfg), [])
        self.assertEqual(monitor.find_matched_keywords("Alerta geral", cfg), ["Alerta"])

    def test_whole_word(self) -> None:
        cfg_partial = monitor.MonitorConfig(keywords=["mac"], whole_word=False)
        cfg_whole = monitor.MonitorConfig(keywords=["mac"], whole_word=True)

        self.assertEqual(monitor.find_matched_keywords("Comprei uma maca", cfg_partial), ["mac"])
        self.assertEqual(monitor.find_matched_keywords("Comprei uma maca", cfg_whole), [])
        self.assertEqual(monitor.find_matched_keywords("Novo Mac Mini!", cfg_whole), ["mac"])

    def test_regex_and_invalid_regex(self) -> None:
        cfg = monitor.MonitorConfig(
            regex_keywords=[r"\bvaga\s+python\b", r"[unclosed"],
            case_sensitive=False,
            ignore_accents=True,
        )
        with self.assertLogs("telegram_alerts", level="WARNING"):
            matches = monitor.find_matched_keywords("Temos Vaga  Python remota", cfg)
        self.assertEqual(matches, [r"\bvaga\s+python\b"])

    def test_empty_text(self) -> None:
        cfg = monitor.MonitorConfig(keywords=["teste"])
        self.assertEqual(monitor.find_matched_keywords("", cfg), [])


class ChatFilteringTests(unittest.TestCase):
    def test_public_vs_private_and_channels(self) -> None:
        cfg = monitor.MonitorConfig(
            include_public_groups=True,
            include_public_channels=False,
            include_private_groups=False,
            include_private_channels=False,
        )

        public_group = make_channel(username="ofertas_br", megagroup=True, broadcast=False)
        public_group_multi = make_channel(
            username=None,
            usernames=[
                Username(username="inativo", active=False),
                Username(username="ofertas_ativo", active=True),
            ],
            megagroup=True,
        )
        private_megagroup = make_channel(username=None, megagroup=True, broadcast=False)
        public_channel = make_channel(username="canal_noticias", megagroup=False, broadcast=True)
        private_channel = make_channel(username=None, megagroup=False, broadcast=True)
        legacy_group = make_basic_chat()
        dm_user = User(id=999, first_name="João")

        self.assertTrue(monitor.should_monitor_chat(public_group, cfg))
        self.assertTrue(monitor.should_monitor_chat(public_group_multi, cfg))
        self.assertFalse(monitor.should_monitor_chat(private_megagroup, cfg))
        self.assertFalse(monitor.should_monitor_chat(public_channel, cfg))
        self.assertFalse(monitor.should_monitor_chat(private_channel, cfg))
        self.assertFalse(monitor.should_monitor_chat(legacy_group, cfg))
        self.assertFalse(monitor.should_monitor_chat(dm_user, cfg))

        cfg_channels = monitor.MonitorConfig(
            include_public_groups=True,
            include_public_channels=True,
            include_private_groups=False,
            include_private_channels=True,
        )
        self.assertTrue(monitor.should_monitor_chat(public_channel, cfg_channels))
        self.assertTrue(monitor.should_monitor_chat(private_channel, cfg_channels))
        self.assertFalse(monitor.should_monitor_chat(private_megagroup, cfg_channels))
        self.assertFalse(monitor.should_monitor_chat(legacy_group, cfg_channels))

    def test_allowed_and_ignored_chats(self) -> None:
        g1 = make_channel(chat_id=111, title="Ofertas Tech", username="ofertastech")
        g2 = make_channel(chat_id=222, title="Spam Chat", username="spamchat")

        cfg_ignored = monitor.MonitorConfig(ignored_chats=["@SpamChat"])
        self.assertTrue(monitor.should_monitor_chat(g1, cfg_ignored))
        self.assertFalse(monitor.should_monitor_chat(g2, cfg_ignored))

        cfg_allowed = monitor.MonitorConfig(allowed_chats=["ofertastech"])
        self.assertTrue(monitor.should_monitor_chat(g1, cfg_allowed))
        self.assertFalse(monitor.should_monitor_chat(g2, cfg_allowed))


class NotificationTests(unittest.TestCase):
    def setUp(self) -> None:
        self._prev_warned = monitor._warned_missing_notifier
        monitor._warned_missing_notifier = False

    def tearDown(self) -> None:
        monitor._warned_missing_notifier = self._prev_warned

    def test_sanitize_notification_text(self) -> None:
        raw = 'Linha 1\n\tLinha 2 com "aspas" e \\ barra'
        sanitized = monitor.sanitize_notification_text(raw, max_length=25)
        self.assertEqual(sanitized, 'Linha 1 Linha 2 com "asp…')

    @patch("monitor.sys.platform", "darwin")
    @patch("monitor.find_terminal_notifier", return_value=None)
    @patch("monitor.subprocess.run")
    def test_send_macos_notification_with_and_without_sound(
        self,
        mock_run,
        _mock_notifier,
    ) -> None:
        mock_run.return_value.returncode = 0
        mock_run.return_value.stderr = ""

        monitor.send_macos_notification("Título", "Subtítulo", 'Msg "segura"', sound="Glass")
        cmd = mock_run.call_args[0][0]
        self.assertEqual(mock_run.call_args.kwargs.get("stdin"), subprocess.DEVNULL)
        self.assertEqual(mock_run.call_args.kwargs.get("timeout"), 10)
        self.assertEqual(cmd[0], "/usr/bin/osascript")
        self.assertIn("--", cmd)
        idx = cmd.index("--")
        self.assertEqual(cmd[idx + 1 :], ["Título", "Subtítulo", 'Msg "segura"', "Glass"])

        mock_run.reset_mock()
        monitor.send_macos_notification("Título", "Subtítulo", "Sem som", sound="")
        cmd_no_sound = mock_run.call_args[0][0]
        idx2 = cmd_no_sound.index("--")
        self.assertEqual(cmd_no_sound[idx2 + 1 :], ["Título", "Subtítulo", "Sem som"])

    def test_find_terminal_notifier_discovery_and_fallback(self) -> None:
        with patch("monitor.shutil.which", return_value="/custom/bin/terminal-notifier"):
            self.assertEqual(monitor.find_terminal_notifier(), "/custom/bin/terminal-notifier")

        with (
            patch("monitor.shutil.which", return_value=None),
            patch(
                "monitor.os.path.isfile",
                side_effect=lambda p: p == "/opt/homebrew/bin/terminal-notifier",
            ),
            patch("monitor.os.access", return_value=True),
        ):
            self.assertEqual(
                monitor.find_terminal_notifier(),
                "/opt/homebrew/bin/terminal-notifier",
            )

        with (
            patch("monitor.shutil.which", return_value=None),
            patch(
                "monitor.os.path.isfile",
                side_effect=lambda p: p == "/usr/local/bin/terminal-notifier",
            ),
            patch("monitor.os.access", return_value=True),
        ):
            self.assertEqual(
                monitor.find_terminal_notifier(),
                "/usr/local/bin/terminal-notifier",
            )

        with (
            patch("monitor.shutil.which", return_value=None),
            patch("monitor.os.path.isfile", return_value=False),
        ):
            self.assertIsNone(monitor.find_terminal_notifier())

    @patch("monitor.sys.platform", "darwin")
    @patch("monitor.find_terminal_notifier", return_value="/opt/homebrew/bin/terminal-notifier")
    @patch("monitor.subprocess.run")
    def test_send_macos_notification_terminal_notifier_and_guards(
        self,
        mock_run,
        _mock_notifier,
    ) -> None:
        mock_run.return_value.returncode = 0
        mock_run.return_value.stderr = ""

        monitor.send_macos_notification(
            "-Título",
            "-Subtítulo",
            "-Mensagem",
            sound="Glass",
            open_url="tg://resolve?domain=ofertas&post=42",
        )
        cmd = mock_run.call_args[0][0]
        self.assertEqual(mock_run.call_args.kwargs.get("stdin"), subprocess.DEVNULL)
        self.assertEqual(mock_run.call_args.kwargs.get("timeout"), 5)
        self.assertEqual(
            cmd,
            [
                "/opt/homebrew/bin/terminal-notifier",
                "-title",
                "\u200b-Título",
                "-subtitle",
                "\u200b-Subtítulo",
                "-message",
                "\u200b-Mensagem",
                "-sound",
                "Glass",
                "-open",
                "tg://resolve?domain=ofertas&post=42",
            ],
        )

        # Leading '-' on sound is omitted with warning; empty message falls back to subtitle/(sem texto)
        mock_run.reset_mock()
        with self.assertLogs("telegram_alerts", level="WARNING"):
            monitor.send_macos_notification("Título", "Sub", "   ", sound="-bad", open_url=None)
        cmd2 = mock_run.call_args[0][0]
        self.assertNotIn("-sound", cmd2)
        self.assertNotIn("-open", cmd2)
        self.assertEqual(cmd2[cmd2.index("-message") + 1], "Sub")

        mock_run.reset_mock()
        monitor.send_macos_notification("Título", "", "   ", sound="")
        cmd3 = mock_run.call_args[0][0]
        self.assertEqual(cmd3[cmd3.index("-message") + 1], "(sem texto)")

    @patch("monitor.sys.platform", "darwin")
    @patch("monitor.find_terminal_notifier", return_value="/opt/homebrew/bin/terminal-notifier")
    @patch("monitor.subprocess.run")
    def test_send_macos_notification_terminal_notifier_failure_fallbacks(
        self,
        mock_run,
        _mock_notifier,
    ) -> None:
        # Non-zero exit code triggers osascript fallback
        tn_fail = MagicMock(returncode=1, stderr="erro tn")
        osa_ok = MagicMock(returncode=0, stderr="")
        mock_run.side_effect = [tn_fail, osa_ok]

        with self.assertLogs("telegram_alerts", level="WARNING"):
            monitor.send_macos_notification("Título", "Sub", "Msg", sound="Glass", open_url="tg://")

        self.assertEqual(mock_run.call_count, 2)
        self.assertEqual(mock_run.call_args_list[0][0][0][0], "/opt/homebrew/bin/terminal-notifier")
        self.assertEqual(mock_run.call_args_list[1][0][0][0], "/usr/bin/osascript")
        self.assertEqual(mock_run.call_args_list[1].kwargs.get("stdin"), subprocess.DEVNULL)

        # Exit code 3 logs macOS authorization hint and falls back to osascript
        mock_run.reset_mock()
        tn_denied = MagicMock(returncode=3, stderr="Notifications are not allowed")
        mock_run.side_effect = [tn_denied, osa_ok]
        with self.assertLogs("telegram_alerts", level="WARNING") as cm_perm:
            monitor.send_macos_notification("Título", "Sub", "Msg", sound="Glass", open_url="tg://")
        self.assertEqual(mock_run.call_count, 2)
        self.assertTrue(any("Ajustes do Sistema" in line for line in cm_perm.output))
        self.assertEqual(mock_run.call_args_list[1][0][0][0], "/usr/bin/osascript")

        # OSError triggers osascript fallback
        mock_run.reset_mock()
        mock_run.side_effect = [OSError("exec failed"), osa_ok]
        with self.assertLogs("telegram_alerts", level="WARNING"):
            monitor.send_macos_notification("Título", "Sub", "Msg", sound="Glass")

        self.assertEqual(mock_run.call_count, 2)
        self.assertEqual(mock_run.call_args_list[1][0][0][0], "/usr/bin/osascript")

    @patch("monitor.sys.platform", "darwin")
    @patch("monitor.find_terminal_notifier", return_value=None)
    @patch("monitor.subprocess.run")
    def test_missing_notifier_warning_logged_once_per_process(
        self,
        mock_run,
        _mock_notifier,
    ) -> None:
        mock_run.return_value.returncode = 0
        mock_run.return_value.stderr = ""

        with self.assertLogs("telegram_alerts", level="WARNING") as cm:
            monitor.send_macos_notification("T1", "S1", "M1")
        self.assertTrue(any("terminal-notifier" in line for line in cm.output))
        self.assertTrue(monitor._warned_missing_notifier)

        with self.assertNoLogs("telegram_alerts", level="WARNING"):
            monitor.send_macos_notification("T2", "S2", "M2")

    @patch("monitor.sys.platform", "linux")
    @patch("monitor.find_terminal_notifier")
    @patch("monitor.subprocess.run")
    def test_send_macos_notification_skips_non_darwin(self, mock_run, mock_notifier) -> None:
        monitor.send_macos_notification("Título", "Sub", "Msg", open_url="tg://")
        mock_notifier.assert_not_called()
        mock_run.assert_not_called()

    def test_cli_test_notification_passes_tg_scheme(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            cfg_path = Path(tmpdir) / "config.json"
            cfg_path.write_text(json.dumps({"sound": "Ping"}), encoding="utf-8")
            stdout = io.StringIO()
            with (
                patch("monitor.send_macos_notification") as mock_notify,
                patch("sys.stdout", stdout),
            ):
                rc = monitor.main(["--config", str(cfg_path), "--test-notification"])

            self.assertEqual(rc, 0)
            mock_notify.assert_called_once()
            kwargs = mock_notify.call_args.kwargs
            self.assertEqual(kwargs["sound"], "Ping")
            self.assertEqual(kwargs["open_url"], "tg://")


class CooldownAndConfigReloaderTests(unittest.TestCase):
    def test_cooldown_tracker(self) -> None:
        tracker = monitor.CooldownTracker()
        self.assertTrue(tracker.should_notify(1, "promo", 60, now=100.0))
        self.assertFalse(tracker.should_notify(1, "PROMO", 60, now=120.0))
        self.assertTrue(tracker.should_notify(1, "promo", 60, now=161.0))
        self.assertTrue(tracker.should_notify(2, "promo", 60, now=120.0))
        self.assertTrue(tracker.should_notify(1, "promo", 0, now=120.0))

    def test_config_reloader_hot_reload_and_invalid_json_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            cfg_path = Path(tmpdir) / "config.json"
            cfg_path.write_text(json.dumps({"keywords": ["inicial"]}), encoding="utf-8")

            reloader = monitor.ConfigReloader(cfg_path)
            first = reloader.get()
            self.assertEqual(first.keywords, ["inicial"])

            # Atualiza com mtime garantidamente diferente
            cfg_path.write_text(json.dumps({"keywords": ["atualizada"]}), encoding="utf-8")
            stat = cfg_path.stat()
            os.utime(cfg_path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000_000))

            second = reloader.get()
            self.assertEqual(second.keywords, ["atualizada"])

            # JSON inválido não derruba o daemon e mantém última configuração válida
            cfg_path.write_text("{json invalido", encoding="utf-8")
            stat2 = cfg_path.stat()
            os.utime(cfg_path, ns=(stat2.st_atime_ns, stat2.st_mtime_ns + 2_000_000_000))

            with self.assertLogs("telegram_alerts", level="WARNING"):
                third = reloader.get()
            self.assertEqual(third.keywords, ["atualizada"])


class TelegramLinksTests(unittest.TestCase):
    def test_build_telegram_links_cases(self) -> None:
        public_group = make_channel(chat_id=100, username="ofertas_br", megagroup=True)
        public_channel = make_channel(chat_id=101, username="canal_tech", megagroup=False, broadcast=True)
        public_usernames_obj = make_channel(
            chat_id=102,
            username=None,
            usernames=[
                Username(username="inativo", active=False),
                Username(username="  @ativo_canal  ", active=True),
            ],
            megagroup=True,
        )
        at_whitespace_only = make_channel(chat_id=202, username="  @  ", megagroup=True)
        private_channel = make_channel(chat_id=303, username=None, megagroup=False, broadcast=True)
        private_zero_id = make_channel(chat_id=0, username=None, megagroup=True)
        legacy_chat = make_basic_chat(chat_id=404)
        dm_user = User(id=505, first_name="Maria")

        cases = [
            (
                "public_group_with_msg",
                public_group,
                42,
                monitor.TelegramLinks("tg://resolve?domain=ofertas_br&post=42", "https://t.me/ofertas_br/42"),
            ),
            (
                "public_channel_without_msg",
                public_channel,
                None,
                monitor.TelegramLinks("tg://resolve?domain=canal_tech", "https://t.me/canal_tech"),
            ),
            (
                "public_bool_msg_id_ignored",
                public_group,
                True,
                monitor.TelegramLinks("tg://resolve?domain=ofertas_br", "https://t.me/ofertas_br"),
            ),
            (
                "public_negative_msg_id_ignored",
                public_group,
                -5,
                monitor.TelegramLinks("tg://resolve?domain=ofertas_br", "https://t.me/ofertas_br"),
            ),
            (
                "public_username_at_whitespace_stripped",
                public_usernames_obj,
                7,
                monitor.TelegramLinks("tg://resolve?domain=ativo_canal&post=7", "https://t.me/ativo_canal/7"),
            ),
            (
                "empty_at_falls_through_to_private_channel",
                at_whitespace_only,
                99,
                monitor.TelegramLinks("tg://privatepost?channel=202&post=99", "https://t.me/c/202/99"),
            ),
            (
                "private_channel_with_msg",
                private_channel,
                12,
                monitor.TelegramLinks("tg://privatepost?channel=303&post=12", "https://t.me/c/303/12"),
            ),
            (
                "private_channel_without_msg",
                private_channel,
                None,
                monitor.TelegramLinks(None, None),
            ),
            (
                "private_channel_invalid_chat_id",
                private_zero_id,
                12,
                monitor.TelegramLinks(None, None),
            ),
            ("legacy_basic_chat", legacy_chat, 12, monitor.TelegramLinks(None, None)),
            ("dm_user", dm_user, 12, monitor.TelegramLinks(None, None)),
            ("none_chat", None, 12, monitor.TelegramLinks(None, None)),
        ]

        for name, chat, msg_id, expected in cases:
            with self.subTest(name=name):
                self.assertEqual(monitor.build_telegram_links(chat, msg_id), expected)


class EmailConfigAndResolutionTests(unittest.TestCase):
    def test_omitted_or_null_email_defaults(self) -> None:
        for payload in ({}, {"email": None}):
            cfg = monitor.MonitorConfig.from_dict(payload)
            self.assertFalse(cfg.email.enabled)
            self.assertEqual(cfg.email.smtp_host, "")
            self.assertIsNone(cfg.email.smtp_port)
            self.assertIsNone(cfg.email.security)
            self.assertEqual(cfg.email.to_emails, [])
            self.assertEqual(cfg.email.password_env, "SMTP_PASSWORD")
            self.assertEqual(cfg.email.timeout_seconds, 15.0)

    def test_null_and_empty_string_unset_fields_and_to_emails_formats(self) -> None:
        cfg_nulls = monitor.EmailConfig.from_dict(
            {
                "enabled": True,
                "smtp_host": "",
                "smtp_port": "",
                "security": "  ",
                "username": None,
                "from_email": None,
                "to_emails": " a@exemplo.com , , b@exemplo.com ",
                "timeout_seconds": None,
            }
        )
        self.assertTrue(cfg_nulls.enabled)
        self.assertEqual(cfg_nulls.smtp_host, "")
        self.assertIsNone(cfg_nulls.smtp_port)
        self.assertIsNone(cfg_nulls.security)
        self.assertEqual(cfg_nulls.username, "")
        self.assertEqual(cfg_nulls.from_email, "")
        self.assertEqual(cfg_nulls.to_emails, ["a@exemplo.com", "b@exemplo.com"])
        self.assertEqual(cfg_nulls.timeout_seconds, 15.0)

        cfg_list = monitor.EmailConfig.from_dict(
            {"security": " STARTTLS ", "to_emails": [" c@exemplo.com ", "", "d@exemplo.com"]}
        )
        self.assertEqual(cfg_list.security, "starttls")
        self.assertEqual(cfg_list.to_emails, ["c@exemplo.com", "d@exemplo.com"])

    def test_email_config_validation_rejections(self) -> None:
        invalid_cases = [
            ("non_dict_email", {"email": ["invalid"]}),
            ("bool_port_true", {"email": {"smtp_port": True}}),
            ("bool_port_false", {"email": {"smtp_port": False}}),
            ("float_port", {"email": {"smtp_port": 587.5}}),
            ("zero_port", {"email": {"smtp_port": 0}}),
            ("high_port", {"email": {"smtp_port": 65536}}),
            ("bad_port_str", {"email": {"smtp_port": "abc"}}),
            ("invalid_security", {"email": {"security": "tls"}}),
            ("bool_timeout", {"email": {"timeout_seconds": True}}),
            ("zero_timeout", {"email": {"timeout_seconds": 0}}),
            ("negative_timeout", {"email": {"timeout_seconds": -3}}),
            ("nan_timeout", {"email": {"timeout_seconds": float("nan")}}),
            ("inf_timeout", {"email": {"timeout_seconds": float("inf")}}),
            ("invalid_to_emails_type", {"email": {"to_emails": 123}}),
        ]
        for name, payload in invalid_cases:
            with self.subTest(name=name):
                with self.assertRaises(ValueError):
                    monitor.MonitorConfig.from_dict(payload)

    def test_resolve_email_settings_precedence_and_port465_ssl_inference(self) -> None:
        # Env fallback with port 465 infers security="ssl" and from_email falls back to username
        cfg_unset = monitor.EmailConfig(enabled=True)
        env = {
            "SMTP_HOST": "smtp.gmail.com",
            "SMTP_PORT": "465",
            "SMTP_USERNAME": "user@gmail.com",
            "SMTP_PASSWORD": "app-password-secret",
            "SMTP_TO": "dest1@exemplo.com, dest2@exemplo.com",
        }
        resolved = monitor.resolve_email_settings(cfg_unset, environ=env)
        self.assertEqual(resolved.smtp_host, "smtp.gmail.com")
        self.assertEqual(resolved.smtp_port, 465)
        self.assertEqual(resolved.security, "ssl")
        self.assertEqual(resolved.username, "user@gmail.com")
        self.assertEqual(resolved.from_email, "user@gmail.com")
        self.assertEqual(resolved.to_emails, ["dest1@exemplo.com", "dest2@exemplo.com"])
        self.assertEqual(resolved.password, "app-password-secret")

        # SMTP_FROM takes precedence over username when config.from_email is empty
        env_with_from = {**env, "SMTP_FROM": "alerts@meu-dominio.com"}
        resolved_from = monitor.resolve_email_settings(cfg_unset, environ=env_with_from)
        self.assertEqual(resolved_from.from_email, "alerts@meu-dominio.com")

        # config.json values override env vars
        cfg_override = monitor.EmailConfig(
            enabled=True,
            smtp_host="smtp.custom.local",
            smtp_port=2525,
            security="none",
            username="custom-user",
            password_env="CUSTOM_SMTP_PASS",
            from_email="noreply@custom.local",
            to_emails=["ops@custom.local"],
        )
        resolved_override = monitor.resolve_email_settings(
            cfg_override,
            environ={**env_with_from, "CUSTOM_SMTP_PASS": "custom-secret"},
        )
        self.assertEqual(resolved_override.smtp_host, "smtp.custom.local")
        self.assertEqual(resolved_override.smtp_port, 2525)
        self.assertEqual(resolved_override.security, "none")
        self.assertEqual(resolved_override.username, "custom-user")
        self.assertEqual(resolved_override.from_email, "noreply@custom.local")
        self.assertEqual(resolved_override.to_emails, ["ops@custom.local"])
        self.assertEqual(resolved_override.password, "custom-secret")

        # Invalid env SMTP_PORT / SMTP_SECURITY raise ValueError
        for bad_env in (
            {"SMTP_PORT": "not-an-int"},
            {"SMTP_PORT": "70000"},
            {"SMTP_SECURITY": "sslv3"},
        ):
            with self.subTest(bad_env=bad_env):
                with self.assertRaises(ValueError):
                    monitor.resolve_email_settings(cfg_unset, environ=bad_env)


class EmailFormattingAndSendingTests(unittest.TestCase):
    def test_format_alert_email_escaping_newlines_schemes_headers_and_no_link(self) -> None:
        msg = monitor.format_alert_email(
            chat_title='Grupo <Script>\r\nBcc: evil@attacker.com',
            public_username='canal"teste',
            matches=["<alerta>", "promo"],
            sender_name='João & "Maria"',
            message_text="Linha 1 <tag>\r\nLinha 2 & fim",
            links=monitor.TelegramLinks(
                deep_link="tg://resolve?domain=teste&post=1",
                web_link="https://t.me/teste/1",
            ),
            from_email="from@exemplo.com\r\nBcc: evil@x.com",
            to_emails=["dest@exemplo.com\nCc: bad@x.com\x00"],
            subject_prefix="[Alerta]\r\nInjected: yes",
            timestamp=datetime(2026, 12, 17, 21, 0, 0),
        )

        # Header injection stripped
        for header_name in ("From", "To", "Subject"):
            val = str(msg[header_name])
            self.assertNotIn("\r", val)
            self.assertNotIn("\n", val)
            self.assertNotIn("\x00", val)

        plain_body = msg.get_body(preferencelist=("plain",)).get_content()
        html_body = msg.get_body(preferencelist=("html",)).get_content()

        self.assertIn("Linha 1 <tag>", plain_body)
        self.assertIn("https://t.me/teste/1", plain_body)
        self.assertIn("tg://resolve?domain=teste&post=1", plain_body)

        self.assertIn("&lt;Script&gt;", html_body)
        self.assertIn("&lt;alerta&gt;", html_body)
        self.assertIn("João &amp; &quot;Maria&quot;", html_body)
        self.assertIn("Linha 1 &lt;tag&gt;<br>\nLinha 2 &amp; fim", html_body)
        self.assertIn('href="https://t.me/teste/1"', html_body)
        self.assertIn('href="tg://resolve?domain=teste&amp;post=1"', html_body)

        # Unsafe link schemes are excluded from <a href=...>, and missing links show fallback text
        msg_unsafe = monitor.format_alert_email(
            chat_title="Grupo Básico",
            public_username=None,
            matches=["promo"],
            sender_name="Ana",
            message_text="Olá",
            links=monitor.TelegramLinks(deep_link="javascript:alert(1)", web_link="data:text/html,x"),
            from_email="from@exemplo.com",
            to_emails=["dest@exemplo.com"],
        )
        html_unsafe = msg_unsafe.get_body(preferencelist=("html",)).get_content()
        self.assertNotIn("javascript:alert(1)", html_unsafe)
        self.assertNotIn("data:text/html", html_unsafe)
        self.assertIn("Sem link direto disponível para este tipo de chat.", html_unsafe)

        msg_no_link = monitor.format_alert_email(
            chat_title="Grupo Básico",
            public_username=None,
            matches=["promo"],
            sender_name="Ana",
            message_text="Olá",
            links=monitor.TelegramLinks(None, None),
            from_email="from@exemplo.com",
            to_emails=["dest@exemplo.com"],
        )
        self.assertIn(
            "Sem link direto disponível para este tipo de chat.",
            msg_no_link.get_body(preferencelist=("plain",)).get_content(),
        )

    def test_send_email_disabled_noop(self) -> None:
        cfg = monitor.EmailConfig(enabled=False)
        with patch("monitor.smtplib.SMTP") as mock_smtp:
            result = monitor.send_email_notification(
                cfg,
                chat_title="Chat",
                public_username=None,
                matches=["kw"],
                sender_name="Remetente",
                message_text="Texto",
                links=monitor.TelegramLinks(None, None),
            )
        self.assertFalse(result)
        mock_smtp.assert_not_called()

    def test_send_email_validation_failure_and_no_password_leak(self) -> None:
        validation_cases = [
            ("missing_host", monitor.EmailConfig(enabled=True, smtp_host=""), {}),
            (
                "missing_from",
                monitor.EmailConfig(enabled=True, smtp_host="smtp.x.com", to_emails=["a@x.com"]),
                {},
            ),
            (
                "missing_to",
                monitor.EmailConfig(enabled=True, smtp_host="smtp.x.com", from_email="b@x.com"),
                {},
            ),
            (
                "missing_password_for_user",
                monitor.EmailConfig(
                    enabled=True,
                    smtp_host="smtp.x.com",
                    username="u@x.com",
                    to_emails=["a@x.com"],
                ),
                {},
            ),
        ]
        for name, cfg, env in validation_cases:
            with self.subTest(name=name):
                with patch.dict(os.environ, env, clear=True):
                    with self.assertLogs("telegram_alerts", level="WARNING"):
                        self.assertFalse(
                            monitor.send_email_notification(
                                cfg,
                                chat_title="Chat",
                                public_username=None,
                                matches=["kw"],
                                sender_name="User",
                                message_text="Msg",
                                links=monitor.TelegramLinks(None, None),
                                raise_on_error=False,
                            )
                        )
                    with self.assertRaises(ValueError):
                        monitor.send_email_notification(
                            cfg,
                            chat_title="Chat",
                            public_username=None,
                            matches=["kw"],
                            sender_name="User",
                            message_text="Msg",
                            links=monitor.TelegramLinks(None, None),
                            raise_on_error=True,
                        )

    def test_send_email_starttls_ssl_none_and_error_isolation(self) -> None:
        base_kwargs = {
            "chat_title": "Ofertas",
            "public_username": "ofertas_br",
            "matches": ["mac"],
            "sender_name": "Bot",
            "message_text": "Promoção Mac",
            "links": monitor.TelegramLinks("tg://resolve?domain=ofertas_br&post=1", "https://t.me/ofertas_br/1"),
        }
        secret = "super-secret-app-password-123"
        env = {"SMTP_PASSWORD": secret}

        # STARTTLS
        cfg_starttls = monitor.EmailConfig(
            enabled=True,
            smtp_host="smtp.gmail.com",
            smtp_port=587,
            security="starttls",
            username="u@gmail.com",
            from_email="u@gmail.com",
            to_emails=["dest@exemplo.com"],
        )
        with (
            patch.dict(os.environ, env, clear=True),
            patch("monitor.smtplib.SMTP") as mock_smtp,
        ):
            server = mock_smtp.return_value.__enter__.return_value
            ok = monitor.send_email_notification(cfg_starttls, **base_kwargs)
        self.assertTrue(ok)
        mock_smtp.assert_called_once_with("smtp.gmail.com", 587, timeout=15.0)
        self.assertEqual(server.ehlo.call_count, 2)
        server.starttls.assert_called_once()
        server.login.assert_called_once_with("u@gmail.com", secret)
        server.send_message.assert_called_once()

        # SSL
        cfg_ssl = monitor.EmailConfig(
            enabled=True,
            smtp_host="smtp.mail.me.com",
            smtp_port=465,
            security="ssl",
            username="u@icloud.com",
            from_email="u@icloud.com",
            to_emails=["dest@exemplo.com"],
        )
        with (
            patch.dict(os.environ, env, clear=True),
            patch("monitor.smtplib.SMTP_SSL") as mock_smtp_ssl,
        ):
            server_ssl = mock_smtp_ssl.return_value.__enter__.return_value
            ok_ssl = monitor.send_email_notification(cfg_ssl, **base_kwargs)
        self.assertTrue(ok_ssl)
        mock_smtp_ssl.assert_called_once()
        server_ssl.login.assert_called_once_with("u@icloud.com", secret)
        server_ssl.send_message.assert_called_once()

        # NONE (local relay without auth)
        cfg_none = monitor.EmailConfig(
            enabled=True,
            smtp_host="localhost",
            smtp_port=25,
            security="none",
            username="",
            from_email="alerts@localhost",
            to_emails=["dest@exemplo.com"],
        )
        with (
            patch.dict(os.environ, {}, clear=True),
            patch("monitor.smtplib.SMTP") as mock_smtp_none,
        ):
            server_none = mock_smtp_none.return_value.__enter__.return_value
            ok_none = monitor.send_email_notification(cfg_none, **base_kwargs)
        self.assertTrue(ok_none)
        server_none.ehlo.assert_called_once()
        server_none.starttls.assert_not_called()
        server_none.login.assert_not_called()
        server_none.send_message.assert_called_once()

        # Exception isolation & secret redaction in logs
        for exc in (
            smtplib.SMTPAuthenticationError(535, b"Auth failed"),
            ssl.SSLError("TLS handshake failed"),
            OSError("Network unreachable"),
        ):
            with (
                patch.dict(os.environ, env, clear=True),
                patch("monitor.smtplib.SMTP") as mock_smtp_err,
            ):
                server_err = mock_smtp_err.return_value.__enter__.return_value
                server_err.login.side_effect = exc
                with self.assertLogs("telegram_alerts", level="WARNING") as cm:
                    res = monitor.send_email_notification(cfg_starttls, raise_on_error=False, **base_kwargs)
                self.assertFalse(res)
                self.assertFalse(any(secret in line for line in cm.output))

                with self.assertRaises(type(exc)):
                    monitor.send_email_notification(cfg_starttls, raise_on_error=True, **base_kwargs)

    def test_cli_test_email_scenarios(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_path = Path(tmpdir)
            missing_cfg = tmp_path / "missing_config.json"
            valid_cfg = tmp_path / "config.json"
            valid_cfg.write_text(
                json.dumps({"keywords": ["teste"], "email": {"enabled": False}}),
                encoding="utf-8",
            )
            bad_cfg = tmp_path / "bad_config.json"
            bad_cfg.write_text("{json invalido", encoding="utf-8")

            env = {
                "SMTP_HOST": "smtp.exemplo.com",
                "SMTP_PORT": "587",
                "SMTP_USERNAME": "bot@exemplo.com",
                "SMTP_PASSWORD": "secret",
                "SMTP_TO": "destino@exemplo.com",
            }

            # Missing config.json falls back to MonitorConfig() + .env and succeeds
            out = io.StringIO()
            with (
                patch("monitor.load_env_file"),
                patch.dict(os.environ, env, clear=True),
                patch("monitor.smtplib.SMTP") as mock_smtp,
                patch("sys.stdout", out),
            ):
                rc = monitor.main(["--config", str(missing_cfg), "--test-email"])
            self.assertEqual(rc, 0)
            mock_smtp.return_value.__enter__.return_value.send_message.assert_called_once()

            # Valid config with email.enabled=False still tests email
            out2 = io.StringIO()
            with (
                patch("monitor.load_env_file"),
                patch.dict(os.environ, env, clear=True),
                patch("monitor.smtplib.SMTP"),
                patch("sys.stdout", out2),
            ):
                rc2 = monitor.main(["--config", str(valid_cfg), "--test-email"])
            self.assertEqual(rc2, 0)

            # Malformed config.json returns 1
            out3 = io.StringIO()
            with (
                patch("monitor.load_env_file"),
                patch("sys.stdout", out3),
            ):
                rc3 = monitor.main(["--config", str(bad_cfg), "--test-email"])
            self.assertEqual(rc3, 1)

            # SMTP error returns 1
            out4 = io.StringIO()
            with (
                patch("monitor.load_env_file"),
                patch.dict(os.environ, env, clear=True),
                patch("monitor.smtplib.SMTP", side_effect=OSError("connect failed")),
                patch("sys.stdout", out4),
            ):
                rc4 = monitor.main(["--config", str(missing_cfg), "--test-email"])
            self.assertEqual(rc4, 1)


class DispatchAlertTests(unittest.IsolatedAsyncioTestCase):
    async def test_dispatch_alert_email_disabled_and_basic_chat(self) -> None:
        cfg = monitor.MonitorConfig(sound="Glass", email=monitor.EmailConfig(enabled=False))
        chat = make_basic_chat(chat_id=900, title="Grupo Básico")
        sender = User(id=10, first_name="Carlos")
        orig_log_alert = monitor.log_alert

        with tempfile.TemporaryDirectory() as tmpdir:
            log_file = Path(tmpdir) / "alerts.log"
            with (
                patch(
                    "monitor.log_alert",
                    side_effect=lambda **kw: orig_log_alert(**{**kw, "log_path": log_file}),
                ),
                patch("monitor.send_macos_notification") as mock_notify,
                patch("monitor.send_email_notification") as mock_email,
            ):
                links = await monitor.dispatch_alert(
                    config=cfg,
                    chat=chat,
                    sender=sender,
                    message_text="Promoção aqui",
                    message_id=55,
                    matches=["promoção"],
                )

            self.assertEqual(links, monitor.TelegramLinks(None, None))
            mock_notify.assert_called_once()
            self.assertIsNone(mock_notify.call_args.kwargs["open_url"])
            mock_email.assert_not_called()
            self.assertTrue(log_file.exists())
            self.assertIn("link=-", log_file.read_text(encoding="utf-8"))

    async def test_dispatch_alert_runs_macos_and_log_even_when_email_fails(self) -> None:
        cfg = monitor.MonitorConfig(
            sound="Glass",
            email=monitor.EmailConfig(enabled=True, smtp_host="smtp.exemplo.com"),
        )
        chat = make_channel(chat_id=777, title="Canal Ofertas", username="ofertas_br", megagroup=True)
        sender = User(id=11, first_name="Julia")
        pending_tasks: set[asyncio.Task[object]] = set()
        sem = asyncio.Semaphore(2)
        orig_log_alert = monitor.log_alert

        with tempfile.TemporaryDirectory() as tmpdir:
            log_file = Path(tmpdir) / "alerts.log"
            with (
                patch(
                    "monitor.log_alert",
                    side_effect=lambda **kw: orig_log_alert(**{**kw, "log_path": log_file}),
                ),
                patch("monitor.send_macos_notification") as mock_notify,
                patch("monitor.send_email_notification", side_effect=RuntimeError("boom")) as mock_email,
            ):
                with self.assertLogs("telegram_alerts", level="WARNING"):
                    links = await monitor.dispatch_alert(
                        config=cfg,
                        chat=chat,
                        sender=sender,
                        message_text="Oferta notebook",
                        message_id=123,
                        matches=["notebook"],
                        email_semaphore=sem,
                        pending_tasks=pending_tasks,
                    )
                    if pending_tasks:
                        await asyncio.gather(*list(pending_tasks))

            self.assertEqual(links.deep_link, "tg://resolve?domain=ofertas_br&post=123")
            self.assertEqual(links.web_link, "https://t.me/ofertas_br/123")
            mock_notify.assert_called_once()
            self.assertEqual(mock_notify.call_args.kwargs["open_url"], "tg://resolve?domain=ofertas_br&post=123")
            mock_email.assert_called_once()
            self.assertEqual(len(pending_tasks), 0)
            self.assertIn("https://t.me/ofertas_br/123", log_file.read_text(encoding="utf-8"))

    async def test_dispatch_alert_email_enabled_succeeds(self) -> None:
        cfg = monitor.MonitorConfig(
            sound="Glass",
            email=monitor.EmailConfig(enabled=True, smtp_host="smtp.exemplo.com"),
        )
        chat = make_channel(chat_id=888, title="Grupo Tech", username="grupotech", megagroup=True)
        sender = User(id=12, first_name="Lucas")
        pending_tasks: set[asyncio.Task[object]] = set()
        sem = asyncio.Semaphore(2)
        orig_log_alert = monitor.log_alert

        with tempfile.TemporaryDirectory() as tmpdir:
            log_file = Path(tmpdir) / "alerts.log"
            with (
                patch(
                    "monitor.log_alert",
                    side_effect=lambda **kw: orig_log_alert(**{**kw, "log_path": log_file}),
                ),
                patch("monitor.send_macos_notification") as mock_notify,
                patch("monitor.send_email_notification", return_value=True) as mock_email,
            ):
                links = await monitor.dispatch_alert(
                    config=cfg,
                    chat=chat,
                    sender=sender,
                    message_text="Novo Mac",
                    message_id=45,
                    matches=["mac"],
                    email_semaphore=sem,
                    pending_tasks=pending_tasks,
                )
                if pending_tasks:
                    await asyncio.gather(*list(pending_tasks))

            self.assertEqual(links.web_link, "https://t.me/grupotech/45")
            mock_notify.assert_called_once()
            mock_email.assert_called_once()
            self.assertEqual(len(pending_tasks), 0)
            self.assertIn("https://t.me/grupotech/45", log_file.read_text(encoding="utf-8"))

    async def test_no_email_flag_disables_email_only(self) -> None:
        from dataclasses import replace

        cfg = monitor.MonitorConfig(
            sound="Glass",
            email=monitor.EmailConfig(enabled=True, smtp_host="smtp.exemplo.com"),
        )
        effective_cfg = replace(cfg, email=replace(cfg.email, enabled=False))
        chat = make_channel(chat_id=888, title="Grupo Tech", username="grupotech", megagroup=True)
        sender = User(id=12, first_name="Lucas")
        orig_log_alert = monitor.log_alert

        with tempfile.TemporaryDirectory() as tmpdir:
            log_file = Path(tmpdir) / "alerts.log"
            with (
                patch(
                    "monitor.log_alert",
                    side_effect=lambda **kw: orig_log_alert(**{**kw, "log_path": log_file}),
                ),
                patch("monitor.send_macos_notification") as mock_notify,
                patch("monitor.send_email_notification") as mock_email,
            ):
                await monitor.dispatch_alert(
                    config=effective_cfg,
                    chat=chat,
                    sender=sender,
                    message_text="Novo Mac",
                    message_id=46,
                    matches=["mac"],
                )
            mock_notify.assert_called_once()
            mock_email.assert_not_called()


class NoEmailCliTests(unittest.TestCase):
    def test_no_email_flag_forwarded_to_run_monitor(self) -> None:
        self.assertFalse(monitor.build_arg_parser().parse_args([]).no_email)
        self.assertTrue(monitor.build_arg_parser().parse_args(["--no-email"]).no_email)

        async def fake_run_monitor(cfg_path, *, disable_email=False):
            return 0 if disable_email else 2

        with patch("monitor.run_monitor", side_effect=fake_run_monitor) as mock_run_monitor:
            rc = monitor.main(["--no-email"])
        self.assertEqual(rc, 0)
        mock_run_monitor.assert_called_once()
        self.assertTrue(mock_run_monitor.call_args.kwargs.get("disable_email"))


if __name__ == "__main__":
    unittest.main()

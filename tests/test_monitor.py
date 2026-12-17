"""Testes unitários para o monitor de palavras-chave do Telegram."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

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
    def test_sanitize_notification_text(self) -> None:
        raw = 'Linha 1\n\tLinha 2 com "aspas" e \\ barra'
        sanitized = monitor.sanitize_notification_text(raw, max_length=25)
        self.assertEqual(sanitized, 'Linha 1 Linha 2 com "asp…')

    @patch("monitor.subprocess.run")
    def test_send_macos_notification_with_and_without_sound(self, mock_run) -> None:
        mock_run.return_value.returncode = 0
        mock_run.return_value.stderr = ""

        monitor.send_macos_notification("Título", "Subtítulo", 'Msg "segura"', sound="Glass")
        cmd = mock_run.call_args[0][0]
        self.assertEqual(cmd[0], "/usr/bin/osascript")
        self.assertIn("--", cmd)
        idx = cmd.index("--")
        self.assertEqual(cmd[idx + 1 :], ["Título", "Subtítulo", 'Msg "segura"', "Glass"])

        mock_run.reset_mock()
        monitor.send_macos_notification("Título", "Subtítulo", "Sem som", sound="")
        cmd_no_sound = mock_run.call_args[0][0]
        idx2 = cmd_no_sound.index("--")
        self.assertEqual(cmd_no_sound[idx2 + 1 :], ["Título", "Subtítulo", "Sem som"])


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


if __name__ == "__main__":
    unittest.main()

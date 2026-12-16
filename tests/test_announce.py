import os
from unittest import mock

from tests.helpers import AutomatorTestCase


class AnnounceTest(AutomatorTestCase):
    def test_without_kuro_goes_to_own_telegram(self):
        from automator.notify.announce import announce
        announce("folder_created", "📁 Carpeta nueva: <b>X</b>", name="X")
        self.assertEqual(self.sent, ["📁 Carpeta nueva: <b>X</b>"])

    def test_with_kuro_goes_to_its_outbox_with_user_paths(self):
        from automator.notify.announce import announce
        from automator.pipeline.jobs import ADMIN_JOB, JobTracker
        os.environ["REQUESTER_CALLBACK_URL"] = "http://kuro.invalid/events"
        path = f"{self.root}/Anime/X/07.mkv"
        announce("episode_done", f"✅ guardado en {path}", name="X", ep=7, path=path)
        self.assertEqual(self.sent, [])
        item = JobTracker().outbox._items[-1]
        self.assertEqual((item["job_id"], item["event"], item["name"], item["ep"]), (ADMIN_JOB, "episode_done", "X", 7))
        self.assertNotIn(str(self.root), item["path"] + item["text"])     # como lo ve el usuario
        self.assertIn("Anime/X/07.mkv", item["path"])

    def test_can_be_turned_off(self):
        from automator.notify.announce import announce
        os.environ["REQUESTER_CALLBACK_URL"] = "http://kuro.invalid/events"
        announce("x", "por Telegram", {**self.cfg, "notify_via_kuro": False})
        self.assertEqual(self.sent, ["por Telegram"])

    def test_undelivered_notice_falls_back_to_telegram(self):
        import time
        from automator.pipeline.jobs import CallbackSender, JobTracker
        os.environ["REQUESTER_CALLBACK_URL"] = "http://kuro.invalid/events"
        JobTracker().admin_notice("folder_created", "📁 Carpeta nueva: <b>X</b>", name="X")
        JobTracker().outbox._items[-1]["_queued_at"] = time.time() - 49 * 3600
        with mock.patch.object(CallbackSender, "_deliver", return_value=False):
            CallbackSender().step()
        self.assertEqual(self.sent, ["📁 Carpeta nueva: <b>X</b>"])
        self.assertEqual(len(JobTracker().outbox), 0)


class ReportTest(AutomatorTestCase):
    def test_episode_done_for_admin_carries_path_and_progress(self):
        from automator.pipeline.jobs import JobTracker
        from automator.pipeline.reporting import report
        os.environ["REQUESTER_CALLBACK_URL"] = "http://kuro.invalid/events"
        item = self.item("Serie", 3)
        calls = []
        def block():
            calls.append(1)
            return "\nresumen"
        import functools
        once = functools.cache(block)
        self.assertFalse(report(item, "episode_done", lambda: f"✅ ok{once()}",
                                admin=lambda: {"path": "/x", "progress_html": once()}, source="site"))
        sent = JobTracker().outbox._items[-1]
        self.assertEqual((sent["name"], sent["ep"], sent["movie"], sent["source"], sent["progress_html"]),
                         ("Serie", 3, False, "site", "\nresumen"))
        self.assertEqual(sent["text"], "✅ ok\nresumen")
        self.assertEqual(len(calls), 1)   # el resumen (con efectos) se calcula una sola vez


class SiteSuffixHiddenTest(AutomatorTestCase):
    """El sufijo de la web («- Web de Anime» en las pruebas) no se ve en avisos, Kuro ni logs."""

    def test_hide_site_suffix(self):
        from automator.core.site import hide_site_suffix
        self.assertEqual(hide_site_suffix("✅ <b>Uno - Web de Anime</b> - Capítulo 01"), "✅ <b>Uno</b> - Capítulo 01")
        self.assertEqual(hide_site_suffix("sin sufijo"), "sin sufijo")
        self.assertEqual(hide_site_suffix("X - Web de Anime", {"site_title_suffix": ""}), "X - Web de Anime")

    def test_telegram_messages(self):
        from automator.notify.telegram import TelegramApi
        self.assertEqual(TelegramApi._message_params("⏳ <b>Uno - Web de Anime</b>")["text"], "⏳ <b>Uno</b>")

    def test_events_for_kuro(self):
        from automator.pipeline.jobs import JobTracker
        os.environ["REQUESTER_CALLBACK_URL"] = "http://kuro.invalid/events"
        JobTracker().admin_notice("folder_created", "📁 <b>Uno</b> (de «Uno - Web de Anime»)",
                                  name="Uno", title="Uno - Web de Anime")
        item = JobTracker().outbox._items[-1]
        self.assertEqual((item["title"], item["text"]), ("Uno", "📁 <b>Uno</b> (de «Uno»)"))

    def test_logs(self):
        import logging
        from automator.bootstrap import HideSiteSuffix
        record = logging.LogRecord("anime-automator", logging.INFO, __file__, 1,
                                   "Procesando %s capítulo %s", ("Uno - Web de Anime", 3), None)
        HideSiteSuffix().filter(record)
        self.assertEqual(record.getMessage(), "Procesando Uno capítulo 3")

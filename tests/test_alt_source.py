import hashlib
import hmac
import json
import shutil
import subprocess
import time
from unittest import mock

import requests

from tests.helpers import AutomatorTestCase

PASTE = "https://www.alt.example/paste/5836036/"
LINK = "https://download1523.mediafire.com/abc/9ur1/Serie%20-%2001.rar"
ALT_CFG = {"alt_site": {"hosts": "alt.example", "intake": {"secret": "s3cr3t", "port": 5001}}}

PASTE_HTML = """<html><body><h1>Tsuihou sareta Cheat Fuyo Majutsushi</h1>
<h3>Contraseña:alt.example</h3>
<div class="box" id="qlt-ligero"><h3>Ligero</h3><div class="ep"><span>01</span></div></div>
<div class="box" id="qlt-1080"><h3>1080p</h3>
  <div class="ep"><span>01</span><a class="mediafire" href="/paste/gato/x">MF</a></div>
  <div class="ep"><span>02</span></div></div></body></html>"""


class AltPasteTest(AutomatorTestCase):
    def test_parse(self):
        from automator.sources.alt_site import AltPaste
        p = AltPaste.parse(PASTE, PASTE_HTML)
        self.assertEqual((p.title, p.password, p.qualities),
                         ("Tsuihou sareta Cheat Fuyo Majutsushi", "alt.example", {"Ligero": [1], "1080p": [1, 2]}))

    def test_hosts_from_config(self):
        from automator.sources.alt_site import is_alt_url
        cfg = {**self.cfg, **ALT_CFG}
        self.assertTrue(is_alt_url(PASTE, cfg))
        self.assertFalse(is_alt_url("https://alt.example.evil.com/paste/1", cfg))


class ValidateTest(AutomatorTestCase):
    def cfg2(self):
        return {**self.cfg, **ALT_CFG}

    def test_good_payload(self):
        from automator.intake import validate
        paste, links = validate({"paste_url": PASTE, "items": [{"ep": 2, "url": LINK}, {"ep": 1, "url": LINK},
                                                               {"ep": 12, "url": ""}]}, self.cfg2())
        self.assertEqual((paste, [ep for ep, _ in links]), (PASTE, [1, 2]))   # el 12, sin enlace: fuera

    def test_rejects(self):
        from automator.intake import MAX_ITEMS, validate
        bad = [
            {"paste_url": "https://otra.example/paste/1", "items": [{"ep": 1, "url": LINK}]},
            {"paste_url": PASTE, "items": [{"ep": 1, "url": "http://169.254.169.254/latest/meta-data"}]},
            {"paste_url": PASTE, "items": [{"ep": 1, "url": "https://download1.mediafire.com.evil.com/x"}]},
            {"paste_url": PASTE, "items": [{"ep": "1", "url": LINK}]},
            {"paste_url": PASTE, "items": [{"ep": True, "url": LINK}]},
            {"paste_url": PASTE, "items": [{"ep": 1, "url": LINK}] * (MAX_ITEMS + 1)},
            {"paste_url": PASTE, "items": []},
            ["no", "es", "un", "objeto"],
        ]
        for payload in bad:
            with self.subTest(payload=str(payload)[:60]), self.assertRaises(ValueError):
                validate(payload, self.cfg2())


def sign(secret: str, body: bytes, ts: int | None = None) -> dict:
    ts = int(time.time()) if ts is None else ts
    sig = hmac.new(secret.encode(), f"{ts}.".encode() + body, hashlib.sha256).hexdigest()
    return {"X-Intake-Time": str(ts), "X-Intake-Signature": sig, "Content-Type": "application/json"}


class GuardTest(AutomatorTestCase):
    def test_signature_freshness_and_replay(self):
        from automator.intake import MAX_SKEW, Guard
        g, now, body = Guard(), time.time(), b'{"a":1}'
        h = sign("k", body, int(now))
        self.assertIsNone(g.signature_ok("k", h["X-Intake-Time"], h["X-Intake-Signature"], body, now))
        self.assertEqual(g.signature_ok("k", h["X-Intake-Time"], h["X-Intake-Signature"], body, now), "firma repetida")
        old = sign("k", body, int(now) - MAX_SKEW - 5)
        self.assertEqual(g.signature_ok("k", old["X-Intake-Time"], old["X-Intake-Signature"], body, now),
                         "hora fuera de margen")
        other = sign("otro", body, int(now))
        self.assertEqual(g.signature_ok("k", other["X-Intake-Time"], other["X-Intake-Signature"], body, now),
                         "firma incorrecta")
        tampered = sign("k", body, int(now))
        self.assertEqual(g.signature_ok("k", tampered["X-Intake-Time"], tampered["X-Intake-Signature"],
                                        b'{"a":2}', now), "firma incorrecta")
        self.assertEqual(g.signature_ok("", h["X-Intake-Time"], h["X-Intake-Signature"], body, now),
                         "sin secreto configurado")

    def test_rate_limit(self):
        from automator.intake import RATE_LIMIT, Guard
        g, now = Guard(), time.time()
        self.assertTrue(all(g.rate_ok("1.2.3.4", now) for _ in range(RATE_LIMIT)))
        self.assertFalse(g.rate_ok("1.2.3.4", now))
        self.assertTrue(g.rate_ok("5.6.7.8", now))
        self.assertTrue(g.rate_ok("1.2.3.4", now + 61))


class IntakeApiTest(AutomatorTestCase):
    def setUp(self):
        super().setUp()
        self.cfg_alt = {**self.cfg, **ALT_CFG}
        p = mock.patch("automator.intake.load_config", return_value=self.cfg_alt)
        p.start()
        self.addCleanup(p.stop)
        from automator.intake import create_app
        self.client = create_app().test_client()

    def post(self, payload, headers=None):
        body = json.dumps(payload).encode()
        return self.client.post("/alt/links", data=body, headers=headers if headers is not None else sign("s3cr3t", body))

    def test_signed_request_enqueues_what_is_missing(self):
        from automator.pipeline.work_queue import WorkQueue
        from automator.sources.alt_site import AltPaste
        folder = self.root / "Anime" / "Tsuihou"
        folder.mkdir(parents=True)
        (folder / "01.mkv").write_bytes(b"x")
        paste = AltPaste.parse(PASTE, PASTE_HTML)
        with mock.patch("automator.intake.AltPaste.fetch", return_value=paste), \
             mock.patch("automator.intake.Library.resolve", return_value=(folder, "Tsuihou", False)), \
             mock.patch.object(WorkQueue, "put") as put:
            r = self.post({"paste_url": PASTE, "items": [{"ep": 1, "url": LINK}, {"ep": 2, "url": LINK}],
                           "title": "¡ignorado!"})
        data = r.get_json()
        self.assertEqual((r.status_code, data["queued"], data["already"]), (200, [2], [1]))
        item = put.call_args.args[0]
        self.assertEqual((item.title, item.target["source"], item.target["password"], item.url),
                         ("Tsuihou sareta Cheat Fuyo Majutsushi", "alt", "alt.example", LINK))
        self.assertTrue(any("Fuente alternativa" in m for m in self.sent))

    def test_unsigned_or_invalid(self):
        self.assertEqual(self.post({"paste_url": PASTE, "items": []}, headers={}).status_code, 401)
        bad = self.post({"paste_url": "https://otra.example/paste/1", "items": [{"ep": 1, "url": LINK}]})
        self.assertEqual(bad.status_code, 400)

    def test_only_this_route_exists(self):
        self.assertEqual(self.client.get("/health").status_code, 404)
        self.assertEqual(self.client.post("/download", json={}).status_code, 404)
        self.assertEqual(self.client.get("/alt/links").status_code, 404)

    def test_body_too_big(self):
        r = self.client.post("/alt/links", data=b"x" * (70 * 1024), headers={"Content-Type": "application/json"})
        self.assertEqual(r.status_code, 413)


class ArchiveSourceTest(AutomatorTestCase):
    def test_extracts_biggest_video_with_password(self):
        if not shutil.which("7zz"):
            self.skipTest("sin 7zz")
        from automator.pipeline.processing import ArchiveSource
        src = self.root / "src"
        src.mkdir()
        (src / "Serie - 01.mkv").write_bytes(b"v" * 5000)
        (src / "muestra.mkv").write_bytes(b"v" * 10)
        (src / "leeme.txt").write_text("hola")
        archive = self.root / "cap.7z"
        subprocess.run(["7zz", "a", "-pclave", "-mhe=on", str(archive), str(src / "*")], check=True,
                       capture_output=True)
        item = self.item("Serie", 1, url=LINK, source="alt", password="clave")

        def fake_download(cfg, it, dest, headers):
            shutil.copy(archive, dest)
        with mock.patch.object(ArchiveSource, "download", side_effect=fake_download):
            raw = ArchiveSource().fetch(self.cfg, item)
        self.assertEqual(raw.read_bytes(), b"v" * 5000)
        self.assertEqual(sorted(p.name for p in (self.root / "tmp").iterdir()), ["raw_Serie_1.mkv"])  # sin restos

    def test_wrong_password_is_a_content_error(self):
        if not shutil.which("7zz"):
            self.skipTest("sin 7zz")
        from automator.core.errors import SourceContentError
        from automator.pipeline.processing import ArchiveSource
        (self.root / "v.mkv").write_bytes(b"v" * 100)
        archive = self.root / "cap.7z"
        subprocess.run(["7zz", "a", "-pbuena", "-mhe=on", str(archive), str(self.root / "v.mkv")], check=True,
                       capture_output=True)
        item = self.item("Serie", 1, url=LINK, source="alt", password="mala")
        with mock.patch.object(ArchiveSource, "download", side_effect=lambda c, i, d, h: shutil.copy(archive, d)):
            with self.assertRaises(SourceContentError):
                ArchiveSource().fetch(self.cfg, item)


class AltFailureTest(AutomatorTestCase):
    def ctx(self, exc, attempt=1):
        from automator.pipeline.failures import FailureContext
        item = self.item("Serie", 3, url=LINK, source="alt")
        return FailureContext(self.cfg, item.evolve(attempt=attempt), exc)

    def http(self, code):
        resp = requests.Response()
        resp.status_code = code
        return requests.HTTPError(f"{code}", response=resp)

    def test_source_for_alt(self):
        from automator.pipeline.processing import ArchiveSource, source_for
        self.assertIsInstance(source_for(self.cfg, self.item("S", 1, url=LINK, source="alt")), ArchiveSource)

    def test_expired_link_gives_up_with_hint(self):
        from automator.pipeline.failures import RELEASED, handle_failure
        self.assertEqual(handle_failure(self.ctx(self.http(410))), RELEASED)
        self.assertTrue(any("volver a recoger" in m or "vuelve a recoger" in m for m in self.sent))

    def test_network_cut_is_retried_a_few_times(self):
        from automator.pipeline.failures import HELD, RELEASED, handle_failure
        from automator.pipeline.retries import RetryScheduler
        cut = requests.ConnectionError("cortado")
        with mock.patch.object(RetryScheduler, "schedule") as schedule:
            self.assertEqual(handle_failure(self.ctx(cut, attempt=1)), HELD)
            self.assertEqual(handle_failure(self.ctx(cut, attempt=3)), RELEASED)
        schedule.assert_called_once()

    def test_never_goes_to_drive_or_nyaa(self):
        from automator.pipeline.failures import handle_failure
        from automator.pipeline.work_queue import WorkQueue
        with mock.patch.object(WorkQueue, "put") as put, \
             mock.patch("automator.pipeline.torrents.NyaaFallback.try_start") as nyaa:
            handle_failure(self.ctx(self.http(404)))
        put.assert_not_called()
        nyaa.assert_not_called()


class FolderTitleTest(AutomatorTestCase):
    def test_long_novel_subtitle_matches_the_existing_folder(self):
        from automator.intake import folder_title
        (self.root / "Anime" / "Tsuihou Sareta Cheat Fuyo Majutsushi wa Kimama na Second Life wo Ouka Suru").mkdir()
        long = ("Tsuihou sareta Cheat Fuyo Majutsushi wa Kimama na Second Life wo Ouka suru. Ore wa Buki dake ja "
                "Naku, Arayuru Mono ni «Kyouka Point» wo Fuyo Dekiru shi, Nokotta Hitotachi Daijoubu?")
        self.assertEqual(folder_title(self.cfg, long),
                         "Tsuihou sareta Cheat Fuyo Majutsushi wa Kimama na Second Life wo Ouka suru")

    def test_new_anime_keeps_its_title(self):
        from automator.intake import folder_title
        self.assertEqual(folder_title(self.cfg, "Serie Nueva: Subtítulo"), "Serie Nueva: Subtítulo")

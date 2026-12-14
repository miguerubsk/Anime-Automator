from unittest import mock

from tests.helpers import AutomatorTestCase

CFG = {"spain_keywords": ["españa", "castellano"], "latino_keywords": ["latino", "es-419"]}


def track(num, kind, lang="", default=False, forced=False, name=""):
    return {"id": num - 1, "type": kind, "properties": {"number": num, "language": lang, "track_name": name,
                                                        "default_track": default, "forced_track": forced}}


def info(*tracks):
    return {"tracks": [track(1, "video"), *tracks]}


class PlanTest(AutomatorTestCase):
    def plan(self, *tracks):
        from automator.library.defaults import plan_flags
        return plan_flags(info(*tracks), CFG)

    def test_spanish_audio_by_default_is_fixed(self):
        p = self.plan(track(2, "audio", "spa", default=True), track(3, "audio", "jpn"),
                      track(4, "subtitles", "spa", default=True))
        self.assertEqual(sorted(p.changes), [(2, "default_track", 0), (3, "default_track", 1)])
        self.assertEqual(sorted(p.issues), ["audio", "order"])   # además, el doblaje va delante

    def test_forced_dub_and_wrong_sub(self):
        p = self.plan(track(2, "audio", "jpn", default=True), track(3, "audio", "spa", forced=True),
                      track(4, "subtitles", "spa", name="Latino", default=True), track(5, "subtitles", "spa"))
        self.assertIn((3, "forced_track", 0), p.changes)
        self.assertIn((4, "default_track", 0), p.changes)   # España > latino
        self.assertIn((5, "default_track", 1), p.changes)
        self.assertEqual(sorted(p.issues), ["audio", "subs"])

    def test_untagged_japanese_next_to_tagged_dub(self):
        p = self.plan(track(2, "audio", "spa", default=True), track(3, "audio", "und"))
        self.assertIn((3, "default_track", 1), p.changes)

    def test_good_or_dub_only_files_are_left_alone(self):
        good = self.plan(track(2, "audio", "jpn", default=True), track(3, "audio", "spa"),
                         track(4, "subtitles", "spa", default=True))
        self.assertEqual(good.changes, [])
        dub_only = self.plan(track(2, "audio", "spa", default=True))
        self.assertEqual(dub_only.changes, [])

    def test_mkvpropedit_command(self):
        from automator.library.defaults import FlagPlan, apply_plan
        plan = FlagPlan([(2, "default_track", 0), (3, "default_track", 1), (2, "forced_track", 0)])
        with mock.patch("automator.library.defaults.subprocess.run",
                        return_value=mock.Mock(returncode=0, stdout="", stderr="")) as run:
            apply_plan("/x/01.mkv", plan)
        self.assertEqual(run.call_args.args[0], [
            "mkvpropedit", "/x/01.mkv",
            "--edit", "track:@2", "--set", "flag-default=0", "--set", "flag-forced=0",
            "--edit", "track:@3", "--set", "flag-default=1"])


class ScanAndFixTest(AutomatorTestCase):
    def setUp(self):
        super().setUp()
        self.anime = self.root / "Anime"
        self.files = {}
        for rel, bad in (("Uno/01.mkv", True), ("Uno/Temporada 2/03.mkv", True), ("Dos/01.mkv", False),
                         ("PELICULAS/Peli.mkv", True)):
            p = self.anime / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(b"x")
            self.files[str(p)] = bad

    def fake_info(self, path):
        if self.files[str(path)]:   # doblaje delante y por defecto
            return info(track(2, "audio", "spa", default=True), track(3, "audio", "jpn"))
        return info(track(2, "audio", "jpn", default=True), track(3, "audio", "spa"))

    def run_task(self, start, *args):
        """Ejecuta el trabajo en este hilo (sin esperar a uno de fondo)."""
        from automator.library.defaults import LibraryDefaults
        ld = LibraryDefaults()
        with mock.patch("automator.library.defaults.threading.Thread") as thread:
            self.assertTrue(getattr(ld, start)(*args))
            target, targs = thread.call_args.kwargs["args"][0], thread.call_args.kwargs["args"][1:]
        ld._run(target, *targs)
        return ld

    def test_scan_groups_by_anime_and_fix_selected(self):
        from automator.library.defaults import LibraryDefaults, group_id
        with mock.patch("automator.library.defaults.NasShell.configured", new=False), \
             mock.patch("automator.library.defaults.mkv_track_info", side_effect=self.fake_info):
            ld = self.run_task("start_scan")
        view = ld.overview()
        self.assertEqual([(g["name"], g["files"]) for g in view["groups"]], [("PELICULAS/Peli", 1), ("Uno", 2)])
        self.assertEqual((view["checked_files"], view["bad_files"]), (4, 3))
        self.assertTrue(any("3</b> archivos de <b>2</b>" in m for m in self.sent))

        def fixed(path, *args):
            self.files[path] = False
        with mock.patch("automator.library.defaults.reorder_file", side_effect=fixed) as reorder, \
             mock.patch("automator.library.defaults.mkv_track_info", side_effect=self.fake_info):
            self.run_task("start_fix", [group_id("Uno")])
        self.assertEqual(sorted(c.args[0] for c in reorder.call_args_list),
                         sorted(p for p in self.files if "/Uno/" in p))
        self.assertEqual([g["name"] for g in LibraryDefaults().groups()], ["PELICULAS/Peli"])

    def test_rescan_only_reads_changed_files(self):
        with mock.patch("automator.library.defaults.NasShell.configured", new=False), \
             mock.patch("automator.library.defaults.mkv_track_info", side_effect=self.fake_info) as probe:
            self.run_task("start_scan")
            first = probe.call_count
            self.run_task("start_scan")
        self.assertEqual((first, probe.call_count), (4, 4))

    def test_one_task_at_a_time(self):
        from automator.library.defaults import LibraryDefaults
        ld = LibraryDefaults()
        with mock.patch("automator.library.defaults.threading.Thread"):
            self.assertTrue(ld.start_scan())
            self.assertFalse(ld.start_fix(["x"]))


class DefaultsApiTest(AutomatorTestCase):
    def test_scan_and_fix_endpoints(self):
        import os
        from automator.web import create_app
        os.environ["REQUESTER_CALLBACK_SECRET"] = "s"
        c, h = create_app().test_client(), {"X-Callback-Secret": "s"}
        self.assertEqual(c.get("/library/defaults").status_code, 401)
        self.assertEqual(c.get("/library/defaults", headers=h).get_json()["status"], "idle")
        with mock.patch("automator.library.defaults.threading.Thread"):
            r = c.post("/library/defaults/scan", json={}, headers=h).get_json()
            self.assertEqual((r["result"], r["status"]), ("started", "running"))
            busy = c.post("/library/defaults/fix", json={"ids": ["abc"]}, headers=h).get_json()
            self.assertEqual(busy["result"], "busy")
        self.assertEqual(c.post("/library/defaults/fix", json={}, headers=h).status_code, 400)


class OrderTest(AutomatorTestCase):
    """Elfen Lied: las marcas bien, pero el doblaje delante del japonés."""

    ELFEN = info(track(2, "audio", "spa"), track(3, "audio", "jpn", default=True),
                 track(4, "subtitles", "spa", default=True))

    def test_flags_ok_but_wrong_order_is_detected(self):
        from automator.library.defaults import needs_fix, plan_flags
        p = plan_flags(self.ELFEN, CFG)
        self.assertEqual((p.changes, p.issues, p.reorder), ([], ["order"], True))
        self.assertTrue(needs_fix({"changes": [], "reorder": True}))

    def test_reorder_command_keeps_everything(self):
        from automator.library.defaults import plan_flags, reorder_command
        wrong = info(track(2, "audio", "spa", default=True), track(3, "audio", "jpn"),
                     track(4, "subtitles", "spa", default=True))
        cmd = reorder_command("in.mkv", "out.mkv", wrong, plan_flags(wrong, CFG))
        self.assertEqual(cmd, ["mkvmerge", "-o", "out.mkv",
                               "--default-track-flag", "1:0", "--default-track-flag", "2:1",
                               "--track-order", "0:0,0:2,0:1,0:3", "in.mkv"])

    def test_real_file_is_reordered_in_place(self):
        """Con mkvmerge de verdad: un mkv con el español primero queda con el japonés primero."""
        import json
        import subprocess
        from automator.library.defaults import plan_flags, reorder_file
        from automator.media.mkv import mkv_track_info
        import wave
        d = self.root / "Anime" / "Elfen Lied"
        d.mkdir(parents=True, exist_ok=True)
        srt = self.root / "s.srt"
        srt.write_text("1\n00:00:00,000 --> 00:00:01,000\nHola\n")
        a = self.root / "a.wav"
        with wave.open(str(a), "wb") as w:   # 1 s de silencio
            w.setnchannels(1), w.setsampwidth(2), w.setframerate(8000), w.writeframes(b"\0\0" * 8000)
        f = d / "03.mkv"
        subprocess.run(["mkvmerge", "-q", "-o", str(f), "--language", "0:spa", "--default-track-flag", "0:0",
                        str(a), "--language", "0:jpn", "--default-track-flag", "0:1", str(a),
                        "--language", "0:spa", str(srt)], check=True)
        info_before = mkv_track_info(f)
        reorder_file(str(f), info_before, plan_flags(info_before, CFG), {**self.cfg})
        after = [(t["type"], t["properties"]["language"], t["properties"]["default_track"])
                 for t in json.loads(subprocess.run(["mkvmerge", "-J", str(f)], capture_output=True,
                                                    text=True).stdout)["tracks"]]
        self.assertEqual(after[:2], [("audio", "jpn", True), ("audio", "spa", False)])
        self.assertFalse(any(p.name.endswith(".part") for p in d.iterdir()))

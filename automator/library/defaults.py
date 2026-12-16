"""
Pistas por defecto de la biblioteca: audio japonés y subtítulos en español.

Si un archivo tiene audio japonés, ese tiene que ser el audio por defecto (y
ningún otro), el PRIMERO de los audios (hay reproductores que ignoran la marca
y cogen el primero), y el subtítulo en español el subtítulo por defecto
(España > latino). Las marcas se corrigen con mkvpropedit, que solo reescribe
la cabecera (instantáneo aunque sea por SMB); el orden obliga a rehacer el
archivo con mkvmerge (en tmp) y devolverlo a la NAS de forma atómica.

    LibraryDefaults().start_scan()            # en segundo plano, con progreso
    LibraryDefaults().overview()              # estado + animes con problemas
    LibraryDefaults().start_fix(["a1b2c3..."])  # corrige esos animes

El resultado de cada archivo se guarda (library_defaults.json) junto con su
tamaño y fecha: al volver a revisar solo se leen los que han cambiado.
"""

import hashlib
import logging
import os
import shutil
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

from ..core.config import load_config, tmp_dir
from ..core.nas import NasShell
from ..core.persistence import JsonStore
from ..core.singleton import Singleton
from ..media.mkv import mkv_track_info
from ..media.tracks import JAPANESE, SPANISH, UNTAGGED_LANGS, SpanishClassifier, lang_of
from ..notify.announce import announce

log = logging.getLogger("anime-automator")

VIDEO_SUFFIX = ".mkv"
SCAN_VERSION = 2   # súbelo si cambia lo que se comprueba: se vuelve a leer todo


# ------------------------------------------------------------------ #
# Qué flags debería tener un archivo
# ------------------------------------------------------------------ #
@dataclass
class FlagPlan:
    """Cambios para dejar un archivo bien: [(número de pista, flag, valor)] y qué estaba mal."""

    changes: list = field(default_factory=list)
    issues: list = field(default_factory=list)   # "audio", "subs", "order"
    reorder: bool = False                        # el japonés no es el primer audio


def _flag(track, name: str) -> int:
    return int(bool(track["properties"].get(name)))


def japanese_audio(audio: list) -> dict | None:
    jpn = next((t for t in audio if lang_of(t) in JAPANESE), None)
    if jpn is None and len(audio) > 1:
        # el japonés sin etiquetar junto a un doblaje etiquetado (lo normal en la web)
        untagged = [t for t in audio if lang_of(t) in UNTAGGED_LANGS]
        if len(untagged) == 1:
            jpn = untagged[0]
    return jpn


def spanish_sub(subs: list, cfg: dict) -> dict | None:
    sub = SpanishClassifier(cfg).best([t for t in subs if lang_of(t) in SPANISH])
    if sub is None:
        untagged = [t for t in subs if lang_of(t) in UNTAGGED_LANGS]
        if len(untagged) == 1:
            sub = untagged[0]
    return sub


def plan_flags(info: dict, cfg: dict) -> FlagPlan:
    """
    Sin audio japonés no se toca nada (un doblaje sin original está bien con el
    español). Con él: japonés por defecto, el resto de audios no, y ninguno
    forzado; y si hay subtítulo en español, ese por defecto y el resto no.
    """
    tracks = info.get("tracks") or []
    audio = [t for t in tracks if t["type"] == "audio"]
    subs = [t for t in tracks if t["type"] == "subtitles"]
    plan = FlagPlan()
    jpn = japanese_audio(audio)
    if jpn is None:
        return plan

    def want(track, name, value, issue):
        if _flag(track, name) != value:
            plan.changes.append((track["properties"]["number"], name, value))
            if issue not in plan.issues:
                plan.issues.append(issue)

    if min(audio, key=lambda t: t["properties"]["number"]) is not jpn:
        plan.reorder = True
        plan.issues.append("order")
    for t in audio:
        want(t, "default_track", int(t is jpn), "audio")
        want(t, "forced_track", 0, "audio")
    sub = spanish_sub(subs, cfg)
    if sub is not None:
        for t in subs:
            want(t, "default_track", int(t is sub), "subs")
    return plan


MKVPROPEDIT_FLAG = {"default_track": "flag-default", "forced_track": "flag-forced"}
MKVMERGE_FLAG = {"default_track": "--default-track-flag", "forced_track": "--forced-display-flag"}


def reorder_command(src: str, dst: str, info: dict, plan: FlagPlan) -> list[str]:
    """mkvmerge que copia TODO igual, pero con el audio japonés el primero y las marcas ya bien."""
    tracks = info.get("tracks") or []
    audio = [t for t in tracks if t["type"] == "audio"]
    jpn = japanese_audio(audio)
    by_kind = {k: [t for t in tracks if t["type"] == k] for k in ("video", "audio", "subtitles")}
    by_kind["audio"] = sorted(audio, key=lambda t: t is not jpn)
    rest = [t for t in tracks if t["type"] not in by_kind]
    order = [*by_kind["video"], *by_kind["audio"], *by_kind["subtitles"], *rest]
    ids = {t["properties"]["number"]: t["id"] for t in tracks}
    cmd = ["mkvmerge", "-o", dst]
    for number, name, value in plan.changes:
        cmd += [MKVMERGE_FLAG[name], f"{ids[number]}:{value}"]
    cmd += ["--track-order", ",".join(f"0:{t['id']}" for t in order), src]
    return cmd


def reorder_file(path: str, info: dict, plan: FlagPlan, cfg: dict):
    """Rehace el archivo en tmp con el orden bueno y lo devuelve a su sitio de forma atómica."""
    tmp = tmp_dir(cfg) / f"reorder_{hashlib.sha1(path.encode()).hexdigest()[:12]}.mkv"
    part = Path(path).with_name(f".{Path(path).name}.part")
    try:
        out = subprocess.run(reorder_command(path, str(tmp), info, plan), capture_output=True, text=True)
        if out.returncode > 1:  # 1 = solo avisos
            raise RuntimeError((out.stdout + out.stderr).strip().splitlines()[-1])
        shutil.copyfile(tmp, part)
        os.replace(part, path)
    finally:
        tmp.unlink(missing_ok=True)
        part.unlink(missing_ok=True)


def apply_plan(path: str, plan: FlagPlan):
    if not plan.changes:
        return
    cmd = ["mkvpropedit", path]
    for number in sorted({c[0] for c in plan.changes}):
        cmd += ["--edit", f"track:@{number}"]
        for n, name, value in plan.changes:
            if n == number:
                cmd += ["--set", f"{MKVPROPEDIT_FLAG[name]}={value}"]
    out = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
    if out.returncode != 0:
        raise RuntimeError((out.stdout + out.stderr).strip().splitlines()[-1] if (out.stdout + out.stderr).strip()
                           else f"mkvpropedit terminó con código {out.returncode}")


def needs_fix(rec: dict) -> bool:
    return bool(rec.get("changes") or rec.get("reorder"))


# ------------------------------------------------------------------ #
# Revisión y arreglo de toda la biblioteca
# ------------------------------------------------------------------ #
def group_of(path: str, root: str) -> str:
    """El anime al que pertenece: la primera carpeta bajo anime_root (o PELICULAS/<archivo>)."""
    rel = os.path.relpath(path, root)
    parts = rel.split(os.sep)
    if len(parts) == 1:
        return parts[0]
    if parts[0] == (load_config().get("movies_dirname") or "PELICULAS"):
        return f"{parts[0]}/{Path(parts[-1]).stem}"
    return parts[0]


def group_id(name: str) -> str:
    return hashlib.sha1(name.encode()).hexdigest()[:10]


class LibraryDefaults(metaclass=Singleton):
    store = JsonStore("library_defaults.json", "la revisión de pistas por defecto de la biblioteca")
    workers = 4

    def __init__(self):
        self._lock = threading.Lock()
        data = self.store.read({}) or {}
        self._files: dict = data.get("files") or {}        # ruta -> {size, mtime, issues, changes, error?}
        self.scanned_at: float = data.get("scanned_at") or 0.0
        self.task: dict = {"kind": "", "running": False, "done": 0, "total": 0, "started": 0.0,
                           "finished": 0.0, "errors": 0}

    # ---------------- estado ----------------
    def _save(self):
        with self._lock:
            files = dict(self._files)
        self.store.save({"files": files, "scanned_at": self.scanned_at})

    def groups(self) -> list[dict]:
        root = load_config()["anime_root"]
        out: dict[str, dict] = {}
        with self._lock:
            items = list(self._files.items())
        for path, rec in items:
            if not needs_fix(rec):
                continue
            name = group_of(path, root)
            g = out.setdefault(name, {"id": group_id(name), "name": name, "files": 0, "audio": 0, "subs": 0,
                                      "order": 0})
            g["files"] += 1
            for issue in rec.get("issues", []):
                g[issue] = g.get(issue, 0) + 1
        return sorted(out.values(), key=lambda g: g["name"].lower())

    def overview(self) -> dict:
        with self._lock:
            task = dict(self.task)
            checked = len(self._files)
        groups = self.groups()
        return {"status": "running" if task["running"] else "idle", "task": task, "scanned_at": self.scanned_at,
                "checked_files": checked, "bad_files": sum(g["files"] for g in groups), "groups": groups}

    # ---------------- lanzar en segundo plano ----------------
    def _start(self, kind: str, target, *args) -> bool:
        with self._lock:
            if self.task["running"]:
                return False
            self.task = {"kind": kind, "running": True, "done": 0, "total": 0, "started": time.time(),
                         "finished": 0.0, "errors": 0}
        threading.Thread(target=self._run, args=(target, *args), daemon=True, name=f"defaults-{kind}").start()
        return True

    def _run(self, target, *args):
        try:
            target(*args)
        except Exception:
            log.exception("Fallo en la revisión de pistas por defecto")
            announce("library_check_failed",
                     "⚠️ La revisión de pistas por defecto de la biblioteca ha fallado (ver el log).")
        finally:
            with self._lock:
                self.task["running"] = False
                self.task["finished"] = time.time()
            self._save()

    def start_scan(self, force: bool = False) -> bool:
        return self._start("scan", self._scan, force)

    def start_fix(self, ids: list[str]) -> bool:
        return self._start("fix", self._fix, set(ids))

    # ---------------- revisión ----------------
    def list_library(self, cfg: dict) -> dict[str, tuple[int, float]]:
        """{ruta: (tamaño, mtime)} de todos los .mkv. Por SSH en la NAS (al instante); si no, recorriendo SMB."""
        root = cfg["anime_root"]
        shell = NasShell(cfg)
        if shell.configured:
            out = shell.run(f"find {_q(root)} -type f -name '*{VIDEO_SUFFIX}' -printf '%s\\t%T@\\t%p\\n'",
                            timeout=600)
            if out.returncode == 0:
                found = {}
                for line in out.stdout.splitlines():
                    size, mtime, path = line.split("\t", 2)
                    found[path] = (int(size), float(mtime))
                return found
            log.warning("No se pudo listar la biblioteca por SSH (%s); la recorro por SMB", out.stderr.strip())
        found = {}
        for dirpath, _dirs, names in os.walk(root):
            for n in names:
                if n.endswith(VIDEO_SUFFIX):
                    p = os.path.join(dirpath, n)
                    st = os.stat(p)
                    found[p] = (st.st_size, st.st_mtime)
        return found

    def _probe(self, cfg: dict, path: str, size: int, mtime: float) -> dict:
        try:
            plan = plan_flags(mkv_track_info(Path(path)), cfg)
            return {"size": size, "mtime": mtime, "issues": plan.issues, "changes": plan.changes,
                    "reorder": plan.reorder, "v": SCAN_VERSION}
        except Exception as e:
            return {"size": size, "mtime": mtime, "issues": [], "changes": [], "error": str(e)[:200],
                    "v": SCAN_VERSION}

    def _scan(self, force: bool):
        cfg = load_config()
        found = self.list_library(cfg)
        with self._lock:
            self._files = {p: r for p, r in self._files.items() if p in found}
            todo = [(p, s, m) for p, (s, m) in found.items()
                    if force or (r := self._files.get(p)) is None or r.get("size") != s
                    or abs(r.get("mtime", 0) - m) > 1 or r.get("error") or r.get("v") != SCAN_VERSION]
            self.task["total"] = len(todo)
        log.info("Revisión de pistas por defecto: %s archivos, %s por leer", len(found), len(todo))
        last_save = time.time()
        with ThreadPoolExecutor(self.workers) as pool:
            for path, rec in zip((t[0] for t in todo), pool.map(lambda t: self._probe(cfg, *t), todo)):
                with self._lock:
                    self._files[path] = rec
                    self.task["done"] += 1
                    self.task["errors"] += int("error" in rec)
                if time.time() - last_save > 60:  # por si se reinicia a mitad
                    self._save()
                    last_save = time.time()
        self.scanned_at = time.time()
        groups = self.groups()
        bad = sum(g["files"] for g in groups)
        log.info("Revisión de pistas por defecto terminada: %s archivos mal en %s animes", bad, len(groups))
        announce("library_check_done",
                 f"🎧 Revisión de la biblioteca terminada: <b>{bad}</b> archivos de <b>{len(groups)}</b> "
                 f"animes sin el audio japonés (primero y por defecto) / subtítulos en español por defecto. "
                 f"Elige cuáles arreglar con /audios en Kuro." if bad else
                 "🎧 Revisión de la biblioteca terminada: todo tiene el audio japonés y los subtítulos "
                 "en español por defecto.",
                 bad=bad, animes=len(groups), checked=len(self._files))

    # ---------------- arreglo ----------------
    def _fix(self, ids: set):
        cfg = load_config()
        root = cfg["anime_root"]
        with self._lock:
            todo = [(p, r) for p, r in self._files.items()
                    if needs_fix(r) and group_id(group_of(p, root)) in ids]
            self.task["total"] = len(todo)
        fixed, failed = 0, []
        for path, rec in todo:
            try:
                if rec.get("reorder"):
                    info = mkv_track_info(Path(path))   # al día: el plan sale de lo que hay ahora
                    reorder_file(path, info, plan_flags(info, cfg), cfg)
                else:
                    apply_plan(path, FlagPlan([tuple(c) for c in rec["changes"]], rec.get("issues", [])))
                st = os.stat(path)
                new = self._probe(cfg, path, st.st_size, st.st_mtime)
                fixed += int(not needs_fix(new))
            except Exception as e:
                log.warning("No se pudo arreglar %s: %s", path, e)
                failed.append(path)
                new = {**rec, "error": str(e)[:200]}
            with self._lock:
                self._files[path] = new
                self.task["done"] += 1
                self.task["errors"] = len(failed)
        log.info("Pistas por defecto arregladas: %s de %s archivos", fixed, len(todo))
        msg = f"🎧 Pistas por defecto arregladas en <b>{fixed}</b> de {len(todo)} archivos."
        if failed:
            msg += f" Fallaron {len(failed)} (ver el log)."
        announce("library_fix_done", msg, fixed=fixed, total=len(todo), failed=len(failed))


def _q(s: str) -> str:
    import shlex
    return shlex.quote(s)

"""
Entrada de enlaces de la fuente alternativa (la única ruta expuesta a Internet).

El script del navegador del administrador recoge, capítulo a capítulo, los
enlaces directos de descarga de una paste de la fuente alternativa y los manda
aquí. Es un servidor aparte, en su propio puerto (alt_site.intake.port), que
SOLO conoce POST /alt/links: el proxy inverso apunta a este puerto y no a la
API normal, así que, aunque se configure mal, el resto no queda expuesto.

Blindaje:
- Firma HMAC-SHA256 con un secreto propio (ALT_INTAKE_SECRET), de
  «<hora unix>.<cuerpo>», en X-Intake-Time y X-Intake-Signature. Se rechaza
  lo que no esté firmado, lo de más de MAX_SKEW s y una firma ya usada.
- Cuerpo de MAX_BODY bytes como mucho y MAX_ITEMS capítulos por envío.
- La paste tiene que ser de los dominios de la fuente alternativa, y cada
  enlace casar con alt_site.download_pattern (por defecto, los servidores de
  descarga de Mediafire): nadie puede usar el servidor para pedir otras URL.
- RATE_LIMIT peticiones por minuto por IP; cada rechazo, al log.
- Sin CORS: el script manda con GM_xmlhttpRequest; un navegador cualquiera no.
El título no se toma del envío: se lee de la propia paste.
"""

import hashlib
import hmac
import json
import logging
import re
import threading
import time
from collections import defaultdict, deque

from flask import Flask, jsonify, request

from .core.config import load_config
from .library import files
from .library.folders import Library
from .notify.announce import announce
from .pipeline.enqueue import Enqueuer
from .pipeline.model import WorkItem, work_key
from .pipeline.progress import BatchProgress
from .pipeline.registry import Completed, InProgress
from .sources.alt_site import AltPaste, is_alt_url

log = logging.getLogger("anime-automator")

MAX_SKEW = 300
MAX_BODY = 64 * 1024
MAX_ITEMS = 200
RATE_LIMIT = 20                     # peticiones por minuto y por IP
DEFAULT_DOWNLOAD_PATTERN = r"^https://download\d+\.mediafire\.com/"


def settings(cfg: dict) -> dict:
    alt = cfg.get("alt_site") or {}
    intake = alt.get("intake") or {}
    return {"secret": str(intake.get("secret") or ""), "port": int(intake.get("port") or 5001),
            "download_pattern": alt.get("download_pattern") or DEFAULT_DOWNLOAD_PATTERN}


class Guard:
    """Firma, frescura, repeticiones y ritmo."""

    def __init__(self):
        self._lock = threading.Lock()
        self._seen: dict[str, float] = {}
        self._hits: dict[str, deque] = defaultdict(deque)

    def rate_ok(self, ip: str, now: float) -> bool:
        with self._lock:
            hits = self._hits[ip]
            while hits and now - hits[0] > 60:
                hits.popleft()
            if len(hits) >= RATE_LIMIT:
                return False
            hits.append(now)
            return True

    def signature_ok(self, secret: str, stamp: str, signature: str, body: bytes, now: float) -> str | None:
        """None si vale; si no, el motivo."""
        if not secret:
            return "sin secreto configurado"
        try:
            ts = int(stamp)
        except (TypeError, ValueError):
            return "sin hora"
        if abs(now - ts) > MAX_SKEW:
            return "hora fuera de margen"
        expected = hmac.new(secret.encode(), f"{ts}.".encode() + body, hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected, (signature or "").lower()):
            return "firma incorrecta"
        with self._lock:
            self._seen = {s: t for s, t in self._seen.items() if now - t <= 2 * MAX_SKEW}
            if signature in self._seen:
                return "firma repetida"
            self._seen[signature] = now
        return None


def validate(payload, cfg: dict) -> tuple[str, list[tuple[int, str]]]:
    """(paste_url, [(capítulo, enlace)]) o ValueError con el motivo."""
    if not isinstance(payload, dict):
        raise ValueError("se espera un objeto JSON")
    paste = str(payload.get("paste_url") or "").strip()
    if not is_alt_url(paste, cfg):
        raise ValueError("la paste no es de la fuente alternativa")
    items = payload.get("items")
    if not isinstance(items, list) or not 0 < len(items) <= MAX_ITEMS:
        raise ValueError(f"entre 1 y {MAX_ITEMS} capítulos")
    pattern = re.compile(settings(cfg)["download_pattern"], re.I)
    out = {}
    for it in items:
        if not isinstance(it, dict):
            raise ValueError("capítulo mal formado")
        ep, url = it.get("ep"), str(it.get("url") or "").strip()
        if not isinstance(ep, int) or isinstance(ep, bool) or not 0 < ep < 10000:
            raise ValueError(f"número de capítulo no válido: {ep!r}")
        if not url:
            continue          # capítulo sin enlace (el script no lo consiguió): se ignora
        if len(url) > 2048 or not pattern.match(url):
            raise ValueError(f"enlace no permitido en el capítulo {ep}")
        out[ep] = url
    if not out:
        raise ValueError("ningún enlace")
    return paste, sorted(out.items())


TITLE_CUTS = re.compile(r"(?<=\S)(?:\.\s|:\s|\s[-–]\s)")


def folder_title(cfg: dict, title: str) -> str:
    """
    Esta web añade a veces el subtítulo largo de la novela («Título. Ore wa…»):
    si un recorte del título (por «. », «: » o « - ») coincide con una carpeta
    que ya existe, se usa ese, para no crear otra carpeta para el mismo anime.
    """
    from pathlib import Path
    from .library.naming import name_key
    root = Path(cfg["anime_root"])
    try:
        existing = {name_key(d.name) for d in root.iterdir() if d.is_dir()}
    except OSError:
        return title
    cuts = [title[:m.start()] for m in TITLE_CUTS.finditer(title)]
    for candidate in [title, *reversed(cuts)]:
        if candidate.strip() and name_key(candidate) in existing:
            return candidate.strip()
    return title


def enqueue(cfg: dict, paste_url: str, links: list[tuple[int, str]]) -> dict:
    """Encola lo que falte de esa paste. El título y la contraseña, de la propia paste."""
    paste = AltPaste.fetch(paste_url)
    if not paste.title:
        raise ValueError("la paste no tiene título")
    folder, name, _new = Library().resolve(cfg, folder_title(cfg, paste.title), link_emision=False, create=True)
    target = {"folder": str(folder), "name": name, "source": "alt", "alt_paste": paste_url,
              "password": paste.password}
    have = files.existing_episode_numbers(folder) | Completed().episodes_of(str(folder))
    items = [WorkItem(target, paste.title, ep, url) for ep, url in links
             if ep not in have and work_key(target, ep) not in InProgress()]
    queued, skipped = Enqueuer._queue(items, None, 0)
    if queued:
        BatchProgress().queued(str(folder), name, queued)
    already = sorted(ep for ep, _ in links if ep in have)
    log.info("Fuente alternativa: %s -> encolados %s, ya estaban %s", name, queued, already)
    announce("alt_links", f"📥 Fuente alternativa: <b>{name}</b> — {len(queued)} capítulo(s) a la cola"
             + (f", {len(already)} ya estaban" if already else "") + ".", cfg,
             name=name, queued=len(queued), already=len(already))
    return {"status": "queued" if queued else "nothing_new", "name": name, "queued": queued,
            "already": already, "in_progress": skipped}


def create_app(guard: Guard | None = None) -> Flask:
    app = Flask("anime-automator-intake")
    app.config["MAX_CONTENT_LENGTH"] = MAX_BODY
    guard = guard or Guard()

    @app.post("/alt/links")
    def alt_links():
        cfg = load_config()
        now = time.time()
        ip = (request.headers.get("X-Real-IP") or request.headers.get("X-Forwarded-For", "").split(",")[0]
              or request.remote_addr or "?").strip()
        if not guard.rate_ok(ip, now):
            log.warning("Entrada alternativa: demasiadas peticiones desde %s", ip)
            return jsonify({"status": "too_many"}), 429
        body = request.get_data(cache=True)
        reason = guard.signature_ok(settings(cfg)["secret"], request.headers.get("X-Intake-Time"),
                                    request.headers.get("X-Intake-Signature", ""), body, now)
        if reason:
            log.warning("Entrada alternativa rechazada desde %s: %s", ip, reason)
            return jsonify({"status": "unauthorized"}), 401
        try:
            paste, links = validate(json.loads(body or b"null"), cfg)
            return jsonify(enqueue(cfg, paste, links)), 200
        except (ValueError, json.JSONDecodeError) as e:
            log.warning("Entrada alternativa no válida desde %s: %s", ip, e)
            return jsonify({"status": "bad_request", "error": str(e)}), 400
        except Exception as e:
            log.exception("Fallo encolando la fuente alternativa")
            return jsonify({"status": "error", "error": type(e).__name__}), 500

    @app.errorhandler(404)
    @app.errorhandler(405)
    def nothing_here(_e):
        return jsonify({"status": "not_found"}), 404

    @app.errorhandler(413)
    def too_big(_e):
        return jsonify({"status": "too_big"}), 413

    return app


class IntakeServer:
    """El servidor de entrada en su propio hilo (solo si hay secreto)."""

    def __init__(self):
        self._thread: threading.Thread | None = None

    def start(self):
        s = settings(load_config())
        if not s["secret"]:
            log.info("Entrada de la fuente alternativa desactivada (sin alt_site.intake.secret)")
            return
        from werkzeug.serving import make_server
        server = make_server("0.0.0.0", s["port"], create_app(), threaded=True)
        self._thread = threading.Thread(target=server.serve_forever, daemon=True, name="intake")
        self._thread.start()
        log.info("Entrada de la fuente alternativa escuchando en el puerto %s", s["port"])

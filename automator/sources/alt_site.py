"""
La fuente alternativa: otra web de fichas, para lo que no está en la principal.

Sus enlaces de descarga pasan por acortadores con comprobación de Cloudflare
que el servidor no puede pasar, así que los recoge un script en el navegador
del administrador y los manda a la ruta de entrada (intake.py). Aquí solo se
lee la paste (sin navegador: a esta web le basta una petición normal) para
saber de qué anime es, sin fiarse del título que mande el script.

Sus dominios no están en el código: config.yaml (alt_site.hosts), normalmente
desde el .env (ALT_SITE_HOSTS).
"""

import os
import re
from dataclasses import dataclass, field

import requests
from bs4 import BeautifulSoup

from ..core.config import load_config
from ..core.util import url_host

BROWSER_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36")
PASSWORD_RE = re.compile(r"contraseña\s*:?\s*(\S+)", re.I)


def alt_hosts(cfg: dict | None = None) -> list[str]:
    cfg = cfg if cfg is not None else load_config()
    raw = (cfg.get("alt_site") or {}).get("hosts") or os.environ.get("ALT_SITE_HOSTS", "")
    items = raw.split(",") if isinstance(raw, str) else raw
    return [str(h).strip().lower().lstrip(".") for h in items if str(h).strip()]


def is_alt_url(url: str, cfg: dict | None = None) -> bool:
    host = url_host(url)
    return bool(host) and any(host == h or host.endswith("." + h) for h in alt_hosts(cfg))


@dataclass
class AltPaste:
    url: str
    title: str
    password: str = ""
    qualities: dict = field(default_factory=dict)   # nombre -> [capítulos]

    @classmethod
    def parse(cls, url: str, html: str) -> "AltPaste":
        soup = BeautifulSoup(html, "html.parser")
        h1 = soup.find("h1")
        title = h1.get_text(" ", strip=True) if h1 else ""
        password = ""
        for h in soup.find_all(["h3", "p", "strong"]):
            m = PASSWORD_RE.search(h.get_text(" ", strip=True))
            if m:
                password = m.group(1)
                break
        qualities = {}
        for box in soup.select(".box[id^='qlt-']"):
            name = box.find("h3").get_text(strip=True) if box.find("h3") else box.get("id", "")[4:]
            eps = []
            for ep in box.select(".ep"):
                span = ep.find("span")
                if span and span.get_text(strip=True).isdigit():
                    eps.append(int(span.get_text(strip=True)))
            qualities[name] = eps
        return cls(url, title, password, qualities)

    @classmethod
    def fetch(cls, url: str, timeout: float = 20) -> "AltPaste":
        r = requests.get(url, headers={"User-Agent": BROWSER_UA}, timeout=timeout)
        r.raise_for_status()
        return cls.parse(url, r.text)

"""
La web de la que salen las fichas de los animes.

Ni su dominio ni sus URLs están en el código: vienen de config.yaml (sección
`site`), que normalmente las toma del .env (las mismas variables que usa Kuro):

    site:
      hosts: "${SITE_HOSTS}"        # dominios de la web, separados por comas
      referer: "${SITE_REFERER}"    # opcional: si no, https://<primer dominio>/
"""

import os

from .config import load_config
from .util import url_host


def _as_list(value) -> list[str]:
    if isinstance(value, str):
        value = value.split(",")
    return [str(v).strip().lower().lstrip(".") for v in (value or []) if str(v).strip()]


def site_hosts(cfg: dict | None = None) -> list[str]:
    """Dominios de la web (config site.hosts o, si no, la variable SITE_HOSTS)."""
    cfg = cfg if cfg is not None else load_config()
    return _as_list((cfg.get("site") or {}).get("hosts")) or _as_list(os.environ.get("SITE_HOSTS", ""))


def is_site_url(url: str, cfg: dict | None = None) -> bool:
    """¿Es una URL de la web (el dominio o cualquier subdominio)?"""
    host = url_host(url)
    return bool(host) and any(host == h or host.endswith("." + h) for h in site_hosts(cfg))


def site_referer(cfg: dict | None = None) -> str:
    """El Referer de las descargas: algunos servidores rechazan peticiones sin él."""
    cfg = cfg if cfg is not None else load_config()
    explicit = ((cfg.get("site") or {}).get("referer") or os.environ.get("SITE_REFERER", "")).strip()
    if explicit:
        return explicit
    hosts = site_hosts(cfg)
    return f"https://{hosts[0]}/" if hosts else ""


"""
Avisos para el administrador: por Kuro si está, por el Telegram propio si no.

Con Kuro configurado (REQUESTER_CALLBACK_URL), cada aviso va como evento a su
bandeja de salida persistente (job_id "admin"): el tipo de aviso, sus datos
(para que Kuro lo cuente con sus frases) y el texto de siempre, de respaldo
(Kuro lo reenvía tal cual si no tiene frase para ese aviso). Si Kuro no lo
recibe en 48 h, ese texto sale por el Telegram propio: no se pierde ninguno.

Sin Kuro (o con notify_via_kuro: false en config.yaml), todo sale por el
Telegram propio, como antes.

    announce("folder_created", f"📁 Carpeta nueva: <b>{name}</b>", name=name, path=str(folder))
"""

from collections.abc import Callable

from ..core.config import load_config
from .telegram import notify


def announce(event: str, text: str | Callable[[], str], cfg: dict | None = None, **data):
    from ..pipeline.jobs import JobTracker   # aquí: pipeline ya depende de notify
    cfg = cfg or load_config()
    message = text() if callable(text) else text
    tracker = JobTracker()
    if tracker.enabled and cfg.get("notify_via_kuro", True):
        tracker.admin_notice(event, message, **data)
    else:
        notify(message, cfg)

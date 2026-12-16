"""A quién se avisa de lo que pasa con un capítulo."""

from collections.abc import Callable

from ..notify.announce import announce
from .jobs import JobTracker
from .model import WorkItem


def report(item: WorkItem, event: str, message: str | Callable[[], str], notify_if: bool = True,
           admin: Callable[[], dict] | None = None, **data) -> bool:
    """
    Si el capítulo es de una petición de requester-bot, el evento va a esa
    petición (y de ahí, a quien lo pidió). Si no, es un aviso para el
    administrador (por Kuro o por el Telegram propio, ver announce), solo si
    `notify_if`. `message` es el texto de siempre y puede ser una función para
    no calcularlo (p.ej. el resumen de progreso, que tiene efectos) si al
    final no se envía; `admin`, igual, da los datos que solo necesita el aviso
    al administrador (ruta, resumen...). Devuelve True si el capítulo tenía
    seguimiento.
    """
    if JobTracker().event(item.key, event, **data):
        return True
    if notify_if:
        text = message() if callable(message) else message
        extra = admin() if admin else {}
        announce(event, text, name=item.name, title=item.title, ep=item.episode, movie=item.is_movie,
                 **data, **extra)
    return False

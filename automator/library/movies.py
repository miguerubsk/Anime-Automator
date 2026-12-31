"""
Películas.

Una película de una serie que ya está en la biblioteca va a la carpeta de
esa serie (como "Película 01.mkv" / "Película - Subtítulo.mkv", igual que
las que ya hay en Overlord o Inuyasha). Si no, a su colección: una carpeta
de la raíz con el nombre de su director o de su estudio ("Makoto Shinkai",
"Studio Ghibli"), con el nombre que ya tenga allí si ya está. Si tampoco,
a <anime_root>/<movies_dirname> con su título como nombre.
"""

import re
from pathlib import Path

from . import files
from .overrides import override_for
from .naming import folder_safe, name_key, norm_words, trim_name

MOVIE_MARKER_RE = re.compile(r"\b(?:the\s+)?(?:movie|gekijou?ban|pel[ií]cula|film)\b", re.IGNORECASE)
MOVIE_NUMBER_RE = re.compile(r"\b(?:movie|gekijou?ban|pel[ií]cula|film)\s*0*(\d{1,2})\b", re.IGNORECASE)
_MOVIE_PREFIX_RE = re.compile(r"^\s*pel[ií]cula\b\s*(?:-\s*)?", re.IGNORECASE)
# "(5 Centímetros por Segundo)", "(4K)": otro nombre o un adorno; un año "(2000)" no, que es otra película
_BRACKETS_RE = re.compile(r"\s*\((?!\d{4}\))([^)]*)\)")


def looks_like_movie_title(title: str) -> bool:
    return bool(MOVIE_MARKER_RE.search(title))


def movie_file_name(title: str) -> str:
    """Nombre dentro de la carpeta de la serie: "Película 02" o "Película - Reze-hen"."""
    m = MOVIE_NUMBER_RE.search(title)
    if m:
        return f"Película {int(m.group(1)):02d}.mkv"
    cut = [i for i in (title.find(":"), title.find(" - ")) if i >= 0]
    if cut:
        sub = title[min(cut):].lstrip(":- ").strip()
        sub = trim_name(MOVIE_MARKER_RE.sub("", sub))
        if sub:
            return f"Película - {folder_safe(sub)}.mkv"
    return "Película.mkv"


class MovieLibrary:
    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.root = Path(cfg["anime_root"])
        self.movies_dirname = cfg.get("movies_dirname", "PELICULAS")

    def find_series_folder(self, title: str) -> Path | None:
        """
        Carpeta de la biblioteca cuyo nombre sea el principio del título de la
        película ("Overlord" para "Overlord Movie 1 - Fushisha no Ou"), por
        palabras completas y quedándose con la coincidencia más larga. Se
        respetan también los overrides de config.yaml.
        """
        found = override_for(self.cfg, title)
        if found:
            return files.base_of(Path(found["folder"]))
        words = norm_words(title)
        # claves de cada principio del título que acaba en palabra completa:
        # "Dandadan Movie" -> {"dandadan": 1}; así "Dan Da Dan" también casa
        prefixes = {}
        for i in range(1, len(words)):  # tiene que sobrar título (si es idéntico, es una peli original)
            prefixes.setdefault(name_key(" ".join(words[:i])), i)
        best, best_len = None, 0
        for d in self._series_dirs():
            dk = name_key(d.name)
            # mínimo 4 letras para no casar carpetas tipo "K" o "86" por casualidad
            if len(dk) >= 4 and dk in prefixes and len(dk) > best_len:
                best, best_len = d, len(dk)
        return best

    def folder_named(self, series: str) -> Path | None:
        """Carpeta de la biblioteca de esa serie (por name_key, o un override de config.yaml)."""
        key = name_key(series)
        if len(key) < 4:
            return None
        found = override_for(self.cfg, series)
        if found:
            return files.base_of(Path(found["folder"]))
        return next((d for d in self._series_dirs() if name_key(d.name) == key), None)

    def _series_dirs(self) -> list[Path]:
        return files.series_dirs(self.root, self.movies_dirname)

    def destination(self, title: str, series: str = "", collections=(), aka=()) -> tuple[Path, str, bool]:
        """
        (carpeta, nombre_archivo, es_de_una_serie). `series` es la serie según
        AniList, para las películas cuyo título no empieza por ella («Suzumiya
        Haruhi no Shoushitsu» -> «Suzumiya Haruhi no Yuuutsu/Película -
        Suzumiya Haruhi no Shoushitsu.mkv»). `collections` (directores y
        estudios) y `aka` (otros nombres), también de AniList, para las
        colecciones.
        """
        series_folder = self.find_series_folder(title)
        if series_folder is not None:
            found = override_for(self.cfg, title) or {}
            return series_folder, found.get("file") or movie_file_name(title), True
        series_folder = self.folder_named(series) if series else None
        if series_folder is not None:
            name = movie_file_name(title)
            if name == "Película.mkv":   # sin número ni subtítulo: con su título entero
                name = f"Película - {folder_safe(title)}.mkv"
            return series_folder, name, True
        return (*self._own_spot(title, collections, aka), False)

    def _own_spot(self, title: str, collections, aka) -> tuple[Path, str]:
        """
        (carpeta, archivo) de una película que no es de ninguna serie: si ya
        está (en su colección o en PELICULAS), donde esté y con el nombre que
        tenga; si no, en su colección o, sin colección, en PELICULAS.
        """
        collection = next(filter(None, map(self.folder_named, collections)), None)
        movies = self.root / self.movies_dirname
        for folder in filter(None, (collection, movies)):
            name = _name_in(folder, (title, *aka))
            if name:
                return folder, name
        return collection or movies, folder_safe(title) + ".mkv"


def _name_in(folder: Path, names) -> str | None:
    """El nombre (.mkv) de la copia que ya haya en la carpeta con alguno de esos nombres, o None."""
    for n in names:
        found = movie_copies(folder, folder_safe(n) + ".mkv")
        if found:
            return min(found, key=lambda f: not files.is_mkv(f)).stem + ".mkv"
    return None


def movie_copies(folder: Path, filename: str) -> list[Path]:
    """
    Archivos de vídeo de la carpeta que son esa película: el nombre exacto o
    uno equivalente (name_key) con o sin el prefijo "Película" (así se
    reconoce "Mugen Ressha-hen.mkv" aunque ahora se nombraría
    "Película - Mugen Ressha-hen.mkv").
    """
    def keys(text):
        bare = _MOVIE_PREFIX_RE.sub("", text)
        names = (text, bare, _BRACKETS_RE.sub("", bare), *_BRACKETS_RE.findall(bare))
        return {k for k in map(name_key, names) if len(k) >= 4}

    stem = Path(filename).stem
    wanted = keys(stem)
    try:
        candidates = [f for f in folder.iterdir() if files.is_video(f) and f.is_file()]
    except OSError:
        return []
    return [f for f in candidates if f.stem == stem or keys(f.stem) & wanted]


def already_have_movie(folder: Path, filename: str) -> bool:
    """¿Ya está esa película en .mkv?"""
    return any(files.is_mkv(f) for f in movie_copies(folder, filename))


def movie_other_copies(folder: Path, filename: str) -> list[Path]:
    """Copias de la película en otros formatos (.mp4, .avi...)."""
    return [f for f in movie_copies(folder, filename) if not files.is_mkv(f)]

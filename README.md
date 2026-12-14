# Anime-Automator

> **English summary:** a personal project built for one very specific home setup (a NAS media
> library, a particular set of sources and a private Telegram bot). It is published as a work
> sample, not as a ready-to-use tool: it won't run elsewhere without rewriting parts of it, and
> no support is provided. Code, comments and docs are in Spanish.

Servicio que mantiene al día una biblioteca de anime en una NAS. Recibe avisos de capítulos
nuevos, localiza el archivo en las fuentes configuradas y deja solo las pistas que interesan: el
audio japonés, el primero y por defecto, y los subtítulos en español. Después lo coloca en la
carpeta y temporada que le corresponden y avisa por Telegram.

## Para qué es (y para qué no)

Está hecho para un caso muy concreto: mi NAS, mis fuentes y mi forma de organizar la
biblioteca. Lo publico **como muestra de trabajo**, para enseñar cómo está diseñado y probado y
cómo resuelve problemas reales. **No es una herramienta lista para usar.** Fuera de ese entorno
tiene poca utilidad tal cual, así que no incluye instrucciones de instalación y no acepto issues
ni pull requests.

## Qué puede tener interés

- **Arquitectura por capas** (`core`, `library`, `sources`, `media`, `pipeline`, `admin_bot`,
  `web`), con patrones aplicados solo donde aportan:
  - estrategia: políticas de selección de pistas, fuentes de descarga, esperas entre reintentos;
  - orden (*command*): bot de administración y gestión de la cola;
  - cadena de manejadores: qué hacer cuando un capítulo falla;
  - observador: la cola se guarda sola en disco;
  - método plantilla: los hilos de fondo.
- **Resiliencia**:
  - Todo el estado (cola, reintentos, peticiones, seguimientos) se guarda de forma atómica y se
    recupera tras un corte de luz.
  - Ante errores temporales, reintentos con espera creciente.
  - Si una fuente falla, se prueba otra.
  - Antes de escribir, comprueba que la NAS está montada, para no llenar el disco local.
- **Una biblioteca que se ordena sola**:
  - Temporadas deducidas del título o de AniList.
  - Películas en la carpeta de su serie.
  - Las copias de peor calidad se sustituyen.
  - Revisión de las pistas por defecto de toda la biblioteca: cuando basta, se cambia solo la
    cabecera del `.mkv` (`mkvpropedit`), sin volver a procesar el archivo.
- **Integraciones**:
  - API HTTP para el bot de peticiones ([Kuro-Bot](https://github.com/miguerubsk/Kuro-Bot)).
  - Webhooks de change-detection.io.
  - Vigilancia de una unidad de Google Drive dentro de las ventanas de emisión de cada anime.
  - Bot de Telegram de administración para ver, pausar, reordenar o cancelar la cola.
- **Pruebas**: más de 400 pruebas automatizadas (`unittest`), sin red, NAS ni Telegram reales.

## Los bloqueos de LaLiga

Una parte del código existe solo por esto. Una sentencia del Juzgado de lo Mercantil n.º 6 de
Barcelona (310/2024, 18 de diciembre de 2024), a instancias de LaLiga y Telefónica, permite que los
operadores españoles bloqueen direcciones IP durante los partidos. Muchas de esas IP son de
Cloudflare, que las comparte entre miles de webs, así que cada jornada se corta también el acceso
a servicios que no tienen nada que ver con el fútbol. Aquí, a un servidor de descargas: en vez del
archivo llegaba un certificado falso y una página de «IP bloqueada». Desde fuera parecía un enlace
roto, y averiguar que en realidad había partido costó lo suyo.

La petición fue de LaLiga y de Telefónica, pero la responsabilidad principal es del Estado
español. Una entidad privada no puede, por sí sola, ordenar a todos los operadores del país que
corten el acceso a miles de webs. Hace falta que un juzgado lo autorice y que el aparato del
Estado lo haga cumplir, y eso es lo que ha pasado. Que además una de las partes sea Telefónica,
considerada empresa estratégica y con el propio Estado entre sus principales accionistas (a
través de la SEPI), no hace más que subrayarlo. Me parece desproporcionado que la justicia
permita dejar sin servicio a una parte enorme de Internet cada fin de semana para proteger unas
retransmisiones, sin aviso a quien lo sufre y sin distinguir entre webs.

La solución, en `automator/core/netblock.py`:

- **Detectar el bloqueo** por el fallo de verificación del certificado. No se fía de qué IP
  devuelve el DNS en ese momento, porque el del operador alterna IP bloqueadas y libres.
- **Pedir otras IP del mismo servidor** por DNS cifrado (DoH contra 1.1.1.1 y 8.8.8.8), saltándose
  el DNS del operador.
- **Probar cada una con verificación TLS completa**: el SNI y el certificado siguen siendo los
  del nombre real, solo cambia a qué IP se conecta. La primera que responde se fija durante unas
  horas a nivel de `urllib3`, de modo que sirve también para reintentos y otras descargas.
- **Último recurso:** si están todas bloqueadas, la descarga sale por un proxy SOCKS configurable
  (por ejemplo, Tor).

En ningún momento se desactiva la verificación de certificados: aquí, el intermediario es el
bloqueo.

## Estructura

```
automator/
  core/        configuración, persistencia atómica, hilos de fondo, errores, NAS
  notify/      Telegram y rutas tal como las ve el usuario
  library/     nombres, temporadas, carpetas, películas, pistas por defecto
  sources/     fichas de la web, Google Drive, búsquedas alternativas, navegador headless
  media/       selección de pistas y remux (mkvmerge)
  pipeline/    cola, reintentos, peticiones, vigilancia, descarga → procesado → colocación
  admin_bot/   bot de Telegram de administración
  web.py       API HTTP (Flask)
tests/         pruebas
```

## Tecnologías

Python 3.12 · Flask + gunicorn · Docker Compose · MKVToolNix · rclone · Playwright (Chrome
headless) · API de Telegram · AniList (GraphQL)

## Licencia

[MIT](LICENSE).

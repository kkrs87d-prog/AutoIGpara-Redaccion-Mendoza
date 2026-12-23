
"""Lee el feed de Redacción Mendoza, genera placas y publica en Instagram."""

import os
import re
import json
import time
import html
import hashlib
import subprocess
import unicodedata
import xml.etree.ElementTree as ET

from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from zoneinfo import ZoneInfo

import requests
from PIL import Image

from generar_imagen import render_post


# ============================================================
# CONFIGURACIÓN
# ============================================================

FEED = os.environ.get(
    "FEED_URL",
    "https://redaccionmendoza.com.ar/feed.xml"
)

IG_USER_ID = os.environ.get("IG_USER_ID", "")
IG_TOKEN = os.environ.get("IG_TOKEN", "")

REPO = os.environ.get(
    "GITHUB_REPOSITORY",
    "usuario/repo"
)

BRANCH = os.environ.get("GITHUB_REF_NAME", "main")

MAX_POR_EJECUCION = int(
    os.environ.get("MAX_POR_EJECUCION", "5")
)

MAX_POR_DIA = int(
    os.environ.get("MAX_POR_DIA", "80")
)

HORAS_MAX_ANTIGUEDAD = int(
    os.environ.get("HORAS_MAX_ANTIGUEDAD", "4")
)

LIMITE_TEXTO = int(
    os.environ.get("LIMITE_TEXTO", "1800")
)

CATEGORIAS_PRIORITARIAS = os.environ.get(
    "CATEGORIAS_PRIORITARIAS",
    "Mendoza, Cultura, Política"
)

PRIORIDAD = {
    unicodedata.normalize("NFD", c.strip().lower())
    .encode("ascii", "ignore")
    .decode("ascii")
    for c in CATEGORIAS_PRIORITARIAS.split(",")
    if c.strip()
}

ZONA = ZoneInfo("America/Argentina/Mendoza")

IG_HOST = os.environ.get(
    "IG_HOST",
    "graph.facebook.com"
)

GRAPH = f"https://{IG_HOST}/v26.0"

ESTADO = "publicadas.json"
REGISTRO = "publicaciones.json"

CARPETA = "imagenes"

DIAS_A_GUARDAR = 3

UA = {
    "User-Agent": "Mozilla/5.0 (compatible; RedaccionMendozaBot/1.0)"
}

NS = {
    "c": "http://purl.org/rss/1.0/modules/content/"
}


# ============================================================
# UTILIDADES
# ============================================================

def normalizar(txt):
    txt = unicodedata.normalize("NFD", txt.strip().lower())
    return "".join(
        c for c in txt
        if unicodedata.category(c) != "Mn"
    )


def es_prioritaria(nota):
    return any(
        normalizar(c) in PRIORIDAD
        for c in nota.get("categorias", [])
    )


def parsear_fecha(txt):
    try:
        fecha = parsedate_to_datetime(txt)

        if fecha.tzinfo is None:
            fecha = fecha.replace(tzinfo=timezone.utc)

        return fecha

    except Exception:
        print("ADVERTENCIA: fecha RSS inválida:", txt)
        return datetime.now(timezone.utc)


# ============================================================
# LECTURA DEL RSS
# ============================================================

def leer_feed():

    print("Consultando RSS:", FEED)

    respuesta = requests.get(
        FEED,
        headers=UA,
        timeout=30
    )

    respuesta.raise_for_status()

    root = ET.fromstring(respuesta.content)

    notas = []

    for item in root.iter("item"):

        contenido = item.findtext(
            "c:encoded",
            default="",
            namespaces=NS
        )

        descripcion = item.findtext("description") or ""

        enclosure = item.find("enclosure")

        imagen = (
            enclosure.get("url")
            if enclosure is not None
            else None
        )

        if not imagen:
            match = re.search(
                r'<img[^>]+src="([^"]+)"',
                contenido,
                flags=re.I
            )

            imagen = match.group(1) if match else None

        categorias = [
            (c.text or "").strip()
            for c in item.findall("category")
        ]

        notas.append({

            "titulo": (
                item.findtext("title") or ""
            ).strip(),

            "categoria": (
                item.findtext("category") or ""
            ).strip(),

            "categorias": categorias,

            "guid": (
                item.findtext("guid")
                or item.findtext("link")
                or ""
            ).strip(),

            "fecha": parsear_fecha(
                item.findtext("pubDate") or ""
            ),

            "imagen": imagen,

            "parrafos": extraer_parrafos(
                contenido,
                descripcion
            )
        })

    print("Noticias encontradas en RSS:", len(notas))

    return notas


# ============================================================
# EXTRACCIÓN DE TEXTO
# ============================================================

RE_FECHA = re.compile(
    r"^(Por .{3,60}?\s+)?\d{1,2} de \w+( de)? "
    r"\d{4}\s*[–—-]\s*\d{1,2}[:.]\d{2}$"
)

RE_DATELINE = re.compile(
    r"^[^,.]{2,30}, \d{1,2} "
    r"(?:de )?\w+ \(NA(?:-Xinhua)?\)\s*[-–—]+\s*"
)


def extraer_parrafos(contenido_html, descripcion=""):

    parrafos = []

    saltar_pie = False

    for crudo in re.findall(
        r"<p[^>]*>(.*?)</p>",
        contenido_html,
        flags=re.S | re.I
    ):

        texto = re.sub(
            r"<br\s*/?>",
            "\n",
            crudo,
            flags=re.I
        )

        texto = re.sub(
            r"<[^>]+>",
            "",
            texto
        )

        texto = html.unescape(texto)

        texto = re.sub(
            r"[ \t\u00a0]+",
            " ",
            texto
        ).strip()

        texto = RE_DATELINE.sub("", texto)

        if "<img" in crudo.lower() and len(texto) < 200:
            saltar_pie = True
            continue

        if saltar_pie:
            saltar_pie = False

            if len(texto) < 110:
                continue

        if len(texto) < 40:
            continue

        if RE_FECHA.match(texto):
            continue

        if "exclusivo para suscriptores" in texto.lower():
            continue

        if texto.startswith("Agencia NA"):
            continue

        if texto.upper() == texto:
            continue

        parrafos.append(texto)

    if not parrafos and descripcion:

        texto = html.unescape(
            re.sub(r"<[^>]+>", "", descripcion)
        ).strip()

        if texto:
            parrafos.append(texto)

    return parrafos


def armar_cuerpo(parrafos, limite):

    salida = []
    total = 0

    for parrafo in parrafos:

        extra = len(parrafo) + (2 if salida else 0)

        if total + extra <= limite:

            salida.append(parrafo)
            total += extra

        else:

            if not salida:

                corte = (
                    parrafo[:limite]
                    .rsplit(" ", 1)[0]
                    .rstrip(" ,.;:")
                    + "…"
                )

                salida.append(corte)

            break

    return "\n\n".join(salida)


# ============================================================
# CAPTION DE INSTAGRAM
# ============================================================

def armar_caption(nota):

    titulo = nota["titulo"].strip()

    titulo = titulo[:1].upper() + titulo[1:]

    tag = re.sub(
        r"\W",
        "",
        nota["categoria"]
    )

    pie = (
        "La nota completa en RedaccionMendoza.com.ar "
        "(link en la bio)"
    )

    hashtags = (
        "#Mendoza #Noticias #RedaccionMendoza"
        + (f" #{tag}" if tag else "")
    )

    resto = f"{titulo}\n\n{pie}\n\n{hashtags}"

    limite = min(
        LIMITE_TEXTO,
        2200 - len(resto)
    )

    cuerpo = armar_cuerpo(
        nota.get("parrafos", []),
        limite
    )

    partes = [titulo]

    if cuerpo:
        partes.append(cuerpo)

    partes += [pie, hashtags]

    return "\n\n".join(partes)


# ============================================================
# ESTADO DE NOTICIAS
# ============================================================

def cargar_estado():

    if os.path.exists(ESTADO):

        try:
            with open(ESTADO, encoding="utf-8") as archivo:
                return json.load(archivo), False

        except (json.JSONDecodeError, OSError):
            print("ADVERTENCIA: no se pudo leer publicadas.json")

    return [], True


def guardar_estado(vistas):

    vistas = list(dict.fromkeys(vistas))

    with open(ESTADO, "w", encoding="utf-8") as archivo:

        json.dump(
            vistas[-500:],
            archivo,
            ensure_ascii=False,
            indent=1
        )


# ============================================================
# CONTROL DIARIO DE PUBLICACIONES
# ============================================================

def cargar_registro():

    try:

        with open(REGISTRO, encoding="utf-8") as archivo:
            datos = json.load(archivo)

        if not isinstance(datos, list):
            datos = []

    except FileNotFoundError:

        datos = []

    except (json.JSONDecodeError, OSError):

        print("ADVERTENCIA: registro inválido.")
        datos = []

    ahora = datetime.now(ZONA)

    inicio_dia = ahora.replace(
        hour=0,
        minute=0,
        second=0,
        microsecond=0
    )

    validos = []

    for dato in datos:

        try:

            fecha = datetime.fromisoformat(dato)

            # Los registros antiguos sin zona se interpretan como UTC.
            if fecha.tzinfo is None:

                fecha = fecha.replace(
                    tzinfo=timezone.utc
                )

            # Todas las comparaciones se realizan en Mendoza.
            fecha_local = fecha.astimezone(ZONA)

            if fecha_local >= inicio_dia:

                # Guardar siempre en formato UTC.
                validos.append(
                    fecha.astimezone(timezone.utc).isoformat()
                )

        except (ValueError, TypeError):

            print("Registro inválido ignorado:", dato)

    print("")
    print("========================================")
    print("       CONTROL DE PUBLICACIONES")
    print("========================================")
    print("Fecha Mendoza:", ahora.strftime("%d/%m/%Y"))
    print("Hora Mendoza:", ahora.strftime("%H:%M:%S"))
    print("Publicaciones registradas hoy:", len(validos))
    print("Límite diario:", MAX_POR_DIA)

    disponibles = max(
        0,
        MAX_POR_DIA - len(validos)
    )

    print("Publicaciones disponibles:", disponibles)
    print("========================================")
    print("")

    return validos


def guardar_registro(registro):

    with open(REGISTRO, "w", encoding="utf-8") as archivo:

        json.dump(
            registro,
            archivo,
            ensure_ascii=False,
            indent=1
        )


# ============================================================
# GIT
# ============================================================

def git(*argumentos):

    subprocess.run(
        ["git", *argumentos],
        check=True
    )


def subir(mensaje):

    git(
        "config",
        "user.name",
        "github-actions[bot]"
    )

    git(
        "config",
        "user.email",
        "41898282+github-actions[bot]@users.noreply.github.com"
    )

    git("add", "-A")

    if subprocess.run(
        ["git", "diff", "--cached", "--quiet"]
    ).returncode == 0:

        print("No hay cambios para guardar.")
        return

    git("commit", "-m", mensaje)

    git("pull", "--rebase")

    git("push")


# ============================================================
# IMÁGENES
# ============================================================

def descargar(url, ruta):

    origen = "/".join(url.split("/")[:3]) + "/"

    base = {

        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/124.0 Safari/537.36"
        ),

        "Accept": (
            "image/avif,image/webp,image/apng,"
            "image/*,*/*;q=0.8"
        )
    }

    ultimo = None

    for extra in (
        {"Referer": origen},
        {}
    ):

        try:

            respuesta = requests.get(
                url,
                headers={**base, **extra},
                timeout=30
            )

            respuesta.raise_for_status()

            with open(ruta, "wb") as archivo:
                archivo.write(respuesta.content)

            with Image.open(ruta) as imagen:
                imagen.verify()

            return

        except Exception as error:

            ultimo = error

    raise ultimo


def limpiar_viejas():

    if not os.path.isdir(CARPETA):
        return

    limite = datetime.now() - timedelta(
        days=DIAS_A_GUARDAR
    )

    for nombre in os.listdir(CARPETA):

        try:

            fecha = datetime.strptime(
                nombre[:8],
                "%Y%m%d"
            )

            if fecha < limite:

                os.remove(
                    os.path.join(CARPETA, nombre)
                )

        except ValueError:
            pass


def generar_placa(nota):

    os.makedirs(
        CARPETA,
        exist_ok=True
    )

    identificador = hashlib.md5(
        nota["guid"].encode()
    ).hexdigest()[:10]

    nombre = (
        f"{datetime.now():%Y%m%d-%H%M%S}-"
        f"{identificador}.jpg"
    )

    temporal = f"/tmp/foto-{identificador}"

    foto = None

    if nota["imagen"]:

        try:

            descargar(
                nota["imagen"],
                temporal
            )

            foto = temporal

        except Exception as error:

            print(
                "No se pudo descargar la foto:",
                nota["titulo"],
                "->",
                error
            )

    render_post(
        nota["titulo"],
        nota["categoria"] or "Noticias",
        foto,
        os.path.join(CARPETA, nombre),
        sin_foto="marca"
    )

    return nombre


# ============================================================
# INSTAGRAM
# ============================================================

def chequear(respuesta):

    if not respuesta.ok:

        raise RuntimeError(
            f"Error API ({respuesta.status_code}): "
            f"{respuesta.text}"
        )

    return respuesta.json()


def esperar_url(url):

    for intento in range(12):

        respuesta = requests.get(
            url,
            headers=UA,
            timeout=20
        )

        if respuesta.status_code == 200:
            return

        time.sleep(5)

    raise RuntimeError(
        f"La imagen no quedó disponible: {url}"
    )


def publicar_ig(url, caption):

    # Crear contenedor de Instagram.

    contenedor = chequear(
        requests.post(
            f"{GRAPH}/{IG_USER_ID}/media",
            timeout=60,
            data={
                "image_url": url,
                "caption": caption,
                "access_token": IG_TOKEN
            }
        )
    )["id"]

    # Esperar procesamiento de la imagen.

    terminado = False

    for intento in range(12):

        estado = chequear(
            requests.get(
                f"{GRAPH}/{contenedor}",
                timeout=30,
                params={
                    "fields": "status_code",
                    "access_token": IG_TOKEN
                }
            )
        )

        codigo = estado.get("status_code")

        if codigo == "FINISHED":

            terminado = True
            break

        if codigo == "ERROR":

            raise RuntimeError(
                "Instagram rechazó la imagen."
            )

        time.sleep(5)

    if not terminado:

        raise RuntimeError(
            "Instagram no terminó de procesar la imagen."
        )

    # Publicar.

    resultado = chequear(
        requests.post(
            f"{GRAPH}/{IG_USER_ID}/media_publish",
            timeout=60,
            data={
                "creation_id": contenedor,
                "access_token": IG_TOKEN
            }
        )
    )

    return resultado["id"]


# ============================================================
# PROGRAMA PRINCIPAL
# ============================================================

def main():

    print("")
    print("========================================")
    print(" REDACCIÓN MENDOZA - PUBLICADOR")
    print("========================================")

    if not IG_USER_ID or not IG_TOKEN:

        raise SystemExit(
            "Faltan IG_USER_ID o IG_TOKEN."
        )

    print("Máximo por ejecución:", MAX_POR_EJECUCION)
    print("Máximo diario:", MAX_POR_DIA)
    print("Antigüedad máxima:", HORAS_MAX_ANTIGUEDAD, "horas")

    # 1. Leer RSS.

    notas = leer_feed()

    # 2. Leer estado.

    vistas, primera_vez = cargar_estado()

    # 3. Leer registro diario.

    registro = cargar_registro()

    # 4. Buscar noticias nuevas.

    if primera_vez:

        print("Primera ejecución: modo inicial.")

        vistas = [
            n["guid"]
            for n in notas[1:]
            if n["guid"]
        ]

        pendientes = notas[:1]

    else:

        ahora = datetime.now(timezone.utc)

        pendientes = []

        for nota in notas:

            guid = nota["guid"]

            if not guid:
                print("Nota ignorada: no tiene GUID.")
                continue

            if guid in vistas:
                continue

            antiguedad = ahora - nota["fecha"]

            if antiguedad > timedelta(
                hours=HORAS_MAX_ANTIGUEDAD
            ):

                print(
                    "Nota demasiado antigua:",
                    nota["titulo"]
                )

                vistas.append(guid)
                continue

            pendientes.append(nota)

        # Primero las categorías prioritarias.
        # Dentro de cada grupo, de la más antigua a la nueva.

        pendientes.sort(
            key=lambda n: (
                not es_prioritaria(n),
                n["fecha"]
            )
        )

    # 5. Calcular cupo.

    disponibles = max(
        0,
        MAX_POR_DIA - len(registro)
    )

    cupo = min(
        MAX_POR_EJECUCION,
        disponibles
    )

    nuevas = pendientes[:cupo]

    print("")
    print("========================================")
    print("         RESUMEN DE LA EJECUCIÓN")
    print("========================================")

    print("Noticias en RSS:", len(notas))
    print("Noticias ya vistas:", len(vistas))
    print("Noticias pendientes:", len(pendientes))
    print("Publicaciones realizadas hoy:", len(registro))
    print("Cupo diario disponible:", disponibles)
    print("Máximo por ejecución:", MAX_POR_EJECUCION)
    print("Se intentarán publicar:", len(nuevas))

    if pendientes and cupo == 0:

        print("")
        print("ATENCIÓN: no hay cupo diario disponible.")
        print("Las noticias pendientes quedan para próximas corridas.")

    elif pendientes and len(pendientes) > cupo:

        print(
            "Quedan pendientes para próximas corridas:",
            len(pendientes) - cupo
        )

    elif not pendientes:

        print("No hay noticias nuevas para publicar.")

    print("========================================")
    print("")

    # 6. Limpiar imágenes antiguas.

    limpiar_viejas()

    # 7. Generar placas.

    listas = []

    for nota in nuevas:

        try:

            nombre = generar_placa(nota)

            listas.append(
                (nota, nombre)
            )

            print(
                "Placa generada:",
                nota["titulo"]
            )

        except Exception as error:

            print(
                "ERROR generando placa:",
                nota["titulo"],
                "->",
                error
            )

    # 8. Subir imágenes a GitHub.

    if listas:

        subir("Placas nuevas")

    # 9. Publicar en Instagram.

    exitosas = 0
    fallidas = 0

    for nota, nombre in listas:

        url = (
            f"https://raw.githubusercontent.com/"
            f"{REPO}/{BRANCH}/{CARPETA}/{nombre}"
        )

        try:

            esperar_url(url)

            pid = publicar_ig(
                url,
                armar_caption(nota)
            )

            print("")
            print("PUBLICACIÓN EXITOSA")
            print("Título:", nota["titulo"])
            print("Instagram ID:", pid)

            vistas.append(nota["guid"])

            registro.append(
                datetime.now(timezone.utc).isoformat()
            )

            exitosas += 1

        except Exception as error:

            print("")
            print("ERROR DE PUBLICACIÓN")
            print("Título:", nota["titulo"])
            print("Detalle:", error)

            fallidas += 1

    # 10. Guardar registros.

    guardar_estado(vistas)

    guardar_registro(registro)

    # 11. Subir estado a GitHub.

    subir("Actualizar estado")

    # 12. Informe final.

    print("")
    print("========================================")
    print("           INFORME FINAL")
    print("========================================")

    print("Publicaciones exitosas:", exitosas)
    print("Publicaciones fallidas:", fallidas)
    print("Publicaciones registradas hoy:", len(registro))
    print("Noticias pendientes restantes:",
          max(0, len(pendientes) - exitosas - fallidas))

    print("========================================")
    print("Proceso finalizado.")


if __name__ == "__main__":

    main()

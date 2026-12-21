"""Lee el feed de Redacción Mendoza, genera una placa por nota nueva y la publica en Instagram."""
import os, re, json, time, html, hashlib, subprocess, unicodedata, unicodedata
import xml.etree.ElementTree as ET
from zoneinfo import ZoneInfo
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime

import requests
from PIL import Image

from generar_imagen import render_post

# ---------- configuración (se puede cambiar con variables en el workflow) ----------
FEED = os.environ.get("FEED_URL", "https://redaccionmendoza.com.ar/feed.xml")
IG_USER_ID = os.environ.get("IG_USER_ID", "")
IG_TOKEN = os.environ.get("IG_TOKEN", "")
REPO = os.environ.get("GITHUB_REPOSITORY", "usuario/repo")
BRANCH = os.environ.get("GITHUB_REF_NAME", "main")
MAX_POR_EJECUCION = int(os.environ.get("MAX_POR_EJECUCION", "4"))   # notas por corrida
MAX_POR_DIA = int(os.environ.get("MAX_POR_DIA", "95"))              # Instagram permite 100 por 24 h
HORAS_MAX_ANTIGUEDAD = int(os.environ.get("HORAS_MAX_ANTIGUEDAD", "24"))
PRIORIDAD = [c.strip() for c in os.environ.get("PRIORIDAD", "Mendoza").split(",") if c.strip()]  # categorías que salen primero
LIMITE_TEXTO = int(os.environ.get("LIMITE_TEXTO", "1800"))          # caracteres de la nota en el epígrafe
CATEGORIAS_PRIORITARIAS = os.environ.get("CATEGORIAS_PRIORITARIAS", "Mendoza, Cultura, Política")  # separadas por coma
IG_HOST = os.environ.get("IG_HOST", "graph.facebook.com")
GRAPH = f"https://{IG_HOST}/v26.0"
ESTADO = "publicadas.json"
REGISTRO = "publicaciones.json"
CARPETA = "imagenes"
DIAS_A_GUARDAR = 3
UA = {"User-Agent": "Mozilla/5.0 (compatible; RedaccionMendozaBot/1.0)"}
NS = {"c": "http://purl.org/rss/1.0/modules/content/"}


# ---------- feed ----------
def parsear_fecha(txt):
    try:
        d = parsedate_to_datetime(txt)
        return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    except Exception:
        return datetime.now(timezone.utc)


def normalizar(txt):
    txt = unicodedata.normalize("NFD", txt.strip().lower())
    return "".join(c for c in txt if unicodedata.category(c) != "Mn")


PRIORIDAD = {normalizar(c) for c in CATEGORIAS_PRIORITARIAS.split(",") if c.strip()}


def es_prioritaria(nota):
    return any(normalizar(c) in PRIORIDAD for c in nota["categorias"])


def leer_feed():
    r = requests.get(FEED, headers=UA, timeout=30)
    r.raise_for_status()
    root = ET.fromstring(r.content)
    notas = []
    for it in root.iter("item"):
        contenido = it.findtext("c:encoded", default="", namespaces=NS)
        descripcion = it.findtext("description") or ""
        enc = it.find("enclosure")
        img = enc.get("url") if enc is not None else None
        if not img:
            m = re.search(r'<img[^>]+src="([^"]+)"', contenido)
            img = m.group(1) if m else None
        notas.append({
            "titulo": (it.findtext("title") or "").strip(),
            "categoria": (it.findtext("category") or "").strip(),
            "categorias": [(c.text or "").strip() for c in it.findall("category")],
            "categorias": [(c.text or "").strip() for c in it.findall("category")],
            "guid": (it.findtext("guid") or it.findtext("link") or "").strip(),
            "fecha": parsear_fecha(it.findtext("pubDate") or ""),
            "imagen": img,
            "parrafos": extraer_parrafos(contenido, descripcion),
        })
    return notas  # la más nueva primero


# ---------- prioridad por categoría ----------
def _norm(txt):
    txt = unicodedata.normalize("NFD", txt.lower())
    return "".join(c for c in txt if unicodedata.category(c) != "Mn").strip()


def es_prioritaria(nota):
    prioridad = {_norm(c) for c in PRIORIDAD}
    return any(_norm(c) in prioridad for c in nota.get("categorias", []))


# ---------- texto de la nota ----------
RE_FECHA = re.compile(r"^(Por .{3,60}?\s+)?\d{1,2} de \w+( de)? \d{4}\s*[–—-]\s*\d{1,2}[:.]\d{2}$")
RE_DATELINE = re.compile(r"^[^,.]{2,30}, \d{1,2} (?:de )?\w+ \(NA(?:-Xinhua)?\)\s*[-–—]+\s*")


def extraer_parrafos(contenido_html, descripcion=""):
    """Devuelve los párrafos de texto limpio de la nota (sin fechas, pies de foto ni avisos)."""
    parrafos = []
    saltar_pie = False
    for crudo in re.findall(r"<p[^>]*>(.*?)</p>", contenido_html, flags=re.S | re.I):
        t = re.sub(r"<br\s*/?>", "\n", crudo, flags=re.I)
        t = re.sub(r"<[^>]+>", "", t)
        t = html.unescape(t)
        t = re.sub(r"[ \t\u00a0]+", " ", t).strip()
        t = RE_DATELINE.sub("", t)
        if "<img" in crudo.lower() and len(t) < 200:   # foto (con su pie en el mismo párrafo)
            saltar_pie = True
            continue
        if saltar_pie:                                 # pie de foto en el párrafo siguiente
            saltar_pie = False
            if len(t) < 110:
                continue
        if len(t) < 40:                                   # pies de foto, firmas, subtítulos sueltos
            continue
        if RE_FECHA.match(t):                             # "12 de diciembre 2026 – 14:01"
            continue
        if "exclusivo para suscriptores" in t.lower():
            continue
        if t.startswith("Agencia NA"):
            continue
        if t.upper() == t:                                # líneas TODO EN MAYÚSCULAS
            continue
        parrafos.append(t)
    if not parrafos and descripcion:
        d = html.unescape(re.sub(r"<[^>]+>", "", descripcion)).strip()
        if d:
            parrafos.append(d)
    return parrafos


def armar_cuerpo(parrafos, limite):
    salida, total = [], 0
    for p in parrafos:
        extra = len(p) + (2 if salida else 0)
        if total + extra <= limite:
            salida.append(p)
            total += extra
        else:
            if not salida:  # el primer párrafo solo ya supera el límite: se corta en una palabra
                corte = p[:limite].rsplit(" ", 1)[0].rstrip(" ,.;:") + "…"
                salida.append(corte)
            break
    return "\n\n".join(salida)


def armar_caption(nota):
    titulo = nota["titulo"].strip()
    titulo = titulo[:1].upper() + titulo[1:]
    tag = re.sub(r"\W", "", nota["categoria"])
    pie = "La nota completa en RedaccionMendoza.com.ar (link en la bio)"
    hashtags = "#Mendoza #Noticias #RedaccionMendoza" + (f" #{tag}" if tag else "")
    resto = f"{titulo}\n\n\n\n{pie}\n\n{hashtags}"
    limite = min(LIMITE_TEXTO, 2200 - len(resto))   # Instagram admite hasta 2200 caracteres
    cuerpo = armar_cuerpo(nota.get("parrafos", []), limite)
    partes = [titulo]
    if cuerpo:
        partes.append(cuerpo)
    partes += [pie, hashtags]
    return "\n\n".join(partes)


# ---------- estado ----------
def cargar_estado():
    if os.path.exists(ESTADO):
        with open(ESTADO, encoding="utf-8") as f:
            return json.load(f), False
    return [], True


def guardar_estado(vistas):
    with open(ESTADO, "w", encoding="utf-8") as f:
        json.dump(vistas[-500:], f, ensure_ascii=False, indent=1)


def cargar_registro():
    """Marcas de tiempo de las publicaciones de HOY (desde las 00:00 de Argentina)."""
    try:
        with open(REGISTRO, encoding="utf-8") as f:
            datos = json.load(f)
    except Exception:
        datos = []
    zona = ZoneInfo("America/Argentina/Mendoza")
    inicio_dia = datetime.now(zona).replace(hour=0, minute=0, second=0, microsecond=0)
    return [t for t in datos if datetime.fromisoformat(t) >= inicio_dia]


def guardar_registro(registro):
    with open(REGISTRO, "w", encoding="utf-8") as f:
        json.dump(registro, f, indent=1)


# ---------- git ----------
def git(*a):
    subprocess.run(["git", *a], check=True)


def subir(mensaje):
    git("config", "user.name", "github-actions[bot]")
    git("config", "user.email", "41898282+github-actions[bot]@users.noreply.github.com")
    git("add", "-A")
    if subprocess.run(["git", "diff", "--cached", "--quiet"]).returncode == 0:
        return
    git("commit", "-m", mensaje)
    git("pull", "--rebase")
    git("push")


# ---------- imágenes ----------
def descargar(url, ruta):
    """Baja la foto probando encabezados de navegador, con y sin Referer."""
    origen = "/".join(url.split("/")[:3]) + "/"
    base = {
        "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                       "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"),
        "Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8",
    }
    ultimo = None
    for extra in ({"Referer": origen}, {}):
        try:
            r = requests.get(url, headers={**base, **extra}, timeout=30)
            r.raise_for_status()
            with open(ruta, "wb") as f:
                f.write(r.content)
            Image.open(ruta).verify()
            return
        except Exception as e:
            ultimo = e
    raise ultimo


def limpiar_viejas():
    if not os.path.isdir(CARPETA):
        return
    limite = datetime.now() - timedelta(days=DIAS_A_GUARDAR)
    for n in os.listdir(CARPETA):
        try:
            if datetime.strptime(n[:8], "%Y%m%d") < limite:
                os.remove(os.path.join(CARPETA, n))
        except ValueError:
            pass


def generar_placa(nota):
    os.makedirs(CARPETA, exist_ok=True)
    h = hashlib.md5(nota["guid"].encode()).hexdigest()[:10]
    nombre = f"{datetime.now():%Y%m%d-%H%M%S}-{h}.jpg"
    tmp = f"/tmp/foto-{h}"
    foto = None
    if nota["imagen"]:
        try:
            descargar(nota["imagen"], tmp)
            foto = tmp
        except Exception as e:
            print("No se pudo bajar la foto de", nota["titulo"], "->", e,
                  "- se usa la placa con el logo")
    render_post(nota["titulo"], nota["categoria"] or "Noticias", foto,
                os.path.join(CARPETA, nombre), sin_foto="marca")
    return nombre


# ---------- instagram ----------
def chequear(r):
    if not r.ok:
        raise RuntimeError(f"Error de la API ({r.status_code}): {r.text}")
    return r.json()


def esperar_url(url):
    for _ in range(12):
        r = requests.get(url, headers=UA, timeout=20)
        if r.status_code == 200:
            return
        time.sleep(5)
    raise RuntimeError(f"La imagen no quedó disponible en {url}")


def publicar_ig(url, caption):
    c = chequear(requests.post(f"{GRAPH}/{IG_USER_ID}/media", timeout=60, data={
        "image_url": url, "caption": caption, "access_token": IG_TOKEN}))["id"]
    for _ in range(12):
        s = chequear(requests.get(f"{GRAPH}/{c}", timeout=30, params={
            "fields": "status_code", "access_token": IG_TOKEN}))
        if s.get("status_code") == "FINISHED":
            break
        if s.get("status_code") == "ERROR":
            raise RuntimeError("Instagram rechazó la imagen")
        time.sleep(5)
    return chequear(requests.post(f"{GRAPH}/{IG_USER_ID}/media_publish", timeout=60, data={
        "creation_id": c, "access_token": IG_TOKEN}))["id"]


# ---------- principal ----------
def main():
    if not IG_USER_ID or not IG_TOKEN:
        raise SystemExit("Faltan los secretos IG_USER_ID e IG_TOKEN en el repositorio.")

    notas = leer_feed()
    vistas, primera_vez = cargar_estado()
    registro = cargar_registro()

    if primera_vez:
        # se marcan todas como vistas y solo se publica la más reciente, de prueba
        vistas = [n["guid"] for n in notas[1:]]
        pendientes = notas[:1]
    else:
        ahora = datetime.now(timezone.utc)
        pendientes = []
        for n in notas:
            if n["guid"] in vistas:
                continue
            if ahora - n["fecha"] > timedelta(hours=HORAS_MAX_ANTIGUEDAD):
                vistas.append(n["guid"])        # demasiado vieja: no se publica
                continue
            pendientes.append(n)
        # primero las categorías prioritarias; dentro de cada grupo, de la más vieja a la más nueva
        pendientes.sort(key=lambda n: (not es_prioritaria(n), n["fecha"]))

    cupo = max(0, min(MAX_POR_EJECUCION, MAX_POR_DIA - len(registro)))
    if len(pendientes) > cupo:
        print(f"Hay {len(pendientes)} notas pendientes; se publican {cupo} ahora y el resto en las próximas corridas.")
    nuevas = pendientes[:cupo]

    limpiar_viejas()
    listas = []
    for n in nuevas:
        try:
            listas.append((n, generar_placa(n)))
        except Exception as e:
            print("No se pudo generar la placa de", n["titulo"], "->", e)

    if listas:
        subir("Placas nuevas")
    for n, nombre in listas:
        url = f"https://raw.githubusercontent.com/{REPO}/{BRANCH}/{CARPETA}/{nombre}"
        try:
            esperar_url(url)
            pid = publicar_ig(url, armar_caption(n))
            print("Publicada:", n["titulo"], pid)
            vistas.append(n["guid"])
            registro.append(datetime.now(timezone.utc).isoformat())
        except Exception as e:
            print("Falló la publicación de", n["titulo"], "->", e)

    guardar_estado(vistas)
    guardar_registro(registro)
    subir("Actualizar estado")


if __name__ == "__main__":
    main()

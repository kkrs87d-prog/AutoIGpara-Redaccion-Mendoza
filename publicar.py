"""Lee el feed de Redacción Mendoza, genera una placa por nota nueva y la publica en Instagram."""
import os, re, json, time, hashlib, subprocess
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta

import requests
from PIL import Image

from generar_imagen import render_post

FEED = os.environ.get("FEED_URL", "https://redaccionmendoza.com.ar/feed.xml")
IG_USER_ID = os.environ.get("IG_USER_ID", "")
IG_TOKEN = os.environ.get("IG_TOKEN", "")
REPO = os.environ.get("GITHUB_REPOSITORY", "usuario/repo")
BRANCH = os.environ.get("GITHUB_REF_NAME", "main")
MAX_POR_EJECUCION = int(os.environ.get("MAX_POR_EJECUCION", "3"))
IG_HOST = os.environ.get("IG_HOST", "graph.facebook.com")
GRAPH = f"https://{IG_HOST}/v26.0"
ESTADO = "publicadas.json"
CARPETA = "imagenes"
DIAS_A_GUARDAR = 3
UA = {"User-Agent": "Mozilla/5.0 (compatible; RedaccionMendozaBot/1.0)"}
NS = {"c": "http://purl.org/rss/1.0/modules/content/"}


# ---------- feed ----------
def leer_feed():
    r = requests.get(FEED, headers=UA, timeout=30)
    r.raise_for_status()
    root = ET.fromstring(r.content)
    notas = []
    for it in root.iter("item"):
        contenido = it.findtext("c:encoded", default="", namespaces=NS)
        enc = it.find("enclosure")
        img = enc.get("url") if enc is not None else None
        if not img:
            m = re.search(r'<img[^>]+src="([^"]+)"', contenido)
            img = m.group(1) if m else None
        notas.append({
            "titulo": (it.findtext("title") or "").strip(),
            "categoria": (it.findtext("category") or "").strip(),
            "guid": (it.findtext("guid") or it.findtext("link") or "").strip(),
            "imagen": img,
        })
    return notas  # la más nueva primero


# ---------- estado ----------
def cargar_estado():
    if os.path.exists(ESTADO):
        with open(ESTADO, encoding="utf-8") as f:
            return json.load(f), False
    return [], True


def guardar_estado(vistas):
    with open(ESTADO, "w", encoding="utf-8") as f:
        json.dump(vistas[-500:], f, ensure_ascii=False, indent=1)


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


def armar_caption(nota):
    tag = re.sub(r"\W", "", nota["categoria"])
    txt = (f"{nota['titulo']}\n\n"
           "Nota completa en redaccionmendoza.com.ar (link en la bio)\n\n"
           "#Mendoza #Noticias #RedaccionMendoza")
    if tag:
        txt += f" #{tag}"
    return txt[:2200]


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


def renovar_token():
    """Una vez por día extiende la vida del token (no imprime el token en el log)."""
    if datetime.utcnow().hour != 3 or IG_HOST != "graph.instagram.com":
        return
    try:
        r = requests.get("https://graph.instagram.com/refresh_access_token", timeout=30,
                         params={"grant_type": "ig_refresh_token", "access_token": IG_TOKEN})
        print("Renovación del token: código", r.status_code, "- vence en (s):",
              r.json().get("expires_in"))
    except Exception as e:
        print("No se pudo renovar el token:", e)


# ---------- principal ----------
def main():
    if not IG_USER_ID or not IG_TOKEN:
        raise SystemExit("Faltan los secretos IG_USER_ID e IG_TOKEN en el repositorio.")
    renovar_token()
    notas = leer_feed()
    vistas, primera_vez = cargar_estado()
    guids_feed = [n["guid"] for n in notas]

    if primera_vez:
        # se marcan todas como vistas y solo se publica la más reciente, de prueba
        vistas = guids_feed[1:]
        nuevas = notas[:1]
    else:
        nuevas = [n for n in notas if n["guid"] not in vistas]
        # solo las más recientes; las demás se descartan para no publicar noticias viejas
        for n in nuevas[MAX_POR_EJECUCION:]:
            vistas.append(n["guid"])
        nuevas = nuevas[:MAX_POR_EJECUCION]

    limpiar_viejas()
    listas = []
    for n in reversed(nuevas):  # de la más vieja a la más nueva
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
        except Exception as e:
            print("Falló la publicación de", n["titulo"], "->", e)

    guardar_estado(vistas)
    subir("Actualizar estado")


if __name__ == "__main__":
    main()

"""Genera la placa vertical (1080x1350) de Redacción Mendoza para Instagram."""
from PIL import Image, ImageDraw, ImageFont, ImageFilter
import numpy as np

W, H = 1080, 1350
M = 60                                   # margen
BG = (228, 226, 221)                     # gris cálido del logo
INK = (10, 10, 10)
FONT_BOLD = "fonts/Inter-Bold.otf"
FONT_MED = "fonts/Inter-Medium.otf"
DOMINIO = "redaccionmendoza.com.ar"


def logo_recortado(path="logo.png", alto=70):
    im = Image.open(path).convert("RGB")
    a = np.array(im).astype(int)
    mask = np.abs(a - a[5, 5]).sum(2) > 60
    ys, xs = np.where(mask)
    im = im.crop((xs.min(), ys.min(), xs.max() + 1, ys.max() + 1))
    ancho = round(im.width * alto / im.height)
    return im.resize((ancho, alto), Image.LANCZOS)


def foto_cover(foto, size):
    w, h = size
    r = max(w / foto.width, h / foto.height)
    foto = foto.resize((round(foto.width * r), round(foto.height * r)), Image.LANCZOS)
    x = (foto.width - w) // 2
    y = (foto.height - h) // 2
    return foto.crop((x, y, x + w, y + h))


def foto_placeholder(size):
    w, h = size
    y = np.linspace(0, 1, h)[:, None]
    x = np.linspace(0, 1, w)[None, :]
    g = 70 + 110 * (0.6 * y + 0.4 * x)
    ruido = np.random.default_rng(3).normal(0, 6, (h, w))
    a = np.clip(g + ruido, 0, 255).astype("uint8")
    im = Image.fromarray(a, "L").convert("RGB").filter(ImageFilter.GaussianBlur(1.5))
    d = ImageDraw.Draw(im)
    f = ImageFont.truetype(FONT_MED, 28)
    t = "FOTO DE LA NOTA"
    tw = d.textlength(t, font=f)
    d.text(((w - tw) / 2, h / 2 - 14), t, font=f, fill=(235, 235, 235))
    return im


def foto_marca(size, logo="logo.png"):
    """Panel con el logo, para las notas cuya foto no se pudo descargar."""
    w, h = size
    im = Image.new("RGB", size, BG)
    d = ImageDraw.Draw(im)
    d.rectangle((0, 0, w - 1, h - 1), outline=INK, width=2)
    lg = logo_recortado(logo, 230)
    im.paste(lg, ((w - lg.width) // 2, (h - lg.height) // 2))
    return im


def partir_lineas(draw, texto, font, ancho_max):
    palabras, lineas, actual = texto.split(), [], ""
    for p in palabras:
        prueba = (actual + " " + p).strip()
        if draw.textlength(prueba, font=font) <= ancho_max:
            actual = prueba
        else:
            lineas.append(actual)
            actual = p
    if actual:
        lineas.append(actual)
    return lineas


def ajustar_titulo(draw, titulo, ancho, alto):
    for size in range(72, 41, -2):
        font = ImageFont.truetype(FONT_BOLD, size)
        lineas = partir_lineas(draw, titulo, font, ancho)
        paso = round(size * 1.14)
        if len(lineas) * paso <= alto:
            return font, lineas, paso
    font = ImageFont.truetype(FONT_BOLD, 42)
    paso = round(42 * 1.14)
    lineas = partir_lineas(draw, titulo, font, ancho)[: alto // paso]
    lineas[-1] = lineas[-1].rstrip(" ,.;") + "…"
    return font, lineas, paso


def render_post(titulo, categoria, foto=None, salida="post.png", logo="logo.png", sin_foto="placeholder"):
    titulo = titulo.strip()
    titulo = titulo[0].upper() + titulo[1:]
    img = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(img)

    # foto
    foto_h = 640
    if foto:
        f = Image.open(foto).convert("RGB")
    elif sin_foto == "marca":
        f = foto_marca((W - 2 * M, foto_h), logo)
    else:
        f = foto_placeholder((W - 2 * M, foto_h))
    img.paste(foto_cover(f, (W - 2 * M, foto_h)), (M, M))

    # categoría
    y = M + foto_h + 42
    d.rectangle((M, y + 12, M + 44, y + 14), fill=INK)
    fc = ImageFont.truetype(FONT_MED, 26)
    x = M + 64
    for ch in categoria.upper():
        d.text((x, y), ch, font=fc, fill=INK)
        x += d.textlength(ch, font=fc) + 4

    # título
    top = y + 58
    bottom = H - 190
    font, lineas, paso = ajustar_titulo(d, titulo, W - 2 * M, bottom - top)
    for i, l in enumerate(lineas):
        d.text((M, top + i * paso), l, font=font, fill=INK)

    # pie
    lin_y = H - 150
    d.rectangle((M, lin_y, W - M, lin_y + 2), fill=INK)
    lg = logo_recortado(logo, 70)
    img.paste(lg, (M, lin_y + 30))
    fd = ImageFont.truetype(FONT_MED, 27)
    tw = d.textlength(DOMINIO, font=fd)
    d.text((W - M - tw, lin_y + 30 + 35 - 15), DOMINIO, font=fd, fill=INK)

    img.save(salida, quality=95)
    return salida


if __name__ == "__main__":
    render_post(
        "Faustino Oro hizo historia y se convirtió en el campeón argentino de ajedrez más joven de todos los tiempos",
        "Deportes", None, "muestra_1.png",
    )
    render_post(
        "Pedro Pesatti desafía a Alberto Weretilneck y confirmó que buscará competir por la gobernación en 2027",
        "Política", None, "muestra_2.png",
    )

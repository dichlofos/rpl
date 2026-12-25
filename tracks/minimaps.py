"""Render north-up OpenTopoMap cards. Coordinates follow GeoJSON order."""

import io
import math
import os
import sys
import tempfile
from pathlib import Path
from urllib.request import Request, urlopen

import cairocffi as cairo

CACHE = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "rpl" / "opentopomap"
USER_AGENT = "RPL/1.0 (https://github.com/dichlofos/rpl)"
WIDTH = 700
CREDIT = (
    "Map data © OpenStreetMap contributors (openstreetmap.org/copyright), SRTM. "
    "Map style © OpenTopoMap (opentopomap.org). Route, markers and scale added. "
    "Maps licensed under CC BY-SA 3.0 (creativecommons.org/licenses/by-sa/3.0/)."
)


def project(z, lon, lat, *_):
    if not (-180 <= lon <= 180 and -85.05112878 <= lat <= 85.05112878):
        raise ValueError("Coordinates outside Web Mercator")
    k = 256 * 2**z
    return (
        (lon + 180) / 360 * k,
        (1 - math.asinh(math.tan(math.radians(lat))) / math.pi) * k / 2,
    )


def frame(segments, z=None, bounds=None):
    if z is None:
        x, y = zip(*(project(0, *p) for seg in segments for p in seg))
        span = max((max(x) - min(x)) / 620, (max(y) - min(y)) / 355)
        z = max(1, min(15, math.floor(-math.log2(span)))) if span else 15
    if type(z) is not int or not 1 <= z <= 17:
        raise ValueError("Zoom must be between 1 and 17")
    if bounds is not None:
        return z, *bounds
    x, y = zip(*(project(z, *p) for s in segments for p in s))
    h = max(330, math.ceil((max(y) - min(y)) * 1.28), int((max(x) - min(x)) * 0.67))
    w = max(round(h * 1.65), math.ceil((max(x) - min(x)) * 1.22))

    # При наличии полей совмещаем край карты с границей тайла.
    def align(a, size):
        start = round((min(a) + max(a) - size) / 2)
        margin = min((size - max(a) + min(a)) * 0.35, w * 0.055)
        choices = [start, start // 256 * 256 + 256, (start + size) // 256 * 256 - size]
        return min(
            (v for v in choices if v + margin <= min(a) and v + size - margin >= max(a)),
            key=lambda v: ((v + size - 1) // 256 - v // 256, abs(v - start)),
        )

    return z, align(x, w), align(y, h), w, h


def tile(z, x, y, cache, offline):
    path = cache / f"{z}-{x}-{y}.png"
    if path.exists():
        return cairo.ImageSurface.create_from_png(str(path))
    if offline:
        raise FileNotFoundError(f"Missing OpenTopoMap tile: {path}")
    cache.mkdir(parents=True, exist_ok=True)
    host = "abc"[(x + y) % 3]
    url = f"https://{host}.tile.opentopomap.org/{z}/{x}/{y}.png"
    with urlopen(Request(url, headers={"User-Agent": USER_AGENT}), timeout=120) as response:
        data = response.read()
    image = cairo.ImageSurface.create_from_png(io.BytesIO(data))
    if image.get_width() != 256 or image.get_height() != 256:
        raise ValueError(f"Unexpected tile size: {url}")
    with tempfile.NamedTemporaryFile(dir=cache, delete=False) as tmp:
        tmp.write(data)
    Path(tmp.name).replace(path)
    return image


def endpoints(segments):
    start, end = segments[0][0], segments[-1][-1]
    result = []
    for point, label in [(start, "Старт"), (end, "Финиш")]:
        result.append({"point": point, "label": label, "color": "14375a"})
    return result


def draw(path, segments, *, markers=None, zoom=None, bounds=None, cache=CACHE, offline=False):
    if not segments or not all(segments):
        raise ValueError("Missing track segments")
    z, left, top, w, h = frame(segments, zoom, bounds)
    if not all(type(v) is int for v in (left, top, w, h)) or not (
        128 <= w <= 1400 and 0.3 <= h / w <= 1
    ):
        raise ValueError("Invalid map bounds or zoom too high")
    if not (0 <= top <= 256 * 2**z - h and 0 <= left <= 256 * 2**z - w):
        raise ValueError("Map crosses the limits of Web Mercator")
    ratio = WIDTH / w
    height = round(h * ratio)
    surface = cairo.ImageSurface(cairo.FORMAT_RGB24, WIDTH * 2, height * 2)
    c = cairo.Context(surface)
    c.scale(2 * ratio, 2 * height / h)
    c.set_antialias(cairo.ANTIALIAS_NONE)
    for x in range(left // 256, (left + w - 1) // 256 + 1):
        for y in range(top // 256, (top + h - 1) // 256 + 1):
            u, v = x * 256 - left, y * 256 - top
            c.set_source_surface(tile(z, x, y, cache, offline), u, v)
            c.get_source().set_extend(cairo.EXTEND_PAD)
            c.rectangle(u, v, 256, 256)
            c.fill()
    c.identity_matrix()
    c.scale(2, 2)
    c.set_antialias(cairo.ANTIALIAS_BEST)
    c.set_line_cap(cairo.LINE_CAP_ROUND)
    c.set_line_join(cairo.LINE_JOIN_ROUND)
    c.select_font_face("DejaVu Sans", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_BOLD)

    def xy(p):
        x, y = project(z, *p)
        u, v = (x - left) * ratio, (y - top) * height / h
        if not (7 <= u <= WIDTH - 7 and 7 <= v <= height - 7):
            raise ValueError(f"{path.name}, точка у края карты: {p}")
        return u, v

    def color(code):
        c.set_source_rgb(*(v / 255 for v in bytes.fromhex(code)))

    def outline(width):
        color("ffffff")
        c.set_line_width(width)
        c.stroke_preserve()

    def label(text, x, y, size, anchor):
        c.set_font_size(size)
        x -= anchor * c.text_extents(text)[4]
        c.move_to(x, y)
        c.text_path(text)
        a, b, d, e = c.path_extents()
        if min(a, b, WIDTH - d, height - e) < 3:
            raise ValueError(f"{path.name}, подпись за краем карты: {text}")
        outline(3.7)
        color("162734")
        c.fill()

    for segment in segments:
        c.new_sub_path()
        for p in segment:
            c.line_to(*xy(p))
    outline(6.3)
    color("85205f")
    c.set_line_width(3.6)
    c.stroke()

    if markers is None:
        markers = endpoints(segments)
        if math.dist(xy(markers[0]["point"]), xy(markers[1]["point"])) < 16:
            markers = markers[:1]
            markers[0]["label"] = "Старт / финиш"
    for marker in markers:
        x, y = xy(marker["point"])
        name = marker["label"]
        dx, dy = marker.get("offset", (-11 if x > WIDTH / 2 else 11, -9 if y > height / 2 else 20))
        c.arc(x, y, 6.2, 0, math.tau)
        outline(2.4)
        color(marker.get("color", "a53218"))
        c.fill()
        label(name, x + dx, y + dy, 17, int(dx < 0))

    lat = segments[0][0][1]
    pixels_per_metre = ratio * 256 * 2**z / (math.tau * 6378137 * math.cos(math.radians(lat)))
    metres = min(
        (k * 10**n for k in (1, 2, 5) for n in range(8)),
        key=lambda m: abs(math.log(m * pixels_per_metre / 90)),
    )
    length = metres * pixels_per_metre
    base = height - 18
    c.move_to(20, base - 7)
    c.line_to(20, base)
    c.line_to(20 + length, base)
    c.line_to(20 + length, base - 7)
    outline(5)
    color("132b39")
    c.set_line_width(2)
    c.stroke()
    label(
        f"{metres // 1000} км" if metres >= 1000 else f"{metres} м",
        20 + length / 2,
        base - 11,
        14,
        0.5,
    )
    if path.suffix in (".jpg", ".jpeg"):
        from PIL import Image

        surface.flush()
        # Cairo RGB24 stores native-endian 32-bit words with an unused byte.
        mode = "BGRX" if sys.byteorder == "little" else "XRGB"
        image = Image.frombytes(
            "RGB",
            (surface.get_width(), surface.get_height()),
            bytes(surface.get_data()),
            "raw",
            mode,
            surface.get_stride(),
        )
        image = image.resize((1000, round(1000 * height / WIDTH)), Image.Resampling.LANCZOS)
        image.save(path, quality=88, subsampling=0, optimize=True)
    else:
        surface.write_to_png(str(path))

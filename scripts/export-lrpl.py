#!/usr/bin/env python3
"""Export selected LRPL photos and report metadata from a read-only SQLite snapshot."""

import argparse
import csv
import hashlib
import io
import json
import re
import sqlite3
import sys
import tempfile
from contextlib import closing
from datetime import timedelta, timezone
from pathlib import Path
from urllib.parse import urlparse

from PIL import Image, ImageOps
from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from lrpl.annotations import ASSETS, validate_document
from lrpl.webapp import normalized_time, parse_iso_datetime


def selected_photos(database, report, keys):
    with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        rows = db.execute(
            """
            SELECT ROW_NUMBER() OVER (
                       PARTITION BY b.report_id, x.logical_day
                       ORDER BY x.normalized_at, p.relative_path, x.photo_key, p.id
                   ) AS day_number,
                   b.report_id, b.local_time_offset_seconds, b.calibration_json, r.path,
                   p.id, p.camera, p.relative_path, p.captured_at, x.photo_key, x.logical_day,
                   x.normalized_at, x.result_json, x.hidden, x.frozen, a.document_json
            FROM batch_photos x JOIN batches b ON x.batch_id=b.id
            JOIN photo_roots r ON b.root_id=r.id JOIN photos p ON p.id=x.photo_id
            LEFT JOIN photo_annotations a ON a.photo_id=p.id
            WHERE x.included_in_report=1 AND (? IS NULL OR b.report_id=?)
            ORDER BY x.logical_day IS NULL, x.logical_day, day_number
        """,
            (report, report),
        ).fetchall()
    if not rows:
        raise ValueError("Нет отобранных фото.")
    reports = sorted({row["report_id"] for row in rows})
    if len(reports) > 1:
        raise ValueError("Укажите --report из списка " + ", ".join(reports))
    if keys:
        missing = set(keys) - {row["photo_key"] for row in rows}
        if missing:
            raise ValueError("Нет в отборе: " + ", ".join(sorted(missing)))
        rows = [row for row in rows if row["photo_key"] in keys]
    return rows


TRANSLIT = str.maketrans(
    {
        **dict(zip("абвгдезийклмнопрстуфыэ", "abvgdeziyklmnoprstufye", strict=True)),
        "ё": "yo",
        "ж": "zh",
        "х": "kh",
        "ц": "ts",
        "ч": "ch",
        "ш": "sh",
        "щ": "shch",
        "ъ": "",
        "ь": "",
        "ю": "yu",
        "я": "ya",
    }
)


def photo_filename(day, number, local, key, caption):
    slug = re.sub("[^a-z0-9]+", "-", caption.lower().translate(TRANSLIT)).strip("-")
    if len(slug) > 60:
        slug = slug[:61].rsplit("-", 1)[0][:60].rstrip("-")
    day_part = f"{day:02d}" if day is not None else "xx"
    stamp = local.strftime("%m.%d_%H.%M.%S") if local else "00.00_00.00.00"
    suffix = f"_{slug}" if slug else ""
    return f"{day_part}_{number:03d}_{stamp}_{key}{suffix}.jpg"


def renderer(browser):
    page = browser.new_page()
    files = {
        "annotation-geometry.mjs": "text/javascript",
        "photo-caption.mjs": "text/javascript",
        "DejaVuSans.ttf": "font/ttf",
    }

    def serve(route):
        name = urlparse(route.request.url).path.lstrip("/")
        if not name:
            route.fulfill(
                content_type="text/html",
                body="""<!doctype html><meta charset="utf-8">
                <style>@font-face{font-family:LRPLAnnotations;src:url(/DejaVuSans.ttf)}
                body{margin:0}img,svg{position:absolute;inset:0;width:100%;height:100%}</style>
                <img><svg xmlns="http://www.w3.org/2000/svg"></svg>""",
            )
        elif name in files:
            route.fulfill(path=ASSETS / name, content_type=files[name])
        else:
            route.abort()

    page.route("**/*", serve)
    page.goto("http://lrpl.local/")
    page.evaluate("""async () => {
        const {renderAnnotations} = await import('/annotation-geometry.mjs');
        const {renderPhotoCaption} = await import('/photo-caption.mjs');
        await document.fonts.load('16px LRPLAnnotations');
        window.drawPhoto = async ({image, doc, display}) => {
            const img = document.querySelector('img');
            img.src = image;
            await img.decode();
            const svg = document.querySelector('svg');
            renderAnnotations(svg, doc);
            renderPhotoCaption(svg, doc, display);
        };
    }""")
    return page


def render(page, row, directory, width, quality):
    import base64

    key = row["photo_key"] or row["id"]
    if not re.fullmatch(r"[a-zA-Z0-9_-]+", key):
        raise ValueError("Некорректный ID фото")
    root = Path(row["path"]).resolve()
    source = (root / row["relative_path"]).resolve()
    if not source.is_relative_to(root):
        raise ValueError("Фото за пределами каталога")
    raw = source.read_bytes()
    with Image.open(io.BytesIO(raw)) as original:
        image = ImageOps.exif_transpose(original)
    canvas = {"width": image.width, "height": image.height}
    doc = {"canvas": canvas, "elements": []}
    if row["document_json"]:
        doc = validate_document(json.loads(row["document_json"]))
        if (
            doc["canvas"] != canvas
            or doc["source_revision"] != "sha256:" + hashlib.sha256(raw).hexdigest()
        ):
            raise ValueError(f"Исходник {source} изменился после разметки")
    if image.width > width:
        image = image.resize(
            (width, max(1, round(image.height * width / image.width))), Image.Resampling.LANCZOS
        )
    moment = parse_iso_datetime(row["normalized_at"])
    if moment is None and row["captured_at"]:
        offset = json.loads(row["calibration_json"]).get(row["camera"], 0)
        moment = normalized_time(parse_iso_datetime(row["captured_at"]), offset)
    zone = timezone(timedelta(seconds=row["local_time_offset_seconds"] or 0))
    local = moment.astimezone(zone) if moment else None
    target = directory / photo_filename(
        row["logical_day"], row["day_number"], local, key, doc.get("caption", {}).get("text", "")
    )
    display = {
        "date": local.strftime("%d.%m.%Y") if local else "Дата неизвестна",
        "time": local.strftime("%H:%M") if local else "Время неизвестно",
    }
    buf = io.BytesIO()
    image.convert("RGB").save(buf, "PNG", compress_level=1)
    page.set_viewport_size({"width": image.width, "height": image.height})
    page.evaluate(
        "data => window.drawPhoto(data)",
        {
            "image": "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode(),
            "doc": doc,
            "display": display,
        },
    )
    page.screenshot(path=target, type="jpeg", quality=quality)
    position = json.loads(row["result_json"]).get("position") or {}
    return {
        "filename": target.name,
        "photo_key": key,
        "original": row["relative_path"],
        "report_id": row["report_id"],
        "logical_day": row["logical_day"],
        "local_time": local.isoformat() if local else None,
        "utc_time": moment.astimezone(timezone.utc).isoformat() if moment else None,
        "caption": doc.get("caption", {}).get("text", ""),
        "latitude": position.get("latitude"),
        "longitude": position.get("longitude"),
        "elevation": position.get("elevation"),
        "track_id": position.get("track_id"),
        "track_name": position.get("track_name"),
        "camera": row["camera"],
        "width": image.width,
        "height": image.height,
        "included_in_report": 1,
        "hidden": row["hidden"],
        "frozen": row["frozen"],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database", type=Path)
    parser.add_argument("output", type=Path, help="Новый каталог выгрузки")
    parser.add_argument("--report")
    parser.add_argument("--keys", nargs="+", help="Только указанные ID фото")
    parser.add_argument("--width", type=int, default=1200)
    parser.add_argument("--quality", type=int, default=90)
    args = parser.parse_args()
    if args.width < 1 or not 1 <= args.quality <= 100:
        parser.error("Нужны положительная ширина и качество 1–100")
    if args.output.exists():
        parser.error("Выберите новый каталог для выгрузки")
    rows = selected_photos(args.database, args.report, args.keys)
    keys = [row["photo_key"] or row["id"] for row in rows]
    if len(set(keys)) != len(keys):
        raise ValueError("Повторный ID фото")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=args.output.parent) as tmp:
        directory = Path(tmp)
        metadata = []
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            page = renderer(browser)
            for i, row in enumerate(rows, 1):
                print(f"{i}/{len(rows)} {row['relative_path']}", flush=True)
                metadata.append(render(page, row, directory, args.width, args.quality))
            browser.close()
        (directory / "photos.json").write_text(
            json.dumps(metadata, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        with (directory / "photos.csv").open("w", encoding="utf-8-sig", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=list(metadata[0]))
            writer.writeheader()
            writer.writerows(metadata)
        directory.rename(args.output)


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, sqlite3.Error) as error:
        sys.exit(str(error))

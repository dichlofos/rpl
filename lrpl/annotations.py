"""Local, non-destructive photo annotations. No annotation data is sent to Center."""

import hashlib
import math
import re
from pathlib import Path

from PIL import Image, ImageOps

ASSETS = Path(__file__).with_name("assets")
MAX_ELEMENTS = 200


class AnnotationConflict(ValueError):
    pass


def source_info(photo):
    stat = photo.path.stat()
    if stat.st_size != photo.file_size or stat.st_mtime_ns != photo.file_mtime_ns:
        raise AnnotationConflict("Фото изменилось после сканирования. Перезапустите LRPL.")
    digest = hashlib.sha256()
    with photo.path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    with Image.open(photo.path) as image:
        width, height = image.size
        if image.getexif().get(274) in {5, 6, 7, 8}:
            width, height = height, width
    return {
        "source_revision": f"sha256:{digest.hexdigest()}",
        "canvas": {"width": width, "height": height},
    }


def _number(value, minimum, maximum):
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or not minimum <= value <= maximum
    ):
        raise ValueError("Некорректное число в аннотации.")
    return value


def _point(value):
    if not isinstance(value, list) or len(value) != 2:
        raise ValueError("Точка должна содержать две координаты.")
    return [_number(v, 0, 1) for v in value]


def default_caption():
    return {
        "text": "",
        "dock": "bottom-left",
        "position": [0, 0],
        "style": "light-label",
        "size": 0.04,
    }


def validate_caption(value):
    if not isinstance(value, dict):
        raise ValueError("Некорректная подпись фотографии.")  # noqa: TRY004
    if not isinstance(value.get("text"), str) or len(value["text"]) > 2000:
        raise ValueError("Подпись фотографии должна содержать не более 2000 символов.")
    if value.get("dock") not in ("top-left", "top-right", "bottom-left", "bottom-right", "free"):
        raise ValueError("Неизвестная привязка подписи фотографии.")
    if value.get("style") not in ("light-label", "dark-label"):
        raise ValueError("Неизвестный стиль подписи фотографии.")
    return {
        "text": value["text"],
        "dock": value["dock"],
        "position": _point(value.get("position")),
        "style": value["style"],
        "size": _number(value.get("size"), 0.01, 0.15),
    }


def validate_document(document):
    if (
        not isinstance(document, dict)
        or type(document.get("version")) is not int
        or document["version"] != 1
    ):
        raise ValueError("Неизвестный формат аннотаций.")
    source = document.get("source_revision")
    if not isinstance(source, str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", source):
        raise ValueError("Некорректная ревизия фотографии.")
    canvas = document.get("canvas")
    if not isinstance(canvas, dict) or any(
        type(canvas.get(k)) is not int or not 1 <= canvas[k] <= 100_000 for k in ("width", "height")
    ):
        raise ValueError("Некорректный размер фотографии.")
    elements = document.get("elements")
    if not isinstance(elements, list) or len(elements) > MAX_ELEMENTS:
        raise ValueError("Допускается не более 200 элементов.")
    clean = []
    ids = set()
    for element in elements:
        if not isinstance(element, dict):
            raise ValueError("Некорректный элемент.")  # noqa: TRY004
        eid = element.get("id")
        if (
            not isinstance(eid, str)
            or not re.fullmatch(r"[a-zA-Z0-9_-]{1,80}", eid)
            or eid in ids
            or eid == "__caption__"
        ):
            raise ValueError("Некорректный или повторяющийся идентификатор элемента.")
        ids.add(eid)
        kind = element.get("type")
        item = {"id": eid, "type": kind}
        if kind == "label":
            text = element.get("text")
            if not isinstance(text, str) or len(text) > 2000:
                raise ValueError("Подпись должна содержать не более 2000 символов.")
            if element.get("anchor") not in ("start", "middle", "end"):
                raise ValueError("Неизвестное выравнивание текста.")
            if element.get("style") not in ("light-label", "dark-label"):
                raise ValueError("Неизвестный стиль текста.")
            item.update(
                text=text,
                position=_point(element.get("position")),
                anchor=element["anchor"],
                style=element["style"],
                size=_number(element.get("size"), 0.01, 0.15),
            )
        elif kind == "arrow":
            points = element.get("points")
            if not isinstance(points, list) or not 2 <= len(points) <= 64:
                raise ValueError("Стрелка должна содержать от 2 до 64 узлов.")
            if len({tuple(_point(p)) for p in points}) < 2:
                raise ValueError("У стрелки должны быть хотя бы две различные точки.")
            line_type = element.get("line_type")
            if line_type not in ("straight", "polyline", "smooth") or (
                line_type == "straight" and len(points) != 2
            ):
                raise ValueError("Некорректный тип стрелки.")
            if element.get("style") not in ("white-arrow", "dark-arrow"):
                raise ValueError("Неизвестный стиль стрелки.")
            item.update(
                points=[_point(p) for p in points],
                line_type=line_type,
                style=element["style"],
                width=_number(element.get("width"), 0.001, 0.025),
            )
        else:
            raise ValueError("Неизвестный тип элемента.")
        if kind != "label" or text.strip():
            clean.append(item)
    return {
        "version": 1,
        "source_revision": source,
        "canvas": dict(canvas),
        "elements": clean,
        "caption": validate_caption(document.get("caption", default_caption())),
    }


def annotation_image(path, max_size=(3200, 2400)):
    # The editor and the JSON canvas share the displayed EXIF orientation.
    import io

    with Image.open(path) as image:
        image = ImageOps.exif_transpose(image)
        image.thumbnail(max_size)
        if image.mode != "RGB":
            image = image.convert("RGB")
        output = io.BytesIO()
        image.save(output, format="JPEG", quality=92)
        return output.getvalue()


def load_annotations(index, photo):
    source = source_info(photo)
    saved = index.photo_annotation(photo.id)
    document = saved["document"] if saved else {"version": 1, **source, "elements": []}
    document = {**document, "caption": document.get("caption", default_caption())}
    return {
        "document": document,
        "revision": saved["revision"] if saved else 0,
        "source": source,
        "source_changed": document["source_revision"] != source["source_revision"],
    }


def save_annotations(index, photo, payload):
    if (
        not isinstance(payload, dict)
        or type(payload.get("revision")) is not int
        or payload["revision"] < 0
    ):
        raise ValueError("Не указана ревизия аннотаций.")
    document = validate_document(payload.get("document"))
    source = source_info(photo)
    if (
        document["source_revision"] != source["source_revision"]
        or document["canvas"] != source["canvas"]
    ):
        raise AnnotationConflict(
            "Фотография изменилась. Откройте редактор заново и проверьте аннотации."
        )
    revision = index.save_photo_annotation(photo.id, document, payload["revision"])
    return {"revision": revision, "document": document}

import json
from copy import deepcopy

import pytest
from PIL import Image

from lrpl.annotations import (
    AnnotationConflict,
    load_annotations,
    save_annotations,
    validate_document,
)
from lrpl.index import LocalIndex
from lrpl.webapp import AppState, annotation_warning, photo_art


@pytest.fixture
def indexed_photo(tmp_path):
    path = tmp_path / "rotated.jpg"
    exif = Image.Exif()
    exif[274] = 6
    Image.new("RGB", (120, 80), "blue").save(path, exif=exif)
    index = LocalIndex(tmp_path / "state" / "lrpl.sqlite3")
    photos, _ = index.scan(tmp_path)
    yield index, photos[0]
    index.close()


def label(text="Вершина <script>alert(1)</script>"):
    return {
        "id": "label-1",
        "type": "label",
        "text": text,
        "position": [0.2, 0.5],
        "anchor": "start",
        "style": "light-label",
        "size": 0.04,
    }


def test_local_annotations_persist_with_orientation_and_conflict_protection(indexed_photo):
    index, photo = indexed_photo
    original = photo.path.read_bytes()
    initial = load_annotations(index, photo)
    assert initial["document"]["canvas"] == {"width": 80, "height": 120}
    assert initial["revision"] == 0
    doc = initial["document"]
    doc["elements"] = [label()]
    saved = save_annotations(index, photo, {"document": doc, "revision": 0})
    assert saved["revision"] == 1
    assert load_annotations(index, photo)["document"] == doc
    with pytest.raises(AnnotationConflict, match="другом окне"):
        save_annotations(index, photo, {"document": doc, "revision": 0})
    # A second index represents a later run of LRPL, not just an in-memory cache.
    reopened = LocalIndex(index.path)
    assert load_annotations(reopened, photo)["document"] == doc
    reopened.close()
    assert photo.path.read_bytes() == original


def test_source_changes_and_revision_mismatch_are_not_silently_saved(indexed_photo):
    index, photo = indexed_photo
    initial = load_annotations(index, photo)
    changed = deepcopy(initial["document"])
    changed["source_revision"] = "sha256:" + "0" * 64
    with pytest.raises(AnnotationConflict):
        save_annotations(index, photo, {"document": changed, "revision": 0})
    Image.new("RGB", (100, 100), "red").save(photo.path)
    with pytest.raises(AnnotationConflict, match="изменилось"):
        load_annotations(index, photo)
    assert index.photo_annotation(photo.id) is None


def test_annotations_are_escaped_in_thumbnails_and_no_labels_is_derived(indexed_photo):
    index, photo = indexed_photo
    state = AppState(photo.path.parent, [photo], [], index=index)
    assert "Нет подписей" in annotation_warning(state, photo.id, True)
    assert annotation_warning(state, photo.id, False) == ""
    doc = load_annotations(index, photo)["document"]
    doc["elements"] = [label()]
    save_annotations(index, photo, {"document": doc, "revision": 0})
    html = photo_art(state, photo.id, photo.path.name)
    assert "<script>alert" not in html
    assert "&lt;script&gt;" in html
    assert "hidden" not in annotation_warning(state, photo.id, True)
    doc["caption"]["text"] = "Основная подпись"
    save_annotations(index, photo, {"document": doc, "revision": 1})
    assert "hidden" in annotation_warning(state, photo.id, True)
    doc["caption"]["text"] = "  \n "
    save_annotations(index, photo, {"document": doc, "revision": 2})
    assert "hidden" not in annotation_warning(state, photo.id, True)
    # No ready flag or arrow-to-label link is stored in this format.
    stored = json.dumps(index.photo_annotation(photo.id))
    assert "ready" not in stored and "attached_to" not in stored


@pytest.mark.parametrize(
    "bad",
    [
        {"position": [float("nan"), 0.5]},
        {"position": [-0.1, 0.2]},
        {"size": True},
        {"size": 500},
        {"style": "url(javascript:bad)"},
        {"style": []},
        {"anchor": []},
        {"anchor": "bad"},
        {"text": "a" * 2001},
    ],
)
def test_invalid_annotation_geometry_and_text_are_rejected(indexed_photo, bad):
    index, photo = indexed_photo
    doc = load_annotations(index, photo)["document"]
    doc["elements"] = [{**label(), **bad}]
    with pytest.raises(ValueError):
        validate_document(doc)


def test_three_arrow_types_and_duplicate_points(indexed_photo):
    index, photo = indexed_photo
    doc = load_annotations(index, photo)["document"]
    for kind in ("straight", "polyline", "smooth"):
        doc["elements"] = [
            {
                "id": "arrow",
                "type": "arrow",
                "line_type": kind,
                "points": [[0.1, 0.2], [0.8, 0.7]],
                "style": "white-arrow",
                "width": 0.004,
            }
        ]
        assert validate_document(doc) == doc
    doc["elements"][0]["points"] = [[0.1, 0.2], [0.1, 0.2]]
    with pytest.raises(ValueError, match="различные"):
        validate_document(doc)


def test_legacy_annotations_gain_empty_corner_caption_without_losing_elements(indexed_photo):
    from lrpl.annotations import default_caption

    index, photo = indexed_photo
    doc = load_annotations(index, photo)["document"]
    doc.pop("caption")
    doc["elements"] = [label()]
    index.save_photo_annotation(photo.id, doc, 0)
    loaded = load_annotations(index, photo)["document"]
    assert loaded["caption"] == default_caption()
    assert loaded["elements"] == doc["elements"]
    loaded["caption"]["text"] = "Моя подпись"
    loaded["caption"]["date"] = "forged date must not be stored"
    saved = save_annotations(index, photo, {"document": loaded, "revision": 1})
    assert saved["document"]["caption"]["text"] == "Моя подпись"
    assert "date" not in saved["document"]["caption"]


@pytest.mark.parametrize(
    "bad",
    [{"dock": "bad"}, {"position": [-1, 0]}, {"text": 123}, {"size": True}, {"text": "x" * 2001}],
)
def test_caption_validation(indexed_photo, bad):
    index, photo = indexed_photo
    doc = load_annotations(index, photo)["document"]
    doc["caption"].update(bad)
    with pytest.raises(ValueError):
        save_annotations(index, photo, {"document": doc, "revision": 0})


def test_auto_caption_time_uses_corrected_local_time_and_updates(indexed_photo):
    from datetime import datetime

    index, photo = indexed_photo
    state = AppState(photo.path.parent, [photo], [], index=index)
    state.results = [
        {"id": photo.id, "normalized_at": datetime.fromisoformat("2026-07-18T23:44:59+00:00")}
    ]
    state.local_time_offset_seconds = 6 * 3600
    assert state.annotation_context(photo.id) == {"date": "19.07.2026", "time": "05:44"}
    state.local_time_offset_seconds = 0
    assert state.annotation_context(photo.id) == {"date": "18.07.2026", "time": "23:44"}
    state.results = []
    assert state.annotation_context(photo.id) == {
        "date": "Дата неизвестна",
        "time": "Время неизвестно",
    }


def test_save_drops_empty_labels_but_keeps_caption_block(indexed_photo):
    index, photo = indexed_photo
    doc = load_annotations(index, photo)["document"]
    doc["elements"] = [label(" \n\t "), {**label("Перевал"), "id": "real-label"}]
    result = save_annotations(index, photo, {"document": doc, "revision": 0})
    assert [element["id"] for element in result["document"]["elements"]] == ["real-label"]
    assert result["document"]["caption"]["text"] == ""
    assert index.photo_annotation(photo.id)["document"] == result["document"]

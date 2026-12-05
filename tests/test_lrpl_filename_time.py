from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

from PIL import Image

from lrpl.filename_time import filename_clock, recover_filename_times
from lrpl.index import IndexedPhoto, LocalIndex
from lrpl.webapp import AppState, page, results_table
from tests.test_lrpl_probe import make_jpeg
from tests.test_lrpl_web import FakeCenter


def photo(name, captured=None, camera="HONOR"):
    return IndexedPhoto(
        name,
        Path(name),
        name,
        1,
        1,
        captured,
        bool(captured and captured.tzinfo),
        camera,
        None,
        None,
    )


def references(camera="HONOR", delta=0):
    zone = timezone(timedelta(hours=6))
    return [
        photo(
            f"IMG_20260718_12000{i}.jpg",
            datetime(2026, 7, 18, 12, 0, i, tzinfo=zone) + timedelta(seconds=delta),
            camera,
        )
        for i in range(3)
    ]


def test_recovers_camera_zone_and_clock_offset_without_changing_exif():
    refs = [
        replace(p, captured_at=p.captured_at.replace(microsecond=895000))
        for p in references(delta=3600)
    ]
    missing = photo("IMG_20260719_125746.jpg", camera="unknown-camera")
    recovered = recover_filename_times([*refs, missing])
    assert len(recovered) == 1
    assert recovered[0].captured_at.isoformat() == "2026-07-19T13:57:46+06:00"
    assert recovered[0].camera == "HONOR"
    assert recovered[0].time_source == "filename"
    assert recovered[0].timezone_explicit
    assert missing.captured_at is None
    assert recover_filename_times([*refs, *recovered]) == []


def test_ambiguous_insufficient_and_untrusted_references_are_skipped():
    missing = photo("IMG_20260719_125746.jpg", camera="unknown-camera")
    refs = references()
    assert recover_filename_times([*refs[:2], missing]) == []
    copies = [replace(refs[0], path=Path(f"copy{i}") / refs[0].path) for i in range(5)]
    assert recover_filename_times([*copies, missing]) == []
    assert recover_filename_times([*refs, *references("Other"), missing]) == []
    assert (
        recover_filename_times([*(replace(p, time_source="filename") for p in refs), missing]) == []
    )
    assert (
        len(recover_filename_times([*refs, *references("Other"), replace(missing, camera="HONOR")]))
        == 1
    )
    inconsistent = [
        *refs,
        photo("IMG_20260718_130000.jpg", datetime(2026, 7, 18, 15, tzinfo=timezone.utc)),
    ]
    assert recover_filename_times([*inconsistent, missing]) == []


def test_filename_parser_rejects_bad_dates_and_keeps_milliseconds():
    assert filename_clock(Path("IMG_20260230_120000.jpg")) is None
    assert filename_clock(Path("DSC_1234.jpg")) is None
    assert filename_clock(Path("PXL_20260718_120000347.jpg"))[1].microsecond == 347000


def test_recovery_persists_and_assigns_days_without_editing_files(tmp_path):
    for i in range(3):
        make_jpeg(tmp_path / f"IMG_20260718_12000{i}.jpg", captured_at=f"2026:07:18 12:00:0{i}")
    missing_path = tmp_path / "IMG_20260718_120005.jpg"
    Image.new("RGB", (10, 10)).save(missing_path)
    original = missing_path.read_bytes()
    index_path = tmp_path / "state" / "lrpl.sqlite3"
    index = LocalIndex(index_path)
    photos, _ = index.scan(tmp_path)
    state = AppState(tmp_path, photos, [], index=index)
    state.client = FakeCenter()
    state.reports = [{"id": "report-1", "name": "Trip", "track_count": 1}]
    state.select_report("report-1")
    offsets = {str(c.index): "-03:00" for c in state.calibrations}
    state.match(offsets, 900)
    missing_id = next(p.id for p in photos if p.path == missing_path)
    reference_id = next(p.id for p in photos if p.path != missing_path)
    state.set_logical_day(reference_id, 7)
    state.set_report_inclusion(missing_id, True)
    assert sum(p.time_source == "filename" for p in state.photos) == 1
    offsets = {str(c.index): "-03:00" for c in state.calibrations}
    state.match(offsets, 900)
    result = next(item for item in state.results if item["path"] == missing_path.name)
    assert result["logical_day"] == 1
    assert result["included_in_report"]
    confirmed = next(item for item in state.results if item["id"] == reference_id)
    assert confirmed["logical_day"] == 7 and confirmed["day_confirmed"]
    assert result["normalized_at"].isoformat() == "2026-07-18T09:00:05+00:00"
    assert "Время восстановлено по имени файла" in results_table(state)
    assert 'formaction="/recover-times"' not in page(state)
    assert missing_path.read_bytes() == original
    index.close()
    index = LocalIndex(index_path)
    rescanned, _ = index.scan(tmp_path)
    restored = next(p for p in rescanned if p.path == missing_path)
    assert restored.captured_at.isoformat() == "2026-07-18T12:00:05"
    assert restored.time_source == "filename"
    assert recover_filename_times(rescanned) == []
    # Replacing a file discards its inferred clock and gives real EXIF priority.
    make_jpeg(missing_path, captured_at="2026:07:20 10:00:00")
    changed, _ = index.scan(tmp_path)
    updated = next(p for p in changed if p.path == missing_path)
    assert updated.captured_at.isoformat() == "2026-07-20T10:00:00"
    assert updated.time_source == "exif"
    index.close()


def test_filename_recovery_reports_photo_counts():
    photos = references() * 70 + [photo("IMG_20260719_125746.jpg", camera="unknown-camera")]
    updates = []
    recovered = recover_filename_times(photos, progress=lambda *args: updates.append(args))
    assert len(recovered) == 1
    assert ("references", 100, len(photos), 0) in updates
    assert ("references", 200, len(photos), 0) in updates
    assert updates[-1] == ("recovery", len(photos), len(photos), 1)
    assert all(0 <= current <= total == len(photos) for _, current, total, _ in updates)

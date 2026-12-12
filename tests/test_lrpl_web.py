import json
from datetime import datetime, timedelta, timezone
from io import BytesIO
from pathlib import Path

import pytest
from PIL import Image

from lrpl.center import CenterClient
from lrpl.index import LocalIndex
from lrpl.metadata import scan_photo_clocks
from lrpl.webapp import (
    AppState,
    compact_offset,
    format_local_time,
    format_offset,
    normalized_time,
    page,
    parse_offset,
    thumbnail_bytes,
    valid_origin,
)
from tests.test_lrpl_probe import make_jpeg


class FakeResponse:
    def __init__(self, payload):
        self.payload = json.dumps(payload).encode()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self):
        return self.payload


class FakeOpener:
    def __init__(self, responses):
        self.responses = iter(responses)
        self.requests = []

    def open(self, request, timeout):
        self.requests.append((request, timeout))
        return FakeResponse(next(self.responses))


class FakeCenter:
    def __init__(self):
        self.items = None
        self.batch = None

    def report_map(self, report_id):
        return {"type": "FeatureCollection", "features": []}

    def report_timelines(self, report_id):
        assert report_id == "report-1"
        return {
            "tracks": [
                {
                    "id": "1aa16638-a09a-4636-9a22-4fc051f60623",
                    "started_at": "2026-07-18T09:00:00Z",
                    "finished_at": "2026-07-18T09:30:00Z",
                }
            ]
        }

    def interpolate_positions(self, report_id, items, *, max_gap_seconds):
        assert report_id == "report-1"
        assert max_gap_seconds == 900
        self.items = items
        return [
            {
                "id": item["id"],
                "status": "matched",
                "position": {
                    "latitude": 50.0,
                    "longitude": 80.0,
                    "method": "interpolated",
                    "track_id": "1aa16638-a09a-4636-9a22-4fc051f60623",
                },
            }
            for item in items
        ]

    def confirm_photo_days(self, report_id, client_id, photos):
        self.confirmed_days = photos
        return len(photos)

    def register_photo_batch(self, report_id, client_id, name, calibration, photos):
        self.batch = {
            "report_id": report_id,
            "client_id": client_id,
            "name": name,
            "calibration": calibration,
            "photos": photos,
        }
        return {
            "batch": {"id": "server-batch", "client_id": client_id},
            "photos": [
                {
                    "id": f"server-{photo['client_id']}",
                    "client_id": photo["client_id"],
                    "photo_key": "4c7f1234",
                }
                for photo in photos
            ],
        }


def test_center_client_uses_bearer_and_refuses_remote_plain_http():
    opener = FakeOpener([{"reports": [{"id": "one"}]}])
    client = CenterClient("https://center.example/rpl/", "rpl_identifier_secret", opener=opener)

    assert client.list_reports() == [{"id": "one"}]
    request, timeout = opener.requests[0]
    assert request.full_url == "https://center.example/rpl/api/reports/"
    assert request.get_header("Authorization") == "Bearer rpl_identifier_secret"
    assert timeout == 30
    with pytest.raises(ValueError, match="HTTPS"):
        CenterClient("http://center.example/", "rpl_identifier_secret")


def test_center_client_chunks_large_interpolation_request():
    opener = FakeOpener([{"results": [{"id": "first"}]}, {"results": [{"id": "last"}]}])
    client = CenterClient("http://127.0.0.1:8000/", "rpl_identifier_secret", opener=opener)
    items = [{"id": str(index)} for index in range(10_001)]

    results = client.interpolate_positions("report", items)

    assert results == [{"id": "first"}, {"id": "last"}]
    assert len(opener.requests) == 2
    first_body = json.loads(opener.requests[0][0].data)
    second_body = json.loads(opener.requests[1][0].data)
    assert len(first_body["items"]) == 10_000
    assert len(second_body["items"]) == 1


def test_center_client_chunks_large_photo_batch_request():
    opener = FakeOpener(
        [
            {
                "batch": {"id": "server-batch", "client_id": "local-batch"},
                "photos": [{"client_id": "first"}],
            },
            {
                "batch": {"id": "server-batch", "client_id": "local-batch"},
                "photos": [{"client_id": "last"}],
            },
        ]
    )
    client = CenterClient("http://127.0.0.1:8000/", "rpl_identifier_secret", opener=opener)
    photos = [{"client_id": str(index)} for index in range(10_001)]

    result = client.register_photo_batch("report", "local-batch", "Photos", {}, photos)

    assert result["batch"]["id"] == "server-batch"
    assert result["photos"] == [{"client_id": "first"}, {"client_id": "last"}]
    assert len(opener.requests) == 2
    assert len(json.loads(opener.requests[0][0].data)["photos"]) == 10_000
    assert len(json.loads(opener.requests[1][0].data)["photos"]) == 1


def test_lightweight_clock_scan_reads_exif_without_full_analysis(tmp_path):
    make_jpeg(tmp_path / "photo.jpg", captured_at="2026:07:18 12:05:00")

    photos, failures = scan_photo_clocks(tmp_path)

    assert not failures
    assert len(photos) == 1
    assert photos[0].camera == "Test Camera"
    assert photos[0].captured_at.isoformat() == "2026-07-18T12:05:00"


def test_state_suggests_offset_and_sends_normalized_utc(tmp_path):
    index = LocalIndex(tmp_path / "state" / "lrpl.sqlite3")
    make_jpeg(tmp_path / "photo.jpg", captured_at="2026:07:18 12:05:00")
    indexed, _ = index.scan(tmp_path)
    photo = indexed[0]
    state = AppState(tmp_path, [photo], [], index=index)
    center = FakeCenter()
    state.client = center
    state.reports = [{"id": "report-1", "name": "Trip", "track_count": 1}]

    state.select_report("report-1")

    assert state.calibrations[0].suggested_offset_seconds == -3 * 60 * 60
    assert state.suggested_local_time_offset_seconds == 3 * 60 * 60
    counts = state.match({"0": "-03:00"}, 900)
    assert counts == {"matched": 1}
    assert center.items[0]["captured_at"] == "2026-07-18T09:05:00+00:00"
    assert state.results[0]["path"] == "photo.jpg"
    assert state.results[0]["photo_key"] == "4c7f1234"
    assert state.results[0]["logical_day"] == 1
    assert not state.results[0]["day_confirmed"]
    assert center.batch["photos"][0]["time_offset_seconds"] == -10_800
    assert center.batch["photos"][0]["placement"]["source"] == "track"
    rendered = page(state)
    assert f'href="/preview/{photo.id}"' in rendered
    assert f'src="/thumbnail/{photo.id}"' in rendered
    assert "file://" not in rendered
    assert "18.07 12:05:00 +3" in rendered
    assert "12:05:00.000" not in rendered
    assert 'id="results-map"' in rendered
    assert 'src="/assets/results-map.js?v=frozen-photos-1"' in rendered
    assert 'data-latitude="50.00000000"' in rendered
    assert (
        'href="https://nakarte.me/#m=17/50.000000/80.000000&amp;l=O'
        '&amp;q=50.000000%2C%2080.000000"' in rendered
    )

    state.set_logical_day(photo.id, 2)
    assert state.results[0]["logical_day"] == 2
    assert state.results[0]["day_confirmed"]
    assert center.batch["photos"][0]["logical_day"] == 2

    state.match({"0": "-03:00"}, 900)
    assert state.results[0]["logical_day"] == 2
    assert state.confirm_days() == 1

    state._analyze_similarity()
    assert state.similarity_job["status"] == "complete"
    assert state.results[0]["filter_status"] == "selected"
    assert center.batch["photos"][0]["filter_status"] == "selected"
    index.close()


def test_offsets_and_explicit_timezone_normalization():
    assert parse_offset("+03:30") == 12_600
    assert parse_offset("-03:00") == -10_800
    assert format_offset(-10_800) == "-03:00"
    assert compact_offset(10_800) == "+3"
    assert compact_offset(-12_600) == "−3:30"
    with pytest.raises(ValueError):
        parse_offset("3 hours")
    value = datetime(2026, 7, 18, 12, 0, tzinfo=timezone(timedelta(hours=3)))
    assert normalized_time(value, 0).isoformat() == "2026-07-18T09:00:00+00:00"
    assert format_local_time(value, 3 * 60 * 60) == "18.07 12:00:00 +3"


def test_origin_check_accepts_loopback_and_opaque_webview():
    assert valid_origin(None, 8123)
    assert valid_origin("null", 8123)
    assert valid_origin("http://127.0.0.1:8123", 8123)
    assert valid_origin("http://localhost:8123", 8123)
    assert not valid_origin("https://example.com", 8123)


def test_page_never_renders_center_token(tmp_path):
    state = AppState(Path(tmp_path), [], [])
    state.client = CenterClient("http://127.0.0.1:8000/", "rpl_identifier_topsecret")
    state.reports = []

    assert "topsecret" not in page(state)


def test_thumbnail_is_small_jpeg(tmp_path):
    path = tmp_path / "photo.jpg"
    make_jpeg(path)

    content = thumbnail_bytes(path, (80, 80))

    assert content.startswith(b"\xff\xd8")
    with Image.open(BytesIO(content)) as image:
        assert image.format == "JPEG"
        assert image.width <= 80
        assert image.height <= 80


def test_inline_similarity_selection_and_keep_all(tmp_path):
    from lrpl.webapp import result_days, results_table, review_results

    make_jpeg(tmp_path / "first.jpg", quality=95)
    make_jpeg(tmp_path / "second.jpg", quality=55)
    make_jpeg(tmp_path / "single.jpg", captured_at="2026:07:18 12:20:00")
    with_index = LocalIndex(tmp_path / "state" / "lrpl.sqlite3")
    photos, _ = with_index.scan(tmp_path)
    state = AppState(tmp_path, photos, [], index=with_index)
    state.client = FakeCenter()
    state.reports = [{"id": "report-1", "name": "Trip", "track_count": 1}]
    state.select_report("report-1")
    state.match({"0": "-03:00"}, 900)
    assert "не проверено" not in results_table(state)
    state.set_similarity_enabled(True)
    assert "не проверено" in results_table(state)
    state._analyze_similarity()
    stack = state.similarity_stacks[0]
    rendered = results_table(state)
    assert rendered.count('<template id="stack-') == 1
    assert rendered.count("<summary>ещё 1 похожих</summary>") == 2
    assert "похожих нет" in rendered
    assert "data-photo-preview" in rendered
    chosen = stack["members"][1]["id"]
    state.decide_similarity(stack["id"], "chosen", chosen)
    visible, _ = review_results(state)
    assert len(visible) == 2
    assert chosen in {item["id"] for item in visible}
    assert results_table(state).count("data-photo-row ") == 2
    state.set_similarity_enabled(False)
    plain = results_table(state)
    assert plain.count("data-photo-row ") == 3
    assert "similarity-row" not in plain and "<template" not in plain
    assert "Отбор похожих фото" in plain
    state.set_similarity_enabled(True)
    assert len(review_results(state)[0]) == 2
    # Alternatives remain available on the representative's day.
    chosen_day = next(item["logical_day"] for item in visible if item["id"] == chosen)
    chosen_page = result_days(state).index(chosen_day) + 1
    assert results_table(state, chosen_page).count('class="member"') == 2

    state._analyze_similarity(rapid_seconds=4.5)
    state.match({"0": "-03:00"}, 900)
    assert state.rapid_seconds == 4.5
    assert state.similarity_stacks[0]["decision"] == "chosen"
    state.decide_similarity(stack["id"], "keep_all")
    assert len(review_results(state)[0]) == 3
    assert all(photo["filter_status"] == "selected" for photo in state.client.batch["photos"])
    with_index.close()


@pytest.mark.parametrize("threshold", [-1, 3601, float("nan"), float("inf")])
def test_similarity_threshold_validation(tmp_path, threshold):
    state = AppState(tmp_path, [], [])
    with pytest.raises(ValueError, match="Порог"):
        state.start_similarity_analysis(threshold)


def test_photo_batch_chunks_by_utf8_bytes_and_preserves_every_photo():
    class EchoOpener:
        def __init__(self):
            self.requests = []

        def open(self, request, timeout):
            self.requests.append(request)
            payload = json.loads(request.data)
            return FakeResponse({"batch": {"id": "same-batch"}, "photos": payload["photos"]})

    opener = EchoOpener()
    client = CenterClient("http://127.0.0.1:8000/", "rpl_identifier_secret", opener=opener)
    photos = [{"client_id": str(i), "relative_path": "фотография" * 80} for i in range(2500)]
    result = client.register_photo_batch("report", "local-batch", "Поход", {"камера": 0}, photos)
    assert len(opener.requests) > 1
    assert all(len(request.data) <= 1024 * 1024 for request in opener.requests)
    assert result["photos"] == photos
    assert {json.loads(request.data)["client_id"] for request in opener.requests} == {"local-batch"}


def test_empty_photo_batch_still_registers_once():
    opener = FakeOpener([{"batch": {"id": "empty"}, "photos": []}])
    client = CenterClient("http://127.0.0.1:8000/", "rpl_identifier_secret", opener=opener)
    assert client.register_photo_batch("report", "local", "Empty", {}, []) == {
        "batch": {"id": "empty"},
        "photos": [],
    }
    assert len(opener.requests) == 1


def test_report_inclusion_survives_calibration_and_similarity(tmp_path):
    from lrpl.webapp import results_table

    make_jpeg(tmp_path / "photo.jpg")
    index = LocalIndex(tmp_path / "state" / "lrpl.sqlite3")
    photos, _ = index.scan(tmp_path)
    state = AppState(tmp_path, photos, [], index=index)
    state.client = FakeCenter()
    state.reports = [{"id": "report-1", "name": "Trip", "track_count": 1}]
    state.select_report("report-1")
    state.match({"0": "-03:00"}, 900)
    photo_id = photos[0].id
    assert not state.results[0]["included_in_report"]
    state.set_report_inclusion(photo_id, True)
    assert state.client.batch["photos"][0]["included_in_report"] is True
    assert 'class="photo-toggle report-toggle" type="submit" aria-pressed="true"' in results_table(
        state
    )
    state.match({"0": "-03:00"}, 900)
    state._analyze_similarity()
    assert state.results[0]["included_in_report"] is True
    assert index.report_inclusions(state.batch_id)[photo_id] is True
    state.set_report_inclusion(photo_id, False)
    assert state.client.batch["photos"][0]["included_in_report"] is False
    assert not state.results[0]["included_in_report"]
    with pytest.raises(ValueError, match="не найдена"):
        state.set_report_inclusion("unknown-photo", True)
    batch_id = state.batch_id
    index.close()
    reopened = LocalIndex(tmp_path / "state" / "lrpl.sqlite3")
    assert reopened.report_inclusions(batch_id)[photo_id] is False
    reopened.close()


def test_reopening_report_restores_results_without_interpolation_or_sync(tmp_path):
    make_jpeg(tmp_path / "photo.jpg")
    index = LocalIndex(tmp_path / "state" / "lrpl.sqlite3")
    photos, _ = index.scan(tmp_path)
    first = AppState(tmp_path, photos, [], index=index)
    first.client = FakeCenter()
    first.reports = [{"id": "report-1", "name": "Trip", "track_count": 1}]
    first.select_report("report-1")
    first.match({"0": "-03:00"}, 900)
    first.set_report_inclusion(photos[0].id, True)
    first.set_logical_day(photos[0].id, 5)
    first._analyze_similarity(rapid_seconds=0)

    class ReadOnlyCenter(FakeCenter):
        def interpolate_positions(self, *args, **kwargs):
            pytest.fail("Opening saved results must not interpolate positions")

        def register_photo_batch(self, *args, **kwargs):
            pytest.fail("Opening saved results must not synchronize the whole batch")

    resumed = AppState(tmp_path, photos, [], index=index)
    resumed.client = ReadOnlyCenter()
    resumed.reports = first.reports
    resumed.select_report("report-1")
    assert resumed.restored_results
    assert resumed.results == first.results
    assert resumed.offsets == first.offsets
    assert not resumed.similarity_enabled
    resumed.set_similarity_enabled(True)
    assert resumed.rapid_seconds == 0
    assert resumed.similarity_job["status"] == "complete"
    rendered = page(resumed)
    assert "Пересчитать привязку" in rendered
    assert "Открыть путешествие" in rendered
    assert "Открыто: <b>Trip</b>" in rendered
    assert 'id="calibration"' in rendered

    # A changed source file invalidates the saved placement before reuse.
    make_jpeg(tmp_path / "photo.jpg", captured_at="2026:07:18 13:00:00")
    changed, _ = index.scan(tmp_path)
    resumed.photos = tuple(changed)
    resumed.select_report("report-1")
    assert not resumed.results
    assert not resumed.restored_results
    index.close()


def test_day_navigation_columns_and_unassigned(tmp_path):
    from html.parser import HTMLParser

    from lrpl.webapp import day_navigation

    class Rows(HTMLParser):
        def __init__(self):
            super().__init__()
            self.rows = []

        def handle_starttag(self, tag, attrs):
            if tag == "tr":
                self.rows.append([])

        def handle_data(self, data):
            if data.startswith("День ") or data == "Без дня":
                self.rows[-1].append(data)

    state = AppState(tmp_path, [], [])
    state.results = [{"logical_day": day, "captured_at": None} for day in range(1, 13)]
    rendered = day_navigation(state, 6)
    parser = Rows()
    parser.feed(rendered)
    assert parser.rows == [
        ["День 01", "День 06", "День 11"],
        ["День 02", "День 07", "День 12"],
        ["День 03", "День 08"],
        ["День 04", "День 09"],
        ["День 05", "День 10"],
    ]
    assert 'href="/?page=6#days" aria-current="page">День 06' in rendered
    assert "Без дня" not in rendered
    state.results.append({"logical_day": None, "captured_at": None})
    assert 'href="/?page=13#days">Без дня' in day_navigation(state, 1)


def test_day_limit_after_visibility_filters(tmp_path):
    from lrpl.webapp import results_table

    make_jpeg(tmp_path / "photo.jpg")
    index = LocalIndex(tmp_path / "state" / "lrpl.sqlite3")
    photos, _ = index.scan(tmp_path)
    state = AppState(tmp_path, photos, [], index=index)
    state.client = FakeCenter()
    state.reports = [{"id": "report-1", "name": "Trip", "track_count": 1}]
    state.select_report("report-1")
    state.match({"0": "-03:00"}, 900)
    sample = state.results[0]
    state.results = [dict(sample, id=f"photo-{i}", logical_day=1) for i in range(501)]
    state.results.append(dict(sample, id="next-day", logical_day=2))
    rendered = results_table(state, 1)
    assert rendered.count('class="result-row"') == 300
    assert "Показаны первые 300 из 501" in rendered
    assert '/thumbnail/photo-299"' in rendered
    assert '/thumbnail/photo-300"' not in rendered
    state.results[0]["hidden"] = True
    state.results[1].update(frozen=True, included_in_report=True)
    filtered = results_table(state, 1)
    assert "Показаны первые 300 из 499" in filtered
    assert '/thumbnail/photo-301"' in filtered
    assert '/thumbnail/photo-302"' not in filtered
    assert 'aria-label="Всего фото: 501"' in filtered
    assert results_table(state, 1, True, True).count('class="result-row"') == 300
    for item in state.results[2:201]:
        item["hidden"] = True
    assert "Показаны первые" not in results_table(state, 1)
    assert 'data-photo-id="next-day"' not in rendered
    assert 'name="return_page" value="1"' in rendered
    rendered = results_table(state, 2)
    assert rendered.count("data-photo-row ") == 1
    assert 'data-photo-id="next-day"' in rendered
    assert 'name="return_page" value="2"' in rendered
    assert "Страницы:" not in rendered
    index.close()


def test_local_days_separate_tracks_starting_on_same_utc_date(tmp_path):
    class LocalDaysCenter(FakeCenter):
        def report_timelines(self, report_id):
            return {
                "tracks": [
                    {
                        "id": "track-18",
                        "started_at": "2026-07-18T00:47:17Z",
                        "finished_at": "2026-07-18T04:22:08Z",
                    },
                    {
                        "id": "track-19",
                        "started_at": "2026-07-18T23:44:24Z",
                        "finished_at": "2026-07-19T08:27:56Z",
                    },
                ]
            }

        def interpolate_positions(self, report_id, items, *, max_gap_seconds):
            self.items = items
            return [
                {"id": item["id"], "status": "unmatched", "reason": "no_track_match"}
                for item in items
            ]

    make_jpeg(tmp_path / "morning.jpg", captured_at="2026:07:18 22:30:00")
    make_jpeg(tmp_path / "evening.jpg", captured_at="2026:07:19 14:49:59")
    index = LocalIndex(tmp_path / "state" / "lrpl.sqlite3")
    photos, _ = index.scan(tmp_path)
    state = AppState(tmp_path, photos, [], index=index)
    state.client = LocalDaysCenter()
    state.reports = [{"id": "report-1", "name": "Trip", "track_count": 2}]
    state.select_report("report-1")
    state.match({"0": "+00:00"}, 900, 6 * 3600)
    assert state.track_days == {"track-18": 1, "track-19": 2}
    assert {item["logical_day"] for item in state.results} == {2}
    assert all(item["status"] == "unmatched" for item in state.results)
    assert [item["captured_at"] for item in state.client.items] == [
        "2026-07-19T14:49:59+00:00",
        "2026-07-18T22:30:00+00:00",
    ]
    from lrpl.webapp import day_navigation

    navigation = day_navigation(state, 1)
    assert "19.07" in navigation and "18.07" not in navigation
    resumed = AppState(tmp_path, photos, [], index=index)
    resumed.client = LocalDaysCenter()
    resumed.reports = state.reports
    resumed.select_report("report-1")
    assert resumed.restored_results
    assert resumed.local_time_offset_seconds == 6 * 3600
    assert resumed.track_days == state.track_days
    # Changing the display/day timezone does not change timestamps sent for positioning.
    reference_id = state.results[0]["id"]
    state.set_logical_day(reference_id, 9)
    original_times = list(state.client.items)
    state.match({"0": "+00:00"}, 900, 0)
    assert state.client.items == original_times
    confirmed = next(item for item in state.results if item["id"] == reference_id)
    assert confirmed["logical_day"] == 9 and confirmed["day_confirmed"]
    assert state.track_days == {"track-18": 1, "track-19": 1}
    index.close()


@pytest.mark.parametrize("local_offset, expected", [(6 * 3600, {1}), (0, {1, 2}), (-6 * 3600, {1})])
def test_days_without_tracks_use_local_photo_dates(tmp_path, local_offset, expected):
    class NoTracksCenter(FakeCenter):
        def report_timelines(self, report_id):
            return {"tracks": []}

        def interpolate_positions(self, report_id, items, *, max_gap_seconds):
            return [{"id": item["id"], "status": "unmatched"} for item in items]

    make_jpeg(tmp_path / "before.jpg", captured_at="2026:07:18 23:30:00")
    make_jpeg(tmp_path / "after.jpg", captured_at="2026:07:19 01:00:00")
    index = LocalIndex(tmp_path / "state" / "lrpl.sqlite3")
    photos, _ = index.scan(tmp_path)
    state = AppState(tmp_path, photos, [], index=index)
    state.client = NoTracksCenter()
    state.reports = [{"id": "report-1", "name": "Trip", "track_count": 0}]
    state.select_report("report-1")
    state.match({"0": "+00:00"}, 900, local_offset)
    assert {item["logical_day"] for item in state.results} == expected
    index.close()


def test_photo_after_last_track_extends_calendar(tmp_path):
    class FullTripCenter(FakeCenter):
        def report_timelines(self, report_id):
            return {
                "tracks": [
                    {
                        "id": f"track-{day}",
                        "started_at": f"2026-07-{day:02d}T06:00:00Z",
                        "finished_at": f"2026-07-{day:02d}T12:00:00Z",
                    }
                    for day in range(11, 31)
                ]
            }

        def interpolate_positions(self, report_id, items, *, max_gap_seconds):
            return [
                {"id": item["id"], "status": "unmatched", "reason": "after_track"} for item in items
            ]

    make_jpeg(tmp_path / "after.jpg", captured_at="2026:07:31 06:34:55")
    index = LocalIndex(tmp_path / "state" / "lrpl.sqlite3")
    photos, _ = index.scan(tmp_path)
    state = AppState(tmp_path, photos, [], index=index)
    state.client = FullTripCenter()
    state.reports = [{"id": "report-1", "name": "Trip", "track_count": 20}]
    state.select_report("report-1")
    state.match({"0": "+00:00"}, 900, 6 * 3600)
    assert state.results[0]["logical_day"] == 21
    assert state.results[0]["status"] == "unmatched"
    assert state.track_days["track-30"] == 20
    index.close()


def test_background_match_progress_duplicate_guard_and_failure(tmp_path):
    import threading

    entered = threading.Event()
    release = threading.Event()

    class BlockingCenter(FakeCenter):
        fail = False

        def interpolate_positions(self, report_id, items, *, max_gap_seconds):
            entered.set()
            assert release.wait(5)
            if self.fail:
                raise ValueError("Центр недоступен")
            return super().interpolate_positions(report_id, items, max_gap_seconds=max_gap_seconds)

    make_jpeg(tmp_path / "photo.jpg")
    index = LocalIndex(tmp_path / "state" / "lrpl.sqlite3")
    photos, _ = index.scan(tmp_path)
    state = AppState(tmp_path, photos, [], index=index)
    state.client = BlockingCenter()
    state.reports = [{"id": "report-1", "name": "Trip", "track_count": 1}]
    state.select_report("report-1")
    assert state.start_match({"0": "-03:00"}, 900, 3 * 3600)
    try:
        assert entered.wait(5)
        assert not state.start_match({"0": "-03:00"}, 900, 3 * 3600)
        rendered = page(state)
        assert '<progress aria-label="Обработано фотографий">' in rendered
        assert "Этап 3 из 5" in rendered
        assert 'http-equiv="refresh"' in rendered
        assert "disabled>Привязать фотографии" in rendered
        assert "Сопоставляем фотографии с треками" in rendered
    finally:
        release.set()
        state._match_thread.join(5)
    assert state.match_job["status"] == "complete"
    assert 'http-equiv="refresh"' not in page(state)
    state.client.fail = True
    assert state.start_match({"0": "-03:00"}, 900, 3 * 3600)
    state._match_thread.join(5)
    assert state.match_job["status"] == "error"
    assert "Центр недоступен" in state.error
    assert "disabled>Пересчитать привязку" not in page(state)
    # Retry succeeds after the remote failure is resolved.
    state.client.fail = False
    assert state.start_match({"0": "-03:00"}, 900, 3 * 3600)
    state._match_thread.join(5)
    assert state.match_job["status"] == "complete"
    index.close()


def test_progress_polling_is_allowed_by_page_security_policy():
    import logging

    from lrpl.webapp import handler_class

    handler = object.__new__(handler_class(None, logging.getLogger("test"), None))
    headers = {}
    handler.send_header = headers.__setitem__
    handler.secure_headers()
    directives = dict(
        directive.strip().split(" ", 1)
        for directive in headers["Content-Security-Policy"].split(";")
    )
    assert directives["connect-src"] == "'self'"
    assert directives["font-src"] == "'self'"
    assert "'self'" in directives["style-src"]
    assert directives["default-src"] == "'none'"
    assert headers["Cache-Control"] == "no-store"


def test_confirm_days_sends_only_pending_days_and_preserves_retry(tmp_path):
    make_jpeg(tmp_path / "photo.jpg")
    index = LocalIndex(tmp_path / "state" / "lrpl.sqlite3")
    photos, _ = index.scan(tmp_path)
    state = AppState(tmp_path, photos, [], index=index)
    state.client = FakeCenter()
    state.reports = [{"id": "report-1", "name": "Trip", "track_count": 1}]
    state.select_report("report-1")
    state.match({"0": "-03:00"}, 900)
    before = dict(state.results[0])

    def failed(*args):
        raise ValueError("Offline")

    state.client.confirm_photo_days = failed
    with pytest.raises(ValueError, match="Offline"):
        state.confirm_days()
    assert state.results[0] == before
    assert not index.day_assignments(tmp_path, "report-1")[photos[0].id][1]
    calls = []
    state.client.confirm_photo_days = lambda *args: calls.append(args)
    state.client.register_photo_batch = lambda *args: pytest.fail("Must not resend photo metadata")
    assert state.confirm_days() == 1
    assert len(calls) == 1
    assert calls[0][2] == [{"client_id": photos[0].id, "logical_day": 1}]
    assert state.results[0] == {**before, "day_confirmed": True}
    assert state.confirm_days() == 1
    assert len(calls) == 1
    index.close()


def test_center_confirmation_uses_compact_endpoint():
    opener = FakeOpener([{"confirmed": 1}])
    client = CenterClient("http://127.0.0.1:8000/", "rpl_identifier_secret", opener=opener)
    photos = [{"client_id": "photo", "logical_day": 2}]
    assert client.confirm_photo_days("report", "batch", photos) == 1
    request = opener.requests[0][0]
    assert request.full_url.endswith("/api/reports/report/confirm-photo-days/")
    assert json.loads(request.data) == {"client_id": "batch", "photos": photos}


def test_select_report_loads_map_context_without_extra_requests_on_render(tmp_path):
    class MapCenter(FakeCenter):
        calls = 0

        def report_map(self, report_id):
            self.calls += 1
            return {
                "type": "FeatureCollection",
                "features": [
                    {
                        "type": "Feature",
                        "geometry": {"type": "Point", "coordinates": [37.8, 55.8]},
                        "properties": {"kind": "waypoint", "name": "Camp"},
                    }
                ],
            }

    state = AppState(tmp_path, [], [])
    state.client = MapCenter()
    state.reports = [{"id": "report-1", "name": "Trip", "track_count": 1}]
    state.select_report("report-1")
    assert state.map_context["features"][0]["properties"]["name"] == "Camp"
    page(state)
    page(state)
    assert state.client.calls == 1


def test_hidden_photos_persist_and_only_appear_when_requested(tmp_path):
    from lrpl.webapp import results_table, review_results, similarity_cards

    make_jpeg(tmp_path / "first.jpg")
    make_jpeg(tmp_path / "second.jpg", quality=55)
    database = tmp_path / "state" / "lrpl.sqlite3"
    index = LocalIndex(database)
    photos, _ = index.scan(tmp_path)
    state = AppState(tmp_path, photos, [], index=index)
    state.client = FakeCenter()
    state.reports = [{"id": "report-1", "name": "Trip", "track_count": 1}]
    state.select_report("report-1")
    state.match({"0": "-03:00"}, 900)
    photo_id = photos[0].id
    state.set_report_inclusion(photo_id, True)
    state._analyze_similarity()
    state.set_photo_hidden(photo_id, True)
    assert state.results[0]["included_in_report"]
    assert photo_id not in {item["id"] for item in review_results(state)[0]}
    assert f'data-photo-id="{photo_id}"' not in results_table(state)
    assert f"/preview/{photo_id}" not in results_table(state)
    assert f"/preview/{photo_id}" not in similarity_cards(state, state.similarity_stacks)
    shown = results_table(state, show_hidden=True)
    assert f'data-photo-id="{photo_id}"' in shown
    assert "Вернуть фото" in shown
    assert "show_hidden=1#days" in shown
    assert 'name="show_hidden" value="1"' in shown
    state.match({"0": "-03:00"}, 900)
    assert state.results[0]["hidden"]
    assert "hidden" not in state.client.batch["photos"][0]
    batch_id = state.batch_id
    index.close()

    reopened = LocalIndex(database)
    resumed = AppState(tmp_path, photos, [], index=reopened)
    resumed.client = FakeCenter()
    resumed.reports = state.reports
    resumed.select_report("report-1")
    assert resumed.results[0]["hidden"]
    assert reopened.hidden_photos(batch_id) == {photo_id}
    other_batch = reopened.save_results(tmp_path, "another-report", {}, photos, state.results)
    assert reopened.hidden_photos(other_batch) == set()
    with pytest.raises(ValueError, match="не найдена"):
        resumed.set_photo_hidden("unknown", True)
    resumed.set_photo_hidden(photo_id, False)
    assert not resumed.results[0]["hidden"]
    assert resumed.results[0]["included_in_report"]
    assert f'data-photo-id="{photo_id}"' in results_table(resumed)
    assert reopened.hidden_photos(batch_id) == set()
    reopened.close()


def test_frozen_photo_stays_on_map_and_persists(tmp_path):
    from lrpl.webapp import results_table, review_results

    make_jpeg(tmp_path / "photo.jpg")
    index = LocalIndex(tmp_path / "index.sqlite3")
    photos, _ = index.scan(tmp_path)
    state = AppState(tmp_path, photos, [], index=index)
    state.client = FakeCenter()
    state.reports = [{"id": "report-1", "name": "Trip", "track_count": 1}]
    state.select_report("report-1")
    state.match({"0": "-03:00"}, 900)
    photo_id = photos[0].id
    assert "Больше не трогаем" not in results_table(state)
    with pytest.raises(ValueError, match="включённое в отчёт"):
        state.set_photo_frozen(photo_id, True)
    state.set_report_inclusion(photo_id, True)
    assert "Больше не трогаем" in results_table(state)
    state.set_photo_frozen(photo_id, True)
    assert review_results(state)[0] == []
    rendered = results_table(state)
    assert "data-frozen-map" in rendered
    assert 'class="result-row"' not in rendered
    assert f"/thumbnail/{photo_id}" not in rendered
    shown = results_table(state, show_frozen=True)
    assert 'class="result-row"' in shown
    assert "Разморозить" in shown
    assert "show_frozen=1#days" in shown
    state.match({"0": "-03:00"}, 900)
    assert state.results[0]["frozen"]
    resumed = AppState(tmp_path, photos, [], index=index)
    resumed.client = FakeCenter()
    resumed.reports = state.reports
    resumed.select_report("report-1")
    assert resumed.results[0]["frozen"]
    state.set_photo_hidden(photo_id, True)
    assert "data-frozen-map" not in results_table(state)
    state.set_photo_hidden(photo_id, False)
    state.set_report_inclusion(photo_id, False)
    assert not state.results[0]["frozen"]
    assert index.frozen_photos(state.batch_id) == set()
    index.close()


def test_day_navigation_counts_report_photos_including_hidden_and_frozen(tmp_path):
    from lrpl.webapp import day_navigation

    state = AppState(tmp_path, [], [])
    state.results = [
        {"logical_day": 1, "included_in_report": True, "hidden": True},
        {"logical_day": 1, "included_in_report": True, "frozen": True},
        {"logical_day": 1, "included_in_report": False},
        {"logical_day": 1, "included_in_report": False, "hidden": True},
        {"logical_day": 2, "included_in_report": False},
        {"logical_day": None, "included_in_report": True},
    ]
    rendered = day_navigation(state, 1)
    assert 'title="В отчёте" aria-label="В отчёте: 2">2</strong> / ' in rendered
    assert 'title="Не разобрано" aria-label="Не разобрано: 1">1</span> / ' in rendered
    assert 'title="Всего фото" aria-label="Всего фото: 4">4</span>' in rendered
    assert 'aria-label="В отчёте: 0"' in rendered
    assert 'aria-label="Не разобрано: 0"' in rendered

import argparse
import html
import io
import json
import logging
import secrets
import threading
import time
import webbrowser
from collections import Counter, defaultdict
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from PIL import Image, ImageOps

from .annotations import (
    ASSETS,
    AnnotationConflict,
    annotation_image,
    default_caption,
    load_annotations,
    save_annotations,
)
from .calibration import suggest_time_offsets
from .center import CenterClient, CenterError
from .filename_time import recover_filename_times
from .index import LocalIndex
from .logging_setup import product_event, setup_logging
from .results_map import RESULTS_MAP_JS
from .similarity import group_similar_photos, group_temporal_episodes, shooting_intervals

DAY_PHOTO_LIMIT = 300
MAX_FORM_SIZE = 1024 * 1024
SIMILARITY_EPISODE_GAP_SECONDS = 10
SIMILARITY_DIFFERENCE_HASH_DISTANCE = 24
SIMILARITY_PERCEPTUAL_HASH_DISTANCE = 10


def parse_iso_datetime(value):
    if not value:
        return None
    if value.endswith("Z"):
        value = value[:-1] + "+00:00"
    return datetime.fromisoformat(value)


def format_offset(seconds):
    sign = "+" if seconds >= 0 else "-"
    hours, minutes = divmod(abs(int(seconds)) // 60, 60)
    return f"{sign}{hours:02d}:{minutes:02d}"


def compact_offset(seconds):
    sign = "+" if seconds >= 0 else "−"
    hours, minutes = divmod(abs(int(seconds)) // 60, 60)
    return f"{sign}{hours}" if minutes == 0 else f"{sign}{hours}:{minutes:02d}"


def local_date(value, offset_seconds):
    zone = timezone(timedelta(seconds=offset_seconds))
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(zone).date()


def format_local_time(value, offset_seconds):
    if value is None:
        return "—"
    zone = timezone(timedelta(seconds=offset_seconds))
    local = value.astimezone(zone) if value.tzinfo else value.replace(tzinfo=zone)
    return f"{local:%d.%m %H:%M:%S} {compact_offset(offset_seconds)}"


def parse_offset(value):
    value = value.strip()
    if len(value) != 6 or value[0] not in "+-" or value[3] != ":":
        raise ValueError("Поправка должна иметь вид +HH:MM или -HH:MM.")
    try:
        hours = int(value[1:3])
        minutes = int(value[4:6])
    except ValueError as exc:
        raise ValueError("Поправка должна иметь вид +HH:MM или -HH:MM.") from exc
    if hours > 23 or minutes > 59:
        raise ValueError("Некорректная поправка времени.")
    seconds = (hours * 60 + minutes) * 60
    return seconds if value[0] == "+" else -seconds


def normalized_time(value, offset_seconds):
    if value.tzinfo is None:
        base = value.replace(tzinfo=timezone.utc)
    else:
        base = value.astimezone(timezone.utc)
    return base + timedelta(seconds=offset_seconds)


def valid_origin(origin, port):
    return (
        not origin
        or origin == "null"
        or origin
        in {
            f"http://127.0.0.1:{port}",
            f"http://localhost:{port}",
        }
    )


@dataclass(frozen=True)
class CameraCalibration:
    index: int
    name: str
    photo_count: int
    timed_count: int
    explicit_timezone_count: int
    captured_from: datetime | None
    captured_to: datetime | None
    suggested_offset_seconds: int


class AppState:
    def __init__(
        self, photo_root, photos, failures, *, center_url="", index=None, events_path=None
    ):
        self.photo_root = Path(photo_root).resolve()
        self.photos = tuple(photos)
        self.failures = tuple(failures)
        self.center_url = center_url
        self.index = index
        self.events_path = events_path
        self.client = None
        self.reports = []
        self.selected_report_id = None
        self.calibrations = []
        self.results = []
        self.restored_results = False
        self.batch_id = None
        self.offsets = {}
        self.local_time_offset_seconds = 0
        self.suggested_local_time_offset_seconds = 0
        self.map_context = {"type": "FeatureCollection", "features": []}
        self.track_starts = {}
        self.track_days = {}
        self.calendar_days = {}
        self.similarity_enabled = False
        self.similarity_stacks = []
        self.similarity_job = {"status": "idle", "current": 0, "total": 0, "message": ""}
        self.rapid_seconds = 3
        self.match_job = {"status": "idle", "step": 0, "message": ""}
        self.recovery_notice = ""
        self.error = ""
        self.csrf_token = secrets.token_urlsafe(32)
        self.lock = threading.RLock()

    def connect(self, center_url, token):
        client = CenterClient(center_url, token)
        reports = client.list_reports()
        with self.lock:
            self.center_url = center_url
            self.client = client
            self.reports = reports
            self.match_job = {"status": "idle", "step": 0, "message": ""}
            self.recovery_notice = ""
            self.selected_report_id = None
            self.calibrations = []
            self.results = []
            self.restored_results = False
            self.batch_id = None
            self.offsets = {}
            self.local_time_offset_seconds = 0
            self.suggested_local_time_offset_seconds = 0
            self.map_context = {"type": "FeatureCollection", "features": []}
            self.track_starts = {}
            self.track_days = {}
            self.calendar_days = {}
            self.similarity_stacks = []
            self.similarity_job = {"status": "idle", "current": 0, "total": 0, "message": ""}

    def select_report(self, report_id):
        if report_id not in {report["id"] for report in self.reports}:
            raise ValueError("Выбран неизвестный отчёт.")
        timeline = self.client.report_timelines(report_id)
        map_context = self.client.report_map(report_id)
        intervals = []
        track_starts = {}
        for track in timeline["tracks"]:
            start = parse_iso_datetime(track.get("started_at"))
            finish = parse_iso_datetime(track.get("finished_at"))
            if start and finish:
                intervals.append((start, finish))
                track_starts[track["id"]] = start

        grouped = defaultdict(list)
        for photo in self.photos:
            grouped[photo.camera].append(photo)
        calibrations = []
        for index, (camera, photos) in enumerate(sorted(grouped.items())):
            times = [photo.captured_at for photo in photos if photo.captured_at]
            explicit_count = sum(photo.timezone_explicit for photo in photos if photo.captured_at)
            if times and explicit_count == len(times):
                offset = 0
            else:
                suggestions = suggest_time_offsets(times, intervals)
                offset = suggestions[0].offset_seconds if suggestions else 0
            calibrations.append(
                CameraCalibration(
                    index=index,
                    name=camera,
                    photo_count=len(photos),
                    timed_count=len(times),
                    explicit_timezone_count=explicit_count,
                    captured_from=min(times) if times else None,
                    captured_to=max(times) if times else None,
                    suggested_offset_seconds=offset,
                )
            )
        explicit_offsets = [
            round(photo.captured_at.utcoffset().total_seconds())
            for photo in self.photos
            if photo.captured_at
            and photo.timezone_explicit
            and photo.captured_at.utcoffset() is not None
        ]
        if explicit_offsets:
            suggested_local_offset = Counter(explicit_offsets).most_common(1)[0][0]
        elif calibrations:
            weighted_offsets = [
                -calibration.suggested_offset_seconds
                for calibration in calibrations
                for _item in range(calibration.timed_count)
            ]
            suggested_local_offset = (
                Counter(weighted_offsets).most_common(1)[0][0] if weighted_offsets else 0
            )
        else:
            suggested_local_offset = 0
        with self.lock:
            self.match_job = {"status": "idle", "step": 0, "message": ""}
            self.recovery_notice = ""
            self.selected_report_id = report_id
            self.calibrations = calibrations
            self.results = []
            self.restored_results = False
            self.batch_id = None
            self.offsets = {}
            self.local_time_offset_seconds = suggested_local_offset
            self.suggested_local_time_offset_seconds = suggested_local_offset
            self.map_context = map_context
            self.track_starts = track_starts
            self.update_day_calendar(suggested_local_offset)
            self.similarity_stacks = []
            self.similarity_job = {"status": "idle", "current": 0, "total": 0, "message": ""}

        self.restore_results()

    def update_day_calendar(self, offset_seconds):
        track_dates = {
            track_id: local_date(start, offset_seconds)
            for track_id, start in self.track_starts.items()
        }
        dates = sorted(set(track_dates.values()))
        if len(dates) > 99:
            raise ValueError("В выбранных треках найдено больше 99 местных календарных дней.")
        self.calendar_days = {value: index + 1 for index, value in enumerate(dates)}
        self.track_days = {
            track_id: self.calendar_days[value] for track_id, value in track_dates.items()
        }

    def restore_results(self):
        if self.index is None:
            return
        saved = self.index.saved_results(self.photo_root, self.selected_report_id)
        if saved is None:
            return
        batch, rows = saved
        photos = {photo.id: photo for photo in self.photos}
        if not rows or set(photos) != {row["photo_id"] for row in rows}:
            return
        results = []
        for row in rows:
            result = json.loads(row["result_json"])
            # A missing server id means the previous synchronization never finished.
            if not result.get("status") or not row["server_id"]:
                return
            photo = photos[row["photo_id"]]
            moment = parse_iso_datetime(row["normalized_at"])
            results.append(
                {
                    **result,
                    "id": photo.id,
                    "path": photo.relative_path,
                    "camera": photo.camera,
                    "captured_at": photo.captured_at,
                    "normalized_at": moment,
                    "normalized_at_iso": row["normalized_at"],
                    "api_result": result,
                    "logical_day": row["logical_day"],
                    "day_confirmed": bool(row["day_confirmed"]),
                    "photo_key": row["photo_key"],
                    "filter_status": row["filter_status"],
                    "included_in_report": bool(row["included_in_report"]),
                    "hidden": bool(row["hidden"]),
                    "frozen": bool(row["frozen"]),
                }
            )
        results.sort(
            key=lambda item: (
                item["logical_day"] if item["logical_day"] is not None else 100,
                str(item["captured_at"] or ""),
                item["path"],
            )
        )
        self.batch_id = batch["id"]
        self.offsets = json.loads(batch["calibration_json"])
        if batch["local_time_offset_seconds"] is not None:
            self.local_time_offset_seconds = batch["local_time_offset_seconds"]
        self.update_day_calendar(self.local_time_offset_seconds)
        dates = sorted(
            set(self.calendar_days)
            | {
                local_date(item["normalized_at"], self.local_time_offset_seconds)
                for item in results
                if item["normalized_at"]
            }
        )
        self.calendar_days = {date: i + 1 for i, date in enumerate(dates)}
        self.track_days = {
            track_id: self.calendar_days[local_date(start, self.local_time_offset_seconds)]
            for track_id, start in self.track_starts.items()
        }
        self.results = results
        self.restored_results = True
        self.restore_similarity()

    def restore_similarity(self):
        if not self.similarity_enabled or self.batch_id is None:
            return
        self.similarity_stacks = self.index.similarity_stacks(self.batch_id)
        settings = self.index.similarity_settings(self.batch_id) or {}
        if self.similarity_stacks or settings:
            self.rapid_seconds = settings.get("rapid_seconds", 3)
            self.similarity_job = {
                "status": "complete",
                "current": len(self.photos),
                "total": len(self.photos),
                "message": "Ранее сохранённый анализ загружен.",
            }

    def set_similarity_enabled(self, enabled):
        if self.similarity_job["status"] == "running":
            raise ValueError("Дождитесь завершения анализа похожих кадров.")
        if enabled == self.similarity_enabled:
            return
        self.similarity_enabled = enabled
        if enabled:
            self.restore_similarity()
        else:
            self.similarity_stacks = []
            self.similarity_job = {"status": "idle", "current": 0, "total": 0, "message": ""}

    def recover_times(self):
        def progress(phase, current, total, recovered):
            label = "Проверяем имена и EXIF" if phase == "references" else "Восстанавливаем время"
            self.match_progress(
                1,
                f"{label}: {current} из {total}. Восстановлено: {recovered}.",
                current=current,
                total=total,
            )

        recovered = recover_filename_times(self.photos, progress=progress)
        self.match_progress(1, f"Сохраняем восстановленное время: {len(recovered)} фото…")
        if self.index is not None:
            self.index.save_filename_clocks(recovered)
        by_id = {photo.id: photo for photo in recovered}
        with self.lock:
            self.photos = tuple(by_id.get(photo.id, photo) for photo in self.photos)
            self.calibrations = [
                replace(
                    calibration,
                    photo_count=sum(p.camera == calibration.name for p in self.photos),
                    timed_count=sum(
                        p.camera == calibration.name and p.captured_at is not None
                        for p in self.photos
                    ),
                    explicit_timezone_count=sum(
                        p.camera == calibration.name and p.timezone_explicit for p in self.photos
                    ),
                )
                for calibration in self.calibrations
            ]
            missing = sum(photo.captured_at is None for photo in self.photos)
            self.recovery_notice = (
                f"Восстановлено время по именам: {len(recovered)}. Без времени осталось: {missing}."
            )
        return len(recovered)

    def start_match(self, offsets, max_gap_seconds, local_time_offset_seconds):
        with self.lock:
            if self.match_job["status"] == "running":
                return False
            if self.similarity_job["status"] == "running":
                raise ValueError("Дождитесь завершения анализа похожих кадров.")
            self.match_started_at = time.monotonic()
            self.match_job = {
                "status": "running",
                "step": 1,
                "message": "Восстанавливаем отсутствующее время по именам…",
            }
            self.error = ""
        self._match_thread = threading.Thread(
            target=self._match_worker,
            args=(dict(offsets), max_gap_seconds, local_time_offset_seconds),
            daemon=True,
        )
        self._match_thread.start()
        return True

    def _match_worker(self, offsets, max_gap_seconds, local_time_offset_seconds):
        try:
            counts = self.match(offsets, max_gap_seconds, local_time_offset_seconds)
            if self.events_path:
                product_event(self.events_path, "photos_matched", **dict(counts))
        except Exception as exc:
            logging.getLogger("lrpl").exception("Photo matching failed")
            with self.lock:
                self.error = f"Не удалось завершить привязку: {exc}"
                self.match_job = {
                    "status": "error",
                    "step": 0,
                    "message": "Пересчёт не завершён. Можно повторить.",
                }
        else:
            with self.lock:
                self.match_job = {
                    "status": "complete",
                    "step": 5,
                    "message": "Готово: привязка и логические дни сохранены.",
                }

    def match_progress(self, step, message, *, current=None, total=None):
        with self.lock:
            if self.match_job["status"] == "running":
                self.match_job = {
                    "status": "running",
                    "step": step,
                    "message": message,
                    "current": current,
                    "total": total,
                }

    def match(self, offset_values, max_gap_seconds, local_time_offset_seconds=None):
        offsets = {
            calibration.name: parse_offset(offset_values[str(calibration.index)])
            for calibration in self.calibrations
        }
        self.match_progress(1, "Восстанавливаем отсутствующее время по именам…")
        recovered = self.recover_times()
        if self.events_path:
            product_event(self.events_path, "filename_times_recovered", photos=recovered)
        self.match_progress(2, "Подготавливаем фотографии…")
        items = []
        photo_by_id = {}
        local_results = []
        for number, photo in enumerate(self.photos, 1):
            if number % 100 == 0:
                self.match_progress(
                    2,
                    f"Подготавливаем фотографии: {number} из {len(self.photos)}",
                    current=number,
                    total=len(self.photos),
                )
            moment = (
                normalized_time(photo.captured_at, offsets[photo.camera])
                if photo.captured_at
                else None
            )
            photo_by_id[photo.id] = (photo, moment)
            if photo.latitude is not None and photo.longitude is not None:
                local_results.append(
                    {
                        "id": photo.id,
                        "status": "matched",
                        "position": {
                            "latitude": photo.latitude,
                            "longitude": photo.longitude,
                            "elevation": None,
                            "method": "exif",
                        },
                    }
                )
            elif moment is not None:
                items.append({"id": photo.id, "captured_at": moment.isoformat()})
            else:
                local_results.append(
                    {"id": photo.id, "status": "invalid", "reason": "missing_time"}
                )
        self.match_progress(3, "Сопоставляем фотографии с треками в Центре…")
        results = local_results + self.client.interpolate_positions(
            self.selected_report_id, items, max_gap_seconds=max_gap_seconds
        )
        enriched = []
        for result in results:
            photo, moment = photo_by_id[result["id"]]
            enriched.append(
                {
                    **result,
                    "path": str(photo.path.relative_to(self.photo_root)),
                    "camera": photo.camera,
                    "captured_at": photo.captured_at,
                    "normalized_at": moment,
                    "normalized_at_iso": moment.isoformat() if moment else None,
                    "api_result": result,
                }
            )
        self.match_progress(4, "Назначаем логические дни по местному времени…")
        local_offset = (
            self.local_time_offset_seconds
            if local_time_offset_seconds is None
            else local_time_offset_seconds
        )
        self.update_day_calendar(local_offset)
        dates = sorted(
            set(self.calendar_days)
            | {
                local_date(moment, local_offset)
                for _photo, moment in photo_by_id.values()
                if moment
            }
        )
        if len(dates) > 99:
            raise ValueError(
                "Найдено больше 99 местных календарных дней; проверьте даты фотографий."
            )
        proposed_days = {value: index + 1 for index, value in enumerate(dates)}
        self.calendar_days = proposed_days
        self.track_days = {
            track_id: proposed_days[local_date(start, local_offset)]
            for track_id, start in self.track_starts.items()
        }
        stored_days = (
            self.index.day_assignments(self.photo_root, self.selected_report_id)
            if self.index is not None
            else {}
        )
        for item in enriched:
            photo, moment = photo_by_id[item["id"]]
            stored_day, confirmed = stored_days.get(photo.id, (None, False))
            position = item.get("position") or {}
            track_day = self.track_days.get(position.get("track_id"))
            if confirmed:
                logical_day = stored_day
            elif track_day is not None:
                logical_day = track_day
            elif moment:
                logical_day = proposed_days.get(local_date(moment, local_offset))
            else:
                logical_day = None
            item["logical_day"] = logical_day
            item["day_confirmed"] = confirmed
        enriched.sort(
            key=lambda item: (
                item["logical_day"] if item["logical_day"] is not None else 100,
                str(item["captured_at"] or ""),
                item["path"],
            )
        )
        with self.lock:
            self.restored_results = False
            self.results = enriched
            self.offsets = dict(offsets)
            self.local_time_offset_seconds = local_offset
        self.match_progress(5, "Сохраняем результаты в локальном индексе и Центре…")
        calibration = dict(offsets)
        if self.index is not None:
            batch_id = self.index.save_results(
                self.photo_root,
                self.selected_report_id,
                calibration,
                self.photos,
                enriched,
                local_time_offset_seconds=local_offset,
            )
            self.index.save_day_assignments(
                batch_id,
                {item["id"]: (item["logical_day"], item["day_confirmed"]) for item in enriched},
            )
            self.batch_id = batch_id
            statuses = self.index.filter_statuses(batch_id)
            inclusions = self.index.report_inclusions(batch_id)
            hidden = self.index.hidden_photos(batch_id)
            frozen = self.index.frozen_photos(batch_id)
            for item in enriched:
                item["filter_status"] = statuses.get(item["id"], "unreviewed")
                item["included_in_report"] = inclusions.get(item["id"], False)
                item["hidden"] = item["id"] in hidden
                item["frozen"] = item["id"] in frozen
            self.restore_similarity()
            self._sync_results(enriched)
        return Counter(item["status"] for item in enriched)

    def set_logical_day(self, photo_id, logical_day):
        if not 1 <= logical_day <= 99:
            raise ValueError("Логический день должен быть от 1 до 99.")
        result = next((item for item in self.results if item["id"] == photo_id), None)
        if result is None:
            raise ValueError("Фотография не найдена в текущей пачке.")
        result["logical_day"] = logical_day
        result["day_confirmed"] = True
        self.index.save_day_assignments(self.batch_id, {photo_id: (logical_day, True)})
        self._sync_results([result])

    def set_photo_frozen(self, photo_id, frozen):
        item = next((item for item in self.results if item["id"] == photo_id), None)
        if item is None:
            raise ValueError("Фотография не найдена.")
        self.index.set_photo_frozen(self.batch_id, photo_id, frozen)
        item["frozen"] = frozen

    def set_photo_hidden(self, photo_id, hidden):
        if self.index is None or self.batch_id is None:
            raise ValueError("Сначала откройте путешествие с привязанными фотографиями.")
        item = next((item for item in self.results if item["id"] == photo_id), None)
        if item is None:
            raise ValueError("Фотография не найдена.")
        self.index.set_photo_hidden(self.batch_id, photo_id, hidden)
        item["hidden"] = hidden

    def set_report_inclusion(self, photo_id, included):
        result = next((item for item in self.results if item["id"] == photo_id), None)
        if result is None:
            raise ValueError("Фотография не найдена.")
        self.index.set_report_inclusion(self.batch_id, photo_id, included)
        result["included_in_report"] = included
        if not included and result.get("frozen"):
            self.set_photo_frozen(photo_id, False)
        self._sync_results([result])

    def confirm_days(self):
        assigned = [item for item in self.results if item["logical_day"] is not None]
        pending = [item for item in assigned if not item["day_confirmed"]]
        for start in range(0, len(pending), 10_000):
            chunk = pending[start : start + 10_000]
            self.client.confirm_photo_days(
                self.selected_report_id,
                self.batch_id,
                [{"client_id": item["id"], "logical_day": item["logical_day"]} for item in chunk],
            )
            self.index.save_day_assignments(
                self.batch_id,
                {item["id"]: (item["logical_day"], True) for item in chunk},
            )
            for item in chunk:
                item["day_confirmed"] = True
        return len(assigned)

    def _sync_results(self, results, *, batch_id=None, report_id=None, offsets=None):
        batch_id = batch_id or self.batch_id
        report_id = report_id or self.selected_report_id
        offsets = offsets or self.offsets
        photo_by_id = {photo.id: photo for photo in self.photos}
        server_photos = [
            self._server_photo(
                photo_by_id[result["id"]],
                offsets[photo_by_id[result["id"]].camera],
                result,
            )
            for result in results
        ]
        response = self.client.register_photo_batch(
            report_id,
            batch_id,
            self.photo_root.name or "photos",
            offsets,
            server_photos,
        )
        self.index.save_server_response(batch_id, response)
        keys = {item["client_id"]: item["photo_key"] for item in response["photos"]}
        for item in results:
            if item["id"] in keys:
                item["photo_key"] = keys[item["id"]]

    def start_similarity_analysis(self, rapid_seconds=3):
        if not 0 <= rapid_seconds <= 3600:
            raise ValueError("Порог быстрых кадров должен быть от 0 до 3600 секунд.")
        if self.index is None or self.batch_id is None:
            raise ValueError("Сначала выполните калибровку и привязку фотографий.")
        with self.lock:
            if self.similarity_job["status"] == "running":
                return
            self.rapid_seconds = rapid_seconds
            self.similarity_job = {
                "status": "running",
                "current": 0,
                "total": len(self.photos),
                "message": "Подготовка анализа…",
            }
        thread = threading.Thread(
            target=self._analyze_similarity,
            args=(
                self.batch_id,
                self.selected_report_id,
                dict(self.offsets),
                self.results,
                rapid_seconds,
            ),
            daemon=True,
        )
        thread.start()

    def _analyze_similarity(
        self, batch_id=None, report_id=None, offsets=None, results=None, rapid_seconds=3
    ):
        batch_id = batch_id or self.batch_id
        report_id = report_id or self.selected_report_id
        offsets = offsets or self.offsets
        results = results or self.results
        try:

            def progress(current, total, path):
                with self.lock:
                    if self.batch_id != batch_id:
                        return
                    self.similarity_job.update(
                        current=current,
                        total=total,
                        message=f"Анализируется {path}",
                    )

            metadata, failures = self.index.analyze(self.photos, progress)
            photo_id_by_path = {photo.path: photo.id for photo in self.photos}
            stack_data = []
            exact_groups = defaultdict(list)
            for item in metadata:
                exact_groups[item.content_sha256].append(item)
            exact_paths = set()
            for copies in exact_groups.values():
                if len(copies) < 2:
                    continue
                exact_paths.update(item.path for item in copies)
                sharpest = max(copies, key=lambda item: item.sharpness)
                stack_data.append(
                    {
                        "kind": "exact",
                        "recommended": photo_id_by_path[sharpest.path],
                        "members": [photo_id_by_path[item.path] for item in copies],
                    }
                )
            episodes = group_temporal_episodes(
                [item for item in metadata if item.path not in exact_paths],
                gap_seconds=max(SIMILARITY_EPISODE_GAP_SECONDS, rapid_seconds),
            )
            for episode in episodes:
                if len(episode.photos) < 2:
                    continue
                stacks = group_similar_photos(
                    episode.photos,
                    window_seconds=max(episode.duration_seconds, SIMILARITY_EPISODE_GAP_SECONDS),
                    difference_hash_distance=SIMILARITY_DIFFERENCE_HASH_DISTANCE,
                    perceptual_hash_distance=SIMILARITY_PERCEPTUAL_HASH_DISTANCE,
                    rapid_seconds=rapid_seconds,
                )
                for stack in stacks:
                    if len(stack.photos) < 2:
                        continue
                    stack_data.append(
                        {
                            "kind": stack.kind,
                            "recommended": photo_id_by_path[stack.sharpest.path],
                            "members": [photo_id_by_path[item.path] for item in stack.photos],
                        }
                    )
            analyzed_ids = [photo_id_by_path[item.path] for item in metadata]
            self.index.save_similarity(
                batch_id, analyzed_ids, stack_data, settings={"rapid_seconds": rapid_seconds}
            )
            stacks = self.index.similarity_stacks(batch_id)
            statuses = self.index.filter_statuses(batch_id)
            with self.lock:
                if self.batch_id != batch_id:
                    return
                self.similarity_stacks = stacks
                for item in results:
                    item["filter_status"] = statuses.get(item["id"], "unreviewed")
                self.similarity_job = {
                    "status": "complete",
                    "current": len(metadata),
                    "total": len(self.photos),
                    "message": (f"Найдено стопок: {len(stacks)}; ошибок анализа: {len(failures)}."),
                }
            self._sync_results(
                results,
                batch_id=batch_id,
                report_id=report_id,
                offsets=offsets,
            )
            if self.events_path:
                product_event(
                    self.events_path,
                    "similarity_analysis_completed",
                    photos=len(metadata),
                    stacks=len(stacks),
                    failures=len(failures),
                )
        except Exception as exc:  # Background failures must remain visible in the UI and logs.
            logging.getLogger("lrpl").exception("Similarity analysis failed")
            if self.events_path:
                product_event(self.events_path, "similarity_analysis_failed", error=str(exc))
            with self.lock:
                if self.batch_id != batch_id:
                    return
                self.similarity_job = {
                    "status": "error",
                    "current": self.similarity_job.get("current", 0),
                    "total": len(self.photos),
                    "message": str(exc),
                }

    def decide_similarity(self, stack_id, decision, photo_id=None):
        self.index.decide_similarity(self.batch_id, stack_id, decision, photo_id)
        self.similarity_stacks = self.index.similarity_stacks(self.batch_id)
        statuses = self.index.filter_statuses(self.batch_id)
        affected_ids = {
            member["id"]
            for stack in self.similarity_stacks
            if stack["id"] == stack_id
            for member in stack["members"]
        }
        affected = []
        for item in self.results:
            item["filter_status"] = statuses.get(item["id"], "unreviewed")
            if item["id"] in affected_ids:
                affected.append(item)
        self._sync_results(affected)

    def annotation_context(self, photo_id):
        if getattr(self, "_caption_results", None) is not self.results:
            self._caption_results = self.results
            self._caption_times = {r["id"]: r.get("normalized_at") for r in self.results}
        moment = self._caption_times.get(photo_id)
        if moment is None:
            if getattr(self, "_caption_photos", None) is not self.photos:
                self._caption_photos = self.photos
                self._caption_photo_lookup = {p.id: p for p in self.photos}
            photo = self._caption_photo_lookup.get(photo_id)
            if photo and photo.captured_at:
                moment = normalized_time(photo.captured_at, self.offsets.get(photo.camera, 0))
        if moment is None:
            return {"date": "Дата неизвестна", "time": "Время неизвестно"}
        local = moment.astimezone(timezone(timedelta(seconds=self.local_time_offset_seconds)))
        return {"date": local.strftime("%d.%m.%Y"), "time": local.strftime("%H:%M")}

    def photo(self, photo_id):
        return next((photo for photo in self.photos if photo.id == photo_id), None)

    def _server_photo(self, photo, offset, result):
        api_result = result["api_result"]
        position = api_result.get("position")
        placement = None
        if position and position.get("method") == "exif":
            placement = {
                "source": "exif",
                "longitude": position["longitude"],
                "latitude": position["latitude"],
                "elevation": position.get("elevation"),
                "details": {},
                "confirmed": False,
            }
        elif position:
            placement = {
                "source": "track",
                "longitude": position["longitude"],
                "latitude": position["latitude"],
                "elevation": position.get("elevation"),
                "track_id": position["track_id"],
                "algorithm_version": 1,
                "details": {
                    key: value
                    for key, value in position.items()
                    if key
                    not in {
                        "longitude",
                        "latitude",
                        "elevation",
                        "track_id",
                        "track_name",
                    }
                },
                "confirmed": False,
            }
        analysis = self.index.analysis_values(photo.id) if self.index is not None else {}
        return {
            "client_id": photo.id,
            "relative_path": photo.relative_path,
            "file_size": photo.file_size,
            "file_mtime_ns": photo.file_mtime_ns,
            "captured_at_raw": photo.captured_at.isoformat() if photo.captured_at else "",
            "timezone_explicit": photo.timezone_explicit,
            "time_offset_seconds": offset,
            "captured_at_normalized": result["normalized_at_iso"],
            "logical_day": result["logical_day"],
            "day_confirmed": result["day_confirmed"],
            "camera": photo.camera,
            "content_sha256": analysis.get("content_sha256") or "",
            "filter_status": result.get("filter_status", "unreviewed"),
            "included_in_report": result.get("included_in_report", False),
            "placement": placement,
        }


def esc(value):
    return html.escape(str(value), quote=True)


def page(state, result_page=1, show_hidden=False, show_frozen=False):
    error = f'<div class="error">{esc(state.error)}</div>' if state.error else ""
    content = (
        connect_form(state)
        if state.client is None
        else workspace(state, result_page, show_hidden, show_frozen)
    )
    refresh = (
        '<meta http-equiv="refresh" content="2">'
        if state.similarity_job["status"] == "running" or state.match_job["status"] == "running"
        else ""
    )
    map_head = (
        '<link rel="stylesheet" href="https://unpkg.com/leaflet@1.9.4/dist/leaflet.css">'
        if state.results
        else ""
    )
    map_scripts = (
        '<script defer src="https://unpkg.com/leaflet@1.9.4/dist/leaflet.js"></script>'
        '<script defer src="/assets/results-map.js?v=frozen-photos-1"></script>'
        if state.client is not None
        else ""
    )
    return f"""<!doctype html>
<html lang="ru"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>LRPL — привязка фотографий</title>{refresh}{map_head}
<style>
body{{font:15px system-ui,sans-serif;margin:0;background:#f4f5f7;color:#20242a}}
main{{max-width:none;margin:0;padding:28px}}h1,h2{{margin:.2em 0 .7em}}
.card{{background:white;border:1px solid #d9dde3;border-radius:10px;padding:20px;margin:16px 0}}
.setup-layout{{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:18px;margin:16px 0;align-items:start}}
.setup-layout>.card{{min-width:0;margin:0;overflow-wrap:anywhere;overflow-x:auto}}
label{{display:block;margin:10px 0 4px}}input,select,button{{font:inherit;padding:8px}}
input[type=text],input[type=password],select{{box-sizing:border-box;width:100%;max-width:680px}}
button{{margin-top:14px;cursor:pointer}}table{{width:100%;border-collapse:collapse}}
th,td{{padding:7px;border-bottom:1px solid #e2e5e9;text-align:left;vertical-align:top}}
.error{{background:#ffe6e6;color:#8b1111;padding:12px;border-radius:8px}}.muted{{color:#626b76}}
.matched{{color:#176b34}}.ambiguous{{color:#8a5900}}.unmatched,.invalid{{color:#9b1c1c}}
code{{font-size:13px}}.summary span{{display:inline-block;margin-right:18px}}
.day-navigation{{overflow-x:auto;margin:12px 0}}
.day-navigation table{{width:auto}}
.day-navigation td{{white-space:nowrap;padding:4px 16px 4px 0}}
.day-navigation a[aria-current=page]{{font-weight:700;color:#20242a;text-decoration:none}}
.day-included{{color:#166534;font-weight:700}}
.day-unreviewed{{color:#991b1b}}
.day-navigation caption{{text-align:left;color:#626b76;font-size:13px}}
.results-layout{{display:grid;grid-template-columns:minmax(520px,.9fr) minmax(340px,1.1fr);grid-template-areas:"table map";gap:18px;align-items:start}}
.results-table{{grid-area:table;min-width:0;overflow-x:auto}}
.results-table table{{table-layout:fixed;min-width:520px}}.result-row{{height:220px}}
.result-row{{cursor:pointer}}.result-row.selected-photo td{{background:#e5f0ff}}
.day-form{{display:grid;grid-template-columns:64px auto;gap:4px;align-items:start;margin:0}}
.day-form input,.day-form button{{margin:0;padding:2px 6px}}
.day-form small{{grid-column:1 / -1}}
.day-confirmed{{color:#176b34;font-weight:600}}
.photo-details{{display:flex;flex-direction:column;gap:6px;min-height:200px;overflow-wrap:anywhere}}
.photo-toggles{{display:flex;gap:6px;align-items:center;white-space:nowrap}}
.photo-toggles form{{margin:0}}
.photo-toggles .photo-toggle{{margin:0;padding:4px 10px;border:1px solid;border-radius:5px;font-size:14px}}
.report-toggle{{color:#166534;background:#f0fdf4;border-color:#16a34a}}
.report-toggle[aria-pressed="true"]{{background:#15803d;color:white}}
.freeze-toggle{{color:#1e40af;background:#eff6ff;border-color:#2563eb}}
.freeze-toggle[aria-pressed="true"]{{background:#1d4ed8;color:white}}
.hide-toggle{{color:#991b1b;background:#fef2f2;border-color:#dc2626}}
.hide-toggle[aria-pressed="true"]{{background:#b91c1c;color:white}}
.photo-toggle:hover{{filter:brightness(.94)}}
.photo-toggle:focus-visible{{outline:2px solid #2563eb;outline-offset:2px}}
.photo-identity{{line-height:1.4}}
.photo-identity code{{white-space:nowrap;margin-right:6px}}
.photo-identity [data-photo-title]{{white-space:pre-wrap}}
.photo-details .day-control{{margin-top:auto}}
.day-control .day-form{{width:max-content}}
.result-row.selected-photo .result-thumb{{outline:3px solid #1769d2;outline-offset:2px}}
.leaflet-tooltip.selected-photo-label{{border:2px solid #1769d2;background:#fff;color:#1455a8;font-weight:700;opacity:1}}
.photo-cell{{width:266px}}.result-thumb{{display:block;width:266px;height:200px;object-fit:contain;background:#17191c;border-radius:5px}}
.photo-name{{display:block;max-width:266px;margin-top:4px;overflow-wrap:anywhere}}
body.preview-open{{overflow:hidden}}
.map-panel{{grid-area:map;position:sticky;top:12px;height:calc(100vh - 24px);min-height:420px}}
.map-overview{{position:absolute;z-index:500;bottom:24px;left:12px;margin:0;padding:6px 10px;background:white;border:1px solid #aaa;border-radius:4px;box-shadow:0 1px 5px #0003}}
#results-map{{height:100%;border:1px solid #cfd4da;border-radius:8px;background:#e8ebee}}
#results-map-message{{position:absolute;z-index:500;top:12px;left:50%;transform:translateX(-50%);padding:8px 12px;background:#fff;border-radius:6px;box-shadow:0 1px 5px #0004;text-align:center}}
.inline-stack{{max-width:100%;overflow:hidden}}
summary{{cursor:pointer;color:#1455a8;padding:6px 0}}
.stacks{{display:grid;gap:18px}}.stack{{border:1px solid #d9dde3;border-radius:8px;padding:14px}}
.members{{display:flex;gap:12px;overflow-x:auto;padding:8px 0}}.member{{min-width:230px;max-width:230px}}
.member img{{display:block;width:230px;height:170px;object-fit:contain;background:#17191c;border-radius:6px}}
.member form{{margin:0}}.member button{{margin-top:6px}}small{{display:block}}
@media(max-width:1100px){{.results-layout{{display:flex;flex-direction:column}}.map-panel{{order:-1;width:100%;height:320px;min-height:0;margin-bottom:16px;position:sticky;top:0;z-index:20}}}}
@media(max-width:900px){{.setup-layout{{grid-template-columns:minmax(0,1fr)}}}}
</style><link rel="stylesheet" href="/assets/editor.css?v=caption-1"></head><body><main><h1>LRPL</h1>
<p class="muted">Каталог: <code>{esc(state.photo_root)}</code> · JPEG: {len(state.photos)} · ошибок: {len(state.failures)}</p>
{error}{content}</main>
{(ASSETS / "editor.html").read_text().replace('class="annotation-editor"', 'class="annotation-editor" data-csrf="' + esc(state.csrf_token) + '"')}
<script type="module" src="/assets/editor.js?v=autosave-1"></script>
{map_scripts}</body></html>"""


def csrf(state):
    return f'<input type="hidden" name="csrf" value="{esc(state.csrf_token)}">'


def connect_form(state):
    return f"""<section class="card"><h2>Подключение к Центру</h2>
<form method="post" action="/connect">{csrf(state)}
<label>Адрес Центра</label><input type="text" name="center_url" value="{esc(state.center_url)}" required>
<label>Персональный токен</label><input type="password" name="token" autocomplete="off" required>
<button type="submit">Подключиться</button></form>
<p class="muted">Токен живёт только в памяти до завершения LRPL.</p></section>"""


def workspace(state, result_page=1, show_hidden=False, show_frozen=False):
    report_options = "".join(
        f'<option value="{esc(item["id"])}"'
        f"{' selected' if item['id'] == state.selected_report_id else ''}>"
        f"{esc(item['name'])} ({item['track_count']} тр.)</option>"
        for item in state.reports
    )
    selected_report = next(
        (item for item in state.reports if item["id"] == state.selected_report_id), None
    )
    report_status = (
        f"<p>Открыто: <b>{esc(selected_report['name'])}</b> · "
        f"треков: {selected_report['track_count']} · фотографий: {len(state.photos)}.</p>"
        if selected_report
        else ""
    )
    matching = state.match_job["status"] == "running"
    disabled = "disabled" if matching else ""
    report_form = f"""<section class="card"><h2>1. Путешествие</h2>
<form method="post" action="/select-report">{csrf(state)}
<select name="report_id" required><option value="">Выберите отчёт</option>{report_options}</select>
<button type="submit" {disabled}>Открыть путешествие</button></form>
<p class="muted">Загружает треки выбранного путешествия и открывает сохранённые результаты. Если привязки ещё нет, следующий шаг — калибровка времени.</p>
{report_status}</section>"""
    if not state.calibrations:
        return report_form
    rows = "".join(
        f"<tr><td>{esc(item.name)}</td><td>{item.photo_count}</td><td>{item.timed_count}</td>"
        f'<td>{item.explicit_timezone_count}</td><td><input type="text" name="offset_{item.index}" '
        f'value="{format_offset(state.offsets.get(item.name, item.suggested_offset_seconds))}" required></td></tr>'
        for item in state.calibrations
    )
    saved_notice = (
        '<p class="muted">Сохранённые результаты загружены. Можно продолжать отбор без '
        "повторной привязки. Для обновления геопозиций после изменения треков или поправок "
        "времени запустите пересчёт.</p>"
        if state.restored_results
        else ""
    )
    match_label = "Пересчитать привязку" if state.results else "Привязать фотографии"
    job = dict(state.match_job)
    progress = ""
    if job["status"] != "idle":
        if matching:
            counter = f' max="{job["total"]}" value="{job["current"]}"' if job.get("total") else ""
            bar = f'<progress{counter} aria-label="Обработано фотографий"></progress> '
        else:
            bar = ""
        progress = (
            f'<div role="status" aria-live="polite" data-match-progress="{job["status"]}">'
            f"{bar}<span data-match-message>{esc(job['message'])}</span>"
            f"<small data-match-elapsed>Этап {job['step']} из 5</small></div>"
        )
    calibration = f"""<section class="card" id="calibration"><h2>2. Калибровка времени</h2>
{saved_notice}{progress}<p role="status">{esc(state.recovery_notice)}</p><form method="post" action="/match">{csrf(state)}
<table><thead><tr><th>Камера</th><th>Фото</th><th>Со временем</th><th>С timezone</th><th>Поправка</th></tr></thead>
<tbody>{rows}</tbody></table>
<p class="muted">Поправка часов камеры изменяет время съёмки, по которому фотографии сопоставляются с треками, и влияет на геопривязку.</p>
<label>Максимальный разрыв трека, секунд</label>
<input type="text" name="max_gap_seconds" value="900" required>
<label>Местное время путешествия (смещение от UTC)</label>
<input type="text" name="local_time_offset" value="{format_offset(state.local_time_offset_seconds)}" aria-describedby="local-time-help" required>
<p class="muted" id="local-time-help">Местное время путешествия определяет отображение времени и календарные даты логических дней. Изменение смещения применяется при пересчёте; оно не меняет время UTC для сопоставления с треками и геопозиции. Вручную подтверждённые дни сохраняются.</p>
<button type="submit" {disabled}>{match_label}</button>
<p class="muted">Восстанавливает отсутствующее время по именам, если шаблон подтверждён EXIF других кадров той же камеры; затем применяет поправки часов, рассчитывает геопозиции и предлагает дни по местному времени, включая даты без треков. Неоднозначные имена пропускаются, исходные файлы не изменяются. Результаты сохраняются в Центре; ручные дни и отбор сохраняются.</p>
</form></section>"""
    navigation = ""
    if state.results and state.similarity_enabled:
        navigation = (
            '<p><a href="#days">Логические дни</a> · <a href="#similarity">Похожие кадры</a></p>'
        )
    return (
        '<div class="setup-layout">'
        + report_form
        + calibration
        + "</div>"
        + navigation
        + ("" if matching else results_table(state, result_page, show_hidden, show_frozen))
        + ("" if matching or not state.similarity_enabled else similarity_panel(state))
    )


def similarity_panel(state):
    if not state.results:
        return ""
    job = state.similarity_job
    settings = f"""<label>Порог быстрых кадров одной камеры, секунд
<input type="number" name="rapid_seconds" min="0" max="3600" step="0.1" value="{state.rapid_seconds}" required></label>
<p class="muted">Кадры в пределах этого интервала предлагаются для совместного отбора независимо от визуального сходства. 3 секунды — начальное значение; 0 отключает правило. При изменении порога пересчитайте анализ.</p>"""
    intervals = shooting_intervals(state.photos)
    statistics = (
        '<details><summary>Интервалы между кадрами по камерам</summary><p class="muted">Соседние кадры по времени EXIF, включая копии. Короткий интервал сам по себе не означает дубль.</p><table><thead><tr><th>Камера</th><th>≤1 с</th><th>1–3 с</th><th>3–5 с</th><th>5–10 с</th><th>10–30 с</th><th>более 30 с</th></tr></thead><tbody>'
        + "".join(
            "<tr><td>"
            + esc(camera)
            + "</td>"
            + "".join(f"<td>{count}</td>" for count in counts)
            + "</tr>"
            for camera, counts in intervals.items()
        )
        + "</tbody></table></details>"
    )
    if job["status"] == "running":
        total = job["total"] or 1
        percent = round(job["current"] * 100 / total)
        return f"""<section class="card" id="similarity"><h2>4. Похожие кадры</h2>
<p>{esc(job["message"])}</p><progress max="{total}" value="{job["current"]}"></progress>
<span> {percent}% ({job["current"]}/{job["total"]})</span>
<p class="muted">Страница обновляется автоматически. LRPL можно оставить работать в фоне.</p></section>"""
    if job["status"] in {"idle", "error"}:
        message = f'<p class="error">{esc(job["message"])}</p>' if job["status"] == "error" else ""
        return f"""<section class="card" id="similarity"><h2>4. Похожие кадры</h2>{message}
<p>Полный локальный анализ вычислит SHA-256, визуальные отпечатки и относительную резкость. Оригиналы не загружаются.</p>
<form method="post" action="/analyze-similarity">{csrf(state)}{settings}
<button type="submit">Найти похожие кадры</button></form>{statistics}</section>"""

    pending = sum(stack["decision"] == "pending" for stack in state.similarity_stacks)
    selected = sum(item.get("filter_status") == "selected" for item in state.results)
    rejected = sum(item.get("filter_status") == "rejected" for item in state.results)
    empty = "<p>Похожих групп не найдено: все проанализированные кадры оставлены.</p>"
    return f"""<section class="card" id="similarity"><h2>4. Похожие кадры</h2>
<p>{esc(job["message"])} Требуют решения: {pending}; оставлено: {selected}; отклонено: {rejected}.</p>
<form method="post" action="/analyze-similarity">{csrf(state)}{settings}
<button type="submit">Пересчитать анализ</button></form>{statistics}
<p>Сравнивайте и выбирайте кадры прямо в таблице выше, раскрывая «ещё N похожих».</p>
{empty if not state.similarity_stacks else ""}</section>"""


def inclusion_form(state, photo_id, included, result_page=1):
    return f"""<form class="inclusion-form" method="post" action="/set-inclusion">{csrf(state)}
<input type="hidden" name="photo_id" value="{esc(photo_id)}">
<input type="hidden" name="return_page" value="{result_page}">
<input type="hidden" name="included_in_report" value="{0 if included else 1}">
<button class="photo-toggle report-toggle" type="submit" aria-pressed="{str(included).lower()}" title="{"Убрать из отчёта" if included else "Добавить в отчёт"}">{"Уже в отчёте" if included else "В отчёт"}</button></form>"""


def visibility_form(state, photo_id, hidden, result_page=1, show_hidden=False):
    return f"""<form method="post" action="/set-hidden">{csrf(state)}
<input type="hidden" name="photo_id" value="{esc(photo_id)}">
<input type="hidden" name="return_page" value="{result_page}">
<input type="hidden" name="show_hidden" value="{int(show_hidden)}">
<input type="hidden" name="hidden" value="{0 if hidden else 1}">
<button class="photo-toggle hide-toggle" type="submit" aria-pressed="{str(hidden).lower()}">{"Вернуть фото" if hidden else "Скрыть"}</button></form>"""


def freeze_form(state, photo_id, included, frozen, result_page=1):
    if not included:
        return ""
    return f"""<form method="post" action="/set-frozen">{csrf(state)}
<input type="hidden" name="photo_id" value="{esc(photo_id)}">
<input type="hidden" name="return_page" value="{result_page}">
<input type="hidden" name="frozen" value="{0 if frozen else 1}">
<button class="photo-toggle freeze-toggle" type="submit" aria-pressed="{str(frozen).lower()}">❄ {"Разморозить" if frozen else "Больше не трогаем"}</button></form>"""


def photo_art(state, photo_id, filename, image_class=""):
    saved = state.index.photo_annotation(photo_id) if state.index else None
    document = saved["document"] if saved else {"canvas": {"width": 1, "height": 1}, "elements": []}
    document = {**document, "caption": document.get("caption", default_caption())}
    return (
        f'<span class="photo-art" data-annotation-photo="{esc(photo_id)}" '
        f'data-annotation-context="{esc(json.dumps(state.annotation_context(photo_id), ensure_ascii=False))}" '
        f'data-annotation-doc="{esc(json.dumps(document, ensure_ascii=False))}">'
        f'<img class="{image_class}" src="/thumbnail/{esc(photo_id)}" alt="{esc(filename)}" '
        'loading="lazy" decoding="async"><svg aria-hidden="true"></svg></span>'
    )


def photo_caption(state, photo_id):
    saved = state.index.photo_annotation(photo_id) if state.index else None
    return saved["document"].get("caption", {}).get("text", "") if saved else ""


def annotation_warning(state, photo_id, included):
    if not included:
        return ""
    saved = state.index.photo_annotation(photo_id) if state.index else None
    has_caption = saved and saved["document"].get("caption", {}).get("text", "").strip()
    return f'<small class="annotation-warning" data-annotation-warning="{esc(photo_id)}" {"hidden" if has_caption else ""}>Нет подписей</small>'


def similarity_cards(state, stacks, show_hidden=False, result_page=1, show_frozen=False):
    inclusions = {item["id"]: item.get("included_in_report", False) for item in state.results}
    hidden_ids = {item["id"] for item in state.results if item.get("hidden", False)}
    frozen_ids = {item["id"] for item in state.results if item.get("frozen", False)}
    cards = []
    for stack in stacks:
        visible_members = [
            member
            for member in stack["members"]
            if (show_hidden or member["id"] not in hidden_ids)
            and (show_frozen or member["id"] not in frozen_ids)
        ]
        if not visible_members:
            continue
        members = []
        sharpest = max((item["sharpness"] or 0 for item in stack["members"]), default=0)
        for member in visible_members:
            recommended = member["id"] == stack["recommended"]
            sharpness = member["sharpness"] or 0
            relative = round(sharpness * 100 / sharpest) if sharpest else 0
            badge = " · рекомендован" if recommended else ""
            status = member["filter_status"]
            status_label = {
                "unreviewed": "не проверен",
                "selected": "оставлен",
                "rejected": "отклонён",
            }.get(status, status)
            members.append(
                f"""<div class="member"><a href="/preview/{esc(member["id"])}" data-photo-preview data-filename="{esc(member["relative_path"])}" target="_blank" rel="noreferrer">{photo_art(state, member["id"], member["relative_path"])}</a>
<code>{esc(member["relative_path"])}</code><small>резкость: {relative}%{badge} · {esc(status_label)}</small>
<form method="post" action="/choose-similar">{csrf(state)}
<input type="hidden" name="stack_id" value="{esc(stack["id"])}">
<input type="hidden" name="photo_id" value="{esc(member["id"])}">
<button type="submit">Оставить этот кадр</button></form>
<div class="photo-toggles">{inclusion_form(state, member["id"], inclusions.get(member["id"], False), result_page)}{visibility_form(state, member["id"], member["id"] in hidden_ids, result_page, show_hidden)}{freeze_form(state, member["id"], inclusions.get(member["id"], False), member["id"] in frozen_ids, result_page)}</div></div>"""
            )
        decision = {
            "pending": "требует решения",
            "chosen": "представитель выбран",
            "keep_all": "оставлены все",
        }.get(stack["decision"], stack["decision"])
        cards.append(
            f"""<div class="stack"><b>{"точные копии" if stack["kind"] == "exact" else "похожие кадры"}</b>
 · {esc(decision)} · {len(visible_members)} шт.<div class="members">{"".join(members)}</div>
<form method="post" action="/keep-similar">{csrf(state)}
<input type="hidden" name="stack_id" value="{esc(stack["id"])}">
<button type="submit">Оставить все</button></form></div>"""
        )
    return "".join(cards)


def review_results(state, show_hidden=False, show_frozen=False):
    if not state.similarity_enabled:
        return [
            item
            for item in state.results
            if (show_hidden or not item.get("hidden")) and (show_frozen or not item.get("frozen"))
        ], {}
    stacks_by_photo = {
        member["id"]: stack for stack in state.similarity_stacks for member in stack["members"]
    }
    table_results = [
        item
        for item in state.results
        if (show_hidden or not item.get("hidden", False))
        and (show_frozen or not item.get("frozen", False))
        and (
            (show_hidden and item.get("hidden", False))
            or item.get("included_in_report", False)
            or item["id"] not in stacks_by_photo
            or stacks_by_photo[item["id"]]["decision"] != "chosen"
            or stacks_by_photo[item["id"]]["chosen"] == item["id"]
        )
    ]
    return table_results, stacks_by_photo


def result_days(state):
    days = {item["logical_day"] for item in state.results}
    return sorted(days, key=lambda day: (day is None, day or 0))


def day_navigation(state, result_page, show_hidden=False, show_frozen=False):
    cells = []
    hidden_query = ("&amp;show_hidden=1" if show_hidden else "") + (
        "&amp;show_frozen=1" if show_frozen else ""
    )
    for number, day in enumerate(result_days(state), 1):
        items = [item for item in state.results if item["logical_day"] == day]
        dates = sorted(
            {
                local_date(item["normalized_at"], state.local_time_offset_seconds)
                for item in items
                if item.get("normalized_at")
            }
        )
        included = sum(item.get("included_in_report", False) for item in items)
        unreviewed = sum(
            not item.get("hidden", False) and not item.get("included_in_report", False)
            for item in items
        )
        dates_label = ", ".join(value.strftime("%d.%m") for value in dates)
        label = f"День {day:02d}" if day is not None else "Без дня"
        current = ' aria-current="page"' if number == result_page else ""
        cells.append(
            f'<td><a href="/?page={number}{hidden_query}#days"{current}>{label}</a>'
            f'<span class="muted"> {esc(dates_label)} · '
            f'<strong class="day-included" title="В отчёте" aria-label="В отчёте: {included}">{included}</strong> / '
            f'<span class="day-unreviewed" title="Не разобрано" aria-label="Не разобрано: {unreviewed}">{unreviewed}</span> / '
            f'<span title="Всего фото" aria-label="Всего фото: {len(items)}">{len(items)}</span></span></td>'
        )
    rows = []
    for row in range(min(5, len(cells))):
        rows.append(
            "<tr>"
            + "".join(
                cells[index] if index < len(cells) else "<td></td>"
                for index in range(row, ((len(cells) + 4) // 5) * 5, 5)
            )
            + "</tr>"
        )
    return (
        '<nav class="day-navigation" aria-label="Дни путешествия">'
        "<table><caption>Фотографии по дням: в отчёте / не разобрано / всего</caption><tbody>"
        + "".join(rows)
        + "</tbody></table></nav>"
    )


def results_table(state, result_page=1, show_hidden=False, show_frozen=False):
    if not state.results:
        return ""
    counts = Counter(item["status"] for item in state.results)
    summary = "".join(
        f'<span class="{esc(status)}">{esc(status)}: {count}</span>'
        for status, count in sorted(counts.items())
    )
    unassigned = sum(item["logical_day"] is None for item in state.results)
    confirmed = sum(item["day_confirmed"] for item in state.results)
    included = sum(item.get("included_in_report", False) for item in state.results)
    table_results, stacks_by_photo = review_results(state, show_hidden, show_frozen)
    days = result_days(state)
    result_page = min(max(result_page, 1), len(days))
    selected_day = days[result_page - 1]
    day_results = [item for item in table_results if item["logical_day"] == selected_day]
    visible_results = day_results[:DAY_PHOTO_LIMIT]
    visible_ids = {item["id"] for item in visible_results}
    limit_notice = ""
    if len(day_results) > DAY_PHOTO_LIMIT:
        limit_notice = (
            f'<p class="day-limit">Показаны первые {DAY_PHOTO_LIMIT} из {len(day_results)} фото. '
            "Чтобы увидеть следующие, скройте ненужные кадры или заморозьте готовые. "
        )
        if show_hidden or show_frozen:
            limit_notice += "Отключите показ скрытых и замороженных фото."
        limit_notice = limit_notice.rstrip() + "</p>"
    navigation = day_navigation(state, result_page, show_hidden, show_frozen)
    hidden_count = sum(item.get("hidden", False) for item in state.results)
    if stacks_by_photo:
        rendered_ids = visible_ids.copy()
        hidden_ids = {item["id"] for item in state.results if item.get("hidden", False)}
        frozen_ids = {item["id"] for item in state.results if item.get("frozen", False)}
    collapsed = (
        sum(
            (show_hidden or not item.get("hidden")) and (show_frozen or not item.get("frozen"))
            for item in state.results
        )
        - len(table_results)
        if stacks_by_photo
        else 0
    )
    collapsed_summary = (
        f'<p class="muted">В таблице: {len(table_results)}; свёрнуто альтернатив: {collapsed}. '
        "Они доступны через «ещё N похожих».</p>"
        if collapsed
        else ""
    )
    templates = {}
    stack_counts = {}
    time_sources = {p.id: p.time_source for p in state.photos}
    rows = []
    for item in visible_results:
        stack = stacks_by_photo.get(item["id"])
        if stack:
            stack_id = stack["id"]
            if stack_id not in templates:
                members = []
                for member in stack["members"]:
                    photo_id = member["id"]
                    if (not show_hidden and photo_id in hidden_ids) or (
                        not show_frozen and photo_id in frozen_ids
                    ):
                        continue
                    if photo_id not in rendered_ids and len(rendered_ids) >= DAY_PHOTO_LIMIT:
                        continue
                    rendered_ids.add(photo_id)
                    members.append(member)
                stack_counts[stack_id] = len(members)
                if len(members) > 1:
                    templates[stack_id] = (
                        f'<template id="stack-{esc(stack_id)}">'
                        + similarity_cards(
                            state,
                            [{**stack, "members": members}],
                            show_hidden,
                            result_page,
                            show_frozen,
                        )
                        + "</template>"
                    )
                else:
                    templates[stack_id] = ""
            visible_stack_count = stack_counts[stack_id]
            similarity = (
                f'<details data-similarity="stack-{esc(stack_id)}">'
                f"<summary>ещё {visible_stack_count - 1} похожих</summary>"
                '<div class="inline-stack"></div></details>'
                if visible_stack_count > 1
                else '<small class="muted">Нет видимых похожих</small>'
            )
        elif state.similarity_enabled:
            similarity = (
                '<small class="muted">'
                + ("похожих нет" if item.get("filter_status") == "selected" else "не проверено")
                + "</small>"
            )
        position = item.get("position") or {}
        local_time = format_local_time(item.get("normalized_at"), state.local_time_offset_seconds)
        if position:
            latitude = position["latitude"]
            longitude = position["longitude"]
            coordinates = f"{latitude:.6f}, {longitude:.6f}"
            coordinate_cell = (
                f'<a href="https://nakarte.me/#m=17/{latitude:.6f}/{longitude:.6f}&amp;l=O'
                f'&amp;q={latitude:.6f}%2C%20{longitude:.6f}" '
                f'target="_blank" rel="noreferrer">{esc(coordinates)}</a>'
            )
        else:
            coordinate_cell = "—"
        file_cell = (
            f'<a href="/preview/{esc(item["id"])}" data-photo-preview '
            f'data-filename="{esc(item["path"])}" target="_blank" rel="noreferrer">'
            f"{photo_art(state, item['id'], item['path'], 'result-thumb')}</a>"
            f'<a class="photo-name" href="/preview/{esc(item["id"])}" data-photo-preview '
            f'data-filename="{esc(item["path"])}" target="_blank" '
            f'rel="noreferrer"><code>{esc(item["path"])}</code></a>'
        )
        reason = item.get("reason") or position.get("method", "")
        day_value = item["logical_day"] if item["logical_day"] is not None else ""
        if item["day_confirmed"]:
            day_mark = "подтверждён"
        elif item["logical_day"] is not None:
            day_mark = "предложен"
        else:
            day_mark = "не назначен"
        day_mark_class = "day-confirmed" if item["day_confirmed"] else "muted"
        day_form = f"""<form class="day-form" method="post" action="/set-day">{csrf(state)}
<input type="hidden" name="photo_id" value="{esc(item["id"])}">
<input type="hidden" name="return_page" value="{result_page}">
<input type="number" name="logical_day" min="1" max="99" value="{day_value}" required
 aria-label="Логический день для {esc(item["path"])}">
<button type="submit">✓</button><small class="{day_mark_class}">{day_mark}</small></form>"""
        map_attributes = (
            f' data-latitude="{position["latitude"]:.8f}"'
            f' data-longitude="{position["longitude"]:.8f}"'
            if position
            else ""
        )
        frozen_attribute = " data-frozen-map" if item.get("frozen") else ""
        rows.append(
            f'<tr{frozen_attribute} class="result-row" tabindex="0" data-photo-row data-photo-id="{esc(item["id"])}" '
            f'data-photo-key="{esc(item.get("photo_key") or "")}" '
            f'data-caption="{esc(photo_caption(state, item["id"]))}" '
            f'data-filename="{esc(item["path"])}" '
            f'data-local-time="{esc(local_time)}"{map_attributes}>'
            f'<td class="photo-cell">{file_cell}{annotation_warning(state, item["id"], item.get("included_in_report", False))}</td>'
            f'<td><div class="photo-details">'
            f'<div class="photo-identity"><code>{esc(item.get("photo_key") or "—")}</code> '
            f"<span data-photo-title>{esc(photo_caption(state, item['id']))}</span></div>"
            + ('<small class="muted">Скрыто</small>' if item.get("hidden", False) else "")
            + f"<div>{esc(local_time)}</div>"
            f'<small class="muted">{esc(item["camera"])}</small>'
            + (
                '<small class="muted">Время восстановлено по имени файла</small>'
                if time_sources.get(item["id"]) == "filename"
                else ""
            )
            + f'<small><span class="{esc(item["status"])}">{esc(item["status"])}</span>'
            f' · <span class="muted">{esc(reason)}</span></small>'
            f"<div>{coordinate_cell}</div>"
            f'<div class="photo-toggles">'
            f"{inclusion_form(state, item['id'], item.get('included_in_report', False), result_page)}"
            f"{visibility_form(state, item['id'], item.get('hidden', False), result_page, show_hidden)}"
            f"{freeze_form(state, item['id'], item.get('included_in_report', False), item.get('frozen', False), result_page)}"
            f'</div><div class="day-control"><small>День</small>{day_form}</div>'
            f"</div></td></tr>"
        )
        if state.similarity_enabled:
            rows.append(
                f'<tr class="similarity-row" data-stack-id="{esc(stack["id"]) if stack else ""}"><td colspan="2">{similarity}</td></tr>'
            )
    map_only = []
    for item in state.results:
        if (
            not item.get("frozen")
            or item.get("hidden")
            or item["logical_day"] != selected_day
            or item["id"] in visible_ids
        ):
            continue
        position = item.get("position")
        if not position:
            continue
        map_only.append(
            f'<span hidden data-photo-row data-frozen-map data-photo-id="{esc(item["id"])}" data-photo-key="{esc(item.get("photo_key") or "")}" data-caption="{esc(photo_caption(state, item["id"]))}" data-filename="{esc(item["path"])}" data-local-time="{esc(format_local_time(item.get("normalized_at"), state.local_time_offset_seconds))}" data-latitude="{position["latitude"]}" data-longitude="{position["longitude"]}"></span>'
        )
    return f"""<section class="card" id="days"><h2>3. Логические дни и результат</h2>
<p class="summary">{summary}</p><p>Включено в отчёт: <b>{included}</b> из {len(state.results)}.</p><p>Без дня: {unassigned} · подтверждено: {confirmed}</p>
{navigation}
<form method="get" action="/#days"><input type="hidden" name="page" value="{result_page}">
<label><input type="checkbox" name="show_hidden" value="1" data-show-hidden {"checked" if show_hidden else ""}> Показать скрытые фото ({hidden_count})</label>
<label><input type="checkbox" name="show_frozen" value="1" data-show-hidden {"checked" if show_frozen else ""}> Показать замороженные фото ({sum(item.get("frozen", False) for item in state.results)})</label>
<noscript><button type="submit">Применить</button></noscript></form>
<form method="post" action="/set-similarity">{csrf(state)}
<input type="hidden" name="return_page" value="{result_page}">
<input type="hidden" name="show_hidden" value="{int(show_hidden)}">
<input type="hidden" name="show_frozen" value="{int(show_frozen)}">
<label><input type="checkbox" name="enabled" value="1" data-show-hidden {"checked" if state.similarity_enabled else ""} {"disabled" if state.similarity_job["status"] == "running" else ""}> Отбор похожих фото</label>
<noscript><button type="submit">Применить</button></noscript></form>
<form method="post" action="/confirm-days">{csrf(state)}<button type="submit">Подтвердить все предложенные дни</button></form>
{collapsed_summary}{limit_notice}{"".join(map_only)}<div class="results-layout"><aside class="map-panel"><div id="results-map"></div>
<div id="results-map-message">Определяем видимые фотографии…</div>
<button type="button" class="map-overview" id="map-overview">Показать путешествие</button></aside>
<div class="results-table"><table><thead><tr><th>Фото</th><th>Сведения и день</th></tr></thead>
<tbody>{"".join(rows)}</tbody></table>{"".join(templates.values())}{limit_notice}{navigation}</div></div></section>"""


def handler_class(state, logger, events_path):
    class Handler(BaseHTTPRequestHandler):
        server_version = "LRPL/0.1"

        def secure_headers(self, cache_control="no-store"):
            self.send_header(
                "Content-Security-Policy",
                "default-src 'none'; connect-src 'self'; font-src 'self'; img-src 'self' data: https://tile.openstreetmap.org "
                "https://unpkg.com; style-src 'self' 'unsafe-inline' https://unpkg.com; "
                "script-src 'self' https://unpkg.com; form-action 'self'; base-uri 'none'",
            )
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Cache-Control", cache_control)

        def send_html(self, body, status=200):
            content = body.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(content)))
            self.secure_headers()
            self.end_headers()
            self.wfile.write(content)

        def send_bytes(self, content, content_type, status=200, cache_control="no-store"):
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(content)))
            self.secure_headers(cache_control)
            self.end_headers()
            self.wfile.write(content)

        def send_json(self, payload, status=200):
            self.send_bytes(
                json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                "application/json; charset=utf-8",
                status,
            )

        def valid_host(self):
            port = self.server.server_port
            return self.headers.get("Host") in {f"127.0.0.1:{port}", f"localhost:{port}"}

        def do_GET(self):
            parsed = urlparse(self.path)
            if not self.valid_host():
                self.send_error(404)
                return
            asset_types = {
                "editor.js": "text/javascript",
                "annotation-geometry.mjs": "text/javascript",
                "photo-caption.mjs": "text/javascript",
                "editor.css": "text/css",
                "DejaVuSans.ttf": "font/ttf",
            }
            asset_name = parsed.path.removeprefix("/assets/")
            if parsed.path.startswith("/assets/") and asset_name in asset_types:
                self.send_bytes(
                    (ASSETS / asset_name).read_bytes(),
                    asset_types[asset_name],
                    cache_control="private, max-age=3600",
                )
                return
            if parsed.path.startswith("/annotations/") or parsed.path.startswith("/editor-image/"):
                photo_id = parsed.path.rsplit("/", 1)[-1]
                photo = state.photo(photo_id)
                if photo is None or state.index is None:
                    self.send_error(404)
                    return
                try:
                    if parsed.path.startswith("/editor-image/"):
                        self.send_bytes(annotation_image(photo.path), "image/jpeg")
                    else:
                        self.send_json(
                            {
                                **load_annotations(state.index, photo),
                                "display": state.annotation_context(photo.id),
                            }
                        )
                except AnnotationConflict as exc:
                    self.send_json({"error": str(exc)}, 409)
                except (OSError, ValueError) as exc:
                    self.send_json({"error": str(exc)}, 400)
                return
            if parsed.path == "/map-context":
                self.send_json(state.map_context)
                return
            if parsed.path == "/match-status":
                with state.lock:
                    job = dict(state.match_job)
                    job["elapsed_seconds"] = (
                        int(time.monotonic() - state.match_started_at)
                        if hasattr(state, "match_started_at")
                        else 0
                    )
                content = json.dumps(job, ensure_ascii=False).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(content)))
                self.secure_headers()
                self.end_headers()
                self.wfile.write(content)
                return
            if parsed.path == "/assets/results-map.js":
                content = RESULTS_MAP_JS.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/javascript; charset=utf-8")
                self.send_header("Content-Length", str(len(content)))
                self.secure_headers("private, max-age=3600")
                self.end_headers()
                self.wfile.write(content)
                return
            image_kind = next(
                (kind for kind in ("thumbnail", "preview") if parsed.path.startswith(f"/{kind}/")),
                None,
            )
            if image_kind:
                photo_id = parsed.path.removeprefix(f"/{image_kind}/")
                photo = state.photo(photo_id)
                if photo is None or "/" in photo_id:
                    self.send_error(404)
                    return
                try:
                    size = (420, 300) if image_kind == "thumbnail" else (1600, 1200)
                    content = thumbnail_bytes(photo.path, size)
                except OSError:
                    self.send_error(404)
                    return
                self.send_response(200)
                self.send_header("Content-Type", "image/jpeg")
                self.send_header("Content-Length", str(len(content)))
                self.secure_headers("private, max-age=3600")
                self.end_headers()
                self.wfile.write(content)
                return
            if parsed.path != "/":
                self.send_error(404)
                return
            try:
                result_page = int(parse_qs(parsed.query).get("page", ["1"])[0])
            except ValueError:
                result_page = 1
            show_hidden = parse_qs(parsed.query).get("show_hidden", ["0"])[0] == "1"
            show_frozen = parse_qs(parsed.query).get("show_frozen", ["0"])[0] == "1"
            self.send_html(page(state, result_page, show_hidden, show_frozen))

        def do_POST(self):
            if not self.valid_host():
                self.send_error(403)
                return
            port = self.server.server_port
            origin = self.headers.get("Origin")
            if not valid_origin(origin, port):
                logger.warning("Rejected POST origin: %r", origin)
                self.send_error(403)
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                self.send_error(400)
                return
            if not 0 < length <= MAX_FORM_SIZE:
                self.send_error(413)
                return
            if urlparse(self.path).path.startswith("/annotations/"):
                if (
                    self.headers.get_content_type() != "application/json"
                    or not secrets.compare_digest(
                        self.headers.get("X-CSRF-Token", ""), state.csrf_token
                    )
                ):
                    self.send_json({"error": "Нет доступа к сохранению аннотаций."}, 403)
                    return
                photo = state.photo(urlparse(self.path).path.rsplit("/", 1)[-1])
                if photo is None or state.index is None:
                    self.send_error(404)
                    return
                if state.match_job["status"] == "running":
                    self.send_json({"error": "Дождитесь завершения пересчёта."}, 409)
                    return
                try:
                    result = save_annotations(
                        state.index, photo, json.loads(self.rfile.read(length))
                    )
                    product_event(
                        events_path,
                        "photo_annotations_saved",
                        photo_id=photo.id,
                        elements=len(result["document"]["elements"]),
                    )
                    self.send_json({**result, "display": state.annotation_context(photo.id)})
                except AnnotationConflict as exc:
                    self.send_json({"error": str(exc)}, 409)
                except (OSError, ValueError) as exc:
                    self.send_json({"error": str(exc)}, 400)
                return
            if self.headers.get_content_type() != "application/x-www-form-urlencoded":
                self.send_error(415)
                return
            try:
                form = parse_qs(self.rfile.read(length).decode("utf-8"), max_num_fields=1000)
            except (UnicodeDecodeError, ValueError):
                self.send_error(400)
                return
            if form.get("csrf", [""])[0] != state.csrf_token:
                self.send_error(403)
                return
            path = urlparse(self.path).path
            location = "/"
            if state.match_job["status"] == "running":
                self.send_response(303)
                self.send_header("Location", "/#calibration")
                self.secure_headers()
                self.end_headers()
                return
            if path in {"/choose-similar", "/keep-similar"}:
                try:
                    return_page = max(1, int(form.get("return_page", ["1"])[0]))
                except ValueError:
                    return_page = 1
                location = f"/?page={return_page}"
            try:
                if path == "/connect":
                    state.connect(form.get("center_url", [""])[0], form.get("token", [""])[0])
                    product_event(events_path, "center_connected")
                elif path == "/select-report":
                    state.select_report(form.get("report_id", [""])[0])
                    location = "/#days" if state.results else "/#calibration"
                    product_event(
                        events_path, "report_selected", report_id=state.selected_report_id
                    )
                elif path == "/match":
                    offsets = {
                        str(item.index): form.get(f"offset_{item.index}", [""])[0]
                        for item in state.calibrations
                    }
                    max_gap = int(form.get("max_gap_seconds", [""])[0])
                    if not 0 < max_gap <= 86400:
                        raise ValueError("Разрыв должен быть от 1 до 86400 секунд.")
                    local_time_offset = parse_offset(form.get("local_time_offset", [""])[0])
                    for value in offsets.values():
                        parse_offset(value)
                    state.start_match(offsets, max_gap, local_time_offset)
                    location = "/#calibration"
                elif path == "/set-frozen":
                    state.set_photo_frozen(
                        form.get("photo_id", [""])[0], form.get("frozen", ["0"])[0] == "1"
                    )
                    location = f"/?page={max(1, int(form.get('return_page', ['1'])[0]))}#days"
                elif path == "/set-hidden":
                    photo_id = form.get("photo_id", [""])[0]
                    hidden = form.get("hidden", [""])[0] == "1"
                    state.set_photo_hidden(photo_id, hidden)
                    return_page = max(1, int(form.get("return_page", ["1"])[0]))
                    location = f"/?page={return_page}#days"
                    product_event(
                        events_path, "photo_visibility_changed", photo_id=photo_id, hidden=hidden
                    )
                elif path == "/set-inclusion":
                    photo_id = form.get("photo_id", [""])[0]
                    included = form.get("included_in_report", [""])[0] == "1"
                    return_page = max(1, int(form.get("return_page", ["1"])[0]))
                    location = f"/?page={return_page}"
                    state.set_report_inclusion(photo_id, included)
                    product_event(
                        events_path,
                        "photo_report_inclusion_changed",
                        photo_id=photo_id,
                        included=included,
                    )
                elif path == "/set-day":
                    photo_id = form.get("photo_id", [""])[0]
                    logical_day = int(form.get("logical_day", [""])[0])
                    return_page = max(1, int(form.get("return_page", ["1"])[0]))
                    state.set_logical_day(photo_id, logical_day)
                    location = f"/?page={return_page}"
                    product_event(
                        events_path,
                        "photo_day_changed",
                        photo_id=photo_id,
                        logical_day=logical_day,
                    )
                elif path == "/confirm-days":
                    count = state.confirm_days()
                    product_event(events_path, "photo_days_confirmed", photos=count)
                elif path == "/set-similarity":
                    return_page = max(1, int(form.get("return_page", ["1"])[0]))
                    location = f"/?page={return_page}#days"
                    state.set_similarity_enabled(form.get("enabled", ["0"])[0] == "1")
                elif (
                    path in {"/analyze-similarity", "/choose-similar", "/keep-similar"}
                    and not state.similarity_enabled
                ):
                    raise ValueError("Сначала включите отбор похожих фото.")
                elif path == "/analyze-similarity":
                    state.start_similarity_analysis(float(form.get("rapid_seconds", ["3"])[0]))
                    product_event(events_path, "similarity_analysis_started")
                elif path == "/choose-similar":
                    stack_id = form.get("stack_id", [""])[0]
                    photo_id = form.get("photo_id", [""])[0]
                    state.decide_similarity(stack_id, "chosen", photo_id)
                    product_event(
                        events_path,
                        "similarity_representative_chosen",
                        stack_id=stack_id,
                        photo_id=photo_id,
                    )
                elif path == "/keep-similar":
                    stack_id = form.get("stack_id", [""])[0]
                    state.decide_similarity(stack_id, "keep_all")
                    product_event(events_path, "similarity_all_kept", stack_id=stack_id)
                else:
                    self.send_error(404)
                    return
                if path in {"/choose-similar", "/keep-similar"}:
                    visible, by_photo = review_results(
                        state,
                        form.get("show_hidden", ["0"])[0] == "1",
                        form.get("show_frozen", ["0"])[0] == "1",
                    )
                    anchor = next(
                        (
                            item
                            for item in visible
                            if by_photo.get(item["id"], {}).get("id") == stack_id
                        ),
                        None,
                    )
                    if anchor is not None:
                        location = (
                            f"/?page={result_days(state).index(anchor['logical_day']) + 1}#days"
                        )
                if form.get("show_frozen", ["0"])[0] == "1":
                    base, anchor, fragment = location.partition("#")
                    location = (
                        base
                        + ("&" if "?" in base else "?")
                        + "show_frozen=1"
                        + ("#" + fragment if anchor else "")
                    )
                if form.get("show_hidden", ["0"])[0] == "1":
                    base, anchor, fragment = location.partition("#")
                    location = (
                        base
                        + ("&" if "?" in base else "?")
                        + "show_hidden=1"
                        + ("#" + fragment if anchor else "")
                    )
                if path != "/match":
                    state.error = ""
            except (AttributeError, CenterError, KeyError, TypeError, ValueError) as exc:
                state.error = str(exc)
                logger.warning("Request %s failed: %s", path, exc)
            self.send_response(303)
            self.send_header("Location", location)
            self.secure_headers()
            self.end_headers()

        def log_message(self, message, *args):
            logger.info("HTTP %s - %s", self.address_string(), message % args)

    return Handler


def thumbnail_bytes(path, max_size=(420, 300)):
    with Image.open(path) as source:
        image = ImageOps.exif_transpose(source)
        image.thumbnail(max_size, getattr(Image, "Resampling", Image).LANCZOS)
        if image.mode != "RGB":
            image = image.convert("RGB")
        output = io.BytesIO()
        image.save(output, format="JPEG", quality=78, optimize=True)
        return output.getvalue()


def create_parser():
    parser = argparse.ArgumentParser(description="Локальная панель привязки фотографий LRPL.")
    parser.add_argument("directory", type=Path)
    parser.add_argument("--center-url", default="http://127.0.0.1:8000/")
    parser.add_argument("--port", type=int, default=0, help="Локальный порт; 0 выбирает свободный.")
    parser.add_argument("--no-browser", action="store_true")
    return parser


def main(argv=None):
    args = create_parser().parse_args(argv)
    if not args.directory.is_dir():
        raise SystemExit(f"Каталог не найден: {args.directory}")
    photo_root = args.directory.resolve()
    logger, events_path = setup_logging()
    logger.info("Scanning photo clocks in %s", photo_root)
    index = LocalIndex(events_path.parent / "lrpl.sqlite3")
    photos, failures = index.scan(photo_root)
    state = AppState(
        photo_root,
        photos,
        failures,
        center_url=args.center_url,
        index=index,
        events_path=events_path,
    )
    product_event(events_path, "photo_clocks_scanned", photos=len(photos), failures=len(failures))
    server = ThreadingHTTPServer(
        ("127.0.0.1", args.port), handler_class(state, logger, events_path)
    )
    url = f"http://127.0.0.1:{server.server_port}/"
    print(f"LRPL: {url}")
    print(f"Журналы: {events_path.parent}")
    if not args.no_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        logging.getLogger("lrpl").info("LRPL stopped by user")
    finally:
        server.server_close()
        index.close()
    return 0

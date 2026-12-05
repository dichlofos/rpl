"""Recover missing camera clocks from filename patterns supported by intact EXIF."""

import re
from collections import Counter, defaultdict
from dataclasses import replace
from datetime import datetime, timedelta, timezone

TIMESTAMP = re.compile(r"(?<!\d)(\d{8})[_-](\d{6})(\d{3})?(?!\d)")


def filename_clock(path):
    matches = list(TIMESTAMP.finditer(path.stem))
    if len(matches) != 1:
        return None
    match = matches[0]
    try:
        clock = datetime.strptime(match[1] + match[2], "%Y%m%d%H%M%S")  # noqa: DTZ007
        if match[3]:
            clock = clock.replace(microsecond=int(match[3]) * 1000)
    except ValueError:
        return None
    pattern = (path.stem[: match.start()], bool(match[3]), path.stem[match.end() :])
    return pattern, clock


def recover_filename_times(photos, progress=None):
    references = defaultdict(dict)
    for number, photo in enumerate(photos, 1):
        if progress and (number == 1 or number % 100 == 0 or number == len(photos)):
            progress("references", number, len(photos), 0)
        parsed = filename_clock(photo.path)
        if (
            not parsed
            or photo.captured_at is None
            or photo.camera == "unknown-camera"
            or getattr(photo, "time_source", "exif") != "exif"
        ):
            continue
        pattern, clock = parsed
        captured = photo.captured_at
        wall_time = captured.replace(tzinfo=None)
        if not pattern[1]:
            wall_time = wall_time.replace(microsecond=0)
        offset = round((wall_time - clock).total_seconds())
        zone = captured.utcoffset()
        model = (offset, int(zone.total_seconds()) if zone is not None else None)
        # Copies in subdirectories must not count as independent evidence.
        references[(pattern, photo.camera)][photo.path.name] = model
    models = defaultdict(list)
    for (pattern, camera), samples in references.items():
        counts = Counter(samples.values())
        model, support = counts.most_common(1)[0]
        if support >= 3 and support / len(samples) >= 0.95:
            models[pattern].append((camera, *model))
    recovered = []
    for number, photo in enumerate(photos, 1):
        if progress and (number == 1 or number % 100 == 0 or number == len(photos)):
            progress("recovery", number, len(photos), len(recovered))
        parsed = filename_clock(photo.path)
        if photo.captured_at is not None or not parsed:
            continue
        pattern, clock = parsed
        candidates = [
            model for model in models[pattern] if photo.camera in {"unknown-camera", model[0]}
        ]
        if len(candidates) != 1:
            continue
        camera, offset, zone = candidates[0]
        try:
            captured = clock + timedelta(seconds=offset)
            if zone is not None:
                captured = captured.replace(tzinfo=timezone(timedelta(seconds=zone)))
        except (OverflowError, ValueError):
            continue
        recovered.append(
            replace(
                photo,
                captured_at=captured,
                timezone_explicit=zone is not None,
                camera=camera,
                time_source="filename",
            )
        )
    if progress:
        progress("recovery", len(photos), len(photos), len(recovered))
    return recovered

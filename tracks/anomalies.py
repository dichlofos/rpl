from datetime import timedelta
from statistics import median

import gpxpy
from gpxpy.geo import haversine_distance

from .models import Track, TrackTimeline
from .services import timestamp_milliseconds


def point_times(track):
    # The compact timeline omits points without timestamps. Preserve their indices.
    timeline = getattr(track, "timeline", None)
    if timeline and timeline.points_count == track.points_count:
        return [p[0] for segment in timeline.data["segments"] for p in segment]
    with track.gpx_file.open("rb") as source:
        gpx = gpxpy.parse(source.read())
    return [
        timestamp_milliseconds(p.time) if p.time else None
        for line in gpx.tracks
        for segment in line.segments
        for p in segment.points
    ]


def previous_finish(track):
    if not track.started_at or not track.owner_id:
        return None
    previous = (
        Track.objects.filter(
            owner_id=track.owner_id,
            groups__in=track.groups.all(),
            deleted_at__isnull=True,
            points_count__gt=0,
            finished_at__lt=track.started_at,
            finished_at__gte=track.started_at - timedelta(hours=36),
        )
        .exclude(pk=track.pk)
        .order_by("-finished_at", "pk")
        .values("pk", "name", "finished_at")
        .first()
    )
    if not previous:
        return None
    timeline = TrackTimeline.objects.filter(track_id=previous["pk"]).first()
    if not timeline:
        return None
    end = timestamp_milliseconds(previous["finished_at"])
    points = [
        p for segment in timeline.data["segments"] for p in segment if end - 900_000 <= p[0] <= end
    ]
    if not points:
        return None
    # Limit the reference to the final stop, excluding the approach to camp.
    _, lon, lat, _ = max(points, key=lambda p: p[0])
    nearby = [p for p in points if haversine_distance(lat, lon, p[2], p[1]) <= 40]
    heights = [p[3] for p in nearby if p[3] is not None]
    return {
        "name": previous["name"],
        "coordinate": [
            median(p[1] for p in nearby),
            median(p[2] for p in nearby),
            median(heights) if heights else None,
        ],
    }

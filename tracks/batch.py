import json

from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.core.files.base import ContentFile
from django.db import transaction
from django.http import JsonResponse
from django.shortcuts import get_object_or_404
from django.views.decorators.http import require_POST
from gpxpy.geo import Location, length_3d

from .models import TrackGroup
from .permissions import require_manage
from .services import InvalidGPX, edit_gpx


def segments(geometry):
    match geometry["type"]:
        case "Point":
            yield [geometry["coordinates"]]
        case "LineString":
            yield geometry["coordinates"]
        case "MultiLineString":
            yield from geometry["coordinates"]
        case "GeometryCollection":
            for part in geometry["geometries"]:
                yield from segments(part)


def retained_segments(track, indices):
    if not isinstance(indices, list) or not all(type(i) is int for i in indices):
        raise InvalidGPX("Неверные индексы точек.")
    keep = set(indices)
    if indices != sorted(keep) or not keep or indices[0] < 0 or indices[-1] >= track.points_count:
        raise InvalidGPX("Неверный порядок или диапазон точек.")
    result = []
    offset = 0
    for segment in segments(track.geojson["geometry"]):
        if offset not in keep or offset + len(segment) - 1 not in keep:
            raise InvalidGPX("Нельзя удалять границы сегментов при сглаживании.")
        result.append([p for i, p in enumerate(segment, offset) if i in keep])
        offset += len(segment)
    return result


@login_required
@require_POST
@transaction.atomic
def simplify_group(request, public_id):
    group = get_object_or_404(TrackGroup, public_id=public_id)
    require_manage(request.user, group)
    try:
        payload = json.loads(request.body)
        items = payload["tracks"]
        save = payload["save"]
        if type(save) is not bool or not isinstance(items, dict) or not items:
            raise ValueError
        tracks = group.tracks.filter(
            public_id__in=items.keys(), deleted_at__isnull=True, points_count__gt=0
        ).order_by("pk")
        if save:
            tracks = tracks.select_for_update()
        tracks = list(tracks)
        if len(tracks) != len(items):
            raise ValueError
        plans = {}
        for track in tracks:
            require_manage(request.user, track)
            key = str(track.public_id)
            item = items[key]
            if item["version"] != track.gpx_file.name:
                return JsonResponse({"error": "Трек изменён. Повторите предпросмотр."}, status=409)
            plans[key] = retained_segments(track, item["indices"])
    except (ValidationError, ValueError, KeyError, TypeError, AttributeError):
        return JsonResponse({"error": "Проверьте состав группы и список точек."}, status=400)

    if not save:
        return JsonResponse(
            {
                str(t.public_id): {
                    "before": t.distance_m,
                    "after": sum(
                        length_3d(
                            [Location(p[1], p[0], p[2] if len(p) > 2 else None) for p in segment]
                        )
                        for segment in plans[str(t.public_id)]
                    ),
                }
                for t in tracks
            }
        )

    for track in tracks:
        key = str(track.public_id)
        indices = items[key]["indices"]
        if len(indices) == track.points_count:
            continue
        coords = [p[:2] for segment in plans[key] for p in segment]
        with track.gpx_file.open("rb") as source:
            result = edit_gpx(source.read(), coords, retained_indices=indices)
        track.gpx_file = ContentFile(result, name="simplified.gpx")
        track.save()
    return JsonResponse({"saved": len(tracks)})

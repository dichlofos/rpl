import json
import sys
import uuid
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from tracks.models import Track, TrackGroup
from tracks.services import line_segments


class Command(BaseCommand):
    help = "Export OpenTopoMap PNG or JPEG cards for a track, a group or a JSON snapshot."
    requires_system_checks = ()

    def add_arguments(self, parser):
        source = parser.add_mutually_exclusive_group(required=True)
        source.add_argument("--track", type=uuid.UUID, help="Public track UUID")
        source.add_argument("--group", type=uuid.UUID, help="Public track group UUID")
        source.add_argument("--input", help="JSON map specifications, or - for stdin")
        parser.add_argument("--output", type=Path, required=True, help="Output directory")
        parser.add_argument("--offline", action="store_true", help="Only use cached tiles")
        parser.add_argument("--cache-dir", type=Path)
        parser.add_argument(
            "--jpeg",
            action="store_true",
            help="JPEG 1000 px for --track or --group (default PNG 1400 px)",
        )
        parser.add_argument("--zoom", type=int, choices=range(1, 18))

    def specs(self, options):
        if options["input"]:
            if options["jpeg"]:
                raise CommandError("With --input, use .jpg filenames in JSON instead of --jpeg")
            source = options["input"]
            specs = json.load(sys.stdin) if source == "-" else json.loads(Path(source).read_text())
            if not isinstance(specs, dict):
                raise CommandError("Expected a mapping of PNG names to map specs")
            yield from specs.items()
            return
        extension = "jpg" if options["jpeg"] else "png"
        tracks = Track.objects.filter(deleted_at__isnull=True)
        if options["track"]:
            tracks = tracks.filter(public_id=options["track"])
        else:
            group = TrackGroup.objects.get(public_id=options["group"])
            tracks = tracks.filter(group_memberships__group=group).order_by(
                "group_memberships__position", "pk"
            )
        for track in tracks.only("geojson", "public_id").iterator(chunk_size=16):
            segments = line_segments(track.geojson.get("geometry"))
            if segments:
                yield f"{track.public_id}.{extension}", {"segments": segments}

    def handle(self, *args, **options):
        try:
            from tracks import minimaps
        except (ImportError, OSError) as exc:
            raise CommandError("Install libcairo2 and the RPL minimaps extra") from exc
        directory = options["output"]
        count = 0
        try:
            directory.mkdir(parents=True, exist_ok=True)
            for name, spec in self.specs(options):
                if Path(name).name != name or not name.endswith((".png", ".jpg", ".jpeg")):
                    raise CommandError(f"Invalid output name: {name}")
                if not isinstance(spec, dict) or spec.keys() - {
                    "segments",
                    "zoom",
                    "bounds",
                    "markers",
                }:
                    raise CommandError(f"Invalid specification for {name}")
                if options["zoom"] is not None:
                    spec["zoom"] = options["zoom"]
                path = directory / name
                minimaps.draw(
                    path,
                    cache=options["cache_dir"] or minimaps.CACHE,
                    offline=options["offline"],
                    **spec,
                )
                count += 1
                self.stdout.write(str(path))
        except (
            OSError,
            ValueError,
            TypeError,
            KeyError,
            TrackGroup.DoesNotExist,
            minimaps.cairo.CairoError,
        ) as exc:
            raise CommandError(str(exc)) from exc
        if not count:
            raise CommandError("No matching tracks with lines")
        self.stdout.write(minimaps.CREDIT)

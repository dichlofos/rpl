import io
import json
import tempfile
from pathlib import Path
from unittest import skipUnless
from unittest.mock import patch

from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, override_settings

from tracks.models import Track, TrackGroup
from tracks.tests.test_tracks import GPX

try:
    from tracks import minimaps
except (ImportError, OSError):
    minimaps = None


@skipUnless(minimaps, "requires the minimaps extra")
class MinimapTests(TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.cache = self.root / "cache"
        self.out = self.root / "out"
        settings = override_settings(MEDIA_ROOT=directory.name)
        settings.enable()
        self.addCleanup(settings.disable)

    def export(self, *args):
        call_command(
            "export_minimaps",
            *args,
            "--cache-dir",
            str(self.cache),
            "--output",
            str(self.out),
            stdout=io.StringIO(),
        )

    def test_group_and_offline_track(self):
        group = TrackGroup.objects.create(name="Walk")
        track = Track.objects.create(gpx_file=SimpleUploadedFile("route.gpx", GPX))
        group.tracks.add(track)
        buf = io.BytesIO()
        surface = minimaps.cairo.ImageSurface(minimaps.cairo.FORMAT_RGB24, 256, 256)
        surface.write_to_png(buf)
        with patch(
            "tracks.minimaps.urlopen", side_effect=lambda *a, **kw: io.BytesIO(buf.getvalue())
        ) as fetch:
            self.export("--group", str(group.public_id))
            self.assertGreater(fetch.call_count, 0)
            path = self.out / f"{track.public_id}.png"
            first = path.read_bytes()
            self.assertTrue(first.startswith(bytes.fromhex("89504e47")))
            path.unlink()
            fetch.reset_mock()
            self.export("--track", str(track.public_id), "--offline")
            self.assertEqual(path.read_bytes(), first)
            from PIL import Image, JpegImagePlugin

            self.export("--track", str(track.public_id), "--offline", "--jpeg")
            with Image.open(path.with_suffix(".jpg")) as image:
                self.assertEqual(image.format, "JPEG")
                self.assertEqual(image.width, 1000)
                self.assertEqual(JpegImagePlugin.get_sampling(image), 0)
            spec = {"card.jpg": {"segments": [track.geojson["geometry"]["coordinates"]]}}
            with patch("sys.stdin", io.StringIO(json.dumps(spec))):
                self.export("--input", "-", "--offline")
            self.assertEqual(
                (self.out / "card.jpg").read_bytes(), path.with_suffix(".jpg").read_bytes()
            )
            fetch.assert_not_called()

    def test_snapshot_offline_and_invalid_name(self):
        with patch("tracks.minimaps.urlopen") as fetch:
            spec = {"segments": [[[71, 39], [71.001, 39.001]]]}
            for name, reason in [
                ("../unsafe.png", "Invalid output name"),
                ("day.png", "Missing OpenTopoMap tile"),
            ]:
                with (
                    patch("sys.stdin", io.StringIO(json.dumps({name: spec}))),
                    self.assertRaisesMessage(CommandError, reason),
                ):
                    self.export("--input", "-", "--offline")
            fetch.assert_not_called()

import json
import tempfile

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse

from tracks.anomalies import point_times
from tracks.models import Track
from tracks.tests.test_tracks import GPX


class IntervalTests(TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        settings = override_settings(MEDIA_ROOT=directory.name)
        settings.enable()
        self.addCleanup(settings.disable)
        owner = get_user_model().objects.create_user("owner")
        self.client.force_login(owner)
        self.track = Track.objects.create(owner=owner, gpx_file=SimpleUploadedFile("test.gpx", GPX))
        self.times = point_times(self.track)
        self.coords = self.track.geojson["geometry"]["coordinates"]

    def post(self, updates, retained=(0, 1, 2)):
        response = self.client.post(
            reverse("tracks:edit", args=[self.track.public_id]),
            json.dumps(
                {
                    "coordinates": [self.coords[i][:2] for i in retained],
                    "retained_indices": retained,
                    "point_updates": updates,
                }
            ),
            content_type="application/json",
        )
        self.track.refresh_from_db()
        return response.status_code

    def test_interpolation(self):
        middle = self.times[0] + 123456
        self.assertEqual(self.post([{"index": 1, "time_ms": middle}]), 200)
        self.assertEqual(point_times(self.track), [self.times[0], middle, self.times[2]])
        self.assertEqual(self.track.geojson["geometry"]["coordinates"], self.coords)

    def test_stop(self):
        self.coords[0] = self.coords[2] = self.coords[1]
        self.assertEqual(self.post([{"index": i, "elevation": 125} for i in (0, 2)], (0, 2)), 200)
        self.assertEqual(point_times(self.track), self.times[::2])
        self.assertEqual(self.track.distance_m, 0)
        self.assertEqual(
            self.track.geojson["geometry"]["coordinates"], [self.coords[1][:2] + [125]] * 2
        )

    def test_invalid_changes(self):
        for updates in (
            {"index": 0},
            [{"index": 1, "elevation": 10}],
            [{"index": 2, "time_ms": self.times[0]}],
            [{"index": 0, "time_ms": 10**20}],
            [{"index": 0, "elevation": "abc"}],
        ):
            with self.subTest(updates=updates):
                self.assertEqual(self.post(updates, (0, 2)), 400)
                self.assertEqual(point_times(self.track), self.times)

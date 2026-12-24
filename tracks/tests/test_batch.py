import json
import tempfile

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse

from tracks.models import Track, TrackGroup
from tracks.tests.test_tracks import GPX


class BatchTests(TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        settings = override_settings(MEDIA_ROOT=directory.name)
        settings.enable()
        self.addCleanup(settings.disable)
        self.owner = get_user_model().objects.create_user("owner")
        self.client.force_login(self.owner)
        self.group = TrackGroup.objects.create(name="Trip", owner=self.owner)
        self.tracks = [
            Track.objects.create(owner=self.owner, gpx_file=SimpleUploadedFile("test.gpx", GPX))
            for i in range(2)
        ]
        self.group.tracks.add(*self.tracks)
        self.url = reverse("tracks:group-simplify", args=[self.group.public_id])
        self.items = {
            str(t.public_id): {"version": t.gpx_file.name, "indices": [0, 2]} for t in self.tracks
        }

    def post(self, save=True):
        return self.client.post(
            self.url,
            json.dumps({"tracks": self.items, "save": save}),
            content_type="application/json",
        )

    def test_preview_and_selected_save(self):
        t, other = self.tracks
        self.assertContains(self.client.get(self.group.get_absolute_url()), "Проверить все треки")
        url = reverse("tracks:anomaly-data", args=[t.public_id])
        data = self.client.get(url, {"batch": "1"}).json()
        self.assertEqual(data["geometry"], t.geojson["geometry"])
        self.assertEqual(data["version"], t.gpx_file.name)
        preview = self.post(False).json()
        self.assertEqual(preview[str(t.public_id)]["before"], t.distance_m)
        t.refresh_from_db()
        self.assertEqual(t.points_count, 3)
        del self.items[str(other.public_id)]
        self.assertEqual(self.post().status_code, 200)
        t.refresh_from_db()
        other.refresh_from_db()
        self.assertEqual(t.points_count, 2)
        self.assertAlmostEqual(preview[str(t.public_id)]["after"], t.distance_m)
        self.assertEqual(other.points_count, 3)
        with t.original_gpx_file.open("rb") as f:
            self.assertEqual(f.read(), GPX)
        self.assertEqual(self.post().status_code, 409)

    def test_stale_and_invalid_are_atomic(self):
        first, second = self.tracks
        item = self.items[str(second.public_id)]
        item["version"] = "stale"
        self.assertEqual(self.post().status_code, 409)
        item["version"] = second.gpx_file.name
        item["indices"] = [1, 2]
        self.assertEqual(self.post().status_code, 400)
        first.refresh_from_db()
        self.assertEqual(first.points_count, 3)

    def test_outside_group_and_non_owner(self):
        self.group.tracks.remove(self.tracks[0])
        self.assertEqual(self.post().status_code, 400)
        self.client.force_login(get_user_model().objects.create_user("other"))
        self.assertEqual(self.post().status_code, 403)
        self.assertNotContains(
            self.client.get(self.group.get_absolute_url()), "Проверить все треки"
        )

import tempfile

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse

from tracks.models import Track, TrackGroup
from tracks.tests.test_tracks import GPX


class AnomalyTests(TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        settings = override_settings(MEDIA_ROOT=directory.name)
        settings.enable()
        self.addCleanup(settings.disable)
        self.owner = get_user_model().objects.create_user("owner")
        self.client.force_login(self.owner)
        self.group = TrackGroup.objects.create(name="Trip", owner=self.owner)
        self.current = self.add_track(GPX)
        self.url = reverse("tracks:anomaly-data", args=[self.current.public_id])

    def add_track(self, content):
        track = Track.objects.create(
            owner=self.owner, gpx_file=SimpleUploadedFile("test.gpx", content)
        )
        self.group.tracks.add(track)
        return track

    def test_reference_and_times(self):
        self.add_track(
            GPX.replace(b"08-09", b"08-08")
            .replace(b"37.6200", b"37.6300")
            .replace(b"55.7510", b"55.7520")
        )
        payload = self.client.get(self.url).json()
        self.assertEqual(payload["previous"]["coordinate"], [37.63, 55.752, 130])
        self.assertEqual(payload["times"][1] - payload["times"][0], 300000)
        self.assertContains(self.client.get(self.current.get_absolute_url()), "Поиск аномалий")

    def test_ownership_group_and_gap(self):
        self.add_track(GPX.replace(b"08-09", b"08-06"))
        other = self.add_track(GPX.replace(b"08-09", b"08-08"))
        self.group.tracks.remove(other)
        self.assertIsNone(self.client.get(self.url).json()["previous"])
        self.group.tracks.add(other)
        stranger = get_user_model().objects.create_user("stranger")
        Track.objects.filter(pk=other.pk).update(owner=stranger)
        self.assertIsNone(self.client.get(self.url).json()["previous"])
        self.client.force_login(stranger)
        self.assertEqual(self.client.get(self.url).status_code, 403)

    def test_missing_time_keeps_index(self):
        track = self.add_track(GPX.replace(b"<time>2026-08-09T08:05:00Z</time>", b""))
        payload = self.client.get(reverse("tracks:anomaly-data", args=[track.public_id])).json()
        self.assertEqual(len(payload["times"]), 3)
        self.assertIsNone(payload["times"][1])

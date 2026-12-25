from django.test import SimpleTestCase

from tracks.elevation import elevation_totals
from tracks.services import parse_gpx
from tracks.tests.test_tracks import GPX


def segment(*heights):
    return [[0, 0, h] if h is not None else [0, 0] for h in heights]


class ElevationTests(SimpleTestCase):
    def test_slow_climb_and_one_point_spike(self):
        points = segment(*range(101))
        points[50][2] = 900
        self.assertEqual(elevation_totals([points]), (100, 0))
        self.assertEqual(elevation_totals([points[::-1]]), (0, 100))

    def test_strict_threshold_and_full_reversal(self):
        points = segment(0, 50, 50, 40, 40, 100, 100, 80, 80, 150)
        self.assertEqual(elevation_totals([points]), (170, 20))
        self.assertEqual(elevation_totals([points[::-1]]), (20, 170))

    def test_endpoints_and_gaps(self):
        self.assertEqual(
            elevation_totals([segment(0, 8, None, 100, 70), segment(200), segment(300, 330)]),
            (38, 30),
        )
        self.assertEqual(elevation_totals([]), (0, 0))

    def test_parse_keeps_legacy_values_and_original_profile(self):
        result = parse_gpx(GPX)
        self.assertEqual((result.elevation_gain_m, result.elevation_loss_m), (5, 0))
        self.assertAlmostEqual(result.gpxpy_gain_m, 7.5)
        self.assertAlmostEqual(result.gpxpy_loss_m, 2.5)
        self.assertEqual(result.geojson["geometry"]["coordinates"][1][2], 135)

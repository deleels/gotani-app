"""NDVI picture: the newest clear pass, read from the raw GeoTIFF and drawn on GoTani's fixed scale."""

import io
import json
from unittest import mock

from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse
from PIL import Image, TiffImagePlugin

from farm.bootstrap import ROLE_OWNER
from geo import services
from geo.tests import FakeResponse, make_user, square


def geotiff(values, w, h, x0=11891002.74, y0=-736709.63, px=9.5546):
    """A float GeoTIFF in Web Mercator like Agromonitoring's (nodata -9999)."""
    im = Image.new("F", (w, h))
    im.putdata(values)
    ifd = TiffImagePlugin.ImageFileDirectory_v2()
    ifd[33550] = (px, px, 0.0)
    ifd.tagtype[33550] = 12
    ifd[33922] = (0.0, 0.0, 0.0, x0, y0, 0.0)
    ifd.tagtype[33922] = 12
    ifd[34737] = "WGS 84 / Pseudo-Mercator|WGS 84|"
    ifd[42113] = "-9999"
    buf = io.BytesIO()
    im.save(buf, "TIFF", tiffinfo=ifd)
    return buf.getvalue()


class ClearPassTests(TestCase):
    def test_newest_clear_pass_wins_over_newer_cloudy_ones(self):
        rows = [{"dt": 3, "cloud": 100, "coverage": 100, "ndvi_image": "a"},
                {"dt": 2, "cloud": 95, "coverage": 100, "ndvi_image": "b"},
                {"dt": 1, "cloud": 0.2, "coverage": 100, "ndvi_image": "c"}]
        self.assertEqual(services.image_pass(rows)["dt"], 1)

    def test_all_cloudy_falls_back_to_least_cloudy(self):
        rows = [{"dt": 2, "cloud": 100, "coverage": 100, "ndvi_image": "a"},
                {"dt": 1, "cloud": 60, "coverage": 100, "ndvi_image": "b"}]
        pick = services.image_pass(rows)
        self.assertEqual(pick["dt"], 1)
        self.assertFalse(services.is_clear(pick))

    def test_low_coverage_is_not_clear(self):
        self.assertFalse(services.is_clear({"cloud": 0, "coverage": 40}))

    def test_parse_geotiff_bounds_and_nodata(self):
        rows, bounds = services.parse_ndvi_tiff(geotiff([0.1, 0.5, -9999.0, 0.85], 2, 2))
        self.assertEqual(rows[0][0], 0.10000000149011612)
        self.assertIsNone(rows[1][0])
        (s, w), (n, e) = bounds
        self.assertAlmostEqual(w, 106.81869, places=4)
        self.assertAlmostEqual(n, -6.6033, places=3)
        self.assertLess(s, n)
        self.assertGreater(e, w)

    def test_classes(self):
        self.assertEqual([services.ndvi_class(v) for v in (-0.2, 0.2, 0.45, 0.7, 0.9)], [0, 1, 2, 3, 4])


@override_settings(AGRO_API_KEY="test-key")
class NdviGridTests(TestCase):
    def setUp(self):
        cache.clear()
        self.owner = make_user("owner", ROLE_OWNER)
        self.polygon = services.create_polygon(self.owner, "Blok A", square())
        self.tiff = geotiff([0.1, 0.3, 0.5, 0.7, -9999.0, 0.9], 3, 2)

    def fake_get(self, url, params=None, timeout=None):
        if url.endswith("/image/search"):
            base = {"type": "Sentinel-2", "dc": 100, "stats": {}}
            return FakeResponse([
                dict(base, dt=200, cl=100, image={"ndvi": "https://img/cloudy.png"}, data={"ndvi": "https://data/cloudy.tif"}),
                dict(base, dt=100, cl=1, image={"ndvi": "https://img/clear.png"}, data={"ndvi": "https://data/clear.tif"})])
        if url.endswith("/ndvi/history"):
            return FakeResponse([])
        if url == "https://data/clear.tif":
            return FakeResponse(content=self.tiff)
        return FakeResponse(status=404)

    @mock.patch("geo.services.requests.post")
    @mock.patch("geo.services.requests.get")
    def test_grid_png_and_views(self, get, post):
        get.side_effect = self.fake_get
        post.return_value = FakeResponse({"id": "agro-1"})
        g = services.fetch_ndvi_grid(self.polygon)
        self.assertEqual((g["dt"], g["clear"]), (100, True))  # the cloudy newer pass is skipped
        self.assertEqual(g["grid"][1][1], None)
        self.assertEqual([c["pct"] for c in g["classes"]], [20, 20, 20, 20, 20])
        self.assertEqual(g["mean"], 0.5)
        png = Image.open(io.BytesIO(services.render_ndvi_png(self.polygon)))
        self.assertEqual((png.size, png.getpixel((1, 1))[3]), ((3, 2), 0))  # no data is transparent
        self.client.force_login(self.owner)
        r = self.client.get(reverse("geo:polygon_ndvi_data", args=[self.polygon.pk]))
        self.assertEqual(r.status_code, 200)
        self.assertNotIn("test-key", r.content.decode())
        self.assertEqual(self.client.get(reverse("geo:polygon_ndvi", args=[self.polygon.pk]))["Content-Type"], "image/png")
        public = services.public_satellite(services.fetch_satellite(self.polygon))
        self.assertNotIn("https://data", json.dumps(public))

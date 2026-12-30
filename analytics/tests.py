import json
from datetime import timedelta
from io import StringIO

from django.core.cache import caches
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework import status

from command.tests.helpers import DevConsoleTestCase

from .models import Click

CLICKS = "/analytics/clicks/"


def post(client, body, content_type="application/json", **extra):
    data = body if isinstance(body, (str, bytes)) else json.dumps(body)
    return client.post(CLICKS, data, content_type=content_type, **extra)


class ClickRecorderTests(TestCase):
    def setUp(self):
        caches["assistant"].clear()

    def test_stores_clicks_relative_to_the_window_middle(self):
        response = post(self.client, {
            "path": "/about?ref=x#top",
            "w": 1440,
            "clicks": [{"x": 720, "y": 300, "t": "A"}, {"x": 100, "y": 2400, "t": "button"}],
        })
        self.assertEqual(response.status_code, 204)
        rows = list(Click.objects.order_by("y").values("path", "device", "dx", "y", "target"))
        self.assertEqual(rows, [
            {"path": "/about", "device": "desktop", "dx": 0, "y": 300, "target": "a"},
            {"path": "/about", "device": "desktop", "dx": -620, "y": 2400, "target": "button"},
        ])

    def test_narrow_windows_count_as_mobile(self):
        post(self.client, {"path": "/", "w": 390, "clicks": [{"x": 195, "y": 10}]})
        self.assertEqual(Click.objects.get().device, Click.MOBILE)

    def test_bad_items_are_skipped_not_fatal(self):
        post(self.client, {"path": "/", "w": 800, "clicks": [
            {"x": 900, "y": 1},            # past the window
            {"x": -1, "y": 1},
            {"x": 10, "y": "1"},
            {"x": True, "y": 1},
            "nope",
            {"x": 10, "y": 20, "t": "<script>"},
        ]})
        click = Click.objects.get()
        self.assertEqual((click.dx, click.y, click.target), (10 - 400, 20, ""))

    def test_at_most_50_clicks_per_batch(self):
        post(self.client, {"path": "/", "w": 800,
                           "clicks": [{"x": 1, "y": i} for i in range(80)]})
        self.assertEqual(Click.objects.count(), 50)

    def test_rejects_paths_that_are_not_site_paths(self):
        for path in ("https://evil.test/", "//evil.test/x", "about", "/a b", "/" + "x" * 300, 7):
            response = post(self.client, {"path": path, "w": 800, "clicks": [{"x": 1, "y": 1}]})
            self.assertEqual(response.status_code, 400, path)
        self.assertFalse(Click.objects.exists())

    def test_rejects_bad_bodies(self):
        self.assertEqual(post(self.client, "{not json").status_code, 400)
        self.assertEqual(post(self.client, [1, 2]).status_code, 400)
        self.assertEqual(post(self.client, {"path": "/", "w": 50, "clicks": []}).status_code, 400)
        self.assertEqual(post(self.client, "[" * 5000 + "]" * 5000).status_code, 400)

    def test_non_finite_numbers_are_bad_values_not_errors(self):
        # json.loads takes NaN, Infinity and 1e400; int() of them raises.
        for w in ("NaN", "Infinity", "-Infinity", "1e400"):
            body = '{"path": "/", "w": %s, "clicks": []}' % w
            self.assertEqual(post(self.client, body).status_code, 400, w)
        body = ('{"path": "/", "w": 800, "clicks": [{"x": NaN, "y": 1}, '
                '{"x": 1, "y": Infinity}, {"x": 1e400, "y": 1}, {"x": 10, "y": 20}]}')
        self.assertEqual(post(self.client, body).status_code, 204)
        click = Click.objects.get()
        self.assertEqual((click.dx, click.y), (10 - 400, 20))

    def test_json_only(self):
        response = post(self.client, "path=/", content_type="application/x-www-form-urlencoded")
        self.assertEqual(response.status_code, 415)
        self.assertEqual(self.client.get(CLICKS).status_code, 405)

    @override_settings(ANALYTICS_CLICK_RATE=2)
    def test_rate_limited_batches_are_dropped_quietly(self):
        body = {"path": "/", "w": 800, "clicks": [{"x": 1, "y": 1}]}
        codes = [post(self.client, body, REMOTE_ADDR="203.0.113.9").status_code for _ in range(4)]
        self.assertEqual(codes, [204, 204, 204, 204])
        self.assertEqual(Click.objects.count(), 2)

    @override_settings(ANALYTICS_CLICKS_ENABLED=False)
    def test_switched_off_stores_nothing(self):
        post(self.client, {"path": "/", "w": 800, "clicks": [{"x": 1, "y": 1}]})
        self.assertFalse(Click.objects.exists())

    @override_settings(ANALYTICS_RETENTION_DAYS=30)
    def test_purge_removes_old_clicks(self):
        Click.objects.create(path="/", device="desktop", dx=0, y=0,
                             created_at=timezone.now() - timedelta(days=31))
        Click.objects.create(path="/", device="desktop", dx=0, y=0)
        call_command("purge_clicks", stdout=StringIO())
        self.assertEqual(Click.objects.count(), 1)


class HeatmapAPITests(DevConsoleTestCase):
    def setUp(self):
        super().setUp()
        now = timezone.now()
        Click.objects.bulk_create(
            [Click(path="/about", device="desktop", dx=-3, y=5, target="a") for _ in range(3)]
            + [Click(path="/about", device="desktop", dx=100, y=900, target="button")]
            + [Click(path="/about", device="mobile", dx=0, y=40)]
            + [Click(path="/", device="desktop", dx=0, y=0)]
            + [Click(path="/old", device="desktop", dx=0, y=0,
                     created_at=now - timedelta(days=40))]
        )

    def test_pages_most_clicked_first_within_days(self):
        rows = self.client.get("/command/heatmap/pages/").json()
        self.assertEqual(
            [(r["path"], r["clicks"], r["desktop"], r["mobile"]) for r in rows],
            [("/about", 5, 4, 1), ("/", 1, 1, 0)],
        )
        rows = self.client.get("/command/heatmap/pages/", {"days": 60}).json()
        self.assertIn("/old", [r["path"] for r in rows])

    def test_heatmap_bins_clicks(self):
        body = self.client.get("/command/heatmap/", {"path": "/about"}).json()
        self.assertEqual(body["device"], "desktop")
        self.assertEqual(body["reference_width"], 1280)
        self.assertEqual(body["total"], 4)
        self.assertEqual(body["max_y"], 900)
        # dx -3 falls in the bin [-8, 0), centred at -4; y 5 in [0, 8), centred at 4.
        self.assertEqual(body["points"][0], [-4, 4, 3])
        self.assertIn([100, 900 - 900 % 8 + 4, 1], body["points"])
        self.assertEqual(body["targets"][0], {"target": "a", "clicks": 3})

    def test_targets_add_up_to_every_click(self):
        # Fourteen kinds, most clicked first: t0 has 15 clicks, t13 has 2.
        Click.objects.bulk_create(
            Click(path="/many", device="desktop", dx=0, y=0, target=f"t{i}")
            for i in range(14) for _ in range(15 - i)
        )
        body = self.client.get("/command/heatmap/", {"path": "/many"}).json()
        self.assertEqual(len(body["targets"]), 13)
        self.assertEqual(body["targets"][0], {"target": "t0", "clicks": 15})
        self.assertEqual(body["targets"][-1], {"target": "elsewhere", "clicks": 3 + 2})
        self.assertEqual(sum(t["clicks"] for t in body["targets"]), body["total"])

    def test_no_remainder_row_when_nothing_is_left_over(self):
        body = self.client.get("/command/heatmap/", {"path": "/about"}).json()
        self.assertEqual(body["targets"], [{"target": "a", "clicks": 3},
                                           {"target": "button", "clicks": 1}])

    def test_page_without_clicks(self):
        body = self.client.get("/command/heatmap/", {"path": "/quiet"}).json()
        self.assertEqual((body["total"], body["max_y"], body["points"], body["targets"]),
                         (0, 0, [], []))

    def test_clicks_without_a_known_element_are_other(self):
        Click.objects.create(path="/plain", device="desktop", dx=0, y=0, target="")
        Click.objects.create(path="/plain", device="desktop", dx=0, y=0, target="other")
        body = self.client.get("/command/heatmap/", {"path": "/plain"}).json()
        self.assertEqual(body["targets"], [{"target": "other", "clicks": 2}])

    def test_mobile_heatmap(self):
        body = self.client.get("/command/heatmap/", {"path": "/about", "device": "mobile"}).json()
        self.assertEqual((body["total"], body["reference_width"]), (1, 390))

    def test_bad_query_is_400(self):
        for params in ({"path": "about"}, {"path": "/x", "device": "tv"},
                       {"path": "/x", "days": "0"}, {"path": "/x", "days": "400"}):
            response = self.client.get("/command/heatmap/", params)
            self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST, params)

import random
from decimal import Decimal
from unittest import mock

from django.core.cache import cache
from django.test import SimpleTestCase, TestCase

from routing.models import FuelStation
from routing.services.geo import decode_polyline, haversine_miles
from routing.services.optimizer import (
    InfeasibleRoute,
    StationOnRoute,
    plan_fuel_stops,
    plan_fuel_stops_practical,
)
from routing.services.places import normalize_name, parse_city_state, parse_latlon
from routing.services.stations import invalidate_station_index


def brute_force_cost(total, stations, cap, start_fuel, penalty=0.0):
    """Exact DP over integer-mile fuel levels (small instances only) to validate the
    optimisers. Returns min(fuel cost + penalty * stops), or None if infeasible."""
    nodes = sorted(stations, key=lambda s: s.mile)
    inf = float("inf")
    # best[f] = min cost to be at current node with f miles of fuel
    best = {start_fuel: 0.0}
    pos = 0
    for s in nodes + [StationOnRoute(-1, total, 0.0)]:
        d = s.mile - pos
        arrived = {}
        for f, c in best.items():
            if f >= d:
                arrived[f - d] = min(arrived.get(f - d, inf), c)
        if not arrived:
            return None
        if s.key == -1:
            return min(arrived.values())
        best = dict(arrived)
        for f, c in arrived.items():
            for g in range(f + 1, cap + 1):
                cost = c + (g - f) / 10 * s.price + penalty
                if cost < best.get(g, inf):
                    best[g] = cost
        pos = s.mile
    return None


class OptimizerTests(SimpleTestCase):
    def test_no_stop_needed_when_tank_covers_trip(self):
        plan = plan_fuel_stops(300, [StationOnRoute(1, 100, 3.0)], 500, 10)
        self.assertEqual(plan.purchases, [])
        self.assertEqual(plan.total_cost, 0)

    def test_buys_only_what_is_needed_to_reach_destination(self):
        plan = plan_fuel_stops(700, [StationOnRoute(1, 400, 3.0)], 500, 10)
        self.assertEqual(len(plan.purchases), 1)
        # Arrive at 400 with 100 mi left, need 300 mi more -> 200 mi = 20 gal
        self.assertAlmostEqual(plan.purchases[0].gallons, 20.0)
        self.assertAlmostEqual(plan.total_cost, 60.0)

    def test_prefers_cheap_station_and_fills_up_there(self):
        stations = [StationOnRoute(1, 100, 2.0), StationOnRoute(2, 450, 5.0), StationOnRoute(3, 550, 4.0)]
        plan = plan_fuel_stops(1000, stations, 500, 10)
        # Fill fully at the $2 station (mile 100) -> reach 600; then need 400 more.
        self.assertEqual(plan.purchases[0].key, 1)
        self.assertAlmostEqual(plan.purchases[0].gallons, 10.0)  # arrive with 400 of 500
        self.assertAlmostEqual(plan.total_cost, 10 * 2.0 + 40 * 4.0)

    def test_infeasible_gap(self):
        with self.assertRaises(InfeasibleRoute):
            plan_fuel_stops(1200, [StationOnRoute(1, 100, 3.0), StationOnRoute(2, 700, 3.0)], 500, 10)

    def test_empty_start_cannot_reach_first_station(self):
        with self.assertRaises(InfeasibleRoute):
            plan_fuel_stops(800, [StationOnRoute(1, 50, 3.0)], 500, 10, start_fuel_miles=10)

    def test_greedy_matches_exact_dp_on_random_routes(self):
        rng = random.Random(42)
        checked = 0
        for _ in range(300):
            total = rng.randint(200, 1400)
            stations = [
                StationOnRoute(i, rng.randint(0, total), round(rng.uniform(2.8, 4.5), 2))
                for i in range(rng.randint(1, 12))
            ]
            start = rng.choice([0, 50, 250, 500])
            expected = brute_force_cost(total, stations, 500, start)
            try:
                got = plan_fuel_stops(total, stations, 500, 10, start_fuel_miles=start).total_cost
            except InfeasibleRoute:
                self.assertIsNone(expected)
                continue
            self.assertIsNotNone(expected)
            self.assertAlmostEqual(got, expected, places=6)
            checked += 1
        self.assertGreater(checked, 50)

    def test_stop_penalty_dp_matches_exact_objective(self):
        rng = random.Random(7)
        checked = 0
        for _ in range(150):
            total = rng.randint(200, 1400)
            stations = [
                StationOnRoute(i, rng.randint(0, total), round(rng.uniform(2.8, 4.5), 2))
                for i in range(rng.randint(1, 10))
            ]
            start = rng.choice([0, 100, 500])
            penalty = rng.choice([0.5, 3.0, 20.0])
            expected = brute_force_cost(total, stations, 500, start, penalty)
            if expected is None:
                continue
            plan = plan_fuel_stops_practical(total, stations, 500, 10, start, stop_penalty=penalty)
            got = plan.total_cost + penalty * len(plan.purchases)
            self.assertAlmostEqual(got, expected, places=6)
            # never worse on cost than necessary, never more stops than the pure-cost plan
            pure = plan_fuel_stops(total, stations, 500, 10, start)
            self.assertLessEqual(len(plan.purchases), len(pure.purchases))
            checked += 1
        self.assertGreater(checked, 30)


class ParsingTests(SimpleTestCase):
    def test_city_state(self):
        self.assertEqual(parse_city_state("Chicago, IL"), ("Chicago", "IL"))
        self.assertEqual(parse_city_state("Saint Louis, Missouri, USA"), ("Saint Louis", "MO"))
        self.assertEqual(parse_city_state("Dallas, TX 75201"), ("Dallas", "TX"))
        self.assertIsNone(parse_city_state("Toronto, ON"))

    def test_latlon(self):
        self.assertEqual(parse_latlon("41.88, -87.63"), (41.88, -87.63))
        self.assertIsNone(parse_latlon("Chicago"))

    def test_normalize(self):
        self.assertEqual(normalize_name("St. Louis"), "saint louis")
        self.assertEqual(normalize_name("Ft Worth"), "fort worth")

    def test_polyline(self):
        pts = decode_polyline("_p~iF~ps|U_ulLnnqC_mqNvxq`@")
        self.assertEqual(pts.tolist(), [[38.5, -120.2], [40.7, -120.95], [43.252, -126.453]])


def _fake_osrm(start, finish, n=400):
    """Straight line start->finish encoded as an OSRM-like response."""
    lat = [start[0] + (finish[0] - start[0]) * i / (n - 1) for i in range(n)]
    lon = [start[1] + (finish[1] - start[1]) * i / (n - 1) for i in range(n)]
    return lat, lon


def _encode(points):
    out, plat, plon = [], 0, 0
    for lat, lon in points:
        ilat, ilon = round(lat * 1e5), round(lon * 1e5)
        for d in (ilat - plat, ilon - plon):
            v = ~(d << 1) if d < 0 else d << 1
            while v >= 0x20:
                out.append(chr((0x20 | (v & 0x1F)) + 63))
                v >>= 5
            out.append(chr(v + 63))
        plat, plon = ilat, ilon
    return "".join(out)


class RouteApiTests(TestCase):
    """End-to-end through the view with the OSRM HTTP call mocked out."""

    START = (41.0, -100.0)
    FINISH = (41.0, -84.0)  # ~830 miles due east

    def setUp(self):
        cache.clear()
        invalidate_station_index()
        lat, lon = _fake_osrm(self.START, self.FINISH)
        self.osrm_payload = {
            "code": "Ok",
            "routes": [{
                "distance": float(haversine_miles(*self.START, *self.FINISH)) * 1609.344,
                "duration": 45000,
                "geometry": _encode(list(zip(lat, lon))),
            }],
        }
        for i, (lon_, price) in enumerate([(-97.0, "3.50"), (-93.0, "2.90"), (-90.0, "3.80"), (-88.0, "3.10")]):
            FuelStation.objects.create(
                opis_id=i + 1, name=f"Stop {i}", address="I-80", city="X", state="NE",
                retail_price=Decimal(price), latitude=41.01, longitude=lon_,
            )
        # A station far from the route must be ignored.
        FuelStation.objects.create(opis_id=99, name="Far", address="", city="Y", state="KS",
                                   retail_price=Decimal("1.00"), latitude=38.0, longitude=-95.0)

    def tearDown(self):
        invalidate_station_index()

    def _get(self, **params):
        resp_obj = mock.Mock()
        resp_obj.json.return_value = self.osrm_payload
        with mock.patch("routing.services.external.requests.Session.get", return_value=resp_obj) as m:
            resp = self.client.get("/api/route/", params)
        return resp, m

    def test_route_plan(self):
        resp, osrm = self._get(start="41.0,-100.0", finish="41.0,-84.0")
        self.assertEqual(resp.status_code, 200, resp.content)
        body = resp.json()
        self.assertEqual(osrm.call_count, 1)
        self.assertEqual(body["meta"]["external_api_calls"], {"routing": 1, "geocoding": 0})
        names = [s["name"] for s in body["fuel_stops"]]
        self.assertNotIn("Far", names)
        self.assertEqual(names, ["Stop 1"])  # cheapest station, reached on the starting tank
        dist = body["route"]["distance_miles"]
        self.assertAlmostEqual(body["summary"]["total_gallons_purchased"], (dist - 500) / 10, places=1)
        self.assertAlmostEqual(body["summary"]["total_fuel_cost"],
                               round(body["summary"]["total_gallons_purchased"] * 2.90, 2), places=1)
        kinds = [f["properties"]["kind"] for f in body["map"]["features"]]
        self.assertEqual(kinds[:3], ["route", "start", "finish"])
        self.assertIn("/api/route/map/", body["map"]["html_url"])

    def test_second_request_uses_cache(self):
        self._get(start="41.0,-100.0", finish="41.0,-84.0")
        resp, osrm = self._get(start="41.0,-100.0", finish="41.0,-84.0")
        self.assertEqual(osrm.call_count, 0)
        self.assertTrue(resp.json()["meta"]["route_from_cache"])

    def test_post_json(self):
        resp_obj = mock.Mock()
        resp_obj.json.return_value = self.osrm_payload
        with mock.patch("routing.services.external.requests.Session.get", return_value=resp_obj):
            resp = self.client.post("/api/route/", {"start": "41.0,-100.0", "finish": "41.0,-84.0"},
                                    content_type="application/json")
        self.assertEqual(resp.status_code, 200)

    def test_map_page(self):
        resp_obj = mock.Mock()
        resp_obj.json.return_value = self.osrm_payload
        with mock.patch("routing.services.external.requests.Session.get", return_value=resp_obj):
            resp = self.client.get("/api/route/map/", {"start": "41.0,-100.0", "finish": "41.0,-84.0"})
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "plan-geojson")

    def test_validation(self):
        self.assertEqual(self.client.get("/api/route/", {"start": "41,-100"}).status_code, 400)
        self.assertEqual(self.client.get("/api/route/", {"start": "51.5,-0.1", "finish": "41,-84"}).status_code, 404)
        r = self.client.get("/api/route/", {"start": "41,-100", "finish": "41,-84", "start_fuel": "2"})
        self.assertEqual(r.status_code, 400)

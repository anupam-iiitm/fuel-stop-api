import json
from urllib.parse import urlencode

from django.conf import settings
from django.http import JsonResponse
from django.shortcuts import render
from django.urls import reverse
from django.views import View
from django.views.decorators.csrf import csrf_exempt
from django.utils.decorators import method_decorator

from .services.external import ExternalServiceError, LocationNotFound
from .services.optimizer import InfeasibleRoute
from .services.planner import PlanOptions, plan_trip


class BadRequest(Exception):
    pass


def _params(request) -> dict:
    if request.method == "POST":
        if request.content_type == "application/json":
            try:
                data = json.loads(request.body or b"{}")
            except json.JSONDecodeError as exc:
                raise BadRequest(f"Invalid JSON body: {exc}")
            if not isinstance(data, dict):
                raise BadRequest("JSON body must be an object.")
            return data
        return request.POST.dict()
    return request.GET.dict()


def _parse(params: dict) -> tuple[str, str, PlanOptions]:
    cfg = settings.FUEL_ROUTE
    start = str(params.get("start") or "").strip()
    finish = str(params.get("finish") or "").strip()
    if not start or not finish:
        raise BadRequest("Both 'start' and 'finish' are required, e.g. ?start=Chicago, IL&finish=Denver, CO")
    try:
        detour = float(params.get("max_detour_miles", cfg["DEFAULT_MAX_DETOUR_MILES"]))
        start_fuel = float(params.get("start_fuel", 1.0))
        stop_penalty = float(params.get("stop_penalty", cfg["DEFAULT_STOP_PENALTY"]))
    except (TypeError, ValueError):
        raise BadRequest("'max_detour_miles', 'start_fuel' and 'stop_penalty' must be numbers.")
    if not 0 < detour <= cfg["MAX_ALLOWED_DETOUR_MILES"]:
        raise BadRequest(f"'max_detour_miles' must be in (0, {cfg['MAX_ALLOWED_DETOUR_MILES']:g}].")
    if not 0 <= start_fuel <= 1:
        raise BadRequest("'start_fuel' is the starting tank fraction and must be between 0 and 1.")
    if not 0 <= stop_penalty <= 1000:
        raise BadRequest("'stop_penalty' must be between 0 and 1000 dollars.")
    return start, finish, PlanOptions(detour, start_fuel, stop_penalty)


def _run(request):
    """Returns (result_dict, None) or (None, (status, error_payload))."""
    try:
        start, finish, options = _parse(_params(request))
        result = plan_trip(start, finish, options)
    except BadRequest as exc:
        return None, (400, {"error": "bad_request", "detail": str(exc)})
    except LocationNotFound as exc:
        return None, (404, {"error": "location_not_found", "detail": str(exc)})
    except InfeasibleRoute as exc:
        return None, (
            422,
            {"error": "no_feasible_fuel_plan", "detail": str(exc),
             "at_route_mile": round(exc.at_mile, 1), "gap_miles": round(exc.gap_miles, 1),
             "hint": "Try a larger max_detour_miles."},
        )
    except ExternalServiceError as exc:
        return None, (502, {"error": "upstream_unavailable", "detail": str(exc)})
    query = urlencode({k: v for k, v in _params(request).items() if k in
                       ("start", "finish", "max_detour_miles", "start_fuel", "stop_penalty")})
    result["map"]["html_url"] = request.build_absolute_uri(f"{reverse('route-map')}?{query}")
    return result, None


@method_decorator(csrf_exempt, name="dispatch")
class RouteView(View):
    """GET or POST /api/route/  -> JSON route, optimal fuel stops, total cost, GeoJSON map."""

    http_method_names = ["get", "post", "options"]

    def get(self, request):
        return self._respond(request)

    def post(self, request):
        return self._respond(request)

    def _respond(self, request):
        result, err = _run(request)
        if err:
            status, payload = err
            return JsonResponse(payload, status=status)
        return JsonResponse(result)


def route_map(request):
    """GET /api/route/map/ -> interactive Leaflet map of the same plan (same cached route)."""
    result, err = _run(request)
    if err:
        status, payload = err
        return render(request, "routing/map.html", {"error": payload}, status=status)
    return render(request, "routing/map.html", {"plan": result})


def index(request):
    example = {"start": "New York, NY", "finish": "Los Angeles, CA"}
    return JsonResponse(
        {
            "service": "Fuel route planner",
            "endpoints": {
                "route_json": request.build_absolute_uri(reverse("route")) + "?" + urlencode(example),
                "route_map": request.build_absolute_uri(reverse("route-map")) + "?" + urlencode(example),
            },
            "parameters": {
                "start / finish": "'City, ST', 'City, State', 'lat,lon' or a US address",
                "max_detour_miles": f"optional, default {settings.FUEL_ROUTE['DEFAULT_MAX_DETOUR_MILES']:g}",
                "start_fuel": "optional starting tank fraction 0..1, default 1 (full)",
                "stop_penalty": "optional $ per stop traded against fuel cost, default "
                f"{settings.FUEL_ROUTE['DEFAULT_STOP_PENALTY']:g}; 0 = absolute cheapest",
            },
        }
    )

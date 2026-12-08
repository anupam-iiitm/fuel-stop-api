import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"

SECRET_KEY = os.environ.get("DJANGO_SECRET_KEY", "dev-only-insecure-key-change-me")
DEBUG = os.environ.get("DJANGO_DEBUG", "1") == "1"
ALLOWED_HOSTS = os.environ.get("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1,[::1]").split(",")

INSTALLED_APPS = [
    "django.contrib.contenttypes",
    "django.contrib.staticfiles",
    "routing",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.gzip.GZipMiddleware",
]

ROOT_URLCONF = "config.urls"
WSGI_APPLICATION = "config.wsgi.application"
ASGI_APPLICATION = "config.asgi.application"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {"context_processors": []},
    },
]

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": BASE_DIR / "db.sqlite3",
    }
}

CACHES = {
    "default": {
        "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
        "LOCATION": "fuel-route",
        "TIMEOUT": 60 * 60 * 6,
        "OPTIONS": {"MAX_ENTRIES": 500},
    }
}

# Map tile servers expect a Referer; Django's default ("same-origin") strips it cross-origin.
SECURE_REFERRER_POLICY = "strict-origin-when-cross-origin"

LANGUAGE_CODE = "en-us"
TIME_ZONE = "UTC"
USE_I18N = False
USE_TZ = True
STATIC_URL = "static/"
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# --- Fuel route planner -------------------------------------------------------
FUEL_ROUTE = {
    # Free, key-less routing: the public OSRM demo server. Point this at a self-hosted
    # OSRM instance in production (same API, much faster and no usage limits).
    "OSRM_URL": os.environ.get("OSRM_URL", "https://router.project-osrm.org"),
    "OSRM_TIMEOUT_SECONDS": float(os.environ.get("OSRM_TIMEOUT_SECONDS", "20")),
    # Only used when a start/finish is not "lat,lon" and not a "City, ST" we know offline.
    "NOMINATIM_URL": os.environ.get("NOMINATIM_URL", "https://nominatim.openstreetmap.org"),
    "HTTP_USER_AGENT": "fuel-route-planner/1.0 (Django assessment app)",
    "VEHICLE_RANGE_MILES": 500.0,
    "VEHICLE_MPG": 10.0,
    # Stations are geocoded to their town, so allow some slack between town centre and road.
    "DEFAULT_MAX_DETOUR_MILES": 5.0,
    "MAX_ALLOWED_DETOUR_MILES": 25.0,
    # Dollars a fuel stop "costs" (time off the highway). Stops the optimiser from pulling
    # over to buy one gallon to save a few cents. 0 = pure minimum fuel cost.
    "DEFAULT_STOP_PENALTY": 3.0,
}

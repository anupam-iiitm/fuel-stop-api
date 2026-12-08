import logging
import os

from django.core.wsgi import get_wsgi_application

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
application = get_wsgi_application()


def _warm_up():
    """Load the offline gazetteer and the station index into memory at server start, so
    the first request doesn't pay for it (~200 ms)."""
    try:
        from routing.services.places import get_gazetteer
        from routing.services.stations import get_station_index

        get_gazetteer()
        get_station_index()
    except Exception:  # e.g. migrations not run yet; requests will load lazily / error clearly
        logging.getLogger(__name__).warning("Fuel route warm-up skipped", exc_info=True)


_warm_up()

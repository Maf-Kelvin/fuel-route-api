"""WSGI entry point."""

import logging
import os

from django.core.wsgi import get_wsgi_application

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
application = get_wsgi_application()

# Load stations and place data now, so the first request does not pay for it.
try:
    from routing.services.factory import get_planner

    get_planner().data.current()
except Exception:  # for example before the first migration or import
    logging.getLogger(__name__).warning("Reference data not preloaded.", exc_info=True)

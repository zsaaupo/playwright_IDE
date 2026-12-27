import logging

from django.db import OperationalError, connection
from django.http import JsonResponse
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_safe

from .api import csrf_error_response

logger = logging.getLogger(__name__)


@require_safe
@never_cache
def health(request):
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT current_schema()")
            schema, = cursor.fetchone()
    except OperationalError:
        logger.warning("Database readiness check failed")
        return JsonResponse({"status": "unavailable"}, status=503)
    if schema is None:
        logger.warning("The configured PostgreSQL schema is unavailable")
        return JsonResponse({"status": "unavailable"}, status=503)
    return JsonResponse({"status": "ok"})


def csrf_failure(request, reason=""):
    if request.path.startswith("/api/"):
        return csrf_error_response()
    return render(request, "403_csrf.html", status=403)

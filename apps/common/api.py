from django.http import JsonResponse
from rest_framework.views import exception_handler as drf_exception_handler


def error_payload(code, message, fields=None):
    return {"error": {"code": code, "message": message, "fields": fields or {}}}


def exception_handler(exc, context):
    response = drf_exception_handler(exc, context)
    if response is None:
        return None
    detail = response.data
    if isinstance(detail, dict) and "detail" in detail:
        message = detail["detail"]
        response.data = error_payload(getattr(message, "code", "request_failed"), str(message))
    else:
        fields = detail if isinstance(detail, dict) else {"non_field_errors": detail}
        response.data = error_payload("invalid_input", "Check the submitted fields.", fields)
    return response


def csrf_error_response():
    return JsonResponse(
        error_payload("csrf_failed", "Refresh the page and submit again."), status=403
    )

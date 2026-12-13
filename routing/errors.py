"""One JSON error shape for every failure."""

import logging

from django.http import JsonResponse
from rest_framework import exceptions
from rest_framework.response import Response

from routing.request_id import current as request_id
from routing.services.planner import PlanningError

logger = logging.getLogger(__name__)

DRF_CODES = {
    exceptions.ValidationError: ("VALIDATION_ERROR", "Request validation failed."),
    exceptions.ParseError: ("VALIDATION_ERROR", "The body is not valid JSON."),
    exceptions.MethodNotAllowed: ("METHOD_NOT_ALLOWED", "Method not allowed."),
    exceptions.UnsupportedMediaType: ("UNSUPPORTED_MEDIA_TYPE", "Send application/json."),
    exceptions.Throttled: ("RATE_LIMITED", "Too many requests."),
}


def error_body(code: str, message: str, details: dict | None = None) -> dict:
    return {"error": {"code": code, "message": message, "details": details or {},
                      "request_id": request_id()}}


def exception_handler(error: Exception, context: dict) -> Response:
    """DRF hook: map exceptions to the documented format."""
    retry_after = None
    if isinstance(error, PlanningError):
        status, retry_after = error.status, error.retry_after
        body = error_body(error.code, str(error), error.details)
    elif type(error) in DRF_CODES:
        status, retry_after = error.status_code, getattr(error, "wait", None)
        code, message = DRF_CODES[type(error)]
        details = error.detail if isinstance(error, exceptions.ValidationError) else {}
        if isinstance(details, list):
            details = {"non_field_errors": details}
        body = error_body(code, message, details)
    else:
        logger.error("Unhandled error", exc_info=error)
        status, body = 500, error_body("INTERNAL_ERROR", "An unexpected error occurred.")
    response = Response(body, status=status)
    if retry_after:
        response["Retry-After"] = str(int(retry_after) or 1)
    return response


def not_found(request, exception=None) -> JsonResponse:
    return JsonResponse(error_body("NOT_FOUND", "Unknown URL."), status=404)


def server_error(request) -> JsonResponse:
    return JsonResponse(error_body("INTERNAL_ERROR", "An unexpected error occurred."),
                        status=500)

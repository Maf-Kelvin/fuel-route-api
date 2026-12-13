"""One ID per request: returned in `X-Request-ID`, error bodies and success bodies, and logged."""

import contextvars
import logging
import re
import time
import uuid

logger = logging.getLogger("routing.request")
_current: contextvars.ContextVar[str | None] = contextvars.ContextVar("request_id", default=None)
ACCEPTED = re.compile(r"^[A-Za-z0-9._-]{8,64}$")  # a caller's ID is kept only if it is tame


def current() -> str:
    """The ID of the request being handled (a fresh one outside any request)."""
    return _current.get() or uuid.uuid4().hex[:8]


class RequestIdMiddleware:
    def __init__(self, get_response) -> None:
        self.get_response = get_response

    def __call__(self, request):
        supplied = request.headers.get("X-Request-ID", "")
        request_id = supplied if ACCEPTED.match(supplied) else uuid.uuid4().hex[:8]
        token = _current.set(request_id)
        started = time.perf_counter()
        try:
            response = self.get_response(request)
        finally:
            _current.reset(token)
        response["X-Request-ID"] = request_id
        logger.info("request_id=%s method=%s path=%s status=%s ms=%.1f", request_id,
                    request.method, request.path, response.status_code,
                    (time.perf_counter() - started) * 1000)
        return response

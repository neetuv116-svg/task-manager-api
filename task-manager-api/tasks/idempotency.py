
import json
import threading
from functools import wraps

from django.core.serializers.json import DjangoJSONEncoder
from rest_framework.response import Response

from .errors import error_response

_STORE = {}
_LOCK = threading.Lock()


def _fingerprint(request):
    """Path + JSON body, normalised so key order doesn't matter."""
    try:
        body = json.dumps(request.data, sort_keys=True, cls=DjangoJSONEncoder)
    except (TypeError, ValueError):
        body = str(request.data)
    return {"path": request.path, "body": body}


def idempotent(view_method):
    """Decorator for viewset methods that create things."""

    @wraps(view_method)
    def wrapper(self, request, *args, **kwargs):
        key = request.headers.get("Idempotency-Key")
        if not key:
            return view_method(self, request, *args, **kwargs)

        fingerprint = _fingerprint(request)

        # The lock makes "check, run, store" atomic, so two retries arriving
        # at the same moment can't both create a row.
        with _LOCK:
            entry = _STORE.get(key)
            if entry is not None:
                if entry["body"] == fingerprint:
                    stored = entry["response"]
                    response = Response(stored["data"], status=stored["status"])
                    response["Idempotent-Replayed"] = "true"
                    return response
                return error_response(
                    "IDEMPOTENCY_KEY_REUSED",
                    "Idempotency-Key was already used with a different request body",
                    [{"field": "Idempotency-Key", "issue": "reused with a different body"}],
                    status=422,
                )

            response = view_method(self, request, *args, **kwargs)

            if 200 <= response.status_code < 300:
                # Store a plain JSON copy of the data, not the live object.
                data = json.loads(json.dumps(response.data, cls=DjangoJSONEncoder))
                _STORE[key] = {
                    "body": fingerprint,
                    "response": {"data": data, "status": response.status_code},
                }
            return response

    return wrapper


def clear_store():
    """Used by the tests."""
    with _LOCK:
        _STORE.clear()

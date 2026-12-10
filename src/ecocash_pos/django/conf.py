from contextlib import contextmanager

from django.conf import settings
from django.utils.module_loading import import_string

DEFAULTS = {
    "PENDING_EXPIRY": 120,
    "LATE_RECHECK_WINDOW": 1800,
    "SECRET_KEY": None,
    "REQUIRE_ENCRYPTION": False,
    "CALLBACK_MAX_BODY_BYTES": 16384,
    "CALLBACK_RATE_LIMIT": 60,
    "TRANSPORT": None,
    "RETRY_ATTEMPTS": 3,
    "SALES_PROVIDER": None,
    "CALLBACK_VERIFIER": None,
}

_override = {}


def get(name):
    if name in _override:
        return _override[name]
    return getattr(settings, "ECOCASH_POS", {}).get(name, DEFAULTS[name])


def resolve(value):
    return import_string(value) if isinstance(value, str) else value


@contextmanager
def use_transport(transport, **client_kwargs):
    _override["TRANSPORT"] = transport
    _override["CLIENT_KWARGS"] = client_kwargs
    try:
        yield
    finally:
        _override.pop("TRANSPORT", None)
        _override.pop("CLIENT_KWARGS", None)


def client_kwargs():
    return _override.get("CLIENT_KWARGS", {})

import logging

import requests
from urllib3.exceptions import (
    ConnectTimeoutError,
    NameResolutionError,
    NewConnectionError,
)

from .errors import ConnectError, ReadTimeout

log = logging.getLogger("ecocash_pos")

SECRET_KEYS = ("pin", "password", "secret", "token", "authorization")


def redact(data):
    if isinstance(data, dict):
        return {
            k: ("***" if any(s in str(k).lower() for s in SECRET_KEYS) else redact(v))
            for k, v in data.items()
        }
    if isinstance(data, list):
        return [redact(v) for v in data]
    return data


def _never_sent(exc):
    if isinstance(exc, requests.ConnectTimeout):
        return True
    inner = exc.args[0] if exc.args else None
    reason = getattr(inner, "reason", None)
    return isinstance(reason, (NewConnectionError, ConnectTimeoutError, NameResolutionError))


class RequestsTransport:
    def __init__(self, config):
        self.config = config
        self.session = requests.Session()
        self.session.auth = (config.username, config.password)
        self.session.headers.update({"Content-Type": "application/json", "Accept": "application/json"})

    def request(self, method, path, json=None):
        url = self.config.base_url + path
        log.debug("%s %s %s", method, url, redact(json) if json else "")
        try:
            resp = self.session.request(
                method, url, json=json, timeout=(self.config.connect_timeout, self.config.read_timeout)
            )
        except requests.ConnectionError as exc:
            if _never_sent(exc):
                raise ConnectError(str(exc)) from exc
            raise ReadTimeout(str(exc)) from exc
        except requests.Timeout as exc:
            if isinstance(exc, requests.ConnectTimeout):
                raise ConnectError(str(exc)) from exc
            raise ReadTimeout(str(exc)) from exc
        try:
            body = resp.json()
        except ValueError:
            body = {"statusMessage": resp.text[:200]}
        if not isinstance(body, dict):
            body = {"statusMessage": str(body)[:200]}
        log.debug("%s -> %s %s", url, resp.status_code, redact(body))
        return resp.status_code, body

    def close(self):
        self.session.close()

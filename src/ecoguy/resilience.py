import random
import threading
import time
from dataclasses import dataclass

from .errors import APIError, CircuitOpen, TransportError


@dataclass
class RetryPolicy:
    attempts: int = 3
    base_delay: float = 0.5
    factor: float = 2.0
    max_delay: float = 8.0
    jitter: bool = True


def run_with_retry(fn, policy, retryable, sleep=time.sleep, rng=random.random):
    last = None
    for attempt in range(max(policy.attempts, 1)):
        try:
            return fn()
        except Exception as exc:
            if not retryable(exc) or attempt == policy.attempts - 1:
                raise
            last = exc
            delay = min(policy.base_delay * policy.factor ** attempt, policy.max_delay)
            sleep(delay * rng() if policy.jitter else delay)
    raise last


@dataclass
class BreakerConfig:
    failure_threshold: int = 5
    recovery_seconds: float = 30.0
    success_threshold: int = 1


class CircuitBreaker:
    def __init__(self, config=None, clock=time.monotonic):
        self.config = config or BreakerConfig()
        self._clock = clock
        self._lock = threading.Lock()
        self._failures = 0
        self._successes = 0
        self._opened_at = None
        self._probing = False

    @property
    def state(self):
        with self._lock:
            return self._state()

    def _state(self):
        if self._opened_at is None:
            return "closed"
        if self._clock() - self._opened_at >= self.config.recovery_seconds:
            return "half_open"
        return "open"

    @staticmethod
    def counts_as_failure(exc):
        if isinstance(exc, TransportError):
            return True
        return isinstance(exc, APIError) and (exc.status_code or 0) >= 500

    def call(self, fn):
        with self._lock:
            state = self._state()
            if state == "open":
                raise CircuitOpen(self.config.recovery_seconds - (self._clock() - self._opened_at))
            if state == "half_open":
                if self._probing:
                    raise CircuitOpen(1.0)
                self._probing = True
        try:
            result = fn()
        except Exception as exc:
            with self._lock:
                self._probing = False
                if self.counts_as_failure(exc):
                    self._failures += 1
                    if self._opened_at is not None or self._failures >= self.config.failure_threshold:
                        self._opened_at = self._clock()
                        self._successes = 0
                else:
                    self._record_success()
            raise
        with self._lock:
            self._probing = False
            self._record_success()
        return result

    def _record_success(self):
        self._failures = 0
        if self._opened_at is not None:
            self._successes += 1
            if self._successes >= self.config.success_threshold:
                self._opened_at = None
                self._successes = 0

    def reset(self):
        with self._lock:
            self._failures = self._successes = 0
            self._opened_at = None
            self._probing = False


_registry = {}
_registry_lock = threading.Lock()


def breaker_for(key, config=None):
    with _registry_lock:
        if key not in _registry:
            _registry[key] = CircuitBreaker(config)
        return _registry[key]


def reset_breakers():
    with _registry_lock:
        _registry.clear()

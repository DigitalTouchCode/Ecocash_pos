class EcoCashError(Exception):
    pass


class ConfigError(EcoCashError):
    pass


class ValidationError(EcoCashError):
    def __init__(self, message, field=None):
        super().__init__(message)
        self.field = field


class TransportError(EcoCashError):
    pass


class ConnectError(TransportError):
    """The request never reached EcoCash. Always safe to retry."""


class ReadTimeout(TransportError):
    """The request may have reached EcoCash. Never resend, look it up."""


class APIError(EcoCashError):
    def __init__(self, message, status_code=None, code="", body=None):
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.body = body or {}


class AuthError(APIError):
    pass


class NotFound(APIError):
    pass


class DuplicateCorrelator(APIError):
    pass


class CircuitOpen(EcoCashError):
    def __init__(self, retry_after):
        super().__init__(f"EcoCash circuit open, retry in {retry_after:.0f}s")
        self.retry_after = retry_after


class RefundNotAllowed(EcoCashError):
    pass

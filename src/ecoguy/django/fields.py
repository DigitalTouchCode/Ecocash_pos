from django.core.checks import Warning
from django.core.exceptions import ImproperlyConfigured
from django.db import models

from . import conf

PREFIX = "enc:"


def _fernet():
    key = conf.get("SECRET_KEY")
    if not key:
        return None
    try:
        from cryptography.fernet import Fernet
    except ImportError as exc:
        raise ImproperlyConfigured("Install ecoguy[crypto] to encrypt merchant secrets") from exc
    return Fernet(key.encode() if isinstance(key, str) else key)


class SecretField(models.TextField):
    def get_prep_value(self, value):
        value = super().get_prep_value(value)
        fernet = _fernet()
        if value and not value.startswith(PREFIX):
            if fernet:
                return PREFIX + fernet.encrypt(value.encode()).decode()
            if conf.get("REQUIRE_ENCRYPTION"):
                raise ImproperlyConfigured(
                    "ECOGUY['SECRET_KEY'] and ecoguy[crypto] are required "
                    "when REQUIRE_ENCRYPTION is enabled"
                )
        return value

    def from_db_value(self, value, expression, connection):
        if value and value.startswith(PREFIX):
            fernet = _fernet()
            if fernet is None:
                raise ImproperlyConfigured("ECOGUY['SECRET_KEY'] is required to read encrypted merchant secrets")
            return fernet.decrypt(value[len(PREFIX):].encode()).decode()
        return value

    def check(self, **kwargs):
        errors = super().check(**kwargs)
        if not conf.get("SECRET_KEY"):
            errors.append(
                Warning(
                    "EcoCash merchant secrets are stored in plain text.",
                    hint="Set ECOGUY['SECRET_KEY'] to a Fernet key and install ecoguy[crypto].",
                    obj=self,
                    id="ecoguy.W001",
                )
            )
        return errors

from dataclasses import dataclass, field

from .errors import ConfigError

BASE_URLS = {
    "sandbox": "https://developers.ecocash.co.zw/sandbox",
    "live": "https://developers.ecocash.co.zw/live",
}


@dataclass
class MerchantConfig:
    username: str = field(repr=False)
    password: str = field(repr=False)
    merchant_code: str
    merchant_pin: str = field(repr=False)
    merchant_number: str
    terminal_id: str
    merchant_name: str
    super_merchant_name: str = "ECOCASH"
    location: str = "Harare"
    country_code: str = "ZW"
    environment: str = "sandbox"
    currency: str = "USD"
    channel: str = "POS"
    base_url: str = ""
    connect_timeout: float = 5.0
    read_timeout: float = 30.0
    amount_format: str = "number"
    msisdn_format: str = "local"
    refund_tran_type: str = "REF"

    def __post_init__(self):
        if self.environment not in BASE_URLS:
            raise ConfigError("environment must be 'sandbox' or 'live'")
        if self.amount_format not in ("number", "string"):
            raise ConfigError("amount_format must be 'number' or 'string'")
        if self.msisdn_format not in ("local", "international"):
            raise ConfigError("msisdn_format must be 'local' or 'international'")
        if self.refund_tran_type not in ("REF", "REV"):
            raise ConfigError("refund_tran_type must be 'REF' or 'REV'")
        self.base_url = (self.base_url or BASE_URLS[self.environment]).rstrip("/")

    def merchant_fields(self):
        return {
            "merchantCode": self.merchant_code,
            "merchantPin": self.merchant_pin,
            "merchantNumber": self.merchant_number,
            "countryCode": self.country_code,
            "terminalID": self.terminal_id,
            "location": self.location,
            "superMerchantName": self.super_merchant_name,
            "merchantName": self.merchant_name,
        }

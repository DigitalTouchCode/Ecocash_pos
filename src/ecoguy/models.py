import uuid
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Optional


def _new_correlator():
    return str(uuid.uuid4())


@dataclass
class ChargeRequest:
    msisdn: str
    amount: Decimal
    description: str = "POS Payment"
    currency: Optional[str] = None
    correlator: str = field(default_factory=_new_correlator)
    reference_code: Optional[str] = None
    notify_url: str = ""
    channel: Optional[str] = None

    def __post_init__(self):
        if not self.reference_code:
            self.reference_code = "INV" + self.correlator.replace("-", "")[:8].upper()


@dataclass
class RefundRequest:
    original_reference: str
    msisdn: str
    amount: Decimal
    description: str = "Customer refund"
    currency: Optional[str] = None
    correlator: str = field(default_factory=_new_correlator)
    reference_code: Optional[str] = None
    notify_url: str = ""
    tran_type: Optional[str] = None

    def __post_init__(self):
        if not self.reference_code:
            self.reference_code = "RFD" + self.correlator.replace("-", "")[:8].upper()

import pytest

from .client import EcoCashClient
from .config import MerchantConfig
from .resilience import RetryPolicy, reset_breakers
from .simulator import SimulatedEcoCash


@pytest.fixture
def ecocash_config():
    return MerchantConfig(
        username="sbx_test",
        password="secret",
        merchant_code="001535",
        merchant_pin="1234",
        merchant_number="788732685",
        terminal_id="UAT00003",
        merchant_name="UAT STORE 3",
    )


@pytest.fixture
def ecocash_sim():
    return SimulatedEcoCash()


@pytest.fixture
def ecocash_client(ecocash_config, ecocash_sim):
    reset_breakers()
    return EcoCashClient(
        ecocash_config,
        transport=ecocash_sim,
        retry=RetryPolicy(jitter=False),
        sleep=ecocash_sim.advance,
        clock=lambda: ecocash_sim.now,
    )

from decimal import Decimal

import pytest

from ecocash_pos import (
    ChargeRequest,
    CircuitOpen,
    Decline,
    RefundRequest,
    Status,
    ValidationError,
)
from ecocash_pos.errors import AuthError, EcoCashError
from ecocash_pos.money import to_money
from ecocash_pos.outcome import parse
from ecocash_pos.phone import normalize_msisdn
from ecocash_pos.resilience import BreakerConfig, CircuitBreaker, RetryPolicy

MSISDN = "0771234567"


def charge(client, **kw):
    return client.charge(ChargeRequest(MSISDN, Decimal("2.50"), **kw))


def test_pin_matrix(ecocash_client, ecocash_sim):
    expected = {"0000": (Status.SUCCESS, None), "1111": (Status.FAILED, Decline.INSUFFICIENT_FUNDS),
                "2222": (Status.FAILED, Decline.WRONG_PIN), "9999": (Status.FAILED, Decline.LIMIT_EXCEEDED)}
    for pin, (status, decline) in expected.items():
        ecocash_sim.script(MSISDN, pin=pin)
        req = ChargeRequest(MSISDN, Decimal("1.00"))
        first = ecocash_client.charge(req)
        assert first.status is Status.PENDING
        final = ecocash_client.lookup(MSISDN, req.correlator)
        assert (final.status, final.decline) == (status, decline)


def test_charge_returns_pending_and_wait_resolves_late_approval(ecocash_client, ecocash_sim):
    ecocash_sim.script(MSISDN, pin="0000", delay=45)
    req = ChargeRequest(MSISDN, Decimal("5.00"))
    assert ecocash_client.charge(req).status is Status.PENDING
    result = ecocash_client.wait(MSISDN, req.correlator, timeout=120)
    assert result.ok and result.reference.startswith("MP")
    assert ecocash_sim.now >= 45


def test_wait_never_turns_silence_into_failure(ecocash_client, ecocash_sim):
    ecocash_sim.script(MSISDN, pin=None)
    req = ChargeRequest(MSISDN, Decimal("5.00"))
    ecocash_client.charge(req)
    result = ecocash_client.wait(MSISDN, req.correlator, timeout=30)
    assert result.status is Status.PENDING


def test_lost_response_is_uncertain_and_recoverable_without_a_second_charge(ecocash_client, ecocash_sim):
    ecocash_sim.lose_next_response()
    req = ChargeRequest(MSISDN, Decimal("3.00"))
    result = ecocash_client.charge(req)
    assert result.uncertain and result.status is Status.PENDING
    assert sum(1 for m, p, _ in ecocash_sim.calls if m == "POST") == 1
    assert ecocash_client.lookup(MSISDN, req.correlator).ok


def test_server_error_on_charge_retries_then_resolves_duplicate_via_lookup(ecocash_client, ecocash_sim):
    ecocash_sim.fail_next("http_503")
    result = charge(ecocash_client)
    assert result.status is Status.PENDING and not result.uncertain
    posts = [c for c in ecocash_sim.calls if c[0] == "POST"]
    assert len(posts) == 2


def test_duplicate_correlator_returns_existing_transaction(ecocash_client, ecocash_sim):
    req = ChargeRequest(MSISDN, Decimal("2.00"))
    first = ecocash_client.charge(req)
    second = ecocash_client.charge(req)
    assert second.reference == first.reference
    assert len(ecocash_sim.transactions) == 1


def test_connect_failure_is_retried_safely(ecocash_client, ecocash_sim):
    ecocash_sim.fail_next("connect", times=2)
    assert charge(ecocash_client).status is Status.PENDING
    assert len(ecocash_sim.transactions) == 1


def test_auth_error_is_raised(ecocash_client, ecocash_sim):
    ecocash_sim.fail_next("http_401")
    with pytest.raises(AuthError):
        charge(ecocash_client)


def test_validation_is_local_and_strict(ecocash_client):
    with pytest.raises(ValidationError):
        ecocash_client.charge(ChargeRequest(MSISDN, Decimal("1.005")))
    with pytest.raises(ValidationError):
        ecocash_client.charge(ChargeRequest("0712", Decimal("1.00")))
    with pytest.raises(ValidationError):
        ecocash_client.charge(ChargeRequest(MSISDN, Decimal("1.00"), currency="EUR"))


def test_refund_full_partial_and_over(ecocash_client, ecocash_sim):
    req = ChargeRequest(MSISDN, Decimal("10.00"))
    ecocash_client.charge(req)
    paid = ecocash_client.lookup(MSISDN, req.correlator)
    part = ecocash_client.refund(RefundRequest(paid.reference, MSISDN, Decimal("4.00")))
    assert part.ok and part.original_reference == paid.reference
    over = ecocash_client.refund(RefundRequest(paid.reference, MSISDN, Decimal("7.00")))
    assert over.status is Status.FAILED and over.decline is Decline.NOT_ELIGIBLE
    rest = ecocash_client.refund(RefundRequest(paid.reference, MSISDN, Decimal("6.00")))
    assert rest.ok


def test_refund_of_unpaid_charge_is_declined_not_raised(ecocash_client, ecocash_sim):
    ecocash_sim.script(MSISDN, pin="1111")
    req = ChargeRequest(MSISDN, Decimal("2.00"))
    ecocash_client.charge(req)
    failed = ecocash_client.lookup(MSISDN, req.correlator)
    result = ecocash_client.refund(RefundRequest(failed.reference, MSISDN, Decimal("2.00")))
    assert result.status is Status.FAILED and result.decline is Decline.NOT_ELIGIBLE


def test_refund_response_lost_is_uncertain_and_not_resent(ecocash_client, ecocash_sim):
    req = ChargeRequest(MSISDN, Decimal("5.00"))
    ecocash_client.charge(req)
    paid = ecocash_client.lookup(MSISDN, req.correlator)
    ecocash_sim.lose_next_response()
    ecocash_sim.fail_next("read_timeout")
    result = ecocash_client.refund(RefundRequest(paid.reference, MSISDN, Decimal("1.00")))
    assert result.uncertain and result.status is Status.PENDING
    assert sum(1 for c in ecocash_sim.calls if c[1].endswith("refund/")) == 1


def test_breaker_ignores_business_declines_and_opens_on_outages(ecocash_config, ecocash_sim):
    breaker = CircuitBreaker(BreakerConfig(failure_threshold=3, recovery_seconds=10), clock=lambda: ecocash_sim.now)
    from ecocash_pos import EcoCashClient
    client = EcoCashClient(ecocash_config, transport=ecocash_sim, breaker=breaker, retry=RetryPolicy(attempts=1), sleep=ecocash_sim.advance)
    original = ChargeRequest(MSISDN, Decimal("1.00"))
    client.charge(original)
    for _ in range(5):
        client.refund(RefundRequest("MISSING", MSISDN, Decimal("1.00")))
    assert breaker.state == "closed"
    ecocash_sim.fail_next("http_503", times=3, method="GET")
    for _ in range(3):
        with pytest.raises(EcoCashError):
            client.lookup(MSISDN, original.correlator)
    assert breaker.state == "open"
    with pytest.raises(CircuitOpen):
        client.lookup(MSISDN, original.correlator)
    ecocash_sim.advance(11)
    assert client.lookup(MSISDN, original.correlator).ok
    assert breaker.state == "closed"


def test_parse_handles_documented_and_observed_shapes():
    assert parse({"status": "PENDING", "statusCode": "200", "statusMessage": "Transaction Successful"}, kind="charge", correlator="c").status is Status.PENDING
    assert parse({"status": "SUCCESS", "statusCode": "200", "transactionId": "MP1"}, kind="charge", correlator="c").reference == "MP1"
    assert parse({"transactionOperationStatus": "PENDING SUBSCRIBER VALIDATION"}, kind="charge", correlator="c").status is Status.PENDING
    done = parse({"transactionOperationStatus": "COMPLETED", "serverReferenceCode": "778587612261129173611893"}, kind="charge", correlator="c")
    assert done.ok and done.reference == "778587612261129173611893"
    assert parse({"responseCode": "00", "transactionOperationStatus": "Charged", "ecocashReference": "MP2"}, kind="charge", correlator="c").ok
    assert parse({"responseCode": "05"}, kind="charge", correlator="c").status is Status.FAILED
    assert parse({"statusCode": "E010", "statusMessage": "Insufficient funds"}, kind="charge", correlator="c").decline is Decline.INSUFFICIENT_FUNDS
    assert parse({"something": "new"}, kind="charge", correlator="c").status is Status.PENDING


def test_helpers():
    assert normalize_msisdn("+263 77 123 4567") == "771234567"
    assert normalize_msisdn("0771234567", "international") == "263771234567"
    assert to_money("2.5") == Decimal("2.50")
    with pytest.raises(ValidationError):
        to_money("-1")


def test_secrets_not_in_repr(ecocash_config):
    text = repr(ecocash_config)
    assert "secret" not in text and "1234" not in text

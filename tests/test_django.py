from datetime import date
from decimal import Decimal

import pytest
from django.contrib.auth import get_user_model
from django.utils import timezone

from ecocash_pos import Decline, RefundNotAllowed, SimulatedEcoCash, ValidationError
from ecocash_pos.django import conf, signals
from ecocash_pos.django.models import CallbackReceipt, Merchant, Transaction
from ecocash_pos.django.reconcile import run as reconcile_run
from ecocash_pos.django.services import PaymentService, sweep
from ecocash_pos.reconcile import SaleLine
from ecocash_pos.resilience import RetryPolicy, reset_breakers

pytestmark = pytest.mark.django_db
MSISDN = "0771234567"


@pytest.fixture
def sim():
    return SimulatedEcoCash()


@pytest.fixture
def merchant():
    return Merchant.objects.create(
        name="Harare CBD", scope="branch1", username="sbx", password="pw", merchant_code="001535", merchant_pin="1234",
        merchant_number="788732685", terminal_id="UAT00003", merchant_name="UAT STORE 3",
    )


@pytest.fixture
def svc(merchant, sim):
    reset_breakers()
    with conf.use_transport(sim, retry=RetryPolicy(jitter=False), sleep=sim.advance):
        yield PaymentService(merchant)


def test_charge_creates_pending_row_and_refresh_confirms(svc, sim, django_capture_on_commit_callbacks):
    seen = []
    signals.charge_succeeded.connect(lambda sender, transaction, late, **kw: seen.append((transaction.id, late)), weak=False)
    txn = svc.charge(MSISDN, "12.50", sale_ref="S1")
    assert txn.status == Transaction.PENDING and txn.scope == "branch1" and txn.msisdn == "771234567"
    with django_capture_on_commit_callbacks(execute=True):
        txn = svc.refresh(txn)
    assert txn.status == Transaction.SUCCESS and txn.ecocash_reference.startswith("MP")
    assert [e.to_status for e in txn.events.all()] == ["success"]
    assert seen == [(txn.id, False)]


def test_request_id_makes_charge_idempotent(svc, sim):
    a = svc.charge(MSISDN, "5.00", request_id="req-1")
    b = svc.charge(MSISDN, "5.00", request_id="req-1")
    assert a.pk == b.pk and b.duplicate
    assert len(sim.transactions) == 1


def test_declined_charge_has_cashier_message(svc, sim):
    sim.script(MSISDN, pin="1111")
    txn = svc.refresh(svc.charge(MSISDN, "5.00"))
    assert txn.status == Transaction.FAILED and txn.decline == Decline.INSUFFICIENT_FUNDS.value
    assert "enough EcoCash balance" in txn.cashier_message


def test_timed_out_then_late_approval_flips_to_success(svc, sim, django_capture_on_commit_callbacks):
    sim.script(MSISDN, pin="0000", delay=10_000)
    txn = svc.charge(MSISDN, "7.00")
    Transaction.objects.filter(pk=txn.pk).update(created_at=timezone.now() - timezone.timedelta(seconds=300))
    txn.refresh_from_db()
    txn = svc.refresh(txn)
    assert txn.status == Transaction.TIMED_OUT
    sim.advance(10_001)
    late = []
    signals.charge_succeeded.connect(lambda sender, transaction, late_flag=None, **kw: late.append(kw.get("late")), weak=False)
    with django_capture_on_commit_callbacks(execute=True):
        txn = svc.refresh(txn)
    assert txn.status == Transaction.SUCCESS
    assert [e.to_status for e in txn.events.all()] == ["timed_out", "success"]
    assert True in late


def test_success_is_terminal(svc, sim):
    txn = svc.refresh(svc.charge(MSISDN, "3.00"))
    assert txn.status == Transaction.SUCCESS
    assert txn.transition(Transaction.FAILED, source="manual") is False
    assert txn.status == Transaction.SUCCESS


def test_lost_response_leaves_pending_for_review_and_sweep_resolves(svc, sim):
    sim.lose_next_response()
    txn = svc.charge(MSISDN, "9.00")
    assert txn.status == Transaction.PENDING and txn.needs_review
    stats = sweep()
    assert stats["success"] == 1
    assert len(sim.transactions) == 1


def test_validation_errors_do_not_create_rows(svc):
    with pytest.raises(ValidationError):
        svc.charge("123", "5.00")
    with pytest.raises(ValidationError):
        svc.charge(MSISDN, "5.001")
    assert Transaction.objects.count() == 0


def test_refund_flow_partial_reservation_and_over_refund(svc, sim):
    user = get_user_model().objects.create(username="mgr")
    paid = svc.refresh(svc.charge(MSISDN, "10.00"))
    r1 = svc.refund(paid, "4.00", reason="Wrong item", approved_by=user)
    assert r1.status == Transaction.SUCCESS and r1.approved_by == user and r1.original == paid
    paid.refresh_from_db()
    assert paid.refundable == Decimal("6.00")
    with pytest.raises(RefundNotAllowed):
        svc.refund(paid, "6.01")
    r2 = svc.refund(paid, "6.00")
    assert r2.status == Transaction.SUCCESS
    with pytest.raises(RefundNotAllowed):
        svc.refund(paid, "0.01")


def test_uncertain_refund_reserves_amount_until_resolved(svc, sim):
    paid = svc.refresh(svc.charge(MSISDN, "10.00"))
    sim.fail_next("read_timeout")
    pending = svc.refund(paid, "10.00")
    assert pending.status == Transaction.PENDING and pending.needs_review
    with pytest.raises(RefundNotAllowed):
        svc.refund(paid, "1.00")
    svc.resolve_manually(pending, success=False, note="Not on EcoCash statement")
    pending.refresh_from_db()
    assert pending.status == Transaction.FAILED and not pending.needs_review
    again = svc.refund(paid, "10.00")
    assert again.status == Transaction.SUCCESS


def test_refund_requires_confirmed_charge(svc, sim):
    sim.script(MSISDN, pin="2222")
    failed = svc.refresh(svc.charge(MSISDN, "2.00"))
    with pytest.raises(RefundNotAllowed):
        svc.refund(failed, "2.00")


def test_callback_is_untrusted_and_triggers_lookup(client, svc, sim, merchant):
    txn = svc.charge(MSISDN, "4.00")
    from django.test import RequestFactory

    from ecocash_pos.django import views
    request = RequestFactory().post(f"/{merchant.id}/callback/", data='{"clientCorrelator": "%s", "status": "FAILED"}' % txn.correlator, content_type="application/json")
    response = views.callback(request, merchant.id)
    assert response.status_code == 200
    txn.refresh_from_db()
    assert txn.status == Transaction.SUCCESS
    receipt = CallbackReceipt.objects.get()
    assert receipt.transaction_id == txn.id and receipt.verified is False


def test_reconciliation_against_sales(svc, sim):
    paid = svc.refresh(svc.charge(MSISDN, "10.00", sale_ref="S1"))
    svc.refresh(svc.charge("0781111111", "6.00", sale_ref="S2"))
    sales = [SaleLine("S1", Decimal("9.00"), "USD", txn_id=str(paid.id)), SaleLine("S3", Decimal("2.00"), "USD")]
    report = reconcile_run(date.today(), date.today(), sales=sales)
    codes = sorted(i.code for i in report.issues)
    assert codes == ["amount_mismatch", "paid_no_sale", "sale_no_charge"]
    assert report.summary["USD"].charged == Decimal("16.00")


def test_secrets_encrypted_at_rest_when_key_set(settings, merchant):
    from cryptography.fernet import Fernet
    from django.db import connection
    settings.ECOCASH_POS = {"SECRET_KEY": Fernet.generate_key().decode()}
    m = Merchant.objects.create(
        name="Enc", username="u", password="topsecret", merchant_code="1", merchant_pin="4321",
        merchant_number="1", merchant_name="Enc",
    )
    with connection.cursor() as cursor:
        cursor.execute("select password, merchant_pin from ecocash_pos_merchant where id = %s", [m.id.hex])
        stored = cursor.fetchone()
    assert stored[0].startswith("enc:") and "topsecret" not in stored[0] and stored[1].startswith("enc:")
    assert Merchant.objects.get(pk=m.pk).password == "topsecret"
    assert Merchant.objects.get(pk=merchant.pk).password == "pw"


def test_callback_rejects_non_object_json(client, merchant):
    from django.test import RequestFactory

    from ecocash_pos.django import views
    request = RequestFactory().post(f"/{merchant.id}/callback/", data='[1, 2]', content_type="application/json")
    response = views.callback(request, merchant.id)
    assert response.status_code == 400
    assert CallbackReceipt.objects.count() == 0


def test_callback_rejects_oversized_body(settings, merchant):
    from django.test import RequestFactory

    from ecocash_pos.django import views
    settings.ECOCASH_POS = {"CALLBACK_MAX_BODY_BYTES": 4}
    request = RequestFactory().post(f"/{merchant.id}/callback/", data='{"a":1}', content_type="application/json")
    response = views.callback(request, merchant.id)
    assert response.status_code == 413


def test_secret_field_can_enforce_encryption(settings):
    from django.core.exceptions import ImproperlyConfigured

    from ecocash_pos.django.fields import SecretField
    settings.ECOCASH_POS = {"REQUIRE_ENCRYPTION": True}
    with pytest.raises(ImproperlyConfigured):
        SecretField().get_prep_value("do-not-store-plain")


def test_manual_resolution_cannot_be_replayed(svc, sim):
    sim.lose_next_response()
    txn = svc.charge(MSISDN, "3.00")
    assert txn.needs_review
    svc.resolve_manually(txn, success=False, note="Checked statement")
    with pytest.raises(ValueError):
        svc.resolve_manually(txn, success=True, note="Replay")

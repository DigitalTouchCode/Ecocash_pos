# EcoCash POS

[![Tests](https://github.com/DigitalTouchCode/Ecocash_pos/actions/workflows/tests.yml/badge.svg?branch=main)](https://github.com/DigitalTouchCode/Ecocash_pos/actions/workflows/tests.yml)
[![PyPI](https://img.shields.io/pypi/v/ecocash-pos.svg)](https://pypi.org/project/ecocash-pos/)
[![Python](https://img.shields.io/pypi/pyversions/ecocash-pos.svg)](https://pypi.org/project/ecocash-pos/)
[![Django](https://img.shields.io/pypi/frameworkversions/django/ecocash-pos.svg)](https://pypi.org/project/ecocash-pos/)
[![Downloads](https://static.pepy.tech/badge/ecocash-pos/month)](https://pepy.tech/project/ecocash-pos)
[![Ruff](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/ruff/main/assets/badge/v2.json)](https://github.com/astral-sh/ruff)
[![MIT License](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)

A Python SDK and Django payment ledger for integrating EcoCash payments into point-of-sale and business systems. Use the SDK directly from Python, or install the Django integration to store merchants, charges, refunds, and transaction history in your application's database.

> **Independent project:** This package is not affiliated with or endorsed by EcoCash Holdings Zimbabwe. Confirm API endpoints, credentials, callback behavior, and payment/refund rules with your merchant integration documentation before going live.

## Features

- EcoCash charge and transaction lookup client.
- Decimal-based amount validation and normalized mobile numbers.
- Safe asynchronous payment handling: uncertain requests are looked up instead of charged again.
- Optional Django ledger for merchants, transactions, audit events, and callback receipts.
- Partial refunds with reserved amounts and over-refund protection.
- Reconciliation against your sales records.
- Offline simulator, pytest fixtures, and go-live evidence commands.
- Optional encryption for merchant passwords and PINs stored by the Django integration.

## Requirements and installation

Python 3.11 or newer is required. Django 4.2 or newer is required for the Django ledger.

```bash
# Core client
pip install ecocash-pos

# Django integration
pip install "ecocash-pos[django]"

# Django, credential encryption, and XLSX reports
pip install "ecocash-pos[django,crypto,xlsx]"

# Development and tests from a repository checkout
pip install -e ".[dev]"
```

## Integrate with a Django system

### 1. Install and configure the app

Add the package to your Django settings and configure encryption using a Fernet key from your deployment secret store:

```python
INSTALLED_APPS = [
    # Django and your other apps...
    "ecocash_pos.django",
]

ECOCASH_POS = {
    "SECRET_KEY": "<fernet-key-from-your-secret-store>",
    "REQUIRE_ENCRYPTION": True,
}
```

Generate a key once with:

```bash
python -c 'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())'
```

Keep the key safe, stable, and outside source control. Losing or changing it can make encrypted merchant credentials unreadable. Back up your database before encryption or key changes.

Run the migrations:

```bash
python manage.py migrate
```

For an existing installation with plaintext merchant credentials, configure the encryption key and run:

```bash
python manage.py ecocash_encrypt_secrets
```

### 2. Create a merchant

Create a merchant in Django admin (`/admin/`) or in application code. The values must come from EcoCash for the relevant sandbox or live account. Keep real credentials out of source code.

```python
from ecocash_pos.django.models import Merchant

merchant = Merchant.objects.create(
    name="Harare CBD",
    scope="harare-cbd",
    environment="sandbox",
    username="sandbox-username",
    password="sandbox-password",
    merchant_code="001535",
    merchant_pin="1234",
    merchant_number="788732685",
    terminal_id="UAT00003",
    merchant_name="Harare CBD Store",
    currency="USD",
)
```

Limit who can create or view merchant records. With `REQUIRE_ENCRYPTION=True`, configure the encryption key before saving credentials.

### 3. Charge a customer

Use `PaymentService` to create the payment and its ledger record. Use your sale ID for `sale_ref` and a stable unique `request_id` for this payment attempt.

```python
from ecocash_pos.django.models import Merchant, Transaction
from ecocash_pos.django.services import PaymentService

merchant = Merchant.objects.get(scope="harare-cbd", is_active=True)
service = PaymentService(merchant)

payment = service.charge(
    msisdn="0771234567",
    amount="12.50",
    currency="USD",
    sale_ref="SALE-1001",
    user=request.user,
    request_id="SALE-1001-ecocash-attempt-1",
    description="POS sale SALE-1001",
)

if payment.status == Transaction.PENDING:
    payment = service.refresh(payment)

if payment.status == Transaction.SUCCESS:
    print(payment.ecocash_reference)
else:
    print(payment.cashier_message)
```

If a request times out or has an uncertain result, do not issue a new charge. Keep the existing ledger row and recheck it with `service.refresh(payment)` or let the scheduled sweep check it. Reusing the same merchant and `request_id` returns the existing transaction. Call `PaymentService` outside database `atomic` blocks, including with `ATOMIC_REQUESTS`, so the ledger row is committed before the network call.

### 4. Access the ledger

The ledger is stored in your Django database. Inspect it in Django admin or query it with the package models:

```python
from ecocash_pos.django.models import Transaction

recent = Transaction.objects.filter(
    merchant=merchant,
).select_related("merchant", "original")[:100]

sale_payments = Transaction.objects.filter(
    merchant=merchant,
    sale_ref="SALE-1001",
).order_by("-created_at")

review_queue = Transaction.objects.filter(
    merchant=merchant,
    needs_review=True,
).order_by("created_at")

payment = Transaction.objects.get(pk=payment_id, merchant=merchant)
for event in payment.events.all():
    print(event.from_status, "->", event.to_status, event.source, event.at)
```

Status values are `pending`, `timed_out`, `success`, and `failed`. A timed-out charge may still become successful after a late approval. Success and failure are final. State transitions are recorded as `TransactionEvent` rows.

### 5. Refund a confirmed charge

Only a successful confirmed charge can be refunded. Refunds are separate transaction rows linked to the original payment.

```python
refund = service.refund(
    payment,
    amount="4.00",
    reason="Wrong item",
    approved_by=manager,
    user=request.user,
    request_id="SALE-1001-refund-1",
)
```

If a refund has an uncertain outcome, it remains pending and reserves its amount until reviewed. Check the EcoCash statement before resolving an uncertain refund.

### 6. Sweep pending payments

Schedule this command at least once per minute:

```bash
python manage.py ecocash_sweep
```

It checks pending charges and rechecks eligible timed-out charges for late approvals. Do not rely only on browser polling or callbacks to settle the ledger.

### 7. Optional callbacks

Include the package URL patterns in your project:

```python
from django.urls import include, path

urlpatterns = [
    path("ecocash/", include("ecocash_pos.django.urls")),
]
```

The callback path is `/<merchant-uuid>/callback/` under the prefix above. Confirm callback requirements with EcoCash. Apply request-size and rate limits in production.

### 8. Reconcile with your sales system

Configure `SALES_PROVIDER` with signature `(date_from, date_to, scope) -> list[SaleLine]`, then run:

```bash
python manage.py ecocash_reconcile --from 2026-12-01 --to 2026-12-02 --csv
```

## Core Python client without Django

```python
from decimal import Decimal
from ecocash_pos import ChargeRequest, EcoCashClient, MerchantConfig

config = MerchantConfig(
    username="YOUR_USERNAME",
    password="YOUR_PASSWORD",
    merchant_code="001535",
    merchant_pin="1234",
    merchant_number="788732685",
    terminal_id="UAT00003",
    merchant_name="YOUR STORE",
    environment="sandbox",
)

with EcoCashClient(config) as client:
    request = ChargeRequest("0771234567", Decimal("12.50"))
    result = client.charge(request)
    if result.uncertain:
        result = client.wait("0771234567", request.correlator)
    print(result.status, result.reference, result.cashier_message)
```

## Testing and go-live checks

The pytest plugin supplies `ecocash_config`, `ecocash_sim`, and `ecocash_client` fixtures for offline tests.

```bash
pytest
```

Run the simulated evidence kit:

```bash
python -m ecocash_pos golive --simulate --xlsx evidence.xlsx
```

For interactive Django sandbox checks:

```bash
python manage.py ecocash_golive <merchant-uuid> 0771234567 --xlsx evidence.xlsx
```

The live endpoint, amount format, refund transaction type, credentials, terminal IDs, and callback scheme must be confirmed with EcoCash before production.

## Continuous integration and releases

`tests.yml` runs on every push and pull request: Ruff, the test suite on Python 3.11 to 3.13 against Django 4.2, 5.2 and 6.0, and a build with `twine check` plus a smoke test of the built wheel.

`publish.yml` publishes to PyPI with trusted publishing when a GitHub release is published. The release tag must be `v` plus the package version, for example `v0.1.0`. Run the workflow manually with the `testpypi` target to rehearse a release.

## License

MIT. See [LICENSE](LICENSE). Release history is in [CHANGELOG.md](CHANGELOG.md).

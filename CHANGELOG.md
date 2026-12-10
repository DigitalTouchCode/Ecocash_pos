# Changelog

## Unreleased

- Rename the package to EcoGuy: install `ecoguy`, import `ecoguy`, configure with the `ECOGUY` settings dict and the `ecoguy` Django app label
- Add GitHub Actions for tests, linting, packaging checks and PyPI trusted publishing
- Read the package version from `ecoguy.__version__` and add project URLs and classifiers
- Fix the test suite failing when the package is installed, caused by registering the pytest plugin twice
- Chain exceptions explicitly in error paths

## 0.1.0

First release.

- Decimal money end to end, strict two decimal validation
- Charges are never resent after an ambiguous failure
- A pending charge is never marked successful (fixes cached SUCCESS on retry)
- Circuit breaker counts outages only, not declines
- Per client logging with secret redaction, no handlers installed
- Django ledger, refunds with reservation, reconciliation, sweep, callbacks
- Simulator, pytest plugin, go live evidence kit
- Serialize transaction state transitions with database row locks and atomically persist audit events.
- Serialize polling counters and make manual review resolution one-time and concurrency-safe.
- Add callback payload validation, request-size limits, and per-merchant/IP rate limiting.
- Add an opt-in strict credential-encryption mode (`REQUIRE_ENCRYPTION`), a management command to encrypt existing merchant credentials, and production configuration guidance.
- Add regression tests for malformed callbacks, oversized bodies, encryption enforcement, and manual-resolution replay.

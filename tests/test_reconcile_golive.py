from datetime import datetime, timedelta, timezone
from decimal import Decimal

from ecocash_pos import EcoCashClient, SimulatedEcoCash
from ecocash_pos.golive import GoLiveKit
from ecocash_pos.reconcile import LedgerRow, SaleLine, reconcile
from ecocash_pos.resilience import RetryPolicy

T0 = datetime(2026, 12, 2, 9, 0, tzinfo=timezone.utc)


def row(id, status="success", amount="10.00", kind="charge", at=0, ref="", orig="", sale="", msisdn="771234567", ccy="USD"):
    return LedgerRow(id, kind, status, Decimal(amount), ccy, ref or f"MP{id}", orig, sale, "", msisdn, T0 + timedelta(minutes=at))


def codes(report):
    return sorted(i.code for i in report.issues)


def test_clean_day():
    report = reconcile([row("a", sale="S1")], [SaleLine("S1", Decimal("10.00"), "USD", txn_id="a")])
    assert report.clean
    usd = report.summary["USD"]
    assert (usd.charged, usd.books, usd.difference) == (Decimal("10.00"), Decimal("10.00"), Decimal("0.00"))


def test_all_issue_kinds():
    ledger = [
        row("paid", at=0),
        row("mismatch", amount="10.00", at=30),
        row("pending", status="pending", at=10),
        row("d1", amount="3.00", at=90, msisdn="772222222"),
        row("d2", amount="3.00", at=92, msisdn="772222222"),
        row("orphan", kind="refund", amount="1.00", orig="MPmissing", at=120),
        row("pay", amount="5.00", at=150),
        row("r1", kind="refund", amount="3.00", orig="MPpay", at=151),
        row("r2", kind="refund", amount="3.00", orig="MPpay", at=152),
        row("failed", status="failed", at=180),
    ]
    sales = [
        SaleLine("S2", Decimal("9.00"), "USD", txn_id="mismatch"),
        SaleLine("S3", Decimal("4.00"), "USD"),
        SaleLine("S4", Decimal("4.00"), "USD", txn_id="failed"),
        SaleLine("S5", Decimal("3.00"), "USD", txn_id="d1"),
        SaleLine("S6", Decimal("3.00"), "USD", txn_id="d2"),
        SaleLine("S7", Decimal("5.00"), "USD", txn_id="pay"),
    ]
    report = reconcile(ledger, sales, now=T0 + timedelta(hours=1))
    assert set(codes(report)) == {"paid_no_sale", "amount_mismatch", "sale_no_charge", "unconfirmed_charge", "stuck_pending", "possible_double_charge", "orphan_refund", "over_refunded"}
    assert "Issue,Severity" in report.to_csv()


def test_golive_kit_passes_on_simulator_and_writes_evidence(tmp_path, ecocash_config):
    sim = SimulatedEcoCash()
    client = EcoCashClient(ecocash_config, transport=sim, retry=RetryPolicy(jitter=False), sleep=sim.advance, clock=lambda: sim.now)
    kit = GoLiveKit(client, "771234567", before_charge=lambda case: sim.script("771234567", pin=case.pin if case.pin != "N/A" else "0000"))
    report = kit.run()
    assert report.passed and [r.case.id for r in report.results] == ["TC001", "TC002", "TC003", "TC004", "TC005", "TC006"]
    report.to_csv(tmp_path / "evidence.csv")
    report.to_xlsx(tmp_path / "evidence.xlsx")
    assert (tmp_path / "evidence.xlsx").stat().st_size > 0
    assert "Test Case ID" in (tmp_path / "evidence.csv").read_text()

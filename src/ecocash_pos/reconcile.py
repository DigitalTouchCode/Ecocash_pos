import csv
import io
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Optional

TOLERANCE = Decimal("0.005")
ZERO = Decimal("0")


@dataclass
class LedgerRow:
    id: str
    kind: str
    status: str
    amount: Decimal
    currency: str
    reference: str = ""
    original_reference: str = ""
    sale_ref: str = ""
    scope: str = ""
    msisdn: str = ""
    at: Optional[datetime] = None


@dataclass
class SaleLine:
    sale_ref: str
    amount: Decimal
    currency: str
    txn_id: str = ""
    receipt: str = ""
    scope: str = ""
    at: Optional[datetime] = None


@dataclass
class Issue:
    code: str
    message: str
    severity: str = "review"
    ledger_id: str = ""
    sale_ref: str = ""
    amount: Optional[Decimal] = None
    currency: str = ""


@dataclass
class CurrencySummary:
    charged: Decimal = ZERO
    charged_count: int = 0
    refunded: Decimal = ZERO
    refunded_count: int = 0
    books: Decimal = ZERO
    pending: int = 0
    failed: int = 0
    timed_out: int = 0

    @property
    def net(self):
        return self.charged - self.refunded

    @property
    def difference(self):
        return self.charged - self.books


@dataclass
class Report:
    summary: dict = field(default_factory=dict)
    issues: list = field(default_factory=list)

    def by_code(self, code):
        return [i for i in self.issues if i.code == code]

    @property
    def clean(self):
        return not self.issues

    def to_csv(self):
        out = io.StringIO()
        writer = csv.writer(out)
        writer.writerow(["Issue", "Severity", "Currency", "Amount", "Transaction", "Sale", "Detail"])
        for i in self.issues:
            writer.writerow([i.code, i.severity, i.currency, i.amount if i.amount is not None else "", i.ledger_id, i.sale_ref, i.message])
        return out.getvalue()


CHARGE_KINDS = ("charge",)
REFUND_KINDS = ("refund", "reversal")


def reconcile(ledger, sales, *, now=None, pending_expiry=timedelta(minutes=5), double_charge_window=timedelta(minutes=10)):
    ledger = list(ledger)
    sales = list(sales)
    report = Report()
    summary = defaultdict(CurrencySummary)
    by_id = {r.id: r for r in ledger}
    linked = {s.txn_id for s in sales if s.txn_id}
    linked |= {r.id for r in ledger if r.sale_ref and any(s.sale_ref == r.sale_ref for s in sales)}

    for row in ledger:
        s = summary[row.currency]
        if row.kind in CHARGE_KINDS:
            if row.status == "success":
                s.charged += row.amount
                s.charged_count += 1
            elif row.status in ("pending", "failed", "timed_out"):
                setattr(s, row.status, getattr(s, row.status) + 1)
        elif row.kind in REFUND_KINDS and row.status == "success":
            s.refunded += row.amount
            s.refunded_count += 1

    for sale in sales:
        summary[sale.currency].books += sale.amount
        if not sale.txn_id:
            report.issues.append(Issue("sale_no_charge", "Sale has an EcoCash line but no charge behind it", "review", "", sale.sale_ref, sale.amount, sale.currency))
            continue
        row = by_id.get(sale.txn_id)
        if row is None or row.status != "success":
            report.issues.append(Issue("unconfirmed_charge", "The charge linked to this sale is not a confirmed payment", "review", sale.txn_id, sale.sale_ref, sale.amount, sale.currency))
        elif row.currency != sale.currency:
            report.issues.append(Issue("currency_mismatch", f"Charged in {row.currency}, sale recorded in {sale.currency}", "review", row.id, sale.sale_ref, sale.amount, sale.currency))
        elif abs(row.amount - sale.amount) > TOLERANCE:
            report.issues.append(Issue("amount_mismatch", f"EcoCash charged {row.amount}, sale recorded {sale.amount}", "review", row.id, sale.sale_ref, sale.amount, sale.currency))

    charges = [r for r in ledger if r.kind in CHARGE_KINDS]
    for row in charges:
        if row.status == "success" and row.id not in linked:
            report.issues.append(Issue("paid_no_sale", "EcoCash confirmed this payment but no sale carries it", "review", row.id, row.sale_ref, row.amount, row.currency))
        if row.status == "pending" and now and row.at and now - row.at > pending_expiry:
            report.issues.append(Issue("stuck_pending", "Still pending past the expiry window", "review", row.id, row.sale_ref, row.amount, row.currency))

    successful_refs = {r.reference: r for r in charges if r.status == "success" and r.reference}
    refunded = defaultdict(lambda: ZERO)
    for row in ledger:
        if row.kind in REFUND_KINDS and row.status == "success":
            original = successful_refs.get(row.original_reference)
            if original is None:
                report.issues.append(Issue("orphan_refund", "Refund has no confirmed original charge", "review", row.id, row.sale_ref, row.amount, row.currency))
            else:
                refunded[original.id] += row.amount
    for original_id, total in refunded.items():
        original = by_id[original_id]
        if total > original.amount:
            report.issues.append(Issue("over_refunded", f"Refunded {total} against a charge of {original.amount}", "critical", original.id, original.sale_ref, total, original.currency))

    ok = sorted((r for r in charges if r.status == "success" and r.at and r.msisdn), key=lambda r: r.at)
    for i, a in enumerate(ok):
        for b in ok[i + 1:]:
            if b.at - a.at > double_charge_window:
                break
            if (a.msisdn, a.amount, a.currency) == (b.msisdn, b.amount, b.currency):
                report.issues.append(Issue("possible_double_charge", f"Same customer and amount charged twice, see {a.id}", "warning", b.id, b.sale_ref, b.amount, b.currency))

    report.summary = dict(sorted(summary.items()))
    return report

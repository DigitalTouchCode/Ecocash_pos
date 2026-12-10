import csv
import uuid
from dataclasses import dataclass
from decimal import Decimal

from .models import ChargeRequest, RefundRequest
from .outcome import Decline, Status

HEADERS = ["Test Case ID", "API Tested", "Test PIN Used", "Merchant Reference", "Expected Result", "Actual Result", "Status", "Comments"]


@dataclass(frozen=True)
class Case:
    id: str
    api: str
    pin: str
    expected: str


CASES = (
    Case("TC001", "Charge", "0000", "Transaction Successful"),
    Case("TC002", "Charge", "1111", "Insufficient Balance"),
    Case("TC003", "Charge", "2222", "Transaction Failed - Invalid PIN"),
    Case("TC004", "Charge", "9999", "Transaction Limit Exceeded"),
    Case("TC005", "Lookup", "N/A", "Transaction status returned"),
    Case("TC006", "Refund", "N/A", "Refund processed successfully"),
)

_EXPECTED_DECLINE = {"1111": Decline.INSUFFICIENT_FUNDS, "2222": Decline.WRONG_PIN, "9999": Decline.LIMIT_EXCEEDED}


@dataclass
class CaseResult:
    case: Case
    merchant_reference: str
    actual: str
    passed: bool
    comment: str = ""

    def row(self):
        return [self.case.id, self.case.api, self.case.pin, self.merchant_reference, self.case.expected, self.actual, "Pass" if self.passed else "Fail", self.comment]


@dataclass
class GoLiveReport:
    results: list

    @property
    def passed(self):
        return all(r.passed for r in self.results)

    def rows(self):
        return [HEADERS] + [r.row() for r in self.results]

    def to_csv(self, path):
        with open(path, "w", newline="") as handle:
            csv.writer(handle).writerows(self.rows())

    def to_xlsx(self, path):
        from openpyxl import Workbook
        from openpyxl.styles import Font

        wb = Workbook()
        ws = wb.active
        ws.title = "Test Script"
        for row in self.rows():
            ws.append(row)
        for cell in ws[1]:
            cell.font = Font(bold=True)
        for column in ws.columns:
            ws.column_dimensions[column[0].column_letter].width = max(len(str(c.value or "")) for c in column) + 2
        wb.save(path)


class GoLiveKit:
    def __init__(self, client, msisdn, *, amount=Decimal("1.00"), currency="USD", before_charge=None, wait_timeout=120.0):
        self.client = client
        self.msisdn = msisdn
        self.amount = amount
        self.currency = currency
        self.before_charge = before_charge or (lambda case: None)
        self.wait_timeout = wait_timeout

    def run(self):
        results = []
        success_result = None
        for case in CASES[:4]:
            self.before_charge(case)
            ref = f"{case.id}{uuid.uuid4().hex[:6].upper()}"
            req = ChargeRequest(self.msisdn, self.amount, description=ref, currency=self.currency, reference_code=ref)
            first = self.client.charge(req)
            final = first if first.is_final else self.client.wait(self.msisdn, req.correlator, timeout=self.wait_timeout)
            results.append(self._judge_charge(case, ref, final))
            if case.pin == "0000" and final.status is Status.SUCCESS:
                success_result = final
        results.append(self._lookup_case(CASES[4], success_result))
        results.append(self._refund_case(CASES[5], success_result))
        return GoLiveReport(results)

    def _judge_charge(self, case, ref, final):
        if case.pin == "0000":
            passed = final.status is Status.SUCCESS
        else:
            passed = final.status is Status.FAILED and final.decline is _EXPECTED_DECLINE[case.pin]
        actual = final.message or final.status.value
        return CaseResult(case, ref, actual, passed, "" if passed else f"status={final.status.value} decline={final.decline}")

    def _lookup_case(self, case, success):
        if success is None:
            return CaseResult(case, "", "No successful charge to look up", False, "TC001 must pass first")
        again = self.client.lookup(self.msisdn, success.correlator)
        return CaseResult(case, success.raw.get("referenceCode", ""), "Transaction status returned" if again.is_final else again.status.value, again.is_final)

    def _refund_case(self, case, success):
        if success is None:
            return CaseResult(case, "", "No successful charge to refund", False, "TC001 must pass first")
        ref = f"{case.id}{uuid.uuid4().hex[:6].upper()}"
        result = self.client.refund(
            RefundRequest(success.reference, self.msisdn, success.amount or self.amount, description="Go live refund", currency=self.currency, reference_code=ref)
        )
        passed = result.status is Status.SUCCESS
        return CaseResult(case, ref, result.message or result.status.value, passed, "" if passed else f"status={result.status.value}")

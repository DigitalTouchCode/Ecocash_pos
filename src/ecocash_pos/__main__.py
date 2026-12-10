import argparse
import os
import sys

from .client import EcoCashClient
from .config import MerchantConfig
from .golive import GoLiveKit
from .resilience import RetryPolicy
from .simulator import SimulatedEcoCash


def _golive(args):
    if args.simulate:
        sim = SimulatedEcoCash()
        config = MerchantConfig("sim", "sim", "001535", "1234", "788732685", "UAT00003", "UAT STORE 3")
        client = EcoCashClient(config, transport=sim, retry=RetryPolicy(jitter=False), sleep=sim.advance, clock=lambda: sim.now)
        kit = GoLiveKit(client, args.msisdn, before_charge=lambda case: sim.script(args.msisdn, pin=case.pin if case.pin != "N/A" else "0000"))
    else:
        env = os.environ
        config = MerchantConfig(
            env["ECOCASH_USERNAME"], env["ECOCASH_PASSWORD"], env["ECOCASH_MERCHANT_CODE"], env["ECOCASH_MERCHANT_PIN"],
            env["ECOCASH_MERCHANT_NUMBER"], env["ECOCASH_TERMINAL_ID"], env["ECOCASH_MERCHANT_NAME"],
            super_merchant_name=env.get("ECOCASH_SUPER_MERCHANT_NAME", "ECOCASH"),
        )
        client = EcoCashClient(config)

        def prompt(case):
            if case.api == "Charge":
                input(f"{case.id}: charge will be sent. Enter PIN {case.pin} on the phone when prompted, then press Enter to send: ")

        kit = GoLiveKit(client, args.msisdn, before_charge=prompt)
    report = kit.run()
    for row in report.rows():
        print(" | ".join(str(c) for c in row))
    if args.csv:
        report.to_csv(args.csv)
    if args.xlsx:
        report.to_xlsx(args.xlsx)
    return 0 if report.passed else 1


def main(argv=None):
    parser = argparse.ArgumentParser(prog="ecocash_pos")
    sub = parser.add_subparsers(dest="command", required=True)
    golive = sub.add_parser("golive", help="run TC001 to TC006 and write the evidence")
    golive.add_argument("--msisdn", default="771234567")
    golive.add_argument("--simulate", action="store_true")
    golive.add_argument("--csv")
    golive.add_argument("--xlsx")
    args = parser.parse_args(argv)
    return _golive(args)


if __name__ == "__main__":
    sys.exit(main())

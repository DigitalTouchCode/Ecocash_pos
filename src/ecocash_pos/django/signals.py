from django.dispatch import Signal

charge_succeeded = Signal()
charge_failed = Signal()
refund_completed = Signal()
refund_failed = Signal()

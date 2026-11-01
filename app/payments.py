"""Payment gateway.

The app talks to payments only through the PaymentGateway interface.
Today the only implementation is FakeGateway: no real money moves.
To take real payments you would add e.g. a RazorpayGateway class with
the same two methods; nothing else in the app has to change.

Never collect card numbers in this app. Real gateways handle card data
on their own pages so that you don't have to be PCI-DSS certified.
"""

import logging
import uuid
from dataclasses import dataclass
from typing import Protocol

from app.config import get_settings

log = logging.getLogger(__name__)

METHODS = {"upi": "UPI", "card": "Card", "netbanking": "Netbanking"}

# Demo outcomes the customer can choose on the fake checkout page.
TEST_OUTCOMES = {
    "success": "Payment succeeds",
    "declined": "Bank declines the payment",
    "insufficient_funds": "Insufficient funds",
}


@dataclass
class PaymentResult:
    ok: bool
    reference: str
    error: str = ""


class PaymentGateway(Protocol):
    name: str

    def charge(self, amount_paise: int, method: str, idempotency_key: str, test_outcome: str) -> PaymentResult: ...
    def refund(self, reference: str, amount_paise: int) -> PaymentResult: ...


class FakeGateway:
    name = "fake"

    def __init__(self) -> None:
        # Remembers results per idempotency key, like a real gateway does,
        # so retrying the same request never charges twice.
        self._charges: dict[str, PaymentResult] = {}

    def charge(self, amount_paise: int, method: str, idempotency_key: str, test_outcome: str) -> PaymentResult:
        if idempotency_key in self._charges:
            return self._charges[idempotency_key]
        if method not in METHODS:
            result = PaymentResult(False, "", "Unsupported payment method.")
        elif test_outcome == "declined":
            result = PaymentResult(False, f"fake_{uuid.uuid4().hex[:16]}", "Your bank declined the payment.")
        elif test_outcome == "insufficient_funds":
            result = PaymentResult(False, f"fake_{uuid.uuid4().hex[:16]}", "Insufficient funds in your account.")
        else:
            result = PaymentResult(True, f"fake_{uuid.uuid4().hex[:16]}")
        self._charges[idempotency_key] = result
        log.info(
            "fake payment",
            extra={"fields": {"amount_paise": amount_paise, "method": method, "ok": result.ok}},
        )
        return result

    def refund(self, reference: str, amount_paise: int) -> PaymentResult:
        log.info("fake refund", extra={"fields": {"reference": reference, "amount_paise": amount_paise}})
        return PaymentResult(True, f"fake_rf_{uuid.uuid4().hex[:16]}")


_gateway: PaymentGateway | None = None


def get_gateway() -> PaymentGateway:
    global _gateway
    if _gateway is None:
        backend = get_settings().payment_backend
        if backend == "fake":
            _gateway = FakeGateway()
        else:
            raise RuntimeError(f"payment backend '{backend}' is not implemented yet")
    return _gateway


def calculate_charges(subtotal_paise: int) -> tuple[int, int, int]:
    """Return (convenience fee, GST on fee, total) for a ticket subtotal."""
    settings = get_settings()
    fee = round(subtotal_paise * settings.convenience_fee_percent / 100)
    tax = round(fee * settings.gst_percent / 100)
    return fee, tax, subtotal_paise + fee + tax

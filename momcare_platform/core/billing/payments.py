"""The payment-gateway interface (Phase 23, design A1/X12): **declared, not
implemented**.

No gateway is connected (none was available to build against, and taking
card or wallet payments needs a merchant account, PCI scope and a provider
contract the owner has not chosen). Payment is recorded by hand with
``services.mark_paid`` (a bank transfer's reference, a cheque number). A real
provider -- a local wallet or card acquirer -- would implement this protocol and
be selected by configuration, like the video and routing providers; until then
``provider()`` returns the honest default, which can take no payment.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class PaymentIntent:
    provider: str
    reference: str
    redirect_url: str


class PaymentProvider(Protocol):
    name: str
    takes_payments: bool

    def start_payment(self, invoice) -> PaymentIntent:
        """Ask the gateway to collect an issued invoice's subtotal."""
        ...


class NoPaymentProvider:
    """The default: no gateway. Says so instead of pretending to collect."""

    name = "none"
    takes_payments = False

    def start_payment(self, invoice) -> PaymentIntent:
        raise NotImplementedError("No payment gateway is connected; mark the invoice paid by hand.")


def provider() -> PaymentProvider:
    return NoPaymentProvider()

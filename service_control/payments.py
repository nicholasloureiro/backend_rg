"""Lançamentos de pagamento (payment_details) de uma OS.

Ponto único para montar um lançamento e recalcular o sinal a partir do livro,
para que as regras de data e forma de pagamento mudem em um lugar só.
"""

import uuid
from decimal import Decimal

from django.utils import timezone


def build_payment_entry(amount, forma_pagamento, tipo, data=None, motivo=None):
    """Build a payment_details entry with a stable UUID id and normalized timestamp.

    `data` accepts date, datetime, or ISO-format string; None defaults to now.
    Date-only inputs are anchored at 12:00 UTC so the day is unambiguous in any timezone.
    """
    if data is None:
        ts = timezone.now().isoformat()
    elif isinstance(data, str):
        ts = data
    elif hasattr(data, "isoformat"):
        if hasattr(data, "hour"):
            ts = data.isoformat()
        else:
            ts = f"{data.isoformat()}T12:00:00+00:00"
    else:
        ts = str(data)
    entry = {
        "id": str(uuid.uuid4()),
        "amount": float(amount),
        "forma_pagamento": forma_pagamento,
        "tipo": tipo,
        "data": ts,
    }
    if motivo:
        entry["motivo"] = motivo
    return entry


def recompute_advance_payment(payment_details):
    """Return the net advance_payment from payment_details, treating estorno as negative."""
    if not isinstance(payment_details, list):
        return Decimal("0")
    total = Decimal("0")
    for entry in payment_details:
        if not isinstance(entry, dict):
            continue
        amt = Decimal(str(entry.get("amount", 0) or 0))
        if entry.get("tipo") == "estorno":
            total -= abs(amt)
        else:
            total += amt
    return total

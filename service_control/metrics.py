"""Indicadores calculados sobre as OS (relatórios e dashboard)."""

from decimal import Decimal

from .models import RefusalReason, ServiceOrder
from .payments import to_amount
from .phases import AUTO_REFUSAL_JUSTIFICATION, CANCELLED

AUTO_REFUSAL_LABEL = "NÃO RETIROU (AUTOMÁTICO)"
NO_REASON_LABEL = "SEM MOTIVO"


def _cancellation_refund(payment_details):
    """Soma dos estornos lançados pelo próprio cancelamento (marcados no livro)."""
    total = Decimal("0")
    for entry in payment_details or []:
        if (
            isinstance(entry, dict)
            and entry.get("tipo") == "estorno"
            and entry.get("cancelamento")
        ):
            total += abs(to_amount(entry.get("amount")) or Decimal("0"))
    return total


def _in_range(orders, field, start, end):
    if start:
        orders = orders.filter(**{f"{field}__gte": start})
    if end:
        orders = orders.filter(**{f"{field}__lte": end})
    return orders


def reason_breakdown(start, end, kind):
    """Contagem por motivo no período, maior primeiro.

    RECUSA: OS RECUSADA pela data_recusa; sem motivo vira "NÃO RETIROU
    (AUTOMÁTICO)" quando foi a recusa automática, senão "SEM MOTIVO".
    CANCELAMENTO: OS CANCELADA pela data_cancelamento, com o valor retido
    (total_value depois do cancelamento) e o estorno do cancelamento.
    """
    is_cancel = kind == RefusalReason.KIND_CANCELAMENTO
    phase, date_field = (CANCELLED, "data_cancelamento") if is_cancel else ("RECUSADA", "data_recusa")
    orders = _in_range(
        ServiceOrder.objects.filter(is_virtual=False, service_order_phase__name=phase),
        date_field,
        start,
        end,
    ).values(
        "justification_reason_id",
        "justification_reason__name",
        "justification_refusal",
        "total_value",
        "payment_details",
    )

    buckets = {}
    for row in orders:
        reason_id = row["justification_reason_id"]
        if reason_id is not None:
            label = row["justification_reason__name"]
        elif (row["justification_refusal"] or "").strip() == AUTO_REFUSAL_JUSTIFICATION:
            label = AUTO_REFUSAL_LABEL
        else:
            label = NO_REASON_LABEL
        bucket = buckets.setdefault(
            (reason_id, label),
            {"reason_id": reason_id, "reason": label, "count": 0,
             "valor_retido": Decimal("0"), "valor_estornado": Decimal("0")},
        )
        bucket["count"] += 1
        if is_cancel:
            bucket["valor_retido"] += Decimal(str(row["total_value"] or 0))
            bucket["valor_estornado"] += _cancellation_refund(row["payment_details"])

    result = []
    for bucket in sorted(buckets.values(), key=lambda b: (-b["count"], b["reason"])):
        if is_cancel:
            bucket["valor_retido"] = float(bucket["valor_retido"])
            bucket["valor_estornado"] = float(bucket["valor_estornado"])
        else:
            del bucket["valor_retido"], bucket["valor_estornado"]
        result.append(bucket)
    return result

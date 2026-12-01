"""Vouchers (crédito do cliente na loja).

Contrato, cláusulas 3 e 7: o dinheiro de um cancelamento e o crédito por problema
causado pela loja viram crédito válido por 12 meses.

O saldo só muda aqui, sempre com a linha do voucher travada (select_for_update):
dois caixas usando o mesmo voucher ao mesmo tempo não podem gastar o saldo duas
vezes. Quem chama abre a transação.
"""

import calendar
import secrets
from datetime import date
from decimal import Decimal, InvalidOperation

from django.db.models import Sum

from .models import Voucher, VoucherUsage

VOUCHER_VALIDITY_MONTHS = 12
CODE_PREFIX = "VC"
# Sem 0/O e 1/I: o código é lido em voz alta e digitado no caixa.
CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
CODE_LENGTH = 8
EXPIRED = "EXPIRADO"
CENTS = Decimal("0.01")


def _column_max(field):
    return Decimal(10) ** (field.max_digits - field.decimal_places) - CENTS


# Maior valor que cabe na coluna (DecimalField 10,2): acima disso o Postgres
# recusa com DataError, que viraria 500 em vez de 400.
MAX_VOUCHER_AMOUNT = _column_max(Voucher._meta.get_field("amount"))


def parse_money(raw):
    """Decimal em centavos ou None quando ilegível, infinito, NaN ou grande demais.

    Recusa antes do quantize: Decimal("1e400").quantize estoura InvalidOperation.
    """
    if isinstance(raw, bool) or not isinstance(raw, (int, float, str, Decimal)):
        return None
    try:
        amount = Decimal(str(raw).strip())
    except (InvalidOperation, ValueError):
        return None
    if not amount.is_finite() or abs(amount) > MAX_VOUCHER_AMOUNT:
        return None
    return amount.quantize(CENTS)


def clean_text(raw):
    """Texto sem espaços nas pontas; None (sem valor) vira ""; não texto → ValueError."""
    if raw is None:
        return ""
    if not isinstance(raw, str):
        raise ValueError(raw)
    return raw.strip()


class VoucherError(Exception):
    """Uso de voucher recusado; a mensagem vai para o usuário."""

    def __init__(self, message, status_code=400):
        super().__init__(message)
        self.message = message
        self.status_code = status_code


def add_months(day, months):
    """`day` + `months`, caindo no último dia do mês quando ele não existe (31/01 + 1 = 28/02)."""
    month_index = day.month - 1 + months
    year = day.year + month_index // 12
    month = month_index % 12 + 1
    last_day = calendar.monthrange(year, month)[1]
    return date(year, month, min(day.day, last_day))


def default_expiry(issued_on):
    return add_months(issued_on, VOUCHER_VALIDITY_MONTHS)


def generate_code():
    for _attempt in range(20):
        code = CODE_PREFIX + "".join(secrets.choice(CODE_ALPHABET) for _ in range(CODE_LENGTH))
        if not Voucher.objects.filter(code=code).exists():
            return code
    raise VoucherError("Não foi possível gerar um código de voucher; tente de novo.", 500)


def is_expired(voucher, today):
    return bool(voucher.expires_at and voucher.expires_at < today)


def display_status(voucher, today):
    """Status para a tela: ATIVO vencido aparece como EXPIRADO."""
    if voucher.status == Voucher.STATUS_ATIVO and is_expired(voucher, today):
        return EXPIRED
    return voucher.status


def _money(value):
    return float(Decimal(str(value or 0)).quantize(Decimal("0.01")))


def voucher_payload(voucher, today, include_usages=True):
    usages = list(voucher.usages.all()) if include_usages else None
    used = (
        sum((usage.amount for usage in usages), Decimal("0"))
        if usages is not None
        else voucher.usages.aggregate(total=Sum("amount"))["total"] or Decimal("0")
    )
    payload = {
        "id": voucher.id,
        "code": voucher.code,
        "client": (
            {"id": voucher.client_id, "name": voucher.client.name} if voucher.client else None
        ),
        "client_name": voucher.client_name,
        "origin": voucher.origin,
        "origin_order_id": voucher.origin_order_id,
        "amount": _money(voucher.amount),
        "used": _money(used),
        "balance": _money(voucher.balance),
        "status": display_status(voucher, today),
        "is_expired": is_expired(voucher, today),
        "expires_at": voucher.expires_at,
        "notes": voucher.notes,
        "date_created": voucher.date_created,
    }
    if usages is not None:
        payload["usages"] = [
            {
                "order_id": usage.service_order_id,
                "amount": _money(usage.amount),
                "date": usage.date_created,
                "payment_entry_id": usage.payment_entry_id,
            }
            for usage in sorted(usages, key=lambda usage: (usage.date_created, usage.id))
        ]
    return payload


def issue_voucher(
    *,
    amount,
    origin,
    today,
    client=None,
    client_name="",
    origin_order=None,
    notes="",
    expires_at=None,
    user=None,
):
    amount = Decimal(str(amount)).quantize(Decimal("0.01"))
    return Voucher.objects.create(
        code=generate_code(),
        client=client,
        client_name=client_name or (client.name if client else ""),
        origin_order=origin_order,
        origin=origin,
        amount=amount,
        balance=amount,
        notes=notes or "",
        expires_at=expires_at or default_expiry(today),
        created_by=user,
    )


def issue_cancellation_voucher(order, amount, user, today):
    """Crédito da cláusula 3 para o cliente da OS cancelada; devolve o payload."""
    voucher = issue_voucher(
        amount=amount,
        origin=Voucher.ORIGIN_CANCELAMENTO,
        today=today,
        client=order.renter,
        client_name=order.renter.name if order.renter else (order.client_name or ""),
        origin_order=order,
        notes=f"Cancelamento da OS #{order.id}",
        user=user,
    )
    return voucher_payload(voucher, today)


def redeem(voucher_id, order, amount, entry_id, user, today):
    """Desconta `amount` do voucher e registra o uso no lançamento `entry_id`."""
    voucher = Voucher.objects.select_for_update().filter(id=voucher_id).first()
    if voucher is None:
        raise VoucherError("Voucher não encontrado.")
    if voucher.status == Voucher.STATUS_CANCELADO:
        raise VoucherError(f"Voucher {voucher.code} está cancelado.")
    if is_expired(voucher, today):
        raise VoucherError(
            f"Voucher {voucher.code} venceu em {voucher.expires_at:%d/%m/%Y} e não pode ser usado."
        )
    if voucher.client_id is not None and voucher.client_id != order.renter_id:
        raise VoucherError(f"Voucher {voucher.code} pertence a outro cliente.")
    amount = Decimal(str(amount)).quantize(Decimal("0.01"))
    if voucher.status == Voucher.STATUS_UTILIZADO or amount > voucher.balance:
        raise VoucherError(
            f"Saldo insuficiente no voucher {voucher.code}: disponível R$ {voucher.balance}, "
            f"pedido R$ {amount}."
        )
    voucher.balance -= amount
    if voucher.balance == 0:
        voucher.status = Voucher.STATUS_UTILIZADO
    voucher.update(user)
    VoucherUsage.objects.create(
        voucher=voucher,
        service_order=order,
        amount=amount,
        payment_entry_id=str(entry_id),
        created_by=user,
    )
    return voucher


def restore_entry(entry, user):
    """Lançamento de voucher apagado: devolve ao voucher o que aquele uso tirou.

    Sem registro de uso não houve desconto no saldo, então nada volta.
    """
    voucher = Voucher.objects.select_for_update().filter(id=entry.get("voucher_id")).first()
    if voucher is None:
        return None
    usages = VoucherUsage.objects.filter(voucher=voucher, payment_entry_id=str(entry.get("id")))
    returned = usages.aggregate(total=Sum("amount"))["total"]
    if not returned:
        return voucher
    usages.delete()
    voucher.balance += returned
    if voucher.status == Voucher.STATUS_UTILIZADO and voucher.balance > 0:
        voucher.status = Voucher.STATUS_ATIVO
    voucher.update(user)
    return voucher


def _live_cancellation_vouchers(order):
    return Voucher.objects.filter(
        origin_order=order, origin=Voucher.ORIGIN_CANCELAMENTO
    ).exclude(status=Voucher.STATUS_CANCELADO)


def _used_voucher_message(vouchers):
    used = [voucher.code for voucher in vouchers if voucher.usages.exists()]
    if not used:
        return None
    return (
        "O voucher gerado no cancelamento já foi usado "
        f"({', '.join(used)}). Desfaça os pagamentos com esse voucher antes de "
        "tirar a OS de CANCELADA."
    )


def cancellation_undo_block(order):
    """Por que a OS não pode sair de CANCELADA agora; None se pode. Só lê."""
    return _used_voucher_message(list(_live_cancellation_vouchers(order)))


def void_cancellation_vouchers(order):
    """Anula o crédito gerado no cancelamento da OS, se ainda não foi usado.

    Devolve a mensagem de erro quando algum já foi usado (a OS não pode sair de
    CANCELADA sem estornar esse uso à mão), senão None.
    """
    vouchers = list(_live_cancellation_vouchers(order).select_for_update())
    blocked = _used_voucher_message(vouchers)
    if blocked:
        return blocked
    for voucher in vouchers:
        voucher.status = Voucher.STATUS_CANCELADO
        voucher.balance = Decimal("0")
        voucher.save(update_fields=["status", "balance"])
    return None

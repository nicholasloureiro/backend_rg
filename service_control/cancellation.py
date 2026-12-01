"""Cancelamento de OS já vendida (fase CANCELADA) e a volta dele.

RECUSADA é o cliente que não fechou; CANCELADA é a venda desfeita depois de
fechada. No cancelamento total_value passa a ser o dinheiro que a loja segurou
(pago − estorno): é isso que segue contando como venda. O valor da venda fica em
total_value_original para relatório e para desfazer o cancelamento.

Contrato, cláusula 3: o dinheiro não volta em espécie, vira crédito por 12 meses;
cancelando a menos de 30 dias da retirada, a loja retém multa (50% do total no
contrato novo, 30% no anterior: o percentual é da versão do contrato da OS) e só
o resto vira crédito. Estorno em dinheiro continua possível, mas só por
administrador.
"""

from decimal import Decimal

from django.db import transaction
from django.shortcuts import get_object_or_404
from django.utils import timezone

from .models import ContractTemplate, RefusalReason, ServiceOrder, ServiceOrderPhase
from .order_update import requester_is_admin
from .payments import (
    PaymentLedgerError,
    append_methods,
    build_payment_entry,
    has_ledger,
    is_readable_payment_date,
    legacy_paid_entry,
    net_paid,
    normalize_payment_method,
    recompute_advance_payment,
)
from .phases import AWAITING_RETURN, CANCELLABLE_IF_PAID_PHASES, CANCELLABLE_PHASES, CANCELLED
from .vouchers import clean_text, default_expiry, parse_money, void_cancellation_vouchers

FINE_PERCENT = 50
FINE_WINDOW_DAYS = 30
CENTS = Decimal("0.01")

PAYMENT_DATE_ERROR = "Data do estorno inválida. Use AAAA-MM-DD ou data e hora ISO."

# O cancelamento fecha a conta da OS: o voucher saiu do valor pago naquele momento.
# Dinheiro novo ou desfeito depois disso não entra no voucher e deixa total,
# multa e crédito descasados; o caminho é desfazer o cancelamento, que devolve
# os totais e anula o voucher, e lançar de novo.
CANCELLED_MONEY_ERROR = (
    "OS cancelada: use o voucher gerado no cancelamento ou desfaça o cancelamento "
    "antes de lançar valores."
)
CANCELLED_LEDGER_EDIT_ERROR = (
    "OS cancelada: o valor pago já foi acertado no cancelamento. Desfaça o "
    "cancelamento antes de excluir ou alterar o valor deste lançamento."
)


# Depois da retirada o aluguel aconteceu: a conta da cláusula 3 (multa sobre o
# total, resto em crédito) é de quem desiste antes de usar. Na aba Atrasadas o
# atendente cancelava e gerava voucher de 50% de um aluguel já usado, e a roupa
# que não voltou saía da lista de atrasadas.
PICKED_UP_ADMIN_ONLY_ERROR = (
    "OS já retirada pelo cliente: só um administrador pode cancelar. Depois da retirada não há "
    "crédito automático da cláusula 3; o administrador informa o voucher, se houver."
)


def is_picked_up(order):
    """O cliente já levou a roupa: data de retirada gravada ou aguardando devolução."""
    phase = order.service_order_phase.name if order.service_order_phase else None
    return order.data_retirado is not None or phase == AWAITING_RETURN


def _check_pickup(order, user):
    if is_picked_up(order) and not requester_is_admin(user):
        raise CancellationError(PICKED_UP_ADMIN_ONLY_ERROR, status_code=403)


class CancellationError(Exception):
    """Cancelamento recusado; a mensagem vai para o usuário."""

    def __init__(self, message, status_code=400):
        super().__init__(message)
        self.message = message
        self.status_code = status_code


def is_cancelled(order):
    phase = order.service_order_phase
    return phase is not None and phase.name == CANCELLED


def cancelled_ledger_edit_error(order, details_before, details_after, restores_voucher):
    """Mensagem quando mexer no livro de uma OS cancelada mudaria dinheiro; None se pode.

    Vale também para administrador: apagar um lançamento de voucher aqui devolveria
    o saldo ao voucher antigo com o voucher do cancelamento (que já contou esse
    valor como pago) ainda vivo, e o cliente ficaria com o crédito duas vezes.
    """
    if not is_cancelled(order):
        return None
    if restores_voucher:
        return CANCELLED_LEDGER_EDIT_ERROR
    if recompute_advance_payment(details_before) != recompute_advance_payment(details_after):
        return CANCELLED_LEDGER_EDIT_ERROR
    return None


def _money(value):
    return float(Decimal(value).quantize(CENTS))


def _parse_amount(raw, field_label):
    """Decimal >= 0 a partir do que veio no payload; None quando ausente."""
    if raw is None or raw == "":
        return None
    amount = parse_money(raw)
    if amount is None:
        raise CancellationError(f"{field_label} inválido.")
    if amount < 0:
        raise CancellationError(f"{field_label} não pode ser negativo.")
    return amount


def _parse_text(raw, field_label):
    try:
        return clean_text(raw)
    except ValueError:
        raise CancellationError(f"{field_label} deve ser texto.") from None


def _parse_bool(raw, default):
    if raw is None:
        return default
    if isinstance(raw, str):
        value = raw.strip().lower()
        # Campo vazio é campo não preenchido: vale o padrão, não "não".
        if not value:
            return default
        return value not in ("false", "0", "nao", "não")
    return bool(raw)


def cancel_preview(order, today, user=None):
    """Sugestão da cláusula 3 para a tela de cancelamento; não grava nada.

    OS que o cancel/ recusaria (já cancelada, fase errada, sem pagamento, já
    retirada para quem não é administrador) levanta CancellationError: uma
    sugestão de multa para ela só confunde a tela.
    """
    paid = net_paid(order)
    _check_phase(order, paid)
    _check_pickup(order, user)
    terms = clause3_terms(order, paid, today)
    return {
        "ja_retirada": terms["picked_up"],
        "valor_pago": _money(terms["paid"]),
        "total_value": _money(terms["total"]),
        "retirada_date": order.retirada_date,
        "dias_ate_retirada": terms["days"],
        "multa_percentual": terms["percent"],
        "multa_sugerida": _money(terms["fine"]),
        "voucher_sugerido": _money(terms["voucher"]),
        "voucher_expira_em": default_expiry(today),
        "contrato_versao": terms["contract_version"],
    }


def order_contract(order):
    """Versão do contrato que vale para a OS: a dela, ou a vigente se não tem."""
    if order.contract_template_id is not None:
        return order.contract_template
    return ContractTemplate.objects.filter(is_current=True).first()


def clause3_terms(order, paid, today):
    """Multa e voucher da cláusula 3 para a OS como está antes do cancelamento.

    Única conta usada pela prévia e pelo cancel/: se cada um calculasse a sua, a
    tela mostraria um voucher e o servidor gravaria outro.
    """
    paid = max(paid, Decimal("0"))
    total = Decimal(str(order.total_value or 0))
    days = (order.retirada_date - today).days if order.retirada_date else None
    contract = order_contract(order)
    contract_percent = (
        contract.multa_cancelamento_percentual if contract is not None else FINE_PERCENT
    )
    # O prazo de 30 dias é o mesmo nas duas versões do contrato; muda o percentual.
    percent = contract_percent if days is not None and days < FINE_WINDOW_DAYS else 0
    fine = min((total * percent / 100).quantize(CENTS), paid)
    picked_up = is_picked_up(order)
    if picked_up:
        # Aluguel já usado: nada vira crédito por padrão, a loja retém o que
        # recebeu. Voucher só se o administrador informar o valor.
        fine = paid
    return {
        "picked_up": picked_up,
        "paid": paid,
        "total": total,
        "days": days,
        "percent": percent,
        "fine": fine,
        "voucher": max(paid - fine, Decimal("0")),
        "contract_version": contract.version if contract is not None else None,
    }


CREDIT_RULE_ERROR = (
    "Apenas administradores podem alterar o valor do voucher ou dispensá-lo no "
    "cancelamento. Sem administrador, vale o crédito da cláusula 3 do contrato."
)


def _same_cents(a, b):
    return Decimal(a).quantize(CENTS) == Decimal(b).quantize(CENTS)


def _check_phase(order, paid):
    phase = order.service_order_phase.name if order.service_order_phase else None
    if phase in CANCELLABLE_PHASES:
        return
    if phase in CANCELLABLE_IF_PAID_PHASES and paid > 0:
        return
    if phase == CANCELLED:
        raise CancellationError("OS já está cancelada.")
    if phase in CANCELLABLE_IF_PAID_PHASES:
        raise CancellationError(
            "OS sem pagamento registrado não é cancelada: use a recusa."
        )
    raise CancellationError(
        f"OS não pode ser cancelada na fase atual ({phase or 'sem fase'})."
    )


def _cancellation_reason(reason_id):
    if reason_id in (None, ""):
        raise CancellationError("Motivo do cancelamento é obrigatório.")
    try:
        reason_pk = int(reason_id)
    except (TypeError, ValueError):
        raise CancellationError("Motivo do cancelamento inválido.") from None
    reason = RefusalReason.objects.filter(
        id=reason_pk, kind=RefusalReason.KIND_CANCELAMENTO, is_active=True
    ).first()
    if reason is None:
        raise CancellationError("Motivo do cancelamento inválido.")
    return reason


def _parse_estorno(raw, user, paid):
    """(valor, forma, data, motivo) do estorno; valor 0 quando não há estorno."""
    if raw in (None, ""):
        return Decimal("0"), None, None, None
    if not isinstance(raw, dict):
        raise CancellationError("Estorno deve ser um objeto com valor e forma de pagamento.")
    amount = _parse_amount(raw.get("amount"), "Valor do estorno") or Decimal("0")
    if amount == 0:
        return amount, None, None, None
    if not requester_is_admin(user):
        raise CancellationError(
            "Apenas administradores podem lançar estorno no cancelamento.", status_code=403
        )
    raw_method = raw.get("forma_pagamento")
    if raw_method is not None and not isinstance(raw_method, str):
        raise CancellationError("Forma de pagamento do estorno inválida.")
    method = normalize_payment_method(raw_method)
    if not method:
        raise CancellationError("Informe a forma de pagamento do estorno.")
    if method == "voucher":
        raise CancellationError("Estorno não pode ser lançado em voucher.")
    data = raw.get("data")
    if data not in (None, "") and not is_readable_payment_date(data):
        raise CancellationError(PAYMENT_DATE_ERROR)
    if amount > paid:
        raise CancellationError(
            f"Valor do estorno (R$ {amount}) maior que o valor pago (R$ {paid})."
        )
    motivo = _parse_text(raw.get("motivo"), "Motivo do estorno") or "Cancelamento da OS"
    return amount, method, data, motivo


def cancel_order(order_id, data, user, today=None, issue_voucher=None):
    """Cancela a OS e devolve o resumo do cancelamento.

    `issue_voucher(order, amount, user, today)` cria o crédito do cliente; a
    regra do valor fica aqui, a criação do voucher fica com quem o conhece.
    """
    today = today or timezone.localdate()
    with transaction.atomic():
        # of=("self",): a fase é FK anulável (LEFT OUTER JOIN) e o Postgres recusa
        # FOR UPDATE no lado anulável do join. Trava só a OS; a fase é só lida.
        order = get_object_or_404(
            ServiceOrder.objects.select_for_update(of=("self",)).select_related(
                "service_order_phase"
            ),
            id=order_id,
        )
        paid = net_paid(order)
        _check_phase(order, paid)
        _check_pickup(order, user)
        reason = _cancellation_reason(data.get("reason_id"))
        justification = _parse_text(data.get("justification"), "Justificativa") or None
        paid_for_refund = max(paid, Decimal("0"))
        estorno, method, estorno_date, motivo = _parse_estorno(
            data.get("estorno"), user, paid_for_refund
        )
        available = paid_for_refund - estorno

        # Antes de mexer na OS: a sugestão é a mesma que a prévia mostrou.
        terms = clause3_terms(order, paid, today)
        # O estorno sai do crédito, não da multa (a tela do administrador faz igual).
        suggested_voucher = max(terms["voucher"] - estorno, Decimal("0"))

        generate_voucher = _parse_bool(data.get("generate_voucher"), True)
        voucher_amount = _parse_amount(data.get("voucher_amount"), "Valor do voucher")
        if not requester_is_admin(user):
            # Cláusula 3: o atendente não negocia o crédito; reenviar exatamente a
            # sugestão da prévia é o que a tela dele faz, então isso passa.
            changes_amount = voucher_amount is not None and not _same_cents(
                voucher_amount, suggested_voucher
            )
            if changes_amount or not generate_voucher:
                raise CancellationError(CREDIT_RULE_ERROR, status_code=403)
        if voucher_amount is not None and voucher_amount > available:
            raise CancellationError(
                f"Valor do voucher (R$ {voucher_amount}) maior que o valor retido "
                f"(R$ {available})."
            )
        if not generate_voucher:
            voucher_amount = Decimal("0")
        elif voucher_amount is None:
            voucher_amount = suggested_voucher

        estorno_entry = None
        if estorno > 0:
            details = list(order.payment_details or [])
            if not has_ledger(order) and (order.advance_payment or 0) > 0:
                details = [legacy_paid_entry(order)]
            try:
                estorno_entry = build_payment_entry(
                    estorno, method, "estorno", data=estorno_date, motivo=motivo
                )
            except PaymentLedgerError as error:
                raise CancellationError(str(error)) from None
            # Marca o estorno do cancelamento: o resumo de motivos soma só estes.
            estorno_entry["cancelamento"] = True
            details.append(estorno_entry)
            order.payment_details = details
            order.payment_method = append_methods(order.payment_method, [estorno_entry])

        retained = paid - estorno
        order.advance_payment = (
            recompute_advance_payment(order.payment_details) if has_ledger(order) else retained
        )
        if order.total_value_original is None:
            order.total_value_original = order.total_value
        order.total_value = max(retained, Decimal("0"))
        order.multa_cancelamento = max(available - voucher_amount, Decimal("0"))
        order.data_cancelamento = today
        order.justification_reason = reason
        order.justification_refusal = justification
        order.service_order_phase, _ = ServiceOrderPhase.objects.get_or_create(name=CANCELLED)
        order.esta_atrasada = False
        order.date_canceled = timezone.now()
        order.canceled_by = user
        order.save()

        voucher = None
        if voucher_amount > 0 and issue_voucher is not None:
            voucher = issue_voucher(order, voucher_amount, user, today)

    return {
        "success": True,
        "phase": CANCELLED,
        "valor_pago": _money(paid),
        "valor_estornado": _money(estorno),
        "valor_retido": _money(retained),
        "multa_retida": _money(order.multa_cancelamento),
        "estorno_entry": estorno_entry,
        "voucher": voucher,
        "data_cancelamento": order.data_cancelamento,
        "total_value": _money(order.total_value),
        "total_value_original": _money(order.total_value_original or 0),
    }


def undo_cancellation(order):
    """Tira a OS de CANCELADA: volta o total da venda e limpa o cancelamento.

    O estorno lançado fica no livro: aquele dinheiro saiu do caixa de verdade. O
    voucher gerado no cancelamento é anulado; se já foi usado, CancellationError
    (o cliente gastou um crédito que deixaria de existir). Não grava a OS; quem
    chama decide a nova fase e salva, dentro da mesma transação.
    """
    blocked = void_cancellation_vouchers(order)
    if blocked:
        raise CancellationError(blocked)
    if order.total_value_original is not None:
        order.total_value = order.total_value_original
    order.total_value_original = None
    order.data_cancelamento = None
    order.multa_cancelamento = None
    order.justification_reason = None
    order.justification_refusal = None
    order.date_canceled = None
    order.canceled_by = None

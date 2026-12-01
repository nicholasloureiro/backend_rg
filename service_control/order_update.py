"""Regras do PUT service-orders/<id>/update/ que valem para o estrito e o rascunho.

A gravação estrita devolve o erro ao usuário; o rascunho nunca falha e converte o
mesmo erro em aviso. Por isso cada regra levanta OrderUpdateError com um `code`
estável, e quem chama decide se é 4xx ou warning.
"""

import copy
from decimal import Decimal

from accounts.models import Person

from .models import ContractTemplate, Event, ServiceOrder
from .payments import (
    MAX_PARCELAS,
    PaymentLedgerError,
    canonical_methods_string,
    is_readable_payment_date,
    payment_methods_string,
    recompute_advance_payment,
    reconcile_form_sinal,
    to_amount,
)
from .phases import CANCELLED

ADMIN_TYPE = "ADMINISTRADOR"
PARTNERSHIP_TYPES = tuple(
    key for key, _ in ServiceOrder._meta.get_field("partnership_type").choices
)
DEFAULT_PARTNERSHIP_TYPE = "PARCERIA"


class OrderUpdateError(Exception):
    def __init__(self, message, code, status_code=400):
        super().__init__(message)
        self.message = message
        self.code = code
        self.status_code = status_code

    def as_warning(self):
        return {"code": self.code, "message": self.message}


CANCELLED_TOTAL_ERROR = (
    "OS cancelada: o valor total é o valor retido no cancelamento e não pode ser "
    "alterado na edição. Para mudar o valor da venda, desfaça o cancelamento."
)


CANCELLED_PAYMENT_ERROR = (
    "OS cancelada: o valor pago já foi acertado no cancelamento. Desfaça o "
    "cancelamento antes de alterar o sinal ou os pagamentos da OS."
)


def _is_cancelled(order):
    phase = order.service_order_phase
    return phase is not None and phase.name == CANCELLED


def _frozen_money(order):
    """O que não pode mudar no livro de uma OS cancelada: valor e dia de cada lançamento.

    O voucher do cancelamento saiu do valor pago naquele momento; mudar valor ou
    dia de um lançamento (ou criar/apagar um) descasaria caixa, multa e crédito.
    Trocar só a forma de um lançamento não mexe em dinheiro e segue permitido,
    como no PATCH do lançamento.
    """
    entries = tuple(
        (str(entry.get("id")), entry.get("tipo"), to_amount(entry.get("amount")), entry.get("data"))
        for entry in (order.payment_details or [])
        if isinstance(entry, dict)
    )
    return entries, to_amount(order.advance_payment or 0)


def _changes_cancelled_total(order, new_total):
    """Na CANCELADA total_value = dinheiro retido (pago − estorno), e o crédito
    emitido sai dessa conta. O formulário de edição manda o valor da venda;
    aceitá-lo contaria a venda inteira como vendida com o voucher ainda vivo.
    """
    phase = order.service_order_phase
    if phase is None or phase.name != CANCELLED:
        return False
    current = Decimal(str(order.total_value or 0)).quantize(Decimal("0.01"))
    return Decimal(str(new_total)).quantize(Decimal("0.01")) != current


def requester_is_admin(user):
    person = getattr(user, "person", None)
    person_type = getattr(person, "person_type", None)
    return bool(person_type and person_type.type == ADMIN_TYPE)


def _as_bool(raw):
    """None continua None; o rascunho chega cru, então "false"/"0" valem falso."""
    if raw is None or isinstance(raw, bool):
        return raw
    if isinstance(raw, str):
        return raw.strip().lower() in ("true", "1", "sim", "on")
    return bool(raw)


def apply_partnership(order, os_data, user):
    """Aplica is_partnership / partnership_type / partnership_authorized_by_id.

    Só administrador muda a parceria. O formulário de qualquer um reenvia
    is_partnership=false e partnership_type="" a cada gravação; vindo de quem não
    é admin isso não é intenção de desfazer, então é ignorado. Só a tentativa de
    marcar uma OS que ainda não é parceria é recusada.
    """
    keys = ("is_partnership", "partnership_type", "partnership_authorized_by_id")
    if not any(key in os_data for key in keys):
        return

    wants = _as_bool(os_data.get("is_partnership"))
    if not requester_is_admin(user):
        if wants and not order.is_partnership:
            raise OrderUpdateError(
                "Apenas administradores podem marcar a OS como parceria.",
                code="parceria_requer_admin",
                status_code=403,
            )
        return

    target = order.is_partnership if wants is None else wants
    if not target:
        order.is_partnership = False
        order.partnership_type = None
        order.partnership_authorized_by = None
        return

    raw_type = os_data.get("partnership_type")
    if raw_type in (None, "") or not str(raw_type).strip():
        partnership_type = order.partnership_type or DEFAULT_PARTNERSHIP_TYPE
    else:
        partnership_type = str(raw_type).strip().upper()
        if partnership_type not in PARTNERSHIP_TYPES:
            raise OrderUpdateError(
                "Tipo de parceria inválido. Use PARCERIA ou LINK.",
                code="parceria_tipo_invalido",
            )

    authorizer = order.partnership_authorized_by
    authorizer_id = os_data.get("partnership_authorized_by_id")
    if authorizer_id not in (None, ""):
        try:
            authorizer = Person.objects.get(
                id=int(authorizer_id), person_type__type=ADMIN_TYPE
            )
        except (Person.DoesNotExist, TypeError, ValueError):
            raise OrderUpdateError(
                "O autorizador da parceria deve ser um administrador.",
                code="parceria_autorizador_invalido",
            ) from None
    if authorizer is None:
        # Quem marca a parceria responde por ela quando ninguém é indicado.
        authorizer = getattr(user, "person", None)

    order.is_partnership = True
    order.partnership_type = partnership_type
    order.partnership_authorized_by = authorizer


def apply_event(order, os_data):
    """event_id: ausente mantém, null desvincula, id vincula (inexistente é erro)."""
    if "event_id" not in os_data:
        return
    event_id = os_data["event_id"]
    if event_id in (None, ""):
        order.event = None
        return
    try:
        order.event = Event.objects.get(id=int(event_id))
    except (Event.DoesNotExist, TypeError, ValueError):
        raise OrderUpdateError(
            f"Evento {event_id} não encontrado.", code="evento_invalido"
        ) from None


def apply_contract_template(order, os_data, user):
    """contract_template_id: só administrador move a OS para outra versão do contrato.

    O formulário pode reenviar a versão que a OS já tem; isso não é troca e vale
    para qualquer funcionário. null/ausente mantém.
    """
    raw = os_data.get("contract_template_id")
    if raw in (None, ""):
        return
    if order.contract_template_id is not None and str(raw) == str(order.contract_template_id):
        return
    if order.contract_template_id is None:
        # O detalhe mostra a vigente como fallback; ecoar esse id de volta não é troca.
        # Fica sem efeito: o estrito atribui a vigente sozinho e o rascunho não grava.
        current = ContractTemplate.objects.filter(is_current=True).first()
        if current is not None and str(raw) == str(current.id):
            return
    if not requester_is_admin(user):
        raise OrderUpdateError(
            "Apenas administradores podem trocar a versão do contrato da OS.",
            code="contrato_requer_admin",
            status_code=403,
        )
    try:
        order.contract_template = ContractTemplate.objects.get(id=int(raw))
    except (ContractTemplate.DoesNotExist, TypeError, ValueError):
        raise OrderUpdateError(
            "Versão de contrato não encontrada.", code="contrato_invalido"
        ) from None


def assign_current_contract(order):
    """Na primeira gravação estrita a OS guarda a versão vigente do contrato."""
    if order.contract_template_id is None:
        order.contract_template = ContractTemplate.objects.filter(is_current=True).first()


def check_total_allowed(order):
    """Valor zero só em parceria; negativo nunca."""
    if order.total_value is None:
        return
    total = Decimal(str(order.total_value))
    if total < 0:
        raise OrderUpdateError(
            "O valor total não pode ser negativo.", code="valor_total_invalido"
        )
    if total == 0 and not order.is_partnership:
        raise OrderUpdateError(
            "Valor total zero só é permitido em OS de parceria.",
            code="valor_zero_sem_parceria",
        )


def _ledger_has_entries(order):
    return any(isinstance(entry, dict) for entry in (order.payment_details or []))


def sync_paid_from_ledger(order, legacy_sinal_total=None, fallback_method=None):
    """Valor pago e formas vêm do livro; sinal.total só vale para OS sem livro.

    O formulário manda sinal.total = soma do que está na tela, que não conta
    restante/parcial já lançados; usá-lo rebaixaria o valor pago.
    """
    if _ledger_has_entries(order):
        order.advance_payment = recompute_advance_payment(order.payment_details)
        order.payment_method = (
            payment_methods_string(order.payment_details)
            or canonical_methods_string(order.payment_method)
        )
        return
    if legacy_sinal_total is not None:
        order.advance_payment = Decimal(str(legacy_sinal_total))
    if fallback_method:
        order.payment_method = (
            canonical_methods_string(fallback_method) or order.payment_method
        )


def apply_payment_strict(order, pagamento):
    """pagamento já validado pelo serializer. Erros de regra viram OrderUpdateError."""
    frozen = _frozen_money(order) if _is_cancelled(order) else None
    if pagamento.get("total") is not None:
        if _changes_cancelled_total(order, pagamento["total"]):
            raise OrderUpdateError(CANCELLED_TOTAL_ERROR, code="total_os_cancelada")
        order.total_value = pagamento["total"]

    legacy_sinal_total = None
    sinal = pagamento.get("sinal")
    if isinstance(sinal, dict):
        if sinal.get("pagamentos"):
            try:
                order.payment_details = reconcile_form_sinal(
                    order.payment_details,
                    sinal["pagamentos"],
                    advance_payment=order.advance_payment,
                    payment_method=order.payment_method,
                    legacy_date=order.order_date,
                )
            except PaymentLedgerError as error:
                if frozen is not None:
                    # Na cancelada o motivo que vale é o cancelamento, não o livro.
                    raise OrderUpdateError(
                        CANCELLED_PAYMENT_ERROR, code="pagamento_os_cancelada"
                    ) from error
                raise OrderUpdateError(str(error), code="pagamento_recusado") from error
        legacy_sinal_total = sinal.get("total")
    elif isinstance(sinal, (int, float, Decimal)):
        legacy_sinal_total = sinal

    sync_paid_from_ledger(
        order, legacy_sinal_total, fallback_method=pagamento.get("forma_pagamento")
    )
    if frozen is not None and _frozen_money(order) != frozen:
        raise OrderUpdateError(CANCELLED_PAYMENT_ERROR, code="pagamento_os_cancelada")


def _clean_draft_parcelas(raw):
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return None
    return value if 1 <= value <= MAX_PARCELAS else None


def _clean_draft_sinal_items(items):
    """Rascunho aceita lixo: data ou parcelas ilegíveis viram "não informado"."""
    cleaned = []
    for item in items:
        if not isinstance(item, dict):
            continue
        data = item.get("data")
        cleaned.append(
            {
                "id": item.get("id"),
                "amount": item.get("amount"),
                "forma_pagamento": item.get("forma_pagamento"),
                "data": data if is_readable_payment_date(data) else None,
                "parcelas": _clean_draft_parcelas(item.get("parcelas")),
            }
        )
    return cleaned


def apply_payment_draft(order, pagamento):
    """Mesmas regras do estrito sobre dados crus; devolve avisos em vez de falhar."""
    warnings = []
    refused = OrderUpdateError(
        "Parte do pagamento não foi salva: confira valores e formas antes de finalizar.",
        code="pagamento_recusado",
    ).as_warning()

    def refuse(message=None):
        # Um aviso por código: o primeiro motivo basta para o atendente conferir.
        if any(w["code"] == refused["code"] for w in warnings):
            return
        warnings.append({**refused, "message": message} if message else refused)

    if not isinstance(pagamento, dict):
        return warnings

    frozen = _frozen_money(order) if _is_cancelled(order) else None
    frozen_fields = (
        copy.deepcopy(order.payment_details),
        order.advance_payment,
        order.payment_method,
    )

    raw_total = pagamento.get("total")
    if raw_total not in (None, ""):
        total = to_amount(raw_total)
        if total is None or total < 0:
            refuse()
        elif _changes_cancelled_total(order, total):
            cancelled_total = OrderUpdateError(
                CANCELLED_TOTAL_ERROR, code="total_os_cancelada"
            ).as_warning()
            if cancelled_total not in warnings:
                warnings.append(cancelled_total)
        else:
            order.total_value = total

    legacy_sinal_total = None
    cancelled_refusal = False
    sinal = pagamento.get("sinal")
    if isinstance(sinal, dict):
        items = sinal.get("pagamentos")
        if isinstance(items, list) and items:
            try:
                order.payment_details = reconcile_form_sinal(
                    order.payment_details,
                    _clean_draft_sinal_items(items),
                    advance_payment=order.advance_payment,
                    payment_method=order.payment_method,
                    legacy_date=order.order_date,
                )
            except PaymentLedgerError as error:
                if frozen is None:
                    refuse(str(error))
                else:
                    # Na cancelada o motivo que vale é o cancelamento (aviso no fim).
                    cancelled_refusal = True
        raw_sinal_total = sinal.get("total")
        if raw_sinal_total not in (None, ""):
            legacy_sinal_total = to_amount(raw_sinal_total)
            if legacy_sinal_total is None:
                refuse()

    sync_paid_from_ledger(order, legacy_sinal_total)
    if frozen is not None and (cancelled_refusal or _frozen_money(order) != frozen):
        # Rascunho não falha: o dinheiro volta ao que era e o aviso explica por quê.
        order.payment_details, order.advance_payment, order.payment_method = frozen_fields
        warnings.append(
            OrderUpdateError(CANCELLED_PAYMENT_ERROR, code="pagamento_os_cancelada").as_warning()
        )
    return warnings

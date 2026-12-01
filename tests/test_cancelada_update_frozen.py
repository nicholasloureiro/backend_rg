"""
Funcionalidade: a edição da OS não mexe no dinheiro de uma OS cancelada

  No cancelamento o valor pago virou multa e crédito (voucher). Mudar o sinal
  pela tela de edição apagava ou inventava dinheiro no caixa com o voucher ainda
  vivo — a queixa "cancelamento apaga vendas e caixa" voltando pelo formulário.

  Cenário: administrador muda o valor do sinal de uma OS cancelada
    Dado uma OS CANCELADA com sinal de R$ 200 em pix
    Quando o administrador grava a OS com o sinal em R$ 100
    Então o backend responde 400 mandando desfazer o cancelamento
    E o livro, o valor pago e o restante continuam iguais

  Cenário: rascunho com um sinal novo numa OS cancelada
    Dado uma OS CANCELADA
    Quando alguém salva o rascunho com mais um sinal de R$ 500
    Então o rascunho é salvo com o aviso "pagamento_os_cancelada"
    E o livro e o valor pago não mudam

  Cenário: correção de campos sem dinheiro continua possível
    Dado uma OS CANCELADA
    Quando o administrador grava observações reenviando o mesmo sinal
    Então a OS é atualizada e o livro não muda
"""
from datetime import date
from decimal import Decimal

import pytest

from service_control.models import RefusalReason, ServiceOrder, ServiceOrderPhase

FROZEN_ERROR = (
    "OS cancelada: o valor pago já foi acertado no cancelamento. Desfaça o "
    "cancelamento antes de alterar o sinal ou os pagamentos da OS."
)


def _phase(name):
    phase, _ = ServiceOrderPhase.objects.get_or_create(name=name)
    return phase


@pytest.fixture
def cancel_reason(db):
    return RefusalReason.objects.create(name="DESISTÊNCIA", kind="CANCELAMENTO")


def _cancelled(admin_client, client_person, employee, reason, with_ledger=True):
    details = (
        [
            {
                "id": "e1",
                "amount": 200.0,
                "forma_pagamento": "pix",
                "tipo": "sinal",
                "data": "2026-11-10T10:00:00-03:00",
            }
        ]
        if with_ledger
        else None
    )
    order = ServiceOrder.objects.create(
        renter=client_person,
        employee=employee,
        attendant=employee,
        order_date=date(2026, 11, 10),
        service_order_phase=_phase("AGUARDANDO_RETIRADA"),
        total_value=Decimal("400"),
        advance_payment=Decimal("200"),
        payment_details=details,
        payment_method="pix",
        service_type="Aluguel",
    )
    response = admin_client.post(
        f"/api/v1/service-orders/{order.id}/cancel/", {"reason_id": reason.id}, format="json"
    )
    assert response.status_code == 200, response.json()
    order.refresh_from_db()
    return order


def _money(order):
    order.refresh_from_db()
    return (
        order.service_order_phase.name,
        order.advance_payment,
        order.remaining_payment,
        order.total_value,
        order.payment_details,
    )


def _put(client, order, pagamento, draft=False, **os_extra):
    url = f"/api/v1/service-orders/{order.id}/update/" + ("?draft=true" if draft else "")
    return client.put(
        url, {"ordem_servico": {"pagamento": pagamento, **os_extra}}, format="json"
    )


@pytest.mark.django_db
class TestStrictUpdateOnCancelled:
    def test_lower_sinal_by_id_is_400(
        self, admin_client, attendant_user, client_person, cancel_reason
    ):
        order = _cancelled(admin_client, client_person, attendant_user, cancel_reason)
        before = _money(order)
        response = _put(
            admin_client,
            order,
            {"sinal": {"total": 100, "pagamentos": [
                {"id": "e1", "amount": 100, "forma_pagamento": "pix"}
            ]}},
        )
        assert response.status_code == 400
        assert response.json()["error"] == FROZEN_ERROR
        assert _money(order) == before

    def test_replacing_sinal_without_id_is_400(
        self, admin_client, attendant_user, client_person, cancel_reason
    ):
        order = _cancelled(admin_client, client_person, attendant_user, cancel_reason)
        before = _money(order)
        response = _put(
            admin_client,
            order,
            {"sinal": {"total": 10, "pagamentos": [{"amount": 10, "forma_pagamento": "pix"}]}},
        )
        assert response.status_code == 400
        assert response.json()["error"] == FROZEN_ERROR
        assert _money(order) == before

    def test_extra_sinal_is_400(
        self, admin_client, attendant_user, client_person, cancel_reason
    ):
        order = _cancelled(admin_client, client_person, attendant_user, cancel_reason)
        before = _money(order)
        response = _put(
            admin_client,
            order,
            {"sinal": {"total": 700, "pagamentos": [
                {"id": "e1", "amount": 200, "forma_pagamento": "pix"},
                {"amount": 500, "forma_pagamento": "dinheiro"},
            ]}},
        )
        assert response.status_code == 400
        assert _money(order) == before

    def test_legacy_without_ledger_sinal_total_change_is_400(
        self, admin_client, attendant_user, client_person, cancel_reason
    ):
        order = _cancelled(
            admin_client, client_person, attendant_user, cancel_reason, with_ledger=False
        )
        before = _money(order)
        response = _put(admin_client, order, {"sinal": {"total": 50, "pagamentos": []}})
        assert response.status_code == 400
        assert response.json()["error"] == FROZEN_ERROR
        assert _money(order) == before

    def test_echoing_the_sinal_and_editing_notes_is_allowed(
        self, admin_client, attendant_user, client_person, cancel_reason
    ):
        order = _cancelled(admin_client, client_person, attendant_user, cancel_reason)
        before = _money(order)
        response = _put(
            admin_client,
            order,
            {"sinal": {"total": 200, "pagamentos": [
                {"id": "e1", "amount": 200, "forma_pagamento": "pix"}
            ]}},
            observacoes="cliente ligou",
        )
        assert response.status_code == 200, response.json()
        assert _money(order) == before
        assert order.observations == "cliente ligou"

    def test_summary_echo_without_id_is_allowed(
        self, admin_client, attendant_user, client_person, cancel_reason
    ):
        """O formulário antigo reenvia o resumo (valor pago + forma) sem id."""
        order = _cancelled(admin_client, client_person, attendant_user, cancel_reason)
        before = _money(order)
        response = _put(
            admin_client,
            order,
            {"sinal": {"total": 200, "pagamentos": [{"amount": 200, "forma_pagamento": "pix"}]}},
        )
        assert response.status_code == 200, response.json()
        assert _money(order) == before


@pytest.mark.django_db
class TestDraftUpdateOnCancelled:
    def test_extra_sinal_is_ignored_with_warning(
        self, admin_client, attendant_user, client_person, cancel_reason
    ):
        order = _cancelled(admin_client, client_person, attendant_user, cancel_reason)
        before = _money(order)
        response = _put(
            admin_client,
            order,
            {"total": 200, "sinal": {"total": 700, "pagamentos": [
                {"id": "e1", "amount": 200, "forma_pagamento": "pix"},
                {"amount": 500, "forma_pagamento": "dinheiro"},
            ]}},
            draft=True,
        )
        assert response.status_code == 200, response.json()
        codes = [w["code"] for w in response.json()["warnings"]]
        assert "pagamento_os_cancelada" in codes
        assert _money(order) == before

    def test_legacy_sinal_total_is_ignored_with_warning(
        self, admin_client, attendant_user, client_person, cancel_reason
    ):
        order = _cancelled(
            admin_client, client_person, attendant_user, cancel_reason, with_ledger=False
        )
        before = _money(order)
        response = _put(admin_client, order, {"sinal": {"total": 900}}, draft=True)
        assert response.status_code == 200, response.json()
        codes = [w["code"] for w in response.json()["warnings"]]
        assert "pagamento_os_cancelada" in codes
        assert _money(order) == before

    def test_ambiguous_extra_row_reports_the_cancellation_rule(
        self, admin_client, attendant_user, client_person, cancel_reason
    ):
        """Com estorno no livro, a linha sem id já era recusada; o aviso certo é o da OS cancelada."""
        order = _cancelled(admin_client, client_person, attendant_user, cancel_reason)
        order.payment_details = order.payment_details + [{
            "id": "est", "amount": 20.0, "forma_pagamento": "pix", "tipo": "estorno",
            "data": "2026-11-12T10:00:00-03:00",
        }]
        order.advance_payment = Decimal("180")
        order.save()
        before = _money(order)
        draft = _put(
            admin_client, order,
            {"sinal": {"pagamentos": [{"amount": 500, "forma_pagamento": "dinheiro"}]}},
            draft=True,
        )
        assert [w["code"] for w in draft.json()["warnings"]] == ["pagamento_os_cancelada"]
        strict = _put(
            admin_client, order,
            {"sinal": {"pagamentos": [{"amount": 500, "forma_pagamento": "dinheiro"}]}},
        )
        assert strict.status_code == 400
        assert strict.json()["error"] == FROZEN_ERROR
        assert _money(order) == before

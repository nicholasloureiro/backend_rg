"""
Funcionalidade: valor ilegível não derruba a tela com erro 500

  Cenário: PATCH de lançamento com valor NaN ou Infinity
    Então o backend responde 400 "Valor inválido." e o lançamento não muda

  Cenário: OS antiga com valor ilegível no livro ("abc")
    Quando alguém abre o detalhe, a prévia do cancelamento ou recusa a OS
    Então não há erro 500: o valor ilegível conta como zero
"""
from datetime import date
from decimal import Decimal

import pytest

from service_control.models import RefusalReason, ServiceOrder, ServiceOrderPhase
from service_control.payments import recompute_advance_payment


def _phase(name):
    return ServiceOrderPhase.objects.get_or_create(name=name)[0]


def _order(client_person, employee, phase, details):
    return ServiceOrder.objects.create(
        renter=client_person, employee=employee, attendant=employee,
        order_date=date(2026, 11, 20), service_order_phase=_phase(phase),
        total_value=Decimal("300"), advance_payment=Decimal("0"),
        payment_details=details, payment_method="pix", service_type="Aluguel",
    )


@pytest.mark.django_db
class TestPatchNonFiniteAmount:
    @pytest.mark.parametrize("bad", ["NaN", "Infinity", "-Infinity", "sNaN"])
    def test_is_400_and_entry_unchanged(self, admin_client, admin_user, client_person, bad):
        entry = {"id": "e1", "amount": 100.0, "forma_pagamento": "pix", "tipo": "sinal",
                 "data": "2026-11-20T10:00:00-03:00"}
        order = _order(client_person, admin_user, "EM_PRODUCAO", [dict(entry)])
        response = admin_client.patch(
            f"/api/v1/service-orders/{order.id}/payments/e1/", {"amount": bad}, format="json"
        )
        assert response.status_code == 400
        assert response.json()["error"] == "Valor inválido."
        order.refresh_from_db()
        assert order.payment_details == [entry]


def test_recompute_treats_unreadable_amount_as_zero():
    details = [
        {"amount": "abc", "tipo": "sinal"},
        {"amount": "NaN", "tipo": "sinal"},
        {"amount": 50, "tipo": "sinal"},
        {"amount": "10", "tipo": "estorno"},
    ]
    assert recompute_advance_payment(details) == Decimal("40")


@pytest.mark.django_db
class TestLegacyUnreadableAmount:
    def test_detail_preview_and_refuse_do_not_500(
        self, admin_client, admin_user, client_person
    ):
        order = _order(client_person, admin_user, "AGUARDANDO_RETIRADA", [
            {"id": "x", "amount": "abc", "forma_pagamento": "pix", "tipo": "sinal",
             "data": "2026-11-20"},
        ])
        assert admin_client.get(f"/api/v1/service-orders/{order.id}/").status_code == 200
        preview = admin_client.get(f"/api/v1/service-orders/{order.id}/cancel-preview/")
        assert preview.status_code in (200, 400), preview.content

        RefusalReason.objects.get_or_create(name="PREÇO", kind="RECUSA")
        reason = RefusalReason.objects.get(name="PREÇO", kind="RECUSA")
        refuse = admin_client.post(
            f"/api/v1/service-orders/{order.id}/refuse/",
            {"justification_refusal": "não quis", "justification_reason_id": reason.id},
            format="json",
        )
        assert refuse.status_code < 500, refuse.content

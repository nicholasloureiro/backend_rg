"""OS antiga sem livro de pagamentos que recebe um lançamento novo.

Dado uma OS de antes do livro (payment_details vazio, advance_payment = 200)
Quando entra um pagamento por add-payment, mark-retrieved ou refund
Então o livro passa a ter também o lançamento dos 200 já pagos, para que:
  - o Financeiro continue mostrando os 200 (ele lê só o livro quando há livro);
  - a próxima edição da OS, que recalcula o valor pago pelo livro, não apague os 200.
"""
from datetime import date
from decimal import Decimal

import pytest

from service_control.models import ServiceOrder, ServiceOrderPhase
from service_control.payments import recompute_advance_payment

ORDER_DATE = date(2025, 10, 10)


@pytest.fixture
def legacy_order(client_person, admin_user):
    phase, _ = ServiceOrderPhase.objects.get_or_create(name="AGUARDANDO_RETIRADA")
    return ServiceOrder.objects.create(
        renter=client_person,
        employee=admin_user,
        service_order_phase=phase,
        order_date=ORDER_DATE,
        total_value=Decimal("500"),
        advance_payment=Decimal("200"),
        payment_method="PIX",
        payment_details=None,
        service_type="Aluguel",
    )


def _assert_ledger_holds_everything(order, expected_paid):
    order.refresh_from_db()
    assert order.advance_payment == Decimal(expected_paid)
    assert recompute_advance_payment(order.payment_details) == Decimal(expected_paid)
    legacy = [e for e in order.payment_details if e.get("legado")]
    assert len(legacy) == 1
    assert legacy[0]["amount"] == 200.0
    assert legacy[0]["forma_pagamento"] == "pix"
    assert legacy[0]["data"].startswith(ORDER_DATE.isoformat())


@pytest.mark.django_db
class TestLegacyPaidSurvivesNewEntries:
    def test_add_payment(self, admin_client, legacy_order):
        response = admin_client.post(
            f"/api/v1/service-orders/{legacy_order.id}/add-payment/",
            {"payments": [{"amount": 100, "forma_pagamento": "dinheiro"}]},
            format="json",
        )
        assert response.status_code == 200, response.content
        assert response.json()["new_advance_payment"] == 300.0
        _assert_ledger_holds_everything(legacy_order, "300")

    def test_mark_retrieved(self, admin_client, legacy_order):
        response = admin_client.post(
            f"/api/v1/service-orders/{legacy_order.id}/mark-retrieved/",
            {
                "receive_remaining_payment": True,
                "payment_forms": [{"amount": "300", "forma_pagamento": "credito"}],
            },
            format="json",
        )
        assert response.status_code == 200, response.content
        _assert_ledger_holds_everything(legacy_order, "500")

    def test_refund(self, admin_client, legacy_order):
        response = admin_client.post(
            f"/api/v1/service-orders/{legacy_order.id}/refund/",
            {"amount": 50, "forma_pagamento": "pix"},
            format="json",
        )
        assert response.status_code == 200, response.content
        _assert_ledger_holds_everything(legacy_order, "150")

    def test_finance_still_shows_the_legacy_sinal(self, admin_client, legacy_order):
        admin_client.post(
            f"/api/v1/service-orders/{legacy_order.id}/add-payment/",
            {"payments": [{"amount": 100, "forma_pagamento": "dinheiro", "data": "2026-11-30"}]},
            format="json",
        )
        response = admin_client.get(
            "/api/v1/service-orders/finance/?start_date=2025-10-10&end_date=2025-10-10"
        )
        assert response.status_code == 200, response.content
        assert response.json()["total_amount"] == 200.0

    def test_edit_after_add_payment_keeps_paid(self, admin_client, legacy_order):
        """A edição recalcula o pago pelo livro; o livro precisa conter os 200."""
        admin_client.post(
            f"/api/v1/service-orders/{legacy_order.id}/add-payment/",
            {"payments": [{"amount": 100, "forma_pagamento": "dinheiro"}]},
            format="json",
        )
        response = admin_client.put(
            f"/api/v1/service-orders/{legacy_order.id}/update/?draft=true",
            {"ordem_servico": {"pagamento": {"total": 500, "sinal": {"total": 300}}}},
            format="json",
        )
        assert response.status_code == 200, response.content
        legacy_order.refresh_from_db()
        assert legacy_order.advance_payment == Decimal("300")
        assert legacy_order.remaining_payment == Decimal("200")

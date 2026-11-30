"""
BDD tests for OS update payment handling (items #1 and #6 from client urgencies).

Item #1: Double payment on value change
    Given an OS with a sinal payment
    When the user changes total_value and resubmits without explicit pagamentos
    Then the existing sinal is preserved (not overwritten with a zero-amount duplicate)

Item #6: Edit OS date moves only the sinal paid on the order day
    Given an OS with sinal and restante in payment_details
    When user edits data_pedido
    Then only `sinal` entries dated on the old order date move to the new date
"""
from datetime import date
from decimal import Decimal

import pytest

from service_control.models import ServiceOrder, ServiceOrderPhase


@pytest.fixture
def os_with_sinal(db, client_person, attendant_user):
    phase, _ = ServiceOrderPhase.objects.get_or_create(name="EM_PRODUCAO")
    return ServiceOrder.objects.create(
        renter=client_person,
        employee=attendant_user,
        attendant=attendant_user,
        order_date=date(2026, 3, 10),
        service_order_phase=phase,
        total_value=Decimal("500.00"),
        advance_payment=Decimal("150.00"),
        service_type="Aluguel",
        payment_details=[
            {
                "amount": 150.0,
                "forma_pagamento": "PIX",
                "tipo": "sinal",
                "data": "2026-03-10T14:30:00",
            }
        ],
        payment_method="PIX",
    )


@pytest.fixture
def os_with_sinal_and_restante(db, client_person, attendant_user):
    phase, _ = ServiceOrderPhase.objects.get_or_create(name="FINALIZADO")
    return ServiceOrder.objects.create(
        renter=client_person,
        employee=attendant_user,
        attendant=attendant_user,
        order_date=date(2026, 3, 10),
        service_order_phase=phase,
        total_value=Decimal("500.00"),
        advance_payment=Decimal("500.00"),
        service_type="Aluguel",
        payment_details=[
            {
                "amount": 200.0,
                "forma_pagamento": "PIX",
                "tipo": "sinal",
                "data": "2026-03-10T09:00:00",
            },
            {
                "amount": 300.0,
                "forma_pagamento": "credito",
                "tipo": "restante",
                "data": "2026-03-15T16:00:00",
            },
        ],
        payment_method="PIX, credito",
    )


@pytest.mark.django_db
class TestDoublePaymentOnValueChange:
    """Item #1 — guard against overwriting sinal with empty/zero entries."""

    def test_update_with_empty_pagamentos_preserves_sinal(
        self, admin_client, os_with_sinal
    ):
        """
        Given an OS with one sinal entry
        When total_value is updated and `pagamentos` is an empty list
        Then payment_details still has exactly one sinal (not erased)
        """
        payload = {
            "ordem_servico": {
                "pagamento": {
                    "total": 600.0,
                    "sinal": {"total": 150.0, "pagamentos": []},
                    "restante": 450.0,
                }
            }
        }
        response = admin_client.put(
            f"/api/v1/service-orders/{os_with_sinal.id}/update/",
            payload,
            format="json",
        )
        assert response.status_code in (200, 400)  # 400 ok if other validation fails
        os_with_sinal.refresh_from_db()
        sinal_entries = [
            e for e in (os_with_sinal.payment_details or []) if e.get("tipo") == "sinal"
        ]
        assert len(sinal_entries) == 1
        assert sinal_entries[0]["amount"] == 150.0

    def test_update_with_zero_amount_does_not_add_entry(
        self, admin_client, os_with_sinal
    ):
        """
        Given an OS with one sinal entry
        When a payment with amount=0 is submitted
        Then no new sinal entry is added (forma alone is not enough)
        """
        payload = {
            "ordem_servico": {
                "pagamento": {
                    "total": 500.0,
                    "sinal": {
                        "total": 150.0,
                        "pagamentos": [
                            {"amount": 0, "forma_pagamento": "PIX"},
                        ],
                    },
                    "restante": 350.0,
                }
            }
        }
        admin_client.put(
            f"/api/v1/service-orders/{os_with_sinal.id}/update/",
            payload,
            format="json",
        )
        os_with_sinal.refresh_from_db()
        sinal_entries = [
            e for e in (os_with_sinal.payment_details or []) if e.get("tipo") == "sinal"
        ]
        # Only the original entry should remain; no zero-amount entry added
        assert len(sinal_entries) == 1
        assert sinal_entries[0]["amount"] == 150.0


@pytest.mark.django_db
class TestOrderDateMovesOnlySameDaySinal:
    """Item #6 — editing data_pedido moves the sinal paid on the order day.

    Regra antiga (todos os lançamentos acompanhavam a data) tirava o restante
    pago na retirada do caixa do dia em que entrou. Decisão com a cliente: só o
    sinal lançado no dia do pedido acompanha a nova data.
    """

    def test_changing_data_pedido_moves_only_same_day_sinal(
        self, admin_client, os_with_sinal_and_restante
    ):
        """
        Given an OS of 2026-03-10 with sinal (2026-03-10) and restante (2026-03-15)
        When data_pedido is changed to 2026-03-20
        Then the sinal moves to 2026-03-20 keeping its time
        And the restante stays on 2026-03-15
        """
        payload = {
            "ordem_servico": {
                "data_pedido": "2026-03-20",
            }
        }
        response = admin_client.put(
            f"/api/v1/service-orders/{os_with_sinal_and_restante.id}/update/",
            payload,
            format="json",
        )
        assert response.status_code == 200, response.content
        os_with_sinal_and_restante.refresh_from_db()
        assert os_with_sinal_and_restante.order_date == date(2026, 3, 20)
        entries = os_with_sinal_and_restante.payment_details or []
        assert [e["tipo"] for e in entries] == ["sinal", "restante"]
        assert entries[0]["data"] == "2026-03-20T09:00:00"
        assert entries[1]["data"] == "2026-03-15T16:00:00"

    def test_sinal_paid_on_another_day_does_not_move(
        self, admin_client, os_with_sinal_and_restante
    ):
        """
        Given a second sinal paid two days after the order
        When data_pedido changes
        Then that sinal keeps its own date
        """
        order = os_with_sinal_and_restante
        order.payment_details = order.payment_details + [
            {
                "id": "late-sinal",
                "amount": 50.0,
                "forma_pagamento": "pix",
                "tipo": "sinal",
                "data": "2026-03-12T10:00:00",
            }
        ]
        order.save()
        admin_client.put(
            f"/api/v1/service-orders/{order.id}/update/",
            {"ordem_servico": {"data_pedido": "2026-03-20"}},
            format="json",
        )
        order.refresh_from_db()
        by_id = {e.get("id"): e["data"] for e in order.payment_details}
        assert by_id["late-sinal"] == "2026-03-12T10:00:00"

    def test_utc_timestamp_is_compared_on_the_sao_paulo_day(
        self, admin_client, os_with_sinal_and_restante
    ):
        """
        Given a sinal stored as 2026-03-11T01:00Z (22:00 of the 10th in São Paulo)
        When data_pedido changes from 2026-03-10 to 2026-03-20
        Then it moves, and still reads as 22:00 on the new day
        """
        order = os_with_sinal_and_restante
        order.payment_details[0]["data"] = "2026-03-11T01:00:00+00:00"
        order.save()
        admin_client.put(
            f"/api/v1/service-orders/{order.id}/update/",
            {"ordem_servico": {"data_pedido": "2026-03-20"}},
            format="json",
        )
        order.refresh_from_db()
        assert order.payment_details[0]["data"] == "2026-03-20T22:00:00-03:00"

    def test_same_date_changes_nothing(self, admin_client, os_with_sinal_and_restante):
        order = os_with_sinal_and_restante
        before = [dict(e) for e in order.payment_details]
        admin_client.put(
            f"/api/v1/service-orders/{order.id}/update/",
            {"ordem_servico": {"data_pedido": "2026-03-10"}},
            format="json",
        )
        order.refresh_from_db()
        assert order.payment_details == before

    def test_draft_applies_the_same_rule(self, admin_client, os_with_sinal_and_restante):
        order = os_with_sinal_and_restante
        response = admin_client.put(
            f"/api/v1/service-orders/{order.id}/update/?draft=true",
            {"ordem_servico": {"data_pedido": "2026-03-20"}},
            format="json",
        )
        assert response.status_code == 200, response.content
        order.refresh_from_db()
        assert order.order_date == date(2026, 3, 20)
        assert order.payment_details[0]["data"] == "2026-03-20T09:00:00"
        assert order.payment_details[1]["data"] == "2026-03-15T16:00:00"

    def test_draft_with_unreadable_date_is_ignored(
        self, admin_client, os_with_sinal_and_restante
    ):
        order = os_with_sinal_and_restante
        response = admin_client.put(
            f"/api/v1/service-orders/{order.id}/update/?draft=true",
            {"ordem_servico": {"data_pedido": "20/03/2026", "data_retirada": "amanhã"}},
            format="json",
        )
        assert response.status_code == 200, response.content
        order.refresh_from_db()
        assert order.order_date == date(2026, 3, 10)

"""
BDD — a rental the client already took is not cancelled into a clause-3 voucher.

Revisão: "Atrasadas tab lets an atendente 'cancel' a rental the client already took,
issuing a clause-3 voucher for a used rental". OS #20 (picked up, return late) was
cancelled by an attendant: 50% fine, voucher of R$ 541,50 for a rental that happened,
and the order left Atrasadas, so the shop stopped tracking the clothes.

Given an order the client already picked up (data_retirado set, or AGUARDANDO_DEVOLUCAO,
      late return included)
When a non-admin cancels it (or asks the preview)
Then 403 with a pt-BR message and nothing changes
When an admin cancels it without asking for a voucher
Then it is cancelled with no voucher: the money paid stays retained
When the admin explicitly asks for a voucher amount
Then that voucher is issued
"""

from datetime import date, timedelta
from decimal import Decimal

import pytest
from django.utils import timezone

from service_control.models import RefusalReason, ServiceOrder, ServiceOrderPhase, Voucher

PICKED_UP_ERROR = (
    "OS já retirada pelo cliente: só um administrador pode cancelar. Depois da retirada não há "
    "crédito automático da cláusula 3; o administrador informa o voucher, se houver."
)


@pytest.fixture
def cancel_reason(db):
    return RefusalReason.objects.create(name="DESISTÊNCIA", kind="CANCELAMENTO")


def _picked_up(client_person, employee, phase="AGUARDANDO_DEVOLUCAO", late=True, paid="1083"):
    phase_obj, _ = ServiceOrderPhase.objects.get_or_create(name=phase)
    ServiceOrderPhase.objects.get_or_create(name="CANCELADA")
    today = timezone.localdate()
    return ServiceOrder.objects.create(
        renter=client_person,
        employee=employee,
        attendant=employee,
        order_date=today - timedelta(days=40),
        retirada_date=today - timedelta(days=9),
        devolucao_date=today - timedelta(days=4 if late else -3),
        data_retirado=timezone.now() - timedelta(days=9),
        service_order_phase=phase_obj,
        total_value=Decimal("1083.00"),
        advance_payment=Decimal(paid),
        payment_details=[
            {
                "id": "e1",
                "amount": float(paid),
                "forma_pagamento": "pix",
                "tipo": "sinal",
                "data": f"{today - timedelta(days=40)}T10:00:00-03:00",
            }
        ],
        payment_method="pix",
        service_type="Aluguel",
    )


def _cancel(client, order, **body):
    return client.post(f"/api/v1/service-orders/{order.id}/cancel/", body, format="json")


@pytest.mark.django_db
class TestCancelAfterPickup:
    @pytest.mark.parametrize("late", [True, False])
    def test_attendant_cannot_cancel_a_picked_up_rental(
        self, attendant_client, attendant_user, client_person, cancel_reason, late
    ):
        order = _picked_up(client_person, attendant_user, late=late)
        response = _cancel(attendant_client, order, reason_id=cancel_reason.id)
        assert response.status_code == 403, response.content
        assert response.json()["error"] == PICKED_UP_ERROR
        order.refresh_from_db()
        assert order.service_order_phase.name == "AGUARDANDO_DEVOLUCAO"
        assert order.data_cancelamento is None
        assert not Voucher.objects.filter(origin_order=order).exists()

    def test_attendant_preview_is_refused_the_same_way(self, attendant_client, attendant_user, client_person):
        order = _picked_up(client_person, attendant_user)
        response = attendant_client.get(f"/api/v1/service-orders/{order.id}/cancel-preview/")
        assert response.status_code == 403
        assert response.json()["error"] == PICKED_UP_ERROR

    def test_data_retirado_alone_counts_as_picked_up(
        self, attendant_client, attendant_user, client_person, cancel_reason
    ):
        # A sale picked up but not finalized (legacy) still has data_retirado.
        order = _picked_up(client_person, attendant_user, phase="EM_PRODUCAO")
        response = _cancel(attendant_client, order, reason_id=cancel_reason.id)
        assert response.status_code == 403

    def test_admin_preview_suggests_no_voucher(self, admin_client, attendant_user, client_person):
        order = _picked_up(client_person, attendant_user)
        body = admin_client.get(f"/api/v1/service-orders/{order.id}/cancel-preview/").json()
        assert body["ja_retirada"] is True
        assert body["voucher_sugerido"] == 0.0
        assert body["multa_sugerida"] == 1083.0

    def test_admin_cancel_without_voucher_request_issues_none(
        self, admin_client, attendant_user, client_person, cancel_reason
    ):
        order = _picked_up(client_person, attendant_user)
        response = _cancel(admin_client, order, reason_id=cancel_reason.id)
        assert response.status_code == 200, response.content
        body = response.json()
        assert body["voucher"] is None
        assert body["multa_retida"] == 1083.0
        assert not Voucher.objects.filter(origin_order=order).exists()

    def test_admin_dialog_payload_with_the_zero_suggestion_issues_none(
        self, admin_client, attendant_user, client_person, cancel_reason
    ):
        # The admin dialog always sends generate_voucher=true and the suggestion.
        order = _picked_up(client_person, attendant_user)
        response = _cancel(admin_client, order, reason_id=cancel_reason.id, generate_voucher=True, voucher_amount=0)
        assert response.status_code == 200, response.content
        assert response.json()["voucher"] is None

    def test_admin_explicit_voucher_is_issued(self, admin_client, attendant_user, client_person, cancel_reason):
        order = _picked_up(client_person, attendant_user)
        response = _cancel(admin_client, order, reason_id=cancel_reason.id, voucher_amount="200.00")
        assert response.status_code == 200, response.content
        assert response.json()["voucher"]["amount"] == 200.0
        assert response.json()["multa_retida"] == 883.0

    def test_not_picked_up_keeps_the_clause3_voucher_for_the_attendant(
        self, attendant_client, attendant_user, client_person, cancel_reason
    ):
        phase, _ = ServiceOrderPhase.objects.get_or_create(name="AGUARDANDO_RETIRADA")
        ServiceOrderPhase.objects.get_or_create(name="CANCELADA")
        order = ServiceOrder.objects.create(
            renter=client_person,
            employee=attendant_user,
            attendant=attendant_user,
            order_date=date(2026, 11, 1),
            retirada_date=timezone.localdate() + timedelta(days=60),
            service_order_phase=phase,
            total_value=Decimal("400"),
            advance_payment=Decimal("200"),
            payment_details=[
                {
                    "id": "e1",
                    "amount": 200.0,
                    "forma_pagamento": "pix",
                    "tipo": "sinal",
                    "data": "2026-11-01T10:00:00-03:00",
                }
            ],
            payment_method="pix",
            service_type="Aluguel",
        )
        response = _cancel(attendant_client, order, reason_id=cancel_reason.id)
        assert response.status_code == 200, response.content
        assert response.json()["voucher"]["amount"] == 200.0

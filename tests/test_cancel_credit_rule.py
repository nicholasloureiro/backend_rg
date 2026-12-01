"""
Crédito do cancelamento (contrato, cláusula 3) aplicado no servidor.

Dado um atendente cancelando uma OS vendida
Quando ele não informa o voucher, ou informa exatamente o sugerido pela prévia
Então vale a cláusula 3 (voucher = pago − multa; multa = 50% do total, limitada ao pago,
     a menos de 30 dias da retirada); mudar o valor ou dispensar o voucher é 403
     e só o administrador pode
"""
from datetime import date, timedelta
from decimal import Decimal

import pytest

from service_control.models import RefusalReason, ServiceOrder, ServiceOrderPhase, Voucher


def _phase(name):
    phase, _ = ServiceOrderPhase.objects.get_or_create(name=name)
    return phase


@pytest.fixture
def cancel_reason(db):
    return RefusalReason.objects.create(name="DESISTÊNCIA", kind="CANCELAMENTO")


def _order(client_person, employee, phase="AGUARDANDO_RETIRADA", total="400", paid="200",
           **extra):
    details = None
    if Decimal(paid) > 0:
        details = [
            {
                "id": "e1",
                "amount": float(paid),
                "forma_pagamento": "pix",
                "tipo": "sinal",
                "data": f"{date.today()}T10:00:00-03:00",
            }
        ]
    return ServiceOrder.objects.create(
        renter=client_person,
        employee=employee,
        attendant=employee,
        order_date=date.today(),
        service_order_phase=_phase(phase),
        total_value=Decimal(total),
        advance_payment=Decimal(paid),
        payment_details=details,
        payment_method="pix" if details else None,
        service_type="Aluguel",
        **extra,
    )


def _cancel(client, order, **payload):
    return client.post(f"/api/v1/service-orders/{order.id}/cancel/", payload, format="json")


@pytest.mark.django_db
class TestCancellationCreditRule:
    def _order_10_days_out(self, client_person, employee):
        # total 400, pago 300, retirada em 10 dias: multa 200, voucher 100.
        return _order(
            client_person,
            employee,
            paid="300",
            retirada_date=date.today() + timedelta(days=10),
        )

    def test_attendant_without_voucher_gets_clause_3(
        self, attendant_client, attendant_user, client_person, cancel_reason
    ):
        order = self._order_10_days_out(client_person, attendant_user)
        preview = attendant_client.get(
            f"/api/v1/service-orders/{order.id}/cancel-preview/"
        ).json()
        response = _cancel(attendant_client, order, reason_id=cancel_reason.id)
        assert response.status_code == 200, response.json()
        body = response.json()
        assert body["voucher"]["amount"] == preview["voucher_sugerido"] == 100.0
        assert body["multa_retida"] == preview["multa_sugerida"] == 200.0
        order.refresh_from_db()
        assert order.multa_cancelamento == Decimal("200.00")
        assert order.total_value == Decimal("300.00")

    @pytest.mark.parametrize("amount", [100, "100.00", "100.001"])
    def test_attendant_may_send_the_suggestion(
        self, attendant_client, attendant_user, client_person, cancel_reason, amount
    ):
        order = self._order_10_days_out(client_person, attendant_user)
        response = _cancel(
            attendant_client, order, reason_id=cancel_reason.id,
            voucher_amount=amount, generate_voucher=True,
        )
        assert response.status_code == 200, response.json()
        assert response.json()["voucher"]["amount"] == 100.0

    @pytest.mark.parametrize(
        "extra",
        [
            {"voucher_amount": 300},
            {"voucher_amount": "99.99"},
            {"voucher_amount": 0},
            {"generate_voucher": False},
            {"generate_voucher": "false"},
        ],
    )
    def test_attendant_cannot_change_or_drop_the_credit(
        self, attendant_client, attendant_user, client_person, cancel_reason, extra
    ):
        order = self._order_10_days_out(client_person, attendant_user)
        response = _cancel(attendant_client, order, reason_id=cancel_reason.id, **extra)
        assert response.status_code == 403
        assert "administrador" in response.json()["error"].lower()
        order.refresh_from_db()
        assert order.service_order_phase.name == "AGUARDANDO_RETIRADA"
        assert not Voucher.objects.exists()

    def test_admin_without_voucher_gets_clause_3(
        self, admin_client, attendant_user, client_person, cancel_reason
    ):
        order = self._order_10_days_out(client_person, attendant_user)
        body = _cancel(admin_client, order, reason_id=cancel_reason.id).json()
        assert body["voucher"]["amount"] == 100.0
        assert body["multa_retida"] == 200.0

    def test_admin_estorno_comes_out_of_the_suggested_credit(
        self, admin_client, attendant_user, client_person, cancel_reason
    ):
        order = self._order_10_days_out(client_person, attendant_user)
        body = _cancel(
            admin_client, order, reason_id=cancel_reason.id,
            estorno={"amount": 40, "forma_pagamento": "pix"},
        ).json()
        assert body["valor_retido"] == 260.0
        assert body["voucher"]["amount"] == 60.0
        assert body["multa_retida"] == 200.0

    @pytest.mark.parametrize(
        "extra, voucher, multa",
        [
            ({"voucher_amount": 300}, 300.0, 0.0),
            ({"voucher_amount": 0}, None, 300.0),
            ({"generate_voucher": False}, None, 300.0),
        ],
    )
    def test_admin_keeps_full_control(
        self, admin_client, attendant_user, client_person, cancel_reason, extra, voucher, multa
    ):
        order = self._order_10_days_out(client_person, attendant_user)
        response = _cancel(admin_client, order, reason_id=cancel_reason.id, **extra)
        assert response.status_code == 200, response.json()
        body = response.json()
        assert (body["voucher"] or {}).get("amount") == voucher
        assert body["multa_retida"] == multa

"""
Cancelamento de OS vendida (fase CANCELADA).

Dado uma OS fechada com dinheiro recebido
Quando o atendente cancela pelo endpoint cancel/
Então a OS vai para CANCELADA, o total passa a ser o dinheiro retido (pago − estorno),
     o valor antigo fica em total_value_original, e estorno exige ADMINISTRADOR
"""
from datetime import date, timedelta
from decimal import Decimal

import pytest

from service_control.models import RefusalReason, ServiceOrder, ServiceOrderPhase
from service_control.vouchers import add_months


def _phase(name):
    phase, _ = ServiceOrderPhase.objects.get_or_create(name=name)
    return phase


@pytest.fixture
def cancel_reason(db):
    return RefusalReason.objects.create(name="DESISTÊNCIA", kind="CANCELAMENTO")


@pytest.fixture
def refusal_reason(db):
    return RefusalReason.objects.create(name="PREÇO", kind="RECUSA")


def _order(client_person, employee, phase="AGUARDANDO_RETIRADA", total="400", paid="200",
           ledger=True, **extra):
    details = None
    if ledger and Decimal(paid) > 0:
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
        payment_method="pix" if Decimal(paid) > 0 else None,
        service_type="Aluguel",
        **extra,
    )


def _cancel(client, order, **payload):
    return client.post(
        f"/api/v1/service-orders/{order.id}/cancel/", payload, format="json"
    )


@pytest.mark.django_db
class TestCancelOrder:
    def test_attendant_cancels_without_estorno(
        self, attendant_client, attendant_user, client_person, cancel_reason
    ):
        order = _order(client_person, attendant_user)
        response = _cancel(
            attendant_client, order, reason_id=cancel_reason.id, justification="mudou de cidade"
        )
        assert response.status_code == 200, response.json()
        body = response.json()
        assert body["success"] is True
        assert body["phase"] == "CANCELADA"
        assert body["valor_pago"] == 200.0
        assert body["valor_estornado"] == 0.0
        assert body["valor_retido"] == 200.0
        assert body["estorno_entry"] is None

        order.refresh_from_db()
        assert order.service_order_phase.name == "CANCELADA"
        assert order.total_value == Decimal("200.00")
        assert order.total_value_original == Decimal("400.00")
        assert order.remaining_payment == Decimal("0.00")
        assert order.data_cancelamento == date.today()
        assert order.justification_reason == cancel_reason
        assert order.justification_refusal == "mudou de cidade"

    def test_estorno_requires_admin(
        self, attendant_client, attendant_user, client_person, cancel_reason
    ):
        order = _order(client_person, attendant_user)
        response = _cancel(
            attendant_client,
            order,
            reason_id=cancel_reason.id,
            estorno={"amount": 50, "forma_pagamento": "pix"},
        )
        assert response.status_code == 403
        order.refresh_from_db()
        assert order.service_order_phase.name == "AGUARDANDO_RETIRADA"
        assert order.total_value == Decimal("400.00")

    def test_admin_cancel_with_estorno(
        self, admin_client, attendant_user, client_person, cancel_reason
    ):
        order = _order(client_person, attendant_user)
        response = _cancel(
            admin_client,
            order,
            reason_id=cancel_reason.id,
            estorno={"amount": "50.00", "forma_pagamento": "PIX", "motivo": "devolução"},
        )
        assert response.status_code == 200, response.json()
        body = response.json()
        assert body["valor_pago"] == 200.0
        assert body["valor_estornado"] == 50.0
        assert body["valor_retido"] == 150.0
        assert body["estorno_entry"]["tipo"] == "estorno"
        assert body["estorno_entry"]["forma_pagamento"] == "pix"

        order.refresh_from_db()
        assert order.total_value == Decimal("150.00")
        assert order.total_value_original == Decimal("400.00")
        assert order.advance_payment == Decimal("150.00")
        assert order.remaining_payment == Decimal("0.00")
        estornos = [e for e in order.payment_details if e["tipo"] == "estorno"]
        assert len(estornos) == 1 and estornos[0]["amount"] == 50.0

    def test_estorno_above_net_paid_is_400(
        self, admin_client, attendant_user, client_person, cancel_reason
    ):
        order = _order(client_person, attendant_user)
        response = _cancel(
            admin_client,
            order,
            reason_id=cancel_reason.id,
            estorno={"amount": 250, "forma_pagamento": "pix"},
        )
        assert response.status_code == 400
        assert "estorno" in response.json()["error"].lower()

    def test_estorno_without_method_is_400(
        self, admin_client, attendant_user, client_person, cancel_reason
    ):
        order = _order(client_person, attendant_user)
        response = _cancel(
            admin_client, order, reason_id=cancel_reason.id, estorno={"amount": 50}
        )
        assert response.status_code == 400

    def test_reason_is_required_and_must_be_cancellation_kind(
        self, attendant_client, attendant_user, client_person, refusal_reason
    ):
        order = _order(client_person, attendant_user)
        assert _cancel(attendant_client, order).status_code == 400
        assert _cancel(attendant_client, order, reason_id=refusal_reason.id).status_code == 400
        assert _cancel(attendant_client, order, reason_id=999999).status_code == 400

    def test_inactive_reason_is_400(
        self, attendant_client, attendant_user, client_person, cancel_reason
    ):
        cancel_reason.is_active = False
        cancel_reason.save()
        order = _order(client_person, attendant_user)
        assert _cancel(attendant_client, order, reason_id=cancel_reason.id).status_code == 400

    @pytest.mark.parametrize(
        "phase,paid,expected",
        [
            ("EM_PRODUCAO", "200", 200),
            ("AGUARDANDO_RETIRADA", "0", 200),
            ("AGUARDANDO_DEVOLUCAO", "200", 200),
            ("PENDENTE", "200", 200),
            ("PENDENTE", "0", 400),
            ("RECUSADA", "200", 200),
            ("RECUSADA", "0", 400),
            ("FINALIZADO", "400", 400),
            ("CANCELADA", "200", 400),
        ],
    )
    def test_allowed_phases(
        self, admin_client, attendant_user, client_person, cancel_reason, phase, paid, expected
    ):
        order = _order(client_person, attendant_user, phase=phase, paid=paid)
        response = _cancel(admin_client, order, reason_id=cancel_reason.id)
        assert response.status_code == expected, response.json()

    def test_unknown_order_is_404(self, admin_client, cancel_reason):
        assert _cancel_missing(admin_client, cancel_reason).status_code == 404

    def test_voucher_amount_bounds(
        self, admin_client, attendant_user, client_person, cancel_reason
    ):
        order = _order(client_person, attendant_user)
        for bad in (-1, 151, "abc"):
            response = _cancel(
                admin_client,
                order,
                reason_id=cancel_reason.id,
                estorno={"amount": 50, "forma_pagamento": "pix"},
                voucher_amount=bad,
            )
            assert response.status_code == 400, bad
        order.refresh_from_db()
        assert order.service_order_phase.name == "AGUARDANDO_RETIRADA"

    def test_voucher_amount_sets_multa(
        self, admin_client, attendant_user, client_person, cancel_reason
    ):
        # Só o administrador muda o crédito da cláusula 3 (test_cancel_credit_rule.py).
        order = _order(client_person, attendant_user)
        response = _cancel(
            admin_client, order, reason_id=cancel_reason.id, voucher_amount="80.00"
        )
        assert response.status_code == 200, response.json()
        body = response.json()
        assert body["multa_retida"] == 120.0
        order.refresh_from_db()
        assert order.multa_cancelamento == Decimal("120.00")
        # A multa e o crédito são dinheiro que a loja segura: o total é o retido.
        assert order.total_value == Decimal("200.00")

    def test_legacy_order_without_ledger_keeps_paid_line_in_finance(
        self, admin_client, attendant_user, client_person, cancel_reason
    ):
        order = _order(client_person, attendant_user, ledger=False)
        response = _cancel(
            admin_client,
            order,
            reason_id=cancel_reason.id,
            estorno={"amount": 50, "forma_pagamento": "pix"},
        )
        assert response.status_code == 200, response.json()
        order.refresh_from_db()
        assert order.advance_payment == Decimal("150.00")
        today = str(date.today())
        finance = admin_client.get(
            f"/api/v1/service-orders/finance/?start_date={today}&end_date={today}"
        ).json()
        amounts = sorted(
            float(t["amount"]) for t in finance["transactions"] if t["order_id"] == order.id
        )
        assert amounts == [-50.0, 200.0]


def _cancel_missing(client, reason):
    return client.post(
        "/api/v1/service-orders/999999/cancel/", {"reason_id": reason.id}, format="json"
    )


@pytest.mark.django_db
class TestCancelPreview:
    def _preview(self, client, order):
        return client.get(f"/api/v1/service-orders/{order.id}/cancel-preview/")

    def test_less_than_30_days_suggests_50_percent_fine(
        self, attendant_client, attendant_user, client_person
    ):
        order = _order(
            client_person,
            attendant_user,
            paid="300",
            retirada_date=date.today() + timedelta(days=10),
        )
        body = self._preview(attendant_client, order).json()
        assert body["valor_pago"] == 300.0
        assert body["total_value"] == 400.0
        assert body["retirada_date"] == str(date.today() + timedelta(days=10))
        assert body["dias_ate_retirada"] == 10
        assert body["multa_percentual"] == 50
        assert body["multa_sugerida"] == 200.0
        assert body["voucher_sugerido"] == 100.0
        assert body["voucher_expira_em"] == str(add_months(date.today(), 12))

    def test_30_days_or_more_has_no_fine(self, attendant_client, attendant_user, client_person):
        order = _order(
            client_person,
            attendant_user,
            paid="300",
            retirada_date=date.today() + timedelta(days=30),
        )
        body = self._preview(attendant_client, order).json()
        assert body["multa_percentual"] == 0
        assert body["multa_sugerida"] == 0.0
        assert body["voucher_sugerido"] == 300.0

    def test_fine_is_capped_at_paid(self, attendant_client, attendant_user, client_person):
        order = _order(
            client_person,
            attendant_user,
            paid="100",
            retirada_date=date.today() + timedelta(days=2),
        )
        body = self._preview(attendant_client, order).json()
        assert body["multa_sugerida"] == 100.0
        assert body["voucher_sugerido"] == 0.0

    def test_without_pickup_date(self, attendant_client, attendant_user, client_person):
        order = _order(client_person, attendant_user)
        body = self._preview(attendant_client, order).json()
        assert body["dias_ate_retirada"] is None
        assert body["multa_percentual"] == 0
        assert body["voucher_sugerido"] == 200.0

    def test_unknown_order_is_404(self, attendant_client):
        response = attendant_client.get("/api/v1/service-orders/999999/cancel-preview/")
        assert response.status_code == 404


def test_add_months_clamps_end_of_month():
    assert add_months(date(2026, 1, 31), 1) == date(2026, 2, 28)
    assert add_months(date(2028, 2, 29), 12) == date(2029, 2, 28)
    assert add_months(date(2026, 11, 30), 12) == date(2027, 11, 30)


@pytest.mark.django_db
class TestRefuseWithPayment:
    def test_refuse_paid_order_is_400(
        self, admin_client, attendant_user, client_person, refusal_reason
    ):
        order = _order(client_person, attendant_user, phase="PENDENTE")
        response = admin_client.post(
            f"/api/v1/service-orders/{order.id}/refuse/",
            {"justification_reason_id": refusal_reason.id},
            format="json",
        )
        assert response.status_code == 400
        assert "cancel" in response.json()["error"].lower()
        order.refresh_from_db()
        assert order.service_order_phase.name == "PENDENTE"

    def test_refuse_unpaid_order_still_works(
        self, admin_client, attendant_user, client_person, refusal_reason
    ):
        order = _order(client_person, attendant_user, phase="PENDENTE", paid="0")
        response = admin_client.post(
            f"/api/v1/service-orders/{order.id}/refuse/",
            {"justification_reason_id": refusal_reason.id},
            format="json",
        )
        assert response.status_code == 200, response.json()
        order.refresh_from_db()
        assert order.service_order_phase.name == "RECUSADA"

    def test_refuse_with_cancellation_reason_is_400(
        self, admin_client, attendant_user, client_person, cancel_reason
    ):
        order = _order(client_person, attendant_user, phase="PENDENTE", paid="0")
        response = admin_client.post(
            f"/api/v1/service-orders/{order.id}/refuse/",
            {"justification_reason_id": cancel_reason.id},
            format="json",
        )
        assert response.status_code == 400

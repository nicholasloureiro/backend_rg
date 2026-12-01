"""
OS cancelada está fechada no dinheiro.

Dado uma OS em CANCELADA (o valor pago e o voucher do cancelamento já foram acertados)
Quando alguém tenta lançar estorno, pagamento, receber o restante, ou excluir/alterar
     um lançamento de forma que o valor pago ou o saldo de um voucher mude
Então o backend recusa com 400 e manda desfazer o cancelamento antes
"""
from datetime import date
from decimal import Decimal

import pytest

from service_control.models import RefusalReason, ServiceOrder, ServiceOrderPhase, Voucher
from service_control.vouchers import add_months

CANCELLED_MONEY_ERROR = (
    "OS cancelada: use o voucher gerado no cancelamento ou desfaça o cancelamento "
    "antes de lançar valores."
)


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


def _manual_voucher(client_person, amount="150"):
    return Voucher.objects.create(
        code=f"VCMAN{Voucher.objects.count() + 1:05d}",
        client=client_person,
        client_name=client_person.name,
        origin="MANUAL",
        amount=Decimal(amount),
        balance=Decimal(amount),
        expires_at=add_months(date.today(), 12),
    )


def _cancel(client, order, **payload):
    return client.post(f"/api/v1/service-orders/{order.id}/cancel/", payload, format="json")


def _cancelled_order(admin_client, client_person, employee, reason, **order_kwargs):
    order = _order(client_person, employee, **order_kwargs)
    response = _cancel(admin_client, order, reason_id=reason.id)
    assert response.status_code == 200, response.json()
    order.refresh_from_db()
    return order


def _snapshot(order):
    order.refresh_from_db()
    return (
        order.service_order_phase.name,
        order.advance_payment,
        order.total_value,
        order.payment_details,
        order.payment_method,
    )


@pytest.mark.django_db
class TestCancelledOrderRefusesNewMoney:
    def test_refund_is_400(self, admin_client, attendant_user, client_person, cancel_reason):
        order = _cancelled_order(admin_client, client_person, attendant_user, cancel_reason)
        before = _snapshot(order)
        response = admin_client.post(
            f"/api/v1/service-orders/{order.id}/refund/",
            {"amount": 50, "forma_pagamento": "pix", "motivo": "devolução"},
            format="json",
        )
        assert response.status_code == 400
        assert response.json()["error"] == CANCELLED_MONEY_ERROR
        assert _snapshot(order) == before

    @pytest.mark.parametrize("who", ["admin_client", "attendant_client"])
    def test_add_payment_is_400(
        self, request, admin_client, attendant_user, client_person, cancel_reason, who
    ):
        order = _cancelled_order(admin_client, client_person, attendant_user, cancel_reason)
        before = _snapshot(order)
        response = request.getfixturevalue(who).post(
            f"/api/v1/service-orders/{order.id}/add-payment/",
            {"payments": [{"amount": 30, "forma_pagamento": "pix"}]},
            format="json",
        )
        assert response.status_code == 400
        assert response.json()["error"] == CANCELLED_MONEY_ERROR
        assert _snapshot(order) == before

    def test_add_payment_with_voucher_keeps_voucher_balance(
        self, admin_client, attendant_user, client_person, cancel_reason
    ):
        order = _cancelled_order(admin_client, client_person, attendant_user, cancel_reason)
        voucher = _manual_voucher(client_person)
        response = admin_client.post(
            f"/api/v1/service-orders/{order.id}/add-payment/",
            {"payments": [
                {"amount": 30, "forma_pagamento": "voucher", "voucher_id": voucher.id}
            ]},
            format="json",
        )
        assert response.status_code == 400
        voucher.refresh_from_db()
        assert voucher.balance == Decimal("150.00")
        assert not voucher.usages.exists()

    def test_mark_retrieved_with_payment_is_400(
        self, admin_client, attendant_user, client_person, cancel_reason
    ):
        order = _cancelled_order(admin_client, client_person, attendant_user, cancel_reason)
        before = _snapshot(order)
        response = admin_client.post(
            f"/api/v1/service-orders/{order.id}/mark-retrieved/",
            {
                "receive_remaining_payment": True,
                "remaining_amount": "200.00",
                "payment_forms": [{"amount": "200.00", "forma_pagamento": "pix"}],
            },
            format="json",
        )
        assert response.status_code == 400
        assert response.json()["error"] == CANCELLED_MONEY_ERROR
        assert _snapshot(order) == before


@pytest.mark.django_db
class TestCancelledOrderLedgerIsFrozen:
    def _entry_url(self, order, entry_id):
        return f"/api/v1/service-orders/{order.id}/payments/{entry_id}/"

    def test_delete_cash_entry_is_400(
        self, admin_client, attendant_user, client_person, cancel_reason
    ):
        order = _cancelled_order(admin_client, client_person, attendant_user, cancel_reason)
        before = _snapshot(order)
        response = admin_client.delete(self._entry_url(order, "e1"))
        assert response.status_code == 400
        assert "cancelamento" in response.json()["error"].lower()
        assert _snapshot(order) == before

    @pytest.mark.parametrize(
        "patch",
        [{"amount": 150}, {"tipo": "estorno"}],
    )
    def test_patch_that_moves_paid_is_400(
        self, admin_client, attendant_user, client_person, cancel_reason, patch
    ):
        order = _cancelled_order(admin_client, client_person, attendant_user, cancel_reason)
        before = _snapshot(order)
        response = admin_client.patch(self._entry_url(order, "e1"), patch, format="json")
        assert response.status_code == 400
        assert "cancelamento" in response.json()["error"].lower()
        assert _snapshot(order) == before

    def test_patch_that_keeps_paid_still_works(
        self, admin_client, attendant_user, client_person, cancel_reason
    ):
        order = _cancelled_order(admin_client, client_person, attendant_user, cancel_reason)
        response = admin_client.patch(
            self._entry_url(order, "e1"),
            {"motivo": "conferido", "forma_pagamento": "dinheiro", "amount": 200},
            format="json",
        )
        assert response.status_code == 200, response.json()
        order.refresh_from_db()
        assert order.advance_payment == Decimal("200.00")
        assert order.payment_details[0]["forma_pagamento"] == "dinheiro"

    def test_delete_voucher_entry_cannot_give_credit_twice(
        self, admin_client, attendant_user, client_person, cancel_reason
    ):
        # Pagou 100 com um voucher antigo; o cancelamento devolveu os 300 pagos num
        # voucher novo. Apagar o lançamento do voucher antigo devolveria mais 100.
        order = _order(client_person, attendant_user)
        old_voucher = _manual_voucher(client_person, "100")
        paid = admin_client.post(
            f"/api/v1/service-orders/{order.id}/add-payment/",
            {"payments": [
                {"amount": 100, "forma_pagamento": "voucher", "voucher_id": old_voucher.id}
            ]},
            format="json",
        )
        assert paid.status_code == 200, paid.json()
        assert _cancel(admin_client, order, reason_id=cancel_reason.id).status_code == 200
        order.refresh_from_db()
        new_voucher = Voucher.objects.get(origin_order=order)
        assert new_voucher.amount == Decimal("300.00")
        entry_id = next(e["id"] for e in order.payment_details if e.get("voucher_id"))

        response = admin_client.delete(self._entry_url(order, entry_id))
        assert response.status_code == 400
        old_voucher.refresh_from_db()
        assert old_voucher.balance == Decimal("0.00")
        new_voucher.refresh_from_db()
        assert new_voucher.balance == Decimal("300.00") and new_voucher.status == "ATIVO"
        order.refresh_from_db()
        assert order.advance_payment == Decimal("300.00")

        # O caminho certo: desfazer o cancelamento anula o voucher novo e aí o
        # lançamento sai devolvendo o saldo ao voucher antigo uma vez só.
        undo = admin_client.post(
            f"/api/v1/service-orders/{order.id}/change-phase/",
            {"target_phase": "AGUARDANDO_RETIRADA"},
            format="json",
        )
        assert undo.status_code == 200, undo.json()
        response = admin_client.delete(self._entry_url(order, entry_id))
        assert response.status_code == 200, response.json()
        old_voucher.refresh_from_db()
        assert old_voucher.balance == Decimal("100.00")
        new_voucher.refresh_from_db()
        assert new_voucher.status == "CANCELADO" and new_voucher.balance == Decimal("0")

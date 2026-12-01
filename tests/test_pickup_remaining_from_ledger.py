"""
BDD — the pickup never records more money than the order still owes.

Revisão: "Retirada records more money than is owed when the list is stale (server
trusts the client's remaining_amount)". The modal sent the remaining from the list row;
the server only checked that the payments matched that number. A payment registered
after the list loaded left the order overpaid (Restante −50) and the ledger counted the
extra as received.

Given an order whose ledger leaves R$ 236,00 to pay
When mark-retrieved receives R$ 286,00 (the stale figure, sent as remaining_amount or not)
Then 400 naming the current remaining (R$ 236,00) and nothing is written: no entry,
     no pickup date, same phase
When it receives exactly R$ 236,00
Then the pickup goes through and the remaining is 0
"""

from datetime import date
from decimal import Decimal

import pytest

from service_control.models import ServiceOrder, ServiceOrderPhase


def _order(client_person, employee, details, total="809.00", advance=None):
    phase, _ = ServiceOrderPhase.objects.get_or_create(name="AGUARDANDO_RETIRADA")
    ServiceOrderPhase.objects.get_or_create(name="AGUARDANDO_DEVOLUCAO")
    paid = advance if advance is not None else sum(Decimal(str(e["amount"])) for e in details)
    return ServiceOrder.objects.create(
        renter=client_person,
        employee=employee,
        attendant=employee,
        order_date=date(2026, 11, 20),
        service_order_phase=phase,
        total_value=Decimal(total),
        advance_payment=Decimal(paid),
        payment_details=details,
        payment_method="pix",
        service_type="Aluguel",
    )


def _entry(eid, amount, tipo="sinal"):
    return {"id": eid, "amount": amount, "forma_pagamento": "pix", "tipo": tipo, "data": "2026-11-20T10:00:00-03:00"}


def _pickup(client, order, amount, remaining_amount="omit"):
    body = {"receive_remaining_payment": True, "payment_forms": [{"amount": amount, "forma_pagamento": "pix"}]}
    if remaining_amount != "omit":
        body["remaining_amount"] = remaining_amount
    return client.post(f"/api/v1/service-orders/{order.id}/mark-retrieved/", body, format="json")


def _assert_untouched(order, entries):
    order.refresh_from_db()
    assert order.service_order_phase.name == "AGUARDANDO_RETIRADA"
    assert order.data_retirado is None
    assert len(order.payment_details) == entries


STALE_ERROR = (
    "O valor recebido (R$ 286,00) é maior que o restante atual da OS (R$ 236,00). "
    "Outro pagamento pode ter sido lançado depois que a tela abriu: confira o restante e tente de novo."
)


@pytest.mark.django_db
class TestPickupUsesTheLedger:
    def test_stale_list_after_add_payment_is_refused(self, admin_client, admin_user, client_person):
        order = _order(client_person, admin_user, [_entry("e1", 523.0)])  # remaining 286
        added = admin_client.post(
            f"/api/v1/service-orders/{order.id}/add-payment/",
            {"payments": [{"amount": 50, "forma_pagamento": "pix"}]},
            format="json",
        )
        assert added.status_code == 200
        response = _pickup(admin_client, order, "286.00", remaining_amount="286.00")
        assert response.status_code == 400, response.content
        assert response.json()["error"] == STALE_ERROR
        assert response.json()["restante_atual"] == 236.0
        _assert_untouched(order, 2)

    def test_client_figure_without_remaining_amount_is_refused_too(self, admin_client, admin_user, client_person):
        order = _order(client_person, admin_user, [_entry("e1", 523.0), _entry("e2", 50.0, "parcial")])
        response = _pickup(admin_client, order, "286.00")
        assert response.status_code == 400
        assert response.json()["error"] == STALE_ERROR
        _assert_untouched(order, 2)

    def test_inflated_remaining_amount_is_refused(self, admin_client, admin_user, client_person):
        order = _order(client_person, admin_user, [_entry("e1", 504.5)])  # remaining 304.50
        response = _pickup(admin_client, order, "404.50", remaining_amount="404.50")
        assert response.status_code == 400
        assert "R$ 304,50" in response.json()["error"]
        _assert_untouched(order, 1)

    def test_remaining_is_read_from_the_ledger_not_the_stored_field(self, admin_client, admin_user, client_person):
        # advance_payment left behind (0) by an old write; the ledger holds 523 paid.
        order = _order(client_person, admin_user, [_entry("e1", 523.0)], advance="0")
        response = _pickup(admin_client, order, "809.00", remaining_amount="809.00")
        assert response.status_code == 400
        assert "R$ 286,00" in response.json()["error"]

    def test_exact_current_remaining_goes_through(self, admin_client, admin_user, client_person):
        order = _order(client_person, admin_user, [_entry("e1", 523.0), _entry("e2", 50.0, "parcial")])
        response = _pickup(admin_client, order, "236.00", remaining_amount="236.00")
        assert response.status_code == 200, response.content
        assert response.json()["saldo_pendente"] == 0.0
        order.refresh_from_db()
        assert order.service_order_phase.name == "AGUARDANDO_DEVOLUCAO"
        assert order.advance_payment == Decimal("809.00")
        assert order.remaining_payment == Decimal("0.00")
        assert [e["tipo"] for e in order.payment_details] == ["sinal", "parcial", "restante"]

    def test_already_paid_order_refuses_any_payment(self, admin_client, admin_user, client_person):
        order = _order(client_person, admin_user, [_entry("e1", 809.0)])
        response = _pickup(admin_client, order, "10.00")
        assert response.status_code == 400
        assert "R$ 0,00" in response.json()["error"]
        _assert_untouched(order, 1)

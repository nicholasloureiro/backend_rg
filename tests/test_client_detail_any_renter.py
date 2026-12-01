"""
BDD — the client history opens for anyone who rented, employees included.

Revisão: "Client history page fails for any renter who isn't a CLIENTE (employees who
rented)". An employee who rents through Triagem with their own CPF is the renter (type
ATENDENTE). renter/<id>/ answered, but the page also calls clients/<id>/, which 404'd for
non-CLIENTE, and the page replaced everything with "Erro ao carregar cliente".

Given an employee who is the renter of an order
When the history page reads clients/<id>/
Then 200 with the same summary as a client (read-only), person_type ATENDENTE
And editing them through clients/<id>/update/ is still refused

Given an employee with no orders, or an unknown id
Then clients/<id>/ stays 404
"""

from datetime import date
from decimal import Decimal

import pytest

from service_control.models import ServiceOrder, ServiceOrderPhase


def _rent(renter, employee):
    phase, _ = ServiceOrderPhase.objects.get_or_create(name="PENDENTE")
    return ServiceOrder.objects.create(
        renter=renter,
        employee=employee,
        attendant=employee,
        order_date=date(2026, 11, 20),
        service_order_phase=phase,
        total_value=Decimal("300"),
        service_type="Aluguel",
    )


@pytest.mark.django_db
class TestClientDetailForAnyRenter:
    def test_employee_who_rented_opens(self, admin_client, admin_user, attendant_user):
        _rent(attendant_user, admin_user)
        response = admin_client.get(f"/api/v1/clients/{attendant_user.id}/")
        assert response.status_code == 200, response.content
        body = response.json()
        assert body["id"] == attendant_user.id
        assert body["name"] == attendant_user.name
        assert body["person_type"] == "ATENDENTE"

    def test_history_endpoint_answers_for_them_too(self, attendant_client, admin_user, attendant_user):
        order = _rent(attendant_user, admin_user)
        response = attendant_client.get(f"/api/v1/service-orders/renter/{attendant_user.id}/")
        assert response.status_code == 200
        assert [row["id"] for row in response.json()] == [order.id]

    def test_client_keeps_person_type_cliente(self, admin_client, client_person):
        body = admin_client.get(f"/api/v1/clients/{client_person.id}/").json()
        assert body["person_type"] == "CLIENTE"

    def test_employee_without_orders_is_still_404(self, admin_client, attendant_user):
        assert admin_client.get(f"/api/v1/clients/{attendant_user.id}/").status_code == 404

    def test_still_read_only_for_the_employee_renter(self, admin_client, admin_user, attendant_user):
        _rent(attendant_user, admin_user)
        response = admin_client.put(
            f"/api/v1/clients/{attendant_user.id}/update/", {"nome": "OUTRO NOME"}, format="json"
        )
        assert response.status_code == 403
        attendant_user.refresh_from_db()
        assert attendant_user.name == "ATENDENTE TEST"

"""
BDD — a closed order (FINALIZADO, RECUSADA, CANCELADA) is read-only for everyone but the admin.

Revisão: "Closed orders (FINALIZADO/RECUSADA) can be rewritten by any employee through
the update API; 'read-only for others' exists only in the UI". An attendant's draft set
a FINALIZADO order's total to R$ 1,00 (remaining −378), rewriting a past period's sales.

Given an order in FINALIZADO, RECUSADA or CANCELADA
When a non-admin saves it (strict or draft)
Then 403 with a pt-BR message and nothing changes
When an admin saves it
Then it is saved as before (the phase does not move)
"""

from datetime import date
from decimal import Decimal

import pytest

from service_control.models import ServiceOrder, ServiceOrderPhase

CLOSED = ["FINALIZADO", "RECUSADA", "CANCELADA"]


def _order(client_person, employee, phase_name):
    phase, _ = ServiceOrderPhase.objects.get_or_create(name=phase_name)
    return ServiceOrder.objects.create(
        renter=client_person,
        employee=employee,
        attendant=employee,
        order_date=date(2026, 11, 10),
        service_order_phase=phase,
        total_value=Decimal("379.00"),
        advance_payment=Decimal("379.00"),
        remaining_payment=Decimal("0.00"),
        observations="original",
        service_type="Aluguel",
    )


def _put(client, order, draft):
    suffix = "?draft=true" if draft else ""
    return client.put(
        f"/api/v1/service-orders/{order.id}/update/{suffix}",
        {"ordem_servico": {"pagamento": {"total": 1.00}, "observacoes": "editado pelo atendente"}},
        format="json",
    )


@pytest.mark.django_db
@pytest.mark.parametrize("phase_name", CLOSED)
@pytest.mark.parametrize("draft", [False, True])
def test_non_admin_cannot_rewrite_a_closed_order(attendant_client, attendant_user, client_person, phase_name, draft):
    order = _order(client_person, attendant_user, phase_name)
    response = _put(attendant_client, order, draft)
    assert response.status_code == 403, response.content
    assert response.json()["error"] == (
        "OS finalizada, recusada ou cancelada: só um administrador pode alterar. Peça a um administrador para corrigir."
    )
    order.refresh_from_db()
    assert order.total_value == Decimal("379.00")
    assert order.observations == "original"
    assert order.service_order_phase.name == phase_name


@pytest.mark.django_db
@pytest.mark.parametrize("draft", [False, True])
def test_admin_still_corrects_a_finalized_order(admin_client, admin_user, client_person, draft):
    order = _order(client_person, admin_user, "FINALIZADO")
    response = admin_client.put(
        f"/api/v1/service-orders/{order.id}/update/{'?draft=true' if draft else ''}",
        {"ordem_servico": {"observacoes": "corrigido pelo admin"}},
        format="json",
    )
    assert response.status_code == 200, response.content
    order.refresh_from_db()
    assert order.observations == "corrigido pelo admin"
    assert order.service_order_phase.name == "FINALIZADO"


@pytest.mark.django_db
@pytest.mark.parametrize("draft", [False, True])
def test_non_admin_still_edits_an_open_order(attendant_client, attendant_user, client_person, draft):
    order = _order(client_person, attendant_user, "AGUARDANDO_RETIRADA")
    response = attendant_client.put(
        f"/api/v1/service-orders/{order.id}/update/{'?draft=true' if draft else ''}",
        {"ordem_servico": {"observacoes": "ajuste"}},
        format="json",
    )
    assert response.status_code == 200, response.content
    order.refresh_from_db()
    assert order.observations == "ajuste"

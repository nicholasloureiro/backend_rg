"""
BDD — the OS detail says which phase the order is in.

Revisão (round 2): an order sent to FINALIZADO with "Alterar fase" keeps
data_finalizado empty. Opened by URL (new tab, bookmark, pasted link) the screen
had no list phase and no closing date, so it offered the edit form to an
attendant, and the save then hit the 403 on update.

Given an order moved to FINALIZADO by an admin with change-phase
When an attendant opens its detail
Then the detail carries phase "FINALIZADO", the same phase the update guard reads
"""

from datetime import date
from decimal import Decimal

import pytest

from service_control.models import ServiceOrder, ServiceOrderPhase


def _order(client_person, employee, phase_name):
    phase = ServiceOrderPhase.objects.get_or_create(name=phase_name)[0] if phase_name else None
    return ServiceOrder.objects.create(
        renter=client_person,
        employee=employee,
        attendant=employee,
        order_date=date(2026, 11, 10),
        service_order_phase=phase,
        total_value=Decimal("379.00"),
        advance_payment=Decimal("0.00"),
        remaining_payment=Decimal("379.00"),
        service_type="Aluguel",
    )


@pytest.mark.django_db
def test_change_phase_to_finalizado_shows_in_the_detail(api_client, admin_user, attendant_user, client_person):
    order = _order(client_person, attendant_user, "AGUARDANDO_DEVOLUCAO")
    ServiceOrderPhase.objects.get_or_create(name="FINALIZADO")

    # admin_client e attendant_client são o mesmo APIClient: troca-se o login à mão.
    api_client.force_authenticate(user=admin_user.user)
    moved = api_client.post(
        f"/api/v1/service-orders/{order.id}/change-phase/", {"target_phase": "FINALIZADO"}, format="json"
    )
    assert moved.status_code == 200, moved.content

    api_client.force_authenticate(user=attendant_user.user)
    detail = api_client.get(f"/api/v1/service-orders/{order.id}/")
    assert detail.status_code == 200, detail.content
    body = detail.json()
    # Sem data de fechamento: só a fase diz que a OS está encerrada.
    assert body["data_finalizado"] is None
    assert body["phase"] == "FINALIZADO"


@pytest.mark.django_db
@pytest.mark.parametrize("phase_name", ["PENDENTE", "RECUSADA", "CANCELADA"])
def test_detail_phase_is_the_order_phase(attendant_client, attendant_user, client_person, phase_name):
    order = _order(client_person, attendant_user, phase_name)
    body = attendant_client.get(f"/api/v1/service-orders/{order.id}/").json()
    assert body["phase"] == phase_name


@pytest.mark.django_db
def test_detail_phase_is_null_without_a_phase(attendant_client, attendant_user, client_person):
    order = _order(client_person, attendant_user, None)
    body = attendant_client.get(f"/api/v1/service-orders/{order.id}/").json()
    assert body["phase"] is None

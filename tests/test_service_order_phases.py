"""
Tests for service order phase transitions (see ADR-0003).
"""
import pytest

from accounts.models import PersonType, Person
from service_control.models import ServiceOrder, ServiceOrderPhase


@pytest.mark.django_db
class TestPhaseTransitions:
    @pytest.fixture
    def pending_order(self, attendant_user, client_person):
        phase, _ = ServiceOrderPhase.objects.get_or_create(name="PENDENTE")
        return ServiceOrder.objects.create(
            renter=client_person,
            employee=attendant_user,
            attendant=attendant_user,
            order_date="2026-04-19",
            service_order_phase=phase,
            total_value=500,
            service_type="Aluguel",
        )

    def test_refuse_requires_reason(self, admin_client, pending_order):
        response = admin_client.post(
            f"/api/v1/service-orders/{pending_order.id}/refuse/",
            {},
            format="json",
        )
        # Should fail without a reason
        assert response.status_code in (400, 422)

    def test_change_phase_admin_only(self, attendant_client, pending_order):
        """Non-admins cannot change phase arbitrarily."""
        response = attendant_client.post(
            f"/api/v1/service-orders/{pending_order.id}/change-phase/",
            {"target_phase": "EM_PRODUCAO"},
            format="json",
        )
        assert response.status_code == 403

    @pytest.mark.parametrize("service_type", ["Venda", "Compra"])
    def test_sale_order_goes_to_finalizado_on_mark_retrieved(
        self, admin_client, attendant_user, client_person, service_type
    ):
        """Venda em AGUARDANDO_RETIRADA: a retirada finaliza (venda não tem devolução)."""
        phase, _ = ServiceOrderPhase.objects.get_or_create(name="AGUARDANDO_RETIRADA")
        order = ServiceOrder.objects.create(
            renter=client_person,
            employee=attendant_user,
            attendant=attendant_user,
            order_date="2026-04-19",
            service_order_phase=phase,
            total_value=500,
            advance_payment=500,
            service_type=service_type,
            esta_atrasada=True,
        )
        response = admin_client.post(
            f"/api/v1/service-orders/{order.id}/mark-retrieved/", {}, format="json"
        )
        assert response.status_code == 200, response.content
        order.refresh_from_db()
        assert order.service_order_phase.name == "FINALIZADO"
        assert order.data_finalizado is not None
        assert order.data_retirado is not None
        assert order.esta_atrasada is False

    def test_rental_goes_to_awaiting_return_on_mark_retrieved(
        self, admin_client, attendant_user, client_person
    ):
        phase, _ = ServiceOrderPhase.objects.get_or_create(name="AGUARDANDO_RETIRADA")
        order = ServiceOrder.objects.create(
            renter=client_person,
            employee=attendant_user,
            attendant=attendant_user,
            order_date="2026-04-19",
            service_order_phase=phase,
            total_value=500,
            advance_payment=500,
            service_type="Aluguel",
        )
        response = admin_client.post(
            f"/api/v1/service-orders/{order.id}/mark-retrieved/", {}, format="json"
        )
        assert response.status_code == 200, response.content
        order.refresh_from_db()
        assert order.service_order_phase.name == "AGUARDANDO_DEVOLUCAO"
        assert order.data_finalizado is None

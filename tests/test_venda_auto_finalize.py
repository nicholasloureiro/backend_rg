"""
Fluxo da venda (Venda/Compra): salvar a OS completa não finaliza mais.

Dado uma OS de venda PENDENTE
Quando a OS é salva por completo (não rascunho)
Então ela vai para AGUARDANDO_RETIRADA, sem data_finalizado, data_retirado ou
     data_devolvido — a peça ainda não saiu da loja — e segue no evento
E quando o cliente retira (mark-retrieved) a OS é finalizada, sem passar por
     AGUARDANDO_DEVOLUCAO (venda não tem devolução)
"""
from datetime import date
from decimal import Decimal

import pytest

from service_control.models import Event, ServiceOrder, ServiceOrderPhase


@pytest.fixture
def pending_venda(db, client_person, admin_user):
    pendente, _ = ServiceOrderPhase.objects.get_or_create(name="PENDENTE")
    return ServiceOrder.objects.create(
        renter=client_person,
        employee=admin_user,
        attendant=admin_user,
        order_date=date.today(),
        service_order_phase=pendente,
        total_value=Decimal("300.00"),
        service_type="Venda",
        purchase=True,
    )


def _full_payload(modalidade="Venda", **ordem_servico):
    return {
        "ordem_servico": {
            "modalidade": modalidade,
            "itens": [
                {"tipo": "paleto", "numero": "38", "cor": "preto", "marca": "", "venda": True}
            ],
            "pagamento": {
                "total": 300.0,
                "sinal": {
                    "total": 300.0,
                    "pagamentos": [{"amount": 300.0, "forma_pagamento": "PIX"}],
                },
                "restante": 0.0,
            },
            **ordem_servico,
        },
        "cliente": {"nome": "CLIENTE TESTE", "cpf": "52998224725", "is_infant": False},
    }


@pytest.mark.django_db
class TestVendaFlow:
    @pytest.mark.parametrize("modalidade", ["Venda", "Compra"])
    def test_full_save_goes_to_awaiting_pickup(self, admin_client, pending_venda, modalidade):
        pending_venda.service_type = modalidade
        pending_venda.save()
        response = admin_client.put(
            f"/api/v1/service-orders/{pending_venda.id}/update/",
            _full_payload(modalidade),
            format="json",
        )
        assert response.status_code == 200, response.content

        pending_venda.refresh_from_db()
        assert pending_venda.service_order_phase.name == "AGUARDANDO_RETIRADA"
        assert pending_venda.data_finalizado is None
        assert pending_venda.data_retirado is None
        assert pending_venda.data_devolvido is None

    def test_draft_save_keeps_the_phase(self, admin_client, pending_venda):
        response = admin_client.put(
            f"/api/v1/service-orders/{pending_venda.id}/update/?draft=true",
            _full_payload(),
            format="json",
        )
        assert response.status_code == 200, response.content
        pending_venda.refresh_from_db()
        assert pending_venda.service_order_phase.name == "PENDENTE"

    def test_sale_keeps_its_event(self, admin_client, pending_venda):
        evento = Event.objects.create(name="CASAMENTO", event_date=date.today())
        response = admin_client.put(
            f"/api/v1/service-orders/{pending_venda.id}/update/",
            _full_payload(event_id=evento.id),
            format="json",
        )
        assert response.status_code == 200, response.content
        pending_venda.refresh_from_db()
        assert pending_venda.event_id == evento.id

    def test_pickup_finalizes_the_sale(self, admin_client, pending_venda):
        admin_client.put(
            f"/api/v1/service-orders/{pending_venda.id}/update/",
            _full_payload(),
            format="json",
        )
        response = admin_client.post(
            f"/api/v1/service-orders/{pending_venda.id}/mark-retrieved/", {}, format="json"
        )
        assert response.status_code == 200, response.content
        pending_venda.refresh_from_db()
        assert pending_venda.service_order_phase.name == "FINALIZADO"
        assert pending_venda.data_finalizado == date.today()
        assert pending_venda.data_retirado is not None

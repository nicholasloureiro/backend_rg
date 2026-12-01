"""
CANCELADA em todas as listas de fase.

Dado uma OS CANCELADA (venda desfeita com dinheiro retido)
Quando as abas, contagens, eventos, histórico do cliente, dashboard e planilha a leem
Então ela aparece na sua própria aba, conta como venda fechada, não prende evento aberto
E sair de CANCELADA (change-phase / return-to-pending) devolve o total original
"""
from datetime import date, timedelta
from decimal import Decimal

import pytest

from service_control.models import Event, RefusalReason, ServiceOrder, ServiceOrderPhase


def _phase(name):
    phase, _ = ServiceOrderPhase.objects.get_or_create(name=name)
    return phase


@pytest.fixture
def phases(db):
    for name in (
        "PENDENTE",
        "EM_PRODUCAO",
        "AGUARDANDO_RETIRADA",
        "AGUARDANDO_DEVOLUCAO",
        "ATRASADO",
        "RECUSADA",
        "FINALIZADO",
        "CANCELADA",
    ):
        _phase(name)


@pytest.fixture
def cancelled(phases, attendant_user, client_person):
    reason = RefusalReason.objects.create(name="DESISTÊNCIA", kind="CANCELAMENTO")
    return ServiceOrder.objects.create(
        renter=client_person,
        employee=attendant_user,
        attendant=attendant_user,
        order_date=date.today() - timedelta(days=3),
        service_order_phase=_phase("CANCELADA"),
        total_value=Decimal("200.00"),
        total_value_original=Decimal("400.00"),
        advance_payment=Decimal("200.00"),
        payment_details=[{"id": "a", "amount": 200.0, "tipo": "sinal", "forma_pagamento": "pix",
                          "data": f"{date.today() - timedelta(days=3)}T10:00:00-03:00"}],
        data_cancelamento=date.today(),
        multa_cancelamento=Decimal("0"),
        justification_reason=reason,
        justification_refusal="desistiu",
        service_type="Aluguel",
    )


@pytest.mark.django_db
class TestCanceladaTab:
    def test_phase_counts_has_cancelada(self, admin_client, cancelled):
        body = admin_client.get("/api/v1/service-orders/phase-counts/").json()
        assert body["CANCELADA"] == 1
        assert body["RECUSADA"] == 0

    def test_v2_list_and_filter_date(self, admin_client, cancelled):
        url = "/api/v1/service-orders/v2/phase/CANCELADA/"
        body = admin_client.get(url).json()
        assert [r["id"] for r in body["results"]] == [cancelled.id]
        row = body["results"][0]
        assert row["data_cancelamento"] == str(date.today())
        assert float(row["total_value_original"]) == 400.0

        hit = admin_client.get(f"{url}?filter_date={date.today()}").json()
        assert hit["count"] == 1
        miss = admin_client.get(f"{url}?filter_date={cancelled.order_date}").json()
        assert miss["count"] == 0

    def test_client_history_shows_cancellation(self, admin_client, cancelled, client_person):
        body = admin_client.get(f"/api/v1/service-orders/renter/{client_person.id}/").json()
        row = next(r for r in body if r["id"] == cancelled.id)
        assert row["phase"] == "CANCELADA"
        assert row["data_cancelamento"] == str(date.today())
        assert float(row["total_value_original"]) == 400.0

    def test_detail_shows_cancellation_fields(self, admin_client, cancelled):
        body = admin_client.get(f"/api/v1/service-orders/{cancelled.id}/").json()
        assert body["data_cancelamento"] == str(date.today())
        assert float(body["total_value_original"]) == 400.0
        assert float(body["multa_cancelamento"]) == 0.0


@pytest.mark.django_db
class TestCanceladaEvents:
    def test_open_events_exclude_cancelled_orders(self, admin_client, cancelled):
        event = Event.objects.create(name="CASAMENTO", event_date=date.today() + timedelta(days=5))
        cancelled.event = event
        cancelled.save()
        body = admin_client.get("/api/v1/events/open/").json()
        assert event.id not in [e["id"] for e in body]

    def test_past_event_with_finished_and_cancelled_is_finalizado(
        self, admin_client, cancelled, attendant_user, client_person
    ):
        event = Event.objects.create(name="FORMATURA", event_date=date.today() - timedelta(days=5))
        cancelled.event = event
        cancelled.save()
        ServiceOrder.objects.create(
            renter=client_person,
            employee=attendant_user,
            order_date=date.today() - timedelta(days=20),
            service_order_phase=_phase("FINALIZADO"),
            total_value=Decimal("300"),
            event=event,
        )
        listing = admin_client.get(
            "/api/v1/events/list-with-status/?include_finalized=true"
        ).json()
        row = next(e for e in listing["events"] if e["id"] == event.id)
        assert row["status"] == "FINALIZADO"
        detail = admin_client.get(f"/api/v1/events/{event.id}/detail/").json()
        assert detail["status"] == "FINALIZADO"


@pytest.mark.django_db
class TestLeavingCancelada:
    def test_change_phase_restores_total(self, admin_client, cancelled):
        response = admin_client.post(
            f"/api/v1/service-orders/{cancelled.id}/change-phase/",
            {"target_phase": "AGUARDANDO_RETIRADA"},
            format="json",
        )
        assert response.status_code == 200, response.json()
        cancelled.refresh_from_db()
        assert cancelled.service_order_phase.name == "AGUARDANDO_RETIRADA"
        assert cancelled.total_value == Decimal("400.00")
        assert cancelled.total_value_original is None
        assert cancelled.data_cancelamento is None
        assert cancelled.multa_cancelamento is None
        assert cancelled.remaining_payment == Decimal("200.00")

    def test_change_phase_into_cancelada_is_400(self, admin_client, phases, attendant_user, client_person):
        order = ServiceOrder.objects.create(
            renter=client_person,
            order_date=date.today(),
            service_order_phase=_phase("EM_PRODUCAO"),
            total_value=Decimal("100"),
        )
        response = admin_client.post(
            f"/api/v1/service-orders/{order.id}/change-phase/",
            {"target_phase": "CANCELADA"},
            format="json",
        )
        assert response.status_code == 400
        order.refresh_from_db()
        assert order.service_order_phase.name == "EM_PRODUCAO"

    def test_return_to_pending_restores_total_without_redating(self, admin_client, cancelled):
        old_order_date = cancelled.order_date
        response = admin_client.post(
            f"/api/v1/service-orders/{cancelled.id}/return-to-pending/"
        )
        assert response.status_code == 200, response.json()
        cancelled.refresh_from_db()
        assert cancelled.service_order_phase.name == "PENDENTE"
        assert cancelled.total_value == Decimal("400.00")
        assert cancelled.total_value_original is None
        assert cancelled.data_cancelamento is None
        assert cancelled.justification_reason is None
        assert cancelled.order_date == old_order_date
        assert cancelled.data_resgate is None

    def test_full_update_keeps_cancelada(self, admin_client, cancelled):
        payload = {
            "ordem_servico": {
                "modalidade": "Aluguel",
                "itens": [{"tipo": "paleto", "numero": "38", "cor": "preto", "marca": ""}],
                "pagamento": {
                    "total": 200.0,
                    "sinal": {
                        "total": 200.0,
                        "pagamentos": [{"id": "a", "amount": 200.0, "forma_pagamento": "pix"}],
                    },
                    "restante": 0.0,
                },
            },
            "cliente": {"nome": "CLIENTE TESTE", "cpf": "52998224725", "is_infant": False},
        }
        response = admin_client.put(
            f"/api/v1/service-orders/{cancelled.id}/update/", payload, format="json"
        )
        assert response.status_code == 200, response.content
        cancelled.refresh_from_db()
        assert cancelled.service_order_phase.name == "CANCELADA"


@pytest.mark.django_db
class TestCanceladaCountsAsSold:
    def test_dashboard_counts_cancelled_as_closed(self, admin_client, cancelled):
        start = cancelled.order_date.isoformat()
        body = admin_client.get(
            f"/api/v1/service-orders/dashboard/?data_inicio={start}&data_fim={date.today()}"
        ).json()
        kpis = body["data"]["kpis"]
        assert kpis["atendimentos_fechados"] == 1
        assert float(kpis["total_vendido"]) == 200.0

    def test_planilha_counts_cancelled_as_sold(self, admin_client, cancelled):
        start = cancelled.order_date.isoformat()
        body = admin_client.get(
            f"/api/v1/service-orders/planilha/?start_date={start}&end_date={date.today()}"
        ).json()
        assert float(body["totals"]["total_vendido"]) == 200.0
        row = next(r for r in body["results"] if r["numero_os"] == cancelled.id)
        assert row["fechamento"] == "SIM"

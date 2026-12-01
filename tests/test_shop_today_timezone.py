"""O "hoje" da loja é o dia de São Paulo, não o do relógio do servidor.

O container roda em UTC: entre 21h e meia-noite de São Paulo, date.today() já é o
dia seguinte. Os lançamentos agora são gravados no fuso de São Paulo, então um
painel que usa date.today() mostra "recebido hoje" zerado a noite toda e, no
último dia do mês, o período padrão vira o mês seguinte (vazio).
"""
from datetime import date, datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest
from django.utils import timezone

from service_control import api_views
from service_control.models import ServiceOrder, ServiceOrderPhase

# 30/11/2026 23:30 em São Paulo = 01/12/2026 02:30 UTC.
INSTANT = datetime(2026, 12, 1, 2, 30, tzinfo=ZoneInfo("UTC"))


class UtcContainerDate(date):
    """date.today() de um servidor em UTC naquele instante."""

    @classmethod
    def today(cls):
        return cls(2026, 12, 1)


@pytest.fixture
def evening_in_sao_paulo(monkeypatch):
    monkeypatch.setattr(timezone, "now", lambda: INSTANT)
    monkeypatch.setattr(api_views, "date", UtcContainerDate)


@pytest.mark.django_db
def test_dashboard_today_is_sao_paulo_day(admin_client, client_person, evening_in_sao_paulo):
    phase, _ = ServiceOrderPhase.objects.get_or_create(name="EM_PRODUCAO")
    ServiceOrder.objects.create(
        renter=client_person,
        service_order_phase=phase,
        order_date=date(2026, 11, 30),
        total_value=Decimal("500"),
        advance_payment=Decimal("200"),
        payment_details=[
            {
                "id": "e1",
                "amount": 200,
                "forma_pagamento": "pix",
                "tipo": "sinal",
                "data": "2026-11-30T20:00:00-03:00",
            }
        ],
    )

    response = admin_client.get("/api/v1/service-orders/dashboard/")

    assert response.status_code == 200, response.content
    data = response.json()["data"]
    assert data["periodo"] == {"data_inicio": "2026-11-01", "data_fim": "2026-11-30"}
    assert data["resultados"]["dia"]["total_recebido"] == 200.0
    assert data["kpis"]["total_recebido"] == 200.0
    assert data["os_do_dia"]["total_do_dia"] == 1


@pytest.mark.django_db
def test_refusal_is_dated_on_sao_paulo_day(admin_client, client_person, evening_in_sao_paulo):
    from service_control.models import RefusalReason

    phase, _ = ServiceOrderPhase.objects.get_or_create(name="PENDENTE")
    reason = RefusalReason.objects.create(name="PREÇO", kind="RECUSA")
    order = ServiceOrder.objects.create(
        renter=client_person,
        service_order_phase=phase,
        order_date=date(2026, 11, 30),
        total_value=Decimal("500"),
    )

    response = admin_client.post(
        f"/api/v1/service-orders/{order.id}/refuse/",
        {"justification_reason_id": reason.id},
        format="json",
    )

    assert response.status_code == 200, response.content
    order.refresh_from_db()
    assert order.data_recusa == date(2026, 11, 30)

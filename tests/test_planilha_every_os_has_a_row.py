"""
BDD — every OS counted in the Planilha header has its own row in that period.

Revisão: "An OS whose sinal is paid after its order date vanishes from its own day in
the Planilha but stays in that day's Total de OS / Total vendido". Common flow: the
client is attended on day D (triage opens the OS on D) and pays the sinal on a later day.
D's sheet counted the OS in Total de OS, Fechadas and Total vendido but showed no row
for it, so the rows never added up to the header ("nunca bate").

Given an OS opened on 28/11 whose only payment (sinal R$ 200) is dated 01/12
When the Planilha of 28/11 is read
Then it has one attendance row for that OS (tipo "atendimento", valor 0, not payment-only,
     Total da venda R$ 700), and Total recebido stays 0
When the Planilha of 01/12 is read
Then the sinal is a payment-only row of R$ 200 and the OS is not counted there

Given any period
Then the attendance rows (non-virtual, not payment-only) name exactly total_os orders
"""

from datetime import date
from decimal import Decimal

import pytest

from service_control.models import ServiceOrder, ServiceOrderPhase

URL = "/api/v1/service-orders/planilha/"


def _phase(name):
    return ServiceOrderPhase.objects.get_or_create(name=name)[0]


def _pay(id_, amount, tipo, day):
    return {"id": id_, "amount": amount, "forma_pagamento": "pix", "tipo": tipo, "data": f"{day}T10:00:00-03:00"}


@pytest.fixture
def os_paga_depois(db, client_person, admin_user):
    return ServiceOrder.objects.create(
        renter=client_person,
        employee=admin_user,
        attendant=admin_user,
        order_date=date(2026, 11, 28),
        service_order_phase=_phase("EM_PRODUCAO"),
        total_value=Decimal("700"),
        advance_payment=Decimal("200"),
        payment_details=[_pay("s1", 200.0, "sinal", "2026-12-01")],
        payment_method="pix",
        service_type="Aluguel",
    )


def _sheet(client, start, end):
    response = client.get(f"{URL}?start_date={start}&end_date={end}&page_size=200")
    assert response.status_code == 200, response.content
    return response.json()


def _attendance_os(body):
    return {r["numero_os"] for r in body["results"] if r["fase"] != "VIRTUAL" and not r["is_payment_only"]}


@pytest.mark.django_db
class TestOrderPaidLater:
    def test_order_day_shows_the_attendance_row(self, admin_client, os_paga_depois):
        body = _sheet(admin_client, "2026-11-28", "2026-11-28")
        rows = [r for r in body["results"] if r["numero_os"] == os_paga_depois.id]
        assert len(rows) == 1, body["results"]
        row = rows[0]
        assert row["tipo"] == "atendimento"
        assert row["valor"] == 0
        assert row["data"] == "2026-11-28"
        assert row["is_payment_only"] is False
        assert row["valor_total_venda"] == 700.0
        assert row["fechamento"] == "SIM"
        assert body["totals"]["total_os"] == 1
        assert body["totals"]["total_vendido"] == 700.0
        assert body["totals"]["total_recebido"] == 0.0

    def test_payment_day_keeps_the_sinal_as_payment_only(self, admin_client, os_paga_depois):
        body = _sheet(admin_client, "2026-12-01", "2026-12-01")
        rows = [r for r in body["results"] if r["numero_os"] == os_paga_depois.id]
        assert [(r["tipo"], r["valor"], r["is_payment_only"]) for r in rows] == [("sinal", 200.0, True)]
        assert body["totals"]["total_os"] == 0
        assert body["totals"]["total_recebido"] == 200.0

    def test_whole_range_has_one_attendance_row_and_the_sinal(self, admin_client, os_paga_depois):
        body = _sheet(admin_client, "2026-11-28", "2026-12-01")
        rows = [r for r in body["results"] if r["numero_os"] == os_paga_depois.id]
        assert sorted((r["tipo"], r["is_payment_only"]) for r in rows) == [("sinal", False)]
        assert body["totals"]["total_recebido"] == 200.0

    def test_only_a_later_partial_in_range_still_gets_the_attendance_row(self, admin_client, client_person, admin_user):
        order = ServiceOrder.objects.create(
            renter=client_person,
            employee=admin_user,
            attendant=admin_user,
            order_date=date(2026, 11, 20),
            service_order_phase=_phase("AGUARDANDO_RETIRADA"),
            total_value=Decimal("500"),
            advance_payment=Decimal("300"),
            payment_details=[_pay("s1", 200.0, "sinal", "2026-11-10"), _pay("p1", 100.0, "parcial", "2026-11-20")],
            service_type="Aluguel",
        )
        body = _sheet(admin_client, "2026-11-20", "2026-11-20")
        rows = sorted(
            (r["tipo"], r["valor"], r["is_payment_only"]) for r in body["results"] if r["numero_os"] == order.id
        )
        assert rows == [("atendimento", 0, False), ("parcial", 100.0, True)]
        assert body["totals"]["total_recebido"] == 100.0


@pytest.mark.django_db
def test_attendance_rows_match_total_os(admin_client, client_person, admin_user, os_paga_depois):
    base = {"renter": client_person, "employee": admin_user, "attendant": admin_user, "service_type": "Aluguel"}
    ServiceOrder.objects.create(
        order_date=date(2026, 11, 28), service_order_phase=_phase("PENDENTE"), total_value=Decimal("90"), **base
    )
    ServiceOrder.objects.create(
        order_date=date(2026, 11, 28),
        service_order_phase=_phase("AGUARDANDO_RETIRADA"),
        total_value=Decimal("400"),
        advance_payment=Decimal("100"),
        payment_details=[_pay("x1", 100.0, "sinal", "2026-11-28")],
        **base,
    )
    ServiceOrder.objects.create(
        client_name="AVULSO",
        is_virtual=True,
        order_date=date(2026, 11, 28),
        service_order_phase=_phase("FINALIZADO"),
        total_value=Decimal("40"),
        advance_payment=Decimal("40"),
        payment_details=[_pay("v1", 40.0, "sinal", "2026-11-28")],
    )
    for start, end in (("2026-11-28", "2026-11-28"), ("2026-11-01", "2026-11-30"), ("2026-11-28", "2026-12-01")):
        body = _sheet(admin_client, start, end)
        assert len(_attendance_os(body)) == body["totals"]["total_os"], (start, end, body["results"])

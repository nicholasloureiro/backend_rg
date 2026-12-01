"""
Planilha: marcações de cada linha e totais pela regra única.

Dado OS do período, OS antiga paga no período, lançamento avulso e venda cancelada
Quando a planilha é consultada
Então cada linha diz se é só pagamento (avulso, parcela ou sinal de OS fora do período),
     se tem prova, as parcelas, se a OS foi cancelada e a forma canônica; e os totais de
     OS vêm das OS do período, não das linhas de pagamento
"""
from datetime import date, timedelta
from decimal import Decimal

import pytest

from service_control.models import ServiceOrder, ServiceOrderPhase

URL = "/api/v1/service-orders/planilha/"


def _phase(name):
    return ServiceOrderPhase.objects.get_or_create(name=name)[0]


def _pay(id_, amount, forma, tipo, day, **extra):
    return {"id": id_, "amount": amount, "forma_pagamento": forma, "tipo": tipo,
            "data": f"{day}T10:00:00-03:00", **extra}


@pytest.fixture
def linhas(db, client_person, admin_user):
    today = date.today()
    inicio = today - timedelta(days=3)
    base = {"renter": client_person, "employee": admin_user, "attendant": admin_user}
    no_periodo = ServiceOrder.objects.create(
        order_date=inicio, service_order_phase=_phase("AGUARDANDO_RETIRADA"),
        total_value=Decimal("500"), prova_date=today + timedelta(days=2),
        payment_details=[
            _pay("a-s", 200, "PIX", "sinal", inicio),
            _pay("a-p", 150, "Cartão de Crédito", "parcial", today, parcelas=3),
        ],
        **base,
    )
    antiga = ServiceOrder.objects.create(
        order_date=today - timedelta(days=10), service_order_phase=_phase("EM_PRODUCAO"),
        total_value=Decimal("300"),
        payment_details=[_pay("b-s", 100, "dinheiro", "sinal", today)],
        **base,
    )
    ServiceOrder.objects.create(
        client_name="AVULSO", is_virtual=True, order_date=today,
        service_order_phase=_phase("FINALIZADO"), total_value=Decimal("40"),
        advance_payment=Decimal("40"),
        payment_details=[_pay("c-s", 40, "pix", "sinal", today)],
    )
    cancelada = ServiceOrder.objects.create(
        order_date=today, service_order_phase=_phase("CANCELADA"), total_value=Decimal("60"),
        payment_details=[_pay("d-s", 60, "pix", "sinal", today)],
        **base,
    )
    pendente = ServiceOrder.objects.create(
        order_date=today, service_order_phase=_phase("PENDENTE"), total_value=Decimal("90"),
        **base,
    )
    return {"inicio": inicio, "fim": today, "no_periodo": no_periodo, "antiga": antiga,
            "cancelada": cancelada, "pendente": pendente}


def _rows(client, linhas):
    resp = client.get(
        f"{URL}?start_date={linhas['inicio']}&end_date={linhas['fim']}&page_size=100"
    )
    assert resp.status_code == 200, resp.json()
    return resp.json()


def test_row_flags(admin_client, linhas):
    body = _rows(admin_client, linhas)
    by_key = {(r["numero_os"], r["tipo"]): r for r in body["results"]}

    sinal = by_key[(linhas["no_periodo"].id, "sinal")]
    assert sinal["is_payment_only"] is False
    assert sinal["forma_pgto"] == "pix"
    assert sinal["tem_prova"] is True
    assert sinal["data_prova"] == (linhas["fim"] + timedelta(days=2)).isoformat()
    assert sinal["cancelada"] is False

    parcial = by_key[(linhas["no_periodo"].id, "parcial")]
    assert parcial["is_payment_only"] is True
    assert parcial["forma_pgto"] == "credito"
    assert parcial["parcelas"] == 3

    # Sinal de OS aberta fora do período: só pagamento, não é atendimento do período.
    assert by_key[(linhas["antiga"].id, "sinal")]["is_payment_only"] is True

    virtual = [r for r in body["results"] if r["fase"] == "VIRTUAL"]
    assert len(virtual) == 1 and virtual[0]["is_payment_only"] is True

    assert by_key[(linhas["cancelada"].id, "sinal")]["cancelada"] is True

    pendente = by_key[(linhas["pendente"].id, "sinal")]
    assert pendente["valor"] == 0 and pendente["is_payment_only"] is False
    assert pendente["tem_prova"] is False and pendente["data_prova"] is None


def test_totals_come_from_orders_of_the_period(admin_client, linhas):
    totals = _rows(admin_client, linhas)["totals"]
    # OS do período: no_periodo, cancelada, pendente (a antiga e o avulso ficam fora).
    assert totals["total_os"] == 3
    assert totals["total_fechadas"] == 2  # aguardando retirada + cancelada
    assert totals["total_lancamentos_avulsos"] == 1
    assert totals["total_recebido"] == 200 + 150 + 100 + 40 + 60
    assert totals["total_voucher"] == 0
    assert totals["total_vendido"] == 560.0

"""
Painel, Planilha e Financeiro contam o mesmo dinheiro e as mesmas OS.

Dado um dia com lançamento avulso, OS antiga paga hoje, venda cancelada com estorno
     e voucher, pagamento com voucher e OS pendente com sinal
Quando os três relatórios são consultados para o mesmo dia, sem filtros
Então o total recebido é o mesmo nos três (estorno negativo, voucher fora do caixa
     e informado à parte) e o total de OS da Planilha é o total de atendimentos do Painel
"""
from datetime import date, timedelta
from decimal import Decimal

import pytest

from service_control.models import RefusalReason, ServiceOrder, ServiceOrderPhase, Voucher
from service_control.vouchers import add_months


def _phase(name):
    return ServiceOrderPhase.objects.get_or_create(name=name)[0]


def _entry(id_, amount, forma, tipo, day, hour="10:00:00"):
    return {"id": id_, "amount": amount, "forma_pagamento": forma, "tipo": tipo,
            "data": f"{day}T{hour}-03:00"}


@pytest.fixture
def dia(db, admin_client, admin_user, client_person):
    today = date.today()
    base = {"employee": admin_user, "attendant": admin_user, "renter": client_person,
            "service_type": "Aluguel", "came_from": "INSTAGRAM", "renter_role": "NOIVO"}

    # Lançamento avulso (OS virtual) de 50 no PIX.
    resp = admin_client.post(
        "/api/v1/service-orders/virtual/",
        {"client_name": "AVULSO", "total_value": 50,
         "sinal": {"amount": 50, "forma_pagamento": "PIX"}},
        format="json",
    )
    assert resp.status_code in (200, 201), resp.json()

    # OS de 20 dias atrás, sinal naquele dia, restante pago hoje (200 no crédito).
    ServiceOrder.objects.create(
        order_date=today - timedelta(days=20), service_order_phase=_phase("FINALIZADO"),
        total_value=Decimal("300"), advance_payment=Decimal("300"),
        payment_details=[
            _entry("old-s", 100, "pix", "sinal", today - timedelta(days=20)),
            _entry("old-r", 200, "Cartão de Crédito", "restante", today),
        ],
        **base,
    )

    # Venda de hoje cancelada: pagou 300, estorno de 100, voucher de 200.
    vendida = ServiceOrder.objects.create(
        order_date=today, service_order_phase=_phase("AGUARDANDO_RETIRADA"),
        total_value=Decimal("500"), advance_payment=Decimal("300"),
        payment_details=[_entry("canc-s", 300, "pix", "sinal", today)],
        payment_method="pix",
        **base,
    )
    reason = RefusalReason.objects.create(name="DESISTÊNCIA", kind="CANCELAMENTO")
    resp = admin_client.post(
        f"/api/v1/service-orders/{vendida.id}/cancel/",
        {"reason_id": reason.id, "estorno": {"amount": 100, "forma_pagamento": "pix"}},
        format="json",
    )
    assert resp.status_code == 200, resp.json()
    assert resp.json()["voucher"]["amount"] == 200.0

    # OS de hoje paga com voucher (150) + dinheiro (250).
    voucher = Voucher.objects.create(
        code="VCAGREE1", client=client_person, client_name=client_person.name,
        origin="MANUAL", amount=Decimal("150"), balance=Decimal("150"),
        expires_at=add_months(today, 12),
    )
    com_voucher = ServiceOrder.objects.create(
        order_date=today, service_order_phase=_phase("EM_PRODUCAO"),
        total_value=Decimal("400"), advance_payment=Decimal("0"), **base,
    )
    resp = admin_client.post(
        f"/api/v1/service-orders/{com_voucher.id}/add-payment/",
        {"payments": [
            {"amount": 150, "forma_pagamento": "voucher", "voucher_id": voucher.id},
            {"amount": 250, "forma_pagamento": "dinheiro"},
        ]},
        format="json",
    )
    assert resp.status_code == 200, resp.json()

    # PENDENTE com sinal de 80 e RECUSADA sem dinheiro.
    ServiceOrder.objects.create(
        order_date=today, service_order_phase=_phase("PENDENTE"),
        total_value=Decimal("200"), advance_payment=Decimal("80"),
        payment_details=[_entry("pend-s", 80, "pix", "sinal", today)],
        **base,
    )
    ServiceOrder.objects.create(
        order_date=today, service_order_phase=_phase("RECUSADA"),
        total_value=Decimal("150"), **base,
    )
    return today


# 50 avulso + 200 restante + 300 sinal − 100 estorno + 250 dinheiro + 80 sinal pendente
RECEBIDO = 780.0
VOUCHER = 150.0
ATENDIMENTOS = 4  # cancelada, com voucher, pendente, recusada (virtual e antiga fora)


def test_three_reports_agree(admin_client, dia):
    today = dia.isoformat()

    painel = admin_client.get(
        f"/api/v1/service-orders/dashboard/?data_inicio={today}&data_fim={today}"
    ).json()["data"]
    planilha = admin_client.get(
        f"/api/v1/service-orders/planilha/?start_date={today}&end_date={today}&page_size=500"
    ).json()
    financeiro = admin_client.get(
        f"/api/v1/service-orders/finance/?start_date={today}&end_date={today}&page_size=500"
    ).json()

    assert painel["kpis"]["total_recebido"] == RECEBIDO
    assert float(planilha["totals"]["total_recebido"]) == RECEBIDO
    assert float(financeiro["total_amount"]) == RECEBIDO

    assert painel["kpis"]["total_voucher_utilizado"] == VOUCHER
    assert float(planilha["totals"]["total_voucher"]) == VOUCHER
    assert float(financeiro["total_voucher"]) == VOUCHER

    assert painel["kpis"]["total_atendimentos"] == ATENDIMENTOS
    assert planilha["totals"]["total_os"] == ATENDIMENTOS
    assert planilha["totals"]["total_lancamentos_avulsos"] == 1

    # O resultado do dia (bloco legado) usa a mesma regra.
    assert painel["resultados"]["dia"]["total_recebido"] == RECEBIDO

    # Fechados (venda cancelada conta), vendido e conversão também batem.
    assert painel["kpis"]["atendimentos_fechados"] == planilha["totals"]["total_fechadas"] == 2
    assert painel["kpis"]["total_vendido"] == float(planilha["totals"]["total_vendido"]) == 600.0
    assert painel["kpis"]["atendimentos_cancelados"] == 1


def test_voucher_rows_are_flagged_non_cash(admin_client, dia):
    today = dia.isoformat()
    financeiro = admin_client.get(
        f"/api/v1/service-orders/finance/?start_date={today}&end_date={today}&page_size=500"
    ).json()
    vouchers = [t for t in financeiro["transactions"] if t["payment_method"] == "voucher"]
    assert len(vouchers) == 1 and vouchers[0]["is_non_cash"] is True
    assert all(t["is_non_cash"] is False for t in financeiro["transactions"]
               if t["payment_method"] != "voucher")
    cancelada = [t for t in financeiro["transactions"] if t["order_cancelled"]]
    assert {t["transaction_type"] for t in cancelada} == {"sinal", "estorno"}


def test_dashboard_daily_series_sums_to_kpis(admin_client, dia):
    today = dia.isoformat()
    painel = admin_client.get(
        f"/api/v1/service-orders/dashboard/?data_inicio={today}&data_fim={today}"
    ).json()["data"]
    pontos = [p for p in painel["serie_diaria"]["pontos"] if p["no_periodo"]]
    assert sum(p["total_recebido"] for p in pontos) == painel["kpis"]["total_recebido"]
    assert sum(p["total_vendido"] for p in pontos) == painel["kpis"]["total_vendido"]
    assert (
        sum(p["atendimentos_fechados"] for p in pontos) == painel["kpis"]["atendimentos_fechados"]
    )

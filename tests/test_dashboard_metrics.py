"""
Painel: indicadores novos e as listas que o redesenho do painel lê.

Dado OS fechadas, recusadas, canceladas e em aberto, com pagamentos em formas diferentes
Quando o painel é consultado para um período (com ou sem filtros)
Então os desfechos somam o total de atendimentos, o ticket médio segue a regra única,
     os motivos de não fechamento e de cancelamento respeitam os filtros, a forma de
     pagamento filtra pelo livro (chave canônica), a série diária e o comparativo usam
     as mesmas definições dos KPIs, e a agenda traz as listas por trás das contagens
"""
from datetime import date, timedelta
from decimal import Decimal

import pytest

from service_control.models import Event, RefusalReason, ServiceOrder, ServiceOrderPhase

URL = "/api/v1/service-orders/dashboard/"


def _phase(name):
    return ServiceOrderPhase.objects.get_or_create(name=name)[0]


def _pay(amount, forma, day, tipo="sinal"):
    return {"id": f"{forma}-{amount}-{day}", "amount": amount, "forma_pagamento": forma,
            "tipo": tipo, "data": f"{day}T10:00:00-03:00"}


@pytest.fixture
def periodo(db, client_person, admin_user, attendant_user):
    today = date.today()
    preco = RefusalReason.objects.create(name="PREÇO", kind="RECUSA")
    evento = RefusalReason.objects.create(name="CANCELAMENTO DO EVENTO", kind="CANCELAMENTO")

    def os_(phase, total, service_type="Aluguel", employee=admin_user, **extra):
        return ServiceOrder.objects.create(
            renter=client_person, employee=employee, attendant=employee,
            order_date=extra.pop("order_date", today), service_order_phase=_phase(phase),
            total_value=Decimal(total), service_type=service_type,
            came_from=extra.pop("came_from", "INSTAGRAM"), renter_role="NOIVO", **extra,
        )

    os_("FINALIZADO", "400", payment_details=[_pay(400, "pix", today)])
    os_("EM_PRODUCAO", "600", service_type="Venda", payment_details=[_pay(600, "credito", today)])
    os_("AGUARDANDO_RETIRADA", "300", service_type="Compra",
        payment_details=[_pay(100, "Cartão de Crédito", today)])
    os_("AGUARDANDO_RETIRADA", "200", service_type="Aluguel + Venda",
        payment_details=[_pay(200, "dinheiro", today)])
    # Parceria com total zero: fechada, mas fora do ticket médio.
    os_("EM_PRODUCAO", "0", is_partnership=True, partnership_type="PARCERIA")
    os_("CANCELADA", "150", justification_reason=evento, data_cancelamento=today,
        payment_details=[_pay(150, "pix", today)])
    os_("RECUSADA", "250", justification_reason=preco, data_recusa=today)
    os_("RECUSADA", "250", employee=attendant_user, came_from="GOOGLE",
        justification_refusal="Cliente não retirou o produto", data_recusa=today)
    os_("PENDENTE", "100")
    # Serviço sem tipo: fechada, vai para OUTROS no gráfico aluguel × venda.
    os_("FINALIZADO", "50", service_type=None)
    return today


def _get(client, today, **params):
    query = "&".join(f"{k}={v}" for k, v in {"data_inicio": today, "data_fim": today,
                                              **params}.items())
    resp = client.get(f"{URL}?{query}")
    assert resp.status_code == 200, resp.json()
    return resp.json()["data"]


def test_outcomes_ticket_and_reasons(admin_client, periodo):
    data = _get(admin_client, periodo.isoformat())
    kpis = data["kpis"]

    assert kpis["total_atendimentos"] == 10
    # Venda cancelada conta como fechada (decisão do ciclo) e também em canceladas.
    assert kpis["atendimentos_fechados"] == 7
    assert kpis["atendimentos_cancelados"] == 1
    assert kpis["atendimentos_nao_fechados"] == 2
    assert kpis["atendimentos_em_aberto"] == 1
    assert kpis["desfechos"] == {"fechados": 6, "em_aberto": 1, "nao_fechados": 2,
                                 "cancelados": 1}
    assert sum(kpis["desfechos"].values()) == kpis["total_atendimentos"]

    # Ticket: fechadas sem a cancelada e sem total zero.
    # (400 + 600 + 300 + 200 + 50) / 5 = 310; aluguel 400; venda (600 + 300) / 2 = 450.
    assert kpis["ticket_medio"] == 310.0
    assert kpis["ticket_medio_aluguel"] == 400.0
    assert kpis["ticket_medio_venda"] == 450.0

    assert data["motivos_nao_fechamento"] == [
        {"motivo": "NÃO RETIROU (AUTOMÁTICO)", "quantidade": 1, "percentual": 50.0},
        {"motivo": "PREÇO", "quantidade": 1, "percentual": 50.0},
    ]
    assert data["motivos_cancelamento"] == [
        {"motivo": "CANCELAMENTO DO EVENTO", "quantidade": 1, "percentual": 100.0},
    ]

    # Todo fechado em exatamente um balde; os baldes somam o vendido.
    buckets = {b["tipo"]: b for b in data["grafico_aluguel_venda"]}
    assert set(buckets) == {"ALUGUEL", "VENDA", "ALUGUEL_VENDA", "OUTROS"}
    assert buckets["VENDA"]["quantidade_os"] == 2  # Venda + Compra
    assert sum(b["valor_total"] for b in buckets.values()) == kpis["total_vendido"]
    assert sum(b["quantidade_os"] for b in buckets.values()) == kpis["atendimentos_fechados"]


def test_reasons_respect_filters(admin_client, periodo, attendant_user):
    data = _get(admin_client, periodo.isoformat(), atendente_id=attendant_user.id)
    assert data["motivos_nao_fechamento"] == [
        {"motivo": "NÃO RETIROU (AUTOMÁTICO)", "quantidade": 1, "percentual": 100.0},
    ]
    assert data["motivos_cancelamento"] == []
    assert data["kpis"]["ticket_medio"] is None


def test_payment_method_filter_uses_canonical_ledger(admin_client, periodo):
    data = _get(admin_client, periodo.isoformat(), forma_pagamento="credito")
    # "credito" e "Cartão de Crédito" são a mesma forma canônica.
    assert data["kpis"]["total_atendimentos"] == 2
    assert data["kpis"]["total_recebido"] == 700.0

    options = data["filtros_disponiveis"]["formas_pagamento"]
    assert {"chave": "credito", "rotulo": "Crédito"} in options
    assert {"chave": "voucher", "rotulo": "Voucher"} in options
    assert [o["chave"] for o in options] == [
        "credito", "debito", "dinheiro", "link", "pix", "transferencia", "voucher",
    ]
    assert "INDICACAO" in data["filtros_disponiveis"]["canais_origem_ativos"]
    assert "LOCAL" not in data["filtros_disponiveis"]["canais_origem_ativos"]


def test_daily_series_window_and_comparison(admin_client, periodo, client_person, admin_user):
    today = periodo
    # Mesmo dia da semana, uma semana antes: base do comparativo de um dia só.
    ServiceOrder.objects.create(
        renter=client_person, employee=admin_user, order_date=today - timedelta(days=7),
        service_order_phase=_phase("FINALIZADO"), total_value=Decimal("800"),
        advance_payment=Decimal("800"), service_type="Aluguel",
        payment_details=[_pay(800, "pix", today - timedelta(days=7))],
    )
    data = _get(admin_client, today.isoformat())
    serie = data["serie_diaria"]
    assert serie["granularidade"] == "dia"
    assert serie["janela"] == {"data_inicio": (today - timedelta(days=13)).isoformat(),
                               "data_fim": today.isoformat()}
    assert len(serie["pontos"]) == 14
    assert [p["no_periodo"] for p in serie["pontos"]] == [False] * 13 + [True]
    semana_passada = serie["pontos"][6]
    assert semana_passada["data"] == (today - timedelta(days=7)).isoformat()
    assert semana_passada["total_recebido"] == 800.0
    assert semana_passada["atendimentos_fechados"] == 1

    comp = data["comparativo"]
    assert comp["tipo"] == "media_mesmo_dia_semana"
    assert comp["dias_base"] == 4
    assert comp["data_inicio"] == (today - timedelta(days=28)).isoformat()
    assert comp["data_fim"] == (today - timedelta(days=7)).isoformat()
    assert comp["kpis"]["total_recebido"] == 200.0  # 800 / 4 dias
    assert comp["kpis"]["total_atendimentos"] == 0.25
    assert comp["kpis"]["taxa_conversao"] == 100.0
    assert comp["kpis"]["ticket_medio"] == 800.0

    # Período de 3 dias: compara com os 3 dias anteriores.
    start = today - timedelta(days=2)
    data = _get(admin_client, today.isoformat(), data_inicio=start.isoformat())
    comp = data["comparativo"]
    assert comp["tipo"] == "periodo_anterior"
    assert comp["dias_base"] == 3
    assert comp["data_inicio"] == (start - timedelta(days=3)).isoformat()
    assert comp["data_fim"] == (start - timedelta(days=1)).isoformat()
    assert comp["kpis"]["total_vendido"] == 0.0
    assert comp["kpis"]["ticket_medio"] is None


def test_long_period_is_monthly(admin_client, periodo):
    start = periodo - timedelta(days=90)
    data = _get(admin_client, periodo.isoformat(), data_inicio=start.isoformat())
    serie = data["serie_diaria"]
    assert serie["granularidade"] == "mes"
    assert all(p["no_periodo"] for p in serie["pontos"])
    assert serie["pontos"][0]["data"] == start.replace(day=1).isoformat()
    assert sum(p["total_vendido"] for p in serie["pontos"]) == data["kpis"]["total_vendido"]


def test_agenda_lists_and_day_orders(admin_client, db, client_person, admin_user):
    today = date.today()
    passado = Event.objects.create(name="Casamento", event_date=today - timedelta(days=1))
    ServiceOrder.objects.create(  # devolução vencida há 4 dias
        renter=client_person, employee=admin_user, order_date=today - timedelta(days=30),
        service_order_phase=_phase("AGUARDANDO_DEVOLUCAO"), total_value=Decimal("100"),
        devolucao_date=today - timedelta(days=4),
    )
    ServiceOrder.objects.create(  # retirada perdida: só o evento passou
        renter=None, client_name="SEM CADASTRO", order_date=today - timedelta(days=30),
        service_order_phase=_phase("AGUARDANDO_RETIRADA"), total_value=Decimal("100"),
        event=passado,
    )
    ServiceOrder.objects.create(  # prova e retirada hoje
        renter=client_person, employee=admin_user, order_date=today - timedelta(days=5),
        service_order_phase=_phase("EM_PRODUCAO"), total_value=Decimal("100"),
        prova_date=today, retirada_date=today,
    )
    cancelada = ServiceOrder.objects.create(
        renter=client_person, order_date=today, service_order_phase=_phase("CANCELADA"),
        total_value=Decimal("80"),
    )
    sem_fase = ServiceOrder.objects.create(
        renter=client_person, order_date=today, total_value=Decimal("10"),
    )

    data = _get(admin_client, today.isoformat())
    status = data["status"]
    assert status["em_atraso"]["devolucoes"] == 1
    assert status["em_atraso"]["retiradas"] == 1
    assert status["itens_em_atraso"] == [
        {"id": status["itens_em_atraso"][0]["id"], "cliente": client_person.name,
         "tipo": "devolucao", "data_prevista": (today - timedelta(days=4)).isoformat(),
         "dias_atraso": 4, "atendente": admin_user.name},
        {"id": status["itens_em_atraso"][1]["id"], "cliente": "SEM CADASTRO",
         "tipo": "retirada", "data_prevista": (today - timedelta(days=1)).isoformat(),
         "dias_atraso": 1, "atendente": ""},
    ]
    assert [i["tipo"] for i in status["itens_hoje"]] == ["prova", "retirada"]
    assert status["hoje"]["provas"] == 1 and status["hoje"]["retiradas"] == 1

    osd = data["os_do_dia"]
    assert [o["id"] for o in osd["canceladas"]] == [cancelada.id]
    assert [o["id"] for o in osd["outras"]] == [sem_fase.id]
    listas = ("pendentes", "em_producao", "recusadas", "aguardando_retirada",
              "aguardando_devolucao", "finalizadas", "canceladas", "outras")
    assert osd["total_do_dia"] == sum(len(osd[k]) for k in listas) == 2


def test_origins_endpoint(attendant_client):
    resp = attendant_client.get("/api/v1/service-orders/origins/")
    assert resp.status_code == 200
    body = resp.json()
    assert [o["value"] for o in body["active"]] == [
        "CLIENTE", "SITE", "INSTAGRAM", "FACEBOOK", "GOOGLE", "INDICACAO", "LISTA",
        "FACHADA", "OUTRO",
    ]
    assert {"value": "INDICACAO", "label": "Indicação"} in body["active"]
    assert [o["value"] for o in body["legacy"]] == ["LOCAL", "ENCERRAMENTO"]

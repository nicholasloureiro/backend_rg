"""
Funcionalidade: saldo não pago nunca aparece como dinheiro recebido

  O leitor único do caixa (iter_transactions) inventava uma linha "restante"
  para toda OS FINALIZADO com remaining_payment > 0 e sem restante no livro.
  Esse dinheiro nunca entrou: subir o total de uma OS fechada, devolver sem
  receber (mark-paid) ou finalizar uma venda sem pagamento o fazia aparecer no
  Financeiro, na Planilha e no Painel, sem poder ser editado nem excluído.

  Cenário: administrador corrige para cima o total de uma OS finalizada
    Dado uma OS FINALIZADO de R$ 1142 paga por um sinal de 21/11
    Quando o total vira R$ 1200
    Então o Financeiro de novembro continua com R$ 1142 e não há linha "restante"

  Cenário: devolução sem receber o saldo (mark-paid)
    Dado uma OS AGUARDANDO_DEVOLUCAO com R$ 300 a receber
    Quando ela é finalizada pelo mark-paid
    Então o Financeiro e a Planilha não contam os R$ 300
    E a resposta avisa o saldo pendente

  Cenário: venda retirada sem pagamento
    Então o saldo também não vira dinheiro recebido

  Cenário: total recebido do período é a soma dos lançamentos reais
    Dado OS com livro, OS antiga sem livro e OS finalizadas com saldo
    Então Financeiro, Planilha e Painel somam só os lançamentos (e o valor pago
         das OS sem livro), nada a partir do saldo nem da fase
"""
from datetime import date, datetime
from decimal import Decimal
from types import SimpleNamespace

import pytest
from django.utils import timezone

from service_control.models import ServiceOrder, ServiceOrderPhase
from service_control.payments import iter_transactions


def _phase(name):
    return ServiceOrderPhase.objects.get_or_create(name=name)[0]


def _entry(id_, amount, forma, tipo, day, hour="10:00:00"):
    return {"id": id_, "amount": amount, "forma_pagamento": forma, "tipo": tipo,
            "data": f"{day}T{hour}-03:00"}


def _order(employee, client_person, phase, **kwargs):
    defaults = {
        "renter": client_person, "employee": employee, "attendant": employee,
        "service_type": "Aluguel", "order_date": date(2026, 11, 21),
    }
    defaults.update(kwargs)
    return ServiceOrder.objects.create(service_order_phase=_phase(phase), **defaults)


def _finance(client, start, end):
    response = client.get(
        f"/api/v1/service-orders/finance/?start_date={start}&end_date={end}&page_size=500"
    )
    assert response.status_code == 200, response.content
    return response.json()


def _planilha(client, start, end):
    response = client.get(
        f"/api/v1/service-orders/planilha/?start_date={start}&end_date={end}&page_size=500"
    )
    assert response.status_code == 200, response.content
    return response.json()


def _painel(client, start, end):
    response = client.get(
        f"/api/v1/service-orders/dashboard/?data_inicio={start}&data_fim={end}"
    )
    assert response.status_code == 200, response.content
    return response.json()["data"]


class TestReader:
    def _order(self, **kwargs):
        base = {
            "payment_details": None, "advance_payment": Decimal("0"),
            "remaining_payment": Decimal("0"), "payment_method": "pix",
            "order_date": date(2026, 1, 5), "data_devolvido": None,
            "service_order_phase": SimpleNamespace(name="FINALIZADO"),
        }
        base.update(kwargs)
        return SimpleNamespace(**base)

    def test_finished_order_without_ledger_counts_only_what_was_paid(self):
        order = self._order(advance_payment=Decimal("30"), remaining_payment=Decimal("70"),
                            data_devolvido=datetime(2026, 1, 20, 15, 0,
                                                    tzinfo=timezone.get_current_timezone()))
        rows = list(iter_transactions(order))
        assert [(r["tipo"], r["amount"]) for r in rows] == [("sinal", Decimal("30"))]

    def test_finished_order_with_ledger_and_balance_has_no_made_up_row(self):
        order = self._order(
            remaining_payment=Decimal("58"),
            payment_details=[_entry("s", 1142.0, "debito", "sinal", "2026-11-21")],
        )
        assert [r["entry_id"] for r in iter_transactions(order)] == ["s"]


@pytest.mark.django_db
class TestEndpoints:
    def test_raising_total_of_finished_order_does_not_invent_cash(
        self, admin_client, admin_user, client_person
    ):
        order = _order(
            admin_user, client_person, "FINALIZADO", service_type="Venda",
            total_value=Decimal("1142"), advance_payment=Decimal("1142"),
            payment_method="debito",
            payment_details=[_entry("s27", 1142.0, "debito", "sinal", "2026-11-21")],
        )
        before = _finance(admin_client, "2026-11-01", "2026-11-30")["total_amount"]
        response = admin_client.put(
            f"/api/v1/service-orders/{order.id}/update/",
            {"ordem_servico": {"pagamento": {"total": 1200, "sinal": {}, "restante": 58}}},
            format="json",
        )
        assert response.status_code == 200, response.content
        after = _finance(admin_client, "2026-11-01", "2026-11-30")
        assert after["total_amount"] == before == 1142.0
        assert [t["transaction_type"] for t in after["transactions"]] == ["sinal"]

    def test_mark_paid_with_balance_is_not_cash(self, admin_client, admin_user, client_person):
        today = timezone.localdate().isoformat()
        order = _order(
            admin_user, client_person, "AGUARDANDO_DEVOLUCAO",
            order_date=timezone.localdate(),
            total_value=Decimal("500"), advance_payment=Decimal("200"),
            payment_method="pix",
            payment_details=[_entry("s", 200.0, "pix", "sinal", today)],
        )
        response = admin_client.post(f"/api/v1/service-orders/{order.id}/mark-paid/")
        assert response.status_code == 200, response.content
        assert response.json()["saldo_pendente"] == 300.0
        assert "R$ 300,00" in response.json()["aviso"]
        assert _finance(admin_client, today, today)["total_amount"] == 200.0
        assert float(_planilha(admin_client, today, today)["totals"]["total_recebido"]) == 200.0
        assert _painel(admin_client, today, today)["kpis"]["total_recebido"] == 200.0

    def test_mark_paid_without_balance_has_no_warning(
        self, admin_client, admin_user, client_person
    ):
        today = timezone.localdate().isoformat()
        order = _order(
            admin_user, client_person, "AGUARDANDO_DEVOLUCAO",
            total_value=Decimal("200"), advance_payment=Decimal("200"),
            payment_details=[_entry("s", 200.0, "pix", "sinal", today)],
        )
        response = admin_client.post(f"/api/v1/service-orders/{order.id}/mark-paid/")
        assert response.status_code == 200, response.content
        assert response.json()["saldo_pendente"] == 0.0
        assert "aviso" not in response.json()

    def test_sale_retrieved_without_payment_is_not_cash(
        self, admin_client, admin_user, client_person
    ):
        today = timezone.localdate().isoformat()
        order = _order(
            admin_user, client_person, "AGUARDANDO_RETIRADA", service_type="Venda",
            order_date=timezone.localdate(),
            total_value=Decimal("300"), advance_payment=Decimal("0"),
        )
        response = admin_client.post(
            f"/api/v1/service-orders/{order.id}/mark-retrieved/",
            {"receive_remaining_payment": False},
            format="json",
        )
        assert response.status_code == 200, response.content
        assert response.json()["saldo_pendente"] == 300.0
        assert _finance(admin_client, today, today)["total_amount"] == 0


@pytest.mark.django_db
def test_total_received_equals_sum_of_real_entries(admin_client, admin_user, client_person):
    nov = "2026-11-%02d"
    _order(admin_user, client_person, "FINALIZADO", total_value=Decimal("1000"),
           advance_payment=Decimal("600"), payment_method="pix, dinheiro",
           order_date=date(2026, 11, 3),
           payment_details=[_entry("a1", 400.0, "pix", "sinal", nov % 3),
                            _entry("a2", 200.0, "dinheiro", "restante", nov % 10),
                            _entry("a3", 50.0, "pix", "estorno", nov % 11)])
    _order(admin_user, client_person, "FINALIZADO", total_value=Decimal("700"),
           advance_payment=Decimal("250"), payment_method="credito",
           order_date=date(2026, 11, 4),
           payment_details=[_entry("b1", 250.0, "credito", "sinal", nov % 4)])
    # Antiga sem livro: o valor pago entra no dia do pedido; o saldo, nunca.
    _order(admin_user, client_person, "FINALIZADO", total_value=Decimal("300"),
           advance_payment=Decimal("120"), payment_method="PIX",
           order_date=date(2026, 11, 5), data_devolvido=timezone.now())
    _order(admin_user, client_person, "AGUARDANDO_DEVOLUCAO", total_value=Decimal("90"),
           advance_payment=Decimal("90"), payment_method="pix",
           order_date=date(2026, 11, 6),
           payment_details=[_entry("d1", 90.0, "pix", "sinal", nov % 6)])
    real = 400 + 200 - 50 + 250 + 120 + 90

    start, end = "2026-11-01", "2026-11-30"
    assert _finance(admin_client, start, end)["total_amount"] == real
    assert float(_planilha(admin_client, start, end)["totals"]["total_recebido"]) == real
    assert _painel(admin_client, start, end)["kpis"]["total_recebido"] == real

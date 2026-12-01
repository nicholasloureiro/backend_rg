"""
Funcionalidade: editar o sinal não muda o dia de dinheiro já recebido

  Uma OS paga antes do livro de pagamentos só tem advance_payment. Mudar o sinal
  dela na edição gravava UM lançamento novo com o valor inteiro, datado de hoje:
  o dinheiro sumia do dia em que entrou e aparecia inteiro no dia da edição.

  Cenário: aumentar o sinal de uma OS sem livro
    Dado uma OS de 15/11 sem livro, com R$ 354,80 pagos em pix
    Quando o atendente grava o sinal em R$ 400,00 pix
    Então o livro tem R$ 354,80 em 15/11 (lançamento legado)
    E só a diferença de R$ 45,20 entra hoje
    E o Financeiro de 15/11 continua mostrando R$ 354,80

  Cenário: diminuir ou trocar a forma do sinal de uma OS sem livro
    Então o valor corrigido fica no dia do pedido, nada vai para hoje

  Cenário: reenviar o resumo sem mudança
    Então o livro continua vazio e o valor pago não muda

  Cenário: OS com livro parcial (advance_payment maior que o livro)
    Então a parte sem lançamento entra no dia do pedido, e só a diferença hoje

  Cenário: formulário sem id muda o valor de um sinal já lançado
    Então o lançamento antigo fica no dia dele e só a diferença entra hoje
"""
from datetime import date
from decimal import Decimal

import pytest
from django.utils import timezone

from service_control.models import ServiceOrder, ServiceOrderPhase
from service_control.payments import entry_local_date_time, recompute_advance_payment

ORDER_DAY = date(2026, 11, 15)


def _today():
    return timezone.localdate().isoformat()


def _order(client_person, employee, advance="354.80", method="PIX", details=None):
    phase, _ = ServiceOrderPhase.objects.get_or_create(name="EM_PRODUCAO")
    return ServiceOrder.objects.create(
        renter=client_person,
        employee=employee,
        attendant=employee,
        order_date=ORDER_DAY,
        service_order_phase=phase,
        total_value=Decimal("800"),
        advance_payment=Decimal(advance),
        payment_method=method,
        payment_details=details,
        service_type="Aluguel",
    )


def _put(client, order, pagamentos, draft=False, total=None):
    sinal_total = float(sum(Decimal(str(p["amount"])) for p in pagamentos))
    pagamento = {"sinal": {"total": sinal_total, "pagamentos": pagamentos}}
    if total is not None:
        pagamento["total"] = total
    url = f"/api/v1/service-orders/{order.id}/update/" + ("?draft=true" if draft else "")
    response = client.put(url, {"ordem_servico": {"pagamento": pagamento}}, format="json")
    assert response.status_code == 200, response.content
    order.refresh_from_db()
    return response


def _by_day(order):
    rows = []
    for entry in order.payment_details or []:
        day, _ = entry_local_date_time(entry)
        rows.append((day, Decimal(str(entry["amount"])).quantize(Decimal("0.01")),
                     entry["forma_pagamento"], entry.get("parcelas")))
    return sorted(rows)


@pytest.mark.django_db
class TestLegacyOrderWithoutLedger:
    @pytest.mark.parametrize("draft", [False, True])
    def test_raise_keeps_old_money_on_order_day(
        self, admin_client, attendant_user, client_person, draft
    ):
        order = _order(client_person, attendant_user)
        _put(admin_client, order, [{"amount": 400, "forma_pagamento": "pix"}], draft=draft)
        assert _by_day(order) == sorted([
            (ORDER_DAY.isoformat(), Decimal("354.80"), "pix", None),
            (_today(), Decimal("45.20"), "pix", None),
        ])
        assert order.advance_payment == Decimal("400.00")
        legacy = [e for e in order.payment_details if e.get("legado")]
        assert len(legacy) == 1

    def test_finance_of_the_order_day_still_counts_the_old_money(
        self, admin_client, attendant_user, client_person
    ):
        order = _order(client_person, attendant_user)
        _put(admin_client, order, [{"amount": 400, "forma_pagamento": "pix"}])
        day = ORDER_DAY.isoformat()
        response = admin_client.get(
            f"/api/v1/service-orders/finance/?start_date={day}&end_date={day}"
        )
        assert response.status_code == 200
        assert response.json()["total_amount"] == 354.8

    def test_credit_in_installments_keeps_the_day(
        self, admin_client, attendant_user, client_person
    ):
        order = _order(client_person, attendant_user, advance="300.20", method="credito")
        _put(admin_client, order, [
            {"amount": 350.2, "forma_pagamento": "credito", "parcelas": 2}
        ])
        assert _by_day(order) == sorted([
            (ORDER_DAY.isoformat(), Decimal("300.20"), "credito", 2),
            (_today(), Decimal("50.00"), "credito", 2),
        ])

    def test_lowering_stays_on_order_day(self, admin_client, attendant_user, client_person):
        order = _order(client_person, attendant_user)
        _put(admin_client, order, [{"amount": 300, "forma_pagamento": "pix"}])
        assert _by_day(order) == [(ORDER_DAY.isoformat(), Decimal("300.00"), "pix", None)]
        assert order.advance_payment == Decimal("300.00")

    def test_method_change_stays_on_order_day(
        self, admin_client, attendant_user, client_person
    ):
        order = _order(client_person, attendant_user)
        _put(admin_client, order, [{"amount": 354.8, "forma_pagamento": "dinheiro"}])
        assert _by_day(order) == [(ORDER_DAY.isoformat(), Decimal("354.80"), "dinheiro", None)]

    def test_unchanged_summary_keeps_ledger_empty(
        self, admin_client, attendant_user, client_person
    ):
        order = _order(client_person, attendant_user)
        _put(admin_client, order, [{"amount": 354.8, "forma_pagamento": "pix"}])
        assert not order.payment_details
        assert order.advance_payment == Decimal("354.80")


@pytest.mark.django_db
class TestPartialLedger:
    def test_missing_part_goes_to_order_day(self, admin_client, attendant_user, client_person):
        details = [{
            "id": "p1", "amount": 100.0, "forma_pagamento": "pix", "tipo": "sinal",
            "data": "2026-11-20T10:00:00-03:00",
        }]
        order = _order(client_person, attendant_user, advance="300", method="pix",
                       details=details)
        _put(admin_client, order, [{"amount": 350, "forma_pagamento": "pix"}])
        assert _by_day(order) == sorted([
            ("2026-11-20", Decimal("100.00"), "pix", None),
            (ORDER_DAY.isoformat(), Decimal("200.00"), "pix", None),
            (_today(), Decimal("50.00"), "pix", None),
        ])
        assert recompute_advance_payment(order.payment_details) == Decimal("350")
        assert order.advance_payment == Decimal("350.00")


@pytest.mark.django_db
class TestFormWithoutIdsKeepsDates:
    def test_raising_a_dated_sinal_adds_only_the_difference_today(
        self, admin_client, attendant_user, client_person
    ):
        details = [{
            "id": "s1", "amount": 200.0, "forma_pagamento": "pix", "tipo": "sinal",
            "data": "2026-11-16T15:00:00-03:00",
        }]
        order = _order(client_person, attendant_user, advance="200", method="pix",
                       details=details)
        _put(admin_client, order, [{"amount": 250, "forma_pagamento": "pix"}])
        assert _by_day(order) == sorted([
            ("2026-11-16", Decimal("200.00"), "pix", None),
            (_today(), Decimal("50.00"), "pix", None),
        ])
        kept = [e for e in order.payment_details if e["id"] == "s1"]
        assert kept and kept[0]["data"] == "2026-11-16T15:00:00-03:00"

    def test_two_old_entries_merged_into_one_line_keep_their_days(
        self, admin_client, attendant_user, client_person
    ):
        details = [
            {"id": "a", "amount": 200.0, "forma_pagamento": "pix", "tipo": "sinal",
             "data": "2026-11-16T15:00:00-03:00"},
            {"id": "b", "amount": 100.0, "forma_pagamento": "pix", "tipo": "sinal",
             "data": "2026-11-17T15:00:00-03:00"},
        ]
        order = _order(client_person, attendant_user, advance="300", method="pix",
                       details=details)
        _put(admin_client, order, [{"amount": 300, "forma_pagamento": "dinheiro"}])
        assert _by_day(order) == [
            ("2026-11-16", Decimal("200.00"), "dinheiro", None),
            ("2026-11-17", Decimal("100.00"), "dinheiro", None),
        ]
        assert order.advance_payment == Decimal("300.00")

"""
Financeiro com forma canônica, hora de São Paulo e filtro por forma.

Dado lançamentos gravados com a forma do jeito que foi digitada e datas em UTC
Quando o Financeiro é consultado por período (e opcionalmente por forma)
Então cada linha tem uma única forma canônica com rótulo, parcelas, fase e o id do
     lançamento; o dia e a hora são os de São Paulo (hora nula quando só há data);
     o filtro por forma muda linhas e total, mas totals_by_method continua cobrindo
     o período inteiro; e os filtros aplicados voltam em applied_filters
"""
from datetime import date, datetime
from decimal import Decimal
from unittest import mock
from zoneinfo import ZoneInfo

import pytest

from service_control.models import ServiceOrder, ServiceOrderPhase
from service_control.serializers import (
    ServiceOrderFinanceSummarySerializer,
    ServiceOrderFinanceTransactionSerializer,
)

URL = "/api/v1/service-orders/finance/"
DIA = "start_date=2026-03-10&end_date=2026-03-10"


def _phase(name):
    return ServiceOrderPhase.objects.get_or_create(name=name)[0]


@pytest.fixture
def caixa(db, client_person, admin_user):
    base = {"employee": admin_user, "attendant": admin_user, "order_date": date(2026, 3, 10)}
    finalizada = ServiceOrder.objects.create(
        renter=client_person, service_order_phase=_phase("FINALIZADO"),
        total_value=Decimal("140"), advance_payment=Decimal("140"),
        payment_details=[
            # 01:00 UTC do dia 11 = 22:00 do dia 10 em São Paulo
            {"id": "a-sinal", "amount": 100.0, "forma_pagamento": "PIX", "tipo": "sinal",
             "data": "2026-03-11T01:00:00+00:00"},
            {"id": "a-parcial", "amount": 60.0, "forma_pagamento": "Cartão de Crédito",
             "tipo": "parcial", "parcelas": 3, "data": "2026-03-10T12:00:00+00:00"},
            {"id": "a-estorno", "amount": 20.0, "forma_pagamento": "pix", "tipo": "estorno",
             "data": "2026-03-10T15:00:00-03:00"},
        ],
        **base,
    )
    avulso = ServiceOrder.objects.create(
        client_name="AVULSO", is_virtual=True, total_value=Decimal("50"),
        advance_payment=Decimal("50"),
        payment_details=[{"id": "b-sinal", "amount": 50.0, "forma_pagamento": "Dinheiro",
                          "tipo": "sinal", "data": "2026-03-10T10:00:00-03:00"}],
        **base,
    )
    legada = ServiceOrder.objects.create(
        renter=client_person, service_order_phase=_phase("PENDENTE"),
        total_value=Decimal("90"), advance_payment=Decimal("45"), payment_method="CREDITO",
        **base,
    )
    fora = ServiceOrder.objects.create(
        renter=client_person, service_order_phase=_phase("PENDENTE"),
        total_value=Decimal("999"), advance_payment=Decimal("999"),
        payment_details=[{"id": "d-sinal", "amount": 999.0, "forma_pagamento": "pix",
                          "tipo": "sinal", "data": "2026-03-12T10:00:00-03:00"}],
        **base,
    )
    return {"finalizada": finalizada, "avulso": avulso, "legada": legada, "fora": fora}


def _rows(resp):
    return {(t["order_id"], t["entry_id"]): t for t in resp.data["transactions"]}


@pytest.mark.django_db
class TestLinhas:
    def test_each_row_is_canonical_and_local(self, admin_client, caixa):
        resp = admin_client.get(f"{URL}?{DIA}")
        assert resp.status_code == 200
        rows = _rows(resp)
        fin = caixa["finalizada"].id
        assert set(rows) == {
            (fin, "a-sinal"), (fin, "a-parcial"), (fin, "a-estorno"),
            (caixa["avulso"].id, "b-sinal"), (caixa["legada"].id, None),
        }
        sinal = rows[(fin, "a-sinal")]
        assert (sinal["date"], sinal["time"]) == ("2026-03-10", "22:00:00")
        assert (sinal["payment_method"], sinal["payment_method_label"]) == ("pix", "PIX")
        assert sinal["phase"] == "FINALIZADO"
        assert sinal["parcelas"] is None

        parcial = rows[(fin, "a-parcial")]
        assert (parcial["payment_method"], parcial["payment_method_label"]) == (
            "credito", "Crédito",
        )
        assert parcial["parcelas"] == 3
        assert parcial["time"] is None  # só a data

        assert rows[(fin, "a-estorno")]["amount"] == Decimal("-20.0")
        assert rows[(caixa["avulso"].id, "b-sinal")]["phase"] is None
        legada = rows[(caixa["legada"].id, None)]
        assert (legada["payment_method"], legada["phase"]) == ("credito", "PENDENTE")

    def test_totals_use_canonical_keys(self, admin_client, caixa):
        resp = admin_client.get(f"{URL}?{DIA}")
        assert resp.data["totals_by_method"] == {
            "pix": Decimal("80.0"), "credito": Decimal("105.0"), "dinheiro": Decimal("50.0"),
        }
        assert resp.data["total_amount"] == Decimal("235.0")
        assert resp.data["applied_filters"] == {
            "start_date": "2026-03-10", "end_date": "2026-03-10", "payment_method": [],
        }

    def test_payment_at_2330_shows_on_the_local_day(self, admin_client, caixa):
        late_night = datetime(2026, 3, 11, 2, 30, tzinfo=ZoneInfo("UTC"))
        with mock.patch("django.utils.timezone.now", return_value=late_night):
            admin_client.post(
                f"/api/v1/service-orders/{caixa['finalizada'].id}/add-payment/",
                {"payments": [{"amount": 10, "forma_pagamento": "PIX"}]},
                format="json",
            )
        resp = admin_client.get(f"{URL}?{DIA}")
        novos = [t for t in resp.data["transactions"] if t["transaction_type"] == "parcial"
                 and t["order_id"] == caixa["finalizada"].id and t["entry_id"] != "a-parcial"]
        assert [(t["date"], t["time"], t["payment_method"]) for t in novos] == [
            ("2026-03-10", "23:30:00", "pix"),
        ]


@pytest.mark.django_db
class TestFiltroPorForma:
    def test_filter_changes_rows_and_total_but_not_totals_by_method(self, admin_client, caixa):
        resp = admin_client.get(f"{URL}?{DIA}&payment_method=pix,Crédito")
        assert resp.status_code == 200
        assert {t["payment_method"] for t in resp.data["transactions"]} == {"pix", "credito"}
        assert resp.data["total_amount"] == Decimal("185.0")
        assert resp.data["total_transactions"] == 4
        assert resp.data["count"] == 4
        assert resp.data["totals_by_method"]["dinheiro"] == Decimal("50.0")
        assert resp.data["applied_filters"]["payment_method"] == ["pix", "credito"]

    def test_unknown_method_returns_nothing(self, admin_client, caixa):
        resp = admin_client.get(f"{URL}?{DIA}&payment_method=boleto")
        assert resp.data["transactions"] == []
        assert resp.data["total_amount"] == Decimal("0")
        assert resp.data["totals_by_method"]["pix"] == Decimal("80.0")


def test_serializer_documents_the_new_fields():
    fields = ServiceOrderFinanceTransactionSerializer().fields
    for name in ("entry_id", "payment_method_label", "parcelas", "phase"):
        assert name in fields, name
    assert "applied_filters" in ServiceOrderFinanceSummarySerializer().fields

"""
Correções da revisão do cancelamento e dos vouchers.

Dado o cancelamento e os vouchers já no ar
Quando o banco é Postgres, o payload vem malformado ou a edição completa toca o total
Então o cancelamento trava a OS sem erro no Postgres, entrada ruim vira 400 em pt-BR
     e uma OS CANCELADA não tem o total trocado pelo valor da venda
"""
from datetime import date, timedelta
from decimal import Decimal

import pytest
from django.db import connection
from django.db.backends.postgresql.base import DatabaseWrapper as PostgresWrapper
from django.db.models.sql import compiler as sql_compiler
from rest_framework.test import APIClient

from service_control.models import (
    RefusalReason,
    ServiceOrder,
    ServiceOrderPhase,
    Voucher,
    VoucherUsage,
)


def _phase(name):
    phase, _ = ServiceOrderPhase.objects.get_or_create(name=name)
    return phase


@pytest.fixture
def cancel_reason(db):
    return RefusalReason.objects.create(name="DESISTÊNCIA", kind="CANCELAMENTO")


@pytest.fixture
def raw_admin(admin_user):
    # Sem raise_request_exception: um 500 tem de aparecer como 500, não como exceção.
    client = APIClient(raise_request_exception=False)
    client.force_authenticate(admin_user.user)
    return client


def _order(client_person, employee, phase="AGUARDANDO_RETIRADA", total="400", paid="200"):
    return ServiceOrder.objects.create(
        renter=client_person,
        employee=employee,
        attendant=employee,
        order_date=date.today(),
        retirada_date=date.today() + timedelta(days=60),
        service_order_phase=_phase(phase),
        total_value=Decimal(total),
        advance_payment=Decimal(paid),
        payment_details=[
            {
                "id": "e1",
                "amount": float(paid),
                "forma_pagamento": "pix",
                "tipo": "sinal",
                "data": f"{date.today()}T10:00:00-03:00",
            }
        ],
        payment_method="pix",
        service_type="Aluguel",
    )


def _cancel(client, order, **payload):
    return client.post(f"/api/v1/service-orders/{order.id}/cancel/", payload, format="json")


# --- 1. FOR UPDATE no Postgres ------------------------------------------------


@pytest.fixture
def locking_queries(monkeypatch):
    """Guarda toda query com select_for_update compilada durante o teste.

    O SQLite dos testes ignora FOR UPDATE; o Postgres de produção recusa FOR
    UPDATE no lado anulável de um LEFT OUTER JOIN. Recompilar a mesma query com
    o compilador do Postgres mostra o SQL que produção receberia.
    """
    seen = []
    original = sql_compiler.SQLCompiler.as_sql

    def recording_as_sql(self, *args, **kwargs):
        # A recompilação offline do Postgres passa por aqui também: não grava.
        if self.query.select_for_update and self.connection.alias == connection.alias:
            seen.append(self.query.clone())
        return original(self, *args, **kwargs)

    monkeypatch.setattr(sql_compiler.SQLCompiler, "as_sql", recording_as_sql)
    return seen


def _postgres_sql(query):
    settings = dict(connection.settings_dict)
    settings.update(ENGINE="django.db.backends.postgresql", NAME="sem_conexao")
    pg = PostgresWrapper(settings, alias="pg_offline")
    # Só compila; FOR UPDATE exige transação aberta e isso pediria conexão.
    pg.get_autocommit = lambda: False
    sql, _ = query.get_compiler(connection=pg).as_sql()
    return sql


def _assert_postgres_can_lock(queries):
    assert queries, "nenhuma query com FOR UPDATE foi executada"
    for query in queries:
        sql = _postgres_sql(query)
        assert "FOR UPDATE" in sql
        if "LEFT OUTER JOIN" in sql:
            assert "FOR UPDATE OF" in sql, sql


@pytest.mark.django_db
class TestCancelLocksOnPostgres:
    def test_cancel_lock_is_valid_postgres_sql(
        self, admin_client, admin_user, client_person, cancel_reason, locking_queries
    ):
        order = _order(client_person, admin_user)
        response = _cancel(
            admin_client,
            order,
            reason_id=cancel_reason.id,
            estorno={"amount": 50, "forma_pagamento": "pix"},
        )
        assert response.status_code == 200, response.json()
        _assert_postgres_can_lock(locking_queries)

        order.refresh_from_db()
        assert order.service_order_phase.name == "CANCELADA"
        assert order.total_value == Decimal("150")
        assert order.total_value_original == Decimal("400")
        assert Voucher.objects.get(origin_order=order).amount == Decimal("150")

    def test_undo_cancellation_lock_is_valid_postgres_sql(
        self, admin_client, admin_user, client_person, cancel_reason, locking_queries
    ):
        order = _order(client_person, admin_user)
        assert _cancel(admin_client, order, reason_id=cancel_reason.id).status_code == 200
        locking_queries.clear()
        response = admin_client.post(
            f"/api/v1/service-orders/{order.id}/change-phase/",
            {"target_phase": "AGUARDANDO_RETIRADA"},
            format="json",
        )
        assert response.status_code == 200, response.json()
        _assert_postgres_can_lock(locking_queries)


# --- 2. Entrada malformada vira 400 ------------------------------------------


@pytest.mark.django_db
class TestMalformedInputIs400:
    @pytest.mark.parametrize(
        "extra",
        [
            {"justification": 5},
            {"estorno": {"amount": 10, "forma_pagamento": "pix", "motivo": 5}},
            {"estorno": {"amount": "1e400", "forma_pagamento": "pix"}},
            {"estorno": {"amount": 10, "forma_pagamento": ["x"]}},
            {"voucher_amount": "1e400"},
            {"voucher_amount": "1e20"},
        ],
    )
    def test_cancel_bad_body(self, raw_admin, admin_user, client_person, cancel_reason, extra):
        order = _order(client_person, admin_user)
        response = _cancel(raw_admin, order, reason_id=cancel_reason.id, **extra)
        assert response.status_code == 400, response.content[:200]
        assert response.json()["error"]
        order.refresh_from_db()
        assert order.service_order_phase.name == "AGUARDANDO_RETIRADA"

    @pytest.mark.parametrize("raw", ["NaN", "Infinity"])
    def test_cancel_non_finite_estorno_says_invalid(
        self, raw_admin, admin_user, client_person, cancel_reason, raw
    ):
        order = _order(client_person, admin_user)
        response = _cancel(
            raw_admin, order, reason_id=cancel_reason.id,
            estorno={"amount": raw, "forma_pagamento": "pix"},
        )
        assert response.status_code == 400
        assert "inválido" in response.json()["error"]

    def test_cancel_empty_generate_voucher_keeps_default(
        self, admin_client, admin_user, client_person, cancel_reason
    ):
        order = _order(client_person, admin_user)
        response = _cancel(admin_client, order, reason_id=cancel_reason.id, generate_voucher="")
        assert response.status_code == 200
        assert response.json()["voucher"]["amount"] == 200.0

    @pytest.mark.parametrize(
        "body",
        [
            {"client_name": 5, "amount": 10},
            {"client_name": "Ana", "amount": 10, "notes": 5},
            {"client_name": "Ana", "amount": "1e20"},
            {"client_name": "Ana", "amount": 1000000000},
            {"client_name": "Ana", "amount": "1e400"},
        ],
    )
    def test_voucher_create_bad_body(self, raw_admin, body):
        response = raw_admin.post("/api/v1/vouchers/", body, format="json")
        assert response.status_code == 400, response.content[:200]
        assert response.json()["error"]
        assert not Voucher.objects.exists()

    def test_voucher_patch_non_string_notes(self, raw_admin, client_person):
        voucher = Voucher.objects.create(
            code="VCX", client=client_person, client_name=client_person.name,
            origin="MANUAL", amount=Decimal("100"), balance=Decimal("100"),
        )
        response = raw_admin.patch(f"/api/v1/vouchers/{voucher.id}/", {"notes": 5}, format="json")
        assert response.status_code == 400, response.content[:200]

    def test_reason_sort_order_beyond_integer_column(self, raw_admin):
        response = raw_admin.post(
            "/api/v1/service-orders/reasons/",
            {"name": "ACHOU CARO", "kind": "RECUSA", "sort_order": 10**12},
            format="json",
        )
        assert response.status_code == 400, response.content[:200]
        assert not RefusalReason.objects.filter(name="ACHOU CARO").exists()

    def test_add_payment_voucher_id_beyond_bigint(self, raw_admin, admin_user, client_person):
        order = _order(client_person, admin_user, phase="EM_PRODUCAO")
        response = raw_admin.post(
            f"/api/v1/service-orders/{order.id}/add-payment/",
            {"payments": [{"amount": 10, "forma_pagamento": "voucher", "voucher_id": 10**30}]},
            format="json",
        )
        assert response.status_code == 400, response.content[:200]
        assert "voucher" in response.json()["error"].lower()


# --- 3. Edição completa não desfaz a regra do dinheiro da CANCELADA ----------


@pytest.mark.django_db
class TestFullUpdateOnCancelled:
    def _cancelled(self, admin_client, admin_user, client_person, cancel_reason):
        order = _order(client_person, admin_user)
        assert _cancel(admin_client, order, reason_id=cancel_reason.id).status_code == 200
        order.refresh_from_db()
        assert order.total_value == Decimal("200")
        return order

    def test_strict_update_cannot_raise_total_back_to_sale_value(
        self, admin_client, admin_user, client_person, cancel_reason
    ):
        order = self._cancelled(admin_client, admin_user, client_person, cancel_reason)
        payload = {
            "ordem_servico": {
                "pagamento": {
                    "total": 400.0,
                    "sinal": {"total": 200.0, "pagamentos": []},
                    "restante": 200.0,
                }
            }
        }
        response = admin_client.put(
            f"/api/v1/service-orders/{order.id}/update/", payload, format="json"
        )
        assert response.status_code == 400, response.content[:300]
        assert "cancelada" in response.json()["error"].lower()
        order.refresh_from_db()
        assert order.service_order_phase.name == "CANCELADA"
        assert order.total_value == Decimal("200")
        assert order.total_value_original == Decimal("400")

    def test_strict_update_with_retained_total_still_works(
        self, admin_client, admin_user, client_person, cancel_reason
    ):
        order = self._cancelled(admin_client, admin_user, client_person, cancel_reason)
        payload = {
            "ordem_servico": {
                "observacoes": "corrigido",
                "pagamento": {
                    "total": 200.0,
                    "sinal": {"total": 200.0, "pagamentos": []},
                    "restante": 0.0,
                },
            }
        }
        response = admin_client.put(
            f"/api/v1/service-orders/{order.id}/update/", payload, format="json"
        )
        assert response.status_code == 200, response.content[:300]
        order.refresh_from_db()
        assert order.total_value == Decimal("200")
        assert order.observations == "corrigido"

    def test_draft_keeps_retained_total_and_warns(
        self, admin_client, admin_user, client_person, cancel_reason
    ):
        order = self._cancelled(admin_client, admin_user, client_person, cancel_reason)
        payload = {"ordem_servico": {"pagamento": {"total": 400.0}}}
        response = admin_client.put(
            f"/api/v1/service-orders/{order.id}/update/?draft=true", payload, format="json"
        )
        assert response.status_code == 200, response.content[:300]
        codes = [w["code"] for w in response.json().get("warnings", [])]
        assert "total_os_cancelada" in codes
        order.refresh_from_db()
        assert order.total_value == Decimal("200")


# --- Notas menores baratas ----------------------------------------------------


@pytest.mark.django_db
class TestMinorNotes:
    def test_voucher_totals_reconcile_after_partly_used_voucher_is_cancelled(
        self, admin_client, admin_user, client_person
    ):
        voucher = Voucher.objects.create(
            code="VCP", client=client_person, client_name=client_person.name,
            origin="MANUAL", amount=Decimal("100"), balance=Decimal("70"),
        )
        order = _order(client_person, admin_user)
        VoucherUsage.objects.create(
            voucher=voucher, service_order=order, amount=Decimal("30"), payment_entry_id="x"
        )
        response = admin_client.patch(
            f"/api/v1/vouchers/{voucher.id}/", {"status": "CANCELADO"}, format="json"
        )
        assert response.status_code == 200
        totals = admin_client.get("/api/v1/vouchers/").json()["totals"]
        assert totals == {"emitido": 30.0, "utilizado": 30.0, "saldo": 0.0}

    def test_reasons_list_without_kind_orders_by_sort_order_then_name(self, admin_client):
        RefusalReason.objects.create(name="B", kind="RECUSA", sort_order=2)
        RefusalReason.objects.create(name="A", kind="CANCELAMENTO", sort_order=5)
        RefusalReason.objects.create(name="C", kind="CANCELAMENTO", sort_order=1)
        body = admin_client.get("/api/v1/service-orders/reasons/").json()
        names = [row["name"] for row in body]
        assert names == ["C", "B", "A"]

    def test_change_phase_cancelled_to_refused_with_money_is_400(
        self, admin_client, admin_user, client_person, cancel_reason
    ):
        _phase("RECUSADA")
        order = _order(client_person, admin_user)
        assert _cancel(admin_client, order, reason_id=cancel_reason.id).status_code == 200
        response = admin_client.post(
            f"/api/v1/service-orders/{order.id}/change-phase/",
            {"target_phase": "RECUSADA"},
            format="json",
        )
        assert response.status_code == 400, response.content[:300]
        order.refresh_from_db()
        assert order.service_order_phase.name == "CANCELADA"
        assert order.total_value == Decimal("200")
        assert Voucher.objects.get(origin_order=order).status == "ATIVO"

    def test_cancel_preview_on_cancelled_order_is_400(
        self, admin_client, admin_user, client_person, cancel_reason
    ):
        order = _order(client_person, admin_user)
        assert _cancel(admin_client, order, reason_id=cancel_reason.id).status_code == 200
        response = admin_client.get(f"/api/v1/service-orders/{order.id}/cancel-preview/")
        assert response.status_code == 400
        assert "cancelada" in response.json()["error"].lower()

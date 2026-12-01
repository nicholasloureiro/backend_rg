"""
Comandos e migrações que rodam antes (ou na volta) do deploy.

Dado o banco de produção ainda sem as migrações deste ciclo
Quando o operador roda list_recusadas_com_pagamento ou audit_payment_entries
Então o relatório só lê colunas que já existem e mostra também as datas ilegíveis
E a volta da 0035 devolve as observações vazias como estavam
"""
import importlib
import re
from datetime import date
from decimal import Decimal
from io import StringIO

from django.apps import apps
from django.core.management import call_command
from django.db import connection
from django.test.utils import CaptureQueriesContext

from service_control.models import RefusalReason, ServiceOrder, ServiceOrderPhase

# Colunas criadas pelas migrações 0034+ (ainda ausentes no banco de produção).
POST_DEPLOY_COLUMNS = {
    "data_cancelamento",
    "total_value_original",
    "multa_cancelamento",
    "contract_template_id",
    "kind",
    "is_active",
    "sort_order",
}


def _selected_columns(sql):
    select_part = sql.split(" FROM ", 1)[0]
    return set(re.findall(r'"(\w+)"', select_part))


def test_list_recusadas_reads_only_pre_deploy_columns(db, client_person):
    phase, _ = ServiceOrderPhase.objects.get_or_create(name="RECUSADA")
    reason, _ = RefusalReason.objects.get_or_create(name="PREÇO")
    ServiceOrder.objects.create(
        renter=client_person,
        service_order_phase=phase,
        justification_reason=reason,
        order_date=date(2026, 3, 1),
        data_recusa=date(2026, 3, 5),
        total_value=Decimal("300"),
        advance_payment=Decimal("100"),
        payment_details=[{"id": "a", "amount": 100, "tipo": "sinal", "forma_pagamento": "pix"}],
    )

    out = StringIO()
    with CaptureQueriesContext(connection) as ctx:
        call_command("list_recusadas_com_pagamento", stdout=out)

    for query in ctx.captured_queries:
        assert not (_selected_columns(query["sql"]) & POST_DEPLOY_COLUMNS), query["sql"]
    assert "CLIENTE TESTE" in out.getvalue()
    assert "1 OS RECUSADA com pagamento." in out.getvalue()


def test_audit_reports_unreadable_dates(db, client_person):
    ServiceOrder.objects.create(
        renter=client_person,
        order_date=date(2026, 3, 1),
        total_value=Decimal("300"),
        advance_payment=Decimal("30"),
        payment_details=[
            {"id": "x1", "amount": 10, "tipo": "sinal", "data": "10/11/2026"},
            {"id": "x2", "amount": 10, "tipo": "parcial", "data": "2026-13-45"},
            {"id": "x3", "amount": 10, "tipo": "parcial", "data": "2026-03-02T10:00:00-03:00"},
        ],
    )
    out = StringIO()
    call_command("audit_payment_entries", "--dry-run", stdout=out)
    text = out.getvalue()
    assert "Lançamentos com data ilegível: 2" in text
    assert "lançamento x1: data '10/11/2026'" in text
    assert "lançamento x2: data '2026-13-45'" in text
    assert "x3" not in text.split("Lançamentos com data ilegível")[1]


def test_reverse_0035_keeps_empty_observations_empty(db, client_person):
    migration = importlib.import_module(
        "service_control.migrations.0035_partnership_voucher_to_parceria"
    )
    order = ServiceOrder.objects.create(
        renter=client_person, order_date=date(2026, 3, 1), observations=""
    )
    # O ORM atual não aceita mais VOUCHER nas choices, mas a coluna aceita.
    ServiceOrder.objects.filter(pk=order.pk).update(partnership_type="VOUCHER")

    migration.voucher_to_parceria(apps, None)
    migration.parceria_back_to_voucher(apps, None)

    order.refresh_from_db()
    assert order.partnership_type == "VOUCHER"
    assert order.observations == ""

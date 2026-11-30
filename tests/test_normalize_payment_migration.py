"""
Migração do histórico de pagamentos (0037) e relatório audit_payment_entries.

Dado o livro antigo, com formas digitadas à mão e datas em UTC
Quando a migração roda
Então cada lançamento passa a ter forma canônica e data de São Paulo, guarda o que
     estava escrito em forma_original/data_original, o payment_method da OS vira a
     lista canônica sem repetição — e a volta restaura exatamente o que havia
"""
import copy
import importlib
from datetime import date
from decimal import Decimal
from io import StringIO

import pytest
from django.apps import apps
from django.core.management import CommandError, call_command

from service_control.models import ServiceOrder
from service_control.payments import normalize_payment_method, normalize_payment_timestamp

migration = importlib.import_module(
    "service_control.migrations.0037_normalize_payment_entries"
)

ORIGINAL_DETAILS = [
    {"id": "1", "amount": 100.0, "forma_pagamento": "PIX", "tipo": "sinal",
     "data": "2026-03-11T01:00:00+00:00"},
    {"id": "2", "amount": 50.0, "forma_pagamento": "Cartão de Crédito", "tipo": "parcial",
     "data": "2026-03-10T12:00:00+00:00", "parcelas": 2},
    {"id": "3", "amount": 10.0, "tipo": "parcial"},
    {"id": "4", "amount": 5.0, "forma_pagamento": "pix", "tipo": "parcial", "data": "ontem"},
    "lixo",
]
ORIGINAL_METHOD = "PIX, PIX, Cartão de Crédito"


@pytest.fixture
def legacy_order(db, client_person):
    return ServiceOrder.objects.create(
        renter=client_person,
        order_date=date(2026, 3, 10),
        total_value=Decimal("200"),
        advance_payment=Decimal("165"),
        payment_details=copy.deepcopy(ORIGINAL_DETAILS),
        payment_method=ORIGINAL_METHOD,
    )


def _forward():
    migration.normalize_entries(apps, None)


def _reverse():
    migration.restore_entries(apps, None)


@pytest.mark.django_db
class TestForward:
    def test_entries_become_canonical_and_local(self, legacy_order):
        _forward()
        legacy_order.refresh_from_db()
        sinal, parcial, sem_nada, ilegivel, lixo = legacy_order.payment_details
        assert sinal == {
            "id": "1", "amount": 100.0, "forma_pagamento": "pix", "tipo": "sinal",
            "data": "2026-03-10T22:00:00-03:00",
            "forma_original": "PIX", "data_original": "2026-03-11T01:00:00+00:00",
            "payment_method_original": ORIGINAL_METHOD,
        }
        assert (parcial["forma_pagamento"], parcial["data"]) == (
            "credito", "2026-03-10T00:00:00-03:00",
        )
        # Sem forma ou sem data: nada é inventado.
        assert sem_nada == {"id": "3", "amount": 10.0, "tipo": "parcial"}
        assert ilegivel["data"] == "ontem"
        assert lixo == "lixo"
        assert legacy_order.payment_method == "pix, credito"

    def test_running_twice_changes_nothing(self, legacy_order):
        _forward()
        legacy_order.refresh_from_db()
        once = copy.deepcopy(legacy_order.payment_details)
        _forward()
        legacy_order.refresh_from_db()
        assert legacy_order.payment_details == once
        assert legacy_order.payment_method == "pix, credito"

    def test_method_only_in_the_text_survives(self, db, client_person):
        # OS de antes do livro: o sinal antigo só existe no texto.
        order = ServiceOrder.objects.create(
            renter=client_person, order_date=date(2026, 3, 10), payment_method="CREDITO",
            payment_details=[{"id": "x", "amount": 10.0, "forma_pagamento": "PIX",
                              "tipo": "parcial", "data": "2026-03-10T10:00:00"}],
        )
        _forward()
        order.refresh_from_db()
        assert order.payment_method == "credito, pix"

    def test_order_without_ledger_is_untouched(self, db, client_person):
        order = ServiceOrder.objects.create(
            renter=client_person, order_date=date(2026, 3, 10), payment_method="PIX",
        )
        _forward()
        order.refresh_from_db()
        assert order.payment_method == "PIX"
        assert order.payment_details is None


@pytest.mark.django_db
class TestReverse:
    def test_restores_exactly(self, legacy_order):
        _forward()
        _reverse()
        legacy_order.refresh_from_db()
        assert legacy_order.payment_details == ORIGINAL_DETAILS
        assert legacy_order.payment_method == ORIGINAL_METHOD

    def test_reverse_keeps_what_was_edited_after(self, admin_client, legacy_order):
        _forward()
        resp = admin_client.patch(
            f"/api/v1/service-orders/{legacy_order.id}/payments/1/",
            {"forma_pagamento": "debito", "data": "2026-03-15"},
            format="json",
        )
        assert resp.status_code == 200, resp.content
        _reverse()
        legacy_order.refresh_from_db()
        sinal = legacy_order.payment_details[0]
        assert (sinal["forma_pagamento"], sinal["data"]) == ("debito", "2026-03-15T00:00:00-03:00")
        assert "forma_original" not in sinal and "data_original" not in sinal

    def test_reverse_keeps_methods_paid_after(self, admin_client, legacy_order):
        _forward()
        resp = admin_client.post(
            f"/api/v1/service-orders/{legacy_order.id}/add-payment/",
            {"payments": [{"amount": 20, "forma_pagamento": "debito"}]},
            format="json",
        )
        assert resp.status_code == 200, resp.content
        _reverse()
        legacy_order.refresh_from_db()
        assert legacy_order.payment_method == ORIGINAL_METHOD + ", debito"
        assert legacy_order.payment_details[:-1] == ORIGINAL_DETAILS

    def test_reverse_keeps_sinal_moved_with_the_order_date(self, legacy_order):
        from service_control.payments import move_sinal_entries_to_date

        _forward()
        legacy_order.refresh_from_db()
        details = legacy_order.payment_details
        assert move_sinal_entries_to_date(details, date(2026, 3, 10), date(2026, 3, 20)) == 1
        legacy_order.payment_details = details
        legacy_order.save(update_fields=["payment_details"])
        _reverse()
        legacy_order.refresh_from_db()
        assert legacy_order.payment_details[0]["data"].startswith("2026-03-20")


@pytest.mark.parametrize("raw", [
    "2026-03-10T12:00:00+00:00", "2026-03-11T01:00:00+00:00", "2026-03-10T09:00:00Z",
    "2026-03-10T14:30:00", "2026-03-10", "2018-01-10", "2026-03-10T00:00:00-03:00",
    "2026-03-10T21:34:06.123456+00:00", "ontem", "2026-13-45",
])
def test_inlined_timestamp_rule_matches_the_write_path(raw):
    # A migração tem cópia congelada da regra; as duas não podem divergir hoje.
    assert migration.normalize_timestamp(raw) == normalize_payment_timestamp(raw)


@pytest.mark.parametrize("raw", [
    "PIX", " Pix ", "CRÉDITO", "Cartão de Crédito", "DÉBITO", "TED", "link de pagamento",
    "Voucher", "Boleto Bancário", "", None,
])
def test_inlined_method_rule_matches_the_write_path(raw):
    assert migration.normalize_method(raw) == normalize_payment_method(raw)


@pytest.mark.django_db
class TestAuditCommand:
    def test_requires_dry_run(self):
        with pytest.raises(CommandError):
            call_command("audit_payment_entries", stdout=StringIO())

    def test_reports_without_writing(self, legacy_order, client_person):
        drifted = ServiceOrder.objects.create(
            renter=client_person, order_date=date(2026, 3, 10),
            total_value=Decimal("100"), advance_payment=Decimal("999"),
            payment_details=[{"id": "z", "amount": 100.0, "forma_pagamento": "Boleto",
                              "tipo": "sinal", "data": "2026-03-10T10:00:00-03:00"}],
        )
        before = copy.deepcopy(legacy_order.payment_details)
        out = StringIO()
        call_command("audit_payment_entries", "--dry-run", stdout=out)
        report = out.getvalue()

        # 01:00 UTC do dia 11 era lido como dia 11; em São Paulo é dia 10.
        assert f"OS {legacy_order.id} lançamento 1: 2026-03-11 -> 2026-03-10" in report
        assert "boleto" in report
        assert f"OS {drifted.id}: advance_payment 999.00, livro 100.00" in report
        legacy_order.refresh_from_db()
        assert legacy_order.payment_details == before

    def test_unreadable_amount_is_reported_not_fatal(self, db, client_person):
        sujo = ServiceOrder.objects.create(
            renter=client_person, order_date=date(2026, 3, 10),
            total_value=Decimal("100"), advance_payment=Decimal("0"),
            payment_details=[{"id": "x", "amount": "cem", "forma_pagamento": "pix",
                              "tipo": "sinal", "data": "2026-03-10T10:00:00-03:00"}],
        )
        out = StringIO()
        call_command("audit_payment_entries", "--dry-run", stdout=out)
        assert f"OS {sujo.id} lançamento x: valor 'cem'" in out.getvalue()

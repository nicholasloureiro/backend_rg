"""
Unit tests for service_control/payments.py — o livro de pagamentos da OS.

Given the sinal entries stored on an OS and the list sent by the form
When they are reconciled
Then entries that are still there keep their id and date, new ones are
     appended, removed ones leave, and nothing that is not a sinal is touched
"""
from datetime import date, datetime

import pytest

from service_control.payments import (
    PaymentLedgerError,
    build_payment_entry,
    entry_local_date_time,
    move_sinal_entries_to_date,
    normalize_payment_method,
    payment_methods_string,
    recompute_advance_payment,
    reconcile_form_sinal,
    reconcile_sinal_entries,
    sinal_total,
)


class TestNormalizePaymentMethod:
    @pytest.mark.parametrize("raw, expected", [
        ("PIX", "pix"),
        (" Pix ", "pix"),
        ("Dinheiro", "dinheiro"),
        ("CRÉDITO", "credito"),
        ("Cartão de Crédito", "credito"),
        ("credito", "credito"),
        ("DÉBITO", "debito"),
        ("cartao de debito", "debito"),
        ("Transferência", "transferencia"),
        ("TED", "transferencia"),
        ("Link", "link"),
        ("link de pagamento", "link"),
        ("Voucher", "voucher"),
        ("Boleto Bancário", "boleto_bancario"),
        ("", ""),
        (None, ""),
        (123, "123"),
    ])
    def test_canonical_key(self, raw, expected):
        assert normalize_payment_method(raw) == expected

    def test_methods_string_is_deduped_and_canonical(self):
        entries = [
            {"forma_pagamento": "PIX"},
            {"forma_pagamento": "pix"},
            {"forma_pagamento": "Crédito"},
            {"forma_pagamento": ""},
            "lixo",
        ]
        assert payment_methods_string(entries) == "pix, credito"
        assert payment_methods_string([]) is None


class TestBuildPaymentEntryParcelas:
    def test_parcelas_kept_for_credito(self):
        entry = build_payment_entry(100, "Crédito", "sinal", parcelas=3)
        assert entry["parcelas"] == 3

    @pytest.mark.parametrize("forma", ["pix", "DEBITO", "dinheiro"])
    def test_parcelas_dropped_for_other_methods(self, forma):
        assert "parcelas" not in build_payment_entry(100, forma, "sinal", parcelas=3)

    def test_no_parcelas_key_when_not_informed(self):
        assert "parcelas" not in build_payment_entry(100, "credito", "sinal")


def _sinal(id_, amount, forma="pix", data="2026-03-10T14:30:00", **extra):
    return {"id": id_, "amount": amount, "forma_pagamento": forma, "tipo": "sinal", "data": data, **extra}


RESTANTE = {
    "id": "r1",
    "amount": 300.0,
    "forma_pagamento": "credito",
    "tipo": "restante",
    "data": "2026-03-15T16:00:00",
}


class TestReconcileSinalEntries:
    def test_empty_incoming_keeps_everything(self):
        existing = [_sinal("s1", 150.0), RESTANTE]
        assert reconcile_sinal_entries(existing, []) == existing

    def test_same_entry_without_id_keeps_id_and_date(self):
        existing = [_sinal("s1", 150.0, forma="PIX")]
        result = reconcile_sinal_entries(
            existing, [{"amount": 150, "forma_pagamento": "pix"}]
        )
        assert len(result) == 1
        assert result[0]["id"] == "s1"
        assert result[0]["data"] == "2026-03-10T14:30:00"
        assert result[0]["amount"] == 150.0

    def test_id_match_updates_amount_and_method_but_not_date(self):
        existing = [_sinal("s1", 150.0)]
        result = reconcile_sinal_entries(
            existing,
            [{"id": "s1", "amount": "200.00", "forma_pagamento": "Débito", "data": "2026-04-01"}],
        )
        assert result == [_sinal("s1", 200.0, forma="debito")]

    def test_id_matches_win_over_fallback_matches(self):
        existing = [_sinal("s1", 100.0), _sinal("s2", 100.0, data="2026-03-11T10:00:00")]
        result = reconcile_sinal_entries(
            existing,
            [
                {"amount": 100, "forma_pagamento": "pix"},
                {"id": "s1", "amount": 100, "forma_pagamento": "pix"},
            ],
        )
        assert [e["id"] for e in result] == ["s1", "s2"]
        assert [e["data"] for e in result] == ["2026-03-10T14:30:00", "2026-03-11T10:00:00"]

    def test_new_entry_is_appended_and_missing_one_removed(self):
        existing = [_sinal("s1", 150.0), RESTANTE, _sinal("s2", 50.0, forma="dinheiro")]
        result = reconcile_sinal_entries(
            existing,
            [
                {"id": "s1", "amount": 150, "forma_pagamento": "pix"},
                {"amount": 80, "forma_pagamento": "credito", "parcelas": 2, "data": date(2026, 3, 12)},
            ],
        )
        assert [e["id"] for e in result[:2]] == ["s1", "r1"]
        new = result[2]
        assert len(result) == 3
        assert new["id"] not in ("s1", "s2", "r1")
        assert new["tipo"] == "sinal"
        assert new["amount"] == 80.0
        assert new["forma_pagamento"] == "credito"
        assert new["parcelas"] == 2
        assert new["data"].startswith("2026-03-12")

    def test_non_sinal_entries_are_never_touched(self):
        estorno = {"id": "e1", "amount": 20.0, "forma_pagamento": "pix", "tipo": "estorno", "data": "x"}
        legacy_without_tipo = {"amount": 10.0, "forma_pagamento": "pix"}
        existing = [RESTANTE, estorno, legacy_without_tipo, _sinal("s1", 150.0)]
        result = reconcile_sinal_entries(existing, [{"amount": 90, "forma_pagamento": "pix"}])
        assert result[:3] == [RESTANTE, estorno, legacy_without_tipo]
        assert len(result) == 4
        assert result[3]["amount"] == 90.0

    def test_incoming_id_of_a_non_sinal_entry_is_ignored(self):
        existing = [_sinal("s1", 150.0), RESTANTE]
        result = reconcile_sinal_entries(
            existing,
            [
                {"id": "s1", "amount": 150, "forma_pagamento": "pix"},
                {"id": "r1", "amount": 300, "forma_pagamento": "credito"},
            ],
        )
        assert result == existing

    def test_only_non_sinal_ids_incoming_keeps_existing_sinal(self):
        existing = [_sinal("s1", 150.0), RESTANTE]
        result = reconcile_sinal_entries(
            existing, [{"id": "r1", "amount": 300, "forma_pagamento": "credito"}]
        )
        assert result == existing

    def test_zero_or_method_less_entries_are_ignored(self):
        existing = [_sinal("s1", 150.0)]
        incoming = [
            {"amount": 0, "forma_pagamento": "pix"},
            {"amount": 50, "forma_pagamento": ""},
            {"amount": "abc", "forma_pagamento": "pix"},
            {"amount": None, "forma_pagamento": None},
            "lixo",
        ]
        assert reconcile_sinal_entries(existing, incoming) == existing

    def test_matched_entry_without_id_gets_one(self):
        existing = [{"amount": 150.0, "forma_pagamento": "PIX", "tipo": "sinal", "data": "d"}]
        result = reconcile_sinal_entries(existing, [{"amount": 150, "forma_pagamento": "pix"}])
        assert result[0]["id"]
        assert result[0]["data"] == "d"

    def test_parcelas_follow_the_method(self):
        existing = [_sinal("s1", 150.0, forma="credito", parcelas=3)]
        kept = reconcile_sinal_entries(
            existing, [{"id": "s1", "amount": 150, "forma_pagamento": "credito"}]
        )
        assert kept[0]["parcelas"] == 3
        changed = reconcile_sinal_entries(
            existing, [{"id": "s1", "amount": 150, "forma_pagamento": "credito", "parcelas": 6}]
        )
        assert changed[0]["parcelas"] == 6
        to_pix = reconcile_sinal_entries(
            existing, [{"id": "s1", "amount": 150, "forma_pagamento": "pix", "parcelas": 6}]
        )
        assert "parcelas" not in to_pix[0]

    def test_existing_is_not_mutated(self):
        existing = [_sinal("s1", 150.0)]
        reconcile_sinal_entries(existing, [{"id": "s1", "amount": 10, "forma_pagamento": "debito"}])
        assert existing == [_sinal("s1", 150.0)]

    def test_voucher_entry_is_never_dropped_nor_edited(self):
        voucher = _sinal("v1", 100.0, forma="voucher", voucher_id=7)
        existing = [voucher, _sinal("s1", 50.0)]
        result = reconcile_sinal_entries(existing, [{"amount": 60, "forma_pagamento": "pix"}])
        assert result[0] == voucher
        assert len(result) == 2
        edited = reconcile_sinal_entries(
            existing, [{"id": "v1", "amount": 999, "forma_pagamento": "voucher"}]
        )
        assert edited[0] == voucher

    def test_new_voucher_entry_is_refused(self):
        with pytest.raises(PaymentLedgerError) as error:
            reconcile_sinal_entries([], [{"amount": 60, "forma_pagamento": "Voucher"}])
        assert "voucher" in str(error.value).lower()

    def test_turning_an_entry_into_voucher_is_refused(self):
        with pytest.raises(PaymentLedgerError):
            reconcile_sinal_entries(
                [_sinal("s1", 60.0)], [{"id": "s1", "amount": 60, "forma_pagamento": "voucher"}]
            )

    def test_none_existing(self):
        result = reconcile_sinal_entries(None, [{"amount": 60, "forma_pagamento": "pix"}])
        assert len(result) == 1



class TestReconcileFormSinal:
    """O formulário atual manda o valor pago inteiro como uma linha de sinal."""

    LEDGER = [_sinal("a", 100.0), {**RESTANTE, "amount": 200.0, "tipo": "parcial"}]

    def test_summary_echo_keeps_the_ledger(self):
        result = reconcile_form_sinal(
            self.LEDGER,
            [{"amount": 300.0, "forma_pagamento": "pix, credito"}],
            advance_payment="300.00",
            payment_method="pix, credito",
        )
        assert result == self.LEDGER
        assert result is not self.LEDGER

    def test_echo_matches_the_stored_advance_even_when_the_ledger_disagrees(self):
        result = reconcile_form_sinal(
            self.LEDGER,
            [{"amount": 250.0, "forma_pagamento": "PIX, Cartão de Crédito"}],
            advance_payment="250.00",
            payment_method="PIX, Cartão de Crédito",
        )
        assert result == self.LEDGER

    def test_edited_summary_is_refused(self):
        with pytest.raises(PaymentLedgerError) as error:
            reconcile_form_sinal(
                self.LEDGER,
                [{"amount": 350.0, "forma_pagamento": "pix, credito"}],
                advance_payment="300.00",
                payment_method="pix, credito",
            )
        assert "pagamento" in str(error.value).lower()

    def test_id_less_change_next_to_non_sinal_money_is_refused(self):
        with pytest.raises(PaymentLedgerError):
            reconcile_form_sinal(
                self.LEDGER,
                [{"amount": 120.0, "forma_pagamento": "pix"}],
                advance_payment="300.00",
                payment_method="pix, credito",
            )

    def test_id_less_resend_of_the_real_sinal_is_accepted(self):
        result = reconcile_form_sinal(
            self.LEDGER,
            [{"amount": 100.0, "forma_pagamento": "PIX"}],
            advance_payment="300.00",
            payment_method="pix, credito",
        )
        assert result == self.LEDGER

    def test_rows_with_ids_follow_the_plain_reconciliation(self):
        result = reconcile_form_sinal(
            self.LEDGER,
            [{"id": "a", "amount": 100.0, "forma_pagamento": "pix"},
             {"amount": 40.0, "forma_pagamento": "dinheiro"}],
            advance_payment="300.00",
            payment_method="pix, credito",
        )
        assert [e["amount"] for e in result] == [100.0, 200.0, 40.0]

    def test_sinal_only_ledger_change_is_accepted(self):
        result = reconcile_form_sinal(
            [_sinal("a", 100.0)],
            [{"amount": 120.0, "forma_pagamento": "debito"}],
            advance_payment="100.00",
            payment_method="pix",
        )
        assert [(e["forma_pagamento"], e["amount"]) for e in result] == [("debito", 120.0)]

    def test_new_voucher_row_keeps_the_voucher_message(self):
        with pytest.raises(PaymentLedgerError) as error:
            reconcile_form_sinal(
                self.LEDGER,
                [{"amount": 10.0, "forma_pagamento": "voucher"}],
                advance_payment="300.00",
                payment_method="pix, credito",
            )
        assert "voucher" in str(error.value).lower()


class TestTotals:
    def test_sinal_total_ignores_other_types(self):
        entries = [_sinal("s1", 150.0), _sinal("s2", 50.5), RESTANTE]
        assert sinal_total(entries) == pytest.approx(200.5)
        assert float(recompute_advance_payment(entries)) == pytest.approx(500.5)
        assert sinal_total(None) == 0


class TestEntryLocalDateTime:
    @pytest.mark.parametrize("data, expected", [
        # sem fuso: já é o relógio de São Paulo
        ("2026-03-10T14:30:00", ("2026-03-10", "14:30:00")),
        # 01:00 UTC ainda é dia 10 em São Paulo
        ("2026-03-11T01:00:00+00:00", ("2026-03-10", "22:00:00")),
        ("2026-03-10T21:34:06.123456+00:00", ("2026-03-10", "18:34:06")),
        ("2026-03-10T09:00:00-03:00", ("2026-03-10", "09:00:00")),
        ("2026-03-10T09:00:00Z", ("2026-03-10", "06:00:00")),
        # só a data: meio-dia UTC (formato antigo) e meia-noite local (novo)
        ("2026-03-10T12:00:00+00:00", ("2026-03-10", None)),
        ("2026-03-10T00:00:00-03:00", ("2026-03-10", None)),
        ("2026-03-10", ("2026-03-10", None)),
        ("", (None, None)),
        (None, (None, None)),
        ("ontem", (None, None)),
        (20260310, (None, None)),
    ])
    def test_local_date_and_time(self, data, expected):
        assert entry_local_date_time({"data": data}) == expected

    def test_entry_that_is_not_a_dict(self):
        assert entry_local_date_time("lixo") == (None, None)


class TestMoveSinalEntriesToDate:
    def test_only_sinal_entries_of_the_old_day_move(self):
        entries = [
            _sinal("s1", 100.0, data="2026-03-10T14:30:00"),
            _sinal("s2", 100.0, data="2026-03-11T01:00:00+00:00"),
            _sinal("s3", 100.0, data="2026-03-10T12:00:00+00:00"),
            _sinal("s4", 100.0, data="2026-03-12T10:00:00"),
            {**RESTANTE, "data": "2026-03-10T16:00:00"},
        ]
        moved = move_sinal_entries_to_date(entries, date(2026, 3, 10), date(2026, 3, 20))
        assert moved == 3
        assert entries[0]["data"] == "2026-03-20T14:30:00"
        # mantém a hora local; passa a guardar o fuso de São Paulo
        assert entries[1]["data"] == "2026-03-20T22:00:00-03:00"
        assert entries[2]["data"] == "2026-03-20T12:00:00+00:00"
        assert entries[3]["data"] == "2026-03-12T10:00:00"
        assert entries[4]["data"] == "2026-03-10T16:00:00"

    def test_moved_entry_reads_back_on_the_new_day(self):
        entries = [_sinal("s1", 1.0, data="2026-03-11T02:59:59+00:00")]
        move_sinal_entries_to_date(entries, date(2026, 3, 10), date(2026, 7, 1))
        assert entry_local_date_time(entries[0]) == ("2026-07-01", "23:59:59")

    def test_nothing_to_move(self):
        assert move_sinal_entries_to_date(None, date(2026, 3, 10), date(2026, 3, 20)) == 0
        assert move_sinal_entries_to_date([], date(2026, 3, 10), date(2026, 3, 20)) == 0

    def test_datetime_object_in_build_is_untouched(self):
        entry = build_payment_entry(1, "pix", "sinal", data=datetime(2026, 3, 10, 9, 0))
        assert entry["data"] == "2026-03-10T09:00:00"

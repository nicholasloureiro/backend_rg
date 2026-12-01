"""
Unit tests for service_control/payments.py — o livro de pagamentos da OS.

Given the sinal entries stored on an OS and the list sent by the form
When they are reconciled
Then entries that are still there keep their id and date, new ones are
     appended, removed ones leave, and nothing that is not a sinal is touched
"""
from datetime import date, datetime
from decimal import Decimal
from types import SimpleNamespace
from unittest import mock
from zoneinfo import ZoneInfo

import pytest

from service_control.payments import (
    PaymentLedgerError,
    build_payment_entry,
    canonical_methods_string,
    entry_local_date_time,
    iter_transactions,
    move_sinal_entries_to_date,
    normalize_payment_method,
    normalize_payment_timestamp,
    parse_parcelas,
    payment_method_label,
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
        # O que já foi pago fica no lançamento "a" (mesmo id e dia); só os 20 a
        # mais viram lançamento novo de hoje. Antes, o valor inteiro mudava de dia.
        assert [(e["forma_pagamento"], e["amount"]) for e in result] == [
            ("debito", 100.0),
            ("debito", 20.0),
        ]
        assert result[0]["id"] == "a"
        assert result[0]["data"] == _sinal("a", 100.0)["data"]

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

    def test_moved_entry_forgets_its_pre_migration_date(self):
        # Senão a volta da migração 0037 devolveria o sinal ao dia antigo.
        entries = [_sinal("s1", 1.0, data="2026-03-10T14:30:00-03:00")]
        entries[0]["data_original"] = "2026-03-10T17:30:00+00:00"
        move_sinal_entries_to_date(entries, date(2026, 3, 10), date(2026, 3, 20))
        assert "data_original" not in entries[0]

    def test_date_only_entry_on_old_dst_start_day(self):
        # 2018-11-04 começou o horário de verão à meia-noite: 00:00 não existiu.
        entry = {"data": normalize_payment_timestamp("2018-11-04")}
        assert entry_local_date_time(entry) == ("2018-11-04", None)
        move_sinal_entries_to_date(
            [{**entry, "tipo": "sinal"}], date(2018, 11, 4), date(2018, 11, 10)
        )

    def test_date_only_entry_moved_stays_date_only(self):
        entries = [_sinal("s1", 1.0, data="2018-11-04T00:00:00-03:00")]
        move_sinal_entries_to_date(entries, date(2018, 11, 4), date(2026, 3, 20))
        assert entry_local_date_time(entries[0]) == ("2026-03-20", None)

    def test_nothing_to_move(self):
        assert move_sinal_entries_to_date(None, date(2026, 3, 10), date(2026, 3, 20)) == 0
        assert move_sinal_entries_to_date([], date(2026, 3, 10), date(2026, 3, 20)) == 0

    def test_naive_datetime_in_build_is_sao_paulo_wall_clock(self):
        # Antes ficava sem fuso; agora o lançamento novo sempre leva o de São Paulo.
        entry = build_payment_entry(1, "pix", "sinal", data=datetime(2026, 3, 10, 9, 0))
        assert entry["data"] == "2026-03-10T09:00:00-03:00"


# 23:30 em São Paulo já é 02:30 do dia seguinte em UTC: é a hora em que o
# lançamento "mudava de dia" no caixa.
LATE_NIGHT_UTC = datetime(2026, 3, 11, 2, 30, tzinfo=ZoneInfo("UTC"))


class TestNormalizePaymentTimestamp:
    @pytest.mark.parametrize("raw, expected", [
        # meio-dia UTC era o marcador de "só a data": vira meia-noite local
        ("2026-03-10T12:00:00+00:00", "2026-03-10T00:00:00-03:00"),
        # com fuso: convertido para São Paulo
        ("2026-03-11T01:00:00+00:00", "2026-03-10T22:00:00-03:00"),
        ("2026-03-10T21:34:06.123456+00:00", "2026-03-10T18:34:06-03:00"),
        ("2026-03-10T09:00:00Z", "2026-03-10T06:00:00-03:00"),
        ("2026-03-10T09:00:00-03:00", "2026-03-10T09:00:00-03:00"),
        # sem fuso: já é o relógio de São Paulo
        ("2026-03-10T14:30:00", "2026-03-10T14:30:00-03:00"),
        # só a data
        ("2026-03-10", "2026-03-10T00:00:00-03:00"),
        (date(2026, 3, 10), "2026-03-10T00:00:00-03:00"),
        (datetime(2026, 3, 10, 9, 0), "2026-03-10T09:00:00-03:00"),
        (datetime(2026, 3, 10, 15, 0, tzinfo=ZoneInfo("UTC")), "2026-03-10T12:00:00-03:00"),
        # horário de verão antigo: o fuso de São Paulo da época, não -03:00 fixo
        ("2018-01-10", "2018-01-10T00:00:00-02:00"),
    ])
    def test_rules_table(self, raw, expected):
        assert normalize_payment_timestamp(raw) == expected

    def test_already_normalized_is_stable(self):
        once = normalize_payment_timestamp("2026-03-11T01:00:00+00:00")
        assert normalize_payment_timestamp(once) == once

    @pytest.mark.parametrize("raw", ["ontem", "2026-13-45"])
    def test_unreadable_text_is_kept(self, raw):
        # O livro antigo não pode perder o que estava escrito.
        assert normalize_payment_timestamp(raw) == raw

    def test_none_is_now_in_sao_paulo(self):
        with mock.patch("django.utils.timezone.now", return_value=LATE_NIGHT_UTC):
            assert normalize_payment_timestamp(None) == "2026-03-10T23:30:00-03:00"
            assert normalize_payment_timestamp("") == "2026-03-10T23:30:00-03:00"

    def test_new_entry_at_2330_stays_on_the_local_day(self):
        with mock.patch("django.utils.timezone.now", return_value=LATE_NIGHT_UTC):
            entry = build_payment_entry(50, "PIX", "parcial")
        assert entry["data"] == "2026-03-10T23:30:00-03:00"
        assert entry_local_date_time(entry) == ("2026-03-10", "23:30:00")


class TestBuildPaymentEntryCanonical:
    @pytest.mark.parametrize("raw, expected", [
        ("PIX", "pix"), ("Cartão de Crédito", "credito"), ("DÉBITO", "debito"), ("", ""),
    ])
    def test_forma_is_stored_canonical(self, raw, expected):
        assert build_payment_entry(10, raw, "sinal")["forma_pagamento"] == expected


class TestParcelas:
    @pytest.mark.parametrize("raw, expected", [
        (None, None), ("", None), (1, 1), ("3", 3), (24, 24),
    ])
    def test_valid(self, raw, expected):
        assert parse_parcelas(raw) == expected

    @pytest.mark.parametrize("raw", [0, 25, -1, "dez", 2.5, True])
    def test_invalid_is_refused_in_portuguese(self, raw):
        with pytest.raises(PaymentLedgerError) as error:
            parse_parcelas(raw)
        assert "parcelas" in str(error.value).lower()


class TestMethodHelpers:
    def test_canonical_methods_string(self):
        assert canonical_methods_string("PIX, pix, Crédito") == "pix, credito"
        assert canonical_methods_string("") is None
        assert canonical_methods_string(None) is None

    @pytest.mark.parametrize("key, label", [
        ("pix", "PIX"),
        ("dinheiro", "Dinheiro"),
        ("credito", "Crédito"),
        ("debito", "Débito"),
        ("transferencia", "Transferência"),
        ("link", "Link de pagamento"),
        ("voucher", "Voucher"),
        ("nao_informado", "Não informado"),
        ("boleto_bancario", "Boleto bancario"),
    ])
    def test_label(self, key, label):
        assert payment_method_label(key) == label


class TestIterTransactions:
    def _order(self, **kw):
        defaults = {
            "id": 7,
            "order_date": date(2026, 1, 5),
            "advance_payment": None,
            "remaining_payment": None,
            "payment_details": None,
            "payment_method": None,
            "data_devolvido": None,
            "service_order_phase": None,
        }
        defaults.update(kw)
        return SimpleNamespace(**defaults)

    def test_ledger_entries_are_canonical_signed_and_local(self):
        order = self._order(payment_details=[
            {"id": "a", "amount": 100.0, "forma_pagamento": "PIX", "tipo": "sinal",
             "data": "2026-01-06T01:00:00+00:00"},
            {"id": "b", "amount": 30.0, "forma_pagamento": "Crédito", "tipo": "estorno",
             "data": "2026-01-07T12:00:00+00:00", "parcelas": 3},
            {"id": "c", "amount": 0, "forma_pagamento": "pix", "tipo": "parcial"},
            {"id": "d", "amount": 20.0, "forma_pagamento": "", "tipo": "indenizacao"},
            "lixo",
        ])
        rows = list(iter_transactions(order))
        assert [(r["entry_id"], r["tipo"], r["amount"], r["method"], r["date"], r["time"])
                for r in rows] == [
            ("a", "sinal", Decimal("100.0"), "pix", "2026-01-05", "22:00:00"),
            ("b", "estorno", Decimal("-30.0"), "credito", "2026-01-07", None),
            ("d", "indenizacao", Decimal("20.0"), "nao_informado", "2026-01-05", None),
        ]
        assert rows[1]["parcelas"] == 3
        assert rows[0]["parcelas"] is None

    def test_legacy_sinal_without_ledger(self):
        order = self._order(advance_payment=Decimal("45"), payment_method="CREDITO, PIX")
        assert list(iter_transactions(order)) == [{
            "entry_id": None, "tipo": "sinal", "amount": Decimal("45"), "method": "credito",
            "parcelas": None, "date": "2026-01-05", "time": None,
        }]

    def test_balance_of_finished_order_is_not_received(self):
        # Antes o leitor inventava um "restante" com o saldo de toda OS FINALIZADO;
        # saldo não é dinheiro recebido (finalizar sem receber deixava saldo).
        order = self._order(
            advance_payment=Decimal("0"), remaining_payment=Decimal("70"), payment_method="PIX",
            data_devolvido=datetime(2026, 1, 20, 1, 0, tzinfo=ZoneInfo("UTC")),
            service_order_phase=SimpleNamespace(name="FINALIZADO"),
        )
        assert list(iter_transactions(order)) == []

    def test_restante_in_ledger_skips_legacy_restante(self):
        order = self._order(
            remaining_payment=Decimal("70"),
            service_order_phase=SimpleNamespace(name="FINALIZADO"),
            payment_details=[{"id": "r", "amount": 70.0, "forma_pagamento": "pix",
                              "tipo": "restante", "data": "2026-01-20"}],
        )
        assert [r["entry_id"] for r in iter_transactions(order)] == ["r"]

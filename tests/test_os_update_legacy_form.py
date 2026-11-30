"""
BDD — o formulário de edição atual (RG/src/utils/osMappers.js + osPayload.js)
reenviando o sinal que leu do detalhe da OS.

O detalhe devolve pagamento.sinal = advance_payment (TUDO o que foi pago, não só
o sinal) e pagamento.forma_pagamento = payment_method ("pix, credito"). O
formulário vira isso numa linha única {amount: sinal, forma_pagamento: "pix,
credito"} e a manda de volta a cada gravação e a cada rascunho automático.

Cenário: abrir e gravar sem mexer no pagamento
    Given an OS with a sinal and a parcial (or restante) in the ledger
    When the form resends the summary line it read from the detail
    Then the ledger, advance_payment and remaining_payment stay the same
    And repeating load + save never makes the paid amount grow

Cenário: editar a linha resumo
    Given the same OS
    When the attendant changes the summary amount, or adds a row next to it
    Then the full save is refused with a pt-BR message and nothing changes
    And the draft keeps the ledger and returns a pagamento_recusado warning
"""
from datetime import date
from decimal import Decimal

import pytest

from service_control.models import ServiceOrder, ServiceOrderPhase

LEDGER = [
    {"id": "a", "amount": 100.0, "forma_pagamento": "pix", "tipo": "sinal",
     "data": "2026-03-10T09:00:00-03:00"},
    {"id": "b", "amount": 200.0, "forma_pagamento": "credito", "tipo": "parcial",
     "data": "2026-03-12T16:00:00-03:00"},
]


def _make_order(client_person, attendant_user, payment_details, advance, method, total="1000.00"):
    phase, _ = ServiceOrderPhase.objects.get_or_create(name="EM_PRODUCAO")
    return ServiceOrder.objects.create(
        renter=client_person,
        employee=attendant_user,
        attendant=attendant_user,
        order_date=date(2026, 3, 10),
        service_order_phase=phase,
        total_value=Decimal(total),
        advance_payment=Decimal(advance),
        service_type="Aluguel",
        payment_details=payment_details,
        payment_method=method,
    )


@pytest.fixture
def order(db, client_person, attendant_user):
    return _make_order(
        client_person, attendant_user, [dict(e) for e in LEDGER], "300.00", "pix, credito"
    )


def _form_rows(client, order):
    """Linhas de sinal exatamente como osMappers.js monta a partir do detalhe."""
    response = client.get(f"/api/v1/service-orders/{order.id}/")
    assert response.status_code == 200, response.content
    pagamento = response.data["ordem_servico"]["pagamento"]
    assert isinstance(pagamento["sinal"], (int, float))
    return pagamento, [
        {"amount": pagamento["sinal"], "forma_pagamento": pagamento["forma_pagamento"] or None}
    ]


def _payload(pagamento, rows):
    """Corpo como osPayload.buildServiceOrderPayload envia."""
    return {
        "ordem_servico": {
            "is_partnership": False,
            "partnership_type": "",
            "pagamento": {
                "total": pagamento["total"],
                "sinal": {
                    "total": round(sum(r["amount"] for r in rows), 2),
                    "pagamentos": rows,
                },
                "restante": pagamento["restante"],
            },
        }
    }


def _put(client, order, body, draft=False):
    suffix = "?draft=true" if draft else ""
    return client.put(
        f"/api/v1/service-orders/{order.id}/update/{suffix}", body, format="json"
    )


@pytest.mark.django_db
class TestUnchangedSummaryEcho:
    def test_full_save_keeps_ledger_and_paid_amount(self, attendant_client, order):
        pagamento, rows = _form_rows(attendant_client, order)
        response = _put(attendant_client, order, _payload(pagamento, rows))
        assert response.status_code == 200, response.content
        order.refresh_from_db()
        assert order.payment_details == LEDGER
        assert order.advance_payment == Decimal("300.00")
        assert order.remaining_payment == Decimal("700.00")
        assert order.payment_method == "pix, credito"

    @pytest.mark.parametrize("draft", [True, False])
    def test_repeated_load_and_save_never_grows(self, attendant_client, order, draft):
        seen = []
        for _ in range(3):
            pagamento, rows = _form_rows(attendant_client, order)
            response = _put(attendant_client, order, _payload(pagamento, rows), draft=draft)
            assert response.status_code == 200, response.content
            order.refresh_from_db()
            seen.append((order.advance_payment, order.payment_method))
        assert seen == [(Decimal("300.00"), "pix, credito")] * 3
        assert order.payment_details == LEDGER

    def test_single_method_with_restante(self, attendant_client, client_person, attendant_user):
        ledger = [
            {"id": "s", "amount": 100.0, "forma_pagamento": "pix", "tipo": "sinal", "data": "d1"},
            {"id": "r", "amount": 200.0, "forma_pagamento": "pix", "tipo": "restante", "data": "d2"},
        ]
        order = _make_order(client_person, attendant_user, [dict(e) for e in ledger], "300.00", "pix")
        pagamento, rows = _form_rows(attendant_client, order)
        assert _put(attendant_client, order, _payload(pagamento, rows)).status_code == 200
        order.refresh_from_db()
        assert order.payment_details == ledger
        assert order.advance_payment == Decimal("300.00")

    def test_two_sinals_with_different_methods(self, attendant_client, client_person, attendant_user):
        ledger = [
            {"id": "s1", "amount": 100.0, "forma_pagamento": "pix", "tipo": "sinal", "data": "d1"},
            {"id": "s2", "amount": 50.0, "forma_pagamento": "credito", "tipo": "sinal", "data": "d2"},
        ]
        order = _make_order(
            client_person, attendant_user, [dict(e) for e in ledger], "150.00", "pix, credito"
        )
        pagamento, rows = _form_rows(attendant_client, order)
        assert _put(attendant_client, order, _payload(pagamento, rows)).status_code == 200
        order.refresh_from_db()
        assert order.payment_details == ledger
        assert order.advance_payment == Decimal("150.00")

    def test_legacy_method_spelling_still_counts_as_echo(
        self, attendant_client, client_person, attendant_user
    ):
        order = _make_order(
            client_person, attendant_user, [dict(e) for e in LEDGER], "300.00",
            "PIX, Cartão de Crédito",
        )
        pagamento, rows = _form_rows(attendant_client, order)
        assert _put(attendant_client, order, _payload(pagamento, rows)).status_code == 200
        order.refresh_from_db()
        assert order.payment_details == LEDGER
        assert order.advance_payment == Decimal("300.00")

    def test_legacy_order_without_ledger(self, attendant_client, client_person, attendant_user):
        order = _make_order(client_person, attendant_user, None, "300.00", "pix, credito")
        pagamento, rows = _form_rows(attendant_client, order)
        assert _put(attendant_client, order, _payload(pagamento, rows)).status_code == 200
        order.refresh_from_db()
        assert not order.payment_details
        assert order.advance_payment == Decimal("300.00")
        assert order.remaining_payment == Decimal("700.00")


@pytest.mark.django_db
class TestEditedSummaryIsRefused:
    def _edited(self, client, order, amount=None, extra_rows=()):
        pagamento, rows = _form_rows(client, order)
        if amount is not None:
            rows[0]["amount"] = amount
        return _payload(pagamento, rows + list(extra_rows))

    @pytest.mark.parametrize(
        "amount, extra",
        [
            (350.0, ()),
            (None, ({"amount": 50.0, "forma_pagamento": "pix"},)),
        ],
        ids=["summary-amount-changed", "row-added-next-to-summary"],
    )
    def test_full_save_is_400_and_nothing_changes(self, attendant_client, order, amount, extra):
        body = self._edited(attendant_client, order, amount, extra)
        response = _put(attendant_client, order, body)
        assert response.status_code == 400, response.content
        assert "pagamento" in response.data["error"].lower()
        order.refresh_from_db()
        assert order.payment_details == LEDGER
        assert order.advance_payment == Decimal("300.00")

    def test_single_method_amount_change_is_400(
        self, attendant_client, client_person, attendant_user
    ):
        ledger = [
            {"id": "s", "amount": 100.0, "forma_pagamento": "pix", "tipo": "sinal", "data": "d1"},
            {"id": "r", "amount": 200.0, "forma_pagamento": "pix", "tipo": "restante", "data": "d2"},
        ]
        order = _make_order(client_person, attendant_user, [dict(e) for e in ledger], "300.00", "pix")
        body = self._edited(attendant_client, order, amount=350.0)
        assert _put(attendant_client, order, body).status_code == 400
        order.refresh_from_db()
        assert order.payment_details == ledger

    def test_draft_warns_and_never_grows(self, attendant_client, order):
        body = self._edited(
            attendant_client, order, extra_rows=({"amount": 50.0, "forma_pagamento": "pix"},)
        )
        for _ in range(3):
            response = _put(attendant_client, order, body, draft=True)
            assert response.status_code == 200, response.content
            assert [w["code"] for w in response.data["warnings"]] == ["pagamento_recusado"]
        order.refresh_from_db()
        assert order.payment_details == LEDGER
        assert order.advance_payment == Decimal("300.00")

    def test_composite_method_on_sinal_only_ledger_is_400(
        self, attendant_client, client_person, attendant_user
    ):
        ledger = [
            {"id": "s1", "amount": 100.0, "forma_pagamento": "pix", "tipo": "sinal", "data": "d1"},
            {"id": "s2", "amount": 50.0, "forma_pagamento": "credito", "tipo": "sinal", "data": "d2"},
        ]
        order = _make_order(
            client_person, attendant_user, [dict(e) for e in ledger], "150.00", "pix, credito"
        )
        body = self._edited(attendant_client, order, amount=180.0)
        assert _put(attendant_client, order, body).status_code == 400
        order.refresh_from_db()
        assert order.payment_details == ledger


@pytest.mark.django_db
class TestRealChangesStillApply:
    def test_sinal_only_order_changing_method_replaces_the_sinal(
        self, attendant_client, client_person, attendant_user
    ):
        ledger = [{"id": "s", "amount": 100.0, "forma_pagamento": "pix", "tipo": "sinal", "data": "d1"}]
        order = _make_order(client_person, attendant_user, [dict(e) for e in ledger], "100.00", "pix")
        pagamento, rows = _form_rows(attendant_client, order)
        rows[0]["forma_pagamento"] = "dinheiro"
        response = _put(attendant_client, order, _payload(pagamento, rows))
        assert response.status_code == 200, response.content
        order.refresh_from_db()
        assert [(e["forma_pagamento"], e["amount"]) for e in order.payment_details] == [
            ("dinheiro", 100.0)
        ]
        assert order.advance_payment == Decimal("100.00")

    def test_resending_the_real_sinal_row_on_ledger_with_parcial(self, attendant_client, order):
        body = _payload(
            {"total": 1000.0, "restante": 700.0},
            [{"amount": 100.0, "forma_pagamento": "pix"}],
        )
        assert _put(attendant_client, order, body).status_code == 200
        order.refresh_from_db()
        assert order.payment_details == LEDGER
        assert order.advance_payment == Decimal("300.00")

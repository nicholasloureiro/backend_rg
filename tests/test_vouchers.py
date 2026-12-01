"""
Vouchers: crédito do cliente (contrato, cláusulas 3 e 7).

Dado um cancelamento com dinheiro retido, ou um crédito lançado pelo administrador
Quando o voucher é emitido, listado, usado num pagamento ou o pagamento é desfeito
Então o saldo acompanha cada uso (com trava de linha), vale por 12 meses, não é usado
     por outro cliente nem depois de vencido, e o desfazer devolve o saldo
"""
from datetime import date, timedelta
from decimal import Decimal

import pytest

from accounts.models import Person, PersonType
from service_control.models import (
    RefusalReason,
    ServiceOrder,
    ServiceOrderPhase,
    Voucher,
    VoucherUsage,
)
from service_control.vouchers import add_months


def _phase(name):
    phase, _ = ServiceOrderPhase.objects.get_or_create(name=name)
    return phase


@pytest.fixture
def cancel_reason(db):
    return RefusalReason.objects.create(name="DESISTÊNCIA", kind="CANCELAMENTO")


@pytest.fixture
def other_client(db):
    pt, _ = PersonType.objects.get_or_create(type="CLIENTE")
    return Person.objects.create(name="OUTRO CLIENTE", cpf="11144477735", person_type=pt)


def _order(client_person, employee, phase="AGUARDANDO_RETIRADA", total="400", paid="200"):
    details = []
    if Decimal(paid) > 0:
        details = [{"id": "e1", "amount": float(paid), "forma_pagamento": "pix",
                    "tipo": "sinal", "data": f"{date.today()}T10:00:00-03:00"}]
    return ServiceOrder.objects.create(
        renter=client_person,
        employee=employee,
        attendant=employee,
        order_date=date.today(),
        service_order_phase=_phase(phase),
        total_value=Decimal(total),
        advance_payment=Decimal(paid),
        payment_details=details or None,
        payment_method="pix" if details else None,
        service_type="Aluguel",
    )


def _voucher(client, amount="150", balance=None, **extra):
    return Voucher.objects.create(
        code=extra.pop("code", f"VCTEST{Voucher.objects.count() + 1:04d}"),
        client=client,
        client_name=client.name if client else extra.pop("client_name", ""),
        origin=extra.pop("origin", "MANUAL"),
        amount=Decimal(amount),
        balance=Decimal(balance if balance is not None else amount),
        expires_at=extra.pop("expires_at", add_months(date.today(), 12)),
        **extra,
    )


def _pay_with_voucher(client, order, voucher, amount):
    return client.post(
        f"/api/v1/service-orders/{order.id}/add-payment/",
        {"payments": [{"amount": amount, "forma_pagamento": "voucher", "voucher_id": voucher.id}]},
        format="json",
    )


@pytest.mark.django_db
class TestCancelGeneratesVoucher:
    def test_key_scenario_paid_200_of_400_estorno_50(
        self, admin_client, attendant_user, client_person, cancel_reason
    ):
        order = _order(client_person, attendant_user)
        response = admin_client.post(
            f"/api/v1/service-orders/{order.id}/cancel/",
            {"reason_id": cancel_reason.id, "estorno": {"amount": 50, "forma_pagamento": "pix"}},
            format="json",
        )
        assert response.status_code == 200, response.json()
        body = response.json()
        assert body["phase"] == "CANCELADA"
        assert body["multa_retida"] == 0.0

        order.refresh_from_db()
        assert order.service_order_phase.name == "CANCELADA"
        assert order.total_value == Decimal("150.00")
        assert order.total_value_original == Decimal("400.00")

        voucher = Voucher.objects.get(origin_order=order)
        assert voucher.amount == Decimal("150.00") and voucher.balance == Decimal("150.00")
        assert voucher.origin == "CANCELAMENTO"
        assert voucher.status == "ATIVO"
        assert voucher.client == client_person
        assert voucher.client_name == client_person.name
        assert voucher.expires_at == add_months(date.today(), 12)
        assert body["voucher"]["id"] == voucher.id
        assert body["voucher"]["amount"] == 150.0
        assert body["voucher"]["code"] == voucher.code

    def test_voucher_amount_leaves_fine(
        self, admin_client, attendant_user, client_person, cancel_reason
    ):
        order = _order(client_person, attendant_user)
        body = admin_client.post(
            f"/api/v1/service-orders/{order.id}/cancel/",
            {"reason_id": cancel_reason.id, "estorno": {"amount": 50, "forma_pagamento": "pix"},
             "voucher_amount": 100},
            format="json",
        ).json()
        assert body["voucher"]["amount"] == 100.0
        assert body["multa_retida"] == 50.0
        order.refresh_from_db()
        assert order.multa_cancelamento == Decimal("50.00")

    def test_generate_voucher_false(
        self, admin_client, attendant_user, client_person, cancel_reason
    ):
        # Dispensar o voucher é decisão do administrador (test_cancel_credit_rule.py).
        order = _order(client_person, attendant_user)
        body = admin_client.post(
            f"/api/v1/service-orders/{order.id}/cancel/",
            {"reason_id": cancel_reason.id, "generate_voucher": False},
            format="json",
        ).json()
        assert body["voucher"] is None
        assert body["multa_retida"] == 200.0
        assert not Voucher.objects.exists()

    def test_unpaid_cancel_has_no_voucher(
        self, attendant_client, attendant_user, client_person, cancel_reason
    ):
        order = _order(client_person, attendant_user, paid="0")
        body = attendant_client.post(
            f"/api/v1/service-orders/{order.id}/cancel/",
            {"reason_id": cancel_reason.id},
            format="json",
        ).json()
        assert body["voucher"] is None
        assert not Voucher.objects.exists()


@pytest.mark.django_db
class TestUndoCancellation:
    def _cancel(self, client, order, reason):
        response = client.post(
            f"/api/v1/service-orders/{order.id}/cancel/", {"reason_id": reason.id}, format="json"
        )
        assert response.status_code == 200, response.json()
        return Voucher.objects.get(origin_order=order)

    def test_unused_voucher_is_voided(
        self, admin_client, attendant_user, client_person, cancel_reason
    ):
        order = _order(client_person, attendant_user)
        voucher = self._cancel(admin_client, order, cancel_reason)
        response = admin_client.post(
            f"/api/v1/service-orders/{order.id}/change-phase/",
            {"target_phase": "AGUARDANDO_RETIRADA"},
            format="json",
        )
        assert response.status_code == 200, response.json()
        voucher.refresh_from_db()
        assert voucher.status == "CANCELADO"
        assert voucher.balance == Decimal("0")
        order.refresh_from_db()
        assert order.total_value == Decimal("400.00")

    def test_used_voucher_blocks_undo(
        self, admin_client, attendant_user, client_person, cancel_reason
    ):
        order = _order(client_person, attendant_user)
        voucher = self._cancel(admin_client, order, cancel_reason)
        new_order = _order(client_person, attendant_user, phase="PENDENTE", paid="0")
        assert _pay_with_voucher(admin_client, new_order, voucher, 20).status_code == 200

        for url, payload in (
            (f"/api/v1/service-orders/{order.id}/return-to-pending/", {}),
            (f"/api/v1/service-orders/{order.id}/change-phase/", {"target_phase": "PENDENTE"}),
        ):
            response = admin_client.post(url, payload, format="json")
            assert response.status_code == 400, response.json()
            assert "voucher" in response.json()["error"].lower()
        order.refresh_from_db()
        assert order.service_order_phase.name == "CANCELADA"
        assert order.total_value == Decimal("200.00")
        voucher.refresh_from_db()
        assert voucher.status == "ATIVO" and voucher.balance == Decimal("180.00")


@pytest.mark.django_db
class TestVoucherEndpoints:
    def test_list_is_admin_only(self, attendant_client):
        assert attendant_client.get("/api/v1/vouchers/").status_code == 403

    def test_list_filters_totals_and_usages(
        self, admin_client, attendant_user, client_person, other_client
    ):
        mine = _voucher(client_person, "100", code="VCAAAA1111")
        _voucher(other_client, "50", code="VCBBBB2222")
        _voucher(client_person, "30", code="VCCCCC3333", status="CANCELADO", balance="0")
        expired = _voucher(
            client_person, "20", code="VCDDDD4444", expires_at=date.today() - timedelta(days=1)
        )
        order = _order(client_person, attendant_user, phase="PENDENTE", paid="0")
        assert _pay_with_voucher(admin_client, order, mine, 40).status_code == 200

        body = admin_client.get("/api/v1/vouchers/").json()
        assert body["count"] == 4
        assert body["totals"] == {"emitido": 170.0, "utilizado": 40.0, "saldo": 110.0}
        row = next(r for r in body["results"] if r["id"] == mine.id)
        assert row["client"] == {"id": client_person.id, "name": client_person.name}
        assert row["used"] == 40.0 and row["balance"] == 60.0
        assert row["usages"][0]["order_id"] == order.id
        assert row["usages"][0]["amount"] == 40.0
        expired_row = next(r for r in body["results"] if r["id"] == expired.id)
        assert expired_row["status"] == "EXPIRADO"
        assert expired_row["is_expired"] is True

        by_client = admin_client.get(f"/api/v1/vouchers/?client_id={other_client.id}").json()
        assert [r["code"] for r in by_client["results"]] == ["VCBBBB2222"]
        by_status = admin_client.get("/api/v1/vouchers/?status=EXPIRADO").json()
        assert [r["id"] for r in by_status["results"]] == [expired.id]
        active = admin_client.get("/api/v1/vouchers/?status=ATIVO").json()
        assert {r["id"] for r in active["results"]} == {
            mine.id, Voucher.objects.get(code="VCBBBB2222").id
        }
        searched = admin_client.get("/api/v1/vouchers/?search=outro").json()
        assert [r["code"] for r in searched["results"]] == ["VCBBBB2222"]
        paged = admin_client.get("/api/v1/vouchers/?page=2&page_size=3").json()
        assert paged["total_pages"] == 2 and len(paged["results"]) == 1

    def test_create_manual_voucher(self, admin_client, client_person):
        response = admin_client.post(
            "/api/v1/vouchers/",
            {"client_id": client_person.id, "amount": "80.00", "notes": "cortesia"},
            format="json",
        )
        assert response.status_code == 201, response.json()
        voucher = Voucher.objects.get(id=response.json()["id"])
        assert voucher.origin == "MANUAL"
        assert voucher.client == client_person and voucher.client_name == client_person.name
        assert voucher.balance == Decimal("80.00")
        assert voucher.expires_at == add_months(date.today(), 12)
        assert voucher.code.startswith("VC") and len(voucher.code) == 10

    def test_create_store_credit_by_name(self, admin_client, attendant_user, client_person):
        order = _order(client_person, attendant_user)
        response = admin_client.post(
            "/api/v1/vouchers/",
            {"client_name": "FULANO SEM CADASTRO", "amount": 60, "origin": "CREDITO_LOJA",
             "origin_order_id": order.id, "expires_at": "2027-06-30"},
            format="json",
        )
        assert response.status_code == 201, response.json()
        voucher = Voucher.objects.get(id=response.json()["id"])
        assert voucher.client is None and voucher.client_name == "FULANO SEM CADASTRO"
        assert voucher.origin == "CREDITO_LOJA" and voucher.origin_order == order
        assert voucher.expires_at == date(2027, 6, 30)

    @pytest.mark.parametrize(
        "payload",
        [
            {"amount": 10},
            {"client_name": "X", "amount": 0},
            {"client_name": "X", "amount": "abc"},
            {"client_name": "X", "amount": 10, "origin": "CANCELAMENTO"},
            {"client_name": "X", "amount": 10, "expires_at": "amanhã"},
            {"client_id": 999999, "amount": 10},
        ],
    )
    def test_create_validation(self, admin_client, payload):
        assert admin_client.post("/api/v1/vouchers/", payload, format="json").status_code == 400

    def test_create_is_admin_only(self, attendant_client, client_person):
        response = attendant_client.post(
            "/api/v1/vouchers/", {"client_id": client_person.id, "amount": 10}, format="json"
        )
        assert response.status_code == 403

    def test_patch_is_admin_only(self, attendant_client, client_person):
        voucher = _voucher(client_person)
        url = f"/api/v1/vouchers/{voucher.id}/"
        assert attendant_client.patch(url, {"notes": "x"}, format="json").status_code == 403

    def test_patch(self, admin_client, client_person):
        voucher = _voucher(client_person)
        url = f"/api/v1/vouchers/{voucher.id}/"
        response = admin_client.patch(
            url, {"notes": "ligar antes", "expires_at": "2028-01-31"}, format="json"
        )
        assert response.status_code == 200, response.json()
        voucher.refresh_from_db()
        assert voucher.notes == "ligar antes" and voucher.expires_at == date(2028, 1, 31)

        assert admin_client.patch(url, {"status": "UTILIZADO"}, format="json").status_code == 400
        assert admin_client.patch(url, {"status": "CANCELADO"}, format="json").status_code == 200
        voucher.refresh_from_db()
        assert voucher.status == "CANCELADO" and voucher.balance == Decimal("0")
        assert admin_client.patch(url, {"status": "ATIVO"}, format="json").status_code == 400

    def test_client_vouchers_for_payment_dialog(
        self, attendant_client, client_person, other_client
    ):
        usable = _voucher(client_person, "50")
        _voucher(client_person, "50", balance="0", status="UTILIZADO")
        _voucher(client_person, "50", expires_at=date.today() - timedelta(days=1))
        _voucher(client_person, "50", status="CANCELADO")
        _voucher(other_client, "50")
        response = attendant_client.get(f"/api/v1/vouchers/client/{client_person.id}/")
        assert response.status_code == 200
        assert [v["id"] for v in response.json()] == [usable.id]


@pytest.mark.django_db
class TestVoucherRedemption:
    def test_add_payment_with_voucher(self, attendant_client, attendant_user, client_person):
        voucher = _voucher(client_person, "100")
        order = _order(client_person, attendant_user, phase="PENDENTE", paid="0")
        response = _pay_with_voucher(attendant_client, order, voucher, "100")
        assert response.status_code == 200, response.json()

        voucher.refresh_from_db()
        assert voucher.balance == Decimal("0") and voucher.status == "UTILIZADO"
        order.refresh_from_db()
        entry = order.payment_details[-1]
        assert entry["forma_pagamento"] == "voucher" and entry["voucher_id"] == voucher.id
        assert order.advance_payment == Decimal("100.00")
        usage = VoucherUsage.objects.get(voucher=voucher)
        assert usage.service_order == order and usage.amount == Decimal("100.00")
        assert usage.payment_entry_id == entry["id"]

    def test_over_balance_is_400_and_writes_nothing(
        self, attendant_client, attendant_user, client_person
    ):
        voucher = _voucher(client_person, "100", balance="30")
        order = _order(client_person, attendant_user, phase="PENDENTE", paid="0")
        response = attendant_client.post(
            f"/api/v1/service-orders/{order.id}/add-payment/",
            {"payments": [
                {"amount": 20, "forma_pagamento": "voucher", "voucher_id": voucher.id},
                {"amount": 20, "forma_pagamento": "voucher", "voucher_id": voucher.id},
            ]},
            format="json",
        )
        assert response.status_code == 400
        assert "saldo" in response.json()["error"].lower()
        voucher.refresh_from_db()
        assert voucher.balance == Decimal("30.00")
        assert not VoucherUsage.objects.exists()
        order.refresh_from_db()
        assert not order.payment_details

    @pytest.mark.parametrize(
        "case", ["other_client", "expired", "cancelled", "missing_id", "id_without_voucher", "unknown"]
    )
    def test_rejections(
        self, attendant_client, attendant_user, client_person, other_client, case
    ):
        voucher = _voucher(client_person, "100")
        if case == "other_client":
            voucher.client = other_client
            voucher.save()
        if case == "expired":
            voucher.expires_at = date.today() - timedelta(days=1)
            voucher.save()
        if case == "cancelled":
            voucher.status = "CANCELADO"
            voucher.save()
        item = {"amount": 10, "forma_pagamento": "voucher", "voucher_id": voucher.id}
        if case == "missing_id":
            item.pop("voucher_id")
        if case == "id_without_voucher":
            item["forma_pagamento"] = "pix"
        if case == "unknown":
            item["voucher_id"] = 999999
        order = _order(client_person, attendant_user, phase="PENDENTE", paid="0")
        response = attendant_client.post(
            f"/api/v1/service-orders/{order.id}/add-payment/", {"payments": [item]}, format="json"
        )
        assert response.status_code == 400, response.json()
        voucher.refresh_from_db()
        assert voucher.balance == Decimal("100.00")

    def test_mark_retrieved_with_voucher(self, attendant_client, attendant_user, client_person):
        voucher = _voucher(client_person, "300")
        order = _order(client_person, attendant_user)
        response = attendant_client.post(
            f"/api/v1/service-orders/{order.id}/mark-retrieved/",
            {"receive_remaining_payment": True, "remaining_amount": "200.00",
             "payment_forms": [
                 {"amount": "150.00", "forma_pagamento": "voucher", "voucher_id": voucher.id},
                 {"amount": "50.00", "forma_pagamento": "pix"},
             ]},
            format="json",
        )
        assert response.status_code == 200, response.json()
        voucher.refresh_from_db()
        assert voucher.balance == Decimal("150.00")
        order.refresh_from_db()
        assert order.service_order_phase.name == "AGUARDANDO_DEVOLUCAO"
        voucher_entries = [e for e in order.payment_details if e.get("voucher_id")]
        assert len(voucher_entries) == 1 and voucher_entries[0]["tipo"] == "restante"
        assert VoucherUsage.objects.get().payment_entry_id == voucher_entries[0]["id"]

    def test_mark_retrieved_voucher_rejection_keeps_phase(
        self, attendant_client, attendant_user, client_person
    ):
        voucher = _voucher(client_person, "100")
        order = _order(client_person, attendant_user)
        response = attendant_client.post(
            f"/api/v1/service-orders/{order.id}/mark-retrieved/",
            {"receive_remaining_payment": True, "remaining_amount": "200.00",
             "payment_forms": [
                 {"amount": "200.00", "forma_pagamento": "voucher", "voucher_id": voucher.id},
             ]},
            format="json",
        )
        assert response.status_code == 400
        order.refresh_from_db()
        assert order.service_order_phase.name == "AGUARDANDO_RETIRADA"
        assert order.data_retirado is None


@pytest.mark.django_db
class TestVoucherLedgerEdits:
    @pytest.fixture
    def paid_with_voucher(self, admin_client, attendant_user, client_person):
        voucher = _voucher(client_person, "100")
        order = _order(client_person, attendant_user, phase="PENDENTE", paid="0")
        assert _pay_with_voucher(admin_client, order, voucher, 60).status_code == 200
        order.refresh_from_db()
        return order, voucher, order.payment_details[-1]

    def test_delete_entry_restores_balance(self, admin_client, paid_with_voucher):
        order, voucher, entry = paid_with_voucher
        voucher.balance = Decimal("0")
        voucher.status = "UTILIZADO"
        voucher.save()
        VoucherUsage.objects.filter(voucher=voucher).update(amount=Decimal("100"))
        response = admin_client.delete(f"/api/v1/service-orders/{order.id}/payments/{entry['id']}/")
        assert response.status_code == 200
        voucher.refresh_from_db()
        assert voucher.balance == Decimal("100.00") and voucher.status == "ATIVO"
        assert not VoucherUsage.objects.exists()

    def test_delete_entry_restores_partial_balance(self, admin_client, paid_with_voucher):
        order, voucher, entry = paid_with_voucher
        admin_client.delete(f"/api/v1/service-orders/{order.id}/payments/{entry['id']}/")
        voucher.refresh_from_db()
        assert voucher.balance == Decimal("100.00")
        order.refresh_from_db()
        assert order.advance_payment == Decimal("0")

    @pytest.mark.parametrize("patch", [{"amount": 50}, {"forma_pagamento": "pix"}, {"tipo": "estorno"}])
    def test_patch_amount_or_method_is_400(self, admin_client, paid_with_voucher, patch):
        order, voucher, entry = paid_with_voucher
        url = f"/api/v1/service-orders/{order.id}/payments/{entry['id']}/"
        assert admin_client.patch(url, patch, format="json").status_code == 400
        voucher.refresh_from_db()
        assert voucher.balance == Decimal("40.00")

    def test_patch_same_values_and_date_is_allowed(self, admin_client, paid_with_voucher):
        order, voucher, entry = paid_with_voucher
        url = f"/api/v1/service-orders/{order.id}/payments/{entry['id']}/"
        response = admin_client.patch(
            url, {"amount": 60, "forma_pagamento": "voucher", "data": "2026-11-01"}, format="json"
        )
        assert response.status_code == 200, response.json()

    def test_patch_cash_entry_into_voucher_is_400(self, admin_client, attendant_user, client_person):
        order = _order(client_person, attendant_user)
        url = f"/api/v1/service-orders/{order.id}/payments/e1/"
        assert admin_client.patch(url, {"forma_pagamento": "voucher"}, format="json").status_code == 400

    def test_admin_delete_order_with_usage_is_400(self, admin_client, paid_with_voucher):
        order, _, _ = paid_with_voucher
        response = admin_client.delete(f"/api/v1/service-orders/{order.id}/")
        assert response.status_code == 400
        assert ServiceOrder.objects.filter(id=order.id).exists()

    def test_detail_lists_vouchers(
        self, admin_client, paid_with_voucher, attendant_user, client_person, cancel_reason
    ):
        order, voucher, _ = paid_with_voucher
        body = admin_client.get(f"/api/v1/service-orders/{order.id}/").json()
        assert [(v["id"], v["relacao"], v["valor_nesta_os"]) for v in body["vouchers"]] == [
            (voucher.id, "UTILIZADO", 60.0)
        ]

        cancelled = _order(client_person, attendant_user)
        admin_client.post(
            f"/api/v1/service-orders/{cancelled.id}/cancel/",
            {"reason_id": cancel_reason.id},
            format="json",
        )
        body = admin_client.get(f"/api/v1/service-orders/{cancelled.id}/").json()
        assert [(v["relacao"], v["amount"]) for v in body["vouchers"]] == [("GERADO", 200.0)]

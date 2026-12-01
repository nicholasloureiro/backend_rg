"""
Funcionalidade: desfazer o cancelamento pela troca de fase

  A tela "Alterar fase" calculava as opções sozinha e, para CANCELADA, não
  oferecia nenhuma: um cancelamento feito na OS errada não tinha volta.

  Cenário: administrador tira a OS de CANCELADA para qualquer fase em andamento
    Dado uma OS CANCELADA com voucher do cancelamento ainda não usado
    Quando o administrador troca a fase para PENDENTE, EM_PRODUCAO,
         AGUARDANDO_RETIRADA, AGUARDANDO_DEVOLUCAO ou FINALIZADO
    Então o total da venda volta, o voucher é anulado e o pagamento continua no livro

  Cenário: opções de fase vêm do servidor
    Quando a tela pede GET change-phase/ de uma OS CANCELADA
    Então recebe as fases para onde ela pode voltar (RECUSADA só sem pagamento)
    E, se o voucher do cancelamento já foi usado, o motivo do bloqueio

  Cenário: só o administrador desfaz pelo "voltar para pendente" (revisão round 2)
    Dado uma OS CANCELADA (por quem for)
    Quando o atendente da própria OS chama return-to-pending
    Então 403 e a OS, a multa e o voucher do cliente ficam como estavam
    (antes ele desfazia até o cancelamento feito pelo administrador e anulava o voucher)
"""
from datetime import date
from decimal import Decimal

import pytest

from service_control.models import RefusalReason, ServiceOrder, ServiceOrderPhase, Voucher

BACK_FROM_CANCELLED = [
    "PENDENTE", "EM_PRODUCAO", "AGUARDANDO_RETIRADA", "AGUARDANDO_DEVOLUCAO", "FINALIZADO",
]


def _phase(name):
    return ServiceOrderPhase.objects.get_or_create(name=name)[0]


@pytest.fixture
def phases(db):
    for name in BACK_FROM_CANCELLED + ["RECUSADA", "CANCELADA"]:
        _phase(name)


@pytest.fixture
def cancel_reason(db):
    return RefusalReason.objects.create(name="DESISTÊNCIA", kind="CANCELAMENTO")


def _order(client_person, employee, paid="200", phase="AGUARDANDO_RETIRADA"):
    details = (
        [{"id": "e1", "amount": float(paid), "forma_pagamento": "pix", "tipo": "sinal",
          "data": "2026-11-20T10:00:00-03:00"}]
        if Decimal(paid) > 0 else None
    )
    return ServiceOrder.objects.create(
        renter=client_person, employee=employee, attendant=employee,
        order_date=date(2026, 11, 20), service_order_phase=_phase(phase),
        total_value=Decimal("400"), advance_payment=Decimal(paid),
        payment_details=details, payment_method="pix", service_type="Aluguel",
    )


def _cancel(client, order, reason):
    response = client.post(
        f"/api/v1/service-orders/{order.id}/cancel/", {"reason_id": reason.id}, format="json"
    )
    assert response.status_code == 200, response.json()
    order.refresh_from_db()


@pytest.mark.django_db
class TestChangePhaseOutOfCancelled:
    @pytest.mark.parametrize("target", BACK_FROM_CANCELLED)
    def test_every_in_progress_phase_undoes(
        self, admin_client, phases, attendant_user, client_person, cancel_reason, target
    ):
        order = _order(client_person, attendant_user)
        _cancel(admin_client, order, cancel_reason)
        voucher = Voucher.objects.get(origin_order=order)
        response = admin_client.post(
            f"/api/v1/service-orders/{order.id}/change-phase/",
            {"target_phase": target}, format="json",
        )
        assert response.status_code == 200, response.json()
        order.refresh_from_db()
        assert order.service_order_phase.name == target
        assert order.total_value == Decimal("400.00")
        assert order.advance_payment == Decimal("200.00")
        assert order.remaining_payment == Decimal("200.00")
        assert order.data_cancelamento is None
        assert [e["id"] for e in order.payment_details] == ["e1"]
        voucher.refresh_from_db()
        assert voucher.status == "CANCELADO" and voucher.balance == Decimal("0")

    def test_attendant_of_the_order_cannot_undo_the_cancellation(
        self, api_client, admin_user, phases, attendant_user, client_person, cancel_reason
    ):
        order = _order(client_person, attendant_user)
        api_client.force_authenticate(user=admin_user.user)
        _cancel(api_client, order, cancel_reason)
        voucher = Voucher.objects.get(origin_order=order)
        api_client.force_authenticate(user=attendant_user.user)
        response = api_client.post(f"/api/v1/service-orders/{order.id}/return-to-pending/")
        assert response.status_code == 403, response.json()
        assert response.json()["error"] == (
            "Apenas administradores podem desfazer um cancelamento: o voucher do cliente seria anulado."
        )
        order.refresh_from_db()
        assert order.service_order_phase.name == "CANCELADA"
        assert order.data_cancelamento is not None
        voucher.refresh_from_db()
        assert voucher.status == "ATIVO"

    def test_attendant_cannot_undo_through_change_phase_either(
        self, api_client, admin_user, phases, attendant_user, client_person, cancel_reason
    ):
        order = _order(client_person, attendant_user)
        api_client.force_authenticate(user=admin_user.user)
        _cancel(api_client, order, cancel_reason)
        api_client.force_authenticate(user=attendant_user.user)
        response = api_client.post(
            f"/api/v1/service-orders/{order.id}/change-phase/", {"target_phase": "PENDENTE"}, format="json"
        )
        assert response.status_code == 403
        order.refresh_from_db()
        assert order.service_order_phase.name == "CANCELADA"

    def test_admin_undoes_the_cancellation_through_return_to_pending(
        self, admin_client, phases, attendant_user, client_person, cancel_reason
    ):
        order = _order(client_person, attendant_user)
        _cancel(admin_client, order, cancel_reason)
        response = admin_client.post(f"/api/v1/service-orders/{order.id}/return-to-pending/")
        assert response.status_code == 200, response.json()
        order.refresh_from_db()
        assert order.service_order_phase.name == "PENDENTE"
        assert order.total_value == Decimal("400.00")

    def test_attendant_still_rescues_their_refused_order(
        self, attendant_client, phases, attendant_user, client_person
    ):
        order = _order(client_person, attendant_user, paid="0", phase="RECUSADA")
        response = attendant_client.post(f"/api/v1/service-orders/{order.id}/return-to-pending/")
        assert response.status_code == 200, response.json()
        order.refresh_from_db()
        assert order.service_order_phase.name == "PENDENTE"


@pytest.mark.django_db
class TestPhaseOptions:
    def _options(self, client, order):
        response = client.get(f"/api/v1/service-orders/{order.id}/change-phase/")
        assert response.status_code == 200, response.content
        return response.json()

    def test_cancelled_with_money_lists_in_progress_phases(
        self, admin_client, phases, attendant_user, client_person, cancel_reason
    ):
        order = _order(client_person, attendant_user)
        _cancel(admin_client, order, cancel_reason)
        body = self._options(admin_client, order)
        assert body["fase_atual"] == "CANCELADA"
        assert body["fases"] == BACK_FROM_CANCELLED
        assert body["bloqueio"] is None

    def test_cancelled_with_used_voucher_reports_the_block(
        self, admin_client, phases, attendant_user, client_person, cancel_reason
    ):
        order = _order(client_person, attendant_user)
        _cancel(admin_client, order, cancel_reason)
        voucher = Voucher.objects.get(origin_order=order)
        other = _order(client_person, attendant_user, paid="0", phase="PENDENTE")
        paid = admin_client.post(
            f"/api/v1/service-orders/{other.id}/add-payment/",
            {"payments": [{"amount": 20, "forma_pagamento": "voucher",
                           "voucher_id": voucher.id}]},
            format="json",
        )
        assert paid.status_code == 200, paid.json()
        body = self._options(admin_client, order)
        assert "voucher" in body["bloqueio"].lower()
        refused = admin_client.post(
            f"/api/v1/service-orders/{order.id}/change-phase/",
            {"target_phase": "PENDENTE"}, format="json",
        )
        assert refused.json()["error"] == body["bloqueio"]
        voucher.refresh_from_db()
        assert voucher.status == "ATIVO"

    def test_cancelled_without_money_may_also_go_to_refused(
        self, admin_client, phases, attendant_user, client_person
    ):
        order = _order(client_person, attendant_user, paid="0", phase="CANCELADA")
        body = self._options(admin_client, order)
        assert body["fases"] == BACK_FROM_CANCELLED + ["RECUSADA"]

    def test_in_progress_order_lists_only_earlier_phases(
        self, admin_client, phases, attendant_user, client_person
    ):
        order = _order(client_person, attendant_user, phase="AGUARDANDO_RETIRADA")
        body = self._options(admin_client, order)
        assert body["fases"] == ["PENDENTE", "EM_PRODUCAO"]
        assert body["bloqueio"] is None

    def test_options_are_admin_only(
        self, attendant_client, phases, attendant_user, client_person
    ):
        order = _order(client_person, attendant_user)
        response = attendant_client.get(f"/api/v1/service-orders/{order.id}/change-phase/")
        assert response.status_code == 403

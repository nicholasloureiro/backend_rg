"""
Funcionalidade: a multa do cancelamento é a do contrato que a OS assinou

  A cláusula 3 do contrato novo retém 50% do total; a do contrato anterior cobra
  taxa de 30% do valor da locação (desistência a menos de 30 dias da retirada) e
  o resto vira crédito. O servidor aplicava 50% a toda OS e recusava (403) o
  valor certo vindo do atendente.

  Cenário: OS assinada no contrato anterior, 7 dias antes da retirada
    Dado uma OS de R$ 809 com R$ 404,50 pagos, na versão anterior (30%)
    Quando o atendente pede a prévia do cancelamento
    Então a multa sugerida é R$ 242,70 (30%) e o crédito R$ 161,80
    E o atendente cancela com esse crédito sem precisar de administrador

  Cenário: OS do contrato novo continua com 50%

  Cenário: a percentagem é da versão do contrato
    Dado uma versão nova publicada pelo administrador
    Então ela herda a percentagem da vigente, ou usa a informada (0 a 100)
    E o detalhe da OS mostra a percentagem do contrato dela
"""
import importlib
from datetime import timedelta
from decimal import Decimal

import pytest
from django.apps import apps
from django.utils import timezone

from service_control.models import (
    ContractTemplate,
    RefusalReason,
    ServiceOrder,
    ServiceOrderPhase,
)

fine_migration = importlib.import_module(
    "service_control.migrations.0047_previous_contract_fine_percent"
)
OLD_TITLE = "CONTRATO DE LOCAÇÃO (anterior)"
CLAUSES = [{"titulo": "Cláusula 1ª.", "texto": "Texto."}]


@pytest.fixture
def cancel_reason(db):
    return RefusalReason.objects.create(name="DESISTÊNCIA", kind="CANCELAMENTO")


@pytest.fixture
def previous(db):
    return ContractTemplate.objects.create(
        version=0, title=OLD_TITLE, clauses=CLAUSES, declarations=["Li."],
        is_current=False, multa_cancelamento_percentual=30,
    )


@pytest.fixture
def v1(db):
    return ContractTemplate.objects.create(
        version=1, title="CONTRATO DE LOCAÇÃO", clauses=CLAUSES, declarations=["Li."],
        is_current=True,
    )


def _order(client_person, employee, template, days=7, total="809", paid="404.50"):
    phase, _ = ServiceOrderPhase.objects.get_or_create(name="AGUARDANDO_RETIRADA")
    today = timezone.localdate()
    return ServiceOrder.objects.create(
        renter=client_person, employee=employee, attendant=employee,
        order_date=today, service_order_phase=phase,
        retirada_date=today + timedelta(days=days),
        total_value=Decimal(total), advance_payment=Decimal(paid),
        payment_details=[{"id": "e1", "amount": float(paid), "forma_pagamento": "pix",
                          "tipo": "sinal", "data": f"{today}T10:00:00-03:00"}],
        payment_method="pix", service_type="Aluguel", contract_template=template,
    )


def _preview(client, order):
    response = client.get(f"/api/v1/service-orders/{order.id}/cancel-preview/")
    assert response.status_code == 200, response.content
    return response.json()


@pytest.mark.django_db
class TestFineFollowsContract:
    def test_previous_contract_is_30_percent(
        self, attendant_client, attendant_user, client_person, previous, v1, cancel_reason
    ):
        order = _order(client_person, attendant_user, previous)
        preview = _preview(attendant_client, order)
        assert preview["multa_percentual"] == 30
        assert preview["multa_sugerida"] == 242.7
        assert preview["voucher_sugerido"] == 161.8
        assert preview["contrato_versao"] == 0

        response = attendant_client.post(
            f"/api/v1/service-orders/{order.id}/cancel/",
            {"reason_id": cancel_reason.id, "voucher_amount": 161.80},
            format="json",
        )
        assert response.status_code == 200, response.content
        assert response.json()["multa_retida"] == 242.7
        assert response.json()["voucher"]["amount"] == 161.8

    def test_previous_contract_30_days_or_more_has_no_fine(
        self, attendant_client, attendant_user, client_person, previous, v1
    ):
        order = _order(client_person, attendant_user, previous, days=30)
        preview = _preview(attendant_client, order)
        assert preview["multa_percentual"] == 0
        assert preview["voucher_sugerido"] == 404.5

    def test_v1_stays_50_percent(
        self, attendant_client, attendant_user, client_person, previous, v1
    ):
        order = _order(client_person, attendant_user, v1)
        preview = _preview(attendant_client, order)
        assert preview["multa_percentual"] == 50
        assert preview["multa_sugerida"] == 404.5
        assert preview["contrato_versao"] == 1

    def test_no_contract_at_all_falls_back_to_50(
        self, attendant_client, attendant_user, client_person
    ):
        order = _order(client_person, attendant_user, None)
        preview = _preview(attendant_client, order)
        assert preview["multa_percentual"] == 50
        assert preview["contrato_versao"] is None

    def test_detail_shows_the_order_contract_percent(
        self, attendant_client, attendant_user, client_person, previous, v1
    ):
        order = _order(client_person, attendant_user, previous)
        detail = attendant_client.get(f"/api/v1/service-orders/{order.id}/").json()
        assert detail["contrato"]["multa_cancelamento_percentual"] == 30


@pytest.mark.django_db
class TestPublishKeepsPercent:
    URL = "/api/v1/contracts/"
    BODY = {"title": "CONTRATO", "clauses": CLAUSES, "declarations": ["Li."]}

    def test_new_version_inherits_current_percent(self, admin_client, v1):
        ContractTemplate.objects.filter(pk=v1.pk).update(multa_cancelamento_percentual=40)
        response = admin_client.post(self.URL, self.BODY, format="json")
        assert response.status_code == 201, response.content
        assert response.json()["multa_cancelamento_percentual"] == 40

    def test_new_version_with_explicit_percent(self, admin_client, v1):
        response = admin_client.post(
            self.URL, {**self.BODY, "multa_cancelamento_percentual": 35}, format="json"
        )
        assert response.status_code == 201, response.content
        assert response.json()["multa_cancelamento_percentual"] == 35

    @pytest.mark.parametrize("bad", [150, -1, "abc", 12.5, True])
    def test_invalid_percent_is_400(self, admin_client, v1, bad):
        response = admin_client.post(
            self.URL, {**self.BODY, "multa_cancelamento_percentual": bad}, format="json"
        )
        assert response.status_code == 400
        assert "multa_cancelamento_percentual" in response.json()["errors"]


@pytest.mark.django_db
def test_migration_sets_previous_contract_to_30_and_back(v1):
    previous = ContractTemplate.objects.create(
        version=0, title=OLD_TITLE, clauses=CLAUSES, declarations=["Li."], is_current=False,
    )
    assert previous.multa_cancelamento_percentual == 50
    fine_migration.set_previous_fine(apps, None)
    previous.refresh_from_db()
    v1.refresh_from_db()
    assert previous.multa_cancelamento_percentual == 30
    assert v1.multa_cancelamento_percentual == 50
    fine_migration.unset_previous_fine(apps, None)
    previous.refresh_from_db()
    assert previous.multa_cancelamento_percentual == 50

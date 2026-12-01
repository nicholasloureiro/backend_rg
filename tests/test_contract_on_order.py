"""
Versão do contrato gravada na OS.

Dado um contrato vigente
Quando a OS é finalizada pelo caminho estrito pela primeira vez
Então ela guarda a versão vigente, que não muda quando o contrato é editado depois
E o detalhe mostra o contrato da própria OS (ou o vigente, se ela ainda não tem)
E só o administrador move a OS para outra versão
"""
from datetime import date
from decimal import Decimal

import pytest

from service_control.models import ContractTemplate, ServiceOrder, ServiceOrderPhase

CLAUSES = [{"titulo": "CLÁUSULA 1a – DO OBJETO", "texto": "Texto."}]


def _template(version, current):
    return ContractTemplate.objects.create(
        version=version, title=f"V{version}", clauses=CLAUSES, declarations=["Li."],
        is_current=current,
    )


@pytest.fixture
def order(db, client_person, attendant_user):
    phase, _ = ServiceOrderPhase.objects.get_or_create(name="EM_PRODUCAO")
    return ServiceOrder.objects.create(
        renter=client_person, employee=attendant_user, attendant=attendant_user,
        order_date=date(2026, 3, 10), service_order_phase=phase,
        total_value=Decimal("500.00"), service_type="Aluguel",
    )


def _put(client, order, ordem_servico, draft=False):
    suffix = "?draft=true" if draft else ""
    return client.put(
        f"/api/v1/service-orders/{order.id}/update/{suffix}",
        {"ordem_servico": ordem_servico}, format="json",
    )


def _detail(client, order):
    resp = client.get(f"/api/v1/service-orders/{order.id}/")
    assert resp.status_code == 200
    return resp.json()


@pytest.mark.django_db
class TestContractOnOrder:
    def test_strict_save_records_current_version(self, attendant_client, order):
        v1 = _template(1, True)
        assert _put(attendant_client, order, {"observacoes": "x"}).status_code == 200
        order.refresh_from_db()
        assert order.contract_template_id == v1.id

        # Editar o contrato (nova versão vigente) não muda a OS já gravada.
        v1.is_current = False
        v1.save()
        _template(2, True)
        assert _put(attendant_client, order, {"observacoes": "y"}).status_code == 200
        order.refresh_from_db()
        assert order.contract_template_id == v1.id
        contrato = _detail(attendant_client, order)["contrato"]
        assert contrato == {"id": v1.id, "version": 1, "title": "V1", "clauses": CLAUSES,
                            "declarations": ["Li."], "multa_cancelamento_percentual": 50}

    def test_draft_does_not_record(self, attendant_client, order):
        _template(1, True)
        assert _put(attendant_client, order, {"observacoes": "x"}, draft=True).status_code == 200
        order.refresh_from_db()
        assert order.contract_template_id is None

    def test_detail_falls_back_to_current_or_null(self, attendant_client, order):
        assert _detail(attendant_client, order)["contrato"] is None
        v3 = _template(3, True)
        assert _detail(attendant_client, order)["contrato"]["id"] == v3.id

    def test_attendant_echoes_fallback_version(self, attendant_client, order):
        # O detalhe mostra a versão vigente como fallback; reenviá-la não é troca.
        v1 = _template(1, True)
        contrato = _detail(attendant_client, order)["contrato"]
        resp = _put(attendant_client, order, {"contract_template_id": contrato["id"]})
        assert resp.status_code == 200
        order.refresh_from_db()
        assert order.contract_template_id == v1.id

    def test_echo_on_draft_does_not_record(self, attendant_client, order):
        v1 = _template(1, True)
        resp = _put(attendant_client, order, {"contract_template_id": v1.id}, draft=True)
        assert resp.status_code == 200
        assert not resp.json().get("warnings")
        order.refresh_from_db()
        assert order.contract_template_id is None

    def test_admin_moves_order_to_another_version(
        self, api_client, admin_user, attendant_user, order
    ):
        v1 = _template(1, False)
        v2 = _template(2, True)
        order.contract_template = v1
        order.save()

        # admin_client e attendant_client dividem o mesmo APIClient: troca explícita.
        api_client.force_authenticate(user=attendant_user.user)
        resp = _put(api_client, order, {"contract_template_id": v2.id})
        assert resp.status_code == 403
        assert "administradores" in resp.json()["error"]
        # Reenviar a versão que a OS já tem não é troca.
        assert _put(api_client, order, {"contract_template_id": v1.id}).status_code == 200

        api_client.force_authenticate(user=admin_user.user)
        assert _put(api_client, order, {"contract_template_id": v2.id}).status_code == 200
        order.refresh_from_db()
        assert order.contract_template_id == v2.id

        resp = _put(api_client, order, {"contract_template_id": 999999})
        assert resp.status_code == 400
        assert resp.json()["error"] == "Versão de contrato não encontrada."

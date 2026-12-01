"""
Funcionalidade: cada OS fica com o contrato que o cliente assinou

  OS sem versão gravada mostravam a versão vigente; publicar a versão 2 mudava o
  contrato impresso de toda OS antiga, inclusive as assinadas no contrato que a
  loja usava antes do sistema novo (cláusula 3 com taxa de 30%).

  Cenário: migração fixa as OS existentes
    Dado a versão 1 publicada no lançamento
    E OS criadas antes dela sem versão, e OS criadas depois sem versão
    Quando a migração roda
    Então existe a versão "CONTRATO DE LOCAÇÃO (anterior)" com o texto antigo, não vigente
    E as OS de antes do lançamento ficam nela, as de depois ficam na versão 1
    E OS que já tinham versão não mudam
    E a volta da migração tira a versão anterior e solta as OS que estavam nela

  Cenário: OS nova nasce com a versão vigente
    Dado um contrato vigente
    Quando uma OS é criada (triagem ou cadastro)
    Então ela já guarda a versão vigente, antes de ser finalizada
"""
import importlib
from datetime import date, datetime, timedelta
from decimal import Decimal

import pytest
from django.apps import apps
from django.utils import timezone

from service_control.models import ContractTemplate, ServiceOrder, ServiceOrderPhase

migration = importlib.import_module(
    "service_control.migrations.0045_pin_orders_to_signed_contract"
)

OLD_TITLE = "CONTRATO DE LOCAÇÃO (anterior)"


def _v1(created):
    template = ContractTemplate.objects.create(
        version=1, title="CONTRATO DE LOCAÇÃO",
        clauses=[{"titulo": "CLÁUSULA 1a – DO OBJETO", "texto": "Novo."}],
        declarations=["Li."], is_current=True,
    )
    ContractTemplate.objects.filter(pk=template.pk).update(date_created=created)
    template.refresh_from_db()
    return template


def _order(client_person, created, order_date, template=None):
    order = ServiceOrder.objects.create(
        renter=client_person, order_date=order_date, total_value=Decimal("100"),
        contract_template=template,
    )
    # auto_now_add e o pin da criação são do app; a migração vê o banco como está.
    ServiceOrder.objects.filter(pk=order.pk).update(
        date_created=created, contract_template=template
    )
    return order


def _template_of(order):
    order.refresh_from_db()
    return order.contract_template


@pytest.fixture
def release():
    return timezone.make_aware(datetime(2026, 11, 30, 23, 0))


@pytest.mark.django_db
class TestPinMigration:
    def test_forward_pins_by_release_and_backward_unpins(self, client_person, release):
        v1 = _v1(release)
        before = _order(client_person, release - timedelta(days=3), date(2026, 11, 27))
        after = _order(client_person, release + timedelta(hours=2), date(2026, 12, 1))
        already = _order(client_person, release - timedelta(days=9), date(2026, 11, 21), v1)
        no_created = _order(client_person, None, date(2026, 10, 2))

        migration.pin_orders(apps, None)

        old = ContractTemplate.objects.get(title=OLD_TITLE)
        assert old.version == 0
        assert old.is_current is False
        assert ContractTemplate.objects.get(is_current=True) == v1
        assert _template_of(before) == old
        assert _template_of(no_created) == old
        assert _template_of(after) == v1
        assert _template_of(already) == v1

        # Rodar de novo não duplica a versão anterior.
        migration.pin_orders(apps, None)
        assert ContractTemplate.objects.filter(title=OLD_TITLE).count() == 1

        migration.unpin_orders(apps, None)
        assert not ContractTemplate.objects.filter(title=OLD_TITLE).exists()
        assert _template_of(before) is None
        assert _template_of(no_created) is None
        assert _template_of(already) == v1

    def test_old_text_is_the_previous_contract_verbatim(self, client_person, release):
        _v1(release)
        migration.pin_orders(apps, None)
        old = ContractTemplate.objects.get(title=OLD_TITLE)
        assert [c["titulo"] for c in old.clauses] == [
            "Cláusula 1ª.", "Cláusula 2ª.", "Cláusula 3ª.", "Cláusula 4ª.",
            "Cláusula 5ª.", "Cláusula 6ª.",
        ]
        assert old.clauses[2]["texto"] == (
            "A desistência do aluguel, seja por qualquer motivo, acarretará em um crédito "
            "do valor integral pago para o locatário que poderá ser usado durante o "
            "período de 12 meses a partir da assinatura do mesmo. A desistência feita com "
            "antecedência menor de 30 dias da retirada, será cobrada uma taxa de 30% do "
            "valor da locação."
        )
        assert old.declarations == [
            "Declaro que todos os itens da locação foram entregues em perfeito estado de "
            "uso e que devolverei os produtos locados em perfeita ordem na data estipulada:"
        ]

    def test_without_v1_every_unpinned_order_is_previous(self, client_person, release):
        order = _order(client_person, release, date(2026, 12, 1))
        migration.pin_orders(apps, None)
        assert _template_of(order).title == OLD_TITLE

    def test_next_free_version_when_zero_is_taken(self, client_person, release):
        _v1(release)
        ContractTemplate.objects.create(
            version=0, title="OUTRO", clauses=[{"titulo": "t", "texto": "x"}],
            declarations=[], is_current=False,
        )
        migration.pin_orders(apps, None)
        assert ContractTemplate.objects.get(title=OLD_TITLE).version == 2


@pytest.mark.django_db
class TestNewOrderGetsCurrentVersion:
    def test_orm_create_pins_current(self, client_person):
        current = _v1(timezone.now())
        order = ServiceOrder.objects.create(
            renter=client_person, order_date=date(2026, 12, 1), total_value=Decimal("100")
        )
        assert order.contract_template == current

    def test_virtual_payment_order_has_no_contract(self, client_person):
        _v1(timezone.now())
        order = ServiceOrder.objects.create(
            client_name="AVULSO", order_date=date(2026, 12, 1), is_virtual=True
        )
        assert order.contract_template is None

    def test_pre_triage_pins_current(self, admin_client):
        current = _v1(timezone.now())
        ServiceOrderPhase.objects.get_or_create(name="PENDENTE")
        response = admin_client.post(
            "/api/v1/service-orders/pre-triage/",
            {"cliente_nome": "FULANO", "cpf": "52998224725", "papel_evento": "NOIVO",
             "origem": "SITE"},
            format="json",
        )
        assert response.status_code == 201, response.content
        order = ServiceOrder.objects.get(id=response.data["order_id"])
        assert order.contract_template == current

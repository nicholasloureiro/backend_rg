"""
BDD — o rascunho nunca renomeia o cliente quando o CPF digitado é de outra pessoa nova.

Defeito: na OS de um cliente que já tem CPF, o rascunho com um CPF diferente e
ainda não cadastrado ignorava o CPF, mas gravava o nome digitado no cliente
atual e o telefone digitado virava o contato mais recente dele. O salvamento
final cria uma pessoa nova para esse CPF e move só esta OS; o cliente original
ficava com o nome da outra pessoa em todas as outras OS e contratos.

Given an order whose client already has a CPF
When a draft is saved with a different, valid CPF that nobody has
Then the current client's name, CPF, contacts and address stay as they were
  and the draft answers 200 with the warning cpf_alterado on the field cpf
  and the rest of the draft is saved
And a later strict save with the same data moves the order to a new person
  while the original client keeps their own name
"""
from datetime import date
from decimal import Decimal

import pytest

from accounts.models import City, Person, PersonsAdresses, PersonsContacts, PersonType
from service_control.models import ServiceOrder, ServiceOrderPhase

ORIGINAL_CPF = "39053344705"
NEW_CPF = "52998224725"


def _client(name, cpf, phone=None, is_infant=False):
    pt, _ = PersonType.objects.get_or_create(type="CLIENTE")
    person = Person.objects.create(name=name, cpf=cpf, person_type=pt, is_infant=is_infant)
    if phone:
        PersonsContacts.objects.create(person=person, phone=phone)
    return person


def _order(renter, employee):
    phase, _ = ServiceOrderPhase.objects.get_or_create(name="PENDENTE")
    ServiceOrderPhase.objects.get_or_create(name="EM_PRODUCAO")
    return ServiceOrder.objects.create(
        renter=renter,
        employee=employee,
        attendant=employee,
        order_date=date(2026, 3, 10),
        service_order_phase=phase,
        total_value=Decimal("500.00"),
        service_type="Aluguel",
    )


TYPED = {
    "nome": "Outra Pessoa Nova",
    "cpf": NEW_CPF,
    "contatos": [{"tipo": "telefone", "valor": "34988887777"}],
    "enderecos": [{"cidade": "UBERLANDIA", "rua": "RUA NOVA", "numero": "9", "cep": "38400000"}],
}


def _draft(client, order, cliente, **os_fields):
    return client.put(
        f"/api/v1/service-orders/{order.id}/update/?draft=true",
        {"cliente": cliente, "ordem_servico": os_fields},
        format="json",
    )


@pytest.mark.django_db
class TestDraftWithANewCpfNeverRenamesTheClient:
    def test_name_contacts_and_address_stay_and_a_warning_is_returned(
        self, attendant_client, attendant_user
    ):
        City.objects.get_or_create(name="UBERLANDIA", defaults={"uf": "MG", "code": "3170206"})
        igor = _client("IGOR ORIGINAL", ORIGINAL_CPF, phone="34911112222")
        order = _order(igor, attendant_user)
        other_order = _order(igor, attendant_user)

        response = _draft(attendant_client, order, TYPED, observacoes="anotado no rascunho")

        assert response.status_code == 200, response.content
        codes = [w["code"] for w in response.data["warnings"]]
        assert codes == ["cpf_alterado"]
        warning = response.data["warnings"][0]
        assert warning["field"] == "cpf"
        assert "IGOR ORIGINAL" in warning["message"]

        igor.refresh_from_db()
        assert igor.name == "IGOR ORIGINAL"
        assert igor.cpf == ORIGINAL_CPF
        phones = list(PersonsContacts.objects.filter(person=igor).values_list("phone", flat=True))
        assert phones == ["34911112222"]
        assert not PersonsAdresses.objects.filter(person=igor).exists()
        assert not Person.objects.filter(cpf=NEW_CPF).exists()

        order.refresh_from_db()
        assert order.renter_id == igor.id
        assert order.observations == "anotado no rascunho"
        other_order.refresh_from_db()
        assert other_order.renter_id == igor.id

    def test_the_client_own_cpf_still_allows_a_name_fix(self, attendant_client, attendant_user):
        igor = _client("IGOR ORIGNAL", ORIGINAL_CPF)
        order = _order(igor, attendant_user)

        response = _draft(
            attendant_client, order, {"nome": "Igor Original", "cpf": "390.533.447-05"}
        )

        assert response.status_code == 200, response.content
        assert response.data["warnings"] == []
        igor.refresh_from_db()
        assert igor.name == "IGOR ORIGINAL"

    def test_a_child_receiving_a_real_cpf_is_still_the_same_person(
        self, attendant_client, attendant_user
    ):
        # O salvamento final converte a criança no mesmo cadastro; o rascunho
        # não pode tratar isso como troca de pessoa.
        enzo = _client("ENZO", "CRIANCA-0A1B2C3D", is_infant=True)
        order = _order(enzo, attendant_user)

        response = _draft(attendant_client, order, {"nome": "Enzo Silva", "cpf": NEW_CPF})

        assert response.status_code == 200, response.content
        assert response.data["warnings"] == []
        enzo.refresh_from_db()
        assert enzo.name == "ENZO SILVA"

    def test_the_strict_save_after_the_draft_leaves_the_original_client_named(
        self, attendant_client, attendant_user
    ):
        igor = _client("IGOR ORIGINAL", ORIGINAL_CPF, phone="34911112222")
        order = _order(igor, attendant_user)
        other_order = _order(igor, attendant_user)

        _draft(attendant_client, order, TYPED)
        response = attendant_client.put(
            f"/api/v1/service-orders/{order.id}/update/",
            {"cliente": TYPED, "ordem_servico": {}},
            format="json",
        )

        assert response.status_code == 200, response.content
        order.refresh_from_db()
        new_person = Person.objects.get(cpf=NEW_CPF)
        assert order.renter_id == new_person.id
        assert new_person.name == "OUTRA PESSOA NOVA"
        igor.refresh_from_db()
        assert igor.name == "IGOR ORIGINAL"
        other_order.refresh_from_db()
        assert other_order.renter_id == igor.id

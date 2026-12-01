"""
BDD — o cliente temporário da triagem não sobrescreve o cadastro existente.

O caminho antigo de "merge" (OS cujo cliente veio da triagem sem CPF recebe o CPF
de um cliente já cadastrado) renomeava o dono do CPF e movia TODOS os contatos e
endereços do temporário para ele. A tela mostra o contato mais recente, então o
telefone da triagem virava o telefone do dono. E o temporário era apagado mesmo
com vale-crédito, reclamação ou participação em evento apontando para ele.

Given an order whose client is a temporary person (no CPF, from triage)
  and the attendant chose the existing client that owns the typed CPF
When the order is saved (strict or draft)
Then the order belongs to the existing client, whose name stays,
  the temporary person's phone/e-mail/address only fill a kind the client has none of,
  and the temporary person is deleted only when nothing else references it
"""
from datetime import date
from decimal import Decimal

import pytest

from accounts.models import City, Person, PersonsAdresses, PersonsContacts, PersonType
from service_control.models import (
    Event,
    EventParticipant,
    ServiceOrder,
    ServiceOrderPhase,
    Voucher,
)

OWNER_CPF = "39053344705"


def _person(name, cpf=None):
    pt, _ = PersonType.objects.get_or_create(type="CLIENTE")
    return Person.objects.create(name=name, cpf=cpf, person_type=pt)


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


@pytest.fixture
def city(db):
    return City.objects.create(name="UBERLANDIA", uf="MG", code="1")


@pytest.fixture
def temp(city):
    person = _person("NOME DA TRIAGEM")
    PersonsContacts.objects.create(person=person, phone="34988887777", email="triagem@example.com")
    PersonsAdresses.objects.create(person=person, street="RUA DA TRIAGEM", number="9", city=city)
    return person


def _save(client, order, draft=False):
    suffix = "?draft=true" if draft else ""
    return client.put(
        f"/api/v1/service-orders/{order.id}/update/{suffix}",
        {"cliente": {"nome": "NOME DA TRIAGEM", "cpf": OWNER_CPF, "usar_cliente_existente": True}},
        format="json",
    )


def _values(model, person, field):
    return sorted(v for v in model.objects.filter(person=person).values_list(field, flat=True) if v)


@pytest.mark.django_db
class TestTemporaryPersonDoesNotOverwriteTheOwner:
    @pytest.mark.parametrize("draft", [False, True])
    def test_owner_keeps_name_contacts_and_address(
        self, attendant_client, attendant_user, temp, city, draft
    ):
        owner = _person("DONA DO CPF", OWNER_CPF)
        PersonsContacts.objects.create(person=owner, phone="34911112222")
        PersonsAdresses.objects.create(person=owner, street="RUA DA DONA", number="1", city=city)
        order = _order(temp, attendant_user)

        response = _save(attendant_client, order, draft=draft)

        assert response.status_code == 200, response.content
        order.refresh_from_db()
        assert order.renter_id == owner.id
        owner.refresh_from_db()
        assert owner.name == "DONA DO CPF"
        assert _values(PersonsContacts, owner, "phone") == ["34911112222"]
        # não tinha e-mail: o da triagem preenche
        assert _values(PersonsContacts, owner, "email") == ["triagem@example.com"]
        assert _values(PersonsAdresses, owner, "street") == ["RUA DA DONA"]
        assert not Person.objects.filter(id=temp.id).exists()

    def test_owner_without_contacts_receives_the_triage_ones(
        self, attendant_client, attendant_user, temp
    ):
        owner = _person("DONA DO CPF", OWNER_CPF)
        order = _order(temp, attendant_user)
        assert _save(attendant_client, order).status_code == 200
        assert _values(PersonsContacts, owner, "phone") == ["34988887777"]
        assert _values(PersonsAdresses, owner, "street") == ["RUA DA TRIAGEM"]


@pytest.mark.django_db
class TestTemporaryPersonIsKeptWhenReferenced:
    def _assert_kept(self, temp):
        temp.refresh_from_db()
        assert temp.name == "NOME DA TRIAGEM"
        assert _values(PersonsContacts, temp, "phone") == ["34988887777"]

    def test_with_another_order(self, attendant_client, attendant_user, temp):
        _person("DONA DO CPF", OWNER_CPF)
        order = _order(temp, attendant_user)
        _order(temp, attendant_user)
        assert _save(attendant_client, order).status_code == 200
        self._assert_kept(temp)

    def test_with_a_voucher(self, attendant_client, attendant_user, temp):
        _person("DONA DO CPF", OWNER_CPF)
        order = _order(temp, attendant_user)
        Voucher.objects.create(
            code="VALE-TEMP",
            client=temp,
            origin=Voucher.ORIGIN_MANUAL,
            amount=Decimal("10"),
            balance=Decimal("10"),
        )
        assert _save(attendant_client, order).status_code == 200
        self._assert_kept(temp)
        assert Voucher.objects.get(code="VALE-TEMP").client_id == temp.id

    def test_with_an_event_participation(self, attendant_client, attendant_user, temp):
        _person("DONA DO CPF", OWNER_CPF)
        order = _order(temp, attendant_user)
        event = Event.objects.create(name="CASAMENTO")
        EventParticipant.objects.create(event=event, person=temp)
        assert _save(attendant_client, order).status_code == 200
        self._assert_kept(temp)
        assert EventParticipant.objects.filter(person=temp).exists()

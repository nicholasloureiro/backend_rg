"""
BDD — um CPF digitado nunca toma o cadastro de outra pessoa.

Defeito em produção: digitar na OS (passo Cliente, finalizar ou rascunho), na
triagem ou na criação da OS um CPF que já pertence a OUTRA pessoa (cliente,
colega, administrador) re-apontava a OS para essa pessoa e sobrescrevia o nome
e os contatos dela com o que foi digitado. Um atendente renomeava o admin.

Given a CPF that already belongs to another person
When an order is saved with it (strict, draft, pre-triage, create)
Then the server answers 409 cpf_ja_cadastrado with that person's id and name
  (the draft answers 200 with the same warning)
  and that person's name and contacts stay exactly as they were

Given the attendant explicitly chose the existing client
  (usar_cliente_existente: true, or cliente.id equal to that person's id)
When the order is saved
Then the order is linked to that person, whose name and CPF stay as they are,
  and typed contacts/addresses only fill a kind the person has none of
"""
from datetime import date
from decimal import Decimal

import pytest

from accounts.models import City, Person, PersonsAdresses, PersonsContacts, PersonType
from service_control.models import ServiceOrder, ServiceOrderPhase

NEW_CPF = "11144477735"
OTHER_CPF = "39053344705"


@pytest.fixture
def phases(db):
    for name in ("PENDENTE", "EM_PRODUCAO"):
        ServiceOrderPhase.objects.get_or_create(name=name)


def _client(name, cpf, phone=None, email=None):
    pt, _ = PersonType.objects.get_or_create(type="CLIENTE")
    person = Person.objects.create(name=name, cpf=cpf, person_type=pt)
    if phone or email:
        PersonsContacts.objects.create(person=person, phone=phone, email=email)
    return person


def _temp_person(name="TEMPORARIO"):
    pt, _ = PersonType.objects.get_or_create(type="CLIENTE")
    return Person.objects.create(name=name, cpf=None, person_type=pt)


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


def _put(client, order, cliente, draft=False, **extra):
    suffix = "?draft=true" if draft else ""
    payload = {"cliente": cliente, **extra}
    return client.put(
        f"/api/v1/service-orders/{order.id}/update/{suffix}", payload, format="json"
    )


def _phones(person):
    return sorted(
        p for p in PersonsContacts.objects.filter(person=person).values_list("phone", flat=True) if p
    )


def _emails(person):
    return sorted(
        e for e in PersonsContacts.objects.filter(person=person).values_list("email", flat=True) if e
    )


def _assert_taken(response, owner):
    assert response.status_code == 409, response.content
    assert response.data["code"] == "cpf_ja_cadastrado"
    assert response.data["person"] == {"id": owner.id, "name": owner.name}
    assert response.data["error"] == (
        f"CPF já cadastrado para {owner.name}. Use o cadastro existente ou corrija o CPF."
    )


TYPED = {
    "nome": "INTRUSO DIGITADO",
    "email": "intruso@example.com",
    "contatos": [{"tipo": "telefone", "valor": "34999990000"}],
}


@pytest.mark.django_db
class TestStrictUpdateNeverTakesOverAnotherPerson:
    def test_attendant_cannot_rename_the_admin_through_an_order(
        self, attendant_client, attendant_user, admin_user
    ):
        temp = _temp_person()
        order = _order(temp, attendant_user)

        response = _put(attendant_client, order, {**TYPED, "cpf": admin_user.cpf})

        _assert_taken(response, admin_user)
        admin_user.refresh_from_db()
        assert admin_user.name == "ADMIN TEST"
        assert _phones(admin_user) == []
        order.refresh_from_db()
        assert order.renter_id == temp.id

    def test_cpf_of_another_client_on_a_regular_client_order_is_409(
        self, attendant_client, attendant_user
    ):
        current = _client("CLIENTE ATUAL", NEW_CPF, phone="34911111111")
        owner = _client("DONA DO CPF", OTHER_CPF, phone="34922222222")
        order = _order(current, attendant_user)

        response = _put(attendant_client, order, {**TYPED, "cpf": "390.533.447-05"})

        _assert_taken(response, owner)
        owner.refresh_from_db()
        current.refresh_from_db()
        assert owner.name == "DONA DO CPF"
        assert current.name == "CLIENTE ATUAL"
        assert _phones(owner) == ["34922222222"]
        assert _emails(owner) == []
        order.refresh_from_db()
        assert order.renter_id == current.id

    def test_409_happens_before_any_order_field_is_saved(
        self, attendant_client, attendant_user, client_person
    ):
        order = _order(_temp_person(), attendant_user)
        response = _put(
            attendant_client,
            order,
            {**TYPED, "cpf": client_person.cpf},
            ordem_servico={"ocasiao": "padrinho", "observacoes": "não deve gravar"},
        )
        assert response.status_code == 409
        order.refresh_from_db()
        assert order.renter_role != "PADRINHO"
        assert order.observations != "não deve gravar"

    @pytest.mark.parametrize("where", ["cliente", "top"])
    def test_explicit_choice_links_without_touching_identity(
        self, attendant_client, attendant_user, where
    ):
        owner = _client("DONA DO CPF", OTHER_CPF, phone="34922222222")
        order = _order(_client("CLIENTE ATUAL", NEW_CPF), attendant_user)
        cliente = {**TYPED, "cpf": OTHER_CPF}
        extra = {}
        if where == "cliente":
            cliente["usar_cliente_existente"] = True
        else:
            extra["usar_cliente_existente"] = True

        response = _put(attendant_client, order, cliente, **extra)

        assert response.status_code == 200, response.content
        order.refresh_from_db()
        assert order.renter_id == owner.id
        owner.refresh_from_db()
        assert owner.name == "DONA DO CPF"
        assert owner.cpf == OTHER_CPF
        # já tinha telefone: o digitado não substitui; não tinha e-mail: entra
        assert _phones(owner) == ["34922222222"]
        assert _emails(owner) == ["intruso@example.com"]

    def test_cliente_id_of_the_owner_is_an_explicit_choice(
        self, attendant_client, attendant_user
    ):
        owner = _client("DONA DO CPF", OTHER_CPF)
        order = _order(_temp_person(), attendant_user)

        response = _put(attendant_client, order, {**TYPED, "cpf": OTHER_CPF, "id": owner.id})

        assert response.status_code == 200, response.content
        order.refresh_from_db()
        assert order.renter_id == owner.id
        owner.refresh_from_db()
        assert owner.name == "DONA DO CPF"
        assert _phones(owner) == ["34999990000"]

    def test_cliente_id_of_someone_else_is_not_a_choice(
        self, attendant_client, attendant_user
    ):
        owner = _client("DONA DO CPF", OTHER_CPF)
        order = _order(_temp_person(), attendant_user)
        response = _put(
            attendant_client, order, {**TYPED, "cpf": OTHER_CPF, "id": owner.id + 999}
        )
        _assert_taken(response, owner)

    def test_typed_address_only_fills_a_client_without_address(
        self, attendant_client, attendant_user
    ):
        city = City.objects.create(name="UBERLANDIA", uf="MG", code="1")
        owner = _client("DONA DO CPF", OTHER_CPF)
        PersonsAdresses.objects.create(person=owner, street="RUA ANTIGA", number="1", city=city)
        order = _order(_temp_person(), attendant_user)
        endereco = {"rua": "RUA DIGITADA", "numero": "2", "bairro": "B", "cidade": "UBERLANDIA"}

        response = _put(
            attendant_client,
            order,
            {**TYPED, "cpf": OTHER_CPF, "usar_cliente_existente": True, "enderecos": [endereco]},
        )

        assert response.status_code == 200, response.content
        streets = list(
            PersonsAdresses.objects.filter(person=owner).values_list("street", flat=True)
        )
        assert streets == ["RUA ANTIGA"]

    def test_explicit_choice_never_adds_contacts_to_an_employee(
        self, attendant_client, attendant_user, admin_user
    ):
        order = _order(_temp_person(), attendant_user)
        response = _put(
            attendant_client,
            order,
            {**TYPED, "cpf": admin_user.cpf, "usar_cliente_existente": True},
        )
        assert response.status_code == 200, response.content
        admin_user.refresh_from_db()
        assert admin_user.name == "ADMIN TEST"
        assert _phones(admin_user) == []
        assert _emails(admin_user) == []

    def test_order_already_pointing_to_an_employee_does_not_rename_them(
        self, attendant_client, attendant_user, admin_user
    ):
        # OS que o defeito antigo já re-apontou para o admin: salvar de novo
        # não pode renomeá-lo.
        order = _order(admin_user, attendant_user)
        response = _put(attendant_client, order, {**TYPED, "cpf": admin_user.cpf})
        assert response.status_code == 200, response.content
        admin_user.refresh_from_db()
        assert admin_user.name == "ADMIN TEST"
        assert _phones(admin_user) == []

    def test_own_client_can_still_fix_their_name(self, attendant_client, attendant_user):
        own = _client("NOME COM ERRO", NEW_CPF)
        order = _order(own, attendant_user)
        response = _put(attendant_client, order, {"nome": "Nome Certo", "cpf": NEW_CPF})
        assert response.status_code == 200, response.content
        own.refresh_from_db()
        assert own.name == "NOME CERTO"


@pytest.mark.django_db
class TestDraftNeverTakesOverAnotherPerson:
    def test_draft_warns_and_changes_nobody(self, attendant_client, attendant_user, admin_user):
        temp = _temp_person()
        order = _order(temp, attendant_user)

        response = _put(attendant_client, order, {**TYPED, "cpf": admin_user.cpf}, draft=True)

        assert response.status_code == 200, response.content
        warning = response.data["warnings"][0]
        assert warning["code"] == "cpf_ja_cadastrado"
        assert warning["person"] == {"id": admin_user.id, "name": admin_user.name}
        assert warning["message"] == (
            "CPF já cadastrado para ADMIN TEST. Use o cadastro existente ou corrija o CPF."
        )
        admin_user.refresh_from_db()
        assert admin_user.name == "ADMIN TEST"
        assert _phones(admin_user) == []
        temp.refresh_from_db()
        # o nome e o telefone digitados acompanham o CPF de outra pessoa:
        # não vão para o cadastro atual enquanto o atendente não decidir
        assert temp.name == "TEMPORARIO"
        assert temp.cpf is None
        assert _phones(temp) == []
        order.refresh_from_db()
        assert order.renter_id == temp.id

    def test_draft_with_explicit_choice_links_without_touching_identity(
        self, attendant_client, attendant_user
    ):
        owner = _client("DONA DO CPF", OTHER_CPF, phone="34922222222")
        order = _order(_client("CLIENTE ATUAL", NEW_CPF), attendant_user)

        response = _put(
            attendant_client,
            order,
            {**TYPED, "cpf": OTHER_CPF, "usar_cliente_existente": True},
            draft=True,
        )

        assert response.status_code == 200, response.content
        assert response.data["warnings"] == []
        order.refresh_from_db()
        assert order.renter_id == owner.id
        owner.refresh_from_db()
        assert owner.name == "DONA DO CPF"
        assert _phones(owner) == ["34922222222"]

    def test_draft_on_an_order_of_an_employee_does_not_rename_them(
        self, attendant_client, attendant_user, admin_user
    ):
        order = _order(admin_user, attendant_user)
        response = _put(
            attendant_client, order, {**TYPED, "cpf": admin_user.cpf}, draft=True
        )
        assert response.status_code == 200
        admin_user.refresh_from_db()
        assert admin_user.name == "ADMIN TEST"
        assert _phones(admin_user) == []


@pytest.mark.django_db
class TestPreTriageNeverTakesOverAnotherPerson:
    URL = "/api/v1/service-orders/pre-triage/"

    def _payload(self, cpf, **extra):
        return {
            "cliente_nome": "INTRUSO DIGITADO",
            "cpf": cpf,
            "telefone": "34999990000",
            "email": "intruso@example.com",
            "papel_evento": "NOIVO",
            "origem": "SITE",
            **extra,
        }

    def test_existing_cpf_is_409_and_no_order_is_created(
        self, attendant_client, admin_user, phases
    ):
        before = ServiceOrder.objects.count()
        response = attendant_client.post(self.URL, self._payload(admin_user.cpf), format="json")
        _assert_taken(response, admin_user)
        assert ServiceOrder.objects.count() == before
        admin_user.refresh_from_db()
        assert admin_user.name == "ADMIN TEST"
        assert _phones(admin_user) == []

    def test_explicit_choice_links_and_fills_only_missing_kinds(
        self, attendant_client, attendant_user, phases
    ):
        owner = _client("DONA DO CPF", OTHER_CPF, phone="34922222222")
        response = attendant_client.post(
            self.URL, self._payload("390.533.447-05", usar_cliente_existente=True), format="json"
        )
        assert response.status_code == 201, response.content
        order = ServiceOrder.objects.get(id=response.data["order_id"])
        assert order.renter_id == owner.id
        owner.refresh_from_db()
        assert owner.name == "DONA DO CPF"
        assert _phones(owner) == ["34922222222"]
        assert _emails(owner) == ["intruso@example.com"]

    def test_cliente_id_of_the_owner_is_an_explicit_choice(
        self, attendant_client, phases
    ):
        owner = _client("DONA DO CPF", OTHER_CPF)
        response = attendant_client.post(
            self.URL, self._payload(OTHER_CPF, cliente_id=owner.id), format="json"
        )
        assert response.status_code == 201, response.content
        assert ServiceOrder.objects.get(id=response.data["order_id"]).renter_id == owner.id

    def test_new_cpf_still_creates_the_client(self, attendant_client, phases):
        response = attendant_client.post(self.URL, self._payload(NEW_CPF), format="json")
        assert response.status_code == 201, response.content
        assert Person.objects.get(cpf=NEW_CPF).name == "INTRUSO DIGITADO"


@pytest.mark.django_db
class TestCreateNeverTakesOverAnotherPerson:
    URL = "/api/v1/service-orders/create/"

    def _payload(self, cpf, atendente, **extra):
        return {
            "cliente_nome": "INTRUSO DIGITADO",
            "cpf": cpf,
            "telefone": "34999990000",
            "atendente": atendente,
            "origem": "CLIENTE",
            "tipo_servico": "Aluguel",
            "papel_evento": "NOIVO",
            **extra,
        }

    def test_existing_cpf_is_409(self, attendant_client, attendant_user, admin_user, phases):
        before = ServiceOrder.objects.count()
        response = attendant_client.post(
            self.URL, self._payload(admin_user.cpf, attendant_user.name), format="json"
        )
        _assert_taken(response, admin_user)
        assert ServiceOrder.objects.count() == before
        assert _phones(admin_user) == []

    def test_explicit_choice_links_without_touching_identity(
        self, attendant_client, attendant_user, phases
    ):
        owner = _client("DONA DO CPF", OTHER_CPF, phone="34922222222")
        response = attendant_client.post(
            self.URL,
            self._payload(OTHER_CPF, attendant_user.name, usar_cliente_existente=True),
            format="json",
        )
        assert response.status_code == 201, response.content
        assert ServiceOrder.objects.get(id=response.data["order_id"]).renter_id == owner.id
        owner.refresh_from_db()
        assert owner.name == "DONA DO CPF"
        assert _phones(owner) == ["34922222222"]

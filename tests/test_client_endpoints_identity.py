"""
BDD — a tela Clientes não cria duplicata nem edita o cadastro de outra pessoa.

Defeitos em produção: "Cadastrar" com um CPF já cadastrado renomeava o dono do
CPF; editar um cliente chamava o mesmo register/ e, com o CPF trocado, criava
outra pessoa enquanto a tela dizia "atualizado". Não havia como editar um cliente
pelo id.

Given a CPF that already exists
When the Clientes screen registers it
Then the answer is 409 cpf_ja_cadastrado and nobody changes

Given a client
When the Clientes screen edits them by id (clients/<id>/update/)
Then name, phone and address change on that client only;
  the CPF changes only through update-cpf, which refuses a CPF of someone else;
  an employee is never edited through these endpoints
"""
import pytest

from accounts.models import City, Person, PersonsAdresses, PersonsContacts, PersonType

NEW_CPF = "11144477735"
OTHER_CPF = "39053344705"


def _client(name, cpf, phone=None, email=None):
    pt, _ = PersonType.objects.get_or_create(type="CLIENTE")
    person = Person.objects.create(name=name, cpf=cpf, person_type=pt)
    if phone or email:
        PersonsContacts.objects.create(person=person, phone=phone, email=email)
    return person


def _assert_taken(response, owner):
    assert response.status_code == 409, response.content
    assert response.data["code"] == "cpf_ja_cadastrado"
    assert response.data["person"] == {"id": owner.id, "name": owner.name}
    assert response.data["error"] == (
        f"CPF já cadastrado para {owner.name}. Use o cadastro existente ou corrija o CPF."
    )


@pytest.mark.django_db
class TestRegisterNeverUpdates:
    URL = "/api/v1/clients/register/"

    def test_existing_client_cpf_is_409_and_nothing_changes(self, attendant_client):
        owner = _client("DONA DO CPF", OTHER_CPF, phone="34922222222")
        response = attendant_client.post(
            self.URL,
            {"nome": "OUTRO NOME", "cpf": "390.533.447-05", "telefone": "34999990000"},
            format="json",
        )
        _assert_taken(response, owner)
        owner.refresh_from_db()
        assert owner.name == "DONA DO CPF"
        assert list(owner.contacts.values_list("phone", flat=True)) == ["34922222222"]

    def test_admin_cpf_is_409_and_the_admin_keeps_their_name(
        self, attendant_client, admin_user
    ):
        response = attendant_client.post(
            self.URL, {"nome": "RENOMEADO", "cpf": admin_user.cpf}, format="json"
        )
        _assert_taken(response, admin_user)
        admin_user.refresh_from_db()
        assert admin_user.name == "ADMIN TEST"

    def test_new_cpf_creates_the_client(self, attendant_client):
        response = attendant_client.post(
            self.URL, {"nome": "Nova Cliente", "cpf": NEW_CPF}, format="json"
        )
        assert response.status_code == 200, response.content
        assert response.data["message"] == "Cliente criado com sucesso"
        assert Person.objects.get(cpf=NEW_CPF).name == "NOVA CLIENTE"


@pytest.mark.django_db
class TestUpdateClientById:
    def _url(self, person):
        return f"/api/v1/clients/{person.id}/update/"

    def test_edits_name_phone_and_address_of_that_client(self, attendant_client):
        City.objects.create(name="UBERLANDIA", uf="MG", code="1")
        client = _client("NOME ANTIGO", NEW_CPF, phone="34911111111", email="a@example.com")

        response = attendant_client.put(
            self._url(client),
            {
                "nome": "Nome Novo",
                "telefone": "34933333333",
                "rua": "RUA NOVA",
                "numero": "10",
                "bairro": "CENTRO",
                "cidade": "Uberlandia",
            },
            format="json",
        )

        assert response.status_code == 200, response.content
        assert response.data["success"] is True
        assert response.data["message"] == "Cliente atualizado com sucesso"
        body = response.data["client"]
        assert body["id"] == client.id
        assert body["name"] == "NOME NOVO"
        assert body["cpf"] == NEW_CPF
        assert body["phone"] == "34933333333"
        # mexer só no telefone não apaga o e-mail mostrado
        assert body["email"] == "a@example.com"
        assert body["address"]["street"] == "RUA NOVA"
        assert body["address"]["city"] == "UBERLANDIA"
        assert Person.objects.filter(cpf=NEW_CPF).count() == 1

    def test_patch_is_accepted_too(self, attendant_client):
        client = _client("NOME ANTIGO", NEW_CPF)
        response = attendant_client.patch(self._url(client), {"nome": "X"}, format="json")
        assert response.status_code == 200, response.content
        client.refresh_from_db()
        assert client.name == "X"

    def test_unchanged_contact_is_not_duplicated(self, attendant_client):
        client = _client("CLIENTE", NEW_CPF, phone="34911111111", email="a@example.com")
        response = attendant_client.put(
            self._url(client),
            {"nome": "CLIENTE", "telefone": "34911111111", "email": "a@example.com"},
            format="json",
        )
        assert response.status_code == 200, response.content
        assert client.contacts.count() == 1

    def test_own_cpf_formatted_is_accepted(self, attendant_client):
        client = _client("CLIENTE", NEW_CPF)
        response = attendant_client.put(
            self._url(client), {"nome": "CLIENTE", "cpf": "111.444.777-35"}, format="json"
        )
        assert response.status_code == 200, response.content

    def test_cpf_of_another_person_is_409_and_nothing_changes(self, attendant_client):
        client = _client("CLIENTE", NEW_CPF)
        owner = _client("DONA DO CPF", OTHER_CPF)
        response = attendant_client.put(
            self._url(client), {"nome": "TROCADO", "cpf": OTHER_CPF}, format="json"
        )
        _assert_taken(response, owner)
        client.refresh_from_db()
        owner.refresh_from_db()
        assert client.name == "CLIENTE"
        assert client.cpf == NEW_CPF
        assert owner.name == "DONA DO CPF"

    def test_a_different_free_cpf_goes_through_update_cpf(self, attendant_client):
        client = _client("CLIENTE", NEW_CPF)
        response = attendant_client.put(
            self._url(client), {"nome": "TROCADO", "cpf": OTHER_CPF}, format="json"
        )
        assert response.status_code == 400, response.content
        assert response.data["code"] == "cpf_alterado"
        assert "Editar CPF" in response.data["error"]
        client.refresh_from_db()
        assert client.name == "CLIENTE"
        assert client.cpf == NEW_CPF
        assert not Person.objects.filter(cpf=OTHER_CPF).exists()

    def test_employee_cannot_be_edited_here(self, attendant_client, admin_user):
        response = attendant_client.put(
            self._url(admin_user), {"nome": "RENOMEADO"}, format="json"
        )
        assert response.status_code == 403, response.content
        assert "Funcionários" in response.data["error"]
        admin_user.refresh_from_db()
        assert admin_user.name == "ADMIN TEST"

    def test_unknown_id_is_404(self, attendant_client):
        response = attendant_client.put(
            "/api/v1/clients/999999/update/", {"nome": "X"}, format="json"
        )
        assert response.status_code == 404

    def test_address_without_city_is_400_not_500(self, attendant_client):
        client = _client("CLIENTE", NEW_CPF)
        response = attendant_client.put(self._url(client), {"rua": "RUA"}, format="json")
        assert response.status_code == 400, response.content
        assert response.data["error"] == "Informe a cidade do endereço."
        assert not PersonsAdresses.objects.filter(person=client).exists()

    def test_requires_authentication(self, api_client, db):
        client = _client("CLIENTE", NEW_CPF)
        assert api_client.put(self._url(client), {"nome": "X"}, format="json").status_code == 401


@pytest.mark.django_db
class TestUpdateCpfRefusesSomeoneElsesCpf:
    def _url(self, person):
        return f"/api/v1/clients/{person.id}/update-cpf/"

    def test_cpf_of_another_person_is_409(self, admin_client, client_person, attendant_user):
        response = admin_client.put(
            self._url(client_person), {"cpf": attendant_user.cpf}, format="json"
        )
        _assert_taken(response, attendant_user)
        client_person.refresh_from_db()
        assert client_person.cpf == "52998224725"

    def test_employee_cpf_cannot_be_changed_here(self, admin_client, attendant_user):
        response = admin_client.put(self._url(attendant_user), {"cpf": NEW_CPF}, format="json")
        assert response.status_code == 403, response.content
        attendant_user.refresh_from_db()
        assert attendant_user.cpf == "98765432100"

    def test_free_cpf_still_works(self, admin_client, client_person):
        response = admin_client.put(self._url(client_person), {"cpf": NEW_CPF}, format="json")
        assert response.status_code == 200, response.content
        client_person.refresh_from_db()
        assert client_person.cpf == NEW_CPF


@pytest.mark.django_db
def test_resending_the_same_address_does_not_duplicate_it(attendant_client):
    city = City.objects.create(name="UBERLANDIA", uf="MG", code="1")
    client = _client("CLIENTE", NEW_CPF)
    PersonsAdresses.objects.create(
        person=client, street="RUA A", number="1", cep="", neighborhood=None, city=city
    )
    response = attendant_client.put(
        f"/api/v1/clients/{client.id}/update/",
        {"rua": "RUA A", "numero": "1", "cidade": "uberlandia", "bairro": ""},
        format="json",
    )
    assert response.status_code == 200, response.content
    assert PersonsAdresses.objects.filter(person=client).count() == 1

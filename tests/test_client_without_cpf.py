"""
BDD — cliente sem CPF (criança, ou triagem sem CPF) também é editável.

Defeito: na tela Clientes, uma criança (cpf "CRIANCA-…") ou um cliente sem CPF
não podia ser editado; o formulário tirava dígitos do identificador e o servidor
respondia 400.

Given a client whose cpf is empty or an infant identifier
When the Clientes screen edits name, phone or address by id
  sending no CPF, an empty CPF or the identifier back
Then the edit is saved and the stored cpf stays as it was

Given any client in the list or detail
Then the payload says whether there is a real CPF (has_cpf), its formatted
  form (cpf_formatted, "" otherwise) and is_infant, so the form never reads
  digits out of the identifier
"""
import pytest

from accounts.models import Person, PersonType

VALID_CPF = "11144477735"


def _client(name, cpf=None, is_infant=False):
    pt, _ = PersonType.objects.get_or_create(type="CLIENTE")
    return Person.objects.create(name=name, cpf=cpf, person_type=pt, is_infant=is_infant)


def _put(client, person, payload):
    return client.put(f"/api/v1/clients/{person.id}/update/", payload, format="json")


@pytest.mark.django_db
class TestEditClientWithoutCpf:
    @pytest.mark.parametrize("cpf_field", ["absent", None, "", "   "])
    def test_client_without_cpf(self, attendant_client, cpf_field):
        person = _client("SEM CPF")
        payload = {"nome": "Sem Cpf Editado", "telefone": "34999990000"}
        if cpf_field != "absent":
            payload["cpf"] = cpf_field
        response = _put(attendant_client, person, payload)
        assert response.status_code == 200, response.content
        person.refresh_from_db()
        assert person.name == "SEM CPF EDITADO"
        assert person.cpf is None
        assert response.data["client"]["phone"] == "34999990000"

    @pytest.mark.parametrize(
        "stored", ["CRIANCA-0A1B2C3D4E5F", "INFANT-0A1B2C3D4E5F"]
    )
    @pytest.mark.parametrize("cpf_field", ["absent", "", None, "echo"])
    def test_infant_identifier(self, attendant_client, stored, cpf_field):
        person = _client("CRIANCA", cpf=stored, is_infant=True)
        payload = {"nome": "Criança Editada"}
        if cpf_field == "echo":
            payload["cpf"] = stored
        elif cpf_field != "absent":
            payload["cpf"] = cpf_field
        response = _put(attendant_client, person, payload)
        assert response.status_code == 200, response.content
        person.refresh_from_db()
        assert person.name == "CRIANÇA EDITADA"
        assert person.cpf == stored
        assert person.is_infant is True

    def test_digits_read_out_of_the_identifier_are_not_a_cpf_change(
        self, attendant_client
    ):
        # O formulário antigo mandava os dígitos que achava no identificador.
        person = _client("CRIANCA", cpf="CRIANCA-0A1B2C3D4E5F", is_infant=True)
        response = _put(attendant_client, person, {"nome": "CRIANCA", "cpf": "012345"})
        assert response.status_code == 400
        assert response.data["code"] == "cpf_alterado"
        person.refresh_from_db()
        assert person.cpf == "CRIANCA-0A1B2C3D4E5F"


@pytest.mark.django_db
class TestSummarySaysWhetherThereIsACpf:
    def _detail(self, client, person):
        response = client.get(f"/api/v1/clients/{person.id}/")
        assert response.status_code == 200, response.content
        return response.data

    def test_infant(self, attendant_client):
        person = _client("CRIANCA", cpf="CRIANCA-0A1B2C3D4E5F", is_infant=True)
        data = self._detail(attendant_client, person)
        assert data["is_infant"] is True
        assert data["has_cpf"] is False
        assert data["cpf_formatted"] == ""
        # o valor gravado continua vindo, para quem precisa do identificador
        assert data["cpf"] == "CRIANCA-0A1B2C3D4E5F"

    def test_without_cpf(self, attendant_client):
        data = self._detail(attendant_client, _client("SEM CPF"))
        assert data["has_cpf"] is False
        assert data["cpf_formatted"] == ""
        assert data["is_infant"] is False

    def test_regular_client(self, attendant_client):
        data = self._detail(attendant_client, _client("COM CPF", cpf=VALID_CPF))
        assert data["has_cpf"] is True
        assert data["cpf_formatted"] == "111.444.777-35"

    def test_list_carries_the_same_fields(self, attendant_client):
        _client("CRIANCA", cpf="CRIANCA-0A1B2C3D4E5F", is_infant=True)
        response = attendant_client.get("/api/v1/clients/list/")
        assert response.status_code == 200
        row = response.data["clients"][0]
        assert row["has_cpf"] is False
        assert row["is_infant"] is True
        assert row["cpf_formatted"] == ""

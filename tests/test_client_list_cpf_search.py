"""
BDD — a busca de Clientes acha o CPF digitado com máscara.

Defeito: em clients/list/?search=, "529.982.247-25" não achava o cliente cujo CPF
está gravado como 52998224725 (a busca era ILIKE do texto como veio).

Given a client whose CPF is stored as digits
When the list is searched with the CPF typed with dots, dash or spaces (whole or part)
Then the client is found; name, e-mail and phone search keep working
"""
import pytest

from accounts.models import Person, PersonsContacts, PersonType

URL = "/api/v1/clients/list/"


def _ids(response):
    assert response.status_code == 200, response.content
    return [row["id"] for row in response.data["clients"]]


@pytest.mark.django_db
class TestListSearchByCpf:
    @pytest.mark.parametrize(
        "search", ["529.982.247-25", " 529 982 247 25 ", "529.982", "247-25", "52998224725"]
    )
    def test_formatted_cpf_finds_the_client(self, attendant_client, client_person, search):
        assert _ids(attendant_client.get(URL, {"search": search})) == [client_person.id]

    def test_other_cpf_does_not_match(self, attendant_client, client_person):
        assert _ids(attendant_client.get(URL, {"search": "111.444.777-35"})) == []

    def test_name_email_and_phone_still_match(self, attendant_client, client_person):
        PersonsContacts.objects.create(
            person=client_person, phone="(34) 99999-0000", email="cliente@example.com"
        )
        assert _ids(attendant_client.get(URL, {"search": "teste"})) == [client_person.id]
        assert _ids(attendant_client.get(URL, {"search": "cliente@ex"})) == [client_person.id]
        assert _ids(attendant_client.get(URL, {"search": "99999-0000"})) == [client_person.id]

    def test_infant_identifier_is_still_searchable_as_text(self, attendant_client):
        pt, _ = PersonType.objects.get_or_create(type="CLIENTE")
        infant = Person.objects.create(
            name="CRIANCA", cpf="CRIANCA-0A1B2C3D4E5F", person_type=pt, is_infant=True
        )
        assert _ids(attendant_client.get(URL, {"search": "CRIANCA-0A1B"})) == [infant.id]

"""
BDD — CPF nunca derruba o servidor.

Urgências do cliente: "Na OS não acusa CPF inválido, mas não consigo concluí-la,
dá erro" e "CPF da OS conferir, senão eu faço todo o processo e dá erro no final".

Given any CPF input (formatted, number, null, list, placeholder de criança)
When it reaches any endpoint that reads a CPF
Then the answer is 2xx or 4xx with a message — never 500

Given a draft save with an invalid or already-registered CPF
When the draft is saved
Then it answers 200 with a warning and the client keeps a clean CPF
"""
from datetime import date
from decimal import Decimal

import pytest

from accounts.models import Person, PersonType
from service_control.models import ServiceOrder, ServiceOrderPhase

VALID_CPF = "11144477735"
WEIRD_CPFS = [None, "", "abc", 123, 11144477735, ["11144477735"], {"a": 1}, True, 5.5]


@pytest.fixture
def phases(db):
    for name in ("PENDENTE", "EM_PRODUCAO"):
        ServiceOrderPhase.objects.get_or_create(name=name)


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


def _temp_person(name="TEMPORARIO", **fields):
    pt, _ = PersonType.objects.get_or_create(type="CLIENTE")
    return Person.objects.create(name=name, cpf=None, person_type=pt, **fields)


def _put(client, order, cliente, draft=False, ordem_servico=None):
    suffix = "?draft=true" if draft else ""
    payload = {"cliente": cliente}
    if ordem_servico is not None:
        payload["ordem_servico"] = ordem_servico
    return client.put(
        f"/api/v1/service-orders/{order.id}/update/{suffix}", payload, format="json"
    )


@pytest.mark.django_db
class TestNo500OnAnyCpfInput:
    @pytest.mark.parametrize("cpf", WEIRD_CPFS)
    def test_os_create(self, admin_client, admin_user, phases, cpf):
        response = admin_client.post(
            "/api/v1/service-orders/create/",
            {
                "cliente_nome": "FULANO",
                "cpf": cpf,
                "atendente": admin_user.name,
                "origem": "CLIENTE",
                "tipo_servico": "Aluguel",
                "papel_evento": "NOIVO",
            },
            format="json",
        )
        assert response.status_code in (201, 400), response.content

    @pytest.mark.parametrize("cpf", WEIRD_CPFS)
    def test_pre_triage(self, admin_client, phases, cpf):
        response = admin_client.post(
            "/api/v1/service-orders/pre-triage/",
            {"cliente_nome": "FULANO", "cpf": cpf, "papel_evento": "NOIVO", "origem": "SITE"},
            format="json",
        )
        assert response.status_code in (201, 400), response.content

    @pytest.mark.parametrize("cpf", WEIRD_CPFS)
    def test_os_update_strict(self, admin_client, attendant_user, cpf):
        order = _order(_temp_person(), attendant_user)
        response = _put(admin_client, order, {"nome": "FULANO", "cpf": cpf})
        assert response.status_code in (200, 400), response.content

    @pytest.mark.parametrize("cpf", WEIRD_CPFS)
    def test_os_update_draft(self, admin_client, attendant_user, cpf):
        order = _order(_temp_person(), attendant_user)
        response = _put(admin_client, order, {"nome": "FULANO", "cpf": cpf}, draft=True)
        assert response.status_code == 200, response.content

    @pytest.mark.parametrize("cpf", WEIRD_CPFS)
    def test_client_register(self, admin_client, cpf):
        response = admin_client.post(
            "/api/v1/clients/register/", {"nome": "FULANO", "cpf": cpf}, format="json"
        )
        assert response.status_code in (200, 400), response.content

    @pytest.mark.parametrize("cpf", WEIRD_CPFS)
    def test_client_update_cpf(self, admin_client, client_person, cpf):
        response = admin_client.put(
            f"/api/v1/clients/{client_person.id}/update-cpf/", {"cpf": cpf}, format="json"
        )
        assert response.status_code in (200, 400), response.content

    @pytest.mark.parametrize("cpf", ["", "abc", "123", "CRIANCA-XYZ", "529.982.247-25"])
    def test_client_search(self, admin_client, client_person, cpf):
        response = admin_client.get("/api/v1/clients/search/", {"cpf": cpf})
        assert response.status_code in (200, 400, 404), response.content

    @pytest.mark.parametrize("cpf", WEIRD_CPFS)
    def test_employee_register(self, admin_client, cpf):
        response = admin_client.post(
            "/api/v1/employees/register/",
            {"name": "NOVO", "cpf": cpf, "role": "ATENDENTE"},
            format="json",
        )
        assert response.status_code in (200, 400), response.content

    @pytest.mark.parametrize("cpf", WEIRD_CPFS)
    def test_auth_register(self, api_client, db, cpf):
        response = api_client.post(
            "/api/v1/auth/register/",
            {
                "username": "novo",
                "password": "abc12345",
                "password_confirm": "abc12345",
                "name": "NOVO",
                "cpf": cpf,
            },
            format="json",
        )
        assert response.status_code in (200, 201, 400), response.content


@pytest.mark.django_db
class TestCpfCallersNormalize:
    def test_os_create_accepts_formatted_cpf_and_reuses_the_client(
        self, admin_client, admin_user, client_person, phases
    ):
        payload = {
            "cliente_nome": "OUTRO NOME",
            "cpf": " 529.982.247-25 ",
            "atendente": admin_user.name,
            "origem": "CLIENTE",
            "tipo_servico": "Aluguel",
            "papel_evento": "NOIVO",
        }
        # O CPF formatado é reconhecido como o do cliente existente: sem a
        # escolha explícita a resposta é 409 (ver test_cpf_owner_protection).
        response = admin_client.post("/api/v1/service-orders/create/", payload, format="json")
        assert response.status_code == 409, response.content
        assert response.data["person"]["id"] == client_person.id

        response = admin_client.post(
            "/api/v1/service-orders/create/",
            {**payload, "usar_cliente_existente": True},
            format="json",
        )
        assert response.status_code == 201, response.content
        order = ServiceOrder.objects.get(id=response.data["order_id"])
        assert order.renter_id == client_person.id
        client_person.refresh_from_db()
        assert client_person.name == "CLIENTE TESTE"

    def test_pre_triage_accepts_cpf_as_number(self, admin_client, phases):
        response = admin_client.post(
            "/api/v1/service-orders/pre-triage/",
            {"cliente_nome": "FULANO", "cpf": int(VALID_CPF), "papel_evento": "", "origem": ""},
            format="json",
        )
        assert response.status_code == 201, response.content
        assert Person.objects.filter(cpf=VALID_CPF).count() == 1

    def test_pre_triage_rejects_letters_instead_of_storing_them(self, admin_client, phases):
        response = admin_client.post(
            "/api/v1/service-orders/pre-triage/",
            {"cliente_nome": "FULANO", "cpf": "abc", "papel_evento": "", "origem": ""},
            format="json",
        )
        assert response.status_code == 400
        assert "CPF inválido" in response.data["error"]

    def test_client_register_stores_digits_only(self, admin_client):
        response = admin_client.post(
            "/api/v1/clients/register/",
            {"nome": "FULANO", "cpf": "111.444.777/35"},
            format="json",
        )
        assert response.status_code == 200, response.content
        assert response.data["client"]["cpf"] == VALID_CPF

    def test_client_update_cpf_accepts_number(self, admin_client, client_person):
        response = admin_client.put(
            f"/api/v1/clients/{client_person.id}/update-cpf/",
            {"cpf": int(VALID_CPF)},
            format="json",
        )
        assert response.status_code == 200, response.content
        client_person.refresh_from_db()
        assert client_person.cpf == VALID_CPF

    def test_client_search_finds_by_formatted_cpf(self, admin_client, client_person):
        response = admin_client.get("/api/v1/clients/search/", {"cpf": "529.982.247/25 "})
        assert response.status_code == 200
        assert response.data["id"] == client_person.id

    def test_client_search_finds_infant_by_placeholder(self, admin_client):
        infant = _temp_person("CRIANCA")
        infant.cpf = "CRIANCA-0A1B2C3D4E5F"
        infant.is_infant = True
        infant.save()
        response = admin_client.get("/api/v1/clients/search/", {"cpf": infant.cpf})
        assert response.status_code == 200
        assert response.data["id"] == infant.id

    def test_auth_register_rejects_duplicate_formatted_cpf(self, api_client, client_person):
        response = api_client.post(
            "/api/v1/auth/register/",
            {
                "username": "novo",
                "password": "abc12345",
                "password_confirm": "abc12345",
                "name": "NOVO",
                "cpf": "529.982.247-25",
            },
            format="json",
        )
        assert response.status_code == 400
        assert response.data["errors"]["cpf_error"] == "CPF já cadastrado."


@pytest.mark.django_db
class TestInfantPlaceholder:
    """O placeholder gerado é CRIANCA-; o código antigo procurava INFANT-."""

    def test_draft_marked_infant_then_strict_save_gets_a_placeholder(
        self, admin_client, attendant_user
    ):
        orders = [_order(_temp_person(f"CRIANCA {i}"), attendant_user) for i in range(2)]
        for order in orders:
            assert _put(
                admin_client, order, {"nome": "CRIANCA", "is_infant": True}, draft=True
            ).status_code == 200
            response = _put(
                admin_client, order, {"nome": "CRIANCA", "cpf": None, "is_infant": True}
            )
            # a segunda OS quebrava em UNIQUE(cpf="")
            assert response.status_code == 200, response.content
        cpfs = {ServiceOrder.objects.get(id=o.id).renter.cpf for o in orders}
        assert len(cpfs) == 2
        assert all(cpf.startswith("CRIANCA-") for cpf in cpfs)

    def test_echoed_placeholder_is_not_read_as_a_cpf(self, admin_client, attendant_user):
        infant = _temp_person("CRIANCA", is_infant=True)
        infant.cpf = "CRIANCA-12345678901A"
        infant.save()
        order = _order(infant, attendant_user)
        response = _put(
            admin_client, order, {"nome": "CRIANCA", "cpf": infant.cpf, "is_infant": True}
        )
        assert response.status_code == 200, response.content
        infant.refresh_from_db()
        assert infant.cpf == "CRIANCA-12345678901A"
        assert infant.is_infant is True
        order.refresh_from_db()
        assert order.renter_id == infant.id

    def test_real_cpf_converts_infant_to_regular_client(self, admin_client, attendant_user):
        infant = _temp_person("CRIANCA", is_infant=True)
        infant.cpf = "INFANT-0A1B2C3D4E5F"
        infant.save()
        order = _order(infant, attendant_user)
        response = _put(
            admin_client, order, {"nome": "CRIANCA", "cpf": "111.444.777-35", "is_infant": False}
        )
        assert response.status_code == 200, response.content
        infant.refresh_from_db()
        assert infant.cpf == VALID_CPF
        assert infant.is_infant is False

    def test_invalid_cpf_typed_for_infant_is_rejected_not_stored(
        self, admin_client, attendant_user
    ):
        infant = _temp_person("CRIANCA", is_infant=True)
        infant.cpf = "CRIANCA-0A1B2C3D4E5F"
        infant.save()
        order = _order(infant, attendant_user)
        response = _put(
            admin_client, order, {"nome": "CRIANCA", "cpf": "11144477700", "is_infant": False}
        )
        assert response.status_code == 400
        assert "CPF inválido" in response.data["error"]
        infant.refresh_from_db()
        assert infant.cpf == "CRIANCA-0A1B2C3D4E5F"


@pytest.mark.django_db
class TestDraftCpfWarnings:
    def test_invalid_cpf_warns_and_is_not_stored(self, admin_client, attendant_user):
        temp = _temp_person()
        order = _order(temp, attendant_user)
        response = _put(admin_client, order, {"nome": "FULANO", "cpf": "11144477700"}, draft=True)
        assert response.status_code == 200, response.content
        assert [w["code"] for w in response.data["warnings"]] == ["cpf_invalido"]
        assert response.data["warnings"][0]["message"]
        temp.refresh_from_db()
        assert temp.cpf is None
        assert temp.name == "FULANO"

    def test_cpf_of_another_client_warns_instead_of_integrity_error(
        self, admin_client, attendant_user, client_person
    ):
        temp = _temp_person()
        order = _order(temp, attendant_user)
        response = _put(
            admin_client, order, {"nome": "FULANO", "cpf": client_person.cpf}, draft=True
        )
        assert response.status_code == 200, response.content
        warning = response.data["warnings"][0]
        assert warning["code"] == "cpf_ja_cadastrado"
        assert warning["person"] == {"id": client_person.id, "name": client_person.name}
        temp.refresh_from_db()
        assert temp.cpf is None
        order.refresh_from_db()
        assert order.renter_id == temp.id

    def test_valid_new_cpf_is_stored_without_warnings(self, admin_client, attendant_user):
        temp = _temp_person()
        order = _order(temp, attendant_user)
        response = _put(
            admin_client, order, {"nome": "FULANO", "cpf": "111.444.777-35"}, draft=True
        )
        assert response.status_code == 200, response.content
        assert response.data["warnings"] == []
        temp.refresh_from_db()
        assert temp.cpf == VALID_CPF

    def test_own_cpf_does_not_warn(self, admin_client, attendant_user, client_person):
        order = _order(client_person, attendant_user)
        response = _put(
            admin_client, order, {"nome": "CLIENTE TESTE", "cpf": client_person.cpf}, draft=True
        )
        assert response.status_code == 200
        assert response.data["warnings"] == []

    def test_draft_without_cliente_has_empty_warnings(self, admin_client, attendant_user):
        order = _order(_temp_person(), attendant_user)
        response = admin_client.put(
            f"/api/v1/service-orders/{order.id}/update/?draft=true",
            {"ordem_servico": {"ocasiao": "noivo"}},
            format="json",
        )
        assert response.status_code == 200
        assert response.data["warnings"] == []


@pytest.mark.django_db
class TestValidateCpfEndpoint:
    URL = "/api/v1/clients/validate-cpf/"

    def test_requires_authentication(self, api_client):
        assert api_client.get(self.URL, {"cpf": VALID_CPF}).status_code == 401

    def test_valid_unknown_cpf(self, attendant_client):
        response = attendant_client.get(self.URL, {"cpf": "111.444.777-35"})
        assert response.status_code == 200
        assert response.data == {
            "valid": True,
            "normalized": VALID_CPF,
            "formatted": "111.444.777-35",
            "exists": False,
            "person": None,
            "message": "CPF válido.",
        }

    def test_valid_registered_cpf(self, attendant_client, client_person):
        response = attendant_client.get(self.URL, {"cpf": client_person.cpf})
        assert response.status_code == 200
        assert response.data["valid"] is True
        assert response.data["exists"] is True
        assert response.data["person"] == {
            "id": client_person.id,
            "name": "CLIENTE TESTE",
            "is_infant": False,
        }
        assert "CLIENTE TESTE" in response.data["message"]

    @pytest.mark.parametrize("cpf", ["11144477700", "123", "abc", "00000000000", "1114447773512"])
    def test_invalid_cpf_is_still_200(self, attendant_client, cpf):
        response = attendant_client.get(self.URL, {"cpf": cpf})
        assert response.status_code == 200
        assert response.data["valid"] is False
        assert response.data["exists"] is False
        assert response.data["person"] is None
        assert response.data["message"] == "CPF inválido. Verifique os dígitos."

    def test_missing_cpf_is_still_200(self, attendant_client):
        response = attendant_client.get(self.URL)
        assert response.status_code == 200
        assert response.data["valid"] is False
        assert response.data["normalized"] == ""
        assert response.data["message"] == "Informe o CPF."

    def test_placeholder_is_not_a_cpf(self, attendant_client):
        response = attendant_client.get(self.URL, {"cpf": "CRIANCA-0A1B2C3D4E5F"})
        assert response.status_code == 200
        assert response.data["valid"] is False
        assert response.data["normalized"] == ""

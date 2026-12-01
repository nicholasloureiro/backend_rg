"""
BDD — only an administrator manages accounts, and the shop never loses its last admin.

Revisão: "Any employee can deactivate any account, including the only ADMINISTRADOR,
from the Funcionários screen".

Given an ATENDENTE (or RECEPÇÃO)
When they call employees/toggle-status/ for anyone
Then 403 and nobody's account changes

Given an ADMINISTRADOR
When they deactivate themselves, or the last active ADMINISTRADOR
Then 400 with a pt-BR message and the account stays active

Given employees/<id>/update/
When a non-admin sends a role different from their own
Then 403 (it used to be silently ignored)
When an admin demotes the last active ADMINISTRADOR
Then 400
"""

import pytest
from django.contrib.auth.models import User

from accounts.models import Person, PersonType

TOGGLE = "/api/v1/employees/toggle-status/"


def _employee(kind, cpf, active=True):
    pt, _ = PersonType.objects.get_or_create(type=kind)
    user = User.objects.create_user(username=cpf, password="test123", is_active=active)
    return Person.objects.create(user=user, name=f"{kind} {cpf}", cpf=cpf, person_type=pt)


def _active(person):
    person.user.refresh_from_db()
    return person.user.is_active


@pytest.mark.django_db
class TestToggleStatusIsAdminOnly:
    def test_attendant_cannot_deactivate_the_admin(self, attendant_client, admin_user):
        response = attendant_client.post(TOGGLE, {"person_id": admin_user.id, "active": False}, format="json")
        assert response.status_code == 403
        assert response.json()["error"] == "Apenas administradores podem ativar ou desativar funcionários."
        assert _active(admin_user)

    def test_attendant_cannot_reactivate_a_fired_employee(self, attendant_client):
        fired = _employee("ATENDENTE", "11144477735", active=False)
        response = attendant_client.post(TOGGLE, {"person_id": fired.id, "active": True}, format="json")
        assert response.status_code == 403
        assert not _active(fired)

    def test_reception_cannot_toggle_either(self, api_client, admin_user):
        reception = _employee("RECEPÇÃO", "52998224725")
        api_client.force_authenticate(user=reception.user)
        response = api_client.post(TOGGLE, {"person_id": admin_user.id, "active": False}, format="json")
        assert response.status_code == 403
        assert _active(admin_user)

    def test_admin_toggles_an_attendant(self, admin_client, attendant_user):
        response = admin_client.post(TOGGLE, {"person_id": attendant_user.id, "active": False}, format="json")
        assert response.status_code == 200
        assert not _active(attendant_user)
        response = admin_client.post(TOGGLE, {"person_id": attendant_user.id, "active": True}, format="json")
        assert response.status_code == 200
        assert _active(attendant_user)

    def test_admin_cannot_deactivate_themselves(self, admin_client, admin_user):
        _employee("ADMINISTRADOR", "11144477735")  # another admin exists: self is still refused
        response = admin_client.post(TOGGLE, {"person_id": admin_user.id, "active": False}, format="json")
        assert response.status_code == 400
        assert response.json()["error"] == "Você não pode desativar a sua própria conta."
        assert _active(admin_user)

    def test_admin_cannot_deactivate_the_last_active_admin(self, api_client, admin_user):
        # The caller is an admin whose account was made inactive after login (token still valid):
        # the target is the only *active* admin, so the shop would be locked out.
        other = _employee("ADMINISTRADOR", "11144477735", active=False)
        api_client.force_authenticate(user=other.user)
        response = api_client.post(TOGGLE, {"person_id": admin_user.id, "active": False}, format="json")
        assert response.status_code == 400
        assert response.json()["error"] == (
            "Não é possível desativar o último administrador ativo. Cadastre ou ative outro administrador antes."
        )
        assert _active(admin_user)

    def test_admin_deactivates_another_admin_when_one_stays_active(self, admin_client):
        other = _employee("ADMINISTRADOR", "11144477735")
        response = admin_client.post(TOGGLE, {"person_id": other.id, "active": False}, format="json")
        assert response.status_code == 200
        assert not _active(other)


@pytest.mark.django_db
class TestEmployeeUpdateRole:
    def _url(self, person):
        return f"/api/v1/employees/{person.id}/update/"

    def test_attendant_cannot_promote_themselves(self, attendant_client, attendant_user):
        response = attendant_client.put(
            self._url(attendant_user), {"name": "ATENDENTE", "role": "ADMINISTRADOR"}, format="json"
        )
        assert response.status_code == 403
        assert response.json()["error"] == "Apenas administradores podem alterar o cargo de um funcionário."
        attendant_user.refresh_from_db()
        assert attendant_user.person_type.type == "ATENDENTE"

    def test_attendant_resending_their_own_role_still_saves_their_data(self, attendant_client, attendant_user):
        response = attendant_client.put(
            self._url(attendant_user), {"name": "NOVO NOME", "role": "ATENDENTE"}, format="json"
        )
        assert response.status_code == 200, response.content
        attendant_user.refresh_from_db()
        assert attendant_user.name == "NOVO NOME"

    def test_admin_cannot_demote_the_last_active_admin(self, admin_client, admin_user):
        response = admin_client.put(self._url(admin_user), {"role": "ATENDENTE"}, format="json")
        assert response.status_code == 400
        assert response.json()["error"] == (
            "Não é possível tirar o cargo do último administrador ativo. Cadastre ou ative outro administrador antes."
        )
        admin_user.refresh_from_db()
        assert admin_user.person_type.type == "ADMINISTRADOR"

    def test_admin_changes_an_attendant_role(self, admin_client, attendant_user):
        response = admin_client.put(self._url(attendant_user), {"role": "RECEPÇÃO"}, format="json")
        assert response.status_code == 200
        attendant_user.refresh_from_db()
        assert attendant_user.person_type.type == "RECEPÇÃO"

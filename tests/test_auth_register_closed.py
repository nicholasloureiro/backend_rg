"""
BDD — nobody becomes staff without an administrator.

Revisão: "Public self-registration returns a working ATENDENTE JWT (anyone on the
internet becomes staff)" and the password-reset view (AllowAny, crash on anonymous,
echo of the new password).

Given an anonymous visitor (or any logged-in user)
When they POST auth/register/
Then the route does not exist (404), no account is created and no token is issued.
Funcionários are created only through employees/register/ (admin).

Given the change-password call
When it is anonymous
Then 401 (it used to crash into a 500 on AnonymousUser)
When it succeeds
Then the answer never contains the new password
"""

import pytest
from django.contrib.auth.models import User

from accounts.models import Person

PAYLOAD = {
    "username": "intruso",
    "password": "x1y2z3w4",
    "password_confirm": "x1y2z3w4",
    "name": "Intruso",
    "cpf": "11144477735",
    "email": "intruso@exemplo.com",
    "phone": "34999990000",
}


@pytest.mark.django_db
class TestPublicRegisterIsClosed:
    def test_anonymous_register_creates_nothing_and_issues_no_token(self, api_client):
        response = api_client.post("/api/v1/auth/register/", PAYLOAD, format="json")
        assert response.status_code == 404
        assert b"access" not in response.content
        assert not User.objects.filter(username="intruso").exists()
        assert not Person.objects.filter(cpf="11144477735").exists()

    def test_logged_in_register_is_gone_too(self, admin_client):
        response = admin_client.post("/api/v1/auth/register/", PAYLOAD, format="json")
        assert response.status_code == 404
        assert not User.objects.filter(username="intruso").exists()

    def test_admin_still_creates_employees_through_employees_register(self, admin_client):
        response = admin_client.post(
            "/api/v1/employees/register/",
            {"name": "NOVA ATENDENTE", "cpf": "11144477735", "role": "ATENDENTE"},
            format="json",
        )
        assert response.status_code == 200, response.content
        assert "access" not in response.json()


@pytest.mark.django_db
class TestPasswordReset:
    def test_anonymous_gets_401_not_500(self, api_client):
        response = api_client.post(
            "/api/v1/auth/password-reset/", {"old_password": "a", "new_password": "b"}, format="json"
        )
        assert response.status_code == 401

    def test_success_never_echoes_the_new_password(self, admin_client, admin_user):
        response = admin_client.post(
            "/api/v1/auth/password-reset/",
            {"old_password": "test123", "new_password": "NovaSenha#2026"},
            format="json",
        )
        assert response.status_code == 200, response.content
        assert b"NovaSenha#2026" not in response.content
        assert "new_password" not in response.json()
        admin_user.user.refresh_from_db()
        assert admin_user.user.check_password("NovaSenha#2026")

    def test_wrong_old_password_is_400_in_portuguese(self, admin_client, admin_user):
        response = admin_client.post(
            "/api/v1/auth/password-reset/",
            {"old_password": "errada", "new_password": "NovaSenha#2026"},
            format="json",
        )
        assert response.status_code == 400
        assert response.json()["error"] == "Senha antiga inválida"
        admin_user.user.refresh_from_db()
        assert admin_user.user.check_password("test123")

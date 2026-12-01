"""Registro de erros e reclamações (complaints/)."""
from datetime import date
from decimal import Decimal

import pytest

from service_control.models import Complaint, ServiceOrder, ServiceOrderPhase

URL = "/api/v1/complaints/"


@pytest.fixture
def order(db, client_person, admin_user):
    phase, _ = ServiceOrderPhase.objects.get_or_create(name="PENDENTE")
    return ServiceOrder.objects.create(
        renter=client_person,
        employee=admin_user,
        attendant=admin_user,
        order_date=date(2026, 11, 1),
        service_order_phase=phase,
        total_value=Decimal("100.00"),
        advance_payment=Decimal("0.00"),
        service_type="Aluguel",
    )


def make(employee, **kw):
    data = {"date": date(2026, 11, 10), "kind": "ERRO", "employee": employee, "relato": "Bainha errada"}
    data.update(kw)
    return Complaint.objects.create(**data)


@pytest.mark.django_db
class TestCreate:
    def test_attendant_creates_with_defaults(self, attendant_client, attendant_user, order, client_person):
        resp = attendant_client.post(
            URL,
            {"kind": "RECLAMACAO", "relato": "Cliente reclamou do atraso", "service_order_id": order.id},
            format="json",
        )
        assert resp.status_code == 201, resp.data
        body = resp.json()
        assert body["kind"] == "RECLAMACAO"
        assert body["employee_id"] == attendant_user.id
        assert body["employee_name"] == "ATENDENTE TEST"
        assert body["service_order_id"] == order.id
        # Sem client_id explícito, o cliente vem da OS.
        assert body["client_id"] == client_person.id
        assert body["client_name"] == "CLIENTE TESTE"
        assert body["solucao"] == ""
        assert body["date"] == date.today().isoformat()

    def test_explicit_employee_and_date(self, attendant_client, admin_user):
        resp = attendant_client.post(
            URL,
            {"kind": "ERRO", "relato": "x", "employee_id": admin_user.id, "date": "2026-10-05"},
            format="json",
        )
        assert resp.status_code == 201, resp.data
        assert resp.json()["employee_id"] == admin_user.id
        assert resp.json()["date"] == "2026-10-05"

    @pytest.mark.parametrize(
        "payload,field",
        [
            ({"relato": "x"}, "kind"),
            ({"kind": "OUTRO", "relato": "x"}, "kind"),
            ({"kind": "ERRO"}, "relato"),
            ({"kind": "ERRO", "relato": "   "}, "relato"),
            ({"kind": "ERRO", "relato": "x", "date": "31/02/2026"}, "date"),
            ({"kind": "ERRO", "relato": "x", "service_order_id": 999999}, "service_order_id"),
            ({"kind": "ERRO", "relato": "x", "client_id": 999999}, "client_id"),
            ({"kind": "ERRO", "relato": "x", "employee_id": 999999}, "employee_id"),
            ({"kind": "ERRO", "relato": "x", "employee_id": True}, "employee_id"),
            ({"kind": "ERRO", "relato": "x", "client_id": True}, "client_id"),
        ],
    )
    def test_validation_pt_br(self, attendant_client, payload, field):
        resp = attendant_client.post(URL, payload, format="json")
        assert resp.status_code == 400
        assert field in resp.json()["errors"]
        assert resp.json()["error"] == "Dados inválidos."

    def test_requires_auth(self, api_client):
        assert api_client.post(URL, {"kind": "ERRO", "relato": "x"}, format="json").status_code == 401


@pytest.mark.django_db
class TestList:
    def test_filters_and_pagination(self, attendant_client, attendant_user, admin_user, client_person):
        make(attendant_user, date=date(2026, 10, 1), relato="Faltou gravata")
        make(admin_user, date=date(2026, 11, 5), kind="RECLAMACAO", relato="Demora", client=client_person)
        make(attendant_user, date=date(2026, 11, 20), relato="Cor trocada")

        body = attendant_client.get(URL).json()
        assert body["count"] == 3
        assert body["page"] == 1 and body["total_pages"] == 1
        # Mais recentes primeiro.
        assert [r["relato"] for r in body["results"]] == ["Cor trocada", "Demora", "Faltou gravata"]

        assert attendant_client.get(URL, {"start_date": "2026-11-01"}).json()["count"] == 2
        assert attendant_client.get(URL, {"end_date": "2026-11-05"}).json()["count"] == 2
        assert attendant_client.get(URL, {"employee_id": admin_user.id}).json()["count"] == 1
        assert attendant_client.get(URL, {"kind": "RECLAMACAO"}).json()["count"] == 1
        assert attendant_client.get(URL, {"search": "gravata"}).json()["count"] == 1
        assert attendant_client.get(URL, {"search": "cliente teste"}).json()["count"] == 1

        page2 = attendant_client.get(URL, {"page": 2, "page_size": 2}).json()
        assert page2["total_pages"] == 2 and len(page2["results"]) == 1

    def test_bad_date_filter(self, attendant_client):
        resp = attendant_client.get(URL, {"start_date": "ontem"})
        assert resp.status_code == 400


@pytest.mark.django_db
class TestAdminOnly:
    def test_patch_admin(self, admin_client, attendant_user):
        c = make(attendant_user)
        resp = admin_client.patch(f"{URL}{c.id}/", {"solucao": "Refeita a bainha"}, format="json")
        assert resp.status_code == 200, resp.data
        assert resp.json()["solucao"] == "Refeita a bainha"
        c.refresh_from_db()
        assert c.solucao == "Refeita a bainha"

    def test_patch_validation(self, admin_client, attendant_user):
        c = make(attendant_user)
        resp = admin_client.patch(f"{URL}{c.id}/", {"kind": "X"}, format="json")
        assert resp.status_code == 400
        assert "kind" in resp.json()["errors"]

    def test_patch_delete_forbidden_for_attendant(self, attendant_client, attendant_user):
        c = make(attendant_user)
        assert attendant_client.patch(f"{URL}{c.id}/", {"solucao": "x"}, format="json").status_code == 403
        assert attendant_client.delete(f"{URL}{c.id}/").status_code == 403
        assert Complaint.objects.filter(id=c.id).exists()

    def test_delete_admin(self, admin_client, attendant_user):
        c = make(attendant_user)
        assert admin_client.delete(f"{URL}{c.id}/").status_code == 204
        assert not Complaint.objects.filter(id=c.id).exists()
        assert admin_client.delete(f"{URL}{c.id}/").status_code == 404

    def test_summary(self, admin_client, attendant_user, admin_user):
        make(attendant_user, date=date(2026, 10, 1))
        make(attendant_user, date=date(2026, 11, 5), kind="RECLAMACAO", solucao="Resolvido")
        make(admin_user, date=date(2026, 11, 20))
        make(admin_user, date=date(2025, 1, 1))

        body = admin_client.get(f"{URL}summary/", {"start_date": "2026-10-01", "end_date": "2026-11-30"}).json()
        assert body["total"] == 3
        assert body["by_month"] == [
            {"mes": "2026-10", "quantidade": 1},
            {"mes": "2026-11", "quantidade": 2},
        ]
        assert body["by_employee"] == [
            {"employee_id": attendant_user.id, "nome": "ATENDENTE TEST", "quantidade": 2},
            {"employee_id": admin_user.id, "nome": "ADMIN TEST", "quantidade": 1},
        ]
        assert body["by_kind"] == [
            {"kind": "ERRO", "label": "Erro", "quantidade": 2},
            {"kind": "RECLAMACAO", "label": "Reclamação", "quantidade": 1},
        ]
        assert body["resolved"] == 1
        assert body["unresolved"] == 2

    def test_summary_forbidden_for_attendant(self, attendant_client):
        assert attendant_client.get(f"{URL}summary/").status_code == 403


@pytest.mark.django_db
class TestEmployeeAndResolved:
    """Responsável pode ser funcionário inativo, nunca um cliente; resolvido é derivado."""

    def test_inactive_employee_is_accepted(self, attendant_client, admin_user):
        admin_user.user.is_active = False
        admin_user.user.save()
        resp = attendant_client.post(
            URL, {"kind": "ERRO", "relato": "x", "employee_id": admin_user.id}, format="json"
        )
        assert resp.status_code == 201, resp.data
        assert resp.json()["employee_id"] == admin_user.id

    def test_client_is_not_an_employee(self, attendant_client, client_person):
        resp = attendant_client.post(
            URL, {"kind": "ERRO", "relato": "x", "employee_id": client_person.id}, format="json"
        )
        assert resp.status_code == 400
        assert resp.json()["errors"]["employee_id"] == "Funcionário não encontrado."

    def test_resolved_follows_solucao(self, attendant_client, attendant_user):
        make(attendant_user, solucao="")
        make(attendant_user, solucao="Refeita a bainha")
        rows = attendant_client.get(URL).json()["results"]
        assert sorted(r["resolved"] for r in rows) == [False, True]

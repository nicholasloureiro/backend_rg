"""
Eventos, buscas e histórico do cliente.

Status do evento
    Dado um evento
    Quando a data é hoje ou futura, ele é AGENDADO; passou com OS em andamento, POSSUI
    PENDÊNCIAS; passou sem nada em andamento, FINALIZADO (CANCELADO nunca aparece)

Listagem e busca de eventos
    Os finalizados ficam fora por padrão, antes da paginação; não finalizados primeiro,
    por data, sem data por último; a busca traz os próximos primeiro

Vínculo de OS
    event_id null desvincula; evento passado vincula com aviso

Busca de OS
    Por nome, CPF (com ou sem pontuação) ou número, em qualquer fase, paginada, sem itens

Histórico do cliente
    Qualquer pessoa (não só tipo CLIENTE), resumo sem itens e paginação opcional

Edição pelo administrador
    OS finalizada, recusada ou cancelada é corrigida sem mudar de fase nem de livro
"""
from datetime import date, timedelta
from decimal import Decimal

import pytest

from service_control.models import Event, ServiceOrder, ServiceOrderPhase
from service_control.phases import event_status

TODAY = date.today()
ONTEM = TODAY - timedelta(days=1)
AMANHA = TODAY + timedelta(days=1)


def _phase(name):
    return ServiceOrderPhase.objects.get_or_create(name=name)[0]


def _os(phase, **extra):
    return ServiceOrder.objects.create(
        order_date=extra.pop("order_date", TODAY), service_order_phase=_phase(phase),
        total_value=extra.pop("total_value", Decimal("100")), **extra,
    )


class TestEventStatusRule:
    @pytest.mark.parametrize(
        "event_date,total,finished,in_progress,expected",
        [
            (AMANHA, 0, 0, 0, "AGENDADO"),
            (TODAY, 3, 0, 3, "AGENDADO"),
            (ONTEM, 0, 0, 0, "FINALIZADO"),
            (ONTEM, 2, 0, 0, "FINALIZADO"),  # só recusadas
            (ONTEM, 2, 2, 0, "FINALIZADO"),
            (ONTEM, 2, 1, 1, "POSSUI PENDÊNCIAS"),
            (None, 0, 0, 0, "N/A"),
        ],
    )
    def test_rule(self, event_date, total, finished, in_progress, expected):
        assert event_status(event_date, total, finished, in_progress, TODAY) == expected


@pytest.fixture
def eventos(db):
    def evento(nome, data, *fases):
        e = Event.objects.create(name=nome, event_date=data)
        for fase in fases:
            _os(fase, event=e)
        return e

    return {
        "futuro_longe": evento("Formatura Longe", TODAY + timedelta(days=30), "PENDENTE"),
        "futuro_perto": evento("Formatura Perto", AMANHA),
        "pendente": evento("Casamento Pendente", TODAY - timedelta(days=3), "AGUARDANDO_DEVOLUCAO"),
        "finalizado": evento("Casamento Antigo", TODAY - timedelta(days=10), "FINALIZADO"),
        "so_recusadas": evento("Casamento Recusado", ONTEM, "RECUSADA"),
        "sem_data": evento("Sem Data", None),
    }


@pytest.mark.django_db
class TestListWithStatus:
    URL = "/api/v1/events/list-with-status/"

    def test_hides_finalized_before_pagination_and_orders(self, admin_client, eventos):
        body = admin_client.get(f"{self.URL}?page_size=3").json()
        assert body["count"] == 4
        assert body["total_pages"] == 2
        assert [e["name"] for e in body["events"]] == [
            "Casamento Pendente", "Formatura Perto", "Formatura Longe",
        ]
        page2 = admin_client.get(f"{self.URL}?page_size=3&page=2").json()
        assert [e["name"] for e in page2["events"]] == ["Sem Data"]
        assert all(e["status"] != "CANCELADO" for e in body["events"] + page2["events"])

    def test_include_finalized(self, admin_client, eventos):
        body = admin_client.get(f"{self.URL}?include_finalized=true&page_size=50").json()
        assert body["count"] == 6
        names = [e["name"] for e in body["events"]]
        # Finalizados depois dos não finalizados, também por data.
        assert names[-2:] == ["Casamento Antigo", "Casamento Recusado"]
        status = {e["name"]: e["status"] for e in body["events"]}
        assert status["Casamento Recusado"] == "FINALIZADO"
        assert status["Casamento Pendente"] == "POSSUI PENDÊNCIAS"


@pytest.mark.django_db
class TestEventSearch:
    URL = "/api/v1/events/search/"

    def test_upcoming_first_and_finalized_hidden(self, attendant_client, eventos):
        rows = attendant_client.get(f"{self.URL}?q=a").json()
        assert [r["name"] for r in rows] == [
            "Formatura Perto", "Formatura Longe", "Casamento Pendente", "Sem Data",
        ]
        assert set(rows[0]) == {"id", "name", "event_date", "status"}
        assert rows[0]["event_date"] == AMANHA.isoformat()

    def test_query_limit_and_include_finalized(self, attendant_client, eventos):
        rows = attendant_client.get(f"{self.URL}?q=casamento&include_finalized=true").json()
        # Passados: mais recente primeiro.
        assert [r["name"] for r in rows] == [
            "Casamento Recusado", "Casamento Pendente", "Casamento Antigo",
        ]
        assert len(attendant_client.get(f"{self.URL}?q=&limit=2").json()) == 2


@pytest.mark.django_db
class TestLinkServiceOrder:
    URL = "/api/v1/events/link-service-order/"

    def test_unlink_with_null(self, attendant_client, eventos):
        order = _os("PENDENTE", event=eventos["futuro_perto"])
        resp = attendant_client.post(
            self.URL, {"service_order_id": order.id, "event_id": None}, format="json"
        )
        assert resp.status_code == 200, resp.json()
        assert resp.json()["event_id"] is None
        order.refresh_from_db()
        assert order.event_id is None

    def test_past_event_links_with_warning(self, attendant_client, eventos):
        order = _os("PENDENTE")
        resp = attendant_client.post(
            self.URL, {"service_order_id": order.id, "event_id": eventos["pendente"].id},
            format="json",
        )
        assert resp.status_code == 200
        assert "já passou" in resp.json()["warning"]
        future = attendant_client.post(
            self.URL, {"service_order_id": order.id, "event_id": eventos["futuro_perto"].id},
            format="json",
        ).json()
        assert future["warning"] is None


@pytest.mark.django_db
class TestOrderSearch:
    URL = "/api/v1/service-orders/search/"

    def test_finds_across_phases(self, attendant_client, client_person, admin_user):
        evento = Event.objects.create(name="Baile", event_date=ONTEM)
        ids = [
            _os(fase, renter=client_person, employee=admin_user, event=evento).id
            for fase in ("PENDENTE", "AGUARDANDO_RETIRADA", "FINALIZADO", "RECUSADA", "CANCELADA")
        ]
        _os("PENDENTE", client_name="OUTRA PESSOA")
        _os("FINALIZADO", renter=client_person, is_virtual=True)

        body = attendant_client.get(f"{self.URL}?q=cliente%20teste").json()
        assert body["count"] == 5
        assert sorted(r["id"] for r in body["results"]) == sorted(ids)
        row = next(r for r in body["results"] if r["phase"] == "AGUARDANDO_RETIRADA")
        assert row["is_late"] is True  # evento passou sem retirada
        assert row["client"] == {"id": client_person.id, "name": "CLIENTE TESTE",
                                 "cpf": client_person.cpf}
        assert row["event_name"] == "Baile" and row["event_date"] == ONTEM.isoformat()
        assert row["employee_name"] == admin_user.name
        assert "itens" not in row

        cpf = client_person.cpf
        formatted = f"{cpf[:3]}.{cpf[3:6]}.{cpf[6:9]}-{cpf[9:]}"
        assert attendant_client.get(f"{self.URL}?q={formatted}").json()["count"] == 5
        by_id = attendant_client.get(f"{self.URL}?q={ids[3]}").json()
        assert by_id["results"][0]["id"] == ids[3]

    def test_pagination_and_empty_query(self, attendant_client, client_person):
        for _ in range(3):
            _os("PENDENTE", renter=client_person)
        body = attendant_client.get(f"{self.URL}?q=cliente&page=2&page_size=2").json()
        assert body["count"] == 3 and body["total_pages"] == 2 and len(body["results"]) == 1
        assert attendant_client.get(f"{self.URL}?q=").json()["count"] == 0

    @pytest.mark.parametrize("q", ["²", "#①", "³⁴", "１２"])
    def test_non_ascii_digits_are_not_an_order_number(self, attendant_client, client_person, q):
        # str.isdigit aceita sobrescritos e circulados, mas eles não são número de OS.
        _os("PENDENTE", renter=client_person)
        resp = attendant_client.get(self.URL, {"q": q})
        assert resp.status_code == 200
        assert resp.json()["count"] == 0


@pytest.mark.django_db
class TestV2PayloadAndHistory:
    def test_v2_has_attendance_date_and_creation(self, attendant_client, client_person):
        order = _os("PENDENTE", renter=client_person, order_date=ONTEM)
        rows = attendant_client.get("/api/v1/service-orders/v2/phase/PENDENTE/").json()["results"]
        row = next(r for r in rows if r["id"] == order.id)
        assert row["data_atendimento"] == ONTEM.isoformat()
        assert row["date_created"].startswith(str(order.date_created.year))

    def test_history_for_non_client_person(self, attendant_client, attendant_user):
        _os("PENDENTE", renter=attendant_user)
        resp = attendant_client.get(f"/api/v1/service-orders/renter/{attendant_user.id}/")
        assert resp.status_code == 200
        assert len(resp.json()) == 1
        assert attendant_client.get("/api/v1/service-orders/renter/999999/").status_code == 404

    def test_history_summary_and_pagination(self, attendant_client, client_person):
        for _ in range(3):
            _os("FINALIZADO", renter=client_person)
        plain = attendant_client.get(f"/api/v1/service-orders/renter/{client_person.id}/").json()
        assert isinstance(plain, list) and "itens" in plain[0]["ordem_servico"]

        summary = attendant_client.get(
            f"/api/v1/service-orders/renter/{client_person.id}/?summary=true"
        ).json()
        assert "ordem_servico" not in summary[0]
        assert summary[0]["phase"] == "FINALIZADO"

        page = attendant_client.get(
            f"/api/v1/service-orders/renter/{client_person.id}/?summary=true&page=2&page_size=2"
        ).json()
        assert page["count"] == 3 and page["total_pages"] == 2 and len(page["results"]) == 1


@pytest.mark.django_db
class TestAdminEditsClosedOrders:
    @pytest.mark.parametrize("phase", ["FINALIZADO", "RECUSADA", "CANCELADA"])
    def test_full_update_keeps_phase_and_ledger(self, admin_client, client_person, phase):
        ledger = [{"id": "s1", "amount": 100.0, "forma_pagamento": "pix", "tipo": "sinal",
                   "data": f"{ONTEM}T10:00:00-03:00"}]
        order = _os(phase, renter=client_person, payment_details=ledger,
                    advance_payment=Decimal("100"), service_type="Aluguel")
        resp = admin_client.put(
            f"/api/v1/service-orders/{order.id}/update/",
            {"ordem_servico": {"observacoes": "corrigido", "itens": [], "acessorios": []}},
            format="json",
        )
        assert resp.status_code == 200, resp.json()
        order.refresh_from_db()
        assert order.service_order_phase.name == phase
        assert order.observations == "corrigido"
        assert order.payment_details == ledger

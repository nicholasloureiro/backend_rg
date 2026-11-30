"""
Regras de atraso, recusa automática e erros de validação como 400.

Dado OS aguardando devolução ou retirada, com ou sem datas e evento
Quando a aba ATRASADO, as listagens e o dashboard são consultados
Então ATRASADO = aguardando devolução com devolucao_date vencida e não devolvida
     (o evento só conta quando não há devolucao_date), esta_atrasada nos payloads
     é calculada (não a flag gravada) e o dashboard conta pelas mesmas regras
"""
import importlib
from datetime import date, timedelta
from decimal import Decimal

import pytest
from django.apps import apps
from django.utils import timezone

from service_control.models import Event, ServiceOrder, ServiceOrderPhase
from service_control.phases import is_late

HOJE = date.today()
ONTEM = HOJE - timedelta(days=1)
AMANHA = HOJE + timedelta(days=1)
FASES = [
    "PENDENTE", "EM_PRODUCAO", "AGUARDANDO_RETIRADA", "AGUARDANDO_DEVOLUCAO",
    "ATRASADO", "RECUSADA", "FINALIZADO",
]

clear_flags = importlib.import_module("service_control.migrations.0038_clear_stale_late_flags")


@pytest.fixture
def fases(db):
    return {n: ServiceOrderPhase.objects.get_or_create(name=n)[0] for n in FASES}


@pytest.fixture
def nova_os(admin_user, client_person):
    def criar(fase, **kw):
        kw.setdefault("order_date", HOJE)
        kw.setdefault("service_type", "Aluguel")
        return ServiceOrder.objects.create(
            service_order_phase=fase, employee=admin_user, attendant=admin_user,
            renter=client_person, **kw
        )
    return criar


@pytest.fixture
def eventos(db):
    return {
        "passado": Event.objects.create(name="PASSADO", event_date=ONTEM),
        "futuro": Event.objects.create(name="FUTURO", event_date=AMANHA),
    }


def _ids(resp):
    return {o["id"] for o in resp.data["results"]}


@pytest.mark.django_db
class TestAbaAtrasado:
    URL = "/api/v1/service-orders/v2/phase/ATRASADO/?page_size=50"

    def test_membership(self, admin_client, fases, nova_os, eventos):
        dev = fases["AGUARDANDO_DEVOLUCAO"]
        vencida = nova_os(dev, devolucao_date=ONTEM)
        so_evento = nova_os(dev, event=eventos["passado"])
        # devolução marcada para amanhã: o evento de ontem não a torna atrasada
        no_prazo = nova_os(dev, devolucao_date=AMANHA, event=eventos["passado"])
        devolvida = nova_os(dev, devolucao_date=ONTEM, data_devolvido=timezone.now())
        retirada_vencida = nova_os(fases["AGUARDANDO_RETIRADA"], retirada_date=ONTEM)
        virtual = nova_os(dev, devolucao_date=ONTEM, is_virtual=True)

        resp = admin_client.get(self.URL)
        assert resp.status_code == 200, resp.data
        assert _ids(resp) == {vencida.id, so_evento.id}
        for fora in (no_prazo, devolvida, retirada_vencida, virtual):
            assert fora.id not in _ids(resp)

        counts = admin_client.get("/api/v1/service-orders/phase-counts/").data
        assert counts["ATRASADO"] == 2

    def test_rows_are_flagged_and_explained(self, admin_client, fases, nova_os, eventos):
        dev = fases["AGUARDANDO_DEVOLUCAO"]
        vencida = nova_os(dev, devolucao_date=ONTEM, event=eventos["futuro"])
        so_evento = nova_os(dev, event=eventos["passado"])
        rows = {o["id"]: o for o in admin_client.get(self.URL).data["results"]}
        assert rows[vencida.id]["esta_atrasada"] is True
        assert rows[vencida.id]["justificativa_atraso"] == "Cliente ainda não devolveu"
        assert rows[so_evento.id]["justificativa_atraso"] == (
            "Cliente ainda não devolveu (evento passou)"
        )

    def test_filter_date_uses_devolucao_date(self, admin_client, fases, nova_os):
        dev = fases["AGUARDANDO_DEVOLUCAO"]
        alvo = nova_os(dev, devolucao_date=ONTEM, retirada_date=ONTEM - timedelta(days=3))
        nova_os(dev, devolucao_date=ONTEM - timedelta(days=2))
        resp = admin_client.get(f"{self.URL}&filter_date={ONTEM}")
        assert _ids(resp) == {alvo.id}


@pytest.mark.django_db
class TestEstaAtrasadaCalculada:
    def test_v2_payload_ignores_the_stored_flag(self, admin_client, fases, nova_os):
        dev = fases["AGUARDANDO_DEVOLUCAO"]
        atrasada = nova_os(dev, devolucao_date=ONTEM, esta_atrasada=False)
        em_dia = nova_os(dev, devolucao_date=AMANHA, esta_atrasada=True)
        pendente = nova_os(fases["PENDENTE"], retirada_date=ONTEM, esta_atrasada=True)

        rows = {
            o["id"]: o["esta_atrasada"]
            for o in admin_client.get(
                "/api/v1/service-orders/v2/phase/AGUARDANDO_DEVOLUCAO/?page_size=50"
            ).data["results"]
        }
        assert rows == {atrasada.id: True, em_dia.id: False}
        pend = admin_client.get("/api/v1/service-orders/v2/phase/PENDENTE/").data["results"]
        assert [(o["id"], o["esta_atrasada"]) for o in pend] == [(pendente.id, False)]

    def test_pickup_is_late_by_date_or_past_event(self, admin_client, fases, nova_os, eventos):
        ret = fases["AGUARDANDO_RETIRADA"]
        por_data = nova_os(ret, retirada_date=ONTEM)
        por_evento = nova_os(ret, retirada_date=AMANHA, event=eventos["passado"])
        em_dia = nova_os(ret, retirada_date=AMANHA, event=eventos["futuro"])
        for url in (
            "/api/v1/service-orders/v2/phase/AGUARDANDO_RETIRADA/?page_size=50",
        ):
            rows = {o["id"]: o["esta_atrasada"] for o in admin_client.get(url).data["results"]}
            assert rows == {por_data.id: True, por_evento.id: True, em_dia.id: False}
        v1 = admin_client.get("/api/v1/service-orders/phase/AGUARDANDO_RETIRADA/").data
        assert {o["id"]: o["esta_atrasada"] for o in v1} == {
            por_data.id: True, por_evento.id: True, em_dia.id: False,
        }

    def test_is_late_helper(self, fases, nova_os, eventos):
        dev, ret = fases["AGUARDANDO_DEVOLUCAO"], fases["AGUARDANDO_RETIRADA"]
        assert is_late(nova_os(dev, devolucao_date=ONTEM), HOJE) is True
        assert is_late(nova_os(dev, devolucao_date=HOJE), HOJE) is False
        assert is_late(nova_os(dev, devolucao_date=AMANHA, event=eventos["passado"]), HOJE) is False
        assert is_late(nova_os(dev, event=eventos["passado"]), HOJE) is True
        assert is_late(nova_os(ret, retirada_date=ONTEM), HOJE) is True
        assert is_late(nova_os(fases["FINALIZADO"], devolucao_date=ONTEM), HOJE) is False


@pytest.mark.django_db
class TestDashboardEmAtraso:
    def test_counts_follow_the_late_rules(self, admin_client, fases, nova_os, eventos):
        nova_os(fases["AGUARDANDO_RETIRADA"], retirada_date=ONTEM, esta_atrasada=False)
        nova_os(fases["AGUARDANDO_DEVOLUCAO"], devolucao_date=ONTEM)
        nova_os(fases["AGUARDANDO_DEVOLUCAO"], event=eventos["passado"])
        nova_os(fases["AGUARDANDO_DEVOLUCAO"], devolucao_date=AMANHA, event=eventos["passado"])
        # RECUSADA não é atraso, mesmo com datas preenchidas
        nova_os(fases["RECUSADA"], prova_date=ONTEM, retirada_date=ONTEM, devolucao_date=ONTEM)
        # flag gravada velha fora de AGUARDANDO_RETIRADA não conta
        nova_os(fases["FINALIZADO"], retirada_date=ONTEM, devolucao_date=ONTEM, esta_atrasada=True)

        resp = admin_client.get("/api/v1/service-orders/dashboard/")
        assert resp.status_code == 200
        assert resp.json()["data"]["status"]["em_atraso"] == {
            "provas": 0, "retiradas": 1, "devolucoes": 2,
        }


@pytest.mark.django_db
class TestMarkRetrievedClearsFlag:
    def test_flag_is_cleared(self, admin_client, fases, nova_os):
        order = nova_os(
            fases["AGUARDANDO_RETIRADA"], retirada_date=ONTEM, esta_atrasada=True,
            total_value=Decimal("100"), advance_payment=Decimal("100"),
        )
        resp = admin_client.post(f"/api/v1/service-orders/{order.id}/mark-retrieved/", {})
        assert resp.status_code == 200, resp.content
        order.refresh_from_db()
        assert order.service_order_phase.name == "AGUARDANDO_DEVOLUCAO"
        assert order.esta_atrasada is False


@pytest.mark.django_db
class TestClearStaleLateFlagsMigration:
    def test_forward_and_reverse(self, fases, nova_os, eventos):
        aguardando = nova_os(fases["AGUARDANDO_RETIRADA"], retirada_date=ONTEM, esta_atrasada=True)
        retirada_tarde = nova_os(
            fases["AGUARDANDO_DEVOLUCAO"], retirada_date=ONTEM - timedelta(days=3),
            data_retirado=timezone.now(), esta_atrasada=True,
        )
        sem_fase = nova_os(None, esta_atrasada=True)
        retirada_no_prazo = nova_os(
            fases["FINALIZADO"], retirada_date=AMANHA, data_retirado=timezone.now(),
            esta_atrasada=False,
        )

        clear_flags.clear_flags(apps, None)
        flags = dict(ServiceOrder.objects.values_list("id", "esta_atrasada"))
        assert flags == {
            aguardando.id: True, retirada_tarde.id: False, sem_fase.id: False,
            retirada_no_prazo.id: False,
        }

        clear_flags.restore_flags(apps, None)
        flags = dict(ServiceOrder.objects.values_list("id", "esta_atrasada"))
        # A volta remarca quem foi retirado depois do prazo (era o que a flag mostrava).
        assert flags[retirada_tarde.id] is True
        assert flags[retirada_no_prazo.id] is False
        assert flags[aguardando.id] is True


@pytest.mark.django_db
class TestRecusaAutomatica:
    URL = "/api/v1/service-orders/v2/phase/RECUSADA/?ordering=-id"

    def test_paid_order_with_past_event_is_not_refused(self, admin_client, fases, nova_os, eventos):
        paga = nova_os(
            fases["PENDENTE"], event=eventos["passado"],
            total_value=Decimal("300"), advance_payment=Decimal("100"),
        )
        nao_paga = nova_os(
            fases["EM_PRODUCAO"], event=eventos["passado"],
            total_value=Decimal("300"), advance_payment=Decimal("0"),
        )
        admin_client.get(self.URL)
        paga.refresh_from_db()
        nao_paga.refresh_from_db()
        assert paga.service_order_phase.name == "PENDENTE"
        assert nao_paga.service_order_phase.name == "RECUSADA"


@pytest.mark.django_db
class TestErrosDeValidacaoSao400:
    def test_event_update(self, admin_client, eventos):
        resp = admin_client.put(
            f"/api/v1/events/{eventos['futuro'].id}/update/",
            {"event_date": "ontem"}, format="json",
        )
        assert resp.status_code == 400, resp.content
        assert resp.data["error"] == "Dados inválidos em event_date: Data inválida. Use AAAA-MM-DD."

    def test_event_update_name_too_long(self, admin_client, eventos):
        resp = admin_client.put(
            f"/api/v1/events/{eventos['futuro'].id}/update/",
            {"name": "x" * 256}, format="json",
        )
        assert resp.status_code == 400, resp.content
        assert resp.data["error"] == (
            "Dados inválidos em name: Certifique-se de que este campo não tenha mais de 255 caracteres."
        )

    @pytest.mark.parametrize("payload, message", [
        ({"service_order_id": "abc"},
         "Dados inválidos em service_order_id: Um número inteiro válido é exigido."),
        ({}, "Dados inválidos em service_order_id: Este campo é obrigatório."),
    ])
    def test_event_link(self, admin_client, eventos, payload, message):
        resp = admin_client.post(
            "/api/v1/events/link-service-order/",
            {"event_id": eventos["futuro"].id, **payload}, format="json",
        )
        assert resp.status_code == 400, resp.content
        assert resp.data["error"] == message

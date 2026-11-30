"""
Motivos de recusa e de cancelamento.

Dado os motivos com tipo (RECUSA / CANCELAMENTO), ativos ou não
Quando a tela lista, o administrador edita ou o relatório resume
Então cada lista mostra só o seu tipo, excluir só desativa (as OS antigas mantêm o
     motivo) e o resumo conta recusas por data_recusa e cancelamentos por data_cancelamento
"""
import importlib
from datetime import date, timedelta
from decimal import Decimal
from io import StringIO

import pytest
from django.apps import apps
from django.core.management import call_command

from service_control.models import RefusalReason, ServiceOrder, ServiceOrderPhase

seed = importlib.import_module(
    "service_control.migrations.0040_seed_cancelada_phase_and_reasons"
)


def _phase(name):
    phase, _ = ServiceOrderPhase.objects.get_or_create(name=name)
    return phase


@pytest.fixture
def reasons(db):
    return {
        "preco": RefusalReason.objects.create(name="PREÇO", kind="RECUSA", sort_order=1),
        "outros_r": RefusalReason.objects.create(name="OUTROS", kind="RECUSA", sort_order=9),
        "velho": RefusalReason.objects.create(
            name="ANTIGO", kind="RECUSA", is_active=False, sort_order=5
        ),
        "desist": RefusalReason.objects.create(
            name="DESISTÊNCIA", kind="CANCELAMENTO", sort_order=1
        ),
        "outros_c": RefusalReason.objects.create(
            name="OUTROS", kind="CANCELAMENTO", sort_order=9
        ),
    }


@pytest.mark.django_db
class TestReasonsList:
    def test_any_employee_lists_active_reasons(self, attendant_client, reasons):
        response = attendant_client.get("/api/v1/service-orders/reasons/")
        assert response.status_code == 200
        names = [(r["kind"], r["name"]) for r in response.json()]
        assert ("RECUSA", "ANTIGO") not in names
        assert ("RECUSA", "PREÇO") in names and ("CANCELAMENTO", "OUTROS") in names

    def test_filter_by_kind_and_include_inactive(self, attendant_client, reasons):
        body = attendant_client.get(
            "/api/v1/service-orders/reasons/?kind=RECUSA&include_inactive=true"
        ).json()
        assert [r["name"] for r in body] == ["PREÇO", "ANTIGO", "OUTROS"]
        assert {r["kind"] for r in body} == {"RECUSA"}
        assert body[1]["is_active"] is False

    def test_invalid_kind_is_400(self, attendant_client, reasons):
        response = attendant_client.get("/api/v1/service-orders/reasons/?kind=XPTO")
        assert response.status_code == 400

    def test_refusal_reasons_alias_returns_active_recusa_only(
        self, attendant_client, reasons
    ):
        body = attendant_client.get("/api/v1/service-orders/refusal-reasons/").json()
        assert [r["name"] for r in body] == ["PREÇO", "OUTROS"]
        assert {r["id"] for r in body} == {reasons["preco"].id, reasons["outros_r"].id}


@pytest.mark.django_db
class TestReasonsCrud:
    def test_admin_creates_reason(self, admin_client, reasons):
        response = admin_client.post(
            "/api/v1/service-orders/reasons/",
            {"name": "  ACHOU CARO  ", "kind": "RECUSA", "sort_order": 3},
            format="json",
        )
        assert response.status_code == 201, response.json()
        created = RefusalReason.objects.get(id=response.json()["id"])
        assert created.name == "ACHOU CARO"
        assert created.kind == "RECUSA" and created.sort_order == 3 and created.is_active

    def test_same_name_in_other_kind_is_allowed_duplicate_is_400(self, admin_client, reasons):
        dup = admin_client.post(
            "/api/v1/service-orders/reasons/",
            {"name": "preço", "kind": "RECUSA"},
            format="json",
        )
        assert dup.status_code == 400
        other_kind = admin_client.post(
            "/api/v1/service-orders/reasons/",
            {"name": "PREÇO", "kind": "CANCELAMENTO"},
            format="json",
        )
        assert other_kind.status_code == 201

    def test_create_validation(self, admin_client, reasons):
        assert admin_client.post(
            "/api/v1/service-orders/reasons/", {"name": "", "kind": "RECUSA"}, format="json"
        ).status_code == 400
        assert admin_client.post(
            "/api/v1/service-orders/reasons/", {"name": "X", "kind": "OUTRO"}, format="json"
        ).status_code == 400

    def test_attendant_cannot_write(self, attendant_client, reasons):
        assert attendant_client.post(
            "/api/v1/service-orders/reasons/", {"name": "X", "kind": "RECUSA"}, format="json"
        ).status_code == 403
        url = f"/api/v1/service-orders/reasons/{reasons['preco'].id}/"
        assert attendant_client.patch(url, {"name": "Y"}, format="json").status_code == 403
        assert attendant_client.delete(url).status_code == 403

    def test_patch_and_delete(self, admin_client, reasons):
        url = f"/api/v1/service-orders/reasons/{reasons['preco'].id}/"
        response = admin_client.patch(url, {"name": "PREÇO ALTO", "sort_order": 2}, format="json")
        assert response.status_code == 200, response.json()
        reasons["preco"].refresh_from_db()
        assert reasons["preco"].name == "PREÇO ALTO" and reasons["preco"].sort_order == 2

        assert admin_client.patch(url, {"kind": "CANCELAMENTO"}, format="json").status_code == 400

        response = admin_client.delete(url)
        assert response.status_code == 200
        reasons["preco"].refresh_from_db()
        assert reasons["preco"].is_active is False

        assert admin_client.patch(url, {"is_active": True}, format="json").status_code == 200
        reasons["preco"].refresh_from_db()
        assert reasons["preco"].is_active is True

    def test_patch_to_duplicate_name_is_400(self, admin_client, reasons):
        url = f"/api/v1/service-orders/reasons/{reasons['preco'].id}/"
        assert admin_client.patch(url, {"name": "outros"}, format="json").status_code == 400

    def test_unknown_reason_is_404(self, admin_client):
        assert admin_client.patch(
            "/api/v1/service-orders/reasons/999999/", {"name": "X"}, format="json"
        ).status_code == 404


@pytest.mark.django_db
class TestReasonsSummary:
    def test_summary_buckets(self, attendant_client, attendant_user, client_person, reasons):
        today = date.today()
        recusada = _phase("RECUSADA")
        cancelada = _phase("CANCELADA")

        def make(phase, **fields):
            return ServiceOrder.objects.create(
                renter=client_person,
                employee=attendant_user,
                order_date=today,
                service_order_phase=phase,
                total_value=fields.pop("total_value", Decimal("100")),
                **fields,
            )

        make(recusada, data_recusa=today, justification_reason=reasons["preco"])
        make(recusada, data_recusa=today, justification_reason=reasons["preco"])
        make(recusada, data_recusa=today, justification_refusal="Cliente não retirou o produto")
        make(recusada, data_recusa=today)
        make(recusada, data_recusa=today - timedelta(days=40), justification_reason=reasons["preco"])
        make(
            cancelada,
            data_cancelamento=today,
            justification_reason=reasons["desist"],
            total_value=Decimal("150"),
            total_value_original=Decimal("400"),
            payment_details=[
                {"id": "a", "amount": 200, "tipo": "sinal", "forma_pagamento": "pix"},
                {"id": "b", "amount": 50, "tipo": "estorno", "forma_pagamento": "pix",
                 "cancelamento": True},
            ],
        )
        make(
            cancelada,
            data_cancelamento=today,
            justification_reason=reasons["desist"],
            total_value=Decimal("100"),
        )

        start = (today - timedelta(days=5)).isoformat()
        response = attendant_client.get(
            f"/api/v1/service-orders/reasons/summary/?start_date={start}&end_date={today}"
        )
        assert response.status_code == 200
        body = response.json()
        recusas = {r["reason"]: r for r in body["recusas"]}
        assert recusas["PREÇO"]["count"] == 2
        assert recusas["PREÇO"]["reason_id"] == reasons["preco"].id
        assert recusas["NÃO RETIROU (AUTOMÁTICO)"]["count"] == 1
        assert recusas["NÃO RETIROU (AUTOMÁTICO)"]["reason_id"] is None
        assert recusas["SEM MOTIVO"]["count"] == 1
        assert body["recusas"][0]["reason"] == "PREÇO"

        assert body["cancelamentos"] == [
            {
                "reason_id": reasons["desist"].id,
                "reason": "DESISTÊNCIA",
                "count": 2,
                "valor_retido": 250.0,
                "valor_estornado": 50.0,
            }
        ]

    def test_invalid_date_is_400(self, attendant_client):
        response = attendant_client.get(
            "/api/v1/service-orders/reasons/summary/?start_date=ontem"
        )
        assert response.status_code == 400


@pytest.mark.django_db
class TestSeedMigration:
    def test_forward_and_reverse(self, attendant_user, client_person):
        old = {
            name: RefusalReason.objects.create(name=name)
            for name in ("CANCELAMENTO DO EVENTO", "DESISTÊNCIA", "MUDANÇA DE DATA DO EVENTO", "OUTROS")
        }
        _phase("RECUSADA")
        refused = ServiceOrder.objects.create(
            renter=client_person,
            order_date=date.today(),
            service_order_phase=_phase("RECUSADA"),
            justification_reason=old["DESISTÊNCIA"],
        )

        seed.seed(apps, None)

        assert ServiceOrderPhase.objects.filter(name="CANCELADA").count() == 1
        for reason in old.values():
            reason.refresh_from_db()
            assert reason.kind == "CANCELAMENTO"
        recusa = list(
            RefusalReason.objects.filter(kind="RECUSA").order_by("sort_order").values_list(
                "name", flat=True
            )
        )
        assert recusa == list(seed.RECUSA_REASONS)
        refused.refresh_from_db()
        assert refused.justification_reason_id == old["DESISTÊNCIA"].id

        # Rodar de novo não duplica nada.
        seed.seed(apps, None)
        assert RefusalReason.objects.count() == 4 + len(seed.RECUSA_REASONS)

        cancelled = ServiceOrder.objects.create(
            renter=client_person,
            order_date=date.today(),
            service_order_phase=ServiceOrderPhase.objects.get(name="CANCELADA"),
            data_cancelamento=date.today(),
            justification_reason=RefusalReason.objects.get(name="OUTROS", kind="RECUSA"),
        )

        seed.unseed(apps, None)

        assert not ServiceOrderPhase.objects.filter(name="CANCELADA").exists()
        cancelled.refresh_from_db()
        assert cancelled.service_order_phase.name == "RECUSADA"
        assert cancelled.data_recusa == date.today()
        # O OUTROS de recusa some; a OS passa para o OUTROS antigo (nome único de novo).
        assert cancelled.justification_reason_id == old["OUTROS"].id
        assert RefusalReason.objects.filter(name="OUTROS").count() == 1
        assert RefusalReason.objects.count() == 4


@pytest.mark.django_db
def test_list_recusadas_com_pagamento(attendant_user, client_person, reasons):
    recusada = _phase("RECUSADA")
    paid = ServiceOrder.objects.create(
        renter=client_person,
        order_date=date.today(),
        service_order_phase=recusada,
        data_recusa=date.today(),
        total_value=Decimal("400"),
        advance_payment=Decimal("200"),
        payment_details=[{"id": "x", "amount": 200, "tipo": "sinal", "forma_pagamento": "pix"}],
        justification_reason=reasons["preco"],
    )
    ServiceOrder.objects.create(
        renter=client_person,
        order_date=date.today(),
        service_order_phase=recusada,
        total_value=Decimal("400"),
        advance_payment=Decimal("0"),
    )
    refunded = ServiceOrder.objects.create(
        renter=client_person,
        order_date=date.today(),
        service_order_phase=recusada,
        total_value=Decimal("400"),
        advance_payment=Decimal("0"),
        payment_details=[
            {"id": "y", "amount": 100, "tipo": "sinal", "forma_pagamento": "pix"},
            {"id": "z", "amount": 100, "tipo": "estorno", "forma_pagamento": "pix"},
        ],
    )
    out = StringIO()
    call_command("list_recusadas_com_pagamento", stdout=out)
    text = out.getvalue()
    assert f"{paid.id};" in text
    assert "200.00" in text
    assert f"\n{refunded.id};" not in text
    assert "1 OS" in text

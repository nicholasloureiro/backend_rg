"""
BDD — regras do PUT service-orders/<id>/update/ (estrito e rascunho).

Parceria
    Given an OS
    When an administrator marks it as partnership
    Then a zero total is accepted and the administrator is recorded as authorizer
    And nobody else can mark it, and a zero total without partnership is refused

Sinal
    Given an OS with sinal entries in the ledger
    When the form resends the sinal
    Then ids and dates are preserved and advance_payment comes from the ledger

Campos que o formulário envia e o serializer descartava
    observacoes, event_id (null desvincula), parceria, id/data/parcelas do sinal
"""
import importlib
from datetime import date
from decimal import Decimal

import pytest
from django.apps import apps as django_apps
from django.contrib.auth.models import User

from accounts.models import Person, PersonType
from service_control.models import Event, ServiceOrder, ServiceOrderPhase


@pytest.fixture
def order(db, client_person, attendant_user):
    phase, _ = ServiceOrderPhase.objects.get_or_create(name="EM_PRODUCAO")
    ServiceOrderPhase.objects.get_or_create(name="PENDENTE")
    ServiceOrderPhase.objects.get_or_create(name="AGUARDANDO_RETIRADA")
    ServiceOrderPhase.objects.get_or_create(name="FINALIZADO")
    return ServiceOrder.objects.create(
        renter=client_person,
        employee=attendant_user,
        attendant=attendant_user,
        order_date=date(2026, 3, 10),
        service_order_phase=phase,
        total_value=Decimal("500.00"),
        advance_payment=Decimal("450.00"),
        service_type="Aluguel",
        payment_details=[
            {
                "id": "s1",
                "amount": 150.0,
                "forma_pagamento": "PIX",
                "tipo": "sinal",
                "data": "2026-03-10T14:30:00",
            },
            {
                "id": "r1",
                "amount": 300.0,
                "forma_pagamento": "credito",
                "tipo": "restante",
                "data": "2026-03-15T16:00:00",
            },
        ],
        payment_method="PIX, credito",
    )


@pytest.fixture
def other_admin(db):
    pt, _ = PersonType.objects.get_or_create(type="ADMINISTRADOR")
    user = User.objects.create_user(username="11144477735", password="x")
    return Person.objects.create(user=user, name="OUTRA ADMIN", cpf="11144477735", person_type=pt)


def _put(client, order, ordem_servico, draft=False):
    suffix = "?draft=true" if draft else ""
    return client.put(
        f"/api/v1/service-orders/{order.id}/update/{suffix}",
        {"ordem_servico": ordem_servico},
        format="json",
    )


def _detail(client, order):
    response = client.get(f"/api/v1/service-orders/{order.id}/")
    assert response.status_code == 200, response.content
    return response.data


def _sinal(pagamentos, total=None, sinal_total=0):
    pagamento = {"sinal": {"total": sinal_total, "pagamentos": pagamentos}}
    if total is not None:
        pagamento["total"] = total
    return {"pagamento": pagamento}


@pytest.mark.django_db
class TestObservacoesAndEvent:
    def test_observacoes_round_trip(self, admin_client, order):
        assert _put(admin_client, order, {"observacoes": "Barra italiana"}).status_code == 200
        order.refresh_from_db()
        assert order.observations == "Barra italiana"
        assert _detail(admin_client, order)["ordem_servico"]["observacoes"] == "Barra italiana"

    def test_observacoes_absent_or_null_keeps_and_blank_clears(self, admin_client, order):
        order.observations = "ANTIGA"
        order.save()
        _put(admin_client, order, {"ocasiao": "noivo"})
        _put(admin_client, order, {"observacoes": None})
        order.refresh_from_db()
        assert order.observations == "ANTIGA"
        _put(admin_client, order, {"observacoes": ""})
        order.refresh_from_db()
        assert order.observations == ""

    def test_event_id_links_and_null_unlinks(self, admin_client, order):
        event = Event.objects.create(name="CASAMENTO", event_date=date(2026, 5, 1))
        assert _put(admin_client, order, {"event_id": event.id}).status_code == 200
        order.refresh_from_db()
        assert order.event_id == event.id

        # chave ausente não mexe no vínculo
        _put(admin_client, order, {"ocasiao": "noivo"})
        order.refresh_from_db()
        assert order.event_id == event.id

        assert _put(admin_client, order, {"event_id": None}).status_code == 200
        order.refresh_from_db()
        assert order.event_id is None

    @pytest.mark.parametrize(
        "field, value",
        [
            ("event_id", ""),
            ("partnership_authorized_by_id", "x"),
            ("is_partnership", "talvez"),
        ],
    )
    def test_bad_types_get_portuguese_messages(self, admin_client, order, field, value):
        response = _put(admin_client, order, {field: value})
        assert response.status_code == 400
        text = str(response.data)
        for english in ("A valid integer", "Must be a valid boolean", "valid boolean"):
            assert english not in text, text

    def test_bad_payment_row_types_get_portuguese_messages(self, admin_client, order):
        response = _put(
            admin_client, order, _sinal([{"amount": 10, "forma_pagamento": "pix", "id": "x" * 65}])
        )
        assert response.status_code == 400
        assert "Ensure this field" not in str(response.data)

    def test_unknown_event_is_400(self, admin_client, order):
        response = _put(admin_client, order, {"event_id": 999999})
        assert response.status_code == 400
        assert "Evento" in response.data["error"]

    @pytest.mark.parametrize("modalidade", ["Venda", "Compra"])
    def test_sale_keeps_its_event(self, admin_client, order, modalidade):
        event = Event.objects.create(name="FORMATURA", event_date=date(2026, 5, 1))
        order.event = event
        order.save()
        assert _put(admin_client, order, {"modalidade": modalidade}).status_code == 200
        order.refresh_from_db()
        assert order.event_id == event.id
        assert order.purchase is True

    def test_draft_links_event_and_ignores_unknown(self, admin_client, order):
        event = Event.objects.create(name="CASAMENTO", event_date=date(2026, 5, 1))
        assert _put(admin_client, order, {"event_id": event.id}, draft=True).status_code == 200
        order.refresh_from_db()
        assert order.event_id == event.id
        assert _put(admin_client, order, {"event_id": 999999}, draft=True).status_code == 200
        order.refresh_from_db()
        assert order.event_id == event.id
        assert _put(admin_client, order, {"event_id": None}, draft=True).status_code == 200
        order.refresh_from_db()
        assert order.event_id is None


@pytest.mark.django_db
class TestPartnership:
    def test_admin_marks_partnership_with_zero_total(self, admin_client, admin_user, order):
        response = _put(
            admin_client,
            order,
            {"is_partnership": True, "partnership_type": "LINK", "pagamento": {"total": 0}},
        )
        assert response.status_code == 200, response.content
        order.refresh_from_db()
        assert order.is_partnership is True
        assert order.partnership_type == "LINK"
        assert order.total_value == Decimal("0")
        # quem marcou responde pela autorização quando ninguém é indicado
        assert order.partnership_authorized_by_id == admin_user.id

        ordem = _detail(admin_client, order)["ordem_servico"]
        assert ordem["is_partnership"] is True
        assert ordem["partnership_type"] == "LINK"
        assert ordem["partnership_authorized_by"] == {"id": admin_user.id, "name": "ADMIN TEST"}

    def test_type_defaults_to_parceria_and_accepts_lowercase(self, admin_client, order):
        _put(admin_client, order, {"is_partnership": True, "partnership_type": ""})
        order.refresh_from_db()
        assert order.partnership_type == "PARCERIA"
        _put(admin_client, order, {"is_partnership": True, "partnership_type": "link"})
        order.refresh_from_db()
        assert order.partnership_type == "LINK"

    def test_voucher_is_no_longer_a_partnership_type(self, admin_client, order):
        response = _put(
            admin_client, order, {"is_partnership": True, "partnership_type": "VOUCHER"}
        )
        assert response.status_code == 400
        order.refresh_from_db()
        assert order.is_partnership is False
        choices = [c[0] for c in ServiceOrder._meta.get_field("partnership_type").choices]
        assert choices == ["PARCERIA", "LINK"]

    def test_explicit_authorizer_must_be_an_administrator(
        self, admin_client, order, other_admin, attendant_user
    ):
        response = _put(
            admin_client,
            order,
            {"is_partnership": True, "partnership_authorized_by_id": other_admin.id},
        )
        assert response.status_code == 200, response.content
        order.refresh_from_db()
        assert order.partnership_authorized_by_id == other_admin.id

        response = _put(
            admin_client,
            order,
            {"is_partnership": True, "partnership_authorized_by_id": attendant_user.id},
        )
        assert response.status_code == 400
        assert "administrador" in response.data["error"].lower()
        order.refresh_from_db()
        assert order.partnership_authorized_by_id == other_admin.id

    def test_attendant_cannot_mark_partnership(self, attendant_client, order):
        response = _put(
            attendant_client,
            order,
            {"is_partnership": True, "partnership_type": "PARCERIA", "pagamento": {"total": 0}},
        )
        assert response.status_code == 403
        assert "administrador" in response.data["error"].lower()
        order.refresh_from_db()
        assert order.is_partnership is False
        assert order.total_value == Decimal("500.00")

    def test_zero_total_without_partnership_is_refused(self, admin_client, order):
        response = _put(admin_client, order, {"pagamento": {"total": 0}})
        assert response.status_code == 400
        assert "parceria" in response.data["error"].lower()
        order.refresh_from_db()
        assert order.total_value == Decimal("500.00")

    def test_negative_total_is_refused(self, admin_client, order):
        response = _put(
            admin_client, order, {"is_partnership": True, "pagamento": {"total": -1}}
        )
        assert response.status_code == 400

    def test_attendant_can_resave_an_authorized_partnership(
        self, attendant_client, admin_user, order
    ):
        order.is_partnership = True
        order.partnership_type = "LINK"
        order.partnership_authorized_by = admin_user
        order.total_value = Decimal("0")
        order.save()
        response = _put(
            attendant_client,
            order,
            {"is_partnership": True, "partnership_type": "LINK", "pagamento": {"total": 0}},
        )
        assert response.status_code == 200, response.content
        order.refresh_from_db()
        assert order.is_partnership is True
        assert order.partnership_authorized_by_id == admin_user.id

    def test_attendant_cannot_change_an_authorized_partnership(
        self, attendant_client, admin_user, order
    ):
        """O formulário de quem não é admin reenvia false/"" sem intenção: fica como está."""
        order.is_partnership = True
        order.partnership_type = "LINK"
        order.partnership_authorized_by = admin_user
        order.save()
        response = _put(
            attendant_client, order, {"is_partnership": False, "partnership_type": ""}
        )
        assert response.status_code == 200, response.content
        order.refresh_from_db()
        assert order.is_partnership is True
        assert order.partnership_type == "LINK"
        assert order.partnership_authorized_by_id == admin_user.id

    def test_admin_removes_partnership(self, admin_client, admin_user, order):
        order.is_partnership = True
        order.partnership_type = "LINK"
        order.partnership_authorized_by = admin_user
        order.save()
        response = _put(admin_client, order, {"is_partnership": False})
        assert response.status_code == 200, response.content
        order.refresh_from_db()
        assert order.is_partnership is False
        assert order.partnership_type is None
        assert order.partnership_authorized_by_id is None

    def test_removing_partnership_with_zero_total_is_refused(
        self, admin_client, admin_user, order
    ):
        order.is_partnership = True
        order.partnership_authorized_by = admin_user
        order.total_value = Decimal("0")
        order.save()
        response = _put(
            admin_client, order, {"is_partnership": False, "pagamento": {"total": 0}}
        )
        assert response.status_code == 400
        order.refresh_from_db()
        assert order.is_partnership is True

    def test_draft_by_attendant_warns_and_does_not_mark(self, attendant_client, order):
        response = _put(
            attendant_client,
            order,
            {"is_partnership": True, "partnership_type": "LINK"},
            draft=True,
        )
        assert response.status_code == 200, response.content
        assert [w["code"] for w in response.data["warnings"]] == ["parceria_requer_admin"]
        order.refresh_from_db()
        assert order.is_partnership is False
        assert order.partnership_type is None

    def test_draft_by_admin_marks(self, admin_client, admin_user, order):
        response = _put(
            admin_client,
            order,
            {"is_partnership": True, "partnership_type": "LINK", "pagamento": {"total": 0}},
            draft=True,
        )
        assert response.status_code == 200, response.content
        assert response.data["warnings"] == []
        order.refresh_from_db()
        assert order.is_partnership is True
        assert order.partnership_type == "LINK"
        assert order.partnership_authorized_by_id == admin_user.id

    @pytest.mark.parametrize("raw", ["false", "0", ""])
    def test_draft_by_admin_reads_text_false_as_false(self, admin_client, order, raw):
        response = _put(admin_client, order, {"is_partnership": raw}, draft=True)
        assert response.status_code == 200, response.content
        order.refresh_from_db()
        assert order.is_partnership is False

    def test_draft_by_admin_reads_text_true_as_true(self, admin_client, order):
        _put(admin_client, order, {"is_partnership": "true"}, draft=True)
        order.refresh_from_db()
        assert order.is_partnership is True

    def test_draft_with_legacy_type_warns(self, admin_client, order):
        response = _put(
            admin_client,
            order,
            {"is_partnership": True, "partnership_type": "VOUCHER"},
            draft=True,
        )
        assert response.status_code == 200, response.content
        assert [w["code"] for w in response.data["warnings"]] == ["parceria_tipo_invalido"]
        order.refresh_from_db()
        assert order.is_partnership is False


@pytest.mark.django_db
class TestPartnershipVoucherMigration:
    """A migração de dados roda sobre o app registry real (migrações desligadas no teste)."""

    @pytest.fixture
    def migration(self):
        name = next(
            m
            for m in sorted(
                p.stem
                for p in __import__("pathlib").Path("service_control/migrations").glob("*.py")
            )
            if m.endswith("partnership_voucher_to_parceria")
        )
        return importlib.import_module(f"service_control.migrations.{name}")

    def test_forward_then_reverse(self, migration, order):
        voucher = ServiceOrder.objects.create(
            order_date=date(2026, 1, 1), is_partnership=True, partnership_type="VOUCHER",
            observations="Cliente da rádio",
        )
        voucher_sem_obs = ServiceOrder.objects.create(
            order_date=date(2026, 1, 1), is_partnership=True, partnership_type="VOUCHER",
        )
        link = ServiceOrder.objects.create(
            order_date=date(2026, 1, 1), is_partnership=True, partnership_type="LINK",
            observations="Link",
        )
        parceria = ServiceOrder.objects.create(
            order_date=date(2026, 1, 1), is_partnership=True, partnership_type="PARCERIA",
        )

        migration.voucher_to_parceria(django_apps, None)
        for o in (voucher, voucher_sem_obs, link, parceria):
            o.refresh_from_db()
        assert voucher.partnership_type == "PARCERIA"
        assert voucher.observations.startswith("Cliente da rádio")
        assert migration.MARKER in voucher.observations
        assert voucher_sem_obs.partnership_type == "PARCERIA"
        assert voucher_sem_obs.observations == migration.MARKER
        assert (link.partnership_type, link.observations) == ("LINK", "Link")
        assert (parceria.partnership_type, parceria.observations) == ("PARCERIA", None)

        # rodar de novo não duplica o marcador
        migration.voucher_to_parceria(django_apps, None)
        voucher.refresh_from_db()
        assert voucher.observations.count(migration.MARKER) == 1

        migration.parceria_back_to_voucher(django_apps, None)
        for o in (voucher, voucher_sem_obs, link, parceria):
            o.refresh_from_db()
        assert (voucher.partnership_type, voucher.observations) == ("VOUCHER", "Cliente da rádio")
        # A ida grava o mesmo marcador para NULL e para vazio; a volta devolve vazio
        # (o que o formulário grava), então NULL também volta como "".
        assert (voucher_sem_obs.partnership_type, voucher_sem_obs.observations) == ("VOUCHER", "")
        assert link.partnership_type == "LINK"
        # PARCERIA de origem não vira VOUCHER na volta
        assert parceria.partnership_type == "PARCERIA"


@pytest.mark.django_db
class TestSinalReconciliation:
    def test_resending_the_same_sinal_keeps_id_and_date(self, admin_client, order):
        response = _put(
            admin_client,
            order,
            _sinal([{"amount": 150.0, "forma_pagamento": "pix"}], total=500, sinal_total=150),
        )
        assert response.status_code == 200, response.content
        order.refresh_from_db()
        assert [(e["id"], e["data"]) for e in order.payment_details] == [
            ("s1", "2026-03-10T14:30:00"),
            ("r1", "2026-03-15T16:00:00"),
        ]
        # sinal.total (150) não rebaixa o valor pago: o livro tem 450
        assert order.advance_payment == Decimal("450.00")
        assert order.remaining_payment == Decimal("50.00")

    def test_editing_by_id_updates_amount_and_recomputes_from_ledger(self, admin_client, order):
        response = _put(
            admin_client,
            order,
            _sinal(
                [{"id": "s1", "amount": 200.0, "forma_pagamento": "debito", "data": "2026-04-01"}],
                sinal_total=9999,
            ),
        )
        assert response.status_code == 200, response.content
        order.refresh_from_db()
        sinal = order.payment_details[0]
        assert sinal == {
            "id": "s1",
            "amount": 200.0,
            "forma_pagamento": "debito",
            "tipo": "sinal",
            "data": "2026-03-10T14:30:00",
        }
        assert order.advance_payment == Decimal("500.00")
        assert order.payment_method == "debito, credito"

    def test_new_entry_with_date_and_parcelas(self, admin_client, order):
        response = _put(
            admin_client,
            order,
            _sinal(
                [
                    {"id": "s1", "amount": 150.0, "forma_pagamento": "pix", "parcelas": 3},
                    {
                        "amount": 40.0,
                        "forma_pagamento": "Crédito",
                        "parcelas": 2,
                        "data": "2026-03-12",
                    },
                    {
                        "amount": 10.0,
                        "forma_pagamento": "dinheiro",
                        "data": "2026-03-13T10:15:00-03:00",
                    },
                ]
            ),
        )
        assert response.status_code == 200, response.content
        order.refresh_from_db()
        details = order.payment_details
        assert [e.get("id") for e in details[:2]] == ["s1", "r1"]
        # parcelas só existe para crédito
        assert "parcelas" not in details[0]
        credito, dinheiro = details[2], details[3]
        assert credito["forma_pagamento"] == "credito"
        assert credito["parcelas"] == 2
        assert credito["data"].startswith("2026-03-12")
        assert dinheiro["data"].startswith("2026-03-13T10:15:00")
        assert "parcelas" not in dinheiro
        assert order.advance_payment == Decimal("500.00")
        assert order.payment_method == "pix, credito, dinheiro"

    def test_removed_sinal_leaves_when_another_one_is_sent(self, admin_client, order):
        order.payment_details = order.payment_details + [
            {"id": "s2", "amount": 50.0, "forma_pagamento": "dinheiro", "tipo": "sinal", "data": "d"}
        ]
        order.save()
        _put(admin_client, order, _sinal([{"id": "s1", "amount": 150.0, "forma_pagamento": "pix"}]))
        order.refresh_from_db()
        assert [e["id"] for e in order.payment_details] == ["s1", "r1"]
        assert order.advance_payment == Decimal("450.00")

    @pytest.mark.parametrize("parcelas", [0, 25, -1, "abc"])
    def test_parcelas_out_of_range_is_400(self, admin_client, order, parcelas):
        response = _put(
            admin_client,
            order,
            _sinal([{"amount": 10.0, "forma_pagamento": "credito", "parcelas": parcelas}]),
        )
        assert response.status_code == 400

    def test_unreadable_date_is_400(self, admin_client, order):
        response = _put(
            admin_client,
            order,
            _sinal([{"amount": 10.0, "forma_pagamento": "pix", "data": "12/03/2026"}]),
        )
        assert response.status_code == 400
        order.refresh_from_db()
        assert len(order.payment_details) == 2

    def test_new_voucher_entry_is_400_and_nothing_changes(self, admin_client, order):
        response = _put(
            admin_client,
            order,
            _sinal([{"amount": 10.0, "forma_pagamento": "voucher"}], total=900),
        )
        assert response.status_code == 400
        assert "voucher" in response.data["error"].lower()
        order.refresh_from_db()
        assert len(order.payment_details) == 2
        assert order.total_value == Decimal("500.00")

    def test_legacy_order_without_ledger_honours_sinal_total(self, admin_client, order):
        order.payment_details = None
        order.advance_payment = Decimal("0")
        order.save()
        response = _put(admin_client, order, {"pagamento": {"total": 500, "sinal": {"total": 120}}})
        assert response.status_code == 200, response.content
        order.refresh_from_db()
        assert order.advance_payment == Decimal("120.00")
        assert order.remaining_payment == Decimal("380.00")

    def test_changing_only_the_total_recomputes_paid_from_ledger(self, admin_client, order):
        order.advance_payment = Decimal("150.00")  # defasado em relação ao livro
        order.save()
        _put(admin_client, order, {"pagamento": {"total": 600}})
        order.refresh_from_db()
        assert order.advance_payment == Decimal("450.00")
        assert order.remaining_payment == Decimal("150.00")

    def test_draft_does_not_recreate_entries(self, admin_client, order):
        for _ in range(2):
            response = _put(
                admin_client,
                order,
                _sinal([{"amount": 150.0, "forma_pagamento": "PIX"}], sinal_total=150),
                draft=True,
            )
            assert response.status_code == 200, response.content
        order.refresh_from_db()
        assert [(e["id"], e["data"]) for e in order.payment_details] == [
            ("s1", "2026-03-10T14:30:00"),
            ("r1", "2026-03-15T16:00:00"),
        ]
        assert order.advance_payment == Decimal("450.00")

    def test_draft_survives_garbage_payment_values(self, admin_client, order):
        response = _put(
            admin_client,
            order,
            {
                "pagamento": {
                    "total": "abc",
                    "sinal": {
                        "total": "x",
                        "pagamentos": [
                            {"amount": "abc", "forma_pagamento": "pix"},
                            {"amount": 5, "forma_pagamento": "voucher"},
                            "lixo",
                        ],
                    },
                }
            },
            draft=True,
        )
        assert response.status_code == 200, response.content
        assert [w["code"] for w in response.data["warnings"]] == ["pagamento_recusado"]
        order.refresh_from_db()
        assert len(order.payment_details) == 2
        assert order.total_value == Decimal("500.00")


@pytest.mark.django_db
class TestDetailPaymentBlock:
    def test_detail_exposes_ledger_totals_and_entries(self, admin_client, order):
        order.payment_details = order.payment_details + [
            {
                "id": "c1",
                "amount": 30.0,
                "forma_pagamento": "Crédito",
                "tipo": "sinal",
                "data": "2026-03-11T10:00:00",
                "parcelas": 3,
            },
            {
                "id": "e1",
                "amount": 20.0,
                "forma_pagamento": "pix",
                "tipo": "estorno",
                "data": "2026-03-16T10:00:00",
                "motivo": "Devolução parcial",
            },
        ]
        order.advance_payment = Decimal("460.00")
        order.save()
        pagamento = _detail(admin_client, order)["ordem_servico"]["pagamento"]
        assert pagamento["sinal_total"] == 180.0
        assert pagamento["pago_total"] == 460.0
        assert pagamento["payment_details"] == [
            {
                "id": "s1",
                "tipo": "sinal",
                "amount": 150.0,
                "forma_pagamento": "pix",
                "parcelas": None,
                "data": "2026-03-10T14:30:00",
            },
            {
                "id": "r1",
                "tipo": "restante",
                "amount": 300.0,
                "forma_pagamento": "credito",
                "parcelas": None,
                "data": "2026-03-15T16:00:00",
            },
            {
                "id": "c1",
                "tipo": "sinal",
                "amount": 30.0,
                "forma_pagamento": "credito",
                "parcelas": 3,
                "data": "2026-03-11T10:00:00",
            },
            {
                "id": "e1",
                "tipo": "estorno",
                "amount": 20.0,
                "forma_pagamento": "pix",
                "parcelas": None,
                "data": "2026-03-16T10:00:00",
                "motivo": "Devolução parcial",
            },
        ]

    def test_detail_of_legacy_order_without_ledger(self, admin_client, order):
        order.payment_details = None
        order.advance_payment = Decimal("120.00")
        order.observations = None
        order.save()
        ordem = _detail(admin_client, order)["ordem_servico"]
        assert ordem["pagamento"]["sinal_total"] == 120.0
        assert ordem["pagamento"]["pago_total"] == 120.0
        assert ordem["pagamento"]["payment_details"] == []
        assert ordem["observacoes"] == ""
        assert ordem["partnership_authorized_by"] is None

"""
Forma de pagamento canônica, parcelas e data de São Paulo em todo caminho que grava.

Dado que o atendente digita a forma do jeito que quiser ("PIX", "Pix", "Cartão de Crédito")
Quando o pagamento é lançado por adicionar pagamento, retirada, estorno, lançamento
     avulso ou edição do lançamento
Então o livro guarda a chave canônica (pix, credito...), o payment_method da OS é a
     lista canônica sem repetição ("pix", nunca "PIX, pix"), parcelas só ficam no
     crédito e a data fica no relógio de São Paulo (23:30 não vira o dia seguinte)
"""
from datetime import date, datetime
from decimal import Decimal
from unittest import mock
from zoneinfo import ZoneInfo

import pytest

from service_control.models import ServiceOrder, ServiceOrderPhase

LATE_NIGHT_UTC = datetime(2026, 3, 11, 2, 30, tzinfo=ZoneInfo("UTC"))  # 23:30 do dia 10 em SP
SINAL_ID = "22222222-2222-2222-2222-222222222222"


@pytest.fixture
def os_pix(db, client_person, attendant_user):
    phase, _ = ServiceOrderPhase.objects.get_or_create(name="AGUARDANDO_RETIRADA")
    return ServiceOrder.objects.create(
        renter=client_person,
        employee=attendant_user,
        attendant=attendant_user,
        order_date=date(2026, 4, 13),
        service_order_phase=phase,
        total_value=Decimal("300.00"),
        advance_payment=Decimal("100.00"),
        service_type="Aluguel",
        payment_details=[
            {
                "id": SINAL_ID,
                "amount": 100.0,
                "forma_pagamento": "PIX",
                "tipo": "sinal",
                "data": "2026-04-13T14:00:00-03:00",
            }
        ],
        payment_method="PIX",
    )


def _url(order, action):
    return f"/api/v1/service-orders/{order.id}/{action}/"


@pytest.mark.django_db
class TestAddPayment:
    def test_methods_are_canonical_and_deduped(self, admin_client, os_pix):
        resp = admin_client.post(
            _url(os_pix, "add-payment"),
            {"payments": [
                {"amount": 50, "forma_pagamento": "Pix"},
                {"amount": 30, "forma_pagamento": "Cartão de Crédito", "parcelas": 3},
            ]},
            format="json",
        )
        assert resp.status_code == 200, resp.content
        os_pix.refresh_from_db()
        assert os_pix.payment_method == "pix, credito"
        novos = os_pix.payment_details[1:]
        assert [(e["forma_pagamento"], e.get("parcelas")) for e in novos] == [
            ("pix", None), ("credito", 3),
        ]
        assert os_pix.advance_payment == Decimal("180.00")

    def test_parcelas_are_dropped_outside_credito(self, admin_client, os_pix):
        resp = admin_client.post(
            _url(os_pix, "add-payment"),
            {"payments": [{"amount": 50, "forma_pagamento": "DÉBITO", "parcelas": 3}]},
            format="json",
        )
        assert resp.status_code == 200, resp.content
        os_pix.refresh_from_db()
        assert "parcelas" not in os_pix.payment_details[-1]
        assert os_pix.payment_details[-1]["forma_pagamento"] == "debito"

    @pytest.mark.parametrize("parcelas", [0, 25, "dez"])
    def test_invalid_parcelas_is_400_and_nothing_saved(self, admin_client, os_pix, parcelas):
        resp = admin_client.post(
            _url(os_pix, "add-payment"),
            {"payments": [{"amount": 50, "forma_pagamento": "credito", "parcelas": parcelas}]},
            format="json",
        )
        assert resp.status_code == 400
        assert "parcelas" in resp.data["error"].lower()
        os_pix.refresh_from_db()
        assert len(os_pix.payment_details) == 1

    @pytest.mark.parametrize("payments, message", [
        ([{"amount": "abc", "forma_pagamento": "pix"}],
         "Cada pagamento deve ter valor maior que zero."),
        (["pix"], "Cada pagamento deve ser um objeto com valor e forma de pagamento."),
        ("pix", "Lista de pagamentos é obrigatória."),
    ])
    def test_malformed_payload_is_400(self, admin_client, os_pix, payments, message):
        resp = admin_client.post(
            _url(os_pix, "add-payment"), {"payments": payments}, format="json"
        )
        assert resp.status_code == 400, resp.content
        assert resp.data["error"] == message
        os_pix.refresh_from_db()
        assert len(os_pix.payment_details) == 1

    def test_unreadable_date_is_400(self, admin_client, os_pix):
        resp = admin_client.post(
            _url(os_pix, "add-payment"),
            {"payments": [{"amount": 50, "forma_pagamento": "pix", "data": "ontem"}]},
            format="json",
        )
        assert resp.status_code == 400
        os_pix.refresh_from_db()
        assert len(os_pix.payment_details) == 1

    @pytest.mark.parametrize("tipo, stored", [
        (None, "parcial"),
        ("", "parcial"),
        ("sinal", "sinal"),
        ("RESTANTE", "restante"),
        ("parcial", "parcial"),
    ])
    def test_tipo_is_kept_and_defaults_to_parcial(self, admin_client, os_pix, tipo, stored):
        payment = {"amount": 50, "forma_pagamento": "pix"}
        if tipo is not None:
            payment["tipo"] = tipo
        resp = admin_client.post(
            _url(os_pix, "add-payment"), {"payments": [payment]}, format="json"
        )
        assert resp.status_code == 200, resp.content
        os_pix.refresh_from_db()
        assert os_pix.payment_details[-1]["tipo"] == stored

    @pytest.mark.parametrize("tipo", ["estorno", "indenizacao", "xyz", 3])
    def test_other_tipo_is_400_and_nothing_saved(self, admin_client, os_pix, tipo):
        resp = admin_client.post(
            _url(os_pix, "add-payment"),
            {"payments": [{"amount": 50, "forma_pagamento": "pix", "tipo": tipo}]},
            format="json",
        )
        assert resp.status_code == 400, resp.content
        assert resp.data["error"] == "Tipo do pagamento inválido. Use sinal, parcial ou restante."
        os_pix.refresh_from_db()
        assert len(os_pix.payment_details) == 1

    def test_payment_at_2330_stays_on_the_local_day(self, admin_client, os_pix):
        with mock.patch("django.utils.timezone.now", return_value=LATE_NIGHT_UTC):
            resp = admin_client.post(
                _url(os_pix, "add-payment"),
                {"payments": [{"amount": 50, "forma_pagamento": "pix"}]},
                format="json",
            )
        assert resp.status_code == 200, resp.content
        os_pix.refresh_from_db()
        assert os_pix.payment_details[-1]["data"] == "2026-03-10T23:30:00-03:00"

    def test_date_only_is_local_midnight(self, admin_client, os_pix):
        admin_client.post(
            _url(os_pix, "add-payment"),
            {"payments": [{"amount": 50, "forma_pagamento": "pix", "data": "2026-04-15"}]},
            format="json",
        )
        os_pix.refresh_from_db()
        assert os_pix.payment_details[-1]["data"] == "2026-04-15T00:00:00-03:00"


@pytest.mark.django_db
class TestMarkRetrieved:
    def test_remaining_payment_is_canonical_with_parcelas(self, admin_client, os_pix):
        resp = admin_client.post(
            _url(os_pix, "mark-retrieved"),
            {
                "receive_remaining_payment": True,
                "remaining_amount": "200.00",
                "payment_forms": [
                    {"amount": "120.00", "forma_pagamento": "PIX"},
                    {"amount": "80.00", "forma_pagamento": "Crédito", "parcelas": 2},
                ],
            },
            format="json",
        )
        assert resp.status_code == 200, resp.content
        os_pix.refresh_from_db()
        assert os_pix.payment_method == "pix, credito"
        restantes = [e for e in os_pix.payment_details if e["tipo"] == "restante"]
        assert [(e["forma_pagamento"], e.get("parcelas")) for e in restantes] == [
            ("pix", None), ("credito", 2),
        ]
        assert os_pix.advance_payment == Decimal("300.00")

    def test_same_method_twice_is_not_repeated(self, admin_client, os_pix):
        admin_client.post(
            _url(os_pix, "mark-retrieved"),
            {
                "receive_remaining_payment": True,
                "remaining_amount": "200.00",
                "payment_forms": [{"amount": "200.00", "forma_pagamento": "pix"}],
            },
            format="json",
        )
        os_pix.refresh_from_db()
        assert os_pix.payment_method == "pix"

    # LANGUAGE_CODE é en-us: sem tradução explícita o atendente lia o texto padrão do DRF em inglês.
    @pytest.mark.parametrize("overrides, message", [
        ({"payment_forms": [{"amount": "abc", "forma_pagamento": "pix"}]},
         "Dados inválidos em payment_forms[0].amount: Um número válido é necessário."),
        ({"payment_forms": [{"amount": "200.00", "forma_pagamento": "credito", "parcelas": 0}]},
         "Dados inválidos em payment_forms[0].parcelas: O valor mínimo é 1."),
        ({"payment_forms": [{"amount": "200.00", "forma_pagamento": "credito", "parcelas": 25}]},
         "Dados inválidos em payment_forms[0].parcelas: O valor máximo é 24."),
        ({"payment_forms": [{"amount": "200.00"}]},
         "Dados inválidos em payment_forms[0].forma_pagamento: Este campo é obrigatório."),
        ({"payment_forms": [{"amount": "200.00", "forma_pagamento": "x" * 51}]},
         "Dados inválidos em payment_forms[0].forma_pagamento: "
         "Certifique-se de que este campo não tenha mais de 50 caracteres."),
        ({"receive_remaining_payment": "talvez"},
         "Dados inválidos em receive_remaining_payment: Informe verdadeiro ou falso."),
    ])
    def test_invalid_payload_is_400_not_500(self, admin_client, os_pix, overrides, message):
        payload = {
            "receive_remaining_payment": True,
            "remaining_amount": "200.00",
            "payment_forms": [{"amount": "200.00", "forma_pagamento": "pix"}],
        }
        payload.update(overrides)
        resp = admin_client.post(_url(os_pix, "mark-retrieved"), payload, format="json")
        assert resp.status_code == 400, resp.content
        assert resp.data["error"] == message
        os_pix.refresh_from_db()
        assert os_pix.service_order_phase.name == "AGUARDANDO_RETIRADA"


@pytest.mark.django_db
class TestRefund:
    def test_refund_is_canonical(self, admin_client, os_pix):
        resp = admin_client.post(
            _url(os_pix, "refund"),
            {"amount": 40, "forma_pagamento": "Cartão de Crédito", "parcelas": 2},
            format="json",
        )
        assert resp.status_code == 200, resp.content
        os_pix.refresh_from_db()
        estorno = os_pix.payment_details[-1]
        assert (estorno["tipo"], estorno["forma_pagamento"], estorno["parcelas"]) == (
            "estorno", "credito", 2,
        )
        assert os_pix.payment_method == "pix, credito"

    @pytest.mark.parametrize("amount", ["abc", "NaN", 0])
    def test_unreadable_amount_is_400(self, admin_client, os_pix, amount):
        resp = admin_client.post(
            _url(os_pix, "refund"), {"amount": amount, "forma_pagamento": "pix"}, format="json"
        )
        assert resp.status_code == 400, resp.content
        assert resp.data["error"] == "Valor do estorno deve ser maior que zero."
        os_pix.refresh_from_db()
        assert len(os_pix.payment_details) == 1

    def test_invalid_parcelas_is_400(self, admin_client, os_pix):
        resp = admin_client.post(
            _url(os_pix, "refund"),
            {"amount": 40, "forma_pagamento": "credito", "parcelas": 99},
            format="json",
        )
        assert resp.status_code == 400
        os_pix.refresh_from_db()
        assert len(os_pix.payment_details) == 1


@pytest.mark.django_db
class TestVirtualCreate:
    URL = "/api/v1/service-orders/virtual/"

    def test_entries_and_methods_are_canonical(self, admin_client):
        resp = admin_client.post(
            self.URL,
            {
                "client_name": "AVULSO",
                "total_value": "300.00",
                "sinal": {"amount": "100.00", "forma_pagamento": "PIX"},
                "restante": {"amount": "150.00", "forma_pagamento": "pix"},
                "indenizacao": {"amount": "50.00", "forma_pagamento": "Crédito", "parcelas": 5},
            },
            format="json",
        )
        assert resp.status_code == 201, resp.content
        order = ServiceOrder.objects.get(id=resp.data["service_order_id"])
        assert order.payment_method == "pix, credito"
        assert [(e["forma_pagamento"], e.get("parcelas")) for e in order.payment_details] == [
            ("pix", None), ("pix", None), ("credito", 5),
        ]

    def test_entry_without_date_is_local_now(self, admin_client):
        with mock.patch("django.utils.timezone.now", return_value=LATE_NIGHT_UTC):
            resp = admin_client.post(
                self.URL,
                {"client_name": "AVULSO", "total_value": "10.00",
                 "sinal": {"amount": "10.00", "forma_pagamento": "pix"}},
                format="json",
            )
        order = ServiceOrder.objects.get(id=resp.data["service_order_id"])
        assert order.payment_details[0]["data"] == "2026-03-10T23:30:00-03:00"

    @pytest.mark.parametrize("payload, message", [
        ({"client_name": "AVULSO", "total_value": "abc"},
         "Dados inválidos em total_value: Um número válido é necessário."),
        ({"client_name": "AVULSO"},
         "Dados inválidos em total_value: Este campo é obrigatório."),
        ({"client_name": "AVULSO", "total_value": "10.00",
          "sinal": {"amount": "10.00", "forma_pagamento": "credito", "parcelas": 30}},
         "Dados inválidos em sinal.parcelas: O valor máximo é 24."),
        ({"client_name": "AVULSO", "total_value": "10.00",
          "sinal": {"amount": "10.00", "forma_pagamento": "pix", "data": "ontem"}},
         "Dados inválidos em sinal.data: Data e hora inválidas. Use AAAA-MM-DDTHH:MM."),
    ])
    def test_invalid_payload_is_400_not_500(self, admin_client, payload, message):
        resp = admin_client.post(self.URL, payload, format="json")
        assert resp.status_code == 400, resp.content
        assert resp.data["error"] == message
        assert not ServiceOrder.objects.filter(is_virtual=True).exists()


@pytest.mark.django_db
class TestPatchPaymentEntry:
    def _patch(self, client, order, payload):
        return client.patch(
            f"/api/v1/service-orders/{order.id}/payments/{SINAL_ID}/", payload, format="json"
        )

    def _entry(self, order):
        order.refresh_from_db()
        return order.payment_details[0]

    def test_forma_and_parcelas(self, admin_client, os_pix):
        resp = self._patch(admin_client, os_pix, {"forma_pagamento": "CRÉDITO", "parcelas": 4})
        assert resp.status_code == 200, resp.content
        entry = self._entry(os_pix)
        assert (entry["forma_pagamento"], entry["parcelas"]) == ("credito", 4)
        assert os_pix.payment_method == "credito"

    def test_switching_away_from_credito_drops_parcelas(self, admin_client, os_pix):
        self._patch(admin_client, os_pix, {"forma_pagamento": "credito", "parcelas": 4})
        self._patch(admin_client, os_pix, {"forma_pagamento": "Pix"})
        entry = self._entry(os_pix)
        assert entry["forma_pagamento"] == "pix"
        assert "parcelas" not in entry

    def test_null_parcelas_clears_them(self, admin_client, os_pix):
        self._patch(admin_client, os_pix, {"forma_pagamento": "credito", "parcelas": 4})
        resp = self._patch(admin_client, os_pix, {"parcelas": None})
        assert resp.status_code == 200, resp.content
        assert "parcelas" not in self._entry(os_pix)

    def test_without_parcelas_keeps_them(self, admin_client, os_pix):
        self._patch(admin_client, os_pix, {"forma_pagamento": "credito", "parcelas": 4})
        self._patch(admin_client, os_pix, {"amount": 90})
        assert self._entry(os_pix)["parcelas"] == 4

    def test_without_data_keeps_the_stored_datetime(self, admin_client, os_pix):
        self._patch(admin_client, os_pix, {"amount": 120})
        assert self._entry(os_pix)["data"] == "2026-04-13T14:00:00-03:00"

    def test_same_day_keeps_the_stored_time(self, admin_client, os_pix):
        # O formulário de edição só tem campo de data: reenviar o mesmo dia não zera a hora.
        self._patch(admin_client, os_pix, {"amount": 120, "data": "2026-04-13"})
        assert self._entry(os_pix)["data"] == "2026-04-13T14:00:00-03:00"

    def test_new_day_is_local_midnight(self, admin_client, os_pix):
        self._patch(admin_client, os_pix, {"data": "2026-04-30"})
        assert self._entry(os_pix)["data"] == "2026-04-30T00:00:00-03:00"

    @pytest.mark.parametrize("payload", [{"parcelas": 0}, {"data": "ontem"}])
    def test_invalid_is_400(self, admin_client, os_pix, payload):
        resp = self._patch(admin_client, os_pix, payload)
        assert resp.status_code == 400
        assert self._entry(os_pix)["data"] == "2026-04-13T14:00:00-03:00"

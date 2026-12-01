"""Id inexistente é 404 e filtro ilegível é 400, nunca 500.

O get_object_or_404 ficava dentro de um try/except Exception que transformava
o Http404 em 500 ("No ServiceOrder matches the given query.").
"""
from datetime import date

import pytest

from service_control.models import ServiceOrderPhase

MISSING = 999999


@pytest.mark.django_db
class TestUnknownOrderIsNotFound:
    @pytest.mark.parametrize(
        "method,path,payload",
        [
            ("put", f"/api/v1/service-orders/{MISSING}/update/", {}),
            ("put", f"/api/v1/service-orders/{MISSING}/update/?draft=true", {}),
            ("post", f"/api/v1/service-orders/{MISSING}/refuse/", {"justification_reason_id": 1}),
            ("post", f"/api/v1/service-orders/{MISSING}/mark-retrieved/", {}),
            ("post", f"/api/v1/service-orders/{MISSING}/mark-paid/", {}),
            ("post", f"/api/v1/service-orders/{MISSING}/mark-ready/", {}),
            (
                "post",
                f"/api/v1/service-orders/{MISSING}/add-payment/",
                {"payments": [{"amount": 10, "forma_pagamento": "pix"}]},
            ),
            (
                "post",
                f"/api/v1/service-orders/{MISSING}/refund/",
                {"amount": 10, "forma_pagamento": "pix"},
            ),
            ("post", f"/api/v1/service-orders/{MISSING}/change-phase/", {"target_phase": "PENDENTE"}),
            ("post", f"/api/v1/service-orders/{MISSING}/return-to-pending/", {}),
            (
                "post",
                "/api/v1/events/link-service-order/",
                {"service_order_id": MISSING, "event_id": None},
            ),
            ("put", f"/api/v1/events/{MISSING}/update/", {"name": "X"}),
        ],
    )
    def test_returns_404(self, admin_client, method, path, payload):
        response = getattr(admin_client, method)(path, payload, format="json")
        assert response.status_code == 404, response.content

    def test_link_to_unknown_event_is_404(self, admin_client, client_person):
        from service_control.models import ServiceOrder

        phase, _ = ServiceOrderPhase.objects.get_or_create(name="PENDENTE")
        order = ServiceOrder.objects.create(
            renter=client_person, service_order_phase=phase, total_value=100,
            order_date=date(2026, 11, 30),
        )
        response = admin_client.post(
            "/api/v1/events/link-service-order/",
            {"service_order_id": order.id, "event_id": MISSING},
            format="json",
        )
        assert response.status_code == 404, response.content


@pytest.mark.django_db
class TestUnreadableFiltersAreBadRequest:
    def test_dashboard_non_numeric_atendente(self, admin_client):
        response = admin_client.get("/api/v1/service-orders/dashboard/?atendente_id=abc")
        assert response.status_code == 400, response.content
        assert response.json()["error"] == "atendente_id inválido. Use o id numérico do atendente."

    def test_v2_phase_unreadable_filter_date(self, admin_client):
        ServiceOrderPhase.objects.get_or_create(name="PENDENTE")
        response = admin_client.get(
            "/api/v1/service-orders/v2/phase/PENDENTE/?filter_date=amanha"
        )
        assert response.status_code == 400, response.content
        assert response.json()["error"] == "filter_date inválida. Use AAAA-MM-DD."

    def test_v2_phase_valid_filter_date_still_filters(self, admin_client):
        ServiceOrderPhase.objects.get_or_create(name="PENDENTE")
        response = admin_client.get(
            "/api/v1/service-orders/v2/phase/PENDENTE/?filter_date=2026-11-30"
        )
        assert response.status_code == 200, response.content

    def test_dashboard_atendente_out_of_range(self, admin_client):
        response = admin_client.get(
            "/api/v1/service-orders/dashboard/?atendente_id=9999999999999999999999"
        )
        assert response.status_code == 400, response.content

    @pytest.mark.parametrize("raw", ["abc", "2026-13-45"])
    def test_planilha_unreadable_dates(self, admin_client, raw):
        for key in ("start_date", "end_date"):
            response = admin_client.get(f"/api/v1/service-orders/planilha/?{key}={raw}")
            assert response.status_code == 400, response.content
            assert response.json()["error"] == f"{key} inválida. Use AAAA-MM-DD."

    @pytest.mark.parametrize("url", ["/api/v1/complaints/", "/api/v1/complaints/summary/"])
    def test_complaints_impossible_date(self, admin_client, url):
        response = admin_client.get(f"{url}?end_date=2026-13-45")
        assert response.status_code == 400, response.content
        assert response.json()["errors"] == {"end_date": "Data inválida. Use o formato AAAA-MM-DD."}

    @pytest.mark.parametrize("target", [None, 5])
    def test_change_phase_non_text_target(self, admin_client, client_person, target):
        from service_control.models import ServiceOrder

        phase, _ = ServiceOrderPhase.objects.get_or_create(name="PENDENTE")
        order = ServiceOrder.objects.create(
            renter=client_person, service_order_phase=phase, total_value=100,
            order_date=date(2026, 11, 30),
        )
        response = admin_client.post(
            f"/api/v1/service-orders/{order.id}/change-phase/",
            {"target_phase": target},
            format="json",
        )
        assert response.status_code == 400, response.content
        assert response.json()["error"] == "target_phase é obrigatório."

    def test_complaint_create_impossible_date(self, admin_client):
        response = admin_client.post(
            "/api/v1/complaints/",
            {"kind": "ERRO", "relato": "x", "date": "2026-02-30"},
            format="json",
        )
        assert response.status_code == 400, response.content
        assert response.json()["errors"]["date"] == "Data inválida. Use o formato AAAA-MM-DD."

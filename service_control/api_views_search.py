"""Buscas globais: OS em qualquer fase e eventos.

A busca das abas de /ordens só enxerga a fase da aba; a do formulário de OS lia a
lista inteira de eventos abertos e filtrava no navegador. Estas rotas buscam no
banco e devolvem só o que a tela precisa (sem itens).
"""

from django.db import models
from django.utils import timezone
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.utils import normalize_cpf

from .models import Event, ServiceOrder
from .phases import annotate_event_counts, event_finalized_q, event_status, is_late

DEFAULT_PAGE_SIZE = 20
MAX_PAGE_SIZE = 100
# Número de OS: até 9 dígitos cabe no inteiro do id; mais que isso só pode ser CPF.
MAX_ID_DIGITS = 9
# Menos de 4 dígitos casaria com quase todo CPF.
MIN_CPF_DIGITS = 4


def _positive_int(raw, default, maximum=None):
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return default
    if value <= 0:
        return default
    return min(value, maximum) if maximum else value


def _day(value):
    if value is None:
        return None
    return value.date() if hasattr(value, "date") else value


def _truthy(raw):
    return str(raw or "").strip().lower() in ("true", "1", "sim")


def _order_row(order, today):
    renter = order.renter
    event = order.event
    event_day = _day(event.event_date) if event else None
    return {
        "id": order.id,
        "phase": order.service_order_phase.name if order.service_order_phase else None,
        "is_late": is_late(order, today) if order.service_order_phase else False,
        "client": (
            {"id": renter.id, "name": renter.name, "cpf": renter.cpf}
            if renter
            else {"id": None, "name": order.client_name or "", "cpf": None}
        ),
        "order_date": order.order_date.isoformat() if order.order_date else None,
        "event_id": event.id if event else None,
        "event_name": event.name if event else None,
        "event_date": event_day.isoformat() if event_day else None,
        "total_value": float(order.total_value or 0),
        "remaining_payment": float(order.remaining_payment or 0),
        "employee_name": order.employee.name if order.employee else "",
    }


class ServiceOrderSearchAPIView(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(
        tags=["service-orders"],
        summary="Buscar OS em todas as fases",
        description=(
            "Busca por nome do cliente, CPF (com ou sem pontuação) ou número da OS, em "
            "qualquer fase (OS virtuais ficam fora). Número exato vem primeiro; depois a "
            "data do pedido mais recente. Resposta paginada {count, page, page_size, "
            "total_pages, results}, sem itens."
        ),
        parameters=[
            OpenApiParameter("q", OpenApiTypes.STR, OpenApiParameter.QUERY),
            OpenApiParameter("page", OpenApiTypes.INT, OpenApiParameter.QUERY),
            OpenApiParameter("page_size", OpenApiTypes.INT, OpenApiParameter.QUERY),
        ],
    )
    def get(self, request):
        q = (request.GET.get("q") or "").strip()
        page = _positive_int(request.GET.get("page"), 1)
        page_size = _positive_int(request.GET.get("page_size"), DEFAULT_PAGE_SIZE, MAX_PAGE_SIZE)
        empty = {"count": 0, "page": page, "page_size": page_size, "total_pages": 0,
                 "results": []}
        if not q:
            return Response(empty)

        condition = models.Q(renter__name__icontains=q) | models.Q(client_name__icontains=q)
        digits = normalize_cpf(q)
        exact_id = None
        if digits and len(digits) >= MIN_CPF_DIGITS:
            condition |= models.Q(renter__cpf__icontains=digits)
        # str.isdigit aceita "²" e "①", que int() recusa: número de OS é só ASCII.
        id_text = q.lstrip("#")
        if id_text.isascii() and id_text.isdigit() and len(id_text) <= MAX_ID_DIGITS:
            exact_id = int(id_text)
            condition |= models.Q(id=exact_id)

        orders = (
            ServiceOrder.objects.filter(is_virtual=False)
            .filter(condition)
            .select_related("renter", "employee", "service_order_phase", "event")
            .annotate(
                exact_match=models.Case(
                    models.When(id=exact_id or 0, then=models.Value(0)),
                    default=models.Value(1),
                    output_field=models.IntegerField(),
                )
            )
            .order_by("exact_match", models.F("order_date").desc(nulls_last=True), "-id")
        )
        count = orders.count()
        if count == 0:
            return Response(empty)
        start = (page - 1) * page_size
        today = timezone.localdate()
        return Response({
            "count": count,
            "page": page,
            "page_size": page_size,
            "total_pages": (count + page_size - 1) // page_size,
            "results": [_order_row(order, today) for order in orders[start:start + page_size]],
        })


class EventSearchAPIView(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(
        tags=["events"],
        summary="Buscar eventos",
        description=(
            "Busca por nome do evento. Ordem: próximos (hoje em diante, data crescente), "
            "depois passados (mais recente primeiro), depois sem data. Finalizados ficam "
            "fora, a não ser com include_finalized=true. Retorna [{id, name, event_date, "
            "status}]."
        ),
        parameters=[
            OpenApiParameter("q", OpenApiTypes.STR, OpenApiParameter.QUERY),
            OpenApiParameter("limit", OpenApiTypes.INT, OpenApiParameter.QUERY),
            OpenApiParameter("include_finalized", OpenApiTypes.BOOL, OpenApiParameter.QUERY),
        ],
    )
    def get(self, request):
        q = (request.GET.get("q") or "").strip()
        limit = _positive_int(request.GET.get("limit"), DEFAULT_PAGE_SIZE, MAX_PAGE_SIZE)
        today = timezone.localdate()

        events = annotate_event_counts(Event.objects.all())
        if q:
            events = events.filter(name__icontains=q)
        if not _truthy(request.GET.get("include_finalized")):
            events = events.exclude(event_finalized_q(today))

        # Três fatias ordenadas no banco, cada uma só até completar o limite.
        found = list(events.filter(event_date__gte=today).order_by("event_date", "id")[:limit])
        if len(found) < limit:
            found += list(
                events.filter(event_date__lt=today).order_by("-event_date", "id")[
                    : limit - len(found)
                ]
            )
        if len(found) < limit:
            found += list(events.filter(event_date__isnull=True).order_by("name", "id")[
                : limit - len(found)
            ])

        return Response([
            {
                "id": event.id,
                "name": event.name,
                "event_date": _day(event.event_date).isoformat() if event.event_date else None,
                "status": event_status(
                    event.event_date,
                    event.orders_total,
                    event.orders_finished,
                    event.orders_in_progress,
                    today,
                ),
            }
            for event in found
        ])

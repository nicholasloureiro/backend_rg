"""Motivos de recusa e de cancelamento: listagem, cadastro e resumo por período."""

from django.db import IntegrityError, transaction
from django.shortcuts import get_object_or_404
from django.utils.dateparse import parse_date
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from .metrics import reason_breakdown
from .models import RefusalReason
from .order_update import requester_is_admin

KINDS = {choice for choice, _ in RefusalReason.KIND_CHOICES}
ADMIN_ONLY = "Apenas administradores podem alterar motivos."
NAME_MAX = RefusalReason._meta.get_field("name").max_length
# PositiveIntegerField é integer de 32 bits no Postgres: acima disso é DataError (500).
SORT_ORDER_MAX = 2147483647


def reason_payload(reason):
    return {
        "id": reason.id,
        "name": reason.name,
        "kind": reason.kind,
        "is_active": reason.is_active,
        "sort_order": reason.sort_order,
    }


def _ordered(queryset):
    return queryset.order_by("sort_order", "name", "id")


def _forbidden():
    return Response({"error": ADMIN_ONLY}, status=status.HTTP_403_FORBIDDEN)


def _bad(message):
    return Response({"error": message}, status=status.HTTP_400_BAD_REQUEST)


def _clean_name(raw):
    """(nome, erro): nome sem espaços nas pontas, obrigatório e no tamanho da coluna."""
    name = (raw or "").strip() if isinstance(raw, str) else ""
    if not name:
        return None, "Nome do motivo é obrigatório."
    if len(name) > NAME_MAX:
        return None, f"Nome do motivo deve ter no máximo {NAME_MAX} caracteres."
    return name, None


def _clean_sort_order(raw):
    try:
        value = int(raw)
    except (TypeError, ValueError, OverflowError):
        return None, "Ordem deve ser um número inteiro."
    if value < 0 or isinstance(raw, bool):
        return None, "Ordem deve ser um número inteiro maior ou igual a zero."
    if value > SORT_ORDER_MAX:
        return None, f"Ordem deve ser no máximo {SORT_ORDER_MAX}."
    return value, None


def _duplicate(kind, name, exclude_id=None):
    # Sem diferenciar maiúsculas: "preço" e "PREÇO" seriam o mesmo motivo na tela.
    # Comparado em Python: o iexact do SQLite não iguala letras acentuadas (ç/Ç),
    # e cada lista tem poucas linhas.
    names = RefusalReason.objects.filter(kind=kind)
    if exclude_id is not None:
        names = names.exclude(id=exclude_id)
    wanted = name.casefold()
    return any(existing.casefold() == wanted for existing in names.values_list("name", flat=True))


@extend_schema(
    tags=["service-orders"],
    summary="Motivos de recusa/cancelamento",
    parameters=[
        OpenApiParameter("kind", OpenApiTypes.STR, OpenApiParameter.QUERY, required=False,
                         description="RECUSA ou CANCELAMENTO"),
        OpenApiParameter("include_inactive", OpenApiTypes.BOOL, OpenApiParameter.QUERY,
                         required=False),
    ],
    responses={200: OpenApiTypes.OBJECT},
)
class ReasonListCreateAPIView(APIView):
    """GET: qualquer funcionário. POST: só administrador."""

    permission_classes = [IsAuthenticated]

    def get(self, request):
        reasons = RefusalReason.objects.all()
        kind = (request.GET.get("kind") or "").strip().upper()
        if kind:
            if kind not in KINDS:
                return _bad("Tipo de motivo inválido. Use RECUSA ou CANCELAMENTO.")
            reasons = reasons.filter(kind=kind)
        if (request.GET.get("include_inactive") or "").lower() not in ("true", "1"):
            reasons = reasons.filter(is_active=True)
        return Response([reason_payload(reason) for reason in _ordered(reasons)])

    def post(self, request):
        if not requester_is_admin(request.user):
            return _forbidden()
        name, error = _clean_name(request.data.get("name"))
        if error:
            return _bad(error)
        kind = str(request.data.get("kind") or "").strip().upper()
        if kind not in KINDS:
            return _bad("Tipo de motivo inválido. Use RECUSA ou CANCELAMENTO.")
        sort_order = 0
        if request.data.get("sort_order") not in (None, ""):
            sort_order, error = _clean_sort_order(request.data.get("sort_order"))
            if error:
                return _bad(error)
        if _duplicate(kind, name):
            return _bad("Já existe um motivo com esse nome nessa lista.")
        try:
            with transaction.atomic():
                reason = RefusalReason.objects.create(
                    name=name, kind=kind, sort_order=sort_order, created_by=request.user
                )
        except IntegrityError:
            return _bad("Já existe um motivo com esse nome nessa lista.")
        return Response(reason_payload(reason), status=status.HTTP_201_CREATED)


@extend_schema(tags=["service-orders"], summary="Editar/desativar motivo",
               responses={200: OpenApiTypes.OBJECT})
class ReasonDetailAPIView(APIView):
    """PATCH nome/ordem/ativo; DELETE desativa (OS antigas mantêm o motivo)."""

    permission_classes = [IsAuthenticated]

    def patch(self, request, reason_id):
        if not requester_is_admin(request.user):
            return _forbidden()
        reason = get_object_or_404(RefusalReason, id=reason_id)
        data = request.data
        if "kind" in data and str(data.get("kind") or "").strip().upper() != reason.kind:
            # Trocar de lista mudaria o sentido das OS que já usam o motivo.
            return _bad("O tipo do motivo não pode ser alterado; crie um motivo novo.")
        if "name" in data:
            name, error = _clean_name(data.get("name"))
            if error:
                return _bad(error)
            if _duplicate(reason.kind, name, exclude_id=reason.id):
                return _bad("Já existe um motivo com esse nome nessa lista.")
            reason.name = name
        if "sort_order" in data:
            sort_order, error = _clean_sort_order(data.get("sort_order"))
            if error:
                return _bad(error)
            reason.sort_order = sort_order
        if "is_active" in data:
            if not isinstance(data.get("is_active"), bool):
                return _bad("is_active deve ser verdadeiro ou falso.")
            reason.is_active = data["is_active"]
        try:
            with transaction.atomic():
                reason.update(request.user)
        except IntegrityError:
            return _bad("Já existe um motivo com esse nome nessa lista.")
        return Response(reason_payload(reason))

    def delete(self, request, reason_id):
        if not requester_is_admin(request.user):
            return _forbidden()
        reason = get_object_or_404(RefusalReason, id=reason_id)
        reason.is_active = False
        reason.update(request.user)
        return Response({"success": True, "reason": reason_payload(reason)})


@extend_schema(
    tags=["service-orders"],
    summary="Resumo de motivos por período",
    description=(
        "Recusas (RECUSADA por data_recusa) e cancelamentos (CANCELADA por "
        "data_cancelamento) agrupados por motivo, com valor retido e estornado nos "
        "cancelamentos."
    ),
    parameters=[
        OpenApiParameter("start_date", OpenApiTypes.DATE, OpenApiParameter.QUERY, required=False),
        OpenApiParameter("end_date", OpenApiTypes.DATE, OpenApiParameter.QUERY, required=False),
    ],
    responses={200: OpenApiTypes.OBJECT},
)
class ReasonSummaryAPIView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        bounds = {}
        for key in ("start_date", "end_date"):
            raw = (request.GET.get(key) or "").strip()
            if not raw:
                bounds[key] = None
                continue
            try:
                bounds[key] = parse_date(raw)
            except ValueError:
                bounds[key] = None
            if bounds[key] is None:
                return _bad(f"{key} inválida. Use AAAA-MM-DD.")
        start, end = bounds["start_date"], bounds["end_date"]
        return Response(
            {
                "recusas": reason_breakdown(start, end, RefusalReason.KIND_RECUSA),
                "cancelamentos": reason_breakdown(start, end, RefusalReason.KIND_CANCELAMENTO),
            }
        )

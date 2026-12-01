"""Vouchers: planilha de créditos (admin) e vouchers do cliente para o caixa."""

from decimal import Decimal

from django.core.paginator import EmptyPage, Paginator
from django.db import models, transaction
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.utils.dateparse import parse_date
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.models import Person
from accounts.utils import normalize_cpf

from .models import ServiceOrder, Voucher, VoucherUsage
from .order_update import requester_is_admin
from .vouchers import (
    EXPIRED,
    MAX_VOUCHER_AMOUNT,
    VoucherError,
    clean_text,
    issue_voucher,
    parse_money,
    voucher_payload,
)

ADMIN_ONLY = "Apenas administradores podem gerenciar vouchers."
DEFAULT_PAGE_SIZE = 20
MAX_PAGE_SIZE = 200
# CANCELAMENTO só nasce do cancelamento da OS, com a regra do valor retido.
MANUAL_ORIGINS = (Voucher.ORIGIN_MANUAL, Voucher.ORIGIN_CREDITO_LOJA)
STATUS_FILTERS = {
    Voucher.STATUS_ATIVO,
    Voucher.STATUS_UTILIZADO,
    Voucher.STATUS_CANCELADO,
    EXPIRED,
}


def _bad(message):
    return Response({"error": message}, status=status.HTTP_400_BAD_REQUEST)


def _forbidden():
    return Response({"error": ADMIN_ONLY}, status=status.HTTP_403_FORBIDDEN)


def _positive_int(raw, default):
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return default
    return value if value > 0 else default


def _parse_expiry(raw):
    """(data | None, erro). Vazio/None limpa a validade (sem vencimento)."""
    if raw in (None, ""):
        return None, None
    try:
        parsed = parse_date(str(raw))
    except ValueError:
        parsed = None
    if parsed is None:
        return None, "Validade inválida. Use AAAA-MM-DD."
    return parsed, None


def _filter_status(vouchers, wanted, today):
    not_expired = models.Q(expires_at__isnull=True) | models.Q(expires_at__gte=today)
    if wanted == EXPIRED:
        return vouchers.filter(status=Voucher.STATUS_ATIVO, expires_at__lt=today)
    if wanted == Voucher.STATUS_ATIVO:
        return vouchers.filter(not_expired, status=Voucher.STATUS_ATIVO)
    return vouchers.filter(status=wanted)


def _totals(vouchers, today):
    """emitido: o crédito que existiu de fato; saldo: o que ainda pode ser usado hoje.

    Voucher cancelado conta em emitido só pelo que já tinha sido usado: esse uso
    segue em utilizado, e sem ele emitido − utilizado deixaria de bater.
    """
    issued = vouchers.exclude(status=Voucher.STATUS_CANCELADO).aggregate(
        total=models.Sum("amount")
    )["total"] or Decimal("0")
    issued += VoucherUsage.objects.filter(
        voucher__in=vouchers.filter(status=Voucher.STATUS_CANCELADO)
    ).aggregate(total=models.Sum("amount"))["total"] or Decimal("0")
    used = VoucherUsage.objects.filter(voucher__in=vouchers).aggregate(
        total=models.Sum("amount")
    )["total"]
    available = _filter_status(vouchers, Voucher.STATUS_ATIVO, today).aggregate(
        total=models.Sum("balance")
    )["total"]
    return {
        "emitido": float(issued or 0),
        "utilizado": float(used or 0),
        "saldo": float(available or 0),
    }


@extend_schema(
    tags=["vouchers"],
    summary="Planilha de vouchers / emitir voucher",
    description=(
        "GET (admin): lista paginada com totais (emitido, utilizado, saldo); status "
        "EXPIRADO é calculado (ATIVO vencido). POST (admin): {client_id | client_name, "
        "amount, notes?, expires_at? (padrão: hoje + 12 meses), origin? (MANUAL | "
        "CREDITO_LOJA), origin_order_id?}."
    ),
    parameters=[
        OpenApiParameter("client_id", OpenApiTypes.INT, OpenApiParameter.QUERY, required=False),
        OpenApiParameter("status", OpenApiTypes.STR, OpenApiParameter.QUERY, required=False,
                         description="ATIVO, UTILIZADO, CANCELADO ou EXPIRADO"),
        OpenApiParameter("search", OpenApiTypes.STR, OpenApiParameter.QUERY, required=False),
        OpenApiParameter("page", OpenApiTypes.INT, OpenApiParameter.QUERY, required=False),
        OpenApiParameter("page_size", OpenApiTypes.INT, OpenApiParameter.QUERY, required=False),
    ],
    request=OpenApiTypes.OBJECT,
    responses={200: OpenApiTypes.OBJECT, 201: OpenApiTypes.OBJECT},
)
class VoucherListCreateAPIView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        if not requester_is_admin(request.user):
            return _forbidden()
        today = timezone.localdate()
        vouchers = Voucher.objects.all()

        client_id = request.GET.get("client_id")
        if client_id:
            try:
                vouchers = vouchers.filter(client_id=int(client_id))
            except (TypeError, ValueError):
                return _bad("client_id inválido.")
        wanted_status = (request.GET.get("status") or "").strip().upper()
        if wanted_status:
            if wanted_status not in STATUS_FILTERS:
                return _bad("Status inválido. Use ATIVO, UTILIZADO, CANCELADO ou EXPIRADO.")
            vouchers = _filter_status(vouchers, wanted_status, today)
        search = (request.GET.get("search") or "").strip()
        if search:
            query = (
                models.Q(code__icontains=search)
                | models.Q(client_name__icontains=search)
                | models.Q(client__name__icontains=search)
            )
            digits = normalize_cpf(search)
            if digits:
                query |= models.Q(client__cpf__icontains=digits)
            vouchers = vouchers.filter(query)

        page = _positive_int(request.GET.get("page"), 1)
        page_size = min(_positive_int(request.GET.get("page_size"), DEFAULT_PAGE_SIZE), MAX_PAGE_SIZE)
        paginator = Paginator(
            vouchers.select_related("client")
            .prefetch_related("usages")
            .order_by("-date_created", "-id"),
            page_size,
        )
        try:
            page_obj = paginator.page(page)
        except EmptyPage:
            return Response({"error": "Página não encontrada"}, status=status.HTTP_404_NOT_FOUND)

        return Response(
            {
                "count": paginator.count,
                "page": page,
                "page_size": page_size,
                "total_pages": paginator.num_pages,
                "totals": _totals(vouchers, today),
                "results": [voucher_payload(v, today) for v in page_obj.object_list],
            }
        )

    def post(self, request):
        if not requester_is_admin(request.user):
            return _forbidden()
        data = request.data if isinstance(request.data, dict) else {}
        today = timezone.localdate()

        try:
            client_name = clean_text(data.get("client_name"))
            notes = clean_text(data.get("notes"))
        except ValueError:
            return _bad("Nome do cliente e observações devem ser texto.")

        client = None
        if data.get("client_id") not in (None, ""):
            try:
                client = Person.objects.filter(id=int(data["client_id"])).first()
            except (TypeError, ValueError):
                client = None
            if client is None:
                return _bad("Cliente não encontrado.")
            client_name = client.name
        if not client and not client_name:
            return _bad("Informe o cliente (client_id) ou o nome (client_name).")
        if len(client_name) > Voucher._meta.get_field("client_name").max_length:
            return _bad("Nome do cliente muito longo.")

        raw_amount = data.get("amount")
        amount = parse_money(raw_amount)
        if amount is None and raw_amount not in (None, ""):
            try:
                too_big = abs(float(str(raw_amount))) > MAX_VOUCHER_AMOUNT
            except (TypeError, ValueError):
                too_big = False
            if too_big:
                return _bad(f"Valor do voucher deve ser no máximo R$ {MAX_VOUCHER_AMOUNT}.")
        if amount is None or amount <= 0:
            return _bad("Valor do voucher deve ser maior que zero.")

        origin = str(data.get("origin") or Voucher.ORIGIN_MANUAL).strip().upper()
        if origin not in MANUAL_ORIGINS:
            return _bad("Origem inválida. Use MANUAL ou CREDITO_LOJA.")

        origin_order = None
        if data.get("origin_order_id") not in (None, ""):
            try:
                origin_order = ServiceOrder.objects.filter(id=int(data["origin_order_id"])).first()
            except (TypeError, ValueError):
                origin_order = None
            if origin_order is None:
                return _bad("OS de origem não encontrada.")

        expires_at, error = _parse_expiry(data.get("expires_at"))
        if error:
            return _bad(error)

        try:
            with transaction.atomic():
                voucher = issue_voucher(
                    amount=amount,
                    origin=origin,
                    today=today,
                    client=client,
                    client_name=client_name,
                    origin_order=origin_order,
                    notes=notes,
                    expires_at=expires_at,
                    user=request.user,
                )
        except VoucherError as error:
            return Response({"error": error.message}, status=error.status_code)
        return Response(voucher_payload(voucher, today), status=status.HTTP_201_CREATED)


@extend_schema(
    tags=["vouchers"],
    summary="Editar voucher (admin)",
    description="PATCH {notes?, expires_at?, status?: \"CANCELADO\"}. Cancelar zera o saldo.",
    request=OpenApiTypes.OBJECT,
    responses={200: OpenApiTypes.OBJECT},
)
class VoucherDetailAPIView(APIView):
    permission_classes = [IsAuthenticated]

    def patch(self, request, voucher_id):
        if not requester_is_admin(request.user):
            return _forbidden()
        data = request.data if isinstance(request.data, dict) else {}
        today = timezone.localdate()
        with transaction.atomic():
            voucher = get_object_or_404(Voucher.objects.select_for_update(), id=voucher_id)
            if voucher.status == Voucher.STATUS_CANCELADO:
                return _bad("Voucher cancelado não pode ser alterado.")
            if "status" in data:
                wanted = str(data.get("status") or "").strip().upper()
                if wanted != Voucher.STATUS_CANCELADO:
                    # UTILIZADO/ATIVO seguem o saldo; só o cancelamento é manual.
                    return _bad("Só é possível mudar o status para CANCELADO.")
            if "expires_at" in data:
                expires_at, error = _parse_expiry(data.get("expires_at"))
                if error:
                    return _bad(error)
                voucher.expires_at = expires_at
            if "notes" in data:
                try:
                    voucher.notes = clean_text(data.get("notes"))
                except ValueError:
                    return _bad("Observações devem ser texto.")
            if data.get("status"):
                voucher.status = Voucher.STATUS_CANCELADO
                voucher.balance = Decimal("0")
            voucher.update(request.user)
        return Response(voucher_payload(voucher, today))


@extend_schema(
    tags=["vouchers"],
    summary="Vouchers utilizáveis do cliente",
    description="Vouchers ATIVO, com saldo e não vencidos do cliente (diálogos de pagamento).",
    responses={200: OpenApiTypes.OBJECT},
)
class ClientVouchersAPIView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request, person_id):
        today = timezone.localdate()
        vouchers = (
            _filter_status(Voucher.objects.filter(client_id=person_id), Voucher.STATUS_ATIVO, today)
            .filter(balance__gt=0)
            .select_related("client")
            .order_by(models.F("expires_at").asc(nulls_last=True), "id")
        )
        return Response([voucher_payload(v, today, include_usages=False) for v in vouchers])

"""Endpoints de cancelamento de OS vendida (cancel/ e cancel-preview/)."""

from django.shortcuts import get_object_or_404
from django.utils import timezone
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from .cancellation import CancellationError, cancel_order, cancel_preview
from .models import ServiceOrder
from .vouchers import VoucherError, issue_cancellation_voucher


@extend_schema(
    tags=["service-orders"],
    summary="Cancelar OS vendida",
    description=(
        "Move a OS para CANCELADA. total_value passa a ser o valor retido "
        "(pago − estorno) e o valor da venda fica em total_value_original. Aceito em "
        "EM_PRODUCAO, AGUARDANDO_RETIRADA, AGUARDANDO_DEVOLUCAO e, com pagamento, "
        "PENDENTE/RECUSADA. Estorno > 0 exige ADMINISTRADOR. Corpo: {reason_id, "
        "justification?, estorno?: {amount, forma_pagamento, data?, motivo?}, "
        "generate_voucher? (padrão true), voucher_amount? (0..retido; ausente = "
        "sugestão da cláusula 3, a mesma da prévia, menos o estorno)}. Quem não é "
        "ADMINISTRADOR só pode omitir voucher_amount ou mandar exatamente a sugestão, "
        "e não pode mandar generate_voucher=false (403)."
    ),
    request=OpenApiTypes.OBJECT,
    responses={200: OpenApiTypes.OBJECT},
)
class ServiceOrderCancelAPIView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request, order_id):
        data = request.data if isinstance(request.data, dict) else {}
        try:
            result = cancel_order(
                order_id,
                data,
                request.user,
                today=timezone.localdate(),
                issue_voucher=issue_cancellation_voucher,
            )
        except (CancellationError, VoucherError) as error:
            return Response({"error": error.message}, status=error.status_code)
        return Response(result)


@extend_schema(
    tags=["service-orders"],
    summary="Prévia do cancelamento (cláusula 3)",
    description=(
        "Valor pago, dias até a retirada e a multa sugerida: 50% do total quando "
        "faltam menos de 30 dias para a retirada, limitada ao valor pago; o resto é "
        "o voucher sugerido, válido por 12 meses."
    ),
    responses={200: OpenApiTypes.OBJECT},
)
class ServiceOrderCancelPreviewAPIView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request, order_id):
        order = get_object_or_404(
            ServiceOrder.objects.select_related("service_order_phase"), id=order_id
        )
        try:
            preview = cancel_preview(order, timezone.localdate(), request.user)
        except CancellationError as error:
            return Response({"error": error.message}, status=error.status_code)
        return Response(preview, status=status.HTTP_200_OK)

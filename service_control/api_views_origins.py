"""GET service-orders/origins/: canais de origem para formulários e filtros."""

from drf_spectacular.utils import extend_schema
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from .origins import origins_payload


class ServiceOrderOriginsAPIView(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(
        tags=["service-orders"],
        summary="Canais de origem",
        description=(
            "Retorna {active: [{value, label}], legacy: [{value, label}]}. `active` é o que "
            "o cadastro oferece; `legacy` são valores antigos que ainda aparecem em OS."
        ),
    )
    def get(self, request):
        return Response(origins_payload())

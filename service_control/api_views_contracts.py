"""Modelos de contrato versionados.

Ler o contrato é de qualquer funcionário (a impressão da OS precisa dele);
listar versões e publicar uma nova é do ADMINISTRADOR.
"""

from django.db import transaction
from django.db.models import Max
from django.shortcuts import get_object_or_404
from drf_spectacular.utils import extend_schema
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from .api_views_complaints import forbidden, invalid, is_admin
from .models import ContractTemplate


def serialize_template(t):
    return {
        "id": t.id,
        "version": t.version,
        "title": t.title,
        "clauses": t.clauses,
        "declarations": t.declarations,
        "is_current": t.is_current,
        "multa_cancelamento_percentual": t.multa_cancelamento_percentual,
        "created_by": {"id": t.created_by_id, "name": t.created_by.name} if t.created_by else None,
        "date_created": t.date_created.isoformat() if t.date_created else None,
    }


def contract_payload(order):
    """Contrato impresso na OS: a versão dela, ou a vigente enquanto não tem uma."""
    template = order.contract_template or ContractTemplate.objects.filter(is_current=True).first()
    if template is None:
        return None
    return {
        "id": template.id,
        "version": template.version,
        "title": template.title,
        "clauses": template.clauses,
        "declarations": template.declarations,
        "multa_cancelamento_percentual": template.multa_cancelamento_percentual,
    }


PERCENT_ERROR = "A multa do cancelamento deve ser um número inteiro de 0 a 100."


def _fine_percent(data):
    """(percentual, erro) da multa da cláusula 3; ausente herda o da versão vigente.

    O editor de contrato não tem esse campo: publicar uma versão nova pelo editor
    não pode mudar a multa sem ninguém ter pedido.
    """
    raw = data.get("multa_cancelamento_percentual")
    if raw is None or raw == "":
        current = ContractTemplate.objects.filter(is_current=True).first()
        default = ContractTemplate._meta.get_field("multa_cancelamento_percentual").default
        return (current.multa_cancelamento_percentual if current else default), None
    if isinstance(raw, bool):
        return None, PERCENT_ERROR
    if isinstance(raw, str) and raw.strip().isdigit():
        raw = int(raw.strip())
    if not isinstance(raw, int) or not 0 <= raw <= 100:
        return None, PERCENT_ERROR
    return raw, None


def _non_empty_str(value):
    return isinstance(value, str) and bool(value.strip())


def validate_template(data):
    errors = {}

    title = data.get("title")
    if not _non_empty_str(title):
        errors["title"] = "O título é obrigatório."

    clauses = data.get("clauses")
    if not isinstance(clauses, list) or not clauses:
        errors["clauses"] = "Informe ao menos uma cláusula."
    else:
        for index, clause in enumerate(clauses, start=1):
            if not isinstance(clause, dict) or not _non_empty_str(clause.get("titulo")) or not _non_empty_str(
                clause.get("texto")
            ):
                errors["clauses"] = f"A cláusula {index} precisa de título e texto."
                break

    declarations = data.get("declarations", [])
    if not isinstance(declarations, list) or not all(_non_empty_str(d) for d in declarations):
        errors["declarations"] = "As declarações devem ser uma lista de textos não vazios."

    percent, percent_error = _fine_percent(data)
    if percent_error:
        errors["multa_cancelamento_percentual"] = percent_error

    if errors:
        return None, errors
    # Só titulo/texto entram: chaves extras não podem vazar para a impressão.
    return {
        "multa_cancelamento_percentual": percent,
        "title": title.strip(),
        "clauses": [{"titulo": c["titulo"].strip(), "texto": c["texto"].strip()} for c in clauses],
        "declarations": [d.strip() for d in declarations],
    }, {}


def _qs():
    return ContractTemplate.objects.select_related("created_by")


class ContractTemplateListCreateAPIView(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(tags=["contracts"], summary="Listar versões do contrato (administrador)")
    def get(self, request):
        if not is_admin(request):
            return forbidden("Apenas administradores podem listar as versões do contrato.")
        return Response([serialize_template(t) for t in _qs().order_by("-version")])

    @extend_schema(
        tags=["contracts"],
        summary="Publicar nova versão do contrato (administrador)",
        description="Cria a próxima versão com {title, clauses:[{titulo, texto}], declarations:[...]} "
        "e a torna vigente. Versões anteriores não são alteradas.",
    )
    def post(self, request):
        if not is_admin(request):
            return forbidden("Apenas administradores podem alterar o contrato.")
        fields, errors = validate_template(request.data)
        if errors:
            return invalid(errors)

        with transaction.atomic():
            # Trava as linhas existentes para que duas publicações simultâneas
            # não disputem o mesmo número de versão nem deixem duas vigentes.
            list(ContractTemplate.objects.select_for_update().values_list("id", flat=True))
            next_version = (ContractTemplate.objects.aggregate(m=Max("version"))["m"] or 0) + 1
            ContractTemplate.objects.filter(is_current=True).update(is_current=False)
            template = ContractTemplate.objects.create(
                version=next_version,
                is_current=True,
                created_by=getattr(request.user, "person", None),
                **fields,
            )

        return Response(serialize_template(_qs().get(pk=template.pk)), status=status.HTTP_201_CREATED)


class ContractTemplateCurrentAPIView(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(tags=["contracts"], summary="Contrato vigente")
    def get(self, request):
        template = _qs().filter(is_current=True).first()
        if template is None:
            return Response({"error": "Nenhum modelo de contrato vigente."}, status=status.HTTP_404_NOT_FOUND)
        return Response(serialize_template(template))


class ContractTemplateDetailAPIView(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(tags=["contracts"], summary="Versão específica do contrato")
    def get(self, request, template_id):
        return Response(serialize_template(get_object_or_404(_qs(), pk=template_id)))

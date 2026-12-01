"""Registro de erros e reclamações.

Qualquer funcionário registra e consulta; corrigir, excluir e ver o resumo é
do ADMINISTRADOR, porque o resumo é usado para avaliar a equipe.
"""

from django.core.paginator import EmptyPage, Paginator
from django.db.models import Count, Q
from django.db.models.functions import TruncMonth
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.utils.dateparse import parse_date
from drf_spectacular.utils import extend_schema
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.models import Person

from .models import Complaint, ServiceOrder

DEFAULT_PAGE_SIZE = 20
MAX_PAGE_SIZE = 200
KIND_LABELS = dict(Complaint.KIND_CHOICES)


def is_admin(request):
    person = getattr(request.user, "person", None)
    return bool(person and person.person_type and person.person_type.type == "ADMINISTRADOR")


def forbidden(message):
    return Response({"error": message}, status=status.HTTP_403_FORBIDDEN)


def invalid(errors):
    return Response({"error": "Dados inválidos.", "errors": errors}, status=status.HTTP_400_BAD_REQUEST)


def serialize_complaint(c):
    return {
        "id": c.id,
        "date": c.date.isoformat() if c.date else None,
        "kind": c.kind,
        "kind_label": KIND_LABELS.get(c.kind, c.kind),
        "employee_id": c.employee_id,
        "employee_name": c.employee.name if c.employee else None,
        "relato": c.relato,
        "solucao": c.solucao,
        "resolved": bool((c.solucao or "").strip()),
        "service_order_id": c.service_order_id,
        "client_id": c.client_id,
        "client_name": c.client.name if c.client else None,
        "date_created": c.date_created.isoformat() if c.date_created else None,
    }


def _parse_int(value, default):
    # int(True) == 1: booleano JSON viraria a pessoa de id 1.
    if isinstance(value, bool):
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def parse_period(params):
    """Lê start_date/end_date (YYYY-MM-DD); devolve (start, end, errors)."""
    errors = {}
    parsed = {}
    for key in ("start_date", "end_date"):
        raw = params.get(key)
        parsed[key] = None
        if raw:
            try:
                value = parse_date(raw) if isinstance(raw, str) else None
            except ValueError:
                # parse_date levanta (não devolve None) em data bem formada e impossível.
                value = None
            if value is None:
                errors[key] = "Data inválida. Use o formato AAAA-MM-DD."
            parsed[key] = value
    return parsed["start_date"], parsed["end_date"], errors


def _apply_period(qs, start, end):
    if start:
        qs = qs.filter(date__gte=start)
    if end:
        qs = qs.filter(date__lte=end)
    return qs


def validate_payload(data, partial):
    """Valida o corpo de criação/edição; devolve (campos para o model, erros)."""
    errors = {}
    fields = {}

    if "kind" in data or not partial:
        kind = data.get("kind")
        if kind not in KIND_LABELS:
            errors["kind"] = "Tipo inválido. Use ERRO ou RECLAMACAO."
        else:
            fields["kind"] = kind

    if "relato" in data or not partial:
        relato = data.get("relato")
        if not isinstance(relato, str) or not relato.strip():
            errors["relato"] = "O relato é obrigatório."
        else:
            fields["relato"] = relato.strip()

    if "solucao" in data:
        solucao = data.get("solucao")
        if solucao is not None and not isinstance(solucao, str):
            errors["solucao"] = "Solução deve ser um texto."
        else:
            fields["solucao"] = (solucao or "").strip()

    if data.get("date") not in (None, ""):
        raw = data.get("date")
        try:
            value = parse_date(raw) if isinstance(raw, str) else None
        except ValueError:
            value = None
        if value is None:
            errors["date"] = "Data inválida. Use o formato AAAA-MM-DD."
        else:
            fields["date"] = value

    lookups = (
        ("employee_id", "employee", Person, "Funcionário não encontrado."),
        ("client_id", "client", Person, "Cliente não encontrado."),
        ("service_order_id", "service_order", ServiceOrder, "Ordem de serviço não encontrada."),
    )
    for key, field, model, message in lookups:
        if key not in data:
            continue
        raw = data.get(key)
        if raw in (None, ""):
            fields[field] = None
            continue
        pk = _parse_int(raw, None)
        candidates = model.objects.all()
        if field == "employee":
            # Funcionário inativo continua valendo (o erro é de quando trabalhava);
            # cliente nunca é responsável.
            candidates = Person.objects.filter(person_type__isnull=False).exclude(
                person_type__type="CLIENTE"
            )
        obj = candidates.filter(pk=pk).first() if pk else None
        if obj is None:
            errors[key] = message
        else:
            fields[field] = obj

    return fields, errors


def _base_queryset():
    return Complaint.objects.select_related("employee", "client")


class ComplaintListCreateAPIView(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(
        tags=["complaints"],
        summary="Listar erros e reclamações",
        description=(
            "Filtros: start_date, end_date, employee_id, kind, search, page, page_size. "
            "Resposta paginada: count, page, page_size, total_pages, results."
        ),
    )
    def get(self, request):
        start, end, errors = parse_period(request.GET)
        if errors:
            return invalid(errors)

        qs = _apply_period(_base_queryset(), start, end)
        employee_id = _parse_int(request.GET.get("employee_id"), None)
        if employee_id:
            qs = qs.filter(employee_id=employee_id)
        kind = request.GET.get("kind")
        if kind:
            qs = qs.filter(kind=kind)
        search = (request.GET.get("search") or "").strip()
        if search:
            qs = qs.filter(
                Q(relato__icontains=search)
                | Q(solucao__icontains=search)
                | Q(client__name__icontains=search)
                | Q(employee__name__icontains=search)
            )

        page = max(_parse_int(request.GET.get("page"), 1), 1)
        page_size = _parse_int(request.GET.get("page_size"), DEFAULT_PAGE_SIZE)
        if page_size <= 0:
            page_size = DEFAULT_PAGE_SIZE
        page_size = min(page_size, MAX_PAGE_SIZE)

        paginator = Paginator(qs, page_size)
        try:
            page_obj = paginator.page(page)
            results = [serialize_complaint(c) for c in page_obj.object_list]
        except EmptyPage:
            results = []

        return Response(
            {
                "count": paginator.count,
                "page": page,
                "page_size": page_size,
                "total_pages": paginator.num_pages,
                "results": results,
            }
        )

    @extend_schema(tags=["complaints"], summary="Registrar erro ou reclamação")
    def post(self, request):
        fields, errors = validate_payload(request.data, partial=False)
        if errors:
            return invalid(errors)

        # Quem registra é o funcionário padrão; o cliente sai da OS quando não informado.
        if "employee" not in fields:
            fields["employee"] = getattr(request.user, "person", None)
        if fields.get("client") is None and fields.get("service_order") is not None:
            fields["client"] = fields["service_order"].renter
        fields.setdefault("date", timezone.localdate())

        complaint = Complaint.objects.create(created_by=request.user, **fields)
        complaint = _base_queryset().get(pk=complaint.pk)
        return Response(serialize_complaint(complaint), status=status.HTTP_201_CREATED)


class ComplaintDetailAPIView(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(tags=["complaints"], summary="Editar erro ou reclamação (administrador)")
    def patch(self, request, complaint_id):
        if not is_admin(request):
            return forbidden("Apenas administradores podem editar registros de erros e reclamações.")
        complaint = get_object_or_404(Complaint, pk=complaint_id)
        fields, errors = validate_payload(request.data, partial=True)
        if errors:
            return invalid(errors)
        for key, value in fields.items():
            setattr(complaint, key, value)
        complaint.updated_by = request.user
        complaint.date_updated = timezone.now()
        complaint.save()
        complaint = _base_queryset().get(pk=complaint.pk)
        return Response(serialize_complaint(complaint))

    @extend_schema(tags=["complaints"], summary="Excluir erro ou reclamação (administrador)")
    def delete(self, request, complaint_id):
        if not is_admin(request):
            return forbidden("Apenas administradores podem excluir registros de erros e reclamações.")
        complaint = get_object_or_404(Complaint, pk=complaint_id)
        complaint.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


class ComplaintSummaryAPIView(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(
        tags=["complaints"],
        summary="Resumo de erros e reclamações (administrador)",
        description="Totais por mês, funcionário e tipo no período (start_date, end_date).",
    )
    def get(self, request):
        if not is_admin(request):
            return forbidden("Apenas administradores podem ver o resumo de erros e reclamações.")
        start, end, errors = parse_period(request.GET)
        if errors:
            return invalid(errors)

        qs = _apply_period(Complaint.objects.all(), start, end)
        total = qs.count()

        by_month = [
            {"mes": row["mes"].strftime("%Y-%m"), "quantidade": row["quantidade"]}
            for row in qs.annotate(mes=TruncMonth("date"))
            .values("mes")
            .annotate(quantidade=Count("id"))
            .order_by("mes")
        ]
        by_employee = [
            {"employee_id": row["employee_id"], "nome": row["employee__name"], "quantidade": row["quantidade"]}
            for row in qs.values("employee_id", "employee__name")
            .annotate(quantidade=Count("id"))
            .order_by("-quantidade", "employee__name")
        ]
        by_kind = [
            {"kind": row["kind"], "label": KIND_LABELS.get(row["kind"], row["kind"]), "quantidade": row["quantidade"]}
            for row in qs.values("kind").annotate(quantidade=Count("id")).order_by("-quantidade", "kind")
        ]
        # Mesma regra do campo resolved das linhas: solução só com espaços não resolve.
        resolved = qs.exclude(solucao__regex=r"^\s*$").count()

        return Response(
            {
                "total": total,
                "by_month": by_month,
                "by_employee": by_employee,
                "by_kind": by_kind,
                "resolved": resolved,
                "unresolved": total - resolved,
            }
        )

"""
Views API para o app service_control
"""

import copy
import logging
from datetime import date, timedelta
from decimal import Decimal

from django.http import Http404
from django.utils.dateparse import parse_date

from accounts.client_identity import (
    add_missing_address,
    add_missing_contact,
    chose_existing,
    cpf_owner,
    cpf_taken_response,
    cpf_taken_warning,
    is_client,
)

from .api_views_contracts import contract_payload
from .client_link import link_order_to_existing
from .cancellation import (
    CANCELLED_MONEY_ERROR,
    CancellationError,
    cancelled_ledger_edit_error,
    is_cancelled,
    undo_cancellation,
)
from .order_items import first_overlong_entry, replace_order_items, serialize_order_items
from .order_update import (
    OrderUpdateError,
    apply_contract_template,
    apply_event,
    apply_partnership,
    apply_payment_draft,
    apply_payment_strict,
    assign_current_contract,
    check_total_allowed,
    requester_is_admin,
)
from .payments import (
    PaymentLedgerError,
    append_methods,
    build_payment_entry,
    entry_local_date_time,
    is_readable_payment_date,
    iter_transactions,
    ledger_for_new_entries,
    move_sinal_entries_to_date,
    net_paid,
    normalize_payment_method,
    normalize_payment_timestamp,
    parse_parcelas,
    parse_positive_amount,
    payment_details_payload,
    payment_method_label,
    payment_methods_string,
    recompute_advance_payment,
    sinal_total,
    to_amount,
)
from .phases import (
    AUTO_REFUSAL_JUSTIFICATION,
    CANCELLED,
    CLOSED_FOR_STAFF_PHASES,
    EVENT_CLOSED_PHASES,
    EVENT_FINISHED_PHASES,
    IN_PROGRESS_PHASES,
    ORDER_TAB_PHASES,
    SOLD_PHASES,
    annotate_event_counts,
    event_finalized_q,
    event_status,
    is_late,
    late_due,
    late_pickup_q,
    late_reason,
    late_return_q,
    orders_for_phase_tab,
)
from .metrics import (
    comparison,
    comparison_base,
    daily_series,
    is_non_cash,
    order_kpis,
    order_payment_methods,
    payment_method_options,
    payment_source_orders,
    reason_counts,
    series_window,
    split_received,
    ticket_medio,
)
from .origins import ACTIVE_ORIGIN_VALUES
from .vouchers import (
    VoucherError,
    cancellation_undo_block,
    redeem,
    restore_entry,
    voucher_payload,
)

logger = logging.getLogger(__name__)

from django.db import models, transaction
from django.db.models.functions import Coalesce
from django.shortcuts import get_object_or_404
from django.utils import timezone
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, extend_schema, OpenApiExample
from rest_framework import status
from rest_framework.generics import ListAPIView
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.models import City, Person, PersonsAdresses, PersonsContacts, PersonType
from accounts.utils import (
    is_placeholder_cpf,
    new_placeholder_cpf,
    normalize_cpf,
    validate_cpf,
)

from .models import (
    Event,
    EventParticipant,
    ServiceOrder,
    ServiceOrderItem,
    ServiceOrderPhase,
    Voucher,
    VoucherUsage,
)
from .serializers import (
    EventAddParticipantsSerializer,
    EventCreateSerializer,
    EventDetailSerializer,
    EventLinkServiceOrderSerializer,
    EventListWithStatusSerializer,
    EventSerializer,
    EventStatusSerializer,
    EventUpdateSerializer,
    FrontendServiceOrderUpdateSerializer,
    ServiceOrderClientSerializer,
    ServiceOrderDashboardResponseSerializer,
    ServiceOrderListByPhaseSerializer,
    ServiceOrderMarkPaidSerializer,
    ServiceOrderMarkRetrievedSerializer,
    ServiceOrderRefuseSerializer,
    ServiceOrderSerializer,
    ServiceOrderFinanceSummarySerializer,
    VirtualServiceOrderCreateSerializer,
)
from django.core.paginator import Paginator, EmptyPage


# Nomes antigos: seguem importáveis daqui para testes e chamadores existentes.
_build_payment_entry = build_payment_entry
_recompute_advance_payment = recompute_advance_payment
_orders_for_phase_tab = orders_for_phase_tab

MAX_PHASE_PAGE_SIZE = 200
PAYMENT_DATE_ERROR = "Data do pagamento inválida. Use AAAA-MM-DD ou data e hora ISO."
ADD_PAYMENT_TIPOS = ("sinal", "parcial", "restante")
ADD_PAYMENT_TIPO_ERROR = "Tipo do pagamento inválido. Use sinal, parcial ou restante."
MSG_CLOSED_ORDER_ADMIN_ONLY = (
    "OS finalizada, recusada ou cancelada: só um administrador pode alterar. Peça a um administrador para corrigir."
)


MSG_UNDO_CANCEL_ADMIN_ONLY = (
    "Apenas administradores podem desfazer um cancelamento: o voucher do cliente seria anulado."
)


def _request_is_admin(request):
    return requester_is_admin(request.user)


def _first_error(errors, path=""):
    """("campo.subcampo", mensagem) do primeiro erro de um serializer."""
    if isinstance(errors, dict):
        for key, value in errors.items():
            # ListField indexa os erros dos itens com int: mostra como payment_forms[0].
            if isinstance(key, int):
                child_path = f"{path}[{key}]"
            else:
                child_path = f"{path}.{key}" if path else str(key)
            found = _first_error(value, child_path)
            if found:
                return found
        return None
    if isinstance(errors, list):
        for index, value in enumerate(errors):
            if isinstance(value, (dict, list)):
                found = _first_error(value, f"{path}[{index}]")
            else:
                found = (path, str(value))
            if found:
                return found
    return None


def _invalid_payload(errors):
    """400 com os erros do serializer.

    is_valid(raise_exception=True) dentro de try/except Exception virava 500:
    o atendente via "erro interno" por um campo mal preenchido.
    """
    found = _first_error(errors)
    message = "Dados inválidos."
    if found:
        message = f"Dados inválidos em {found[0]}: {found[1]}" if found[0] else found[1]
    return Response(
        {"error": message, "details": errors}, status=status.HTTP_400_BAD_REQUEST
    )


def _draft_date(raw):
    """Data do rascunho: date ou None quando vazia ou ilegível."""
    if isinstance(raw, date):
        return raw
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        return parse_date(raw.strip())
    except ValueError:
        return None


def _recalculated_remaining_payment():
    """Mesmo cálculo de ServiceOrder.save(), para update() não deixar o valor defasado."""
    return Coalesce(
        models.F("total_value") - models.F("advance_payment"),
        models.F("remaining_payment"),
    )


def _refuse_orders_with_past_event(today):
    """Recusa OS PENDENTE/EM_PRODUCAO não retiradas cujo evento já passou.

    OS com dinheiro recebido fica de fora: recusar esconderia um pagamento real;
    cancelar (com crédito ou estorno) é decisão do atendente.
    """
    refused_phase = ServiceOrderPhase.objects.filter(name="RECUSADA").first()
    if not refused_phase:
        return

    ServiceOrder.objects.filter(
        event__event_date__lt=today,
        data_retirado__isnull=True,
        service_order_phase__name__in=["PENDENTE", "EM_PRODUCAO"],
    ).exclude(advance_payment__gt=0).update(
        service_order_phase=refused_phase,
        justification_refusal=AUTO_REFUSAL_JUSTIFICATION,
        data_recusa=today,
        remaining_payment=_recalculated_remaining_payment(),
    )


def _sync_awaiting_pickup_late_flag(phase, today):
    """Atualiza esta_atrasada de AGUARDANDO_RETIRADA só nas OS em que o valor muda."""
    orders = ServiceOrder.objects.filter(is_virtual=False, service_order_phase=phase)
    late_ids = orders.filter(late_pickup_q(today)).values("id")
    orders.filter(id__in=late_ids, esta_atrasada=False).update(
        esta_atrasada=True, remaining_payment=_recalculated_remaining_payment()
    )
    orders.filter(esta_atrasada=True).exclude(id__in=late_ids).update(
        esta_atrasada=False, remaining_payment=_recalculated_remaining_payment()
    )


VOUCHER_ID_REQUIRED = "Informe o voucher usado no pagamento (voucher_id)."
VOUCHER_ID_ONLY_FOR_VOUCHER = "voucher_id só pode ser enviado com a forma de pagamento voucher."


def _payment_voucher_id(forma, raw_voucher_id):
    """(voucher_id, erro) de um item de pagamento.

    Pagamento em voucher sem voucher_id não desconta saldo de ninguém e viraria
    dinheiro inventado no livro; voucher_id com outra forma é engano de tela.
    """
    is_voucher = normalize_payment_method(forma) == "voucher"
    if raw_voucher_id in (None, ""):
        return None, (VOUCHER_ID_REQUIRED if is_voucher else None)
    if not is_voucher:
        return None, VOUCHER_ID_ONLY_FOR_VOUCHER
    if isinstance(raw_voucher_id, bool):
        return None, "voucher_id inválido."
    try:
        voucher_id = int(raw_voucher_id)
    except (TypeError, ValueError, OverflowError):
        return None, "voucher_id inválido."
    # id é bigint: fora dessa faixa o banco estoura antes de responder "não encontrado".
    if not 0 < voucher_id < 2**63:
        return None, "voucher_id inválido."
    return voucher_id, None


class _CancelledOrderMoney(Exception):
    """Fase lida sob trava mostrou a OS cancelada: nada é gravado."""


def _cancelled_money_response():
    return Response({"error": CANCELLED_MONEY_ERROR}, status=status.HTTP_400_BAD_REQUEST)


def _asks_to_receive_payment(data):
    raw = data.get("receive_remaining_payment") if isinstance(data, dict) else None
    return isinstance(raw, (bool, int, str)) and str(raw).strip().lower() in (
        "true", "1", "yes", "on", "sim",
    )


def _brl_number(value):
    """1234.5 → "1.234,50" (o "R$" fica no texto da mensagem)."""
    return f"{Decimal(value):,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


class _PickupRefused(Exception):
    """Recusa decidida já com a OS travada: nada foi gravado."""

    def __init__(self, body):
        super().__init__(body.get("error"))
        self.body = body


PICKUP_PHASES = ("EM_PRODUCAO", "AGUARDANDO_RETIRADA")


def _pickup_over_remaining_error(total_paid, current_remaining):
    return {
        "error": (
            f"O valor recebido (R$ {_brl_number(total_paid)}) é maior que o restante atual da OS "
            f"(R$ {_brl_number(current_remaining)}). Outro pagamento pode ter sido lançado depois "
            "que a tela abriu: confira o restante e tente de novo."
        ),
        "restante_atual": float(current_remaining),
    }


def _pending_balance_fields(order):
    """saldo_pendente (e aviso) para quem finaliza a OS sem receber tudo.

    O saldo não vira dinheiro recebido em relatório nenhum; a tela precisa saber
    que a OS fechou devendo para cobrar ou corrigir o total.
    """
    balance = Decimal(str(order.remaining_payment or 0)).quantize(Decimal("0.01"))
    fields = {"saldo_pendente": float(max(balance, Decimal("0")))}
    phase = order.service_order_phase
    if balance > 0 and phase is not None and phase.name == "FINALIZADO":
        amount = _brl_number(balance)
        fields["aviso"] = (
            f"A OS foi finalizada com saldo de R$ {amount} não recebido. Ele não "
            "entra no caixa: registre o pagamento quando receber ou corrija o total."
        )
    return fields


def _redeem_voucher_entries(order, entries, user):
    """Desconta dos vouchers os lançamentos novos que usam voucher (dentro da transação)."""
    today = timezone.localdate()
    for entry in entries:
        if entry.get("voucher_id"):
            redeem(entry["voucher_id"], order, entry["amount"], entry["id"], user, today)


def _order_vouchers(order):
    """Vouchers da OS: o gerado no cancelamento e os usados nos pagamentos."""
    today = timezone.localdate()
    result = []
    for voucher in (
        Voucher.objects.filter(origin_order=order)
        .select_related("client")
        .prefetch_related("usages")
        .order_by("date_created", "id")
    ):
        payload = voucher_payload(voucher, today)
        payload.update(relacao="GERADO", valor_nesta_os=payload["amount"])
        result.append(payload)
    used = {}
    for usage in VoucherUsage.objects.filter(service_order=order).order_by("date_created", "id"):
        used[usage.voucher_id] = used.get(usage.voucher_id, Decimal("0")) + usage.amount
    for voucher in (
        Voucher.objects.filter(id__in=used)
        .select_related("client")
        .prefetch_related("usages")
        .order_by("date_created", "id")
    ):
        payload = voucher_payload(voucher, today)
        payload.update(relacao="UTILIZADO", valor_nesta_os=float(used[voucher.id]))
        result.append(payload)
    return result


def _has_voucher_usages(order):
    return VoucherUsage.objects.filter(service_order=order).exists()


VOUCHER_USAGE_DELETE_ERROR = (
    "Esta OS tem pagamento com voucher. Remova esses pagamentos (o saldo volta ao "
    "voucher) antes de excluir a OS."
)


def _cancellation_fields(order):
    """Campos do cancelamento nos payloads de OS (nulos quando não foi cancelada)."""
    return {
        "data_cancelamento": order.data_cancelamento,
        "total_value_original": order.total_value_original,
        "multa_cancelamento": order.multa_cancelamento,
    }


def _empty_order_client_data(order):
    """Dados do cliente para OS sem renter (cliente excluído ou só com client_name)."""
    return {
        "id": None,
        "name": order.client_name or "",
        "cpf": None,
        "person_type": None,
        "contacts": [],
        "addresses": [],
    }


def _latest_related(renter, prefetched_attr, manager):
    """Último registro relacionado, do prefetch quando houver; senão, por query."""
    prefetched = getattr(renter, prefetched_attr, None)
    if prefetched is not None:
        return prefetched[0] if prefetched else None
    return manager.order_by("-date_created", "-id").first()


def _build_order_client_data(order):
    """Dados do cliente (último contato e endereço) usados nas listagens por fase."""
    renter = order.renter
    if renter is None:
        return _empty_order_client_data(order)

    client_data = {
        "id": renter.id,
        "name": renter.name,
        "cpf": renter.cpf,
        "person_type": (
            {
                "id": renter.person_type.id,
                "type": renter.person_type.type,
            }
            if renter.person_type
            else None
        ),
    }

    contact = _latest_related(renter, "recent_contacts", renter.contacts)
    client_data["contacts"] = []
    if contact:
        client_data["contacts"].append(
            {
                "id": contact.id,
                "email": contact.email,
                "phone": contact.phone,
            }
        )

    address = _latest_related(renter, "recent_addresses", renter.personsadresses_set)
    client_data["addresses"] = []
    if address:
        city_data = None
        if address.city:
            city_data = {
                "id": address.city.id,
                "name": address.city.name,
                "uf": address.city.uf,
            }

        client_data["addresses"].append(
            {
                "id": address.id,
                "cep": address.cep,
                "rua": address.street,
                "numero": address.number,
                "bairro": address.neighborhood,
                "complemento": address.complemento or "",
                "cidade": city_data,
            }
        )

    return client_data


@extend_schema(
    tags=["service-orders"],
    summary="Criar ordem de serviço",
    description="Cria uma nova ordem de serviço no sistema",
    request={
        "application/json": {
            "type": "object",
            "properties": {
                "cliente_nome": {"type": "string", "description": "Nome do cliente"},
                "telefone": {"type": "string", "description": "Telefone do cliente (opcional)"},
                "email": {
                    "type": "string",
                    "format": "email",
                    "description": "Email do cliente (opcional)",
                },
                "cpf": {"type": "string", "description": "CPF do cliente"},
                "atendente": {"type": "string", "description": "Nome do atendente"},
                "origem": {"type": "string", "description": "Origem do pedido"},
                "data_evento": {
                    "type": "string",
                    "format": "date",
                    "description": "Data do evento",
                },
                "tipo_servico": {
                    "type": "string",
                    "description": "Tipo de serviço (Aluguel/Compra)",
                },
                "papel_evento": {"type": "string", "description": "Papel no evento"},
                "endereco": {
                    "type": "object",
                    "properties": {
                        "cep": {"type": "string"},
                        "rua": {"type": "string"},
                        "numero": {"type": "string"},
                        "bairro": {"type": "string"},
                        "cidade": {"type": "string"},
                        "complemento": {
                            "type": "string",
                            "description": "Complemento do endereço (opcional)",
                        },
                    },
                },
                "event_id": {
                    "type": "integer",
                    "description": "ID do evento para vincular à OS (opcional)",
                },
            },
            "required": [
                "cliente_nome",
                "cpf",
                "atendente",
                "origem",
                "data_evento",
                "tipo_servico",
                "papel_evento",
            ],
        }
    },
    responses={
        201: {
            "description": "Ordem de serviço criada com sucesso",
            "type": "object",
            "properties": {
                "success": {"type": "boolean"},
                "message": {"type": "string"},
                "order_id": {"type": "integer"},
                "service_order": {"$ref": "#/components/schemas/ServiceOrder"},
            },
        },
        400: {"description": "Dados inválidos"},
        500: {"description": "Erro interno do servidor"},
    },
)
class ServiceOrderCreateAPIView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request):
        """Criar nova ordem de serviço"""
        try:
            # Extrair dados da requisição
            order_data = {
                "cliente": request.data.get("cliente_nome"),
                "telefone": request.data.get("telefone"),
                "email": request.data.get("email", ""),
                "cpf": normalize_cpf(request.data.get("cpf")),
                "atendente": request.data.get("atendente"),
                "origem": request.data.get("origem"),
                "data_evento": request.data.get("data_evento"),
                "tipo_servico": request.data.get("tipo_servico"),
                "papel_evento": request.data.get("papel_evento"),
                "event_id": request.data.get("event_id"),
                "endereco": {
                    "cep": request.data.get("endereco", {}).get("cep"),
                    "rua": request.data.get("endereco", {}).get("rua"),
                    "numero": request.data.get("endereco", {}).get("numero"),
                    "bairro": request.data.get("endereco", {}).get("bairro"),
                    "cidade": request.data.get("endereco", {}).get("cidade"),
                    "complemento": request.data.get("endereco", {}).get("complemento"),
                },
            }

            # Validações
            if not validate_cpf(order_data["cpf"]):
                return Response(
                    {"error": "CPF inválido. Verifique os dígitos."},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            if not all(
                [order_data["cpf"], order_data["cliente"]]
            ):
                return Response(
                    {"error": "Dados do cliente incompletos"},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            # CPF de outra pessoa: só segue se o atendente escolheu esse cadastro,
            # e aí nome e contatos dela não mudam.
            dono = cpf_owner(order_data["cpf"])
            if dono and not chose_existing(
                dono,
                flag=request.data.get("usar_cliente_existente"),
                chosen_id=request.data.get("cliente_id"),
            ):
                return cpf_taken_response(dono)

            # Buscar ou criar cidade
            city_obj = None
            cidade_nome = order_data["endereco"].get("cidade")
            if cidade_nome:
                try:
                    city_obj = City.objects.get(name__iexact=cidade_nome.upper())
                except City.DoesNotExist:
                    return Response(
                        {"error": "Cidade não encontrada"},
                        status=status.HTTP_400_BAD_REQUEST,
                    )

            # Buscar ou criar cliente
            pt, _ = PersonType.objects.get_or_create(type="CLIENTE")
            person = dono or Person.objects.create(
                cpf=order_data["cpf"],
                name=order_data["cliente"].upper(),
                person_type=pt,
                created_by=request.user,
            )

            # Criar contato (verificando duplicatas)
            email = order_data.get("email", "").strip()
            telefone = order_data.get("telefone", "") or ""

            # Tratar email vazio como None
            if not email:
                email = None

            # Criar contato apenas se tiver email ou telefone
            if dono:
                add_missing_contact(dono, telefone, email, request.user)
            elif email or telefone:
                PersonsContacts.objects.get_or_create(
                    phone=telefone,
                    person=person,
                    defaults={"email": email, "created_by": request.user},
                )

            # Criar endereço se cidade for informada
            if dono:
                add_missing_address(
                    dono,
                    request.user,
                    city_obj,
                    street=order_data["endereco"].get("rua"),
                    number=order_data["endereco"].get("numero"),
                    cep=order_data["endereco"].get("cep"),
                    neighborhood=order_data["endereco"].get("bairro"),
                )
            elif city_obj:
                PersonsAdresses.objects.get_or_create(
                    person=person,
                    street=order_data["endereco"].get("rua") or "",
                    number=order_data["endereco"].get("numero") or "",
                    cep=order_data["endereco"].get("cep") or "",
                    neighborhood=order_data["endereco"].get("bairro") or "",
                    city=city_obj,
                    defaults={"created_by": request.user},
                )

            # Buscar funcionário
            employee = Person.objects.filter(name=order_data["atendente"]).first()
            if not employee:
                return Response(
                    {"error": "Funcionário não encontrado."},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            # Validar e buscar evento se event_id fornecido
            event_obj = None
            event_id = order_data.get("event_id")
            if event_id:
                try:
                    event_obj = Event.objects.get(id=event_id)
                except Event.DoesNotExist:
                    return Response(
                        {"error": f"Evento com ID {event_id} não encontrado."},
                        status=status.HTTP_400_BAD_REQUEST,
                    )
                except ValueError:
                    return Response(
                        {"error": "ID do evento inválido."},
                        status=status.HTTP_400_BAD_REQUEST,
                    )

            # Buscar fase pendente
            service_order_phase = ServiceOrderPhase.objects.filter(
                name="PENDENTE"
            ).first()

            # Criar ordem de serviço
            service_order = ServiceOrder.objects.create(
                renter=person,
                employee=employee,
                attendant=request.user.person,
                order_date=timezone.localdate(),
                renter_role=order_data["papel_evento"].upper(),
                purchase=True if order_data["tipo_servico"] in ["Compra", "Venda"] else False,
                service_type=order_data["tipo_servico"],
                came_from=order_data["origem"].upper(),
                service_order_phase=service_order_phase,
                event=event_obj,  # Vincular evento à OS se fornecido
            )

            return Response(
                {
                    "success": True,
                    "message": "OS criada com sucesso",
                    "order_id": service_order.id,
                    "service_order": ServiceOrderSerializer(service_order).data,
                },
                status=status.HTTP_201_CREATED,
            )

        except Exception as e:
            return Response(
                {"error": f"Erro ao criar OS: {str(e)}"},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )


@extend_schema(
    tags=["service-orders"],
    summary="Atualizar ordem de serviço",
    description="""Atualiza uma ordem de serviço existente com dados completos do frontend.
    
    **CPF do cliente é obrigatório** neste momento (diferente da triagem onde é opcional).
    
    CPF de outra pessoa → 409 `{error, code: "cpf_ja_cadastrado", person: {id, name}}`, sem gravar
    nada, a não ser que o payload traga `usar_cliente_existente: true` (em `cliente` ou na raiz) ou
    `cliente.id` igual ao do dono. Com a escolha, a OS passa a ser do dono do CPF, cujo nome e CPF
    não mudam; telefone, e-mail e endereço digitados (ou da pessoa temporária da triagem) só
    preenchem um tipo de dado que ele não tem. A pessoa temporária só é apagada quando nada mais
    aponta para ela. No rascunho (?draft=true) o conflito vira aviso `cpf_ja_cadastrado`.
    No rascunho, um CPF novo diferente do de um cliente que já tem CPF vira aviso `cpf_alterado`
    e não grava nome, contatos nem endereço no cliente atual (o salvamento final cria o novo
    cadastro e move só esta OS).""",
    request=FrontendServiceOrderUpdateSerializer,
    responses={
        200: {
            "description": "Ordem de serviço atualizada com sucesso",
            "type": "object",
            "properties": {
                "success": {"type": "boolean"},
                "message": {"type": "string"},
                "service_order": {"$ref": "#/components/schemas/ServiceOrder"},
            },
        },
        400: {"description": "CPF do cliente é obrigatório e deve conter 11 dígitos"},
        404: {"description": "Ordem de serviço não encontrada"},
        409: {"description": "CPF já cadastrado para outra pessoa (cpf_ja_cadastrado)"},
        500: {"description": "Erro interno do servidor"},
    },
)
class ServiceOrderUpdateAPIView(APIView):
    permission_classes = [IsAuthenticated]
    serializer_class = FrontendServiceOrderUpdateSerializer

    def put(self, request, order_id):
        """Atualizar ordem de serviço com dados do frontend"""
        try:
            service_order = get_object_or_404(ServiceOrder, id=order_id)

            # OS encerrada é só leitura para quem não é administrador. A tela já
            # escondia o formulário, mas a API aceitava: um rascunho de atendente
            # baixou o total de uma OS FINALIZADA para R$ 1,00 e reescreveu o total
            # vendido de um período fechado. Vale para o rascunho também.
            phase = service_order.service_order_phase
            if phase and phase.name in CLOSED_FOR_STAFF_PHASES and not _request_is_admin(request):
                return Response({"error": MSG_CLOSED_ORDER_ADMIN_ONLY}, status=status.HTTP_403_FORBIDDEN)

            # Draft mode — salva dados parciais sem validação
            is_draft = request.query_params.get("draft", "").lower() == "true"
            if is_draft:
                return self._save_draft(request, service_order)

            # Validar dados com o serializer
            serializer = self.serializer_class(data=request.data)
            if not serializer.is_valid():
                return Response(
                    {"error": "Dados inválidos", "details": serializer.errors},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            data = serializer.validated_data

            # Processar dados da ordem de serviço. Tudo aqui só mexe no objeto em
            # memória: um erro de regra devolve 4xx antes de qualquer gravação.
            if "ordem_servico" in data:
                os_data = data["ordem_servico"]

                if "data_pedido" in os_data and os_data["data_pedido"]:
                    new_order_date = os_data["data_pedido"]
                    old_order_date = service_order.order_date
                    if str(new_order_date) != str(old_order_date):
                        service_order.order_date = new_order_date
                        # Só o sinal pago no dia do pedido acompanha a nova data;
                        # restante, parcial, estorno e sinais de outros dias ficam
                        # no dia em que o dinheiro entrou.
                        if old_order_date:
                            move_sinal_entries_to_date(
                                service_order.payment_details, old_order_date, new_order_date
                            )
                if "data_retirada" in os_data:
                    service_order.retirada_date = os_data["data_retirada"]
                if "data_devolucao" in os_data:
                    service_order.devolucao_date = os_data["data_devolucao"]
                if "data_prova" in os_data:
                    service_order.prova_date = os_data["data_prova"]
                # NOTA: "ocasiao" é o papel do cliente no evento (renter_role), não o canal de origem
                # O campo came_from (canal de origem) é definido no pre-triage e não deve ser sobrescrito aqui
                if "ocasiao" in os_data and os_data["ocasiao"]:
                    service_order.renter_role = os_data["ocasiao"].upper()
                # Atualizar canal de origem (came_from) - se fornecido explicitamente
                if "origem" in os_data and os_data["origem"]:
                    service_order.came_from = os_data["origem"].upper()

                # null mantém (o formulário manda null quando não carregou o campo);
                # texto vazio apaga.
                if os_data.get("observacoes") is not None:
                    service_order.observations = os_data["observacoes"]

                # Atualizar informações básicas
                if "modalidade" in os_data:
                    modalidade = os_data["modalidade"]
                    if modalidade in ("Compra", "Venda"):
                        service_order.purchase = True
                        # Venda não tem devolução, mas segue no evento: a loja
                        # acompanha por evento quem comprou para ele.
                        service_order.devolucao_date = None
                    else:
                        # "Aluguel + Venda" continua sendo aluguel.
                        service_order.purchase = False

                    # Salvar modalidade no campo específico
                    service_order.service_type = modalidade

                was_partnership = service_order.is_partnership
                try:
                    apply_event(service_order, os_data)
                    apply_partnership(service_order, os_data, request.user)
                    apply_contract_template(service_order, os_data, request.user)
                    if "pagamento" in os_data:
                        apply_payment_strict(service_order, os_data["pagamento"])
                    total_sent = os_data.get("pagamento", {}).get("total") is not None
                    if total_sent or (was_partnership and not service_order.is_partnership):
                        check_total_allowed(service_order)
                except OrderUpdateError as error:
                    return Response({"error": error.message}, status=error.status_code)

                # Atualizar atendente/recepcionista responsável
                if "employee_id" in os_data and os_data["employee_id"]:
                    try:
                        employee = Person.objects.get(id=os_data["employee_id"])
                        service_order.employee = employee
                    except Person.DoesNotExist:
                        return Response(
                            {
                                "error": f"Atendente com ID {os_data['employee_id']} não encontrado"
                            },
                            status=status.HTTP_400_BAD_REQUEST,
                        )

            # Processar dados do cliente
            if "cliente" in data:
                cliente_data = data["cliente"]

                # Verificar flag is_infant
                is_infant = cliente_data.get("is_infant", False)
                current_renter = service_order.renter

                current_is_infant = bool(current_renter and current_renter.is_infant)
                client_is_infant = is_infant or current_is_infant

                # O identificador de criança (CRIANCA-/INFANT-) devolvido pelo
                # formulário não é um CPF: lido como dígitos, viraria um número
                # qualquer.
                cpf_raw = cliente_data.get("cpf")
                cpf_limpo = "" if is_placeholder_cpf(cpf_raw) else normalize_cpf(cpf_raw)
                cpf_valido = validate_cpf(cpf_limpo)

                # CPF é obrigatório no update da OS, exceto para clientes infant.
                # Um CPF digitado errado é recusado mesmo para criança, a não ser
                # que o formulário diga que ela segue sem CPF.
                cpf_faltando = not cpf_limpo and not client_is_infant
                cpf_errado = bool(cpf_limpo) and not cpf_valido and not is_infant
                if cpf_faltando or cpf_errado:
                    return Response(
                        {"error": "CPF inválido. Verifique os dígitos do CPF do cliente."},
                        status=status.HTTP_400_BAD_REQUEST,
                    )

                if is_infant and not current_is_infant:
                    # Marcando como infant agora: gera o identificador
                    cpf_limpo = new_placeholder_cpf()
                    cpf_valido = False
                elif current_is_infant:
                    if cpf_valido:
                        # CPF real para um cliente infant: passa a cliente normal
                        is_infant = False
                    elif not current_renter.cpf:
                        # Rascunho marcou a criança sem gerar identificador; gravar
                        # cpf="" quebraria no UNIQUE a partir da segunda criança.
                        cpf_limpo = new_placeholder_cpf()
                        is_infant = True
                    else:
                        cpf_limpo = ""

                pessoa_temporaria = current_renter and not current_renter.cpf

                # CPF de outra pessoa: recusa antes de gravar qualquer coisa, a não
                # ser que o atendente tenha escolhido usar aquele cadastro.
                outro_dono = (
                    cpf_owner(cpf_limpo, exclude=current_renter) if cpf_valido else None
                )
                if outro_dono and not chose_existing(
                    outro_dono,
                    flag=cliente_data.get("usar_cliente_existente")
                    or data.get("usar_cliente_existente"),
                    chosen_id=cliente_data.get("id"),
                ):
                    return cpf_taken_response(outro_dono)

                existing_person_with_cpf = outro_dono
                if cpf_valido and not outro_dono and current_renter:
                    if current_renter.cpf == cpf_limpo:
                        existing_person_with_cpf = current_renter

                # Nome, CPF e contatos só mudam no cadastro da própria OS e se ele
                # for de cliente; o dono de um CPF escolhido fica como está.
                cadastro_travado = bool(outro_dono) or (
                    current_renter is not None and not is_client(current_renter)
                )

                if outro_dono:
                    # Escolha explícita: a OS passa a ser do dono do CPF. Um
                    # temporário da triagem só preenche o que falta nele.
                    person = outro_dono
                    link_order_to_existing(service_order, outro_dono, request.user)
                elif pessoa_temporaria:
                    # Cliente criado na triagem sem CPF, e o CPF é novo: passa a ser dele
                    current_renter.cpf = cpf_limpo
                    current_renter.is_infant = is_infant
                    if cliente_data.get("nome"):
                        current_renter.name = cliente_data["nome"].upper()
                    current_renter.save()
                    person = current_renter
                else:
                    # Fluxo normal: cliente já tem CPF ou é infant
                    if existing_person_with_cpf:
                        # Aqui é o próprio cliente da OS (o CPF dele mesmo).
                        if not cadastro_travado:
                            if cliente_data.get("nome") and existing_person_with_cpf.name != cliente_data["nome"].upper():
                                existing_person_with_cpf.name = cliente_data["nome"].upper()
                            existing_person_with_cpf.is_infant = is_infant
                            existing_person_with_cpf.save()
                        person = existing_person_with_cpf
                    elif current_renter and current_renter.is_infant:
                        # Cliente infant existente - atualizar dados
                        if cliente_data.get("nome"):
                            current_renter.name = cliente_data["nome"].upper()
                        if cpf_valido:
                            # CPF real fornecido - converter de infant para normal
                            current_renter.cpf = cpf_limpo
                            current_renter.is_infant = False
                        current_renter.save()
                        person = current_renter
                    else:
                        # Criar nova pessoa com o CPF
                        person = Person.objects.create(
                            cpf=cpf_limpo,
                            name=cliente_data.get("nome", "").upper(),
                            person_type=PersonType.objects.get_or_create(type="CLIENTE")[0],
                            is_infant=is_infant,
                            created_by=request.user,
                        )
                    service_order.renter = person

                # Processar email e telefone do cliente
                email_cliente = cliente_data.get("email", "")
                email_cliente = email_cliente.strip() if email_cliente else ""
                telefone_cliente = ""

                # Pegar telefone dos contatos
                if "contatos" in cliente_data:
                    contatos = cliente_data["contatos"]
                    if contatos:
                        for contato in contatos:
                            if contato.get("tipo") == "telefone":
                                telefone_cliente = contato.get("valor", "").strip()
                                break

                # Verificar se já existe contato com os mesmos dados
                existing_contact = PersonsContacts.objects.filter(
                    person=person,
                    email=email_cliente or None,
                    phone=telefone_cliente or None,
                ).first()

                if cadastro_travado:
                    add_missing_contact(person, telefone_cliente, email_cliente, request.user)
                # Só criar novo contato se não existir um com os mesmos dados
                elif not existing_contact and (email_cliente or telefone_cliente):
                    # Tratar email vazio como None
                    email_final = email_cliente if email_cliente else None
                    PersonsContacts.objects.create(
                        email=email_final,
                        phone=telefone_cliente,
                        person=person,
                        created_by=request.user,
                    )

                # Processar endereços
                if "enderecos" in cliente_data:
                    # Manter apenas o endereço mais recente (último da lista)
                    enderecos = cliente_data["enderecos"]
                    if enderecos:
                        # Pegar apenas o último endereço da lista
                        endereco = enderecos[-1]

                    if enderecos and cadastro_travado:
                        add_missing_address(
                            person,
                            request.user,
                            City.objects.filter(
                                name__iexact=(endereco.get("cidade") or "").upper()
                            ).first(),
                            street=endereco.get("rua"),
                            number=endereco.get("numero"),
                            cep=endereco.get("cep"),
                            neighborhood=endereco.get("bairro"),
                            complemento=endereco.get("complemento"),
                        )
                    elif enderecos:
                        # Buscar cidade
                        city, _ = City.objects.get_or_create(
                            name=endereco["cidade"].upper(),
                            defaults={
                                "code": "00000",
                                "uf": "SP",
                                "created_by": request.user,
                            },
                        )

                        # Verificar se endereço já existe (incluindo complemento)
                        existing_address = PersonsAdresses.objects.filter(
                            person=person,
                            street=endereco.get("rua") or "",
                            number=endereco.get("numero") or "",
                            cep=endereco.get("cep") or "",
                            neighborhood=endereco.get("bairro") or "",
                            complemento=endereco.get("complemento") or "",
                            city=city,
                        ).first()

                        # Só criar se não existir um endereço idêntico
                        if not existing_address:
                            # Criar novo endereço (mantém histórico)
                            PersonsAdresses.objects.create(
                                person=person,
                                street=endereco.get("rua") or "",
                                number=endereco.get("numero") or "",
                                cep=endereco.get("cep") or "",
                                neighborhood=endereco.get("bairro") or "",
                                complemento=endereco.get("complemento") or "",
                                city=city,
                                created_by=request.user,
                            )

            # Chave ausente (None) preserva os itens; lista vazia apaga.
            os_items_data = data.get("ordem_servico", {})
            replace_order_items(
                service_order,
                os_items_data.get("itens"),
                os_items_data.get("acessorios"),
                request.user,
                strict=True,
            )

            assign_current_contract(service_order)
            service_order.save()

            # Mover para EM_PRODUCAO apenas se for atualização COMPLETA e NÃO for rascunho
            # ?draft=true permite salvar sem mudar fase
            is_draft = request.query_params.get("draft", "").lower() == "true"

            is_full_update = False
            if "ordem_servico" in data:
                os_data = data["ordem_servico"]
                if "itens" in os_data or "acessorios" in os_data:
                    is_full_update = True

            if is_full_update and not is_draft:
                is_sale_order = service_order.service_type in ["Compra", "Venda"]

                if is_sale_order:
                    # Venda pula a produção, mas a peça ainda não saiu da loja:
                    # aguarda retirada, e a retirada (mark-retrieved) finaliza.
                    if (
                        service_order.service_order_phase
                        and service_order.service_order_phase.name
                        in ("PENDENTE", "EM_PRODUCAO")
                    ):
                        aguardando_retirada, _ = ServiceOrderPhase.objects.get_or_create(
                            name="AGUARDANDO_RETIRADA"
                        )
                        service_order.service_order_phase = aguardando_retirada
                        service_order.save()
                else:
                    # Aluguel / Aluguel+Venda - mover para EM_PRODUCAO
                    em_producao_phase = ServiceOrderPhase.objects.filter(
                        name="EM_PRODUCAO"
                    ).first()

                    if em_producao_phase and service_order.service_order_phase:
                        # Só mover se não estiver já em EM_PRODUCAO, AGUARDANDO_RETIRADA ou fases posteriores
                        current_phase_name = service_order.service_order_phase.name
                        if current_phase_name not in [
                            "EM_PRODUCAO",
                            "AGUARDANDO_RETIRADA",
                            "AGUARDANDO_DEVOLUCAO",
                            "FINALIZADO",
                            "RECUSADA",
                            CANCELLED,
                        ]:
                            service_order.service_order_phase = em_producao_phase
                            service_order.production_date = timezone.localdate()
                            service_order.save()

            service_order.update(request.user)

            return Response(
                {
                    "success": True,
                    "message": "OS atualizada com sucesso",
                    "service_order": ServiceOrderSerializer(service_order).data,
                }
            )

        except ServiceOrder.DoesNotExist:
            return Response(
                {"error": "Ordem de serviço não encontrada"},
                status=status.HTTP_404_NOT_FOUND,
            )
        except Http404:
            # Deixa o DRF responder 404; o except abaixo transformava em 500.
            raise
        except Exception as e:
            import traceback
            logger.error(f"Erro ao atualizar OS {order_id}: {str(e)}\n{traceback.format_exc()}")
            return Response(
                {"error": f"Erro ao atualizar OS: {str(e)}"},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )

    def _save_draft(self, request, service_order):
        """Salva rascunho sem validação — aceita qualquer combinação parcial de dados."""
        try:
            raw = request.data
            os_data = raw.get("ordem_servico", {}) or {}
            cliente_data = raw.get("cliente", {}) or {}

            warnings = []

            def warn(error):
                if error.as_warning() not in warnings:
                    warnings.append(error.as_warning())

            # Datas (só salva se não vazio). Data ilegível é ignorada: o rascunho
            # não pode falhar no save() por causa de um campo meio digitado.
            new_order_date = _draft_date(os_data.get("data_pedido"))
            if new_order_date and new_order_date != service_order.order_date:
                if service_order.order_date:
                    move_sinal_entries_to_date(
                        service_order.payment_details, service_order.order_date, new_order_date
                    )
                service_order.order_date = new_order_date
            for key, attr in (
                ("data_retirada", "retirada_date"),
                ("data_devolucao", "devolucao_date"),
                ("data_prova", "prova_date"),
            ):
                parsed = _draft_date(os_data.get(key))
                if parsed:
                    setattr(service_order, attr, parsed)

            # Campos de texto
            if os_data.get("ocasiao"):
                service_order.renter_role = str(os_data["ocasiao"]).upper()
            if os_data.get("origem"):
                service_order.came_from = str(os_data["origem"]).upper()
            if os_data.get("modalidade"):
                service_order.service_type = os_data["modalidade"]
                if os_data["modalidade"] in ["Compra", "Venda"]:
                    service_order.purchase = True
                    service_order.devolucao_date = None
                else:
                    service_order.purchase = False

            # Atendente
            if os_data.get("employee_id"):
                try:
                    service_order.employee = Person.objects.get(id=os_data["employee_id"])
                except (Person.DoesNotExist, TypeError, ValueError):
                    pass

            # Evento e parceria: mesmas regras do estrito, mas viram aviso.
            try:
                apply_event(service_order, os_data)
            except OrderUpdateError as error:
                warn(error)
            try:
                apply_partnership(service_order, os_data, request.user)
            except OrderUpdateError as error:
                warn(error)
            try:
                apply_contract_template(service_order, os_data, request.user)
            except OrderUpdateError as error:
                warn(error)

            # Pagamento
            for warning in apply_payment_draft(service_order, os_data.get("pagamento")):
                if warning not in warnings:
                    warnings.append(warning)

            # Observações
            if os_data.get("observacoes") is not None:
                service_order.observations = os_data["observacoes"]

            # Itens e acessórios (se enviados, substituir os existentes). Com um
            # texto maior que a coluna nada é trocado: as peças salvas ficam e o
            # aviso diz qual campo encurtar.
            itens = os_data.get("itens", [])
            acessorios = os_data.get("acessorios", [])
            overlong = first_overlong_entry(itens, acessorios)
            if overlong:
                warnings.append(overlong)
            else:
                replace_order_items(
                    service_order, itens, acessorios, request.user, strict=False
                )

            # Cliente (sem merge). O rascunho nunca falha por causa do CPF: avisa
            # e deixa o cadastro como estava, para o atendente corrigir antes de
            # finalizar em vez de descobrir o erro no último passo.
            if service_order.renter and cliente_data:
                renter = service_order.renter
                cpf_raw = cliente_data.get("cpf")
                cpf_informado = cpf_raw not in (None, "") and not is_placeholder_cpf(cpf_raw)
                cpf_limpo = normalize_cpf(cpf_raw) if cpf_informado else ""
                cpf_valido = cpf_informado and validate_cpf(cpf_limpo)
                dono = cpf_owner(cpf_limpo, exclude=renter) if cpf_valido else None
                escolheu_dono = bool(dono) and chose_existing(
                    dono,
                    flag=cliente_data.get("usar_cliente_existente")
                    or raw.get("usar_cliente_existente"),
                    chosen_id=cliente_data.get("id"),
                )

                if cpf_informado and not cpf_valido:
                    warnings.append(
                        {
                            "code": "cpf_invalido",
                            "field": "cpf",
                            "message": "CPF inválido. Verifique os dígitos antes de finalizar a OS.",
                        }
                    )
                elif dono and not escolheu_dono:
                    warnings.append(cpf_taken_warning(dono))

                # Um CPF novo, diferente do de um cliente que já tem CPF, é outra
                # pessoa: o salvamento final cria um cadastro para ele e move só
                # esta OS. Gravar agora o nome e o telefone digitados no cliente
                # atual o renomearia em todas as outras OS e contratos dele.
                cpf_atual = renter.cpf or ""
                outra_pessoa_nova = (
                    cpf_valido
                    and not dono
                    and bool(cpf_atual)
                    and not renter.is_infant
                    and normalize_cpf(cpf_atual) != cpf_limpo
                )
                if outra_pessoa_nova:
                    warnings.append(
                        {
                            "code": "cpf_alterado",
                            "field": "cpf",
                            "message": (
                                f"CPF diferente do cadastro de {renter.name}. O rascunho não "
                                "alterou o nome nem os contatos desse cliente; ao finalizar, a "
                                "OS passa para um novo cadastro com esse CPF. Se é o mesmo "
                                "cliente, corrija o CPF."
                            ),
                        }
                    )

                if escolheu_dono:
                    link_order_to_existing(service_order, dono, request.user)
                    renter = dono
                # Nome, telefone e endereço digitados ao lado do CPF de outra
                # pessoa são dela, não do cadastro atual: até o atendente decidir
                # (ou finalizar, no caso de um CPF novo), o rascunho não grava
                # nenhum deles.
                aguardando_decisao = (bool(dono) and not escolheu_dono) or outra_pessoa_nova
                cadastro_travado = escolheu_dono or not is_client(renter)

                if not aguardando_decisao and not cadastro_travado:
                    if cliente_data.get("nome"):
                        renter.name = cliente_data["nome"].upper()
                    if cpf_valido and not renter.cpf:
                        renter.cpf = cpf_limpo
                    if cliente_data.get("is_infant"):
                        renter.is_infant = True
                    renter.save()

                # Contatos
                telefone = ""
                contatos = cliente_data.get("contatos", [])
                if contatos:
                    for c in contatos:
                        if c.get("tipo") == "telefone" and c.get("valor"):
                            telefone = c["valor"].strip()
                            break
                email = (cliente_data.get("email") or "").strip() or None
                if aguardando_decisao:
                    pass
                elif cadastro_travado:
                    add_missing_contact(renter, telefone, email, request.user)
                elif telefone or email:
                    existing_contact = PersonsContacts.objects.filter(
                        person=renter, phone=telefone or None, email=email,
                    ).first()
                    if not existing_contact:
                        PersonsContacts.objects.create(
                            person=renter, phone=telefone or None, email=email,
                            created_by=request.user,
                        )

                # Endereços
                enderecos = cliente_data.get("enderecos", [])
                if enderecos and not aguardando_decisao:
                    endereco = enderecos[-1]
                    cidade_nome = endereco.get("cidade", "").strip()
                    if cidade_nome:
                        try:
                            city_obj = City.objects.filter(name__iexact=cidade_nome.upper()).first()
                            if cadastro_travado:
                                add_missing_address(
                                    renter,
                                    request.user,
                                    city_obj,
                                    street=endereco.get("rua"),
                                    number=endereco.get("numero"),
                                    cep=endereco.get("cep"),
                                    neighborhood=endereco.get("bairro"),
                                    complemento=endereco.get("complemento"),
                                )
                            elif city_obj:
                                existing_addr = PersonsAdresses.objects.filter(
                                    person=renter,
                                    street=endereco.get("rua") or "",
                                    number=endereco.get("numero") or "",
                                    cep=endereco.get("cep") or "",
                                    city=city_obj,
                                ).first()
                                if not existing_addr:
                                    PersonsAdresses.objects.create(
                                        person=renter,
                                        street=endereco.get("rua") or "",
                                        number=endereco.get("numero") or "",
                                        cep=endereco.get("cep") or "",
                                        neighborhood=endereco.get("bairro") or "",
                                        complemento=endereco.get("complemento") or "",
                                        city=city_obj,
                                        created_by=request.user,
                                    )
                        except Exception:
                            pass

            service_order.save()

            return Response(
                {
                    "success": True,
                    "message": "Rascunho salvo com sucesso",
                    "warnings": warnings,
                },
            )

        except Exception as e:
            import traceback
            logger.error(f"Erro ao salvar rascunho OS {service_order.id}: {str(e)}\n{traceback.format_exc()}")
            return Response(
                {"error": f"Erro ao salvar rascunho: {str(e)}"},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )


@extend_schema(
    tags=["service-orders"],
    summary="Lista de ordens de serviço",
    description="Retorna a lista de ordens de serviço com filtros opcionais",
    parameters=[
        OpenApiParameter(
            name="phase",
            type=OpenApiTypes.STR,
            location=OpenApiParameter.QUERY,
            description="Filtrar por fase da ordem de serviço",
            required=False,
        )
    ],
    responses={200: ServiceOrderSerializer(many=True)},
)
class ServiceOrderListAPIView(ListAPIView):
    permission_classes = [IsAuthenticated]
    serializer_class = ServiceOrderSerializer

    def get_queryset(self):
        queryset = ServiceOrder.objects.select_related(
            "renter", "employee", "attendant", "service_order_phase", "event"
        ).prefetch_related("items")

        # Filtros
        phase = self.request.GET.get("phase")
        if phase:
            queryset = queryset.filter(service_order_phase__name__icontains=phase)

        return queryset


@extend_schema(
    tags=["service-orders"],
    summary="Detalhes da ordem de serviço",
    description="Retorna os detalhes completos de uma ordem de serviço com a mesma estrutura da listagem por fase",
    responses={
        200: ServiceOrderListByPhaseSerializer,
        404: {"description": "Ordem de serviço não encontrada"},
    },
)
class ServiceOrderDetailAPIView(APIView):
    permission_classes = [IsAuthenticated]
    serializer_class = ServiceOrderListByPhaseSerializer

    def get(self, request, order_id):
        """Detalhes de uma ordem de serviço com estrutura normalizada"""
        try:
            # Buscar a ordem de serviço específica
            order = (
                ServiceOrder.objects.select_related(
                    "renter",
                    "employee",
                    "attendant",
                    "renter__person_type",
                    "event",
                    "partnership_authorized_by",
                    "service_order_phase",
                )
                .prefetch_related("items__temporary_product", "items__product")
                .get(id=order_id)
            )

            # Dados do cliente
            if order.renter is None:
                client_data = _empty_order_client_data(order)
            else:
                client_data = {
                    "id": order.renter.id,
                    "name": order.renter.name,
                    "cpf": order.renter.cpf,
                    "person_type": (
                        {
                            "id": order.renter.person_type.id,
                            "type": order.renter.person_type.type,
                        }
                        if order.renter.person_type
                        else None
                    ),
                }

                # Contatos do cliente (apenas o mais recente)
                contact = (
                    order.renter.contacts.filter(date_created__isnull=False)
                    .order_by("-date_created", "-id")
                    .first()
                )
                if not contact:
                    # Se não houver contato com date_created, buscar o mais recente por ID
                    contact = order.renter.contacts.order_by("-id").first()

                client_data["contacts"] = []
                if contact:
                    client_data["contacts"].append(
                        {
                            "id": contact.id,
                            "email": contact.email,
                            "phone": contact.phone,
                        }
                    )

                # Endereços do cliente (apenas o mais recente)
                address = (
                    order.renter.personsadresses_set.filter(date_created__isnull=False)
                    .order_by("-date_created", "-id")
                    .first()
                )
                if not address:
                    # Se não houver endereço com date_created, buscar o mais recente por ID
                    address = order.renter.personsadresses_set.order_by("-id").first()
                client_data["addresses"] = []
                if address:
                    city_data = None
                    if address.city:
                        city_data = {
                            "id": address.city.id,
                            "name": address.city.name,
                            "uf": address.city.uf,
                        }

                    client_data["addresses"].append(
                        {
                            "id": address.id,
                            "cep": address.cep,
                            "rua": address.street,
                            "numero": address.number,
                            "bairro": address.neighborhood,
                            "complemento": address.complemento or "",
                            "cidade": city_data,
                        }
                    )

            # Dados da OS
            order_data = {
                "id": order.id,
                "total_value": order.total_value,
                "advance_payment": order.advance_payment,
                "remaining_payment": order.remaining_payment,
                "employee_name": order.employee.name if order.employee else "",
                "attendant_name": order.attendant.name if order.attendant else "",
                "order_date": order.order_date,
                "prova_date": order.prova_date,
                "retirada_date": order.retirada_date,
                "devolucao_date": order.devolucao_date,
                "production_date": order.production_date,
                "data_recusa": order.data_recusa,
                "data_finalizado": order.data_finalizado,
                # A fase é o que a trava do update/ lê. "Alterar fase" leva a OS a
                # FINALIZADO sem data_finalizado, então só as datas não bastam para a
                # tela aberta por link saber que a OS é só leitura.
                "phase": order.service_order_phase.name if order.service_order_phase else None,
                **_cancellation_fields(order),
                "client": client_data,
                "justification_refusal": order.justification_refusal,
                "event_date": (
                    order.event.event_date.date()
                    if order.event
                    and order.event.event_date
                    and hasattr(order.event.event_date, "date")
                    else order.event.event_date if order.event else None
                ),
                "event_name": order.event.name if order.event else None,
            }

            itens, acessorios = serialize_order_items(order)

            # O livro é a fonte do valor pago; OS antigas sem livro só têm advance_payment.
            ledger = [e for e in (order.payment_details or []) if isinstance(e, dict)]
            if ledger:
                sinal_pago = sinal_total(ledger)
                pago_total = float(recompute_advance_payment(ledger))
            else:
                sinal_pago = pago_total = float(order.advance_payment or 0)
            authorizer = order.partnership_authorized_by

            # Dados da ordem de serviço no formato esperado pelo frontend
            ordem_servico_data = {
                "data_pedido": order.order_date,
                "data_evento": (
                    order.event.event_date.date()
                    if order.event
                    and order.event.event_date
                    and hasattr(order.event.event_date, "date")
                    else order.event.event_date if order.event else None
                ),
                "data_retirada": order.retirada_date,
                "data_devolucao": order.devolucao_date,
                "data_prova": order.prova_date,
                "modalidade": order.service_type or "Aluguel",
                "ocasiao": order.renter_role or "",
                "origem": order.came_from or "",
                "event_id": order.event.id if order.event else None,
                "event_name": order.event.name if order.event else None,
                "employee_id": order.employee.id if order.employee else None,
                "employee_name": order.employee.name if order.employee else "",
                "is_partnership": order.is_partnership,
                "partnership_type": order.partnership_type or "",
                "partnership_authorized_by": (
                    {"id": authorizer.id, "name": authorizer.name} if authorizer else None
                ),
                "observacoes": order.observations or "",
                "itens": itens,
                "acessorios": acessorios,
                "pagamento": {
                    "total": float(order.total_value) if order.total_value else 0,
                    "sinal": (
                        float(order.advance_payment) if order.advance_payment else 0
                    ),
                    "restante": (
                        float(order.remaining_payment) if order.remaining_payment else 0
                    ),
                    "forma_pagamento": order.payment_method or "",
                    "sinal_total": sinal_pago,
                    "pago_total": pago_total,
                    "payment_details": payment_details_payload(ledger),
                },
            }

            # Adicionar is_infant ao dados do cliente
            client_data["is_infant"] = order.renter.is_infant if order.renter else False

            # Adicionar dados completos ao response
            order_data.update({"ordem_servico": ordem_servico_data})
            order_data["vouchers"] = _order_vouchers(order)
            order_data["contrato"] = contract_payload(order)

            return Response(order_data)

        except ServiceOrder.DoesNotExist:
            return Response(
                {"error": "Ordem de serviço não encontrada"},
                status=status.HTTP_404_NOT_FOUND,
            )

    def delete(self, request, order_id):
        """Delete a service order - admin only"""
        user_person = getattr(request.user, "person", None)
        is_admin = user_person and user_person.person_type.type == "ADMINISTRADOR"

        if not is_admin:
            return Response(
                {"error": "Apenas administradores podem excluir ordens de serviço."},
                status=status.HTTP_403_FORBIDDEN,
            )

        service_order = get_object_or_404(ServiceOrder, id=order_id)

        if service_order.is_virtual:
            return Response(
                {"error": "Use o endpoint /api/v1/service-orders/virtual/<id>/ para excluir lançamentos."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if _has_voucher_usages(service_order):
            return Response(
                {"error": VOUCHER_USAGE_DELETE_ERROR}, status=status.HTTP_400_BAD_REQUEST
            )

        service_order.delete()

        return Response(
            {"success": True, "message": f"Ordem de serviço #{order_id} excluída com sucesso."},
            status=status.HTTP_200_OK,
        )


@extend_schema(
    tags=["service-orders"],
    summary="Marcar ordem de serviço como paga",
    description="Marca uma ordem de serviço como paga, alterando sua fase para FINALIZADO e registrando a data de devolução",
    responses={
        200: {
            "description": "Ordem de serviço marcada como paga e finalizada",
            "type": "object",
            "properties": {
                "success": {"type": "boolean"},
                "message": {"type": "string"},
                "data_devolvido": {"type": "string", "format": "date-time"},
            },
        },
        404: {"description": "Ordem de serviço não encontrada"},
        400: {"description": "OS não pode ser marcada como paga"},
        500: {"description": "Erro interno do servidor"},
    },
)
class ServiceOrderMarkPaidAPIView(APIView):
    permission_classes = [IsAuthenticated]
    serializer_class = ServiceOrderMarkPaidSerializer

    def post(self, request, order_id):
        """Marcar ordem de serviço como paga e concluída"""
        try:
            service_order = get_object_or_404(ServiceOrder, id=order_id)

            if not service_order.service_order_phase:
                return Response(
                    {"error": "OS não possui fase definida."},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            if service_order.service_order_phase.name == "FINALIZADO":
                return Response(
                    {"error": "OS já está finalizada."},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            if service_order.service_order_phase.name != "AGUARDANDO_DEVOLUCAO":
                return Response(
                    {
                        "error": "OS deve estar na fase AGUARDANDO_DEVOLUCAO para ser marcada como paga."
                    },
                    status=status.HTTP_400_BAD_REQUEST,
                )

            finalizado_phase, created = ServiceOrderPhase.objects.get_or_create(
                name="FINALIZADO", defaults={"created_by": request.user}
            )

            user_person = getattr(request.user, "person", None)
            is_admin = user_person and user_person.person_type.type == "ADMINISTRADOR"
            is_employee = (
                user_person
                and service_order.employee
                and user_person.id == service_order.employee.id
            )
            is_attendant = (
                user_person
                and service_order.attendant
                and user_person.id == service_order.attendant.id
            )

            if not (is_admin or is_employee or is_attendant):
                return Response(
                    {
                        "error": "Apenas o atendente responsável, recepcionista ou um administrador pode marcar uma OS como paga."
                    },
                    status=status.HTTP_403_FORBIDDEN,
                )

            service_order.service_order_phase = finalizado_phase
            service_order.data_devolvido = timezone.now()
            service_order.data_finalizado = timezone.localdate()
            service_order.save()

            return Response(
                {
                    "success": True,
                    "message": "OS marcada como paga e finalizada com sucesso",
                    "data_devolvido": service_order.data_devolvido,
                    **_pending_balance_fields(service_order),
                }
            )

        except ServiceOrder.DoesNotExist:
            return Response(
                {"error": "Ordem de serviço não encontrada"},
                status=status.HTTP_404_NOT_FOUND,
            )
        except Http404:
            # Deixa o DRF responder 404; o except abaixo transformava em 500.
            raise
        except Exception as e:
            return Response(
                {"error": f"Erro ao marcar OS como paga: {str(e)}"},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )


@extend_schema(
    tags=["service-orders"],
    summary="Recusar ordem de serviço",
    description="Recusa uma ordem de serviço, alterando sua fase para RECUSADA. Apenas OS nas fases PENDENTE ou AGUARDANDO_RETIRADA, ou OS sem fase definida (recusadas na triagem) podem ser recusadas. Requer justificativa obrigatória.",
    responses={
        200: {
            "description": "Ordem de serviço recusada",
            "type": "object",
            "properties": {
                "success": {"type": "boolean"},
                "message": {"type": "string"},
            },
        },
        400: {
            "description": "OS não pode ser recusada na fase atual ou justificativa não fornecida"
        },
        403: {
            "description": "Permissão negada - apenas atendente responsável, administrador ou usuários de triagem"
        },
        404: {"description": "Ordem de serviço não encontrada"},
    },
)
class ServiceOrderRefuseAPIView(APIView):
    permission_classes = [IsAuthenticated]
    serializer_class = ServiceOrderRefuseSerializer

    def post(self, request, order_id):
        """Recusar ordem de serviço"""
        try:
            from .models import RefusalReason

            service_order = get_object_or_404(ServiceOrder, id=order_id)

            justification_raw = request.data.get("justification_refusal")
            justification = justification_raw.strip() if justification_raw else None

            reason_id = request.data.get("justification_reason_id")

            if not reason_id:
                return Response(
                    {"error": "Motivo de recusa é obrigatório."},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            try:
                refusal_reason = RefusalReason.objects.get(
                    id=reason_id, kind=RefusalReason.KIND_RECUSA, is_active=True
                )
            except (RefusalReason.DoesNotExist, ValueError, TypeError):
                return Response(
                    {"error": "Motivo de recusa inválido."},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            # Recusa é o cliente que não fechou; com dinheiro recebido a venda
            # existiu e o caminho é o cancelamento (crédito/estorno/multa).
            paid = net_paid(service_order)
            if paid > 0:
                return Response(
                    {
                        "error": (
                            f"Esta OS tem pagamento registrado (R$ {paid}). Use o "
                            "cancelamento da OS para gerar crédito ou estorno."
                        )
                    },
                    status=status.HTTP_400_BAD_REQUEST,
                )

            refused_phase, created = ServiceOrderPhase.objects.get_or_create(
                name="RECUSADA", defaults={"created_by": request.user}
            )

            current_phase = service_order.service_order_phase
            allowed_phases = ["PENDENTE", "EM_PRODUCAO", "AGUARDANDO_RETIRADA"]

            if current_phase and current_phase.name not in allowed_phases:
                return Response(
                    {
                        "error": f"OS não pode ser recusada na fase atual ({current_phase.name}). Apenas fases {', '.join(allowed_phases)} ou OS sem fase definida podem ser recusadas."
                    },
                    status=status.HTTP_400_BAD_REQUEST,
                )

            user_person = getattr(request.user, "person", None)
            is_admin = user_person and user_person.person_type.type == "ADMINISTRADOR"
            is_employee = (
                user_person
                and service_order.employee
                and user_person.id == service_order.employee.id
            )

            if not (is_admin or is_employee or not service_order.employee):
                return Response(
                    {
                        "error": "Apenas o atendente responsável, um administrador, ou usuários autorizados para triagem podem recusar uma OS."
                    },
                    status=status.HTTP_403_FORBIDDEN,
                )

            service_order.service_order_phase = refused_phase
            service_order.justification_refusal = justification
            service_order.justification_reason = refusal_reason
            service_order.data_recusa = timezone.localdate()
            service_order.cancel(request.user)  # Atualiza date_canceled e canceled_by

            return Response(
                {
                    "success": True,
                    "message": "OS recusada",
                    "reason": refusal_reason.name,
                }
            )

        except ServiceOrder.DoesNotExist:
            return Response(
                {"error": "Ordem de serviço não encontrada"},
                status=status.HTTP_404_NOT_FOUND,
            )
        except Http404:
            # Deixa o DRF responder 404; o except abaixo transformava em 500.
            raise
        except Exception as e:
            return Response(
                {"error": f"Erro ao recusar OS: {str(e)}"},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )


@extend_schema(
    tags=["service-orders"],
    summary="Listar motivos de recusa",
    description="Retorna a lista de motivos de recusa/cancelamento disponíveis",
    responses={
        200: {
            "description": "Lista de motivos de recusa",
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "integer", "description": "ID do motivo"},
                    "name": {"type": "string", "description": "Nome do motivo"},
                },
            },
        }
    },
)
class RefusalReasonsListAPIView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        """Lista todos os motivos de recusa/cancelamento"""
        try:
            from .models import RefusalReason
            from .serializers import RefusalReasonSerializer

            # Rota antiga das telas de recusa: só a lista de recusa, só ativos.
            reasons = RefusalReason.objects.filter(
                kind=RefusalReason.KIND_RECUSA, is_active=True
            ).order_by("sort_order", "name", "id")
            serializer = RefusalReasonSerializer(reasons, many=True)

            return Response(serializer.data)

        except Exception as e:
            return Response(
                {"error": f"Erro ao listar motivos de recusa: {str(e)}"},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )


@extend_schema(
    tags=["service-orders"],
    summary="Marcar ordem de serviço como retirada",
    description="Marca uma ordem de serviço como retirada, alterando sua fase para AGUARDANDO_DEVOLUCAO e registrando a data de retirada",
    responses={
        200: {
            "description": "Ordem de serviço marcada como retirada",
            "type": "object",
            "properties": {
                "success": {"type": "boolean"},
                "message": {"type": "string"},
            },
        },
        404: {"description": "Ordem de serviço não encontrada"},
        400: {"description": "OS não pode ser marcada como retirada"},
        500: {"description": "Erro interno do servidor"},
    },
)
class ServiceOrderMarkRetrievedAPIView(APIView):
    permission_classes = [IsAuthenticated]
    serializer_class = ServiceOrderMarkRetrievedSerializer

    def post(self, request, order_id):
        """Marcar ordem de serviço como retirada"""
        try:
            service_order = get_object_or_404(ServiceOrder, id=order_id)

            # Verificar se a OS pode ser marcada como retirada
            if not service_order.service_order_phase:
                return Response(
                    {"error": "OS não possui fase definida."},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            if is_cancelled(service_order) and _asks_to_receive_payment(request.data):
                return _cancelled_money_response()

            # Verificar se já está na fase AGUARDANDO_DEVOLUCAO
            if service_order.service_order_phase.name == "AGUARDANDO_DEVOLUCAO":
                return Response(
                    {"error": "OS já está aguardando devolução."},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            # Verificar se já está finalizada
            if service_order.service_order_phase.name == "FINALIZADO":
                return Response(
                    {"error": "OS já está finalizada."},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            # Verificar se está na fase EM_PRODUCAO ou AGUARDANDO_RETIRADA
            if service_order.service_order_phase.name not in [
                "EM_PRODUCAO",
                "AGUARDANDO_RETIRADA",
            ]:
                return Response(
                    {
                        "error": "OS deve estar na fase EM_PRODUCAO ou AGUARDANDO_RETIRADA para ser marcada como retirada."
                    },
                    status=status.HTTP_400_BAD_REQUEST,
                )

            # Buscar ou criar fase "AGUARDANDO_DEVOLUCAO"
            aguardando_devolucao_phase, created = (
                ServiceOrderPhase.objects.get_or_create(
                    name="AGUARDANDO_DEVOLUCAO", defaults={"created_by": request.user}
                )
            )

            user_person = getattr(request.user, "person", None)
            is_admin = user_person and user_person.person_type.type == "ADMINISTRADOR"
            is_employee = (
                user_person
                and service_order.employee
                and user_person.id == service_order.employee.id
            )
            is_attendant = (
                user_person
                and service_order.attendant
                and user_person.id == service_order.attendant.id
            )

            if not (is_admin or is_employee or is_attendant):
                return Response(
                    {
                        "error": "Apenas o atendente responsável, recepcionista ou um administrador pode marcar uma OS como retirada."
                    },
                    status=status.HTTP_403_FORBIDDEN,
                )

            serializer = self.serializer_class(data=request.data)
            if not serializer.is_valid():
                return _invalid_payload(serializer.errors)
            data = serializer.validated_data
            receive = bool(data.get("receive_remaining_payment"))
            payment_forms = data.get("payment_forms", []) if receive else []

            if receive:
                if not payment_forms:
                    return Response(
                        {"error": "payment_forms é obrigatório quando receive_remaining_payment é True"},
                        status=status.HTTP_400_BAD_REQUEST,
                    )
                for item in payment_forms:
                    _, voucher_error = _payment_voucher_id(
                        item["forma_pagamento"], item.get("voucher_id")
                    )
                    if voucher_error:
                        return Response(
                            {"error": voucher_error}, status=status.HTTP_400_BAD_REQUEST
                        )
            total_paid = sum((Decimal(item["amount"]) for item in payment_forms), Decimal("0"))

            try:
                with transaction.atomic():
                    # Trava a OS e relê: um pagamento lançado depois que a lista abriu
                    # (outra aba, outro atendente) já está no livro, e uma retirada
                    # simultânea da mesma OS não passa duas vezes.
                    service_order = ServiceOrder.objects.select_for_update().get(id=service_order.id)
                    phase = service_order.service_order_phase
                    if phase is None or phase.name not in PICKUP_PHASES:
                        raise _PickupRefused(
                            {"error": "A OS mudou de fase enquanto a tela estava aberta. Atualize a lista."}
                        )

                    voucher_entries_to_redeem = []
                    if receive:
                        # O restante sai do livro, nunca do número que a tela mandou:
                        # confiar no remaining_amount da lista desatualizada gravava
                        # dinheiro a mais e deixava a OS com restante negativo.
                        current_remaining = (
                            Decimal(str(service_order.total_value or 0)) - net_paid(service_order)
                        ).quantize(Decimal("0.01"))
                        if total_paid > current_remaining:
                            raise _PickupRefused(_pickup_over_remaining_error(total_paid, current_remaining))

                        # Abaixo do restante continua valendo o que a tela declarou
                        # (pagamento parcial na retirada); sem remaining_amount, quita.
                        expected = data.get("remaining_amount") or current_remaining
                        if total_paid != expected:
                            raise _PickupRefused(
                                {
                                    "error": f"Total dos pagamentos ({total_paid}) não corresponde ao valor restante ({expected})"
                                }
                            )

                        # Antes de somar: o lançamento legado leva o valor pago até aqui.
                        current_details = ledger_for_new_entries(service_order)
                        new_entries = [
                            build_payment_entry(
                                float(item["amount"]),
                                item["forma_pagamento"],
                                "restante",
                                data=item.get("data"),
                                parcelas=item.get("parcelas"),
                                voucher_id=item.get("voucher_id"),
                            )
                            for item in payment_forms
                        ]
                        service_order.payment_details = current_details + new_entries
                        service_order.advance_payment = recompute_advance_payment(service_order.payment_details)
                        service_order.payment_method = append_methods(
                            service_order.payment_method, new_entries
                        )
                        voucher_entries_to_redeem = new_entries

                    service_order.data_retirado = timezone.now()
                    # Retirou: o atraso de retirada acabou; a flag só vale em AGUARDANDO_RETIRADA.
                    service_order.esta_atrasada = False

                    # Vendas não precisam de devolução — ir direto para FINALIZADO
                    is_sale = service_order.service_type in ["Compra", "Venda"]
                    all_items_sold = False
                    if service_order.service_type == "Aluguel + Venda":
                        items = service_order.items.select_related("temporary_product").all()
                        all_items_sold = items.exists() and all(
                            item.temporary_product and item.temporary_product.venda
                            for item in items
                        )

                    if is_sale or all_items_sold:
                        finalizado_phase, _ = ServiceOrderPhase.objects.get_or_create(
                            name="FINALIZADO", defaults={"created_by": request.user}
                        )
                        service_order.service_order_phase = finalizado_phase
                        service_order.data_finalizado = timezone.localdate()
                        service_order.data_devolvido = timezone.now()
                    else:
                        service_order.service_order_phase = aguardando_devolucao_phase

                    _redeem_voucher_entries(
                        service_order, voucher_entries_to_redeem, request.user
                    )
                    service_order.save()
            except VoucherError as error:
                return Response({"error": error.message}, status=error.status_code)
            except _PickupRefused as refusal:
                return Response(refusal.body, status=status.HTTP_400_BAD_REQUEST)

            return Response(
                {
                    "success": True,
                    "message": "OS marcada como retirada com sucesso",
                    "data_retirado": service_order.data_retirado,
                    **_pending_balance_fields(service_order),
                }
            )

        except ServiceOrder.DoesNotExist:
            return Response(
                {"error": "Ordem de serviço não encontrada"},
                status=status.HTTP_404_NOT_FOUND,
            )
        except Http404:
            # Deixa o DRF responder 404; o except abaixo transformava em 500.
            raise
        except Exception as e:
            return Response(
                {"error": f"Erro ao marcar OS como retirada: {str(e)}"},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )


@extend_schema(
    tags=["service-orders"],
    summary="Marcar ordem de serviço como pronta para retirada",
    description="Marca uma ordem de serviço como pronta, movendo da fase EM_PRODUCAO para AGUARDANDO_RETIRADA",
    responses={
        200: {
            "description": "Ordem de serviço marcada como pronta",
            "type": "object",
            "properties": {
                "success": {"type": "boolean"},
                "message": {"type": "string"},
            },
        },
        404: {"description": "Ordem de serviço não encontrada"},
        400: {"description": "OS não pode ser marcada como pronta"},
        500: {"description": "Erro interno do servidor"},
    },
)
class ServiceOrderMarkReadyAPIView(APIView):
    permission_classes = [IsAuthenticated]
    serializer_class = ServiceOrderMarkRetrievedSerializer

    def post(self, request, order_id):
        """Marcar ordem de serviço como pronta para retirada"""
        try:
            service_order = get_object_or_404(ServiceOrder, id=order_id)

            # Verificar se a OS pode ser marcada como pronta
            if not service_order.service_order_phase:
                return Response(
                    {"error": "OS não possui fase definida."},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            # Verificar se está na fase EM_PRODUCAO
            if service_order.service_order_phase.name != "EM_PRODUCAO":
                return Response(
                    {
                        "error": "OS deve estar na fase EM_PRODUCAO para ser marcada como pronta."
                    },
                    status=status.HTTP_400_BAD_REQUEST,
                )

            # Buscar ou criar fase "AGUARDANDO_RETIRADA"
            aguardando_retirada_phase, created = (
                ServiceOrderPhase.objects.get_or_create(
                    name="AGUARDANDO_RETIRADA", defaults={"created_by": request.user}
                )
            )

            user_person = getattr(request.user, "person", None)
            is_admin = user_person and user_person.person_type.type == "ADMINISTRADOR"
            is_employee = (
                user_person
                and service_order.employee
                and user_person.id == service_order.employee.id
            )
            is_attendant = (
                user_person
                and service_order.attendant
                and user_person.id == service_order.attendant.id
            )

            if not (is_admin or is_employee or is_attendant):
                return Response(
                    {
                        "error": "Apenas o atendente responsável, recepcionista ou um administrador pode marcar uma OS como pronta."
                    },
                    status=status.HTTP_403_FORBIDDEN,
                )

            # Marcar como pronta (mover para AGUARDANDO_RETIRADA)
            service_order.service_order_phase = aguardando_retirada_phase
            service_order.save()

            return Response(
                {
                    "success": True,
                    "message": "OS marcada como pronta para retirada com sucesso",
                }
            )

        except ServiceOrder.DoesNotExist:
            return Response(
                {"error": "Ordem de serviço não encontrada"},
                status=status.HTTP_404_NOT_FOUND,
            )
        except Http404:
            # Deixa o DRF responder 404; o except abaixo transformava em 500.
            raise
        except Exception as e:
            return Response(
                {"error": f"Erro ao marcar OS como pronta: {str(e)}"},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )


@extend_schema(
    tags=["service-orders"],
    summary="Retornar ordem de serviço para pendente",
    description="Retorna uma ordem de serviço para a fase PENDENTE, permitindo reprocessamento",
    responses={
        200: {
            "description": "Ordem de serviço retornada para pendente",
            "type": "object",
            "properties": {
                "success": {"type": "boolean"},
                "message": {"type": "string"},
            },
        },
        404: {"description": "Ordem de serviço não encontrada"},
        400: {"description": "OS não pode ser retornada para pendente"},
        403: {"description": "Usuário não autorizado"},
        500: {"description": "Erro interno do servidor"},
    },
)
class ServiceOrderReturnToPendingAPIView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request, order_id):
        """Retornar ordem de serviço para pendente"""
        try:
            service_order = get_object_or_404(ServiceOrder, id=order_id)

            # Verificar se a OS possui fase definida
            if not service_order.service_order_phase:
                return Response(
                    {"error": "OS não possui fase definida."},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            # Verificar se já está na fase PENDENTE
            if service_order.service_order_phase.name == "PENDENTE":
                return Response(
                    {"error": "OS já está na fase PENDENTE."},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            # Verificar se está finalizada (não permitir retornar)
            if service_order.service_order_phase.name in ["FINALIZADO"]:
                return Response(
                    {"error": "OS finalizada não pode ser retornada para pendente."},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            # Buscar ou criar fase "PENDENTE"
            pendente_phase, created = (
                ServiceOrderPhase.objects.get_or_create(
                    name="PENDENTE", defaults={"created_by": request.user}
                )
            )

            user_person = getattr(request.user, "person", None)
            is_admin = user_person and user_person.person_type.type == "ADMINISTRADOR"
            is_employee = (
                user_person
                and service_order.employee
                and user_person.id == service_order.employee.id
            )
            is_attendant = (
                user_person
                and service_order.attendant
                and user_person.id == service_order.attendant.id
            )

            if not (is_admin or is_employee or is_attendant):
                return Response(
                    {
                        "error": "Apenas o atendente responsável, recepcionista ou um administrador pode retornar uma OS para pendente."
                    },
                    status=status.HTTP_403_FORBIDDEN,
                )

            # Registrar resgate se estava RECUSADA
            was_recusada = service_order.service_order_phase.name == "RECUSADA"
            # Cancelada já contou como venda no dia dela: não é resgate, não muda de dia.
            was_cancelled = service_order.service_order_phase.name == CANCELLED

            # Sair de CANCELADA anula o voucher do cliente e apaga a multa, como na
            # troca de fase (já só do administrador). Por aqui o atendente da OS
            # desfazia até o cancelamento feito pelo administrador.
            if was_cancelled and not is_admin:
                return Response({"error": MSG_UNDO_CANCEL_ADMIN_ONLY}, status=status.HTTP_403_FORBIDDEN)

            # Retornar para pendente
            service_order.service_order_phase = pendente_phase

            # Limpar campos de recusa/cancelamento
            service_order.data_recusa = None
            service_order.justification_refusal = None
            service_order.justification_reason = None
            service_order.date_canceled = None
            service_order.canceled_by = None

            if was_recusada:
                today = timezone.localdate()
                service_order.data_resgate = today
                # Ao resgatar, o atendimento passa a contar como uma venda do DIA ATUAL
                # para fins de Dashboard/Planilha (que filtram por order_date e payment date).
                service_order.order_date = today
                # Re-estampar os pagamentos sinal com a data de hoje, preservando hora
                if service_order.payment_details:
                    for entry in service_order.payment_details:
                        if entry.get("tipo") == "sinal":
                            old_data = entry.get("data", "")
                            time_part = old_data[10:] if len(old_data) > 10 else ""
                            entry["data"] = str(today) + time_part
                            # Re-estampado: a volta da migração 0037 não o devolve ao dia antigo.
                            entry.pop("data_original", None)

            with transaction.atomic():
                if was_cancelled:
                    undo_cancellation(service_order)
                service_order.save()

            return Response(
                {
                    "success": True,
                    "message": "OS retornada para pendente com sucesso",
                }
            )

        except ServiceOrder.DoesNotExist:
            return Response(
                {"error": "Ordem de serviço não encontrada"},
                status=status.HTTP_404_NOT_FOUND,
            )
        except CancellationError as error:
            return Response({"error": error.message}, status=error.status_code)
        except Http404:
            # Deixa o DRF responder 404; o except abaixo transformava em 500.
            raise
        except Exception as e:
            return Response(
                {"error": f"Erro ao retornar OS para pendente: {str(e)}"},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )


@extend_schema(
    tags=["service-orders"],
    summary="Dashboard de ordens de serviço - Relatório de Atendimentos",
    description="""
    Dashboard analítico completo estilo Looker com métricas de atendimentos.
    
    Retorna:
    - KPIs principais: Total Recebido, Total Vendido, Total de Atendimentos, Atendimentos Fechados, Taxa de Conversão
    - Tabela de Taxa de Conversão por Atendente
    - Tabela de Total Vendido por Atendente
    - Gráfico de Atendimentos por Tipo de Cliente (renter_role)
    - Gráfico de Atendimentos por Canal de Origem (came_from)
    
    Filtros disponíveis via query params:
    - data_inicio: Data inicial do período (YYYY-MM-DD)
    - data_fim: Data final do período (YYYY-MM-DD)
    - atendente_id: ID do atendente para filtrar
    - tipo_cliente: Tipo de cliente (PADRINHO, NOIVO, etc.)
    - forma_pagamento: Forma de pagamento
    - canal_origem: Canal de origem (INDICAÇÃO, FACEBOOK, etc.)
    """,
    parameters=[
        OpenApiParameter(
            name="data_inicio",
            type=OpenApiTypes.DATE,
            location=OpenApiParameter.QUERY,
            description="Data inicial do período (YYYY-MM-DD). Default: início do mês atual",
            required=False,
        ),
        OpenApiParameter(
            name="data_fim",
            type=OpenApiTypes.DATE,
            location=OpenApiParameter.QUERY,
            description="Data final do período (YYYY-MM-DD). Default: hoje",
            required=False,
        ),
        OpenApiParameter(
            name="atendente_id",
            type=OpenApiTypes.INT,
            location=OpenApiParameter.QUERY,
            description="ID do atendente para filtrar",
            required=False,
        ),
        OpenApiParameter(
            name="tipo_cliente",
            type=OpenApiTypes.STR,
            location=OpenApiParameter.QUERY,
            description="Tipo de cliente (renter_role) para filtrar",
            required=False,
        ),
        OpenApiParameter(
            name="forma_pagamento",
            type=OpenApiTypes.STR,
            location=OpenApiParameter.QUERY,
            description="Forma de pagamento para filtrar",
            required=False,
        ),
        OpenApiParameter(
            name="canal_origem",
            type=OpenApiTypes.STR,
            location=OpenApiParameter.QUERY,
            description="Canal de origem (came_from) para filtrar",
            required=False,
        ),
    ],
    responses={
        200: ServiceOrderDashboardResponseSerializer,
        500: {"description": "Erro interno do servidor"},
    },
)
class ServiceOrderDashboardAPIView(APIView):
    """
    Dashboard analítico completo estilo Looker - Relatório de Atendimentos
    
    Espelha o dashboard do Looker com:
    - Cards KPIs superiores
    - Tabelas de atendentes (conversão e vendas)
    - Gráficos por tipo de cliente e canal de origem
    """
    permission_classes = [IsAuthenticated]

    # Fases consideradas "fechadas/convertidas" (OS confirmadas)
    # Venda cancelada conta como fechada: o total dela já é só o valor retido.
    FASES_FECHADAS = SOLD_PHASES

    def get(self, request):
        """Dashboard analítico completo com métricas de ordens de serviço"""
        try:
            # Filtro ilegível é erro de quem chamou (400), não do servidor.
            try:
                filters = self._parse_filters(request)
            except ValueError as e:
                return Response({"error": str(e)}, status=status.HTTP_400_BAD_REQUEST)

            # Executar função de avanço de fases
            from .views import advance_service_order_phases
            advance_service_order_phases()

            # ========== PROCESSAR FILTROS ==========
            data_inicio, data_fim = filters["data_inicio"], filters["data_fim"]

            # Datas para cálculos de período
            today = timezone.localdate()
            week_start = today - timedelta(days=today.weekday())
            month_start = today.replace(day=1)
            in_10_days = today + timedelta(days=10)

            # ========== BUSCAR DADOS BASE ==========
            # Uma query traz as OS do período, da janela da série e da base do
            # comparativo; cada cálculo recorta a lista em memória.
            window_start, _ = series_window(data_inicio, data_fim)
            comparison_start = comparison_base(data_inicio, data_fim)["dates"][0]
            span_start = min(data_inicio, window_start, comparison_start)
            span_orders = list(self._get_base_queryset(filters, span_start))
            base_orders = [o for o in span_orders if data_inicio <= o.order_date <= data_fim]

            # Caixa por dia: um leitor do livro (iter_transactions) para KPIs, série,
            # comparativo e resultados, igual ao Financeiro e à Planilha.
            cash = self._received_by_day(filters)

            # ========== CALCULAR MÉTRICAS NOVAS (estilo Looker) ==========
            kpis = self._calculate_kpis(base_orders, filters, cash)
            atendentes_conversao = self._calculate_atendentes_taxa_conversao(base_orders)
            atendentes_vendido = self._calculate_atendentes_total_vendido(base_orders)
            grafico_tipo_cliente = self._calculate_grafico_tipo_cliente(base_orders)
            grafico_canal_origem = self._calculate_grafico_canal_origem(base_orders)
            grafico_aluguel_venda = self._calculate_grafico_aluguel_venda(base_orders)
            filtros_disponiveis = self._get_available_filters()

            # ========== CALCULAR MÉTRICAS LEGADAS (agenda e resultados) ==========
            status_metrics = self._calculate_status_metrics(today, in_10_days)
            resultados = self._calculate_financial_metrics(
                today, week_start, month_start, cash["todos"]
            )

            # ========== OS DO DIA (todas as OS de hoje por fase) ==========
            os_do_dia = self._calculate_os_do_dia(today)

            return Response(
                {
                    "status": 200,
                    "message": "Dados analíticos recuperados com sucesso",
                    "data": {
                        # Métricas novas (estilo Looker)
                        "kpis": kpis,
                        "atendentes_taxa_conversao": atendentes_conversao,
                        "atendentes_total_vendido": atendentes_vendido,
                        "grafico_tipo_cliente": grafico_tipo_cliente,
                        "grafico_canal_origem": grafico_canal_origem,
                        "grafico_aluguel_venda": grafico_aluguel_venda,
                        "motivos_nao_fechamento": reason_counts(base_orders, "RECUSADA"),
                        "motivos_cancelamento": reason_counts(base_orders, CANCELLED),
                        "serie_diaria": daily_series(
                            data_inicio, data_fim, span_orders, cash["filtrado"]
                        ),
                        "comparativo": comparison(
                            data_inicio, data_fim, span_orders, cash["filtrado"]
                        ),
                        "filtros_disponiveis": filtros_disponiveis,
                        "periodo": {
                            "data_inicio": data_inicio.isoformat(),
                            "data_fim": data_fim.isoformat(),
                        },
                        # Métricas legadas (agenda e resultados financeiros)
                        "status": status_metrics,
                        "resultados": resultados,
                        # OS do dia
                        "os_do_dia": os_do_dia,
                    },
                }
            )

        except Exception as e:
            import traceback
            traceback.print_exc()
            return Response(
                {"error": f"Erro ao gerar dashboard: {str(e)}"},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )

    def _parse_filters(self, request):
        """Parse query parameters para filtros"""
        today = timezone.localdate()
        month_start = today.replace(day=1)
        
        # Período
        data_inicio_str = request.query_params.get("data_inicio")
        data_fim_str = request.query_params.get("data_fim")
        
        if data_inicio_str:
            try:
                data_inicio = date.fromisoformat(data_inicio_str)
            except ValueError:
                data_inicio = month_start
        else:
            data_inicio = month_start
            
        if data_fim_str:
            try:
                data_fim = date.fromisoformat(data_fim_str)
            except ValueError:
                data_fim = today
        else:
            data_fim = today
        if data_inicio > data_fim:
            data_inicio, data_fim = data_fim, data_inicio

        # Outros filtros
        atendente_id = request.query_params.get("atendente_id")
        try:
            atendente_id = int(atendente_id) if atendente_id else None
        except ValueError:
            atendente_id = -1
        # id é bigint: fora da faixa o banco estoura em vez de não achar ninguém.
        if atendente_id is not None and not 0 < atendente_id < 2**63:
            raise ValueError("atendente_id inválido. Use o id numérico do atendente.")
        tipo_cliente = request.query_params.get("tipo_cliente")
        forma_pagamento = request.query_params.get("forma_pagamento")
        canal_origem = request.query_params.get("canal_origem")
        
        return {
            "data_inicio": data_inicio,
            "data_fim": data_fim,
            "atendente_id": atendente_id,
            "tipo_cliente": tipo_cliente.upper() if tipo_cliente else None,
            # Chave canônica: "Crédito", "CREDITO" e "credito" filtram igual.
            "forma_pagamento": normalize_payment_method(forma_pagamento) or None,
            "canal_origem": canal_origem.upper() if canal_origem else None,
        }

    def _order_matches(self, order, filters):
        """Filtros de atendente, tipo de cliente e canal, sobre a OS."""
        if filters["atendente_id"] and order.employee_id != filters["atendente_id"]:
            return False
        if filters["tipo_cliente"] and (order.renter_role or "").upper() != filters["tipo_cliente"]:
            return False
        if filters["canal_origem"] and (order.came_from or "").upper() != filters["canal_origem"]:
            return False
        return True

    def _get_base_queryset(self, filters, span_start=None):
        """OS de atendimento (não virtuais) de span_start até data_fim, com filtros.

        A forma de pagamento é filtrada em Python, pelo livro (order_payment_methods):
        o texto payment_method antigo não tem forma canônica confiável.
        """
        # renter fica fora do select_related: nenhum consumidor de base_orders
        # acessa a FK (renter_role é CharField da própria OS).
        qs = ServiceOrder.objects.filter(
            order_date__gte=span_start or filters["data_inicio"],
            order_date__lte=filters["data_fim"],
            is_virtual=False,
        ).select_related("service_order_phase", "employee", "justification_reason")
        
        # Aplicar filtros opcionais
        if filters["atendente_id"]:
            qs = qs.filter(employee_id=filters["atendente_id"])
            
        if filters["tipo_cliente"]:
            qs = qs.filter(renter_role__iexact=filters["tipo_cliente"])
            
        if filters["canal_origem"]:
            qs = qs.filter(came_from__iexact=filters["canal_origem"])

        method = filters["forma_pagamento"]
        if not method:
            return qs
        return (order for order in qs if method in order_payment_methods(order))

    def _received_by_day(self, filters):
        """Total recebido e voucher por dia ("AAAA-MM-DD" -> Decimal).

        `todos` ignora os filtros (bloco resultados); `filtrado` aplica atendente,
        tipo e canal à OS e a forma de pagamento ao lançamento. Voucher fica fora
        do recebido e vai para `voucher`.
        """
        orders = (
            payment_source_orders()
            .select_related("service_order_phase")
            .only(
                "advance_payment",
                "remaining_payment",
                "payment_details",
                "payment_method",
                "order_date",
                "data_devolvido",
                "employee_id",
                "renter_role",
                "came_from",
                "service_order_phase__name",
            )
        )
        todos, filtrado, voucher = {}, {}, {}
        method = filters["forma_pagamento"]
        for order in orders.iterator(chunk_size=2000):
            order_ok = self._order_matches(order, filters)
            for row in iter_transactions(order):
                day = row["date"]
                if not day:
                    continue
                non_cash = is_non_cash(row["method"])
                if not non_cash:
                    todos[day] = todos.get(day, Decimal("0")) + row["amount"]
                if not order_ok or (method and row["method"] != method):
                    continue
                target = voucher if non_cash else filtrado
                target[day] = target.get(day, Decimal("0")) + row["amount"]
        return {"todos": todos, "filtrado": filtrado, "voucher": voucher}

    @staticmethod
    def _sum_days(by_day, start, end):
        start_s, end_s = start.isoformat(), end.isoformat()
        return sum(
            (amount for day, amount in by_day.items() if start_s <= day <= end_s),
            Decimal("0"),
        )

    def _calculate_kpis(self, base_orders, filters, cash):
        """
        KPIs do período, pelas regras de metrics.py (as mesmas da Planilha):
        - total_recebido: lançamentos com data de pagamento no período, estorno
          negativo, voucher fora (vai em total_voucher_utilizado)
        - total_vendido / fechados: OS de fases vendidas, incluindo a cancelada
        - desfechos: fechados (sem canceladas), em aberto, não fechados, cancelados
        - ticket_medio*: fechadas não canceladas com total > 0
        """
        counts = order_kpis(base_orders)
        start, end = filters["data_inicio"], filters["data_fim"]
        return {
            "total_recebido": float(self._sum_days(cash["filtrado"], start, end)),
            "total_vendido": float(counts["total_vendido"]),
            "total_atendimentos": counts["total_atendimentos"],
            "atendimentos_fechados": counts["atendimentos_fechados"],
            "atendimentos_nao_fechados": counts["atendimentos_nao_fechados"],
            "taxa_conversao": counts["taxa_conversao"],
            "atendimentos_cancelados": counts["atendimentos_cancelados"],
            "atendimentos_em_aberto": counts["atendimentos_em_aberto"],
            "desfechos": counts["desfechos"],
            "total_voucher_utilizado": float(self._sum_days(cash["voucher"], start, end)),
            **ticket_medio(base_orders),
        }

    def _calculate_atendentes_taxa_conversao(self, base_orders):
        """
        Calcula taxa de conversão por atendente
        Ordenado por taxa de conversão (maior primeiro)

        Considera todos os employees que têm OS no período, independente do PersonType.
        O employee é quem está vinculado à OS como atendente responsável.

        O agrupamento é feito em memória sobre base_orders (com employee já
        carregado via select_related), eliminando o N+1 anterior (um
        Person.get + dois COUNT por atendente).
        """
        fases_fechadas = set(self.FASES_FECHADAS)

        stats = {}  # employee_id -> acumuladores
        for o in base_orders:
            if o.employee_id is None or o.employee is None:
                continue
            st = stats.get(o.employee_id)
            if st is None:
                st = {
                    "id": o.employee.id,
                    "nome": o.employee.name,
                    "num_atendimentos": 0,
                    "num_fechados": 0,
                }
                stats[o.employee_id] = st
            st["num_atendimentos"] += 1
            if o.service_order_phase and o.service_order_phase.name in fases_fechadas:
                st["num_fechados"] += 1

        result = []
        for st in stats.values():
            num = st["num_atendimentos"]
            taxa = round((st["num_fechados"] / num * 100) if num > 0 else 0, 2)
            result.append({
                "id": st["id"],
                "nome": st["nome"],
                "taxa_conversao": taxa,
                "num_atendimentos": num,
                "num_fechados": st["num_fechados"],
            })

        # Ordenar por taxa de conversão (maior primeiro)
        result.sort(key=lambda x: x["taxa_conversao"], reverse=True)

        return result

    def _calculate_atendentes_total_vendido(self, base_orders):
        """
        Calcula total vendido por atendente
        Ordenado por total vendido (maior primeiro)

        Considera todos os employees que têm OS fechadas no período, independente do PersonType.
        Agrupa em memória sobre base_orders (sem N+1).
        """
        fases_fechadas = set(self.FASES_FECHADAS)

        stats = {}  # employee_id -> acumuladores (apenas OS fechadas)
        for o in base_orders:
            if o.employee_id is None or o.employee is None:
                continue
            if not (o.service_order_phase and o.service_order_phase.name in fases_fechadas):
                continue
            st = stats.get(o.employee_id)
            if st is None:
                st = {
                    "id": o.employee.id,
                    "nome": o.employee.name,
                    "total_vendido": Decimal("0.00"),
                    "num_atendimentos": 0,
                }
                stats[o.employee_id] = st
            st["num_atendimentos"] += 1
            if o.total_value:
                st["total_vendido"] += o.total_value

        result = [
            {
                "id": st["id"],
                "nome": st["nome"],
                "total_vendido": float(st["total_vendido"]),
                "num_atendimentos": st["num_atendimentos"],
            }
            for st in stats.values()
        ]

        # Ordenar por total vendido (maior primeiro)
        result.sort(key=lambda x: x["total_vendido"], reverse=True)

        return result

    def _calculate_grafico_tipo_cliente(self, base_orders):
        """
        Calcula dados para gráfico de atendimentos por tipo de cliente (renter_role)
        Similar ao gráfico inferior esquerdo do Looker
        """
        fases_fechadas = set(self.FASES_FECHADAS)

        # Agrupar por renter_role
        tipo_counts = {}

        for order in base_orders:
            tipo = order.renter_role.upper() if order.renter_role else "NÃO INFORMADO"
            
            if tipo not in tipo_counts:
                tipo_counts[tipo] = {
                    "atendimentos_fechados": 0,
                    "total_vendido": Decimal("0.00"),
                }
            
            # Verificar se está fechado
            if order.service_order_phase and order.service_order_phase.name in fases_fechadas:
                tipo_counts[tipo]["atendimentos_fechados"] += 1
                if order.total_value:
                    tipo_counts[tipo]["total_vendido"] += order.total_value
        
        # Converter para lista ordenada
        result = []
        for tipo, dados in tipo_counts.items():
            result.append({
                "tipo": tipo,
                "atendimentos_fechados": dados["atendimentos_fechados"],
                "total_vendido": float(dados["total_vendido"]),
            })
        
        # Ordenar por atendimentos fechados (maior primeiro)
        result.sort(key=lambda x: x["atendimentos_fechados"], reverse=True)
        
        return result

    def _calculate_grafico_canal_origem(self, base_orders):
        """
        Calcula dados para gráfico de atendimentos por canal de origem (came_from)
        Similar ao gráfico inferior direito do Looker
        """
        fases_fechadas = set(self.FASES_FECHADAS)

        # Agrupar por canal
        canal_counts = {}

        for order in base_orders:
            canal = order.came_from.upper() if order.came_from else "NÃO INFORMADO"
            
            if canal not in canal_counts:
                canal_counts[canal] = {
                    "atendimentos": 0,
                    "atendimentos_fechados": 0,
                }
            
            canal_counts[canal]["atendimentos"] += 1
            
            # Verificar se está fechado
            if order.service_order_phase and order.service_order_phase.name in fases_fechadas:
                canal_counts[canal]["atendimentos_fechados"] += 1
        
        # Converter para lista ordenada
        result = []
        for canal, dados in canal_counts.items():
            result.append({
                "canal": canal,
                "atendimentos": dados["atendimentos"],
                "atendimentos_fechados": dados["atendimentos_fechados"],
            })
        
        # Ordenar por atendimentos (maior primeiro)
        result.sort(key=lambda x: x["atendimentos"], reverse=True)
        
        return result

    # Balde de cada service_type no gráfico; o que não está aqui vai para OUTROS.
    # Compra é venda (mesmo fluxo de retirada e a mesma regra do ticket de venda).
    TIPO_SERVICO_BALDE = {
        "Aluguel": "ALUGUEL",
        "Venda": "VENDA",
        "Compra": "VENDA",
        "Aluguel + Venda": "ALUGUEL_VENDA",
    }

    def _calculate_grafico_aluguel_venda(self, base_orders):
        """
        Valor, quantidade e média das OS fechadas por tipo de serviço.

        Toda OS fechada cai em exatamente um balde (ALUGUEL, VENDA, ALUGUEL_VENDA,
        OUTROS), para os baldes somarem total_vendido e atendimentos_fechados.
        """
        fases_fechadas = set(self.FASES_FECHADAS)
        tipo_counts = {}

        for order in base_orders:
            if not (order.service_order_phase and order.service_order_phase.name in fases_fechadas):
                continue
            tipo_key = self.TIPO_SERVICO_BALDE.get(order.service_type, "OUTROS")
            dados = tipo_counts.setdefault(tipo_key, {
                "tipo": tipo_key,
                "valor_total": Decimal("0.00"),
                "quantidade_os": 0,
                "valor_medio": Decimal("0.00"),
            })
            dados["valor_total"] += order.total_value or Decimal("0")
            dados["quantidade_os"] += 1

        result = []
        for dados in tipo_counts.values():
            dados["valor_medio"] = dados["valor_total"] / dados["quantidade_os"]
            dados["valor_total"] = float(dados["valor_total"])
            dados["valor_medio"] = float(dados["valor_medio"])
            result.append(dados)

        # Ordenar por valor total (maior primeiro)
        result.sort(key=lambda x: x["valor_total"], reverse=True)
        
        return result

    def _get_available_filters(self):
        """
        Retorna opções de filtros disponíveis para o frontend
        Busca atendentes a partir dos employees que têm OS, não pelo PersonType.
        """
        # Atendentes - buscar todos os employees distintos que têm OS.
        # Uma única query com JOIN em Person, em vez de um Person.get por id.
        atendentes = [
            {"id": pid, "nome": nome}
            for pid, nome in ServiceOrder.objects.exclude(employee__isnull=True)
            .values_list("employee_id", "employee__name")
            .distinct()
            if pid is not None
        ]

        # Ordenar atendentes por nome
        atendentes.sort(key=lambda x: x["nome"])
        
        # Tipos de cliente (valores únicos de renter_role)
        tipos_cliente = list(
            ServiceOrder.objects.exclude(renter_role__isnull=True)
            .exclude(renter_role="")
            .values_list("renter_role", flat=True)
            .distinct()
        )
        tipos_cliente = [t.upper() for t in tipos_cliente if t]
        tipos_cliente = sorted(list(set(tipos_cliente)))
        
        # Formas canônicas (chave aceita por forma_pagamento): o texto antigo de
        # payment_method gerava uma opção por grafia ("PIX", "pix, PIX").
        formas_pagamento = payment_method_options()
        
        # Canais de origem (valores únicos de came_from)
        canais_origem = list(
            ServiceOrder.objects.exclude(came_from__isnull=True)
            .exclude(came_from="")
            .values_list("came_from", flat=True)
            .distinct()
        )
        canais_origem = [c.upper() for c in canais_origem if c]
        canais_origem = sorted(list(set(canais_origem)))
        
        return {
            "atendentes": atendentes,
            "tipos_cliente": tipos_cliente,
            "formas_pagamento": formas_pagamento,
            "canais_origem": canais_origem,
            "canais_origem_ativos": list(ACTIVE_ORIGIN_VALUES),
        }

    def _calculate_status_metrics(self, today, in_10_days):
        """
        Calcula métricas de status e agenda (provas, retiradas, devoluções).

        Todas as contagens saem numa ÚNICA query com agregação condicional
        (Count + filter), em vez das ~16 idas ao banco da versão anterior.
        """
        from django.db.models import Count, Q

        # Fases ativas para contagem
        active_phases = [
            "PENDENTE",
            "EM_PRODUCAO",
            "AGUARDANDO_RETIRADA",
            "AGUARDANDO_DEVOLUCAO",
        ]

        q_active = Q(service_order_phase__name__in=active_phases)
        # Mesmas regras da aba ATRASADO e do esta_atrasada dos payloads (phases.py);
        # RECUSADA não é atraso e a flag gravada não é lida.
        q_real = Q(is_virtual=False)

        counts = ServiceOrder.objects.aggregate(
            # Não há regra de prova atrasada: só a fase legada ATRASADO conta.
            atraso_provas=Count(
                "id", filter=Q(service_order_phase__name="ATRASADO", prova_date__isnull=False)
            ),
            atraso_retiradas=Count("id", filter=q_real & late_pickup_q(today)),
            atraso_devolucoes=Count("id", filter=q_real & late_return_q(today)),
            # OS de hoje
            hoje_provas=Count("id", filter=q_active & Q(prova_date=today)),
            hoje_retiradas=Count("id", filter=q_active & Q(retirada_date=today)),
            hoje_devolucoes=Count("id", filter=q_active & Q(devolucao_date=today)),
            # OS próximos 10 dias
            prox_provas=Count(
                "id", filter=q_active & Q(prova_date__gt=today, prova_date__lte=in_10_days)
            ),
            prox_retiradas=Count(
                "id",
                filter=q_active & Q(retirada_date__gt=today, retirada_date__lte=in_10_days),
            ),
            prox_devolucoes=Count(
                "id",
                filter=q_active & Q(devolucao_date__gt=today, devolucao_date__lte=in_10_days),
            ),
        )

        return {
            "itens_em_atraso": self._late_items(today, q_real),
            "itens_hoje": self._today_items(today, q_active),
            "em_atraso": {
                "provas": counts["atraso_provas"],
                "retiradas": counts["atraso_retiradas"],
                "devolucoes": counts["atraso_devolucoes"],
            },
            "hoje": {
                "provas": counts["hoje_provas"],
                "retiradas": counts["hoje_retiradas"],
                "devolucoes": counts["hoje_devolucoes"],
            },
            "proximos_10_dias": {
                "provas": counts["prox_provas"],
                "retiradas": counts["prox_retiradas"],
                "devolucoes": counts["prox_devolucoes"],
            },
        }

    LATE_ITEMS_CAP = 50
    TODAY_ITEM_ORDER = ("prova", "retirada", "devolucao")

    @staticmethod
    def _client_label(order):
        if order.renter_id and order.renter:
            return order.renter.name
        return order.client_name or ""

    def _late_items(self, today, q_real):
        """Uma linha por OS atrasada, pela mesma regra das contagens em_atraso."""
        from django.db.models import Q

        late = ServiceOrder.objects.filter(
            q_real & (Q(late_pickup_q(today)) | Q(late_return_q(today)))
        ).select_related("renter", "employee", "service_order_phase", "event")
        items = []
        for order in late:
            due = late_due(order, today)
            if due is None or due[1] is None:
                continue
            tipo, due_date = due
            items.append({
                "id": order.id,
                "cliente": self._client_label(order),
                "tipo": tipo,
                "data_prevista": due_date.isoformat(),
                "dias_atraso": (today - due_date).days,
                "atendente": order.employee.name if order.employee else "",
            })
        items.sort(key=lambda item: (-item["dias_atraso"], item["cliente"]))
        # Lista limitada; as contagens em em_atraso nunca são.
        return items[: self.LATE_ITEMS_CAP]

    def _today_items(self, today, q_active):
        """Provas, retiradas e devoluções marcadas para hoje (regra de status.hoje)."""
        from django.db.models import Q

        orders = ServiceOrder.objects.filter(
            q_active & (Q(prova_date=today) | Q(retirada_date=today) | Q(devolucao_date=today))
        ).select_related("renter", "employee")
        items = []
        for order in orders:
            for tipo, day in (
                ("prova", order.prova_date),
                ("retirada", order.retirada_date),
                ("devolucao", order.devolucao_date),
            ):
                if day == today:
                    items.append({
                        "id": order.id,
                        "cliente": self._client_label(order),
                        "tipo": tipo,
                        "atendente": order.employee.name if order.employee else "",
                    })
        items.sort(key=lambda item: (self.TODAY_ITEM_ORDER.index(item["tipo"]), item["cliente"]))
        return items

    # Fases com lista própria em os_do_dia; qualquer outra (ou sem fase) vai em outras.
    OS_DO_DIA_LISTAS = (
        ("pendentes", "PENDENTE"),
        ("em_producao", "EM_PRODUCAO"),
        ("recusadas", "RECUSADA"),
        ("canceladas", CANCELLED),
        ("aguardando_retirada", "AGUARDANDO_RETIRADA"),
        ("aguardando_devolucao", "AGUARDANDO_DEVOLUCAO"),
        ("finalizadas", "FINALIZADO"),
    )

    def _calculate_os_do_dia(self, today):
        """Retorna resumo das OS do dia agrupadas por fase"""
        today_orders = (
            ServiceOrder.objects.filter(order_date=today, is_virtual=False)
            .select_related("renter", "employee", "service_order_phase")
        )

        phases_map = {}
        total = 0
        for order in today_orders:
            total += 1
            phase_name = order.service_order_phase.name if order.service_order_phase else "SEM_FASE"
            if phase_name not in phases_map:
                phases_map[phase_name] = []
            phases_map[phase_name].append({
                "id": order.id,
                "client_name": order.renter.name if order.renter else order.client_name or "",
                "total_value": float(order.total_value) if order.total_value else 0,
                "employee_name": order.employee.name if order.employee else "",
            })

        listed = {phase for _, phase in self.OS_DO_DIA_LISTAS}
        result = {key: phases_map.get(phase, []) for key, phase in self.OS_DO_DIA_LISTAS}
        result["outras"] = [
            item
            for phase, items in phases_map.items()
            if phase not in listed
            for item in items
        ]
        result.update({
            "total_pendentes": len(result["pendentes"]),
            "total_em_producao": len(result["em_producao"]),
            "total_recusadas": len(result["recusadas"]),
            "total_canceladas": len(result["canceladas"]),
            "total_do_dia": total,
        })
        return result

    def _calculate_financial_metrics(self, today, week_start, month_start, received_by_day):
        """Calcula métricas financeiras - dia, semana, mês"""
        # Fases consideradas como confirmadas (OS fechadas)
        confirmed_phases = list(self.FASES_FECHADAS)

        resultados = {
            "dia": {"total_pedidos": 0.00, "total_recebido": 0.00, "numero_pedidos": 0},
            "semana": {"total_pedidos": 0.00, "total_recebido": 0.00, "numero_pedidos": 0},
            "mes": {"total_pedidos": 0.00, "total_recebido": 0.00, "numero_pedidos": 0},
        }

        # Total de pedidos (dia/semana/mês) - apenas OS confirmadas, numa
        # ÚNICA query com agregação condicional (antes: 3 queries + soma em
        # Python). O filtro replica `if order.total_value:` — exclui NULL e 0.
        from django.db.models import Count, Q, Sum

        q_confirmada = Q(service_order_phase__name__in=confirmed_phases)
        q_com_valor = Q(total_value__isnull=False) & ~Q(total_value=0)
        q_dia = q_confirmada & q_com_valor & Q(order_date=today)
        q_semana = q_confirmada & q_com_valor & Q(
            order_date__gte=week_start, order_date__lte=today
        )
        q_mes = q_confirmada & q_com_valor & Q(
            order_date__gte=month_start, order_date__lte=today
        )

        pedidos = ServiceOrder.objects.aggregate(
            dia_total=Sum("total_value", filter=q_dia),
            dia_n=Count("id", filter=q_dia),
            semana_total=Sum("total_value", filter=q_semana),
            semana_n=Count("id", filter=q_semana),
            mes_total=Sum("total_value", filter=q_mes),
            mes_n=Count("id", filter=q_mes),
        )

        resultados["dia"]["total_pedidos"] = float(pedidos["dia_total"] or 0)
        resultados["dia"]["numero_pedidos"] = pedidos["dia_n"]
        resultados["semana"]["total_pedidos"] = float(pedidos["semana_total"] or 0)
        resultados["semana"]["numero_pedidos"] = pedidos["semana_n"]
        resultados["mes"]["total_pedidos"] = float(pedidos["mes_total"] or 0)
        resultados["mes"]["numero_pedidos"] = pedidos["mes_n"]

        # Recebido pela mesma regra dos KPIs (voucher fora, estorno negativo), sem
        # os filtros do painel: o bloco sempre mostra a loja inteira.
        periods = (("dia", today), ("semana", week_start), ("mes", month_start))
        for key, start in periods:
            resultados[key]["total_recebido"] = float(self._sum_days(received_by_day, start, today))

        return resultados


class ServiceOrderAttendantMetricsAPIView(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(
        tags=["service-orders"],
        summary="Métricas por atendente",
        description="Retorna métricas de performance e taxa de conversão por atendente",
        responses={
            200: {
                "description": "Métricas por atendente",
                "type": "object",
                "properties": {
                    "atendentes": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "atendente_id": {"type": "integer"},
                                "atendente_nome": {"type": "string"},
                                "dia": {"type": "object"},
                                "semana": {"type": "object"},
                                "mes": {"type": "object"},
                            },
                        },
                    }
                },
            },
            500: {"description": "Erro interno do servidor"},
        },
    )
    def get(self, request):
        """Métricas de performance por atendente"""
        try:
            from accounts.models import Person, PersonType

            today = timezone.localdate()
            week_start = today - timedelta(days=today.weekday())
            month_start = today.replace(day=1)

            # Buscar todos os atendentes
            atendente_type = PersonType.objects.filter(type="ATENDENTE").first()
            if not atendente_type:
                return Response({"atendentes": []})

            atendentes = Person.objects.filter(person_type=atendente_type)
            result_data = []

            for atendente in atendentes:
                atendente_data = {
                    "atendente_id": atendente.id,
                    "atendente_nome": atendente.name,
                    "dia": {},
                    "semana": {},
                    "mes": {},
                }

                for periodo, data_inicio in [
                    ("dia", today),
                    ("semana", week_start),
                    ("mes", month_start),
                ]:
                    # OS do atendente no período
                    orders = ServiceOrder.objects.filter(
                        employee=atendente,
                        order_date__gte=data_inicio,
                        order_date__lte=today,
                        is_virtual=False,
                    )

                    total_atendimentos = orders.count()
                    finalizados = orders.filter(
                        service_order_phase__name="FINALIZADO"
                    ).count()
                    cancelados = orders.filter(
                        service_order_phase__name="RECUSADA"
                    ).count()
                    em_andamento = orders.filter(
                        service_order_phase__name__in=[
                            "PENDENTE",
                            "EM_PRODUCAO",
                            "AGUARDANDO_RETIRADA",
                            "AGUARDANDO_DEVOLUCAO",
                        ]
                    ).count()

                    # Taxa de conversão
                    # Considera sucesso: OS que foram retiradas (AGUARDANDO_DEVOLUCAO),
                    # aguardando retirada (confirmadas), em produção ou finalizadas
                    # A venda cancelada também foi fechada (mesma regra do dashboard).
                    sucesso = orders.filter(
                        service_order_phase__name__in=SOLD_PHASES
                    ).count()
                    taxa_conversao = round(
                        (
                            (sucesso / total_atendimentos * 100)
                            if total_atendimentos > 0
                            else 0.0
                        ),
                        2,
                    )

                    # Valores financeiros
                    total_vendido = sum(
                        [
                            float(order.total_value)
                            for order in orders
                            if order.total_value
                        ]
                    )
                    total_recebido = sum(
                        [float(order.advance_payment or 0) for order in orders]
                    )

                    # Vendas (itens marcados como venda)
                    itens_venda = ServiceOrderItem.objects.filter(
                        service_order__employee=atendente,
                        service_order__order_date__gte=data_inicio,
                        service_order__order_date__lte=today,
                        temporary_product__isnull=False,
                        temporary_product__venda=True,
                    ).count()

                    # Canais de aquisição do atendente
                    canais = (
                        ServiceOrder.objects.filter(
                            employee=atendente,
                            order_date__gte=data_inicio,
                            order_date__lte=today,
                            came_from__isnull=False,
                        )
                        .values("came_from")
                        .annotate(total=models.Count("id"))
                        .order_by("-total")
                    )

                    canal_dict = {}
                    for canal_item in canais:
                        canal = canal_item["came_from"] or "NÃO INFORMADO"
                        total = canal_item["total"]
                        percentual = round(
                            (
                                (total / total_atendimentos * 100)
                                if total_atendimentos > 0
                                else 0.0
                            ),
                            2,
                        )
                        canal_dict[canal] = {"total": total, "percentual": percentual}

                    atendente_data[periodo] = {
                        "atendimentos": {
                            "total_atendimentos": total_atendimentos,
                            "finalizados": finalizados,
                            "cancelados": cancelados,
                            "em_andamento": em_andamento,
                        },
                        "conversao": {
                            "taxa_conversao": taxa_conversao,
                            "atendimentos_iniciados": total_atendimentos,
                            "concluidos_sucesso": sucesso,
                        },
                        "financeiro": {
                            "total_vendido": round(total_vendido, 2),
                            "total_recebido": round(total_recebido, 2),
                        },
                        "vendas": {"itens_vendidos": itens_venda},
                        "canais": canal_dict,
                    }

                result_data.append(atendente_data)

            return Response({"atendentes": result_data})

        except Exception as e:
            return Response(
                {"error": f"Erro ao gerar métricas por atendente: {str(e)}"},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )


@extend_schema(
    tags=["service-orders"],
    summary="Listar ordens de serviço por fase",
    description="Retorna a lista de ordens de serviço filtradas por fase específica com dados completos do cliente",
    responses={
        200: ServiceOrderListByPhaseSerializer(many=True),
        404: {"description": "Fase não encontrada"},
        500: {"description": "Erro interno do servidor"},
    },
)
class ServiceOrderListByPhaseAPIView(APIView):
    permission_classes = [IsAuthenticated]
    serializer_class = ServiceOrderListByPhaseSerializer

    def get(self, request, phase_name):
        """Listar ordens de serviço por fase com dados completos do cliente"""
        try:
            today = timezone.localdate()

            _refuse_orders_with_past_event(today)

            phase = ServiceOrderPhase.objects.filter(name__icontains=phase_name).first()
            if not phase:
                return Response(
                    {"error": "Fase não encontrada"}, status=status.HTTP_404_NOT_FOUND
                )

            # Mesmo filtro da V2 e da contagem por aba.
            orders = (
                orders_for_phase_tab(phase, today)
                .select_related(
                    "service_order_phase",
                    "renter",
                    "employee",
                    "attendant",
                    "renter__person_type",
                    "event",
                    "justification_reason",
                )
                .prefetch_related("items__temporary_product", "items__product")
            )

            if phase.name == "AGUARDANDO_RETIRADA":
                _sync_awaiting_pickup_late_flag(phase, today)

            data = []
            for order in orders:
                # Dados do cliente
                client_data = _build_order_client_data(order)

                # Dados da OS
                order_data = {
                    "id": order.id,
                    "total_value": order.total_value,
                    "advance_payment": order.advance_payment,
                    "remaining_payment": order.remaining_payment,
                    # Calculado: a flag gravada só é mantida em AGUARDANDO_RETIRADA.
                    "esta_atrasada": is_late(order, today),
                    "employee_name": order.employee.name if order.employee else "",
                    "attendant_name": order.attendant.name if order.attendant else "",
                    "order_date": order.order_date,
                    "prova_date": order.prova_date,
                    "retirada_date": order.retirada_date,
                    "devolucao_date": order.devolucao_date,
                    "production_date": order.production_date,
                    "data_recusa": order.data_recusa,
                    "data_finalizado": order.data_finalizado,
                    **_cancellation_fields(order),
                    "client": client_data,
                    "justification_refusal": order.justification_refusal,
                    "justification_reason": (
                        order.justification_reason.name
                        if order.justification_reason
                        else None
                    ),
                    "event_date": (
                        order.event.event_date.date()
                        if order.event
                        and order.event.event_date
                        and hasattr(order.event.event_date, "date")
                        else order.event.event_date if order.event else None
                    ),
                    "event_name": order.event.name if order.event else None,
                }

                order_data["justificativa_atraso"] = (
                    late_reason(order, today) if phase.name == "ATRASADO" else None
                )

                itens, acessorios = serialize_order_items(order)

                # Dados da ordem de serviço no formato esperado pelo frontend
                ordem_servico_data = {
                    "data_pedido": order.order_date,
                    "data_evento": (
                        order.event.event_date.date()
                        if order.event
                        and order.event.event_date
                        and hasattr(order.event.event_date, "date")
                        else order.event.event_date if order.event else None
                    ),
                    "data_retirada": order.retirada_date,
                    "data_devolucao": order.devolucao_date,
                    "modalidade": order.service_type or "Aluguel",
                    "itens": itens,
                    "acessorios": acessorios,
                    "pagamento": {
                        "total": float(order.total_value) if order.total_value else 0,
                        "sinal": (
                            float(order.advance_payment) if order.advance_payment else 0
                        ),
                        "restante": (
                            float(order.remaining_payment)
                            if order.remaining_payment
                            else 0
                        ),
                    },
                }

                # Adicionar dados completos ao response
                order_data.update({"ordem_servico": ordem_servico_data})

                data.append(order_data)

            return Response(data)

        except Exception as e:
            return Response(
                {"error": f"Erro ao listar OS: {str(e)}"},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )


@extend_schema(
    tags=["service-orders"],
    summary="Contagem de OS por aba",
    description="Retorna a quantidade de OS de cada aba da tela de ordens, com o mesmo filtro da listagem V2.",
    responses={200: OpenApiTypes.OBJECT},
)
class ServiceOrderPhaseCountsAPIView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        today = timezone.localdate()
        _refuse_orders_with_past_event(today)

        phases = {
            phase.name: phase
            for phase in ServiceOrderPhase.objects.filter(name__in=ORDER_TAB_PHASES)
        }
        return Response(
            {
                name: (
                    orders_for_phase_tab(phases[name], today).count()
                    if name in phases
                    else 0
                )
                for name in ORDER_TAB_PHASES
            }
        )


@extend_schema(
    tags=["service-orders"],
    summary="Listar ordens de serviço por fase (V2, paginado)",
    description=(
        "Retorna ordens de serviço filtradas por fase com paginação simples. "
        "Use query params `page` (1-based) e `page_size`. A resposta contém "
        "`count`, `page`, `page_size`, `total_pages` e `results` (lista de ordens no formato do V1)."
    ),
    parameters=[
        OpenApiParameter(
            name="page",
            type=OpenApiTypes.INT,
            location=OpenApiParameter.QUERY,
            description="Número da página (1-based)",
            required=False,
        ),
        OpenApiParameter(
            name="page_size",
            type=OpenApiTypes.INT,
            location=OpenApiParameter.QUERY,
            description="Número de itens por página",
            required=False,
        ),
        OpenApiParameter(
            name="start_date",
            type=OpenApiTypes.DATE,
            location=OpenApiParameter.QUERY,
            description="Filtrar ordens a partir desta data (inclusive) - formato YYYY-MM-DD",
            required=False,
        ),
        OpenApiParameter(
            name="end_date",
            type=OpenApiTypes.DATE,
            location=OpenApiParameter.QUERY,
            description="Filtrar ordens até esta data (inclusive) - formato YYYY-MM-DD",
            required=False,
        ),
        OpenApiParameter(
            name="search",
            type=OpenApiTypes.STR,
            location=OpenApiParameter.QUERY,
            description="Pesquisa livre (ILIKE) em id (quando numérico), nome do cliente, CPF, nome do evento, funcionário ou atendente",
            required=False,
        ),
        OpenApiParameter(
            name="ordering",
            type=OpenApiTypes.STR,
            location=OpenApiParameter.QUERY,
            description=(
                "Campo(s) para ordenacao. Use '-' para decrescente. "
                "Campos: order_date, prova_date, retirada_date, devolucao_date, "
                "total_value, remaining_payment, id, renter__name, event__event_date. "
                "Padrao: -order_date. Exemplo: ?ordering=-total_value,renter__name"
            ),
            required=False,
        ),
        OpenApiParameter(
            name="filter_date",
            type=OpenApiTypes.DATE,
            location=OpenApiParameter.QUERY,
            description=(
                "Filtra ordens por data especifica. O campo filtrado depende da fase: "
                "PENDENTE=order_date, EM_PRODUCAO=production_date, "
                "AGUARDANDO_RETIRADA=retirada_date, AGUARDANDO_DEVOLUCAO=devolucao_date, "
                "ATRASADO=devolucao_date, FINALIZADO=data_finalizado, RECUSADA=data_recusa, "
                "CANCELADA=data_cancelamento. "
                "Formato: YYYY-MM-DD"
            ),
            required=False,
        ),
    ],
    methods=["GET"],
    responses={
        200: {
            "type": "object",
            "description": "Objeto paginado contendo os resultados e metadados de paginação",
        },
        404: {"description": "Fase não encontrada"},
        500: {"description": "Erro interno do servidor"},
    },
    examples=[
        OpenApiExample(
            "Exemplo paginado (v2)",
            value={
                "count": 2,
                "page": 1,
                "page_size": 20,
                "total_pages": 1,
                "results": [
                    {
                        "id": 123,
                        "total_value": "150.00",
                        "advance_payment": "50.00",
                        "remaining_payment": "100.00",
                        "esta_atrasada": False,
                        "employee_name": "Fulano",
                        "attendant_name": "Beltrano",
                        "order_date": "2025-11-10",
                        "prova_date": None,
                        "retirada_date": None,
                        "devolucao_date": None,
                        "data_recusa": None,
                        "data_finalizado": None,
                        "client": {
                            "id": 1,
                            "name": "Cliente Exemplo",
                            "cpf": "00000000000",
                        },
                        "justification_refusal": None,
                    }
                ],
            },
            response_only=True,
            status_codes=["200"],
        )
    ],
)
class ServiceOrderListByPhaseV2APIView(APIView):
    """Versão V2 com paginação simples para a listagem por fase."""

    permission_classes = [IsAuthenticated]
    serializer_class = ServiceOrderListByPhaseSerializer

    def get(self, request, phase_name):
        try:
            # Params de paginação
            try:
                page = int(request.GET.get("page", 1))
            except (TypeError, ValueError):
                page = 1

            try:
                page_size = int(request.GET.get("page_size", 20))
            except (TypeError, ValueError):
                page_size = 20

            if page_size <= 0:
                page_size = 20
            page_size = min(page_size, MAX_PHASE_PAGE_SIZE)

            today = timezone.localdate()

            _refuse_orders_with_past_event(today)

            phase = ServiceOrderPhase.objects.filter(name__icontains=phase_name).first()
            if not phase:
                return Response(
                    {"error": "Fase não encontrada"}, status=status.HTTP_404_NOT_FOUND
                )

            if phase.name == "AGUARDANDO_RETIRADA":
                _sync_awaiting_pickup_late_flag(phase, today)

            orders_qs = (
                orders_for_phase_tab(phase, today)
                .select_related(
                    "service_order_phase",
                    "renter",
                    "employee",
                    "attendant",
                    "renter__person_type",
                    "event",
                    "justification_reason",
                )
                .prefetch_related(
                    "items__temporary_product",
                    "items__product",
                    models.Prefetch(
                        "renter__contacts",
                        queryset=PersonsContacts.objects.order_by("-date_created", "-id"),
                        to_attr="recent_contacts",
                    ),
                    models.Prefetch(
                        "renter__personsadresses_set",
                        queryset=PersonsAdresses.objects.select_related("city").order_by(
                            "-date_created", "-id"
                        ),
                        to_attr="recent_addresses",
                    ),
                )
            )

            # Aplicar filtros opcionais de data e pesquisa livre antes da paginação
            start_date = request.GET.get("start_date")
            end_date = request.GET.get("end_date")
            if start_date:
                try:
                    orders_qs = orders_qs.filter(order_date__gte=start_date)
                except Exception:
                    pass
            if end_date:
                try:
                    orders_qs = orders_qs.filter(order_date__lte=end_date)
                except Exception:
                    pass

            # Pesquisa livre (ILIKE) em campos principais
            search = request.GET.get("search")
            if search:
                search = search.strip()
                # Reuse Q and include contacts (phone/email) and product fields (temporary or real)
                q = (
                    models.Q(renter__name__icontains=search)
                    | models.Q(renter__cpf__icontains=search)
                    | models.Q(event__name__icontains=search)
                    | models.Q(employee__name__icontains=search)
                    | models.Q(attendant__name__icontains=search)
                    | models.Q(renter__contacts__phone__icontains=search)
                    | models.Q(renter__contacts__email__icontains=search)
                    | models.Q(items__temporary_product__description__icontains=search)
                    | models.Q(items__temporary_product__extras__icontains=search)
                    | models.Q(items__temporary_product__brand__icontains=search)
                    | models.Q(items__product__nome_produto__icontains=search)
                    | models.Q(items__product__marca__icontains=search)
                )
                if search.isdigit():
                    try:
                        q |= models.Q(id=int(search))
                    except Exception:
                        pass

                # Use distinct to avoid duplicate ServiceOrder rows due to joins
                orders_qs = orders_qs.filter(q).distinct()

            # Filtro por data especifica (campo depende da fase)
            filter_date = request.GET.get("filter_date")
            if filter_date:
                try:
                    filter_date = date.fromisoformat(filter_date)
                except ValueError:
                    return Response(
                        {"error": "filter_date inválida. Use AAAA-MM-DD."},
                        status=status.HTTP_400_BAD_REQUEST,
                    )
                date_field_map = {
                    'PENDENTE': 'order_date',
                    'EM_PRODUCAO': 'production_date',
                    'AGUARDANDO_RETIRADA': 'retirada_date',
                    'AGUARDANDO_DEVOLUCAO': 'devolucao_date',
                    # A aba ATRASADO é de devolução vencida.
                    'ATRASADO': 'devolucao_date',
                    'FINALIZADO': 'data_finalizado',
                    'RECUSADA': 'data_recusa',
                    CANCELLED: 'data_cancelamento',
                }
                date_field = date_field_map.get(phase_name)
                if date_field:
                    orders_qs = orders_qs.filter(**{date_field: filter_date})

            # Ordenacao
            ordering_param = request.GET.get("ordering", "-order_date")
            ALLOWED_ORDERING_FIELDS = {
                'order_date', 'prova_date', 'retirada_date', 'devolucao_date',
                'production_date', 'data_finalizado', 'total_value',
                'remaining_payment', 'id', 'renter__name', 'event__event_date',
            }

            ordering_fields = []
            for field in ordering_param.split(','):
                field = field.strip()
                field_name = field.lstrip('-')
                if field_name in ALLOWED_ORDERING_FIELDS:
                    ordering_fields.append(field)

            if not ordering_fields:
                ordering_fields = ['-order_date']
            # Desempate por id: sem ele, OS com a mesma data trocam de página entre chamadas
            if not any(field.lstrip('-') == 'id' for field in ordering_fields):
                ordering_fields.append('-id')
            orders_qs = orders_qs.order_by(*ordering_fields)

            # Paginação
            paginator = Paginator(orders_qs, page_size)
            try:
                page_obj = paginator.page(page)
            except EmptyPage:
                return Response({"error": "Página não encontrada"}, status=404)

            results = []
            for order in page_obj.object_list:
                # Reaproveitar construção do payload igual ao V1
                client_data = _build_order_client_data(order)

                order_data = {
                    "id": order.id,
                    "total_value": order.total_value,
                    "advance_payment": order.advance_payment,
                    "remaining_payment": order.remaining_payment,
                    # Calculado: a flag gravada só é mantida em AGUARDANDO_RETIRADA.
                    "esta_atrasada": is_late(order, today),
                    "renter_role": order.renter_role,
                    "employee_name": order.employee.name if order.employee else "",
                    "order_date": order.order_date,
                    # Dia do atendimento (o que a aba mostra) e o carimbo de criação.
                    "data_atendimento": order.order_date,
                    "date_created": order.date_created,
                    "prova_date": order.prova_date,
                    "retirada_date": order.retirada_date,
                    "devolucao_date": order.devolucao_date,
                    "production_date": order.production_date,
                    "data_recusa": order.data_recusa,
                    "data_finalizado": order.data_finalizado,
                    **_cancellation_fields(order),
                    "client": client_data,
                    "justification_refusal": order.justification_refusal,
                    "justification_reason": (
                        order.justification_reason.name
                        if order.justification_reason
                        else None
                    ),
                    "event_date": (
                        order.event.event_date.date()
                        if order.event
                        and order.event.event_date
                        and hasattr(order.event.event_date, "date")
                        else order.event.event_date if order.event else None
                    ),
                    "event_name": order.event.name if order.event else None,
                }

                order_data["justificativa_atraso"] = (
                    late_reason(order, today) if phase.name == "ATRASADO" else None
                )

                itens, acessorios = serialize_order_items(order)

                ordem_servico_data = {
                    "data_pedido": order.order_date,
                    "data_evento": (
                        order.event.event_date.date()
                        if order.event
                        and order.event.event_date
                        and hasattr(order.event.event_date, "date")
                        else order.event.event_date if order.event else None
                    ),
                    "data_retirada": order.retirada_date,
                    "data_devolucao": order.devolucao_date,
                    "modalidade": order.service_type or "Aluguel",
                    "itens": itens,
                    "acessorios": acessorios,
                    "pagamento": {
                        "total": float(order.total_value) if order.total_value else 0,
                        "sinal": (
                            float(order.advance_payment) if order.advance_payment else 0
                        ),
                        "restante": (
                            float(order.remaining_payment)
                            if order.remaining_payment
                            else 0
                        ),
                        "forma_pagamento": order.payment_method or "",
                    },
                }

                order_data.update({"ordem_servico": ordem_servico_data})
                results.append(order_data)

            response = {
                "count": paginator.count,
                "page": page,
                "page_size": page_size,
                "total_pages": paginator.num_pages,
                "ordering": ordering_fields if ordering_fields else ['-order_date'],
                "results": results,
            }

            return Response(response)

        except Exception as e:
            return Response(
                {"error": f"Erro ao listar OS (v2): {str(e)}"},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )


@extend_schema(
    tags=["service-orders"],
    summary="Criar OS virtual para lançamento de pagamento",
    description="Cria uma OS virtual apenas para registro de pagamento. Não aparece em listagens de fases ou histórico, apenas no endpoint de finanças.",
    request=VirtualServiceOrderCreateSerializer,
    responses={
        201: {"description": "OS virtual criada com sucesso"},
        400: {"description": "Dados inválidos"},
        404: {"description": "Cliente não encontrado"},
        500: {"description": "Erro interno do servidor"},
    },
    examples=[
        OpenApiExample(
            "Exemplo de requisição",
            value={
                "renter_id": 123,
                "total_value": "500.00",
                "sinal": {
                    "amount": "200.00",
                    "forma_pagamento": "pix",
                    "data": "2025-11-10T10:00:00"
                },
                "restante": {
                    "amount": "300.00",
                    "forma_pagamento": "debito",
                    "data": "2025-11-15T14:30:00"
                },
                "observations": "Pagamento retroativo"
            },
            request_only=True,
        )
    ],
)
class VirtualServiceOrderCreateAPIView(APIView):
    permission_classes = [IsAuthenticated]
    serializer_class = VirtualServiceOrderCreateSerializer

    def post(self, request):
        """Criar OS virtual para lançamento de pagamento"""
        try:
            serializer = self.serializer_class(data=request.data)
            if not serializer.is_valid():
                return _invalid_payload(serializer.errors)
            data = serializer.validated_data

            renter = None
            client_name = data.get("client_name")
            renter_id = data.get("renter_id")

            # Validate: exactly one of renter_id or client_name must be provided
            if renter_id and client_name:
                return Response(
                    {"error": "Forneça renter_id ou client_name, não ambos"},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            if not renter_id and not client_name:
                return Response(
                    {"error": "É necessário fornecer renter_id ou client_name"},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            if renter_id:
                try:
                    renter = Person.objects.get(id=renter_id)
                    client_name = None  # Clear client_name if using registered client
                except Person.DoesNotExist:
                    return Response(
                        {"error": "Cliente não encontrado"},
                        status=status.HTTP_404_NOT_FOUND,
                    )

            payment_details = []
            # Estorno = dinheiro saindo: fica positivo no livro (tipo="estorno"),
            # mas advance_payment cai, para o Financeiro somar negativo (item #5).
            for tipo in ("sinal", "restante", "indenizacao", "estorno"):
                item = data.get(tipo)
                if not item:
                    continue
                payment_details.append(build_payment_entry(
                    Decimal(str(item["amount"])),
                    item["forma_pagamento"],
                    tipo,
                    data=item.get("data"),
                    parcelas=item.get("parcelas"),
                ))

            service_order = ServiceOrder.objects.create(
                renter=renter,
                client_name=client_name,
                # Dia de São Paulo: timezone.now().date() é o dia UTC (vira às 21h).
                order_date=timezone.localdate(),
                total_value=data["total_value"],
                advance_payment=recompute_advance_payment(payment_details),
                payment_details=payment_details,
                payment_method=payment_methods_string(payment_details),
                observations=data.get("observations", ""),
                is_virtual=True,
                created_by=request.user,
            )

            return Response(
                {
                    "success": True,
                    "message": "OS virtual criada com sucesso",
                    "service_order_id": service_order.id,
                },
                status=status.HTTP_201_CREATED,
            )

        except Exception as e:
            return Response(
                {"error": f"Erro ao criar OS virtual: {str(e)}"},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )


class VirtualServiceOrderDeleteAPIView(APIView):
    permission_classes = [IsAuthenticated]

    def delete(self, request, order_id):
        """Delete a virtual service order - admin only"""
        user_person = getattr(request.user, "person", None)
        is_admin = user_person and user_person.person_type.type == "ADMINISTRADOR"

        if not is_admin:
            return Response(
                {"error": "Apenas administradores podem excluir lançamentos."},
                status=status.HTTP_403_FORBIDDEN,
            )

        service_order = get_object_or_404(ServiceOrder, id=order_id)

        if not service_order.is_virtual:
            return Response(
                {"error": "Esta OS não é virtual. Use /api/v1/service-orders/<id>/ para excluir."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if _has_voucher_usages(service_order):
            return Response(
                {"error": VOUCHER_USAGE_DELETE_ERROR}, status=status.HTTP_400_BAD_REQUEST
            )

        service_order.delete()

        return Response(
            {"success": True, "message": f"Lançamento #{order_id} excluído com sucesso."},
            status=status.HTTP_200_OK,
        )


@extend_schema(
    tags=["service-orders"],
    summary="Resumo financeiro - transações por forma de pagamento",
    description=(
        "Retorna resumo financeiro com uma linha por lançamento do livro de pagamentos "
        "(OS antigas sem livro geram linhas de sinal/restante sem entry_id). "
        "Forma de pagamento canônica (pix, dinheiro, credito, debito, transferencia, "
        "link, voucher; nao_informado quando vazia), data e hora no relógio de São Paulo "
        "(hora nula quando o lançamento só tem a data). `start_date`/`end_date` "
        "(YYYY-MM-DD) filtram pela data do pagamento; `payment_method=pix,credito` filtra "
        "linhas, total_amount e contagens, mas totals_by_method cobre o período inteiro."
    ),
    parameters=[
        OpenApiParameter(
            name="start_date",
            type=OpenApiTypes.DATE,
            location=OpenApiParameter.QUERY,
            description="Filtrar ordens a partir desta data (inclusive)",
            required=False,
        ),
        OpenApiParameter(
            name="end_date",
            type=OpenApiTypes.DATE,
            location=OpenApiParameter.QUERY,
            description="Filtrar ordens até esta data (inclusive)",
            required=False,
        ),
        OpenApiParameter(
            name="payment_method",
            type=OpenApiTypes.STR,
            location=OpenApiParameter.QUERY,
            description="Formas separadas por vírgula (ex.: pix,credito); aceita grafias livres",
            required=False,
        ),
    ],
    responses={200: ServiceOrderFinanceSummarySerializer},
    examples=[
        OpenApiExample(
            "Exemplo de resposta",
            value={
                "total_transactions": 3,
                "total_amount": "450.00",
                "transactions": [
                    {
                        "order_id": 123,
                        "transaction_type": "sinal",
                        "amount": "150.00",
                        "payment_method": "debito",
                        "date": "2025-11-10",
                    },
                    {
                        "order_id": 123,
                        "transaction_type": "sinal",
                        "amount": "150.00",
                        "payment_method": "pix",
                        "date": "2025-11-10",
                    },
                    {
                        "order_id": 123,
                        "transaction_type": "restante",
                        "amount": "150.00",
                        "payment_method": "pix",
                        "date": "2025-11-12",
                    },
                ],
                "totals_by_method": {"debito": "150.00", "pix": "300.00"},
            },
            response_only=True,
            status_codes=["200"],
        )
    ],
)
class ServiceOrderFinanceSummaryAPIView(APIView):
    permission_classes = [IsAuthenticated]
    serializer_class = ServiceOrderFinanceSummarySerializer

    def get(self, request):
        """Retorna total de transações e forma de pagamento de cada uma"""

        start_date = request.GET.get("start_date")
        end_date = request.GET.get("end_date")

        # Paginação
        try:
            page = int(request.GET.get("page", 1))
        except ValueError:
            page = 1
        if page <= 0:
            page = 1

        try:
            page_size = int(request.GET.get("page_size", 50))
        except ValueError:
            page_size = 50
        if page_size <= 0:
            page_size = 50

        # Só OS que podem gerar transação, e só as colunas usadas abaixo.
        # order_by("id") mantém estável a ordem de empates entre uma página e outra.
        orders = (
            payment_source_orders()
            .select_related("service_order_phase", "renter")
            .only(
                "advance_payment",
                "remaining_payment",
                "payment_details",
                "payment_method",
                "order_date",
                "data_devolvido",
                "is_virtual",
                "client_name",
                "observations",
                "service_order_phase__name",
                "renter__name",
            )
            .order_by("id")
        )

        # O período filtra pela data do pagamento (no relógio de São Paulo), não
        # pela data da OS.
        method_filter = []
        for raw in request.GET.get("payment_method", "").split(","):
            method = normalize_payment_method(raw)
            if method and method not in method_filter:
                method_filter.append(method)

        transactions = []
        total_amount = Decimal("0")
        total_voucher = Decimal("0")
        totals_by_method = {}

        # Cancelamento preserva caixa (item #12): we INTENTIONALLY do NOT exclude
        # RECUSADA orders here — the money was collected and must show in Financeiro.
        # Only the planilha's total_vendido/total_os metrics exclude RECUSADA.

        for order in orders.iterator(chunk_size=2000):
            client_name = order.renter.name if order.renter else order.client_name
            phase_name = (
                order.service_order_phase.name if order.service_order_phase else None
            )
            for row in iter_transactions(order):
                if start_date and row["date"] < start_date:
                    continue
                if end_date and row["date"] > end_date:
                    continue
                # totals_by_method cobre o período inteiro, para a tela mostrar o
                # total de cada forma mesmo com o filtro de forma ligado.
                totals_by_method[row["method"]] = (
                    totals_by_method.get(row["method"], Decimal("0")) + row["amount"]
                )
                if method_filter and row["method"] not in method_filter:
                    continue
                transactions.append({
                    "order_id": order.id,
                    "entry_id": row["entry_id"],
                    "transaction_type": row["tipo"],
                    "amount": row["amount"],
                    "payment_method": row["method"],
                    "payment_method_label": payment_method_label(row["method"]),
                    "parcelas": row["parcelas"],
                    "date": row["date"],
                    "time": row["time"],
                    "is_virtual": order.is_virtual,
                    "client_name": client_name,
                    "description": order.observations,
                    "phase": phase_name,
                    "is_non_cash": is_non_cash(row["method"]),
                    "order_cancelled": phase_name == CANCELLED,
                })
                # Voucher não é dinheiro entrando: fica fora do total e vai à parte.
                if is_non_cash(row["method"]):
                    total_voucher += row["amount"]
                else:
                    total_amount += row["amount"]

        # Mais recente primeiro; linha sem hora fica depois das com hora do mesmo dia.
        def _sort_key(t):
            return (t["date"] or "", t["time"] or "")

        transactions.sort(key=_sort_key, reverse=True)

        # Aplicar paginação às transações
        total_transactions = len(transactions)
        total_pages = (total_transactions + page_size - 1) // page_size if page_size > 0 else 1

        start_idx = (page - 1) * page_size
        end_idx = start_idx + page_size
        paginated_transactions = transactions[start_idx:end_idx]

        summary = {
            "count": total_transactions,
            "page": page,
            "page_size": page_size,
            "total_pages": total_pages,
            "total_transactions": total_transactions,
            "total_amount": total_amount,
            "total_voucher": total_voucher,
            "transactions": paginated_transactions,
            "totals_by_method": totals_by_method,
            "applied_filters": {
                "start_date": start_date,
                "end_date": end_date,
                "payment_method": method_filter,
            },
        }

        return Response(summary)


class ServiceOrderRefundAPIView(APIView):
    """Lançar estorno em uma ordem de serviço (admin only)"""

    permission_classes = [IsAuthenticated]

    def post(self, request, order_id):
        try:
            service_order = get_object_or_404(ServiceOrder, id=order_id)

            user_person = getattr(request.user, "person", None)
            is_admin = user_person and user_person.person_type.type == "ADMINISTRADOR"
            if not is_admin:
                return Response(
                    {"error": "Apenas administradores podem lançar estornos."},
                    status=status.HTTP_403_FORBIDDEN,
                )
            if is_cancelled(service_order):
                return _cancelled_money_response()

            amount = request.data.get("amount")
            forma_pagamento = request.data.get("forma_pagamento", "")
            motivo = request.data.get("motivo", "")
            data_pagamento = request.data.get("data")

            # Decimal("abc") dentro do try/except Exception virava 500.
            refund_amount = parse_positive_amount(amount)
            if refund_amount is None:
                return Response(
                    {"error": "Valor do estorno deve ser maior que zero."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            try:
                parcelas = parse_parcelas(request.data.get("parcelas"))
            except PaymentLedgerError as error:
                return Response({"error": str(error)}, status=status.HTTP_400_BAD_REQUEST)
            if data_pagamento not in (None, "") and not is_readable_payment_date(data_pagamento):
                return Response(
                    {"error": PAYMENT_DATE_ERROR}, status=status.HTTP_400_BAD_REQUEST
                )

            entry = build_payment_entry(
                float(refund_amount),
                forma_pagamento,
                "estorno",
                data=data_pagamento,
                motivo=motivo,
                parcelas=parcelas,
            )
            try:
                with transaction.atomic():
                    # Trava a OS: um cancelamento ao mesmo tempo não escapa da regra.
                    service_order = ServiceOrder.objects.select_for_update().get(
                        id=service_order.id
                    )
                    if is_cancelled(service_order):
                        raise _CancelledOrderMoney
                    service_order.payment_details = (
                        ledger_for_new_entries(service_order) + [entry]
                    )
                    service_order.payment_method = append_methods(
                        service_order.payment_method, [entry]
                    )
                    service_order.advance_payment = (
                        service_order.advance_payment or Decimal("0")
                    ) - refund_amount
                    service_order.save()
            except _CancelledOrderMoney:
                return _cancelled_money_response()

            return Response(
                {
                    "success": True,
                    "message": "Estorno lançado com sucesso",
                    "refund_amount": float(refund_amount),
                    "new_advance_payment": float(service_order.advance_payment),
                    "new_remaining_payment": float(service_order.remaining_payment),
                }
            )

        except Http404:
            # Deixa o DRF responder 404; o except abaixo transformava em 500.
            raise
        except Exception as e:
            return Response(
                {"error": f"Erro ao lançar estorno: {str(e)}"},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )


class ServiceOrderAddPaymentAPIView(APIView):
    """Adicionar pagamento parcial sem mudar fase da OS"""

    permission_classes = [IsAuthenticated]

    def post(self, request, order_id):
        try:
            service_order = get_object_or_404(ServiceOrder, id=order_id)
            if is_cancelled(service_order):
                return _cancelled_money_response()

            payments = request.data.get("payments", [])
            if not payments or not isinstance(payments, list):
                return Response(
                    {"error": "Lista de pagamentos é obrigatória."},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            total_added = Decimal("0")
            new_entries = []

            # Valida tudo antes de gravar: um item ruim não deixa metade lançada.
            for pag in payments:
                if not isinstance(pag, dict):
                    return Response(
                        {"error": "Cada pagamento deve ser um objeto com valor e forma de pagamento."},
                        status=status.HTTP_400_BAD_REQUEST,
                    )
                forma = pag.get("forma_pagamento", "")
                data_pagamento = pag.get("data")

                pag_amount = parse_positive_amount(pag.get("amount"))
                if pag_amount is None:
                    return Response(
                        {"error": "Cada pagamento deve ter valor maior que zero."},
                        status=status.HTTP_400_BAD_REQUEST,
                    )
                try:
                    parcelas = parse_parcelas(pag.get("parcelas"))
                except PaymentLedgerError as error:
                    return Response(
                        {"error": str(error)}, status=status.HTTP_400_BAD_REQUEST
                    )
                if data_pagamento not in (None, "") and not is_readable_payment_date(
                    data_pagamento
                ):
                    return Response(
                        {"error": PAYMENT_DATE_ERROR}, status=status.HTTP_400_BAD_REQUEST
                    )

                voucher_id, voucher_error = _payment_voucher_id(forma, pag.get("voucher_id"))
                if voucher_error:
                    return Response(
                        {"error": voucher_error}, status=status.HTTP_400_BAD_REQUEST
                    )

                # Estorno e indenização têm rota e regra próprias (refund/, virtual):
                # aqui só entra dinheiro do próprio aluguel.
                raw_tipo = pag.get("tipo")
                tipo = raw_tipo.strip().lower() if isinstance(raw_tipo, str) else raw_tipo
                if tipo in (None, ""):
                    tipo = "parcial"
                if tipo not in ADD_PAYMENT_TIPOS:
                    return Response(
                        {"error": ADD_PAYMENT_TIPO_ERROR}, status=status.HTTP_400_BAD_REQUEST
                    )

                total_added += pag_amount
                new_entries.append(build_payment_entry(
                    float(pag_amount),
                    forma,
                    tipo,
                    data=data_pagamento,
                    parcelas=parcelas,
                    voucher_id=voucher_id,
                ))

            try:
                with transaction.atomic():
                    # Trava a OS: dois lançamentos simultâneos não perdem um ao outro.
                    service_order = ServiceOrder.objects.select_for_update().get(
                        id=service_order.id
                    )
                    if is_cancelled(service_order):
                        raise _CancelledOrderMoney
                    _redeem_voucher_entries(service_order, new_entries, request.user)
                    service_order.payment_details = (
                        ledger_for_new_entries(service_order) + new_entries
                    )
                    service_order.advance_payment = (
                        service_order.advance_payment or Decimal("0")
                    ) + total_added
                    service_order.payment_method = append_methods(
                        service_order.payment_method, new_entries
                    )
                    service_order.save()
            except VoucherError as error:
                return Response({"error": error.message}, status=error.status_code)
            except _CancelledOrderMoney:
                return _cancelled_money_response()

            return Response(
                {
                    "success": True,
                    "message": "Pagamento adicionado com sucesso",
                    "total_added": float(total_added),
                    "new_advance_payment": float(service_order.advance_payment),
                    "new_remaining_payment": float(service_order.remaining_payment),
                }
            )

        except Http404:
            # Deixa o DRF responder 404; o except abaixo transformava em 500.
            raise
        except Exception as e:
            return Response(
                {"error": f"Erro ao adicionar pagamento: {str(e)}"},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )


class ServiceOrderPaymentEntryAPIView(APIView):
    """Edit or remove a single entry in payment_details (admin only).

    payment_details has no FK relation; entries are addressed by the stable
    UUID injected via _build_payment_entry / migration 0033. After any change
    advance_payment is recomputed from the surviving entries so the OS totals
    can never drift away from the underlying ledger.
    """

    permission_classes = [IsAuthenticated]

    def _require_admin(self, request):
        person = getattr(request.user, "person", None)
        is_admin = person and person.person_type and person.person_type.type == "ADMINISTRADOR"
        if not is_admin:
            return Response(
                {"error": "Apenas administradores podem editar pagamentos."},
                status=status.HTTP_403_FORBIDDEN,
            )
        return None

    def _find_entry(self, service_order, entry_id):
        details = service_order.payment_details or []
        for idx, entry in enumerate(details):
            if isinstance(entry, dict) and str(entry.get("id")) == str(entry_id):
                return idx, entry, details
        return None, None, details

    def _persist(self, service_order, details):
        service_order.payment_details = details
        service_order.advance_payment = recompute_advance_payment(details)
        service_order.payment_method = payment_methods_string(details)
        service_order.save()

    @staticmethod
    def _patched_data(entry, raw):
        """Nova data do lançamento; None quando não muda.

        O diálogo de edição só tem campo de data: reenviar o mesmo dia mantém a
        hora gravada, em vez de jogar o pagamento para meia-noite.
        """
        stored_day, _ = entry_local_date_time(entry)
        new_value = normalize_payment_timestamp(raw)
        new_day, new_time = entry_local_date_time({"data": new_value})
        if new_time is None and new_day == stored_day:
            return None
        return new_value

    @staticmethod
    def _voucher_patch_error(entry, data):
        """Mensagem quando o PATCH mexeria no saldo de um voucher; None se pode.

        O lançamento de voucher espelha um uso gravado no voucher: mudar valor,
        forma ou tipo aqui deixaria o saldo errado. Para corrigir, apaga-se o
        lançamento (o saldo volta) e lança-se de novo.
        """
        if entry.get("voucher_id"):
            changes_amount = "amount" in data and to_amount(data.get("amount")) != to_amount(
                entry.get("amount")
            )
            changes_method = (
                "forma_pagamento" in data
                and normalize_payment_method(data.get("forma_pagamento")) != "voucher"
            )
            changes_type = "tipo" in data and data.get("tipo") != entry.get("tipo")
            if changes_amount or changes_method or changes_type:
                return (
                    "Lançamento com voucher não pode ter valor, forma ou tipo alterado. "
                    "Exclua o lançamento (o saldo volta ao voucher) e lance de novo."
                )
            return None
        if (
            "forma_pagamento" in data
            and normalize_payment_method(data.get("forma_pagamento")) == "voucher"
            and normalize_payment_method(entry.get("forma_pagamento")) != "voucher"
        ):
            return (
                "Pagamento com voucher deve ser lançado escolhendo o voucher, não editando "
                "outro lançamento."
            )
        return None

    @staticmethod
    def _locked_order(order_id):
        # Trava a OS: um cancelamento ao mesmo tempo não passa entre a leitura da
        # fase e a gravação do livro.
        return get_object_or_404(ServiceOrder.objects.select_for_update(), id=order_id)

    def patch(self, request, order_id, entry_id):
        block = self._require_admin(request)
        if block:
            return block
        with transaction.atomic():
            return self._patch(request, self._locked_order(order_id), entry_id)

    def _patch(self, request, service_order, entry_id):
        idx, entry, details = self._find_entry(service_order, entry_id)
        if entry is None:
            return Response(
                {"error": "Pagamento não encontrado."},
                status=status.HTTP_404_NOT_FOUND,
            )
        details_before = copy.deepcopy(details)

        if "amount" in request.data:
            try:
                amt = Decimal(str(request.data["amount"]))
            except Exception:
                amt = None
            # NaN/Infinity passam pelo Decimal e só quebravam na comparação ou no
            # save (500); não são valor.
            if amt is None or not amt.is_finite():
                return Response(
                    {"error": "Valor inválido."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            if amt <= 0:
                return Response(
                    {"error": "Valor deve ser maior que zero."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
        try:
            parcelas = parse_parcelas(request.data.get("parcelas"))
        except PaymentLedgerError as error:
            return Response({"error": str(error)}, status=status.HTTP_400_BAD_REQUEST)
        voucher_block = self._voucher_patch_error(entry, request.data)
        if voucher_block:
            return Response({"error": voucher_block}, status=status.HTTP_400_BAD_REQUEST)
        # Sem "data" (ou vazia) a data gravada fica: o PATCH não inventa "agora".
        new_data = request.data.get("data")
        if new_data not in (None, "") and not is_readable_payment_date(new_data):
            return Response({"error": PAYMENT_DATE_ERROR}, status=status.HTTP_400_BAD_REQUEST)

        if "amount" in request.data:
            entry["amount"] = float(amt)
        if "forma_pagamento" in request.data:
            method = normalize_payment_method(request.data["forma_pagamento"])
            if method != normalize_payment_method(entry.get("forma_pagamento")):
                # Editado à mão: a volta da migração não deve desfazer esta escolha.
                entry.pop("forma_original", None)
            entry["forma_pagamento"] = method
        if normalize_payment_method(entry.get("forma_pagamento")) != "credito":
            entry.pop("parcelas", None)
        elif parcelas:
            entry["parcelas"] = parcelas
        elif "parcelas" in request.data:
            # parcelas: null (ou vazio) enviado de propósito limpa; ausente mantém.
            entry.pop("parcelas", None)
        if "tipo" in request.data:
            entry["tipo"] = request.data["tipo"]
        if new_data not in (None, ""):
            patched = self._patched_data(entry, new_data)
            if patched is not None:
                entry["data"] = patched
                entry.pop("data_original", None)
        if "motivo" in request.data:
            entry["motivo"] = request.data["motivo"]

        details[idx] = entry
        cancelled_block = cancelled_ledger_edit_error(
            service_order, details_before, details, restores_voucher=False
        )
        if cancelled_block:
            return Response({"error": cancelled_block}, status=status.HTTP_400_BAD_REQUEST)
        self._persist(service_order, details)

        return Response({
            "success": True,
            "message": "Pagamento atualizado com sucesso",
            "entry": entry,
            "new_advance_payment": float(service_order.advance_payment),
            "new_remaining_payment": float(service_order.remaining_payment),
        })

    def delete(self, request, order_id, entry_id):
        block = self._require_admin(request)
        if block:
            return block
        with transaction.atomic():
            return self._delete(request, self._locked_order(order_id), entry_id)

    def _delete(self, request, service_order, entry_id):
        idx, entry, details = self._find_entry(service_order, entry_id)
        if entry is None:
            return Response(
                {"error": "Pagamento não encontrado."},
                status=status.HTTP_404_NOT_FOUND,
            )
        details_before = list(details)
        removed = details.pop(idx)
        restores_voucher = isinstance(removed, dict) and bool(removed.get("voucher_id"))
        cancelled_block = cancelled_ledger_edit_error(
            service_order, details_before, details, restores_voucher
        )
        if cancelled_block:
            return Response({"error": cancelled_block}, status=status.HTTP_400_BAD_REQUEST)
        if restores_voucher:
            restore_entry(removed, request.user)
        self._persist(service_order, details)
        return Response({
            "success": True,
            "message": "Pagamento removido com sucesso",
            "removed": removed,
            "new_advance_payment": float(service_order.advance_payment),
            "new_remaining_payment": float(service_order.remaining_payment),
        })


# Ordem do fluxo: a troca de fase só volta (nunca pula adiante); de CANCELADA a
# OS pode voltar a qualquer fase em andamento (desfazer o cancelamento).
PHASE_FLOW = [
    "PENDENTE", "EM_PRODUCAO", "AGUARDANDO_RETIRADA", "AGUARDANDO_DEVOLUCAO", "FINALIZADO",
]


def change_phase_options(order):
    """Fases que a tela "Alterar fase" oferece e o motivo de bloqueio, se houver."""
    current = order.service_order_phase.name if order.service_order_phase else None
    blocked = None
    if current == CANCELLED:
        targets = list(PHASE_FLOW)
        # RECUSADA com dinheiro é a recusa paga que o cancelamento substituiu.
        if net_paid(order) <= 0:
            targets.append("RECUSADA")
        blocked = cancellation_undo_block(order)
    elif current in PHASE_FLOW:
        targets = PHASE_FLOW[: PHASE_FLOW.index(current)]
    else:
        targets = []
    return {"fase_atual": current, "fases": targets, "bloqueio": blocked}


class ServiceOrderChangePhaseAPIView(APIView):
    """Alterar fase da OS (admin only) — permite reverter para fases anteriores"""

    permission_classes = [IsAuthenticated]

    def get(self, request, order_id):
        """Fases para onde o administrador pode levar a OS (inclui desfazer cancelamento)."""
        service_order = get_object_or_404(
            ServiceOrder.objects.select_related("service_order_phase"), id=order_id
        )
        if not requester_is_admin(request.user):
            return Response(
                {"error": "Apenas administradores podem alterar a fase da OS."},
                status=status.HTTP_403_FORBIDDEN,
            )
        return Response(change_phase_options(service_order))

    def post(self, request, order_id):
        try:
            service_order = get_object_or_404(ServiceOrder, id=order_id)

            user_person = getattr(request.user, "person", None)
            is_admin = user_person and user_person.person_type.type == "ADMINISTRADOR"
            if not is_admin:
                return Response(
                    {"error": "Apenas administradores podem alterar a fase da OS."},
                    status=status.HTTP_403_FORBIDDEN,
                )

            raw_target = request.data.get("target_phase")
            target_phase_name = raw_target.strip() if isinstance(raw_target, str) else ""
            if not target_phase_name:
                return Response(
                    {"error": "target_phase é obrigatório."},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            target_phase = ServiceOrderPhase.objects.filter(
                name=target_phase_name
            ).first()
            if not target_phase:
                return Response(
                    {"error": f"Fase '{target_phase_name}' não encontrada."},
                    status=status.HTTP_404_NOT_FOUND,
                )

            old_phase_name = (
                service_order.service_order_phase.name
                if service_order.service_order_phase
                else None
            )

            if target_phase_name == CANCELLED and old_phase_name != CANCELLED:
                # Cancelar mexe em total, estorno e crédito: só pelo cancelamento.
                return Response(
                    {"error": "Para cancelar a OS use o cancelamento (cancel/), não a troca de fase."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            leaving_cancelled = old_phase_name == CANCELLED and target_phase_name != CANCELLED
            if leaving_cancelled and target_phase_name == "RECUSADA":
                # Mesma regra do refuse/: RECUSADA com dinheiro recebido é a
                # recusa paga que o cancelamento veio substituir.
                paid = net_paid(service_order)
                if paid > 0:
                    return Response(
                        {
                            "error": (
                                f"Esta OS tem pagamento registrado (R$ {paid}) e não "
                                "pode ir para RECUSADA. Mantenha-a CANCELADA ou volte "
                                "para uma fase em andamento."
                            )
                        },
                        status=status.HTTP_400_BAD_REQUEST,
                    )

            # Limpar campos de timestamp relevantes quando voltando de fase
            if target_phase_name in ["PENDENTE"]:
                service_order.production_date = None
                service_order.data_retirado = None
                service_order.data_devolvido = None
                service_order.data_finalizado = None
                service_order.data_recusa = None
                service_order.justification_refusal = None
                service_order.justification_reason = None
                service_order.date_canceled = None
                service_order.canceled_by = None
                service_order.esta_atrasada = False
            elif target_phase_name == "EM_PRODUCAO":
                service_order.data_retirado = None
                service_order.data_devolvido = None
                service_order.data_finalizado = None
                service_order.esta_atrasada = False
            elif target_phase_name == "AGUARDANDO_RETIRADA":
                service_order.data_retirado = None
                service_order.data_devolvido = None
                service_order.data_finalizado = None
            elif target_phase_name == "AGUARDANDO_DEVOLUCAO":
                service_order.data_devolvido = None
                service_order.data_finalizado = None

            service_order.service_order_phase = target_phase
            with transaction.atomic():
                if leaving_cancelled:
                    undo_cancellation(service_order)
                service_order.save()

            return Response(
                {
                    "success": True,
                    "message": f"Fase alterada de {old_phase_name} para {target_phase_name}",
                    "old_phase": old_phase_name,
                    "new_phase": target_phase_name,
                }
            )

        except CancellationError as error:
            return Response({"error": error.message}, status=error.status_code)
        except Http404:
            # Deixa o DRF responder 404; o except abaixo transformava em 500.
            raise
        except Exception as e:
            return Response(
                {"error": f"Erro ao alterar fase: {str(e)}"},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )


@extend_schema(
    tags=["service-orders"],
    summary="Listar ordens de serviço por cliente",
    description="Retorna a lista de ordens de serviço de um cliente específico com dados completos",
    responses={
        200: ServiceOrderListByPhaseSerializer(many=True),
        404: {"description": "Cliente não encontrado"},
        500: {"description": "Erro interno do servidor"},
    },
)
class ServiceOrderListByClientAPIView(APIView):
    permission_classes = [IsAuthenticated]
    serializer_class = ServiceOrderListByPhaseSerializer

    def get(self, request, renter_id):
        """Listar ordens de serviço por cliente com dados completos"""
        try:
            # Qualquer pessoa pode ter alugado (funcionário também é cliente às vezes);
            # 404 só quando a pessoa não existe.
            try:
                client = Person.objects.get(id=renter_id)
            except Person.DoesNotExist:
                return Response(
                    {"error": "Cliente não encontrado"},
                    status=status.HTTP_404_NOT_FOUND,
                )

            # summary=true: só o cabeçalho de cada OS, sem itens (lista de histórico).
            summary_only = request.GET.get("summary", "").lower() in ("true", "1", "sim")

            # Buscar todas as OS do cliente (exceto virtuais)
            orders = (
                ServiceOrder.objects.filter(renter=client, is_virtual=False)
                .select_related(
                    "renter",
                    "employee",
                    "attendant",
                    "renter__person_type",
                    "service_order_phase",
                    "event",
                )
                .order_by("-order_date", "-id")
            )
            if not summary_only:
                orders = orders.prefetch_related("items__temporary_product", "items__product")

            # Paginação opcional: sem page/page_size a resposta continua sendo a lista.
            paginated = "page" in request.GET or "page_size" in request.GET
            if paginated:
                try:
                    page = max(int(request.GET.get("page", 1)), 1)
                except (TypeError, ValueError):
                    page = 1
                try:
                    page_size = min(max(int(request.GET.get("page_size", 20)), 1), 100)
                except (TypeError, ValueError):
                    page_size = 20
                total = orders.count()
                start = (page - 1) * page_size
                orders = orders[start:start + page_size]

            data = []
            for order in orders:
                # Dados da OS
                order_data = {
                    "id": order.id,
                    "total_value": order.total_value,
                    "advance_payment": order.advance_payment,
                    "remaining_payment": order.remaining_payment,
                    "employee_name": order.employee.name if order.employee else "",
                    "attendant_name": order.attendant.name if order.attendant else "",
                    "order_date": order.order_date,
                    "prova_date": order.prova_date,
                    "retirada_date": order.retirada_date,
                    "devolucao_date": order.devolucao_date,
                    "data_recusa": order.data_recusa,
                    "data_finalizado": order.data_finalizado,
                    **_cancellation_fields(order),
                    "justification_refusal": order.justification_refusal,
                    "phase": (
                        order.service_order_phase.name
                        if order.service_order_phase
                        else None
                    ),
                    "phase_status": (
                        order.service_order_phase.name
                        if order.service_order_phase
                        else None
                    ),
                    "event_date": (
                        order.event.event_date.date()
                        if order.event
                        and order.event.event_date
                        and hasattr(order.event.event_date, "date")
                        else order.event.event_date if order.event else None
                    ),
                    "event_name": order.event.name if order.event else None,
                }
                if summary_only:
                    data.append(order_data)
                    continue

                itens, acessorios = serialize_order_items(order)

                # Dados da ordem de serviço no formato esperado pelo frontend
                ordem_servico_data = {
                    "data_pedido": order.order_date,
                    "data_evento": (
                        order.event.event_date.date()
                        if order.event
                        and order.event.event_date
                        and hasattr(order.event.event_date, "date")
                        else order.event.event_date if order.event else None
                    ),
                    "data_retirada": order.retirada_date,
                    "data_devolucao": order.devolucao_date,
                    "modalidade": order.service_type or "Aluguel",
                    "itens": itens,
                    "acessorios": acessorios,
                    "pagamento": {
                        "total": float(order.total_value) if order.total_value else 0,
                        "sinal": (
                            float(order.advance_payment) if order.advance_payment else 0
                        ),
                        "restante": (
                            float(order.remaining_payment)
                            if order.remaining_payment
                            else 0
                        ),
                        "forma_pagamento": order.payment_method or "",
                    },
                }

                # Adicionar dados completos ao response
                order_data.update({"ordem_servico": ordem_servico_data})

                data.append(order_data)

            if paginated:
                return Response({
                    "count": total,
                    "page": page,
                    "page_size": page_size,
                    "total_pages": (total + page_size - 1) // page_size,
                    "results": data,
                })
            return Response(data)

        except Exception as e:
            return Response(
                {"error": f"Erro ao listar OS do cliente: {str(e)}"},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )


@extend_schema(
    tags=["service-orders"],
    summary="Dados do cliente da ordem de serviço",
    description="Retorna os dados completos do cliente de uma ordem de serviço",
    responses={
        200: ServiceOrderClientSerializer,
        404: {"description": "Ordem de serviço não encontrada"},
    },
)
class ServiceOrderClientAPIView(APIView):
    permission_classes = [IsAuthenticated]
    serializer_class = ServiceOrderClientSerializer

    def get(self, request, order_id):
        """Buscar dados do cliente de uma ordem de serviço"""
        try:
            service_order = get_object_or_404(ServiceOrder, id=order_id)
            person = service_order.renter

            # Buscar contato mais recente baseado em date_created
            contact = person.contacts.order_by("-date_created", "-id").first()

            # Buscar endereço mais recente baseado em date_created
            address = person.personsadresses_set.order_by("-date_created", "-id").first()

            data = {
                "id": person.id,
                "name": person.name,
                "cpf": person.cpf,
                "email": contact.email if contact else "",
                "phone": contact.phone if contact else "",
                "address": (
                    {
                        "street": address.street if address else "",
                        "number": address.number if address else "",
                        "neighborhood": address.neighborhood if address else "",
                        "city": address.city.name if address else "",
                        "cep": address.cep if address else "",
                        "complemento": address.complemento if address else "",
                    }
                    if address
                    else None
                ),
            }

            return Response(data)

        except ServiceOrder.DoesNotExist:
            return Response(
                {"error": "Ordem de serviço não encontrada"},
                status=status.HTTP_404_NOT_FOUND,
            )


@extend_schema(
    tags=["service-orders"],
    summary="Triagem/Pré-OS (criação por recepção)",
    description="Permite que um usuário do tipo RECEPÇÃO crie uma pré-ordem de serviço (OS) pendente, associando um atendente responsável.",
    request={
        "application/json": {
            "type": "object",
            "properties": {
                "cliente_nome": {"type": "string", "description": "Nome do cliente"},
                "telefone": {
                    "type": "string",
                    "description": "Telefone do cliente (opcional)",
                },
                "email": {
                    "type": "string",
                    "format": "email",
                    "description": "Email do cliente (opcional)",
                },
                "cpf": {"type": "string", "description": "CPF do cliente (opcional na triagem - será obrigatório no update da OS)"},
                "atendente_id": {
                    "type": "integer",
                    "description": "ID do atendente responsável (opcional)",
                },
                "origem": {"type": "string", "description": "Origem do pedido"},
                "data_evento": {
                    "type": "string",
                    "format": "date",
                    "description": "Data do evento",
                },
                "tipo_servico": {
                    "type": "string",
                    "description": "Tipo de serviço (Aluguel/Compra)",
                },
                "papel_evento": {"type": "string", "description": "Papel no evento"},
                "endereco": {
                    "type": "object",
                    "properties": {
                        "cep": {"type": "string"},
                        "rua": {"type": "string"},
                        "numero": {"type": "string"},
                        "bairro": {"type": "string"},
                        "cidade": {"type": "string"},
                        "complemento": {
                            "type": "string",
                            "description": "Complemento do endereço (opcional)",
                        },
                    },
                },
                "event_id": {
                    "type": "integer",
                    "description": "ID do evento para vincular à OS (opcional)",
                },
            },
            "required": [
                "cliente_nome",
                "origem",
                "data_evento",
                "tipo_servico",
                "papel_evento",
            ],
        }
    },
    responses={
        201: {
            "description": "Pré-ordem de serviço criada com sucesso",
            "type": "object",
            "properties": {
                "success": {"type": "boolean"},
                "message": {"type": "string"},
                "order_id": {"type": "integer"},
                "service_order": {"$ref": "#/components/schemas/ServiceOrder"},
            },
        },
        400: {"description": "Dados inválidos"},
        403: {"description": "Permissão negada"},
        500: {"description": "Erro interno do servidor"},
    },
)


class ServiceOrderPlanilhaAPIView(APIView):
    """Retorna dados de OS em formato planilha (flat/spreadsheet)."""

    permission_classes = [IsAuthenticated]

    # Venda cancelada é fechamento "SIM" e entra no total vendido pelo valor retido.
    CONFIRMED_PHASES = set(SOLD_PHASES)

    def _build_row(self, order, transaction, in_period, placeholder_tipo="sinal"):
        """Linha da planilha para um lançamento (transaction de iter_transactions).

        `transaction` None é a linha do atendimento sem dinheiro no período (valor 0,
        no dia da OS): `placeholder_tipo` "sinal" para a OS sem pagamento algum,
        "atendimento" para a OS cujos pagamentos caem em outros dias.
        `in_period`: a OS foi aberta dentro do período filtrado.
        """
        if transaction is None:
            pag_date, pag_amount, pag_method, pag_tipo, parcelas = (
                str(order.order_date), 0, "", placeholder_tipo, None,
            )
        else:
            pag_date = transaction["date"]
            pag_amount = float(transaction["amount"])
            pag_method = transaction["method"]
            pag_tipo = transaction["tipo"]
            parcelas = transaction["parcelas"]
        phase_name = order.service_order_phase.name if order.service_order_phase else ""
        # Só pagamento: não é a linha do atendimento (avulso, parcela posterior, ou
        # sinal de OS aberta fora do período), então não conta como OS do período.
        is_payment_only = (
            order.is_virtual or not in_period or (transaction is not None and pag_tipo != "sinal")
        )
        common = {
            "data": pag_date,
            "valor": pag_amount,
            "forma_pgto": pag_method,
            "parcelas": parcelas,
            "tipo": pag_tipo,
            "is_payment_only": is_payment_only,
            "justificativa": order.observations or "",
        }
        if order.is_virtual:
            return {
                **common,
                "numero_os": "",
                "cliente": "",
                "atendente": "",
                "fechamento": "",
                "canal": "",
                "nome_cliente": order.client_name or (order.renter.name if order.renter else ""),
                "valor_total_venda": "",
                "fase": "VIRTUAL",
                "tem_prova": False,
                "data_prova": None,
                "cancelada": False,
            }

        if phase_name in self.CONFIRMED_PHASES:
            fechamento = "SIM"
        elif phase_name == "RECUSADA":
            fechamento = "NÃO"
        else:
            fechamento = ""
        return {
            **common,
            "numero_os": order.id,
            "cliente": order.renter_role or "",
            "atendente": order.employee.name if order.employee else "",
            "fechamento": fechamento,
            "canal": order.came_from or "",
            "nome_cliente": order.renter.name if order.renter else order.client_name or "",
            "valor_total_venda": float(order.total_value or 0) if pag_tipo in ("sinal", "atendimento") else "",
            "fase": phase_name,
            "tem_prova": order.prova_date is not None,
            "data_prova": order.prova_date.isoformat() if order.prova_date else None,
            "cancelada": phase_name == CANCELLED,
        }

    def get(self, request):
        try:
            start_date = request.GET.get("start_date")
            end_date = request.GET.get("end_date")
            # As datas também filtram o banco: texto ilegível estourava no ORM (500).
            for key, raw_date in (("start_date", start_date), ("end_date", end_date)):
                if not raw_date:
                    continue
                try:
                    date.fromisoformat(raw_date)
                except ValueError:
                    return Response(
                        {"error": f"{key} inválida. Use AAAA-MM-DD."},
                        status=status.HTTP_400_BAD_REQUEST,
                    )
            search = request.GET.get("search", "").strip()
            fechamento_filter = request.GET.get("fechamento", "").strip()
            canal_filter = request.GET.get("canal", "").strip()
            atendente_filter = request.GET.get("atendente", "").strip()

            try:
                page = max(int(request.GET.get("page", 1)), 1)
            except (TypeError, ValueError):
                page = 1
            try:
                page_size = max(int(request.GET.get("page_size", 50)), 1)
            except (TypeError, ValueError):
                page_size = 50

            # Query all orders with payment data
            qs = (
                ServiceOrder.objects.all()
                .select_related(
                    "renter",
                    "employee",
                    "service_order_phase",
                )
                .only(
                    "is_virtual",
                    "client_name",
                    "order_date",
                    "payment_details",
                    "advance_payment",
                    "remaining_payment",
                    "data_devolvido",
                    "payment_method",
                    "total_value",
                    "observations",
                    "renter_role",
                    "came_from",
                    "prova_date",
                    "renter__name",
                    "employee__name",
                    "service_order_phase__name",
                )
            )

            # Pre-filter by OS-level fields
            if fechamento_filter == "SIM":
                qs = qs.filter(service_order_phase__name__in=list(self.CONFIRMED_PHASES))
            elif fechamento_filter == "NAO":
                qs = qs.exclude(service_order_phase__name__in=list(self.CONFIRMED_PHASES))

            if canal_filter:
                qs = qs.filter(came_from__iexact=canal_filter)

            if atendente_filter:
                qs = qs.filter(employee__name__icontains=atendente_filter)

            if search:
                q = (
                    models.Q(renter__name__icontains=search)
                    | models.Q(renter__cpf__icontains=search)
                    | models.Q(employee__name__icontains=search)
                    | models.Q(came_from__icontains=search)
                    | models.Q(observations__icontains=search)
                    | models.Q(client_name__icontains=search)
                )
                if search.isdigit():
                    q |= models.Q(id=int(search))
                qs = qs.filter(q).distinct()

            # Uma linha por lançamento (mesmo leitor do Financeiro e do Painel), pela
            # data do pagamento no relógio de São Paulo; OS sem pagamento algum
            # aparece com valor 0 no dia da OS.
            rows = []
            transactions = []

            def in_range(day):
                return bool(day) and not (
                    (start_date and day < start_date) or (end_date and day > end_date)
                )

            for order in qs.iterator():
                order_in_period = in_range(str(order.order_date))
                order_rows = list(iter_transactions(order))
                has_attendance_row = False
                for transaction in order_rows:
                    if not in_range(transaction["date"]):
                        continue
                    row = self._build_row(order, transaction, order_in_period)
                    has_attendance_row = has_attendance_row or not row["is_payment_only"]
                    rows.append(row)
                    transactions.append(transaction)
                if not order_rows and order_in_period:
                    rows.append(self._build_row(order, None, True))
                elif order_in_period and not order.is_virtual and not has_attendance_row:
                    # A OS conta em Total de OS / Total vendido pelo dia em que foi
                    # aberta, mas o sinal caiu em outro dia (atendeu num dia, fechou
                    # e pagou noutro): sem esta linha de R$ 0 ela sumia do próprio
                    # dia e as linhas não batiam com o cabeçalho. Não é dinheiro:
                    # fica fora de `transactions`, então o total recebido não muda.
                    rows.append(self._build_row(order, None, True, placeholder_tipo="atendimento"))

            # Sort by date DESC, then OS id DESC
            rows.sort(key=lambda r: (r["data"] or "", r.get("numero_os") or 0), reverse=True)
            total_count = len(rows)

            # Totais de OS pelas OS abertas no período (não pelas linhas de pagamento):
            # mesma regra e mesmos números do total_atendimentos do Painel.
            period_orders = qs.filter(is_virtual=False)
            if start_date:
                period_orders = period_orders.filter(order_date__gte=start_date)
            if end_date:
                period_orders = period_orders.filter(order_date__lte=end_date)
            counts = order_kpis(period_orders)
            total_recebido, total_voucher = split_received(transactions)

            totals = {
                "total_os": counts["total_atendimentos"],
                "total_fechadas": counts["atendimentos_fechados"],
                "taxa_conversao": counts["taxa_conversao"],
                "total_recebido": float(total_recebido),
                "total_vendido": float(counts["total_vendido"]),
                "total_voucher": float(total_voucher),
                "total_lancamentos_avulsos": sum(1 for r in rows if r["fase"] == "VIRTUAL"),
            }

            # Available filter options
            all_os = ServiceOrder.objects.filter(is_virtual=False)
            canais = sorted(set(
                all_os.exclude(came_from__isnull=True)
                .exclude(came_from="")
                .values_list("came_from", flat=True)
                .distinct()
            ))
            atendentes = sorted(set(
                Person.objects.filter(employee_service_orders__isnull=False)
                .values_list("name", flat=True)
                .distinct()
            ))

            # Pagination
            total_pages = max((total_count + page_size - 1) // page_size, 1)
            start_idx = (page - 1) * page_size
            paginated = rows[start_idx : start_idx + page_size]

            return Response(
                {
                    "count": total_count,
                    "page": page,
                    "page_size": page_size,
                    "total_pages": total_pages,
                    "results": paginated,
                    "totals": totals,
                    "available_filters": {
                        "canais": canais,
                        "atendentes": atendentes,
                    },
                }
            )

        except Exception as e:
            return Response(
                {"error": f"Erro ao gerar planilha: {str(e)}"},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )


class ServiceOrderPreTriageAPIView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request):
        """Criação de pré-ordem de serviço pela recepção ou administrador"""
        try:
            data = request.data
            cpf_raw = data.get("cpf")
            cpf_informado = cpf_raw not in (None, "") and not is_placeholder_cpf(cpf_raw)
            cpf = normalize_cpf(cpf_raw) if cpf_informado else ""
            is_infant = data.get("is_infant", False)

            # CPF é opcional na triagem - se fornecido, deve ser válido
            # Se is_infant=True, CPF não é necessário (será gerado automaticamente)
            if cpf_informado and not is_infant and not validate_cpf(cpf):
                return Response(
                    {"error": "CPF inválido. Verifique os dígitos ou deixe em branco."},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            # CPF de outra pessoa: só segue se o atendente escolheu esse cadastro,
            # e aí nome e contatos dela não mudam.
            dono = cpf_owner(cpf) if cpf and not is_infant else None
            if dono and not chose_existing(
                dono,
                flag=data.get("usar_cliente_existente"),
                chosen_id=data.get("cliente_id"),
            ):
                return cpf_taken_response(dono)

            pt, _ = PersonType.objects.get_or_create(type="CLIENTE")

            # Se is_infant=True, gerar UUID placeholder para CPF
            if dono:
                person = dono
            elif is_infant:
                cpf = new_placeholder_cpf()
                person = Person.objects.create(
                    name=data.get("cliente_nome", "").upper(),
                    cpf=cpf,
                    person_type=pt,
                    is_infant=True,
                    created_by=request.user,
                )
            # Se CPF foi fornecido, buscar ou criar pessoa por CPF
            elif cpf:
                person = Person.objects.create(
                    cpf=cpf,
                    name=data.get("cliente_nome", "").upper(),
                    person_type=pt,
                    created_by=request.user,
                )
            else:
                # Criar pessoa temporária sem CPF
                person = Person.objects.create(
                    name=data.get("cliente_nome", "").upper(),
                    cpf=None,  # Será preenchido no update da OS
                    person_type=pt,
                    created_by=request.user,
                )

            # Processar contatos apenas se fornecidos
            email = data.get("email") or ""
            telefone = data.get("telefone") or ""

            email = email.strip() if email else None
            telefone = telefone.strip() if telefone else None

            # Criar contato apenas se pelo menos um (email ou telefone) foi fornecido
            if dono:
                add_missing_contact(dono, telefone, email, request.user)
            elif email or telefone:
                contact_exists = PersonsContacts.objects.filter(
                    phone=telefone, person=person
                ).exists()
                if not contact_exists:
                    PersonsContacts.objects.create(
                        phone=telefone,
                        person=person,
                        email=email,
                        created_by=request.user,
                    )
            endereco = data.get("endereco", {})
            cidade_nome = endereco.get("cidade")
            if cidade_nome:
                city_obj = City.objects.filter(name__iexact=cidade_nome.upper()).first()
                if dono:
                    add_missing_address(
                        dono,
                        request.user,
                        city_obj,
                        street=endereco.get("rua"),
                        number=endereco.get("numero"),
                        cep=endereco.get("cep"),
                        complemento=endereco.get("complemento"),
                        neighborhood=endereco.get("bairro"),
                    )
                elif city_obj:
                    address_lookup = dict(
                        person=person,
                        street=endereco.get("rua") or "",
                        number=endereco.get("numero") or "",
                        cep=endereco.get("cep") or "",
                        complemento=endereco.get("complemento") or "",
                        neighborhood=endereco.get("bairro") or "",
                        city=city_obj,
                    )
                    if not PersonsAdresses.objects.filter(**address_lookup).exists():
                        PersonsAdresses.objects.create(
                            **address_lookup, created_by=request.user
                        )
            # Atendente é opcional - será vinculado depois na criação da OS
            atendente_id = data.get("atendente_id")
            atendente = None
            if atendente_id:
                atendente = Person.objects.filter(id=atendente_id).first()
                if not atendente:
                    return Response(
                        {"error": "Atendente não encontrado."},
                        status=status.HTTP_400_BAD_REQUEST,
                    )
            event_obj = None
            event_id = data.get("event_id")
            if event_id:
                try:
                    event_obj = Event.objects.get(id=event_id)
                except Event.DoesNotExist:
                    return Response(
                        {"error": f"Evento com ID {event_id} não encontrado."},
                        status=status.HTTP_400_BAD_REQUEST,
                    )
                except ValueError:
                    return Response(
                        {"error": "ID do evento inválido."},
                        status=status.HTTP_400_BAD_REQUEST,
                    )

            service_order_phase = ServiceOrderPhase.objects.filter(
                name="PENDENTE"
            ).first()

            # tipo_servico é opcional na triagem - será definido posteriormente via modalidade
            tipo_servico = data.get("tipo_servico")
            purchase = tipo_servico == "Venda" if tipo_servico else False

            service_order = ServiceOrder.objects.create(
                renter=person,
                employee=atendente,
                attendant=request.user.person,
                order_date=timezone.localdate(),
                renter_role=data.get("papel_evento", "").upper(),
                purchase=purchase,
                service_type=tipo_servico,  # Pode ser None
                came_from=data.get("origem", "").upper(),
                service_order_phase=service_order_phase,
                event=event_obj,
            )
            return Response(
                {
                    "success": True,
                    "message": "Pré-OS criada com sucesso",
                    "order_id": service_order.id,
                    "service_order": ServiceOrderSerializer(service_order).data,
                },
                status=status.HTTP_201_CREATED,
            )
        except Exception as e:
            return Response(
                {"error": f"Erro ao criar pré-OS: {str(e)}"},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )


class EventCreateAPIView(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(
        tags=["events"],
        summary="Criar evento",
        description="Cria um novo evento com nome, descrição opcional e data",
        request=EventCreateSerializer,
        responses={201: EventSerializer},
    )
    def post(self, request):
        serializer = EventCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        name = serializer.validated_data["name"].upper()
        description = serializer.validated_data.get("description", "")
        event_date = serializer.validated_data.get("event_date")

        event = Event.objects.create(
            name=name,
            description=description,
            event_date=event_date,
            created_by=request.user,
        )

        return Response(EventSerializer(event).data, status=status.HTTP_201_CREATED)


class EventUpdateAPIView(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(
        tags=["events"],
        summary="Atualizar evento",
        description="Atualiza um evento existente (nome, descrição e/ou data). Atualiza automaticamente o campo date_updated.",
        request=EventUpdateSerializer,
        responses={
            200: EventSerializer,
            404: {"description": "Evento não encontrado"},
            400: {"description": "Dados inválidos"},
        },
    )
    def put(self, request, event_id):
        """Atualizar evento existente"""
        try:
            event = get_object_or_404(Event, id=event_id)

            serializer = EventUpdateSerializer(data=request.data)
            if not serializer.is_valid():
                return _invalid_payload(serializer.errors)

            # Atualizar apenas os campos fornecidos
            updated = False

            if "name" in serializer.validated_data:
                event.name = serializer.validated_data["name"].upper()
                updated = True

            if "description" in serializer.validated_data:
                event.description = serializer.validated_data["description"]
                updated = True

            if "event_date" in serializer.validated_data:
                event.event_date = serializer.validated_data["event_date"]
                updated = True

            # Atualizar date_updated se algum campo foi modificado
            if updated:
                event.date_updated = timezone.now()
                event.save()

            return Response(EventSerializer(event).data, status=status.HTTP_200_OK)

        except Event.DoesNotExist:
            return Response(
                {"error": "Evento não encontrado"},
                status=status.HTTP_404_NOT_FOUND,
            )
        except Http404:
            # Deixa o DRF responder 404; o except abaixo transformava em 500.
            raise
        except Exception as e:
            return Response(
                {"error": f"Erro ao atualizar evento: {str(e)}"},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )


class EventAddParticipantsAPIView(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(
        tags=["events"],
        summary="Adicionar pessoas a um evento",
        request=EventAddParticipantsSerializer,
        responses={200: EventSerializer},
    )
    def post(self, request, event_id: int):
        event = get_object_or_404(Event, id=event_id)
        serializer = EventAddParticipantsSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        participant_ids = serializer.validated_data["participant_ids"]

        existing_person_ids = set(
            EventParticipant.objects.filter(event=event).values_list(
                "person_id", flat=True
            )
        )

        people = Person.objects.filter(id__in=participant_ids).exclude(
            id__in=existing_person_ids
        )
        EventParticipant.objects.bulk_create(
            [EventParticipant(event=event, person=p) for p in people]
        )

        event.refresh_from_db()
        return Response(EventSerializer(event).data, status=status.HTTP_200_OK)


class EventOpenListAPIView(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(
        tags=["events"],
        summary="Listar eventos com OS em andamento",
        responses={200: EventSerializer(many=True)},
    )
    def get(self, request):
        finalizadas = list(EVENT_CLOSED_PHASES)
        eventos_ids = (
            ServiceOrder.objects.filter(
                event__isnull=False,
                service_order_phase__isnull=False,
                date_canceled__isnull=True,
            )
            .exclude(service_order_phase__name__in=finalizadas)
            .values_list("event_id", flat=True)
            .distinct()
        )
        eventos = Event.objects.filter(id__in=eventos_ids)
        return Response(EventSerializer(eventos, many=True).data)


class EventLinkServiceOrderAPIView(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(
        tags=["events"],
        summary="Vincular ordem de serviço a evento",
        description="Vincula uma ordem de serviço existente a um evento através dos IDs",
        request=EventLinkServiceOrderSerializer,
        responses={
            200: {
                "description": "Ordem de serviço vinculada com sucesso",
                "type": "object",
                "properties": {
                    "success": {"type": "boolean"},
                    "message": {"type": "string"},
                    "service_order_id": {"type": "integer"},
                    "event_id": {"type": "integer"},
                },
            },
            404: {"description": "Ordem de serviço ou evento não encontrado"},
            400: {"description": "Dados inválidos"},
        },
    )
    def post(self, request):
        """Vincular (ou, com event_id null, desvincular) uma OS a um evento"""
        try:
            serializer = EventLinkServiceOrderSerializer(data=request.data)
            if not serializer.is_valid():
                return _invalid_payload(serializer.errors)

            service_order_id = serializer.validated_data["service_order_id"]
            event_id = serializer.validated_data.get("event_id")

            service_order = get_object_or_404(ServiceOrder, id=service_order_id)

            if event_id is None:
                service_order.event = None
                service_order.save(update_fields=["event"])
                return Response(
                    {
                        "success": True,
                        "message": f"OS {service_order_id} desvinculada do evento",
                        "service_order_id": service_order_id,
                        "event_id": None,
                        "warning": None,
                    }
                )

            event = get_object_or_404(Event, id=event_id)
            service_order.event = event
            service_order.save(update_fields=["event"])

            # Vincular a evento passado é permitido (corrigir histórico), mas quase
            # sempre é engano na escolha: avisa sem bloquear.
            warning = None
            event_day = event.event_date
            if event_day and hasattr(event_day, "date"):
                event_day = event_day.date()
            if event_day and event_day < timezone.localdate():
                warning = (
                    f"O evento '{event.name}' já passou ({event_day.strftime('%d/%m/%Y')}). "
                    "Confira se é o evento certo."
                )

            return Response(
                {
                    "success": True,
                    "message": f"OS {service_order_id} vinculada ao evento '{event.name}' com sucesso",
                    "service_order_id": service_order_id,
                    "event_id": event_id,
                    "warning": warning,
                }
            )

        except Http404:
            # Deixa o DRF responder 404; o except abaixo transformava em 500.
            raise
        except Exception as e:
            return Response(
                {"error": f"Erro ao vincular OS ao evento: {str(e)}"},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )


class EventListWithStatusAPIView(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(
        tags=["events"],
        summary="Listar eventos com status",
        description="Lista todos os eventos com contagem de ordens de serviço e status calculado",
        parameters=[
            OpenApiParameter(
                name="page",
                type=OpenApiTypes.INT,
                location=OpenApiParameter.QUERY,
                description="Número da página (1-based)",
                required=False,
            ),
            OpenApiParameter(
                name="page_size",
                type=OpenApiTypes.INT,
                location=OpenApiParameter.QUERY,
                description="Número de itens por página",
                required=False,
            ),
            OpenApiParameter(
                name="start_date",
                type=OpenApiTypes.DATE,
                location=OpenApiParameter.QUERY,
                description="Filtrar eventos a partir desta data (inclusive) - formato YYYY-MM-DD",
                required=False,
            ),
            OpenApiParameter(
                name="end_date",
                type=OpenApiTypes.DATE,
                location=OpenApiParameter.QUERY,
                description="Filtrar eventos até esta data (inclusive) - formato YYYY-MM-DD",
                required=False,
            ),
            OpenApiParameter(
                name="search",
                type=OpenApiTypes.STR,
                location=OpenApiParameter.QUERY,
                description="Pesquisa livre (ILIKE) em nome do evento ou descrição",
                required=False,
            ),
            OpenApiParameter(
                name="include_finalized",
                type=OpenApiTypes.BOOL,
                location=OpenApiParameter.QUERY,
                description=(
                    "Inclui eventos FINALIZADO (padrão false). Aplicado antes da paginação; "
                    "ordem: não finalizados primeiro, depois data do evento (sem data no fim)."
                ),
                required=False,
            ),
        ],
        responses={200: EventListWithStatusSerializer},
    )
    def get(self, request):
        """Listar eventos com contagem de OS e status"""
        try:
            today = timezone.localdate()

            # Paginação
            try:
                page = int(request.GET.get("page", 1))
            except ValueError:
                page = 1
            if page <= 0:
                page = 1

            try:
                page_size = int(request.GET.get("page_size", 50))
            except ValueError:
                page_size = 50
            if page_size <= 0:
                page_size = 50

            # Buscar todos os eventos
            events = Event.objects.all()

            # Aplicar filtros opcionais
            start_date = request.GET.get("start_date")
            end_date = request.GET.get("end_date")
            if start_date:
                try:
                    events = events.filter(event_date__gte=start_date)
                except Exception:
                    pass
            if end_date:
                try:
                    events = events.filter(event_date__lte=end_date)
                except Exception:
                    pass

            # Pesquisa livre
            search = request.GET.get("search")
            if search:
                search = search.strip()
                events = events.filter(
                    models.Q(name__icontains=search) | models.Q(description__icontains=search)
                )

            # Contagens anotadas na mesma query; o filtro de finalizados entra ANTES
            # da paginação, senão as páginas viriam com buracos e o count mentiria.
            events = annotate_event_counts(events).annotate(
                is_finalized=models.Case(
                    models.When(event_finalized_q(today), then=models.Value(1)),
                    default=models.Value(0),
                    output_field=models.IntegerField(),
                )
            )
            include_finalized = request.GET.get("include_finalized", "").lower() in (
                "true", "1", "sim",
            )
            if not include_finalized:
                events = events.filter(is_finalized=0)
            # Não finalizados primeiro; dentro de cada grupo, por data (sem data no fim).
            events = events.order_by(
                "is_finalized", models.F("event_date").asc(nulls_last=True), "id"
            )

            total_events = events.count()
            total_pages = (total_events + page_size - 1) // page_size if page_size > 0 else 1

            start_idx = (page - 1) * page_size
            end_idx = start_idx + page_size
            page_events = events[start_idx:end_idx]

            paginated_events = [
                {
                    "id": event.id,
                    "name": event.name,
                    "description": event.description or "",
                    "event_date": (
                        event.event_date.date()
                        if event.event_date and hasattr(event.event_date, "date")
                        else event.event_date
                    ),
                    "service_orders_count": event.orders_total,
                    "status": self._calculate_event_status(event, today),
                    "date_created": event.date_created,
                    "date_updated": event.date_updated,
                }
                for event in page_events
            ]

            summary = {
                "count": total_events,
                "page": page,
                "page_size": page_size,
                "total_pages": total_pages,
                "events": paginated_events,
            }

            return Response(summary)

        except Exception as e:
            return Response(
                {"error": f"Erro ao listar eventos: {str(e)}"},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )

    def _calculate_event_status(self, event, today):
        """Calcula o status do evento a partir das contagens anotadas na query."""
        return event_status(
            event.event_date,
            event.orders_total,
            event.orders_finished,
            event.orders_in_progress,
            today,
        )

    def _get_most_recent_update_date(self, event, service_orders):
        """Calcula a data de atualização mais recente entre evento e suas OS"""
        from datetime import datetime, time

        from django.utils import timezone as django_timezone

        dates_to_compare = []

        # Função auxiliar para normalizar datas para timezone-aware
        def normalize_date(date_value):
            if date_value is None:
                return None

            # Se é um datetime já timezone-aware, usar como está
            if hasattr(date_value, "tzinfo") and date_value.tzinfo is not None:
                return date_value

            # Se é um datetime naive, converter para timezone-aware
            if hasattr(date_value, "date") and hasattr(date_value, "time"):
                return django_timezone.make_aware(date_value)

            # Se é um date, converter para datetime timezone-aware
            if hasattr(date_value, "year") and not hasattr(date_value, "time"):
                naive_datetime = datetime.combine(date_value, time.min)
                return django_timezone.make_aware(naive_datetime)

            return date_value

        # Adicionar date_updated do evento se existir, senão date_created
        if event.date_updated:
            dates_to_compare.append(normalize_date(event.date_updated))
        else:
            dates_to_compare.append(normalize_date(event.date_created))

        # Adicionar date_updated de cada OS se existir, senão date_created (order_date)
        for order in service_orders:
            if hasattr(order, "date_updated") and order.date_updated:
                dates_to_compare.append(normalize_date(order.date_updated))
            else:
                # Se não tem date_updated, usar date_created (data e hora de criação da OS)
                dates_to_compare.append(normalize_date(order.date_created))

        # Filtrar valores None
        dates_to_compare = [d for d in dates_to_compare if d is not None]

        # Retornar a data mais recente, ou date_created do evento se não houver nada
        if dates_to_compare:
            return max(dates_to_compare)
        else:
            return normalize_date(event.date_created)


class EventDetailAPIView(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(
        tags=["events"],
        summary="Detalhar evento por ID",
        description="Retorna os detalhes completos de um evento específico com dados das OS vinculadas, contagem, status, etc.",
        responses={
            200: EventDetailSerializer,
            404: {"description": "Evento não encontrado"},
            500: {"description": "Erro interno do servidor"},
        },
    )
    def get(self, request, event_id):
        """Detalhar evento específico com contagem de OS, status e dados das OS vinculadas"""
        try:
            today = timezone.localdate()

            # Buscar o evento específico
            event = get_object_or_404(Event, id=event_id)

            # Buscar ordens de serviço vinculadas ao evento com dados relacionados
            service_orders = (
                ServiceOrder.objects.filter(event=event)
                .select_related("service_order_phase", "renter")
                .order_by("-order_date")
            )
            service_orders_count = service_orders.count()

            # Calcular status do evento usando o mesmo método da listagem
            status_evento = self._calculate_event_status(event, service_orders, today)

            # Preparar dados das ordens de serviço
            service_orders_data = []
            for order in service_orders:
                order_data = {
                    "id": order.id,
                    "date_created": order.date_created,  # date_created com hora completa (datetime)
                    "phase": (
                        order.service_order_phase.name
                        if order.service_order_phase
                        else None
                    ),
                    "total_value": (
                        float(order.total_value) if order.total_value else 0.0
                    ),
                    "client_name": order.renter.name if order.renter else None,
                }
                service_orders_data.append(order_data)

            # Calcular date_updated mais recente
            most_recent_date = self._get_most_recent_update_date(event, service_orders)

            event_data = {
                "id": event.id,
                "name": event.name,
                "description": event.description or "",
                "event_date": event.event_date,
                "service_orders_count": service_orders_count,
                "status": status_evento,
                "date_created": event.date_created,
                "date_updated": most_recent_date,
                "service_orders": service_orders_data,
            }

            return Response(event_data)

        except Exception as e:
            return Response(
                {"error": f"Erro ao buscar evento: {str(e)}"},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )

    def _calculate_event_status(self, event, service_orders, today):
        """Status do evento; as contagens saem das OS vinculadas em uma query."""
        counts = service_orders.aggregate(
            total=models.Count("id"),
            finished=models.Count(
                "id", filter=models.Q(service_order_phase__name__in=EVENT_FINISHED_PHASES)
            ),
            in_progress=models.Count(
                "id",
                filter=models.Q(service_order_phase__name__in=IN_PROGRESS_PHASES),
            ),
        )
        return event_status(
            event.event_date,
            counts["total"],
            counts["finished"],
            counts["in_progress"],
            today,
        )

    def _get_most_recent_update_date(self, event, service_orders):
        """Calcula a data de atualização mais recente entre evento e suas OS"""
        from datetime import datetime, time

        from django.utils import timezone as django_timezone

        dates_to_compare = []

        # Função auxiliar para normalizar datas para timezone-aware
        def normalize_date(date_value):
            if date_value is None:
                return None

            # Se é um datetime já timezone-aware, usar como está
            if hasattr(date_value, "tzinfo") and date_value.tzinfo is not None:
                return date_value

            # Se é um datetime naive, converter para timezone-aware
            if hasattr(date_value, "date") and hasattr(date_value, "time"):
                return django_timezone.make_aware(date_value)

            # Se é um date, converter para datetime timezone-aware
            if hasattr(date_value, "year") and not hasattr(date_value, "time"):
                naive_datetime = datetime.combine(date_value, time.min)
                return django_timezone.make_aware(naive_datetime)

            return date_value

        # Adicionar date_updated do evento se existir, senão date_created
        if event.date_updated:
            dates_to_compare.append(normalize_date(event.date_updated))
        else:
            dates_to_compare.append(normalize_date(event.date_created))

        # Adicionar date_updated de cada OS se existir, senão date_created (order_date)
        for order in service_orders:
            if hasattr(order, "date_updated") and order.date_updated:
                dates_to_compare.append(normalize_date(order.date_updated))
            else:
                # Se não tem date_updated, usar date_created (data e hora de criação da OS)
                dates_to_compare.append(normalize_date(order.date_created))

        # Filtrar valores None
        dates_to_compare = [d for d in dates_to_compare if d is not None]

        # Retornar a data mais recente, ou date_created do evento se não houver nada
        if dates_to_compare:
            return max(dates_to_compare)
        else:
            return normalize_date(event.date_created)

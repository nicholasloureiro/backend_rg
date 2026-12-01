from django.utils import translation
from rest_framework import serializers
from drf_spectacular.utils import extend_schema_field, OpenApiTypes

from accounts.serializers import PersonSerializer
from products.serializers import (
    ColorCatalogueSerializer,
    ProductSerializer,
    TemporaryProductSerializer,
)

from .models import (
    Event,
    EventParticipant,
    RefusalReason,
    ServiceOrder,
    ServiceOrderItem,
    ServiceOrderPhase,
)
from .order_items import ACCESSORY_TEXT_LIMITS, ITEM_TEXT_LIMITS, MAX_CONJUNTO
from .payments import MAX_PARCELAS, is_readable_payment_date

# LANGUAGE_CODE do projeto é en-us; as mensagens que chegam ao atendente vão em pt-BR.
TEXT_ERRORS = {
    "max_length": "Use no máximo {max_length} caracteres.",
    "required": "Este campo é obrigatório.",
    "blank": "Este campo não pode ficar em branco.",
    "invalid": "Texto inválido.",
}
INTEGER_ERRORS = {
    "invalid": "Informe um número inteiro.",
    "min_value": "O valor mínimo é {min_value}.",
    "max_value": "O valor máximo é {max_value}.",
    "max_string_length": "Número grande demais.",
}
BOOLEAN_ERRORS = {"invalid": "Informe verdadeiro ou falso."}
# O catálogo pt_BR do DRF traduz estes, mas mostra os formatos como YYYY-MM-DD.
DATE_ERRORS = {"invalid": "Data inválida. Use AAAA-MM-DD."}
DATETIME_ERRORS = {
    "invalid": "Data e hora inválidas. Use AAAA-MM-DDTHH:MM.",
    "date": "Informe data e hora, não só a data.",
}


class PtBrErrorsMixin:
    """Valida com o catálogo pt_BR do DRF ativo.

    LANGUAGE_CODE é en-us, então "required", "null", "max_length", "invalid"
    etc. saíam em inglês nas respostas 400 que o atendente lê. Os textos do DRF
    são formatados no momento do erro, por isso basta ativar o idioma aqui.
    """

    def is_valid(self, *args, **kwargs):
        with translation.override("pt-br"):
            return super().is_valid(*args, **kwargs)


class ServiceOrderPhaseSerializer(serializers.ModelSerializer):
    class Meta:
        model = ServiceOrderPhase
        fields = "__all__"


class RefusalReasonSerializer(serializers.ModelSerializer):
    """Serializer para motivos de recusa/cancelamento"""

    class Meta:
        model = RefusalReason
        fields = ["id", "name"]


class ServiceOrderItemSerializer(serializers.ModelSerializer):
    product = ProductSerializer(read_only=True)
    temporary_product = TemporaryProductSerializer(read_only=True)
    color_catalogue = ColorCatalogueSerializer(read_only=True)

    class Meta:
        model = ServiceOrderItem
        fields = "__all__"


class ServiceOrderSerializer(serializers.ModelSerializer):
    renter = PersonSerializer(read_only=True)
    employee = PersonSerializer(read_only=True)
    attendant = PersonSerializer(read_only=True)
    items = ServiceOrderItemSerializer(many=True, read_only=True)
    service_order_phase = ServiceOrderPhaseSerializer(read_only=True)
    event_date = serializers.SerializerMethodField(help_text="Data do evento vinculado")
    event_name = serializers.SerializerMethodField(help_text="Nome do evento vinculado")

    class Meta:
        model = ServiceOrder
        fields = "__all__"

    @extend_schema_field(OpenApiTypes.DATE)
    def get_event_date(self, obj):
        """Retorna a data do evento vinculado"""
        if obj.event and obj.event.event_date:
            if hasattr(obj.event.event_date, "date"):
                return obj.event.event_date.date()
            return obj.event.event_date
        return None

    @extend_schema_field(OpenApiTypes.STR)
    def get_event_name(self, obj):
        """Retorna o nome do evento vinculado"""
        return obj.event.name if obj.event else None


# ========== SERIALIZERS PARA DASHBOARD ESTILO LOOKER ==========


class DashboardKPISerializer(serializers.Serializer):
    """KPIs principais do dashboard (cards superiores)"""

    total_recebido = serializers.DecimalField(
        max_digits=14, decimal_places=2, help_text="Total recebido (sinal + restante pago)"
    )
    total_vendido = serializers.DecimalField(
        max_digits=14, decimal_places=2, help_text="Total vendido (valor das OS confirmadas)"
    )
    total_atendimentos = serializers.IntegerField(help_text="Total de atendimentos")
    atendimentos_fechados = serializers.IntegerField(
        help_text="Atendimentos fechados (convertidos)"
    )
    atendimentos_nao_fechados = serializers.IntegerField(
        help_text="Atendimentos não fechados (recusados/pendentes)"
    )
    taxa_conversao = serializers.FloatField(help_text="Taxa de conversão em percentual")


class AtendenteTaxaConversaoSerializer(serializers.Serializer):
    """Taxa de conversão por atendente"""

    id = serializers.IntegerField(help_text="ID do atendente")
    nome = serializers.CharField(help_text="Nome do atendente")
    taxa_conversao = serializers.FloatField(help_text="Taxa de conversão em percentual")
    num_atendimentos = serializers.IntegerField(help_text="Número de atendimentos")
    num_fechados = serializers.IntegerField(help_text="Número de atendimentos fechados")


class AtendenteTotalVendidoSerializer(serializers.Serializer):
    """Total vendido por atendente"""

    id = serializers.IntegerField(help_text="ID do atendente")
    nome = serializers.CharField(help_text="Nome do atendente")
    total_vendido = serializers.DecimalField(
        max_digits=14, decimal_places=2, help_text="Total vendido pelo atendente"
    )
    num_atendimentos = serializers.IntegerField(help_text="Número de atendimentos fechados")


class TipoClienteChartSerializer(serializers.Serializer):
    """Dados para gráfico de atendimentos por tipo de cliente (renter_role)"""

    tipo = serializers.CharField(help_text="Tipo de cliente (PADRINHO, NOIVO, etc.)")
    atendimentos_fechados = serializers.IntegerField(help_text="Atendimentos fechados")
    total_vendido = serializers.DecimalField(
        max_digits=14, decimal_places=2, help_text="Total vendido para esse tipo"
    )


class CanalOrigemChartSerializer(serializers.Serializer):
    """Dados para gráfico de atendimentos por canal de origem (came_from)"""

    canal = serializers.CharField(help_text="Canal de origem (INDICAÇÃO, FACEBOOK, etc.)")
    atendimentos = serializers.IntegerField(help_text="Total de atendimentos")
    atendimentos_fechados = serializers.IntegerField(help_text="Atendimentos fechados")


class AtendenteFilterSerializer(serializers.Serializer):
    """Serializer para opção de filtro de atendente"""
    
    id = serializers.IntegerField(help_text="ID do atendente")
    nome = serializers.CharField(help_text="Nome do atendente")


class DashboardFiltersSerializer(serializers.Serializer):
    """Filtros disponíveis no dashboard"""

    atendentes = AtendenteFilterSerializer(
        many=True, help_text="Lista de atendentes disponíveis"
    )
    tipos_cliente = serializers.ListField(
        child=serializers.CharField(), help_text="Lista de tipos de cliente disponíveis (PADRINHO, NOIVO, etc.)"
    )
    formas_pagamento = serializers.ListField(
        child=serializers.CharField(), help_text="Lista de formas de pagamento disponíveis (PIX, CARTÃO, etc.)"
    )
    canais_origem = serializers.ListField(
        child=serializers.CharField(), help_text="Lista de canais de origem disponíveis (INDICAÇÃO, FACEBOOK, etc.)"
    )


class DashboardPeriodoSerializer(serializers.Serializer):
    """Serializer para o período do dashboard"""
    
    data_inicio = serializers.DateField(help_text="Data inicial do período (YYYY-MM-DD)")
    data_fim = serializers.DateField(help_text="Data final do período (YYYY-MM-DD)")


class ServiceOrderDashboardResponseSerializer(serializers.Serializer):
    """Serializer para resposta completa do dashboard analítico estilo Looker"""

    # KPIs principais (cards superiores)
    kpis = DashboardKPISerializer(help_text="KPIs principais do dashboard")

    # Tabelas de atendentes
    atendentes_taxa_conversao = AtendenteTaxaConversaoSerializer(
        many=True, help_text="Taxa de conversão por atendente (ordenado por taxa)"
    )
    atendentes_total_vendido = AtendenteTotalVendidoSerializer(
        many=True, help_text="Total vendido por atendente (ordenado por valor)"
    )

    # Gráficos
    grafico_tipo_cliente = TipoClienteChartSerializer(
        many=True, help_text="Dados para gráfico por tipo de cliente"
    )
    grafico_canal_origem = CanalOrigemChartSerializer(
        many=True, help_text="Dados para gráfico por canal de origem"
    )

    # Filtros disponíveis
    filtros_disponiveis = DashboardFiltersSerializer(
        help_text="Opções de filtros disponíveis"
    )

    # Período aplicado
    periodo = DashboardPeriodoSerializer(help_text="Período dos dados aplicado")


# Serializers adicionais para corrigir erros do Swagger


class ServiceOrderClientSerializer(serializers.Serializer):
    """Serializer para dados do cliente da ordem de serviço"""

    order_id = serializers.IntegerField(help_text="ID da ordem de serviço")
    id = serializers.IntegerField(help_text="ID do cliente")
    nome = serializers.CharField(help_text="Nome do cliente")
    cpf = serializers.CharField(help_text="CPF do cliente", allow_null=True, allow_blank=True)
    is_infant = serializers.BooleanField(
        help_text="Se True, cliente é infantil e CPF é um identificador CRIANCA-xxx"
    )
    telefones = serializers.ListField(
        child=serializers.CharField(), help_text="Lista de telefones"
    )
    enderecos = serializers.ListField(
        child=serializers.DictField(), help_text="Lista de endereços"
    )


class ServiceOrderMarkPaidSerializer(serializers.Serializer):
    """Serializer para marcar ordem como paga"""

    pass


class ServiceOrderRefuseSerializer(serializers.Serializer):
    """Serializer para recusar ordem de serviço"""

    justification_refusal = serializers.CharField(
        required=False,
        allow_blank=True,
        help_text="Justificativa detalhada da recusa (opcional)",
    )
    justification_reason_id = serializers.IntegerField(
        required=True, help_text="ID do motivo de recusa"
    )


def _parcelas_field():
    return serializers.IntegerField(
        required=False,
        allow_null=True,
        min_value=1,
        max_value=MAX_PARCELAS,
        error_messages=INTEGER_ERRORS,
        help_text="Número de parcelas (guardado só para crédito)",
    )


class PaymentFormItemSerializer(serializers.Serializer):
    """Item de forma de pagamento"""
    amount = serializers.DecimalField(max_digits=10, decimal_places=2, help_text="Valor do pagamento")
    forma_pagamento = serializers.CharField(max_length=50, help_text="Forma de pagamento")
    parcelas = _parcelas_field()
    voucher_id = serializers.IntegerField(
        required=False,
        allow_null=True,
        error_messages=INTEGER_ERRORS,
        help_text="Voucher usado (obrigatório quando a forma é voucher)",
    )


class ServiceOrderMarkRetrievedSerializer(PtBrErrorsMixin, serializers.Serializer):
    """Serializer para marcar ordem de serviço como retirada"""

    receive_remaining_payment = serializers.BooleanField(
        required=False, default=False, error_messages=BOOLEAN_ERRORS, help_text="Indica se o cliente está pagando o restante na retirada"
    )
    remaining_amount = serializers.DecimalField(
        max_digits=10, decimal_places=2, required=False, allow_null=True, help_text="Valor total sendo pago na retirada"
    )
    payment_forms = serializers.ListField(
        child=PaymentFormItemSerializer(),
        required=False, allow_empty=True, help_text="Lista de formas de pagamento"
    )


class VirtualPaymentItemSerializer(serializers.Serializer):
    """Item de pagamento para OS virtual"""
    amount = serializers.DecimalField(max_digits=10, decimal_places=2, help_text="Valor do pagamento")
    forma_pagamento = serializers.CharField(max_length=50, help_text="Forma de pagamento")
    data = serializers.DateTimeField(
        required=False, allow_null=True, error_messages=DATETIME_ERRORS, help_text="Data do pagamento"
    )
    parcelas = _parcelas_field()


class VirtualServiceOrderCreateSerializer(PtBrErrorsMixin, serializers.Serializer):
    """Serializer para criar OS virtual de lançamento de pagamento"""
    renter_id = serializers.IntegerField(required=False, allow_null=True, help_text="ID do cliente (opcional para OS virtual)")
    client_name = serializers.CharField(
        required=False,
        allow_blank=True,
        allow_null=True,
        max_length=255,
        help_text="Nome do cliente (quando não cadastrado)"
    )
    total_value = serializers.DecimalField(max_digits=10, decimal_places=2, help_text="Valor total")
    sinal = VirtualPaymentItemSerializer(required=False, allow_null=True, help_text="Pagamento do sinal")
    restante = VirtualPaymentItemSerializer(required=False, allow_null=True, help_text="Pagamento do restante")
    indenizacao = VirtualPaymentItemSerializer(required=False, allow_null=True, help_text="Pagamento de indenização")
    estorno = VirtualPaymentItemSerializer(required=False, allow_null=True, help_text="Estorno (dinheiro saindo, será registrado como negativo)")
    observations = serializers.CharField(required=False, allow_blank=True, allow_null=True, help_text="Observações")


class ServiceOrderListByPhaseSerializer(serializers.Serializer):
    """Serializer para listagem de ordens por fase com dados do cliente"""

    # Dados da OS
    id = serializers.IntegerField(help_text="ID da ordem de serviço")
    total_value = serializers.DecimalField(
        max_digits=10, decimal_places=2, help_text="Valor total"
    )
    advance_payment = serializers.DecimalField(
        max_digits=10, decimal_places=2, help_text="Valor pago"
    )
    esta_atrasada = serializers.BooleanField(
        help_text="Flag indicando se a OS está atrasada (retirada ou devolução)"
    )
    remaining_payment = serializers.DecimalField(
        max_digits=10, decimal_places=2, help_text="Valor restante"
    )
    employee_name = serializers.CharField(help_text="Nome do atendente")
    attendant_name = serializers.CharField(help_text="Nome do recepcionista")
    order_date = serializers.DateField(help_text="Data de criação da OS")
    prova_date = serializers.DateField(help_text="Data da prova", allow_null=True)
    retirada_date = serializers.DateField(help_text="Data de retirada", allow_null=True)
    devolucao_date = serializers.DateField(
        help_text="Data de devolução", allow_null=True
    )
    production_date = serializers.DateField(
        help_text="Data em que a OS foi movida para produção", allow_null=True
    )
    justificativa_atraso = serializers.CharField(
        help_text="Justificativa do atraso (quando aplicável)",
        allow_null=True,
        allow_blank=True,
    )

    # Dados de recusa/cancelamento
    justification_refusal = serializers.CharField(
        help_text="Justificativa detalhada da recusa (texto livre)",
        allow_null=True,
        allow_blank=True,
    )
    justification_reason = serializers.CharField(
        help_text="Motivo estruturado da recusa",
        allow_null=True,
        allow_blank=True,
    )

    # Datas adicionais
    data_recusa = serializers.DateField(
        help_text="Data em que a OS foi recusada", allow_null=True
    )
    data_finalizado = serializers.DateField(
        help_text="Data em que a OS foi finalizada", allow_null=True
    )

    # Dados do evento vinculado
    event_date = serializers.DateField(
        help_text="Data do evento vinculado", allow_null=True
    )
    event_name = serializers.CharField(
        help_text="Nome do evento vinculado", allow_null=True
    )

    # Dados do cliente
    client = serializers.DictField(help_text="Dados completos do cliente")

    # Dados da ordem de serviço formatados para o frontend
    ordem_servico = serializers.DictField(
        help_text="Dados completos da OS no formato do frontend",
        allow_null=True,
    )


# Serializer para o payload do frontend
class FrontendOrderItemSerializer(serializers.Serializer):
    """Serializer para itens de roupa do payload do frontend"""

    tipo = serializers.CharField(
        max_length=ITEM_TEXT_LIMITS["tipo"],
        error_messages=TEXT_ERRORS,
        help_text="Tipo do produto (paleto, camisa, calca, etc)"
    )
    numero = serializers.CharField(
        max_length=ITEM_TEXT_LIMITS["numero"],
        error_messages=TEXT_ERRORS,
        required=False,
        allow_blank=True,
        allow_null=True,
        help_text="Número/tamanho do item",
    )
    cor = serializers.CharField(
        max_length=ITEM_TEXT_LIMITS["cor"],
        error_messages=TEXT_ERRORS,
        required=False, allow_blank=True, allow_null=True, help_text="Cor do produto"
    )
    manga = serializers.CharField(
        max_length=ITEM_TEXT_LIMITS["manga"],
        error_messages=TEXT_ERRORS,
        required=False, allow_blank=True, allow_null=True, help_text="Tamanho da manga"
    )
    marca = serializers.CharField(
        max_length=ITEM_TEXT_LIMITS["marca"],
        error_messages=TEXT_ERRORS,
        required=False, allow_blank=True, allow_null=True, help_text="Marca do produto"
    )
    ajuste = serializers.CharField(
        max_length=ITEM_TEXT_LIMITS["ajuste"],
        error_messages=TEXT_ERRORS,
        required=False, allow_blank=True, allow_null=True, help_text="Ajuste necessário"
    )
    extras = serializers.CharField(
        max_length=ITEM_TEXT_LIMITS["extras"],
        error_messages=TEXT_ERRORS,
        required=False,
        allow_blank=True,
        allow_null=True,
        help_text="Informações extras",
    )
    cintura = serializers.CharField(
        max_length=ITEM_TEXT_LIMITS["cintura"],
        error_messages=TEXT_ERRORS,
        required=False,
        allow_blank=True,
        allow_null=True,
        help_text="Tamanho da cintura",
    )
    perna = serializers.CharField(
        max_length=ITEM_TEXT_LIMITS["perna"],
        error_messages=TEXT_ERRORS,
        required=False,
        allow_blank=True,
        allow_null=True,
        help_text="Comprimento da perna",
    )
    ajuste_cintura = serializers.CharField(
        max_length=ITEM_TEXT_LIMITS["ajuste_cintura"],
        error_messages=TEXT_ERRORS,
        required=False, allow_blank=True, allow_null=True, help_text="Ajuste da cintura"
    )
    ajuste_comprimento = serializers.CharField(
        max_length=ITEM_TEXT_LIMITS["ajuste_comprimento"],
        error_messages=TEXT_ERRORS,
        required=False,
        allow_blank=True,
        allow_null=True,
        help_text="Ajuste do comprimento",
    )
    venda = serializers.BooleanField(
        required=False, default=False, help_text="Indica se o item foi vendido"
    )
    conjunto = serializers.IntegerField(
        required=False,
        allow_null=True,
        min_value=1,
        max_value=MAX_CONJUNTO,
        error_messages=INTEGER_ERRORS,
        help_text="Traje ao qual a peça pertence (1, 2, ...); padrão 1",
    )


class FrontendAccessorySerializer(serializers.Serializer):
    """Serializer para acessórios do payload do frontend"""

    tipo = serializers.CharField(
        max_length=ACCESSORY_TEXT_LIMITS["tipo"],
        error_messages=TEXT_ERRORS,help_text="Tipo do acessório")
    cor = serializers.CharField(
        max_length=ACCESSORY_TEXT_LIMITS["cor"],
        error_messages=TEXT_ERRORS,
        required=False, allow_blank=True, allow_null=True, help_text="Cor do acessório"
    )
    numero = serializers.CharField(
        max_length=ACCESSORY_TEXT_LIMITS["numero"],
        error_messages=TEXT_ERRORS,
        required=False,
        allow_blank=True,
        allow_null=True,
        help_text="Número/tamanho do acessório",
    )
    descricao = serializers.CharField(
        max_length=ACCESSORY_TEXT_LIMITS["descricao"],
        error_messages=TEXT_ERRORS,
        required=False,
        allow_blank=True,
        allow_null=True,
        help_text="Descrição do acessório",
    )
    marca = serializers.CharField(
        max_length=ACCESSORY_TEXT_LIMITS["marca"],
        error_messages=TEXT_ERRORS,
        required=False,
        allow_blank=True,
        allow_null=True,
        help_text="Marca do acessório",
    )
    extensor = serializers.BooleanField(
        required=False, default=False, help_text="Se possui extensor"
    )
    venda = serializers.BooleanField(
        required=False, default=False, help_text="Indica se o acessório foi vendido"
    )
    conjunto = serializers.IntegerField(
        required=False,
        allow_null=True,
        min_value=1,
        max_value=MAX_CONJUNTO,
        error_messages=INTEGER_ERRORS,
        help_text="Traje ao qual a peça pertence (1, 2, ...); padrão 1",
    )


class FrontendPaymentItemSerializer(serializers.Serializer):
    """Serializer para item individual de pagamento"""

    amount = serializers.DecimalField(
        max_digits=10,
        decimal_places=2,
        required=False,
        allow_null=True,
        help_text="Valor do pagamento",
    )
    forma_pagamento = serializers.CharField(
        required=False,
        allow_null=True,
        allow_blank=True,
        help_text="Forma de pagamento (credito, dinheiro, etc)",
    )
    id = serializers.CharField(
        required=False,
        allow_null=True,
        allow_blank=True,
        max_length=64,
        error_messages=TEXT_ERRORS,
        help_text="Id do lançamento já gravado (mantém id e data na reconciliação)",
    )
    data = serializers.CharField(
        required=False,
        allow_null=True,
        allow_blank=True,
        max_length=64,
        error_messages=TEXT_ERRORS,
        help_text="Data (AAAA-MM-DD) ou data e hora ISO de um lançamento novo",
    )
    parcelas = serializers.IntegerField(
        required=False,
        allow_null=True,
        min_value=1,
        max_value=24,
        error_messages=INTEGER_ERRORS,
        help_text="Número de parcelas (guardado só para crédito)",
    )

    def validate_data(self, value):
        if value in (None, ""):
            return None
        if not is_readable_payment_date(value):
            raise serializers.ValidationError(
                "Data inválida. Use AAAA-MM-DD ou data e hora ISO."
            )
        return value


class FrontendSignalSerializer(serializers.Serializer):
    """Serializer para dados do sinal"""

    total = serializers.DecimalField(
        max_digits=10, decimal_places=2, required=False, allow_null=True, help_text="Valor total do sinal"
    )
    pagamentos = FrontendPaymentItemSerializer(
        many=True, required=False, help_text="Lista de pagamentos do sinal"
    )


class FrontendPaymentSerializer(serializers.Serializer):
    """Serializer para dados de pagamento do payload do frontend"""

    total = serializers.DecimalField(
        max_digits=10, decimal_places=2, required=False, allow_null=True, help_text="Valor total"
    )
    sinal = FrontendSignalSerializer(required=False, help_text="Dados do sinal")
    restante = serializers.DecimalField(
        max_digits=10, decimal_places=2, required=False, allow_null=True, help_text="Valor restante"
    )
    forma_pagamento = serializers.CharField(
        required=False,
        allow_blank=True,
        allow_null=True,
        help_text="Forma de pagamento principal (fallback se não vier nos pagamentos do sinal)",
    )


class NullableDateField(serializers.DateField):
    """DateField that treats empty strings as None"""

    def to_internal_value(self, data):
        if data == "" or data is None:
            return None
        return super().to_internal_value(data)


class FrontendOrderServiceSerializer(serializers.Serializer):
    """Serializer para dados da ordem de serviço do payload do frontend"""

    data_pedido = NullableDateField(required=False, allow_null=True, help_text="Data do pedido")
    data_evento = NullableDateField(
        required=False, allow_null=True, help_text="Data do evento"
    )
    data_retirada = NullableDateField(required=False, allow_null=True, help_text="Data de retirada")
    data_prova = NullableDateField(
        required=False, allow_null=True, help_text="Data da prova"
    )
    data_devolucao = NullableDateField(
        required=False, allow_null=True, help_text="Data de devolução"
    )
    ocasiao = serializers.CharField(
        required=False, allow_blank=True, help_text="Papel do cliente no evento (NOIVO, PADRINHO, etc.) - Atualiza renter_role"
    )
    origem = serializers.CharField(
        required=False, allow_blank=True, help_text="Canal de origem (CLIENTE, INDICAÇÃO, FACEBOOK, etc.) - Atualiza came_from"
    )
    modalidade = serializers.ChoiceField(
        choices=[
            ("Aluguel", "Aluguel"),
            ("Compra", "Compra"),
            ("Aluguel + Venda", "Aluguel + Venda"),
            ("Venda", "Venda"),
        ],
        required=False,
        help_text="Modalidade do serviço",
    )
    employee_id = serializers.IntegerField(
        required=False,
        allow_null=True,
        help_text="ID do atendente/recepcionista responsável",
    )
    itens = FrontendOrderItemSerializer(
        many=True, required=False, help_text="Lista de itens"
    )
    acessorios = FrontendAccessorySerializer(
        many=True, required=False, help_text="Lista de acessórios"
    )
    pagamento = FrontendPaymentSerializer(
        required=False, help_text="Dados de pagamento"
    )
    is_partnership = serializers.BooleanField(
        required=False,
        allow_null=True,
        error_messages=BOOLEAN_ERRORS,
        help_text="OS de parceria (só administrador altera; permite valor zero)",
    )
    partnership_type = serializers.CharField(
        required=False,
        allow_null=True,
        allow_blank=True,
        max_length=50,
        error_messages=TEXT_ERRORS,
        help_text="Tipo de parceria: PARCERIA ou LINK",
    )
    partnership_authorized_by_id = serializers.IntegerField(
        required=False,
        allow_null=True,
        error_messages=INTEGER_ERRORS,
        help_text="Administrador que autorizou (padrão: quem marca a parceria)",
    )
    observacoes = serializers.CharField(
        required=False,
        allow_null=True,
        allow_blank=True,
        trim_whitespace=False,
        error_messages=TEXT_ERRORS,
        help_text="Observações da OS (null mantém, vazio apaga)",
    )
    event_id = serializers.IntegerField(
        required=False,
        allow_null=True,
        error_messages=INTEGER_ERRORS,
        help_text="Evento vinculado (null desvincula; ausente mantém)",
    )
    contract_template_id = serializers.IntegerField(
        required=False,
        allow_null=True,
        error_messages=INTEGER_ERRORS,
        help_text="Versão do contrato da OS (só administrador troca; null mantém)",
    )


class FrontendContactSerializer(serializers.Serializer):
    """Serializer para contatos do cliente do payload do frontend"""

    tipo = serializers.CharField(help_text="Tipo de contato (telefone, email, etc)", required=False, allow_blank=True)
    valor = serializers.CharField(help_text="Valor do contato", required=False, allow_blank=True)


class FrontendAddressSerializer(serializers.Serializer):
    """Serializer para endereços do cliente do payload do frontend"""

    cep = serializers.CharField(help_text="CEP", required=False, allow_blank=True)
    rua = serializers.CharField(help_text="Rua", required=False, allow_blank=True)
    numero = serializers.CharField(help_text="Número", required=False, allow_blank=True)
    bairro = serializers.CharField(help_text="Bairro", required=False, allow_blank=True)
    cidade = serializers.CharField(help_text="Cidade", required=False, allow_blank=True)
    complemento = serializers.CharField(
        help_text="Complemento do endereço", allow_blank=True, required=False
    )


class FrontendClientSerializer(serializers.Serializer):
    """Serializer para dados do cliente do payload do frontend.

    CPF é obrigatório no update da OS (diferente da triagem onde é opcional),
    exceto quando is_infant=True (cliente infantil sem CPF).
    """

    nome = serializers.CharField(required=False, help_text="Nome do cliente", allow_blank=True)
    cpf = serializers.CharField(
        required=False,
        allow_blank=True,
        allow_null=True,
        help_text="CPF do cliente (obrigatório no update da OS, exceto quando is_infant=True)"
    )
    is_infant = serializers.BooleanField(
        required=False,
        default=False,
        help_text="Se True, cliente é infantil e CPF não é obrigatório. Um identificador CRIANCA-xxx será gerado."
    )
    email = serializers.EmailField(
        help_text="Email do cliente", required=False, allow_blank=True, allow_null=True
    )
    contatos = FrontendContactSerializer(
        many=True, required=False, help_text="Lista de contatos"
    )
    enderecos = FrontendAddressSerializer(
        many=True, required=False, help_text="Lista de endereços"
    )
    id = serializers.IntegerField(
        required=False,
        allow_null=True,
        help_text="Id do cadastro escolhido. Igual ao dono do CPF = usar o cadastro existente.",
    )
    usar_cliente_existente = serializers.BooleanField(
        required=False,
        default=False,
        help_text=(
            "CPF de outra pessoa: true vincula a OS ao cadastro existente sem mudar "
            "nome nem CPF dele; sem isso o servidor responde 409 cpf_ja_cadastrado."
        ),
    )


class FrontendServiceOrderUpdateSerializer(serializers.Serializer):
    """Serializer completo para o payload do frontend - todos os campos opcionais para permitir atualizações parciais"""

    ordem_servico = FrontendOrderServiceSerializer(
        required=False, help_text="Dados da ordem de serviço"
    )
    cliente = FrontendClientSerializer(required=False, help_text="Dados do cliente")
    usar_cliente_existente = serializers.BooleanField(
        required=False, default=False, help_text="O mesmo que cliente.usar_cliente_existente."
    )

    # Serializers for finance summary endpoint
class ServiceOrderFinanceTransactionSerializer(serializers.Serializer):
    order_id = serializers.IntegerField(help_text="ID da ordem de serviço")
    transaction_type = serializers.CharField(
        help_text="Tipo da transação (sinal/restante/indenizacao)")
    amount = serializers.DecimalField(
        max_digits=10, decimal_places=2, help_text="Valor da transação")
    entry_id = serializers.CharField(
        allow_null=True, required=False,
        help_text="Id do lançamento no livro (nulo nas linhas de OS antigas sem livro)")
    payment_method = serializers.CharField(
        allow_null=True, required=False,
        help_text="Forma de pagamento canônica (pix, credito...; nao_informado quando vazia)")
    payment_method_label = serializers.CharField(
        required=False, help_text="Nome da forma para exibir (ex.: Crédito)")
    parcelas = serializers.IntegerField(
        allow_null=True, required=False, help_text="Parcelas (só crédito)")
    date = serializers.DateField(
        allow_null=True, required=False, help_text="Data do pagamento em São Paulo")
    time = serializers.TimeField(
        allow_null=True, required=False,
        help_text="Hora do pagamento em São Paulo; nula quando só há a data")
    phase = serializers.CharField(
        allow_null=True, required=False, help_text="Fase atual da OS (nula em OS virtual)")
    is_virtual = serializers.BooleanField(
        required=False, default=False, help_text="Indica se a transação é de uma OS virtual")
    client_name = serializers.CharField(allow_null=True, required=False, help_text="Nome do cliente")
    description = serializers.CharField(allow_null=True, required=False, help_text="Descrição/observações")
    is_non_cash = serializers.BooleanField(
        required=False, default=False,
        help_text="Pagamento com voucher: não é dinheiro entrando e fica fora de total_amount")
    order_cancelled = serializers.BooleanField(
        required=False, default=False, help_text="A OS do lançamento está CANCELADA")


class ServiceOrderFinanceSummarySerializer(serializers.Serializer):
    count = serializers.IntegerField(help_text="Número total de transações (mesmo que total_transactions)")
    page = serializers.IntegerField(help_text="Página atual (1-based)")
    page_size = serializers.IntegerField(help_text="Quantidade de itens por página")
    total_pages = serializers.IntegerField(help_text="Total de páginas disponíveis")
    total_transactions = serializers.IntegerField(help_text="Número total de transações")
    total_amount = serializers.DecimalField(
        max_digits=14, decimal_places=2,
        help_text="Total recebido de TODAS as transações filtradas (não paginado), sem voucher")
    total_voucher = serializers.DecimalField(
        max_digits=14, decimal_places=2, required=False,
        help_text="Soma dos pagamentos com voucher das transações filtradas (não é caixa)")
    transactions = ServiceOrderFinanceTransactionSerializer(many=True, help_text="Lista de transações da página atual")
    totals_by_method = serializers.DictField(
        child=serializers.DecimalField(max_digits=14, decimal_places=2),
        help_text=(
            "Totais por forma canônica de TODAS as transações do período, "
            "ignorando o filtro payment_method"
        ),
    )
    applied_filters = serializers.DictField(
        help_text="Filtros aplicados: start_date, end_date e payment_method (lista canônica)",
    )


# --- Eventos ---


class EventParticipantSerializer(serializers.ModelSerializer):
    person = PersonSerializer(read_only=True)

    class Meta:
        model = EventParticipant
        fields = "__all__"


class EventSerializer(serializers.ModelSerializer):
    participants = EventParticipantSerializer(many=True, read_only=True)

    class Meta:
        model = Event
        fields = "__all__"


class EventCreateSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=255, help_text="Nome do evento")
    description = serializers.CharField(
        required=False, allow_blank=True, help_text="Descrição do evento"
    )
    event_date = serializers.DateField(
        required=False, allow_null=True, help_text="Data do evento (YYYY-MM-DD)"
    )


class EventUpdateSerializer(PtBrErrorsMixin, serializers.Serializer):
    name = serializers.CharField(
        max_length=255, required=False, help_text="Nome do evento"
    )
    description = serializers.CharField(
        required=False, allow_blank=True, help_text="Descrição do evento"
    )
    event_date = serializers.DateField(
        required=False, allow_null=True, error_messages=DATE_ERRORS, help_text="Data do evento (YYYY-MM-DD)"
    )


class EventAddParticipantsSerializer(serializers.Serializer):
    participant_ids = serializers.ListField(
        child=serializers.IntegerField(), help_text="IDs de pessoas a adicionar"
    )


class EventLinkServiceOrderSerializer(PtBrErrorsMixin, serializers.Serializer):
    """Serializer para vincular ordem de serviço a um evento"""

    service_order_id = serializers.IntegerField(help_text="ID da ordem de serviço")
    event_id = serializers.IntegerField(
        allow_null=True, help_text="ID do evento; null desvincula a OS do evento"
    )


class EventStatusSerializer(serializers.Serializer):
    """Serializer para listagem de eventos com status"""

    id = serializers.IntegerField()
    name = serializers.CharField()
    description = serializers.CharField()
    event_date = serializers.DateField(allow_null=True)
    service_orders_count = serializers.IntegerField(
        help_text="Número de ordens de serviço vinculadas"
    )
    status = serializers.CharField(
        help_text="Status do evento: AGENDADO, FINALIZADO, POSSUI PENDÊNCIAS, N/A"
    )
    date_created = serializers.DateTimeField()
    date_updated = serializers.DateTimeField(allow_null=True)


class EventListWithStatusSerializer(serializers.Serializer):
    """Serializer para listagem paginada de eventos com status"""

    count = serializers.IntegerField(help_text="Número total de eventos")
    page = serializers.IntegerField(help_text="Página atual (1-based)")
    page_size = serializers.IntegerField(help_text="Quantidade de itens por página")
    total_pages = serializers.IntegerField(help_text="Total de páginas disponíveis")
    events = EventStatusSerializer(many=True, help_text="Lista de eventos da página atual")


class EventServiceOrderSerializer(serializers.Serializer):
    """Serializer para dados das OS vinculadas ao evento"""

    id = serializers.IntegerField(help_text="ID da ordem de serviço")
    date_created = serializers.DateTimeField(help_text="Data e hora de criação da OS")
    phase = serializers.CharField(
        allow_null=True,
        help_text="Fase atual da OS (PENDENTE, EM_PRODUCAO, AGUARDANDO_RETIRADA, etc.)",
    )
    total_value = serializers.DecimalField(
        max_digits=10, decimal_places=2, help_text="Valor total da OS"
    )
    client_name = serializers.CharField(
        allow_null=True, help_text="Nome do cliente da ordem de serviço"
    )


class EventDetailSerializer(serializers.Serializer):
    """Serializer para detalhamento completo de um evento"""

    id = serializers.IntegerField()
    name = serializers.CharField()
    description = serializers.CharField()
    event_date = serializers.DateField(allow_null=True)
    service_orders_count = serializers.IntegerField(
        help_text="Número de ordens de serviço vinculadas"
    )
    status = serializers.CharField(
        help_text="Status do evento: AGENDADO, FINALIZADO, POSSUI PENDÊNCIAS, N/A"
    )
    date_created = serializers.DateTimeField()
    date_updated = serializers.DateTimeField(
        allow_null=True,
        help_text="Data de atualização mais recente (considerando evento e OS vinculadas)",
    )
    service_orders = EventServiceOrderSerializer(
        many=True, help_text="Lista das ordens de serviço vinculadas ao evento"
    )

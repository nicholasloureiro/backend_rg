from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator
from django.db import models
from django.utils import timezone

from accounts.models import BaseModel, Person
from products.models import Color, ColorCatalogue, Product, TemporaryProduct


class ServiceOrderPhase(BaseModel):
    name = models.CharField(max_length=20)


class RefusalReason(BaseModel):
    """Motivos de recusa (cliente não fechou) e de cancelamento (venda desfeita)."""

    KIND_RECUSA = "RECUSA"
    KIND_CANCELAMENTO = "CANCELAMENTO"
    KIND_CHOICES = [
        (KIND_RECUSA, "Recusa"),
        (KIND_CANCELAMENTO, "Cancelamento"),
    ]

    # O mesmo nome (ex.: OUTROS) existe nas duas listas, por isso a unicidade é
    # por (kind, name) e não mais só pelo nome.
    name = models.CharField(max_length=100, help_text="Nome do motivo")
    kind = models.CharField(
        max_length=20, choices=KIND_CHOICES, default=KIND_RECUSA, help_text="Lista do motivo"
    )
    # Excluir só desativa: OS antigas continuam apontando para o motivo.
    is_active = models.BooleanField(default=True)
    sort_order = models.PositiveIntegerField(default=0)

    class Meta:
        db_table = "refusal_reasons"
        verbose_name = "Motivo de Recusa"
        verbose_name_plural = "Motivos de Recusa"
        constraints = [
            models.UniqueConstraint(fields=["kind", "name"], name="unique_reason_kind_name")
        ]

    def __str__(self):
        return self.name


class ServiceOrder(BaseModel):
    renter = models.ForeignKey(
        Person, on_delete=models.SET_NULL, related_name="service_orders", null=True, blank=True
    )
    employee = models.ForeignKey(
        Person,
        on_delete=models.SET_NULL,
        related_name="employee_service_orders",
        null=True,
    )
    attendant = models.ForeignKey(
        Person,
        on_delete=models.SET_NULL,
        related_name="attendant_service_orders",
        null=True,
    )
    order_date = models.DateField()
    event = models.ForeignKey(
        "Event",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="service_orders",
    )
    renter_role = models.CharField(max_length=255, null=True)
    total_value = models.DecimalField(
        max_digits=10, decimal_places=2, default=0, null=True
    )
    advance_payment = models.DecimalField(
        max_digits=10, decimal_places=2, default=0, null=True
    )
    remaining_payment = models.DecimalField(
        max_digits=10, decimal_places=2, default=0, null=True
    )
    max_payment_date = models.DateField(null=True, default=None)
    payment_method = models.CharField(max_length=255, null=True)
    payment_details = models.JSONField(null=True, blank=True, help_text="Detalhes dos pagamentos [{amount, forma_pagamento}]")
    adjustment_needed = models.BooleanField(default=None, null=True)
    came_from = models.CharField(max_length=255, default=None, null=True)
    purchase = models.BooleanField(default=False)
    service_type = models.CharField(
        max_length=50,
        null=True,
        blank=True,
        help_text="Tipo de serviço (Aluguel, Compra, Aluguel + Venda)",
    )
    observations = models.TextField(null=True, blank=True)
    service_order_phase = models.ForeignKey(
        ServiceOrderPhase, on_delete=models.SET_NULL, null=True
    )
    justification_refusal = models.TextField(null=True, blank=True, default=None)
    justification_reason = models.ForeignKey(
        RefusalReason,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="service_orders",
        help_text="Motivo de recusa/cancelamento",
    )
    prova_date = models.DateField(null=True, blank=True)
    retirada_date = models.DateField(null=True, blank=True)
    devolucao_date = models.DateField(null=True, blank=True)
    data_devolvido = models.DateTimeField(
        null=True, blank=True, help_text="Data e hora em que foi devolvido"
    )
    data_retirado = models.DateTimeField(
        null=True, blank=True, help_text="Data e hora em que foi retirado"
    )
    # Data e hora em que a OS foi recusada (quando fase passa para RECUSADA)
    data_recusa = models.DateField(
        null=True, blank=True, help_text="Data em que a OS foi recusada"
    )
    # Data em que a OS foi finalizada (quando marcada como paga / FINALIZADO)
    data_finalizado = models.DateField(
        null=True, blank=True, help_text="Data em que a OS foi finalizada"
    )
    esta_atrasada = models.BooleanField(
        default=False,
        help_text="Flag indicando se a OS está atrasada (retirada ou devolução)",
    )
    production_date = models.DateField(
        null=True,
        blank=True,
        help_text="Data em que a OS foi movida para produção",
    )
    is_virtual = models.BooleanField(
        default=False,
        help_text="OS virtual apenas para registro de pagamento",
    )
    client_name = models.CharField(
        max_length=255,
        null=True,
        blank=True,
        help_text="Nome do cliente (para OS virtual sem cliente cadastrado)",
    )
    data_resgate = models.DateField(
        null=True,
        blank=True,
        help_text="Data em que a OS foi resgatada (retornada de RECUSADA)",
    )
    is_partnership = models.BooleanField(
        default=False,
        help_text="OS de parceria (permite valor zero)",
    )
    partnership_type = models.CharField(
        max_length=50,
        null=True,
        blank=True,
        choices=[
            ("PARCERIA", "Parceria"),
            ("LINK", "Link"),
        ],
        help_text="Tipo de parceria",
    )
    partnership_authorized_by = models.ForeignKey(
        Person,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="authorized_partnerships",
        help_text="Administrador que autorizou a parceria",
    )
    data_cancelamento = models.DateField(
        null=True, blank=True, help_text="Data em que a OS vendida foi cancelada"
    )
    # No cancelamento total_value passa a ser o dinheiro retido; o valor da venda
    # fica aqui para relatório e para desfazer o cancelamento.
    total_value_original = models.DecimalField(
        max_digits=10, decimal_places=2, null=True, blank=True
    )
    multa_cancelamento = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        null=True,
        blank=True,
        help_text="Parte do valor retido que não virou crédito (multa da cláusula 3)",
    )
    # Versão que o cliente assinou: editar o contrato depois não muda a OS.
    contract_template = models.ForeignKey(
        "ContractTemplate",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="service_orders",
    )

    class Meta:
        db_table = "service_orders"

    def __str__(self):
        renter_name = self.renter.name if self.renter else "Sem cliente"
        return f"OS {self.id} - {renter_name}"

    def save(self, *args, **kwargs):
        # Calcula automaticamente o valor restante
        if self.total_value is not None and self.advance_payment is not None:
            self.remaining_payment = self.total_value - self.advance_payment
        if self._state.adding and self.contract_template_id is None and not self.is_virtual:
            # O contrato vale desde a triagem: a OS impressa para assinar antes de
            # finalizar não pode trocar de texto quando sai uma versão nova.
            self.contract_template = ContractTemplate.objects.filter(is_current=True).first()
        super().save(*args, **kwargs)

    def is_atrasada(self):
        today = timezone.now().date()
        # Considera atraso se devolução já passou e não está concluída
        return (
            self.devolucao_date
            and self.devolucao_date < today
            and self.service_order_phase
            and self.service_order_phase.name not in ["FINALIZADO", "RECUSADA", "CANCELADA"]
        )

    def is_hoje(self):
        today = timezone.now().date()
        return (
            (
                self.prova_date == today
                or self.retirada_date == today
                or self.devolucao_date == today
            )
            and self.service_order_phase
            and self.service_order_phase.name not in ["FINALIZADO", "RECUSADA", "CANCELADA"]
        )

    def is_proximos_10_dias(self):
        today = timezone.now().date()
        in_10 = today + timezone.timedelta(days=10)
        return (
            (self.devolucao_date and today < self.devolucao_date <= in_10)
            and self.service_order_phase
            and self.service_order_phase.name not in ["FINALIZADO", "RECUSADA", "CANCELADA"]
        )

    def tipo_evento(self):
        # Retorna o tipo do evento para dashboard: prova, retirada, devolucao
        if self.prova_date:
            return "prova"
        if self.retirada_date:
            return "retirada"
        if self.devolucao_date:
            return "devolucao"
        return "outro"


class ServiceOrderItem(BaseModel):
    service_order = models.ForeignKey(
        ServiceOrder, related_name="items", on_delete=models.CASCADE
    )
    temporary_product = models.ForeignKey(
        TemporaryProduct,
        related_name="order_items",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
    )
    product = models.ForeignKey(
        Product,
        related_name="order_items",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
    )
    color_catalogue = models.ForeignKey(
        ColorCatalogue,
        related_name="order_items",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
    )
    color = models.ForeignKey(
        Color,
        related_name="order_items_color",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
    )
    adjustment_needed = models.BooleanField(default=False)
    adjustment_value = models.IntegerField(null=True)
    adjustment_notes = models.CharField(max_length=255, null=True, blank=True)
    # Um cliente pode levar mais de um traje na mesma OS (ex.: casamento e
    # recepção); `conjunto` agrupa as peças de cada traje e `position` guarda a
    # ordem em que o atendente as lançou, para a OS impressa sair igual à tela.
    conjunto = models.PositiveSmallIntegerField(default=1)
    position = models.PositiveIntegerField(default=0)

    class Meta:
        db_table = "service_order_items"
        ordering = ["conjunto", "position", "id"]

    def __str__(self):
        prod_desc = self.product if self.product else self.temporary_product
        return f"{self.service_order.id} - {prod_desc}"

    def clean(self):
        # Garante que só um dos campos seja preenchido
        if not self.product and not self.temporary_product:
            raise ValidationError("Item deve ter um produto ou produto temporário")
        if self.product and self.temporary_product:
            raise ValidationError(
                "Item não pode ter produto e produto temporário simultaneamente"
            )


class Event(BaseModel):
    name = models.CharField(max_length=255, db_index=True)
    description = models.TextField(null=True, blank=True)
    event_date = models.DateField(null=True, blank=True, help_text="Data do evento")

    class Meta:
        db_table = "events"

    def __str__(self):
        return f"Evento: {self.name} - {self.event_date}"


class EventParticipant(BaseModel):
    event = models.ForeignKey(
        Event, related_name="participants", on_delete=models.CASCADE
    )
    person = models.ForeignKey(
        Person, related_name="event_participations", on_delete=models.CASCADE
    )

    class Meta:
        db_table = "event_participants"
        constraints = [
            models.UniqueConstraint(
                fields=["event", "person"], name="unique_event_person"
            )
        ]

    def __str__(self):
        return f"{self.person.name} em {self.event.name}"


class Voucher(BaseModel):
    """Crédito do cliente na loja (contrato, cláusulas 3 e 7)."""

    ORIGIN_CANCELAMENTO = "CANCELAMENTO"
    ORIGIN_MANUAL = "MANUAL"
    ORIGIN_CREDITO_LOJA = "CREDITO_LOJA"
    ORIGIN_CHOICES = [
        (ORIGIN_CANCELAMENTO, "Cancelamento"),
        (ORIGIN_MANUAL, "Manual"),
        (ORIGIN_CREDITO_LOJA, "Crédito por problema da loja"),
    ]

    STATUS_ATIVO = "ATIVO"
    STATUS_UTILIZADO = "UTILIZADO"
    STATUS_CANCELADO = "CANCELADO"
    STATUS_CHOICES = [
        (STATUS_ATIVO, "Ativo"),
        (STATUS_UTILIZADO, "Utilizado"),
        (STATUS_CANCELADO, "Cancelado"),
    ]

    code = models.CharField(max_length=20, unique=True)
    client = models.ForeignKey(
        Person, on_delete=models.SET_NULL, null=True, blank=True, related_name="vouchers"
    )
    # Guardado à parte: crédito para quem não tem cadastro, e o nome não some se
    # o cadastro for apagado.
    client_name = models.CharField(max_length=255, blank=True, default="")
    origin_order = models.ForeignKey(
        ServiceOrder,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="generated_vouchers",
    )
    origin = models.CharField(max_length=20, choices=ORIGIN_CHOICES)
    amount = models.DecimalField(max_digits=10, decimal_places=2)
    balance = models.DecimalField(max_digits=10, decimal_places=2)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default=STATUS_ATIVO)
    notes = models.TextField(blank=True, default="")
    # Vencido é calculado (expires_at < hoje), não um status gravado.
    expires_at = models.DateField(null=True, blank=True)

    class Meta:
        db_table = "vouchers"

    def __str__(self):
        return f"Voucher {self.code} - {self.client_name}"


class VoucherUsage(BaseModel):
    """Uso de um voucher num pagamento de OS (um por lançamento do livro)."""

    # PROTECT: o histórico de uso não pode sumir com o voucher.
    voucher = models.ForeignKey(Voucher, on_delete=models.PROTECT, related_name="usages")
    service_order = models.ForeignKey(
        ServiceOrder,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="voucher_usages",
    )
    amount = models.DecimalField(max_digits=10, decimal_places=2)
    # id do lançamento em payment_details: apagar o lançamento devolve este uso.
    payment_entry_id = models.CharField(max_length=36, db_index=True)

    class Meta:
        db_table = "voucher_usages"

    def __str__(self):
        return f"{self.voucher.code} - OS {self.service_order_id}: {self.amount}"


class Complaint(BaseModel):
    KIND_CHOICES = [
        ("ERRO", "Erro"),
        ("RECLAMACAO", "Reclamação"),
    ]

    date = models.DateField(default=timezone.localdate, db_index=True)
    kind = models.CharField(max_length=20, choices=KIND_CHOICES)
    employee = models.ForeignKey(
        Person,
        on_delete=models.SET_NULL,
        related_name="complaints_as_employee",
        null=True,
        blank=True,
    )
    relato = models.TextField()
    solucao = models.TextField(blank=True, default="")
    service_order = models.ForeignKey(
        ServiceOrder,
        on_delete=models.SET_NULL,
        related_name="complaints",
        null=True,
        blank=True,
    )
    client = models.ForeignKey(
        Person,
        on_delete=models.SET_NULL,
        related_name="complaints_as_client",
        null=True,
        blank=True,
    )

    class Meta:
        db_table = "complaints"
        ordering = ["-date", "-id"]

    def __str__(self):
        return f"{self.get_kind_display()} em {self.date}"


class ContractTemplate(models.Model):
    """Texto do contrato impresso na OS.

    Versões são imutáveis: a OS guarda a versão que o cliente assinou, então
    editar o contrato cria uma versão nova que passa a ser a vigente.
    """

    version = models.PositiveIntegerField(unique=True)
    title = models.CharField(max_length=255)
    clauses = models.JSONField(default=list, help_text="Lista ordenada de {titulo, texto}")
    declarations = models.JSONField(default=list, help_text="Declarações assinadas, em ordem")
    is_current = models.BooleanField(default=False)
    # Cláusula 3: percentual do total retido como multa na desistência a menos de
    # 30 dias da retirada. É da versão, não do sistema: a OS assinada no contrato
    # anterior (30%) não pode ser cobrada pela regra do contrato novo (50%).
    multa_cancelamento_percentual = models.PositiveSmallIntegerField(
        default=50,
        validators=[MaxValueValidator(100)],
        help_text="Multa da cláusula 3, em % do valor total da locação",
    )
    created_by = models.ForeignKey(
        Person,
        on_delete=models.SET_NULL,
        related_name="contract_templates_created",
        null=True,
        blank=True,
    )
    date_created = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "contract_templates"
        ordering = ["-version"]
        constraints = [
            models.UniqueConstraint(
                fields=["is_current"],
                condition=models.Q(is_current=True),
                name="unique_current_contract_template",
            )
        ]

    def __str__(self):
        return f"{self.title} v{self.version}"

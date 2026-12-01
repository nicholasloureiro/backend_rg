"""Regras de fase da OS e de status de evento.

As listagens V1/V2, a contagem por aba, o dashboard e a planilha leem daqui, para
que uma mudança de regra (atraso, fases fechadas, status do evento) aconteça em um
lugar só.
"""

from django.db import models

from .models import ServiceOrder

# OS confirmada pelo cliente: conta como venda/conversão.
CLOSED_PHASES = (
    "EM_PRODUCAO",
    "AGUARDANDO_RETIRADA",
    "AGUARDANDO_DEVOLUCAO",
    "FINALIZADO",
)

# Venda desfeita depois de fechada: o dinheiro retido segue como venda.
CANCELLED = "CANCELADA"

# Conversão e total vendido: a OS cancelada foi fechada (o total dela já é só o
# dinheiro retido). Ticket médio usa CLOSED_PHASES, sem a cancelada.
SOLD_PHASES = CLOSED_PHASES + (CANCELLED,)

# Fases de onde a venda pode ser cancelada sem conferir pagamento.
CANCELLABLE_PHASES = (
    "EM_PRODUCAO",
    "AGUARDANDO_RETIRADA",
    "AGUARDANDO_DEVOLUCAO",
)
# Aqui só cancela quem pagou algo; sem dinheiro, o caminho é recusar.
CANCELLABLE_IF_PAID_PHASES = ("PENDENTE", "RECUSADA")

# OS que não prendem mais um evento: o evento conta como encerrado por elas.
EVENT_FINISHED_PHASES = ("FINALIZADO", CANCELLED)

# OS que tiram o evento da lista de eventos abertos (events/open).
EVENT_CLOSED_PHASES = ("FINALIZADO", "RECUSADA", CANCELLED)

# OS encerradas: só um administrador altera (edição, rascunho). Para o resto da
# equipe são só leitura, como a tela já mostrava.
CLOSED_FOR_STAFF_PHASES = ("FINALIZADO", "RECUSADA", CANCELLED)

# OS que ainda prende um evento passado em "POSSUI PENDÊNCIAS".
IN_PROGRESS_PHASES = (
    "PENDENTE",
    "EM_PRODUCAO",
    "AGUARDANDO_RETIRADA",
    "AGUARDANDO_DEVOLUCAO",
)

# Justificativa gravada pela recusa automática (evento passou e não retirou).
AUTO_REFUSAL_JUSTIFICATION = "Cliente não retirou o produto"

# Fases das abas de /ordens; ATRASADO é derivada de AGUARDANDO_DEVOLUCAO.
ORDER_TAB_PHASES = [
    "PENDENTE",
    "EM_PRODUCAO",
    "AGUARDANDO_RETIRADA",
    "AGUARDANDO_DEVOLUCAO",
    "ATRASADO",
    "RECUSADA",
    CANCELLED,
    "FINALIZADO",
]


AWAITING_PICKUP = "AGUARDANDO_RETIRADA"
AWAITING_RETURN = "AGUARDANDO_DEVOLUCAO"


def late_return_q(today):
    """Devolução atrasada: a data de devolução venceu e a roupa não voltou.

    O evento só decide quando não há devolucao_date: a devolução acontece dias
    depois do evento, então "evento passou" sozinho marcava como atrasada a OS
    que ainda estava no prazo.
    """
    return models.Q(service_order_phase__name=AWAITING_RETURN, data_devolvido__isnull=True) & (
        models.Q(devolucao_date__lt=today)
        | models.Q(devolucao_date__isnull=True, event__event_date__lt=today)
    )


def late_pickup_q(today):
    """Retirada atrasada: passou a data de retirada ou o próprio evento.

    Aqui o evento conta mesmo com retirada_date: a retirada é antes do evento,
    e evento passado sem retirada é atraso de qualquer forma.
    """
    return models.Q(service_order_phase__name=AWAITING_PICKUP, data_retirado__isnull=True) & (
        models.Q(retirada_date__lt=today) | models.Q(event__event_date__lt=today)
    )


def _event_day(order):
    event = order.event
    if not event or not event.event_date:
        return None
    day = event.event_date
    return day.date() if hasattr(day, "date") else day


def is_late(order, today):
    """Mesma regra de late_pickup_q / late_return_q, para uma OS já carregada."""
    phase = order.service_order_phase.name if order.service_order_phase else None
    event_day = _event_day(order)
    if phase == AWAITING_PICKUP and order.data_retirado is None:
        return bool(
            (order.retirada_date and order.retirada_date < today)
            or (event_day and event_day < today)
        )
    if phase == AWAITING_RETURN and order.data_devolvido is None:
        if order.devolucao_date:
            return order.devolucao_date < today
        return bool(event_day and event_day < today)
    return False


def late_due(order, today):
    """("retirada" | "devolucao", data vencida) de uma OS atrasada; None se não está.

    A data é a que tornou a OS atrasada pela regra de is_late: a retirada/devolução
    marcada, ou o evento quando é ele que venceu.
    """
    if not is_late(order, today):
        return None
    event_day = _event_day(order)
    if order.service_order_phase.name == AWAITING_PICKUP:
        if order.retirada_date and order.retirada_date < today:
            return "retirada", order.retirada_date
        return "retirada", event_day
    return "devolucao", order.devolucao_date or event_day


def late_reason(order, today):
    """Texto da coluna de justificativa na aba ATRASADO; None se não está atrasada."""
    if not is_late(order, today) or order.service_order_phase.name != AWAITING_RETURN:
        return None
    if order.devolucao_date:
        return "Cliente ainda não devolveu"
    return "Cliente ainda não devolveu (evento passou)"


def orders_for_phase_tab(phase, today):
    """OS não virtuais de uma aba: lista e contagem usam o mesmo filtro."""
    orders = ServiceOrder.objects.filter(is_virtual=False)
    if phase.name != "ATRASADO":
        return orders.filter(service_order_phase=phase)
    return orders.filter(late_return_q(today))


def event_status(event_date, total, finished, in_progress, today):
    """Status de um evento a partir da data e das contagens de OS vinculadas.

    Recebe contagens (e não um queryset) para servir tanto à listagem, que as
    anota em uma query, quanto ao detalhe. Evento passado sem OS em andamento é
    FINALIZADO, tenha ou não OS: "CANCELADO" escondia eventos que aconteceram
    (só com recusadas, ou sem OS) e não é uma decisão que a loja registra.
    `total` e `finished` ficam na assinatura para os chamadores existentes.
    """
    if not event_date:
        return "N/A"

    # event_date pode chegar como datetime; a comparação é por dia.
    if hasattr(event_date, "date"):
        event_date = event_date.date()

    if event_date >= today:
        return "AGENDADO"

    if in_progress > 0:
        return "POSSUI PENDÊNCIAS"

    return "FINALIZADO"


def event_finalized_q(today, in_progress_field="orders_in_progress"):
    """Filtro do status FINALIZADO sobre eventos anotados com a contagem em andamento."""
    return models.Q(event_date__lt=today) & models.Q(**{in_progress_field: 0})


def annotate_event_counts(events):
    """Contagens que event_status usa, numa query só."""
    return events.annotate(
        orders_total=models.Count("service_orders", distinct=True),
        orders_finished=models.Count(
            "service_orders",
            filter=models.Q(service_orders__service_order_phase__name__in=EVENT_FINISHED_PHASES),
            distinct=True,
        ),
        orders_in_progress=models.Count(
            "service_orders",
            filter=models.Q(service_orders__service_order_phase__name__in=IN_PROGRESS_PHASES),
            distinct=True,
        ),
    )

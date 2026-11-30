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

# OS que ainda prende um evento passado em "POSSUI PENDÊNCIAS".
IN_PROGRESS_PHASES = (
    "PENDENTE",
    "EM_PRODUCAO",
    "AGUARDANDO_RETIRADA",
    "AGUARDANDO_DEVOLUCAO",
)

# Fases das abas de /ordens; ATRASADO é derivada de AGUARDANDO_DEVOLUCAO.
ORDER_TAB_PHASES = [
    "PENDENTE",
    "EM_PRODUCAO",
    "AGUARDANDO_RETIRADA",
    "AGUARDANDO_DEVOLUCAO",
    "ATRASADO",
    "RECUSADA",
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
    anota em uma query, quanto ao detalhe.
    """
    if not event_date:
        return "N/A"

    # event_date pode chegar como datetime; a comparação é por dia.
    if hasattr(event_date, "date"):
        event_date = event_date.date()

    if event_date >= today:
        return "AGENDADO"

    if total == 0:
        return "CANCELADO"

    if finished == total:
        return "FINALIZADO"

    if in_progress > 0:
        return "POSSUI PENDÊNCIAS"

    # Evento passou e tem OS, mas nem todas finalizadas e nenhuma em andamento.
    return "CANCELADO"

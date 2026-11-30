"""Regras de fase da OS e de status de evento.

As listagens V1/V2, a contagem por aba, o dashboard e a planilha leem daqui, para
que uma mudança de regra (atraso, fases fechadas, status do evento) aconteça em um
lugar só.
"""

from django.db import models

from .models import ServiceOrder, ServiceOrderPhase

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


def orders_for_phase_tab(phase, today):
    """OS não virtuais de uma aba: lista e contagem usam o mesmo filtro."""
    orders = ServiceOrder.objects.filter(is_virtual=False)
    if phase.name != "ATRASADO":
        return orders.filter(service_order_phase=phase)

    # Apenas ordens atrasadas na DEVOLUÇÃO (roupas não devolvidas)
    awaiting_return = ServiceOrderPhase.objects.filter(
        name="AGUARDANDO_DEVOLUCAO"
    ).first()
    return orders.filter(
        models.Q(
            service_order_phase=awaiting_return,
            devolucao_date__lt=today,
            data_devolvido__isnull=True,
        )
        | models.Q(
            service_order_phase=awaiting_return,
            data_devolvido__isnull=True,
            event__event_date__lt=today,
            event__isnull=False,
        )
    ).distinct()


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

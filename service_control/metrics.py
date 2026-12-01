"""Indicadores calculados sobre as OS (relatórios e dashboard).

Painel, Planilha e Financeiro leem daqui as mesmas definições: o que é atendimento,
fechado, vendido, ticket médio e total recebido. Uma regra mudada aqui muda nos três,
que é o que impede os números de divergirem entre as telas.
"""

import unicodedata
from datetime import timedelta
from decimal import Decimal

from django.db.models import Q

from .models import RefusalReason, ServiceOrder
from .payments import _method_set, normalize_payment_method, payment_method_label, to_amount
from .phases import AUTO_REFUSAL_JUSTIFICATION, CANCELLED, CLOSED_PHASES, SOLD_PHASES

AUTO_REFUSAL_LABEL = "NÃO RETIROU (AUTOMÁTICO)"
NO_REASON_LABEL = "SEM MOTIVO"


def _cancellation_refund(payment_details):
    """Soma dos estornos lançados pelo próprio cancelamento (marcados no livro)."""
    total = Decimal("0")
    for entry in payment_details or []:
        if (
            isinstance(entry, dict)
            and entry.get("tipo") == "estorno"
            and entry.get("cancelamento")
        ):
            total += abs(to_amount(entry.get("amount")) or Decimal("0"))
    return total


def _in_range(orders, field, start, end):
    if start:
        orders = orders.filter(**{f"{field}__gte": start})
    if end:
        orders = orders.filter(**{f"{field}__lte": end})
    return orders


def reason_breakdown(start, end, kind):
    """Contagem por motivo no período, maior primeiro.

    RECUSA: OS RECUSADA pela data_recusa; sem motivo vira "NÃO RETIROU
    (AUTOMÁTICO)" quando foi a recusa automática, senão "SEM MOTIVO".
    CANCELAMENTO: OS CANCELADA pela data_cancelamento, com o valor retido
    (total_value depois do cancelamento) e o estorno do cancelamento.
    """
    is_cancel = kind == RefusalReason.KIND_CANCELAMENTO
    phase, date_field = (CANCELLED, "data_cancelamento") if is_cancel else ("RECUSADA", "data_recusa")
    orders = _in_range(
        ServiceOrder.objects.filter(is_virtual=False, service_order_phase__name=phase),
        date_field,
        start,
        end,
    ).values(
        "justification_reason_id",
        "justification_reason__name",
        "justification_refusal",
        "total_value",
        "payment_details",
    )

    buckets = {}
    for row in orders:
        reason_id = row["justification_reason_id"]
        label = _reason_label(
            reason_id, row["justification_reason__name"], row["justification_refusal"]
        )
        bucket = buckets.setdefault(
            (reason_id, label),
            {"reason_id": reason_id, "reason": label, "count": 0,
             "valor_retido": Decimal("0"), "valor_estornado": Decimal("0")},
        )
        bucket["count"] += 1
        if is_cancel:
            bucket["valor_retido"] += Decimal(str(row["total_value"] or 0))
            bucket["valor_estornado"] += _cancellation_refund(row["payment_details"])

    result = []
    for bucket in sorted(buckets.values(), key=lambda b: (-b["count"], b["reason"])):
        if is_cancel:
            bucket["valor_retido"] = float(bucket["valor_retido"])
            bucket["valor_estornado"] = float(bucket["valor_estornado"])
        else:
            del bucket["valor_retido"], bucket["valor_estornado"]
        result.append(bucket)
    return result


# --- Total recebido ----------------------------------------------------------

# Voucher é crédito já recebido em outra OS: usá-lo não põe dinheiro no caixa.
NON_CASH_METHODS = frozenset({"voucher"})

# Formas que o filtro do painel oferece (chaves aceitas por forma_pagamento).
CANONICAL_METHODS = ("pix", "dinheiro", "credito", "debito", "transferencia", "link", "voucher")


def _collation_key(text):
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch)).lower()


def is_non_cash(method):
    return method in NON_CASH_METHODS


def payment_method_options():
    """[{chave, rotulo}] das formas canônicas, em ordem de rótulo."""
    options = [{"chave": key, "rotulo": payment_method_label(key)} for key in CANONICAL_METHODS]
    # Ordem alfabética do português: "Débito" antes de "Dinheiro".
    return sorted(options, key=lambda option: _collation_key(option["rotulo"]))


def payment_source_orders():
    """OS que podem gerar linha de caixa (as mesmas que iter_transactions lê).

    Sem filtro de fase: o dinheiro de OS pendente, recusada ou cancelada entrou no
    caixa e entra no total recebido.
    """
    return ServiceOrder.objects.filter(
        Q(payment_details__isnull=False)
        | Q(advance_payment__gt=0)
        | Q(service_order_phase__name="FINALIZADO", remaining_payment__gt=0)
    )


def split_received(rows):
    """(total recebido, total em voucher) de linhas de iter_transactions.

    Estorno já chega negativo; voucher fica fora do recebido e é somado à parte.
    """
    cash = Decimal("0")
    voucher = Decimal("0")
    for row in rows:
        if is_non_cash(row["method"]):
            voucher += row["amount"]
        else:
            cash += row["amount"]
    return cash, voucher


def order_payment_methods(order):
    """Formas canônicas com que a OS foi paga.

    O livro decide; OS sem livro legível ficam com o texto antigo de payment_method
    (é o único registro que elas têm da forma).
    """
    details = order.payment_details
    if isinstance(details, list):
        methods = {
            normalize_payment_method(entry.get("forma_pagamento"))
            for entry in details
            if isinstance(entry, dict)
        }
        methods.discard("")
        if methods:
            return frozenset(methods)
    return _method_set(order.payment_method)


# --- Indicadores por OS ------------------------------------------------------


def _phase_name(order):
    phase = order.service_order_phase
    return phase.name if phase else None


def _ratio(numerator, denominator, digits=2):
    return round(numerator / denominator * 100, digits) if denominator else 0


def order_kpis(orders):
    """Contagens e vendido de um conjunto de OS de atendimento (não virtuais).

    Fechados inclui a venda cancelada (o total dela já é só o valor retido), então
    `atendimentos_cancelados` é parte de `atendimentos_fechados`; `desfechos` reparte
    o total em quatro grupos que não se sobrepõem, para a barra de desfechos.
    """
    total = fechados = nao_fechados = cancelados = 0
    vendido = Decimal("0")
    for order in orders:
        total += 1
        phase = _phase_name(order)
        if phase in SOLD_PHASES:
            fechados += 1
            vendido += order.total_value or Decimal("0")
            if phase == CANCELLED:
                cancelados += 1
        elif phase == "RECUSADA":
            nao_fechados += 1
    em_aberto = total - fechados - nao_fechados
    return {
        "total_atendimentos": total,
        "atendimentos_fechados": fechados,
        "atendimentos_nao_fechados": nao_fechados,
        "atendimentos_cancelados": cancelados,
        "atendimentos_em_aberto": em_aberto,
        "taxa_conversao": _ratio(fechados, total),
        "total_vendido": vendido,
        "desfechos": {
            "fechados": fechados - cancelados,
            "em_aberto": em_aberto,
            "nao_fechados": nao_fechados,
            "cancelados": cancelados,
        },
    }


ALUGUEL_TYPES = ("Aluguel",)
VENDA_TYPES = ("Venda", "Compra")


def _average(values):
    if not values:
        return None
    return float((sum(values) / len(values)).quantize(Decimal("0.01")))


def ticket_medio(orders):
    """Ticket médio total, de aluguel e de venda; None quando não há OS na conta.

    Só OS fechadas e não canceladas (a cancelada vale o que reteve, não o que vendeu)
    e com total > 0 (parceria de valor zero puxaria a média para baixo).
    """
    todos, aluguel, venda = [], [], []
    for order in orders:
        if _phase_name(order) not in CLOSED_PHASES:
            continue
        value = order.total_value or Decimal("0")
        if value <= 0:
            continue
        todos.append(value)
        if order.service_type in ALUGUEL_TYPES:
            aluguel.append(value)
        elif order.service_type in VENDA_TYPES:
            venda.append(value)
    return {
        "ticket_medio": _average(todos),
        "ticket_medio_aluguel": _average(aluguel),
        "ticket_medio_venda": _average(venda),
    }


def _reason_label(reason_id, reason_name, justification):
    if reason_id is not None:
        return reason_name
    if (justification or "").strip() == AUTO_REFUSAL_JUSTIFICATION:
        return AUTO_REFUSAL_LABEL
    return NO_REASON_LABEL


def reason_counts(orders, phase):
    """[{motivo, quantidade, percentual}] das OS na fase, maior primeiro.

    Recebe as OS já filtradas (período e filtros do painel), para a contagem bater
    com atendimentos_nao_fechados / atendimentos_cancelados.
    """
    counts = {}
    for order in orders:
        if _phase_name(order) != phase:
            continue
        reason = order.justification_reason
        label = _reason_label(
            order.justification_reason_id,
            reason.name if reason else None,
            order.justification_refusal,
        )
        counts[label] = counts.get(label, 0) + 1
    total = sum(counts.values())
    return [
        {"motivo": label, "quantidade": count, "percentual": _ratio(count, total)}
        for label, count in sorted(counts.items(), key=lambda item: (-item[1], item[0]))
    ]


# --- Série diária e comparativo do painel ------------------------------------

SERIES_MIN_DAYS = 14
SERIES_MAX_DAILY_POINTS = 62


def _days(start, end):
    return [start + timedelta(days=i) for i in range((end - start).days + 1)]


def series_window(start, end):
    """Janela da série: o período, ou os 14 dias até o fim quando ele é mais curto."""
    if (end - start).days + 1 < SERIES_MIN_DAYS:
        return end - timedelta(days=SERIES_MIN_DAYS - 1), end
    return start, end


def comparison_base(start, end):
    """Datas-base do comparativo.

    Um dia só: as mesmas quatro semanas anteriores (o movimento varia muito pelo dia
    da semana). Período: o mesmo número de dias logo antes.
    """
    n = (end - start).days + 1
    if n == 1:
        dates = [start - timedelta(days=7 * k) for k in (4, 3, 2, 1)]
        return {"tipo": "media_mesmo_dia_semana", "dates": dates, "divisor": 4}
    base_start = start - timedelta(days=n)
    return {
        "tipo": "periodo_anterior",
        "dates": _days(base_start, start - timedelta(days=1)),
        "divisor": 1,
    }


def _sold_by_day(orders):
    vendido, fechados = {}, {}
    for order in orders:
        if _phase_name(order) not in SOLD_PHASES or order.order_date is None:
            continue
        day = order.order_date
        vendido[day] = vendido.get(day, Decimal("0")) + (order.total_value or Decimal("0"))
        fechados[day] = fechados.get(day, 0) + 1
    return vendido, fechados


def daily_series(start, end, orders, received_by_day):
    """Série do painel: cada ponto é o KPI de mesmo nome naquele dia (ou mês).

    `orders` são as OS de atendimento já filtradas, cobrindo ao menos a janela;
    `received_by_day` é {"AAAA-MM-DD": Decimal} do total recebido já filtrado.
    """
    window_start, window_end = series_window(start, end)
    days = _days(window_start, window_end)
    vendido, fechados = _sold_by_day(orders)

    def point(day_list, first_day, in_period):
        return {
            "data": first_day.isoformat(),
            "no_periodo": in_period,
            "total_recebido": float(
                sum((received_by_day.get(d.isoformat(), Decimal("0")) for d in day_list),
                    Decimal("0"))
            ),
            "total_vendido": float(
                sum((vendido.get(d, Decimal("0")) for d in day_list), Decimal("0"))
            ),
            "atendimentos_fechados": sum(fechados.get(d, 0) for d in day_list),
        }

    if len(days) <= SERIES_MAX_DAILY_POINTS:
        granularity = "dia"
        points = [point([d], d, start <= d <= end) for d in days]
    else:
        granularity = "mes"
        months = {}
        for d in days:
            months.setdefault(d.replace(day=1), []).append(d)
        points = [point(month_days, first, True) for first, month_days in months.items()]

    return {
        "granularidade": granularity,
        "janela": {"data_inicio": window_start.isoformat(), "data_fim": window_end.isoformat()},
        "pontos": points,
    }


def comparison(start, end, orders, received_by_day):
    """Comparativo do painel com as mesmas definições de `kpis`.

    Somas e contagens: média por dia-base (um dia só) ou total do período anterior.
    Taxa e ticket: calculados sobre as OS-base juntas; None sem denominador.
    """
    base = comparison_base(start, end)
    dates = base["dates"]
    date_set = set(dates)
    pool = [order for order in orders if order.order_date in date_set]
    kpis = order_kpis(pool)
    divisor = base["divisor"]
    recebido = sum(
        (received_by_day.get(d.isoformat(), Decimal("0")) for d in dates), Decimal("0")
    )
    atendimentos = kpis["total_atendimentos"]
    return {
        "tipo": base["tipo"],
        "data_inicio": dates[0].isoformat(),
        "data_fim": dates[-1].isoformat(),
        "dias_base": len(dates),
        "kpis": {
            "total_recebido": round(float(recebido / divisor), 2),
            "total_vendido": round(float(kpis["total_vendido"] / divisor), 2),
            "total_atendimentos": round(atendimentos / divisor, 2),
            "atendimentos_fechados": round(kpis["atendimentos_fechados"] / divisor, 2),
            "taxa_conversao": kpis["taxa_conversao"] if atendimentos else None,
            "ticket_medio": ticket_medio(pool)["ticket_medio"],
        },
    }

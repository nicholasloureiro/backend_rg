# 12. One rule for report totals: OS counted by order_date, cash by payment date

Date: 2026-11-30

## Status

Accepted. Supersedes the totalizer table of ADR-0006 (the payment-centric rows stay).

## Context

For the same period, the three reports disagreed:
- "Total recebido": Painel R$ 20.606,95, Planilha and Financeiro R$ 20.897,20. On top of that, Financeiro counted voucher redemptions as cash.
- OS count: Planilha `total_os` 59, Painel `total_atendimentos` 51.

Each screen had its own rule:
- The dashboard only summed payments of closed or virtual orders, so it dropped sinais on pending and refused orders.
- The Planilha counted an OS when its *sinal row* fell in the period, and also counted virtual payments as OS. An order paid a week after it was opened was counted in the payment's week, and an order with no sinal was never counted.
- Each screen read `payment_details` with its own date and method parsing.

## Decision

All three reports read the same definitions from `service_control/metrics.py`, and read the ledger only through `payments.iter_transactions` (ADR-0011).

**1. Total recebido** = every payment entry of every order whose São Paulo payment date falls in the period:
- any phase, and virtual orders included;
- estornos are negative;
- entries paid by voucher are **excluded** and reported apart (`total_voucher` / `total_voucher_utilizado`);
- legacy orders without a ledger contribute their `advance_payment` on `order_date`, plus `remaining_payment` on the return date when FINALIZADO.

With no dimension filter, the values are equal:
- Painel `kpis.total_recebido`;
- Planilha `totals.total_recebido`;
- Financeiro `total_amount`;
- the sum of the dashboard's daily series over the period.

**2. Total de OS / atendimentos** = non-virtual orders whose **`order_date`** is in the period, with the screen's own filters applied. Planilha `total_os` is the same number as the dashboard's `total_atendimentos`. Virtual payments are counted apart (`total_lancamentos_avulsos`).

**3. Derived counts** come from `metrics.order_kpis` over that same set of orders:
- fechados: phases EM_PRODUCAO..FINALIZADO plus CANCELADA (ADR-0010);
- não fechados: RECUSADA;
- cancelados: CANCELADA, a subset of fechados;
- em aberto: the rest;
- taxa de conversão: fechados / total;
- total vendido: sum of `total_value` of fechados (a cancelled order counts at its retained value).

**4. Ticket médio** = sum of `total_value` / count, over the same orders:
- only EM_PRODUCAO..FINALIZADO (not CANCELADA);
- only `total_value > 0` (zero-value partnerships would pull it down);
- `ticket_medio_aluguel` uses `service_type == "Aluguel"`; `ticket_medio_venda` uses Venda or Compra;
- null when no order qualifies.

**5. Planilha rows** stay one per payment entry (ADR-0006). Each row says what it is:
- `is_payment_only` is true for virtual rows, non-sinal rows, and sinal rows of orders opened outside the period. Those rows hold money but are not attendances of the period.
- The other flags are `tem_prova`, `data_prova`, `parcelas`, `cancelada`, and the canonical `forma_pgto`.

**6. Dashboard aggregates use the same definitions.** `serie_diaria`, `comparativo`, the rental/sale buckets (ALUGUEL, VENDA incl. Compra, ALUGUEL_VENDA, OUTROS) and the reason breakdowns are all computed from the KPI definitions above.
- Each point of the daily series is the KPI for that day.
- The buckets add up to total vendido and fechados.
- Dimension filters apply to the order. `forma_pagamento` applies to the payment entry (canonical key), so "Recebido no PIX" means PIX entries.

**7.** `tests/test_kpis_agree.py` pins the agreement for one scenario: a virtual payment, an old order paid today, a cancelled order with estorno and voucher, a voucher redemption and a pending sinal.

## Consequences

- The three screens show the same money and the same OS count for the same filters.
- An order counts as an attendance once, on the day it was opened, however many payments it has and whenever they arrive.
- After deploy the dashboard's "total recebido" rises (it now includes sinais of pending and refused orders). Planilha `total_os` drops (virtual payments and orders opened outside the period no longer count). Both changes are expected.
- A new report metric belongs in `metrics.py` with a test, not in a view.

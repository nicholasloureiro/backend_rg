# 10. Order phases: CANCELADA, late rules and the sale flow

Date: 2026-11-30

## Status

Accepted. Extends ADR-0003.

## Context

ADR-0003 describes the phase state machine. Three things in it no longer matched how the shop works:

- **Undoing a sale had no phase of its own.** A client who had paid and then gave up was moved to RECUSADA, the same phase as a client who never closed. Reports could not tell "did not close" from "closed and cancelled", conversion dropped, and the money that was kept disappeared from "total vendido". The new contract (clause 3) also says cancelled money is not refunded in cash: it becomes store credit valid for 12 months, minus a 50% fine when the client cancels less than 30 days before pickup.
- **"Late" had three different definitions.** The ATRASADO tab, the stored `esta_atrasada` flag and the dashboard counted different orders. The flag was only recalculated in one list, so an order that left AGUARDANDO_RETIRADA late kept `True` forever. An order still inside its return window was shown as late because its event date had passed.
- **Sales were finalized on save.** A Venda/Compra went straight to FINALIZADO when the form was saved, before the client had picked the piece up, so the pickup agenda never showed sales.

## Decision

**1. Two different endings.**
- `RECUSADA`: the client did not close. `refuse/` returns 400 when the order has net paid money, and the message points to cancel instead.
- `CANCELADA` (new, seeded by migration 0040): a closed sale that was undone. `POST service-orders/<id>/cancel/` is allowed from EM_PRODUCAO, AGUARDANDO_RETIRADA and AGUARDANDO_DEVOLUCAO, and from PENDENTE/RECUSADA only when net paid > 0. The order row is locked with `select_for_update(of=("self",))`. Postgres refuses `FOR UPDATE` on the nullable side of an outer join, so the lock must never include a `select_related` table.

**2. What a cancelled order is worth.**
- On cancel, `total_value` becomes the cash the shop keeps (net paid − estorno). The sale value moves to `total_value_original`.
- The part of that cash that is not turned into credit is stored in `multa_cancelamento`.
- A voucher (ADR-0011) is generated for the credit. By default it is net paid − estorno. `cancel-preview/` suggests the clause 3 fine (50% of the total, capped at the amount paid, when pickup is less than 30 days away). `voucher_amount` lets the attendant apply that suggestion.
- Any employee may cancel. An estorno greater than 0 requires ADMINISTRADOR (403 otherwise).
- Cancellation reasons are `RefusalReason` rows with `kind=CANCELAMENTO`. Refusal reasons have `kind=RECUSA`.

**3. CANCELADA in the numbers.** `SOLD_PHASES = CLOSED_PHASES + (CANCELADA,)`.
- A cancelled order counts as closed for conversion, "fechados" and total vendido, at its retained value.
- It does **not** count for ticket médio (ADR-0012), because its value is retained cash, not a sale price.
- `atendimentos_cancelados` is reported as a subset of `atendimentos_fechados`. `kpis.desfechos` splits the total into four groups that do not overlap.

**4. Leaving CANCELADA.** change-phase and return-to-pending restore `total_value` from `total_value_original` and void the generated voucher if it was never used. They return 400 if the voucher was already used, because that usage has to be reversed by hand first.

**5. One late rule** (`service_control/phases.py`):
- Late pickup: AGUARDANDO_RETIRADA, not picked up, and `retirada_date` or the event date has passed.
- Late return: AGUARDANDO_DEVOLUCAO, not returned, and `devolucao_date` has passed. The event date is used only when there is no `devolucao_date`.
- The ATRASADO tab, phase counts, the dashboard (`status.em_atraso`, `status.itens_em_atraso`) and `esta_atrasada` in every payload use these queries. `esta_atrasada` is computed, and mark-retrieved clears the stored flag.
- RECUSADA is never late.
- Migration 0038 clears stale stored flags outside AGUARDANDO_RETIRADA. Its reverse cannot restore the flags that were cleared, so it only re-marks orders picked up after their deadline. **This loss is accepted:** nothing reads the stored flag any more.

**6. Auto-refusal** (`_refuse_orders_with_past_event`) still refuses orders whose event has passed, but it skips orders with net paid > 0. Those orders hold money and must be cancelled or finished by a person.

**7. Sale flow.**
- A full strict save of a Venda/Compra moves the order from PENDENTE/EM_PRODUCAO to AGUARDANDO_RETIRADA (no `data_finalizado`). mark-retrieved finalizes it.
- Sales keep their event link, so the shop can still list who bought for an event.
- Rentals keep going to EM_PRODUCAO.

**8. Correcting closed orders.** The strict and draft updates never change the phase of a FINALIZADO, RECUSADA or CANCELADA order. An ADMINISTRADOR can correct their data, and the ledger only changes if the payload changes it. The backend has no phase limit on updates for other employees; their behaviour is unchanged.

**9. Event status** is derived from the event date and the linked orders:
- AGENDADO when the date is today or later.
- POSSUI PENDÊNCIAS when the date has passed and orders are still in progress.
- Otherwise FINALIZADO.
- CANCELADO is no longer returned. Events with no date are N/A.
- `events/list-with-status/` hides FINALIZADO by default (`include_finalized=true` shows it). The filter runs before pagination.

## Consequences

- Reports can separate "não fechou" (RECUSADA, with reasons) from "cancelou depois de fechar" (CANCELADA, with reasons, fine and credit).
- Conversion and total vendido no longer drop when a paid sale is undone.
- Late lists agree across tabs, counts and the dashboard. An order inside its return window is no longer shown as late.
- Sales appear in the pickup agenda until the client takes the piece.
- A rollback of 0038 cannot bring back the old `esta_atrasada` values (accepted, see 5).
- Any new code that locks an order must keep the lock on the order table only.

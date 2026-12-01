# 11. Payment entry shape, canonical methods, São Paulo timestamps and vouchers

Date: 2026-11-30

## Status

Accepted. Extends ADR-0004.

## Context

ADR-0004 put every payment in `ServiceOrder.payment_details` (JSON list). Over time the entries became inconsistent:

- **Methods were free text.** The same method was stored as "PIX", "pix", "Cartão de Crédito" or "credito". Filters used `icontains` on the order's `payment_method` string, so "credito" missed "Crédito", and the filter offered one option per spelling.
- **Dates mixed time zones.** Some were UTC, some naive, and some used `T12:00:00+00:00` to mean "date only". Readers took the first 10 characters, so a payment at 22:00 in São Paulo (01:00 UTC the next day) landed on the wrong cash day.
- **Store credit had no model.** Cancelled money (contract clause 3) and shop-caused problems (clause 7) were tracked outside the system. When the client used the credit, it looked like a new cash payment and inflated "total recebido".

## Decision

**1. Entry shape.** `payments.build_payment_entry` is the only place that creates an entry:

```json
{"id": "<uuid4>", "amount": 150.0, "forma_pagamento": "credito", "tipo": "sinal",
 "data": "2026-11-30T14:05:00-03:00", "parcelas": 3, "voucher_id": 12, "motivo": "..."}
```

- `tipo` ∈ sinal, parcial, restante, indenizacao, estorno. Estorno is stored positive and read as negative.
- `parcelas` (1–24) is kept only for `credito`.
- `voucher_id` is set only when the method is `voucher`.
- Migrated entries keep what was written before in `forma_original` / `data_original`, so the reverse of migration 0037 restores them exactly.
- The cancel flow marks its estorno with `cancelamento: true`. An entry created for a legacy order without a ledger carries `legado: true`.

**2. Canonical methods.**
- `normalize_payment_method` strips, lowercases and removes accents, then maps synonyms to `pix`, `dinheiro`, `credito`, `debito`, `transferencia`, `link` or `voucher`.
- An unknown method becomes a lowercase slug, so old reports keep their rows. An empty method is read as `nao_informado`.
- `order.payment_method` is the deduplicated canonical join of the ledger's methods ("pix, credito").
- The dashboard filter and Financeiro filter take canonical keys. The dashboard lists them as `[{chave, rotulo}]` and matches them against the ledger. An order without a ledger falls back to its legacy text.

**3. São Paulo timestamps.** `normalize_payment_timestamp` is used both at write time and by migration 0037:

| Input | Stored |
|---|---|
| `T12:00:00+00:00` (old date-only marker) or a plain date | `YYYY-MM-DDT00:00:00-03:00`, read as "no time" |
| other value with an offset | converted to America/Sao_Paulo |
| naive value | São Paulo wall clock, offset attached |
| empty | now, São Paulo time |
| unreadable text | kept as written |

`entry_local_date_time` returns `(date, time | None)` on the São Paulo clock. `iter_transactions(order)` is the single per-entry reader used by Financeiro, Planilha and the dashboard (ADR-0012).

`audit_payment_entries --dry-run` lists, before deploy:
- entries whose cash day changes;
- unknown methods;
- orders whose `advance_payment` differs from the ledger;
- unreadable amounts and unreadable dates. Unreadable dates drop out of date-filtered reports.

**4. Vouchers are credit, not cash.**
- `Voucher` (table `vouchers`) has a unique code, client (or a free-text name), origin (CANCELAMENTO, MANUAL, CREDITO_LOJA), amount, balance, status (ATIVO, UTILIZADO, CANCELADO) and `expires_at`. `expires_at` defaults to the issue date + 12 months. "Expired" is computed, not a stored status.
- `VoucherUsage` links one ledger entry (`payment_entry_id`) to the voucher. The voucher FK uses PROTECT.
- Redeeming a voucher means paying with method `voucher` and a `voucher_id`. The voucher row is locked, the balance and expiry are checked, and the client must match.
- Deleting the entry gives the balance back. Changing the amount or method of a voucher entry is refused.
- A voucher payment counts toward what the client paid on that order (`advance_payment`). It is **never** cash received: every "total recebido" leaves it out and reports it apart (`total_voucher`, `total_voucher_utilizado`, Financeiro `is_non_cash`).
- The money behind a voucher already entered the cash on the order where it was paid.

## Consequences

- The same payment falls on the same day, with the same method, on every screen.
- Filters by method work on the ledger and offer one option per method.
- Using credit no longer counts the same money twice.
- Migration 0037 rewrites every ledger in one transaction (about 0.9 s per 1,000 orders with payments). Run it from inside the hosting network in a quiet window.
- Anything that writes a payment entry must go through `build_payment_entry`. Anything that reads one must go through `iter_transactions` or `entry_local_date_time`.

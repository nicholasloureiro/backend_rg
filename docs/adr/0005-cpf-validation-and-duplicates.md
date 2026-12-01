# 5. CPF validation and duplicate handling

Date: 2026-04-19

## Status

Accepted. Amended 2026-11-30 (see "Amendment" below).

## Context

Brazilian CPFs have a well-defined check-digit algorithm. We were previously accepting any 11-digit string, which let invalid CPFs through until later failures. We also had race conditions when two pre-triage entries created persons with the same CPF.

For children (infants) there is no CPF — we need a placeholder.

## Decision

**1. Algorithmic validation** — `accounts/utils.py::validate_cpf(cpf: str) -> bool` checks the 11 digits, rejects all-same-digit patterns, and verifies both check digits.

**2. Validation happens at all entry points:**
- `ServiceOrderCreateAPIView`
- `ServiceOrderUpdateAPIView` (except for drafts — see ADR-0007)
- `ServiceOrderPreTriageAPIView`
- `ClientRegisterAPIView`
- `EmployeeRegisterSerializer.validate_cpf`

**3. Infant placeholder** — when `is_infant=True`, generate `CRIANCA-<uuid12>` as CPF. This bypasses validation but keeps the `unique=True` constraint happy.

**4. Race-safe merge** — when a CPF provided on OS update already exists for another person, we merge contacts/addresses and delete the temporary person. The deletion is wrapped in `transaction.atomic()` with `select_for_update()` to prevent double-deletion under concurrent requests.

## Consequences

- Invalid CPFs are caught early with a clear error instead of failing mysteriously later.
- Infant records don't pollute the CPF uniqueness space.
- Concurrent pre-triage + OS update on the same client no longer loses orders.
- `validate_cpf` is a pure function — easy to unit-test and reuse.

## Amendment (2026-11-30): one CPF reader and `validate-cpf`

### Context

Each endpoint cleaned the CPF its own way. Some stripped punctuation, some did not. The OS update read the infant identifier (`CRIANCA-…`) as digits and turned it into an arbitrary number. A draft save with a CPF typed wrong returned 500. The form had no way to tell, before saving, whether a CPF was valid or already belonged to a client.

### Decision

**1. One reader** in `accounts/utils.py`, used by every endpoint that receives a CPF:
- `normalize_cpf(raw)` keeps digits only and tolerates `None`, integers and formatted text.
- `is_placeholder_cpf(raw)` recognizes the infant identifiers (prefixes `CRIANCA-` and `INFANT-`). Those are never read as digits.
- `validate_cpf(cpf)` normalizes internally and never raises. Anything that is not a valid 11-digit CPF returns `False`.
- `format_cpf(raw)` returns `000.000.000-00`, or `""` without 11 digits.
- `new_placeholder_cpf()` generates the infant identifier.

**2. `GET /api/v1/clients/validate-cpf/?cpf=`** always returns 200: `{valid, normalized, formatted, exists, person: {id, name, is_infant} | null, message}`. The form calls it while the attendant types, so a wrong or duplicated CPF shows up before the save. A 4xx would read as a broken request, not as an answer.

**3. Drafts warn instead of failing** (ADR-0007). A draft with an invalid CPF, or with a CPF that belongs to another person, is saved without touching the client record. The response lists `warnings: [{code: "cpf_invalido" | "cpf_ja_cadastrado", message}]`. The strict save still refuses an invalid CPF (400, pt-BR message).

### Consequences

- The same input gives the same normalized CPF and the same validity everywhere.
- Infant identifiers survive round-trips through the form.
- The attendant learns about a duplicate client while filling in the form, not on the final save.

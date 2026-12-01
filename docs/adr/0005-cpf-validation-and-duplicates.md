# 5. CPF validation and duplicate handling

Date: 2026-04-19

## Status

Accepted. Amended 2026-11-30 (see "Amendment" below) and 2026-12-01 (see "Amendment: a typed CPF never takes over another person"; it supersedes decision 4).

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

## Amendment (2026-12-01): a typed CPF never takes over another person

### Context

Production defect, present before and after the 2026-11-30 amendment. Typing a CPF that already belongs to *another* person (a client, a coworker, the administrator) in the OS step Cliente (strict or draft), in Triagem or in OS create re-pointed the order to that person **and** overwrote their name with what was typed. The merge of decision 4 renamed the owner too, and every typed phone or address was appended to the owner; screens show the most recent contact, so appending was replacing in practice. An attendant could rename the administrator.

### Decision

**1. One rule, in `accounts/client_identity.py`.** A request never changes the name, CPF or `is_infant` of a Person it found by CPF. Only the order's own client can be edited from the order, and only when it is a `CLIENTE` (an order that the old defect already pointed at an employee no longer renames them).

**2. Without an explicit choice the server refuses.** OS update (strict), pre-triage and OS create answer **409** before writing anything:

```json
{"error": "CPF já cadastrado para <NOME>. Use o cadastro existente ou corrija o CPF.",
 "code": "cpf_ja_cadastrado", "person": {"id": 12, "name": "<NOME>"}}
```

The draft keeps answering 200 and returns the same text as a `cpf_ja_cadastrado` warning. While that warning stands, the draft writes nothing to any client record: the name, phone and address typed next to someone else's CPF belong to neither person until the attendant decides.

**3. The explicit choice links, it does not edit.** `usar_cliente_existente: true` (OS update: inside `cliente` or at the top level; pre-triage and create: top level), or the chosen id equal to the owner's id (`cliente.id` on the OS update, `cliente_id` on pre-triage/create), links the order to the existing person. Their name and CPF stay as they are. A typed phone, e-mail or address is added only when that person has none of that kind, and never to an employee. An id of someone else is not a choice.

**4. The temporary person from triage is merged only by the explicit choice, and only into gaps** (`service_control/client_link.py`, replaces decision 4 of the original ADR). When an order whose client is a temporary person (no CPF, not infant, no login, `CLIENTE`) is linked to the existing owner — strict save or draft, always through `usar_cliente_existente`/the owner's id — the temporary person's latest phone, e-mail and address are copied to the owner only for a kind the owner has none of. Its contacts are no longer moved: moving made the triage phone the owner's most recent one. The temporary person is then deleted only when nothing else references it (another order, a voucher, a complaint, an event participation); otherwise it is left intact with its own contacts. The row lock of decision 4 is kept, now on the temporary person.

**5. The Clientes screen registers or edits; it never does both.**
- `POST clients/register/` only creates. A CPF that already exists → the same 409 body. It no longer updates anybody.
- `PUT|PATCH clients/<id>/update/` (new) edits a client by id: name, phone, e-mail, address; an absent field stays as it is. Editing only the phone keeps the e-mail shown (the new contact row carries the untouched value). The CPF is not changed here: the client's own CPF (any format), an empty value or the infant identifier are accepted and ignored; someone else's CPF → 409 `cpf_ja_cadastrado`; any other CPF → 400 `cpf_alterado`, pointing to Editar CPF.
- `PUT clients/<id>/update-cpf/` (admin) is the only way to change a client's CPF. Someone else's CPF → 409 with the same body (it was a 400 with free text).
- A client without CPF, or with an infant identifier (`CRIANCA-`/`INFANT-`), is edited the same way without sending a CPF; an empty CPF or the identifier echoed back is not an error. Digits read out of the identifier are not "the client's own CPF".
- `clients/list/` and `clients/<id>/` add `has_cpf` (a valid 11-digit CPF), `cpf_formatted` (`""` otherwise) and `is_infant`, so the form never derives digits from `CRIANCA-…`. `cpf` still carries the stored value.
- `clients/list/?search=` also matches a CPF typed with dots, dash, slash or spaces, whole or partial: when the search holds only digits and that punctuation, its digits are matched against the stored CPF too.
- Employees are never edited through client endpoints: `update/` and `update-cpf/` answer 403 for any non-`CLIENTE` person.

### Consequences

- The attendant sees whose CPF it is and decides: use that client, or fix the CPF.
- Nobody's identity changes as a side effect of filling in an order.
- The frontend must handle 409 `cpf_ja_cadastrado` on the strict save, pre-triage, create and Clientes register, and resend with `usar_cliente_existente: true` when the attendant picks the existing client (orders only; the Clientes screen opens the existing client instead).
- Editing a client stops creating a duplicate person when the CPF field changes.

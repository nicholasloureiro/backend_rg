"""Lançamentos de pagamento (payment_details) de uma OS.

Ponto único para montar um lançamento, ler sua data, conciliar o sinal enviado
pelo formulário e recalcular o valor pago a partir do livro, para que as regras
de data e forma de pagamento mudem em um lugar só.
"""

import copy
import re
import unicodedata
import uuid
from datetime import datetime, time
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo

from django.utils import timezone
from django.utils.dateparse import parse_date, parse_datetime

SAO_PAULO = ZoneInfo("America/Sao_Paulo")

# Chaves canônicas e os nomes pelos quais cada forma já foi gravada/digitada.
_METHOD_SYNONYMS = {
    "pix": ("pix",),
    "dinheiro": ("dinheiro", "especie", "em especie", "cash"),
    "credito": (
        "credito",
        "cartao de credito",
        "cartao credito",
        "credito cartao",
        "cartao",
        "credit",
    ),
    "debito": ("debito", "cartao de debito", "cartao debito", "debito cartao", "debit"),
    "transferencia": (
        "transferencia",
        "transferencia bancaria",
        "ted",
        "doc",
        "ted/doc",
    ),
    "link": ("link", "link de pagamento", "link pagamento"),
    "voucher": ("voucher", "vale", "vale credito"),
}
_METHOD_BY_SYNONYM = {
    synonym: key for key, synonyms in _METHOD_SYNONYMS.items() for synonym in synonyms
}


class PaymentLedgerError(ValueError):
    """Lançamento recusado por regra de negócio; a mensagem vai para o usuário."""


def normalize_payment_method(raw):
    """Chave canônica da forma de pagamento; "" quando não informada.

    Forma desconhecida vira um slug em minúsculas em vez de erro: relatórios
    antigos têm formas que não estão na lista e não podem sumir.
    """
    if raw is None:
        return ""
    text = unicodedata.normalize("NFKD", str(raw))
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    text = " ".join(text.lower().split())
    if not text:
        return ""
    if text in _METHOD_BY_SYNONYM:
        return _METHOD_BY_SYNONYM[text]
    return re.sub(r"[^a-z0-9]+", "_", text).strip("_")


def payment_methods_string(payment_details):
    """ "pix, credito": formas do livro, canônicas e sem repetição; None se não há."""
    methods = []
    for entry in payment_details or []:
        if not isinstance(entry, dict):
            continue
        method = normalize_payment_method(entry.get("forma_pagamento"))
        if method and method not in methods:
            methods.append(method)
    return ", ".join(methods) if methods else None


def build_payment_entry(amount, forma_pagamento, tipo, data=None, motivo=None, parcelas=None):
    """Build a payment_details entry with a stable UUID id and normalized timestamp.

    `data` accepts date, datetime, or ISO-format string; None defaults to now.
    Date-only inputs are anchored at 12:00 UTC so the day is unambiguous in any timezone.
    `parcelas` só é guardado para crédito: nas outras formas não há parcelamento.
    """
    if data is None:
        ts = timezone.now().isoformat()
    elif isinstance(data, str):
        ts = data
    elif hasattr(data, "isoformat"):
        if hasattr(data, "hour"):
            ts = data.isoformat()
        else:
            ts = f"{data.isoformat()}T12:00:00+00:00"
    else:
        ts = str(data)
    entry = {
        "id": str(uuid.uuid4()),
        "amount": float(amount),
        "forma_pagamento": forma_pagamento,
        "tipo": tipo,
        "data": ts,
    }
    if motivo:
        entry["motivo"] = motivo
    if parcelas and normalize_payment_method(forma_pagamento) == "credito":
        entry["parcelas"] = int(parcelas)
    return entry


def recompute_advance_payment(payment_details):
    """Return the net advance_payment from payment_details, treating estorno as negative."""
    if not isinstance(payment_details, list):
        return Decimal("0")
    total = Decimal("0")
    for entry in payment_details:
        if not isinstance(entry, dict):
            continue
        amt = Decimal(str(entry.get("amount", 0) or 0))
        if entry.get("tipo") == "estorno":
            total -= abs(amt)
        else:
            total += amt
    return total


def sinal_total(payment_details):
    """Soma dos lançamentos de tipo sinal."""
    total = Decimal("0")
    for entry in payment_details or []:
        if isinstance(entry, dict) and entry.get("tipo") == "sinal":
            total += _to_decimal(entry.get("amount")) or Decimal("0")
    return float(total)


def _parse_entry_datetime(raw):
    """(datetime | None, date_only) do campo `data` de um lançamento."""
    if not isinstance(raw, str) or not raw.strip():
        return None, False
    raw = raw.strip()
    # A data pura primeiro: parse_datetime também a aceita, como meia-noite.
    try:
        only_date = parse_date(raw)
    except ValueError:
        only_date = None
    if only_date is not None:
        return datetime.combine(only_date, time.min), True
    try:
        parsed = parse_datetime(raw)
    except ValueError:
        parsed = None
    return parsed, False


def _is_date_only_placeholder(parsed):
    """Data sem hora: meio-dia UTC (formato antigo) ou meia-noite de São Paulo."""
    if parsed.tzinfo is None:
        return False
    if parsed.utcoffset().total_seconds() == 0:
        return parsed.time() == time(12, 0)
    return parsed.astimezone(SAO_PAULO).time() == time.min


def entry_local_date_time(entry):
    """(data, hora) do lançamento no relógio de São Paulo, como texto ISO.

    Hora None quando o lançamento só tem a data. (None, None) se não der para ler.
    Lançamento sem fuso já foi gravado no relógio de São Paulo.
    """
    if not isinstance(entry, dict):
        return None, None
    parsed, date_only = _parse_entry_datetime(entry.get("data"))
    if parsed is None:
        return None, None
    if date_only:
        return parsed.date().isoformat(), None
    if parsed.tzinfo is None:
        return parsed.date().isoformat(), parsed.time().isoformat(timespec="seconds")
    if _is_date_only_placeholder(parsed):
        if parsed.utcoffset().total_seconds() == 0:
            return parsed.date().isoformat(), None
        return parsed.astimezone(SAO_PAULO).date().isoformat(), None
    local = parsed.astimezone(SAO_PAULO)
    return local.date().isoformat(), local.time().isoformat(timespec="seconds")


def _entry_on_new_date(raw, new_date):
    """O mesmo horário local do lançamento, no dia `new_date`."""
    parsed, date_only = _parse_entry_datetime(raw)
    if date_only:
        return new_date.isoformat()
    if parsed.tzinfo is None:
        return datetime.combine(new_date, parsed.time()).isoformat()
    if _is_date_only_placeholder(parsed) and parsed.utcoffset().total_seconds() == 0:
        return f"{new_date.isoformat()}T12:00:00+00:00"
    local = parsed.astimezone(SAO_PAULO)
    return datetime.combine(new_date, local.time(), tzinfo=SAO_PAULO).isoformat()


def move_sinal_entries_to_date(payment_details, old_date, new_date):
    """Leva para `new_date` os sinais lançados no dia `old_date`. Devolve quantos moveu.

    Só o sinal acompanha a data do pedido: ele foi pago no atendimento. Restante,
    parcial, estorno e indenização — e sinais pagos em outro dia — aconteceram
    quando aconteceram, e movê-los tiraria dinheiro do caixa do dia certo.
    """
    moved = 0
    old_iso = old_date.isoformat() if hasattr(old_date, "isoformat") else str(old_date)
    for entry in payment_details or []:
        if not isinstance(entry, dict) or entry.get("tipo") != "sinal":
            continue
        local_date, _ = entry_local_date_time(entry)
        if local_date != old_iso:
            continue
        entry["data"] = _entry_on_new_date(entry["data"], new_date)
        moved += 1
    return moved


def _to_decimal(value):
    if isinstance(value, bool):
        return None
    try:
        amount = Decimal(str(value)).quantize(Decimal("0.01"))
    except (InvalidOperation, TypeError, ValueError):
        return None
    return amount if amount.is_finite() else None


# Leitura tolerante de valor digitado: None quando não é número.
to_amount = _to_decimal


def is_readable_payment_date(raw):
    """True para data (AAAA-MM-DD) ou data e hora ISO; False para o resto."""
    if hasattr(raw, "isoformat"):
        return True
    parsed, _ = _parse_entry_datetime(raw)
    return parsed is not None


def payment_details_payload(payment_details):
    """Lançamentos como o detalhe da OS devolve: forma canônica e parcelas explícitas."""
    payload = []
    for entry in payment_details or []:
        if not isinstance(entry, dict):
            continue
        amount = _to_decimal(entry.get("amount"))
        item = {
            "id": entry.get("id"),
            "tipo": entry.get("tipo"),
            "amount": float(amount) if amount is not None else 0.0,
            "forma_pagamento": normalize_payment_method(entry.get("forma_pagamento"))
            or "nao_informado",
            "parcelas": entry.get("parcelas"),
            "data": entry.get("data"),
        }
        for optional in ("motivo", "voucher_id"):
            if entry.get(optional):
                item[optional] = entry[optional]
        payload.append(item)
    return payload


def _is_voucher(entry):
    return bool(entry.get("voucher_id")) or (
        normalize_payment_method(entry.get("forma_pagamento")) == "voucher"
    )


def _valid_incoming(incoming):
    """Só entra o que tem forma e valor positivo: o formulário reenvia linhas vazias."""
    valid = []
    for item in incoming or []:
        if not isinstance(item, dict):
            continue
        amount = _to_decimal(item.get("amount"))
        method = normalize_payment_method(item.get("forma_pagamento"))
        if amount is None or amount <= 0 or not method:
            continue
        valid.append(
            {
                "id": str(item["id"]) if item.get("id") else None,
                "amount": amount,
                "method": method,
                "data": item.get("data") or None,
                "parcelas": item.get("parcelas") or None,
            }
        )
    return valid


def reconcile_sinal_entries(existing, incoming):
    """Devolve o livro com o sinal igual ao enviado pelo formulário.

    O formulário reenvia o sinal inteiro a cada gravação. Recriar os lançamentos
    trocaria id e data toda vez (o pagamento "mudava de dia" ao editar a OS), então:

    - casa por id; sem id, pela mesma forma e valor;
    - o que casou mantém id e data (valor, forma e parcelas seguem o formulário);
    - o que não casou é lançamento novo, no fim do livro;
    - sinal antigo que não veio sai — mas só se veio ao menos um lançamento
      válido: lista vazia nunca apaga o sinal;
    - o que não é sinal nunca é tocado, e um id que pertence a outro tipo de
      lançamento é ignorado (já está no livro; relançar contaria em dobro);
    - voucher não é dinheiro digitado: não sai, não muda e não entra por aqui.
    """
    ledger = [copy.deepcopy(entry) for entry in (existing or [])]
    wanted = _valid_incoming(incoming)

    def is_sinal(entry):
        return isinstance(entry, dict) and entry.get("tipo") == "sinal"

    other_ids = {
        str(entry["id"])
        for entry in ledger
        if isinstance(entry, dict) and not is_sinal(entry) and entry.get("id")
    }
    wanted = [item for item in wanted if item["id"] not in other_ids]
    if not wanted:
        return ledger

    sinal_positions = [index for index, entry in enumerate(ledger) if is_sinal(entry)]
    matches = {}  # posição no livro -> lançamento enviado
    unmatched = []

    # Ids primeiro: um lançamento sem id não pode "roubar" o par de outro que tem.
    for item in wanted:
        position = next(
            (
                index
                for index in sinal_positions
                if index not in matches
                and item["id"]
                and str(ledger[index].get("id")) == item["id"]
            ),
            None,
        )
        if position is None:
            unmatched.append(item)
        else:
            matches[position] = item

    new_items = []
    for item in unmatched:
        position = next(
            (
                index
                for index in sinal_positions
                if index not in matches
                and normalize_payment_method(ledger[index].get("forma_pagamento"))
                == item["method"]
                and _to_decimal(ledger[index].get("amount")) == item["amount"]
            ),
            None,
        )
        if position is None:
            new_items.append(item)
        else:
            matches[position] = item

    result = []
    for index, entry in enumerate(ledger):
        if not is_sinal(entry):
            result.append(entry)
            continue
        if _is_voucher(entry):
            result.append(entry)
            continue
        item = matches.get(index)
        if item is None:
            continue
        if item["method"] == "voucher":
            raise PaymentLedgerError(
                "Voucher não pode ser lançado como sinal aqui. Use o lançamento de "
                "pagamento com voucher."
            )
        entry["amount"] = float(item["amount"])
        entry["forma_pagamento"] = item["method"]
        if item["method"] != "credito":
            entry.pop("parcelas", None)
        elif item["parcelas"]:
            entry["parcelas"] = int(item["parcelas"])
        if not entry.get("id"):
            entry["id"] = str(uuid.uuid4())
        result.append(entry)

    for item in new_items:
        if item["method"] == "voucher":
            raise PaymentLedgerError(
                "Voucher não pode ser lançado como sinal aqui. Use o lançamento de "
                "pagamento com voucher."
            )
        result.append(
            build_payment_entry(
                item["amount"],
                item["method"],
                "sinal",
                data=item["data"],
                parcelas=item["parcelas"],
            )
        )
    return result

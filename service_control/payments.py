"""Lançamentos de pagamento (payment_details) de uma OS.

Ponto único para montar um lançamento, ler sua data, conciliar o sinal enviado
pelo formulário e recalcular o valor pago a partir do livro, para que as regras
de data e forma de pagamento mudem em um lugar só.
"""

import copy
import re
import unicodedata
import uuid
from datetime import datetime, time, timedelta
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo

from django.utils import timezone
from django.utils.dateparse import parse_date, parse_datetime

SAO_PAULO = ZoneInfo("America/Sao_Paulo")
# Offset com que a "data sem hora" é gravada (T00:00:00-03:00).
_NO_TIME_OFFSET = timedelta(hours=-3)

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


def canonical_methods_string(raw):
    """ "PIX, pix, Crédito" -> "pix, credito"; None quando não sobra forma."""
    methods = []
    for method in _method_list(raw):
        if method not in methods:
            methods.append(method)
    return ", ".join(methods) if methods else None


def append_methods(existing, new_entries):
    """payment_method depois de lançar `new_entries`: o que já havia + as formas novas.

    Parte do texto existente pode vir de OS sem livro (pagamento antigo que só
    ficou no texto); por isso soma em vez de recalcular só pelo livro.
    """
    new_methods = payment_methods_string(new_entries) or ""
    return canonical_methods_string(f"{existing or ''}, {new_methods}")


NOT_INFORMED = "nao_informado"

_METHOD_LABELS = {
    "pix": "PIX",
    "dinheiro": "Dinheiro",
    "credito": "Crédito",
    "debito": "Débito",
    "transferencia": "Transferência",
    "link": "Link de pagamento",
    "voucher": "Voucher",
    NOT_INFORMED: "Não informado",
}


def payment_method_label(key):
    """Nome da forma para a tela; forma fora da lista mostra o próprio slug legível."""
    if key in _METHOD_LABELS:
        return _METHOD_LABELS[key]
    text = str(key or "").replace("_", " ").strip()
    return text.capitalize() if text else _METHOD_LABELS[NOT_INFORMED]


MAX_PARCELAS = 24
PARCELAS_ERROR = f"Parcelas deve ser um número inteiro entre 1 e {MAX_PARCELAS}."


def parse_parcelas(raw):
    """Parcelas digitadas: None quando vazio; PaymentLedgerError fora de 1..24."""
    if raw is None or raw == "":
        return None
    if isinstance(raw, bool) or (isinstance(raw, float) and not raw.is_integer()):
        raise PaymentLedgerError(PARCELAS_ERROR)
    try:
        value = int(raw)
    except (TypeError, ValueError):
        raise PaymentLedgerError(PARCELAS_ERROR) from None
    if not 1 <= value <= MAX_PARCELAS:
        raise PaymentLedgerError(PARCELAS_ERROR)
    return value


def _local_iso(value):
    return value.astimezone(SAO_PAULO).isoformat(timespec="seconds")


def _local_midnight_iso(day):
    # combine com o fuso (e não "-03:00" fixo) acerta o horário de verão antigo.
    return datetime.combine(day, time.min, tzinfo=SAO_PAULO).isoformat(timespec="seconds")


def normalize_payment_timestamp(value):
    """Data de um lançamento como ISO com o fuso de São Paulo.

    Mesma regra na gravação e na migração do histórico, para que um lançamento
    caia no mesmo dia do caixa onde quer que seja lido:

    - meio-dia UTC (marcador antigo de "só a data") e data pura viram meia-noite
      local, que os leitores entendem como "sem hora";
    - com fuso: convertida para São Paulo;
    - sem fuso: já é o relógio de São Paulo, só ganha o fuso;
    - vazia: agora, no relógio de São Paulo;
    - texto ilegível fica como está: o histórico não pode perder o que foi escrito.
    """
    if value is None or (isinstance(value, str) and not value.strip()):
        return _local_iso(timezone.localtime(timezone.now(), SAO_PAULO))
    if isinstance(value, datetime):
        parsed, date_only = value, False
    elif hasattr(value, "isoformat"):
        return _local_midnight_iso(value)
    else:
        parsed, date_only = _parse_entry_datetime(str(value))
        if parsed is None:
            return value
    if date_only:
        return _local_midnight_iso(parsed.date())
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=SAO_PAULO).isoformat(timespec="seconds")
    if parsed.utcoffset().total_seconds() == 0 and parsed.time() == time(12, 0):
        return _local_midnight_iso(parsed.date())
    return _local_iso(parsed)


def build_payment_entry(
    amount, forma_pagamento, tipo, data=None, motivo=None, parcelas=None, voucher_id=None
):
    """Lançamento novo: id estável, forma canônica e data no fuso de São Paulo.

    `data` aceita date, datetime ou texto ISO; vazia é agora (normalize_payment_timestamp).
    `parcelas` só é guardado para crédito: nas outras formas não há parcelamento.
    `voucher_id` liga o lançamento ao voucher usado (só com forma voucher).
    """
    method = normalize_payment_method(forma_pagamento)
    entry = {
        "id": str(uuid.uuid4()),
        "amount": float(amount),
        "forma_pagamento": method,
        "tipo": tipo,
        "data": normalize_payment_timestamp(data),
    }
    if motivo:
        entry["motivo"] = motivo
    if parcelas and method == "credito":
        entry["parcelas"] = int(parcelas)
    if voucher_id and method == "voucher":
        entry["voucher_id"] = int(voucher_id)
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


def has_ledger(order):
    details = order.payment_details
    return isinstance(details, list) and any(isinstance(entry, dict) for entry in details)


def net_paid(order):
    """Valor pago líquido da OS (estornos descontados) como Decimal.

    O livro é a fonte; OS antigas sem livro só têm advance_payment.
    """
    if has_ledger(order):
        return recompute_advance_payment(order.payment_details).quantize(Decimal("0.01"))
    return Decimal(str(order.advance_payment or 0)).quantize(Decimal("0.01"))


def legacy_paid_entry(order):
    """Lançamento de sinal que representa o valor pago de uma OS antiga sem livro.

    Ao lançar o primeiro item no livro dessa OS (ex.: o estorno do cancelamento),
    o Financeiro passa a ler só o livro; sem este lançamento o dinheiro recebido
    sumiria do caixa. Mesma forma e dia que o Financeiro já mostrava.
    """
    entry = build_payment_entry(
        Decimal(str(order.advance_payment or 0)),
        _legacy_method(order),
        "sinal",
        data=order.order_date,
    )
    entry["legado"] = True
    return entry


def ledger_for_new_entries(order):
    """Livro onde um lançamento novo vai ser acrescentado.

    OS antiga sem livro ganha antes o lançamento do valor já pago: com o primeiro
    item no livro, Financeiro e edição passam a ler só o livro, e os 200 pagos
    antes dele sumiriam do caixa e do valor pago.
    """
    if not has_ledger(order):
        paid = Decimal(str(order.advance_payment or 0))
        return [legacy_paid_entry(order)] if paid > 0 else []
    return list(order.payment_details)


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
    # Nos dias em que o horário de verão antigo começava à meia-noite (ex.: 2018-11-04)
    # 00:00 não existiu: o texto gravado diz 00:00-03:00, mas em São Paulo vira 01:00.
    if parsed.utcoffset() == _NO_TIME_OFFSET and parsed.time() == time.min:
        return True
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
    if _is_date_only_placeholder(parsed):
        if parsed.utcoffset().total_seconds() == 0:
            return f"{new_date.isoformat()}T12:00:00+00:00"
        return _local_midnight_iso(new_date)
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
        # A data agora segue o pedido: a volta da migração 0037 não pode desfazer isso.
        entry.pop("data_original", None)
        moved += 1
    return moved


def parse_positive_amount(raw):
    """Valor digitado como Decimal > 0; None quando vazio, ilegível, zero ou negativo."""
    if raw is None or isinstance(raw, bool) or raw == "":
        return None
    try:
        amount = Decimal(str(raw))
    except (InvalidOperation, TypeError, ValueError):
        return None
    if not amount.is_finite() or amount <= 0:
        return None
    return amount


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
                "raw_method": item.get("forma_pagamento"),
                "data": item.get("data") or None,
                "parcelas": item.get("parcelas") or None,
            }
        )
    return valid


def _apply_form_item(entry, item, amount):
    """Valor, forma e parcelas do formulário num lançamento que mantém id e data."""
    if item["method"] == "voucher":
        raise PaymentLedgerError(VOUCHER_AS_SINAL_ERROR)
    entry["amount"] = float(amount)
    if normalize_payment_method(entry.get("forma_pagamento")) != item["method"]:
        # Trocada pelo atendente: desfazer a migração não pode trazer a antiga.
        entry.pop("forma_original", None)
    entry["forma_pagamento"] = item["method"]
    if item["method"] != "credito":
        entry.pop("parcelas", None)
    elif item["parcelas"]:
        entry["parcelas"] = int(item["parcelas"])
    if not entry.get("id"):
        entry["id"] = str(uuid.uuid4())
    return entry


VOUCHER_AS_SINAL_ERROR = (
    "Voucher não pode ser lançado como sinal aqui. Use o lançamento de "
    "pagamento com voucher."
)


def _pool_into_removed(ledger, removed, new_items):
    """Reaproveita o dia dos sinais que sairiam para o dinheiro que entra no lugar.

    Devolve ({posição: [(valor, item)]}, itens que sobram). Sem isso, o formulário
    que reenvia o sinal sem id e com outro valor apagava o lançamento antigo e
    gravava o valor inteiro hoje: o dinheiro mudava de dia. Assim o que já foi
    recebido fica no dia em que entrou e só a diferença vira lançamento novo.
    Item com data explícita é respeitado e não entra na conta.
    """
    slots = [[index, max(_to_decimal(ledger[index].get("amount")) or Decimal("0"), Decimal("0"))]
             for index in removed]
    pooled = {}
    leftovers = []
    for item in new_items:
        if item["method"] == "voucher":
            raise PaymentLedgerError(VOUCHER_AS_SINAL_ERROR)
        if item["data"]:
            leftovers.append(item)
            continue
        remaining = item["amount"]
        for slot in slots:
            if remaining <= 0:
                break
            if slot[1] <= 0:
                continue
            take = min(slot[1], remaining)
            pooled.setdefault(slot[0], []).append((take, item))
            slot[1] -= take
            remaining -= take
        if remaining > 0:
            leftovers.append({**item, "amount": remaining})
    return pooled, leftovers


def reconcile_sinal_entries(existing, incoming, keep_dates=False):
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
    - voucher não é dinheiro digitado: não sai, não muda e não entra por aqui;
    - keep_dates=True (formulário sem id): o dinheiro novo ocupa antes o lugar,
      e o dia, dos sinais que sairiam (_pool_into_removed).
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

    pooled = {}
    if keep_dates:
        removed = [
            index
            for index in sinal_positions
            if index not in matches and not _is_voucher(ledger[index])
        ]
        pooled, new_items = _pool_into_removed(ledger, removed, new_items)

    result = []
    for index, entry in enumerate(ledger):
        if not is_sinal(entry):
            result.append(entry)
            continue
        if _is_voucher(entry):
            result.append(entry)
            continue
        item = matches.get(index)
        if item is not None:
            result.append(_apply_form_item(entry, item, item["amount"]))
            continue
        for piece, (amount, pooled_item) in enumerate(pooled.get(index, [])):
            part = entry if piece == 0 else {**copy.deepcopy(entry), "id": str(uuid.uuid4())}
            result.append(_apply_form_item(part, pooled_item, amount))

    for item in new_items:
        if item["method"] == "voucher":
            raise PaymentLedgerError(VOUCHER_AS_SINAL_ERROR)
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


LEGACY_FORM_SINAL_ERROR = (
    "Esta OS já tem pagamentos lançados além do sinal (parcial, restante, estorno ou "
    "voucher) ou com mais de uma forma, e o formulário mostra tudo isso numa linha "
    "só. Para mudar o que foi pago, edite ou registre o lançamento no histórico de "
    "pagamentos da OS."
)


def _method_list(raw):
    """Formas citadas num texto como "pix, credito", em chaves canônicas e em ordem."""
    if raw is None:
        return []
    parts = (normalize_payment_method(part) for part in str(raw).split(","))
    return [part for part in parts if part]


def _method_set(raw):
    return frozenset(_method_list(raw))


def _ledger_entries(payment_details):
    return [entry for entry in (payment_details or []) if isinstance(entry, dict)]


def _cash_sinal_amounts(payment_details):
    """Multiconjunto (forma, valor) dos sinais em dinheiro: o que o formulário mexe."""
    amounts = {}
    for entry in _ledger_entries(payment_details):
        if entry.get("tipo") != "sinal" or _is_voucher(entry):
            continue
        key = (
            normalize_payment_method(entry.get("forma_pagamento")),
            _to_decimal(entry.get("amount")),
        )
        amounts[key] = amounts.get(key, 0) + 1
    return amounts


def _is_paid_summary_echo(ledger, wanted, advance_payment, payment_method):
    """A linha única é o resumo que o detalhe devolveu, sem alteração?

    O detalhe devolve sinal = advance_payment e forma = payment_method; o
    formulário atual reenvia os dois como uma linha de sinal sem id.
    """
    if len(wanted) != 1 or wanted[0]["id"]:
        return False
    item = wanted[0]
    paid = set()
    if _ledger_entries(ledger):
        paid.add(_to_decimal(recompute_advance_payment(ledger)))
    if advance_payment is not None:
        paid.add(_to_decimal(advance_payment))
    if item["amount"] not in paid:
        return False
    methods = _method_set(item["raw_method"])
    ledger_methods = frozenset(
        method
        for method in (
            normalize_payment_method(entry.get("forma_pagamento"))
            for entry in _ledger_entries(ledger)
        )
        if method
    )
    return bool(methods) and methods in (ledger_methods, _method_set(payment_method))


def legacy_gap_entry(payment_details, advance_payment, payment_method, legacy_date):
    """Lançamento legado para o valor pago que o livro não registra; None se não falta nada.

    OS paga antes do livro (ou com livro parcial) guarda o pago em advance_payment.
    Esse dinheiro entrou no dia do pedido, não no dia em que alguém edita a OS.
    """
    if advance_payment is None:
        return None
    gap = (_to_decimal(advance_payment) or Decimal("0")) - recompute_advance_payment(
        payment_details
    )
    if gap <= 0:
        return None
    methods = _method_list(payment_method)
    entry = build_payment_entry(
        gap, methods[0] if methods else NOT_INFORMED, "sinal", data=legacy_date
    )
    entry["legado"] = True
    return entry


def reconcile_form_sinal(
    existing, incoming, advance_payment=None, payment_method=None, legacy_date=None
):
    """reconcile_sinal_entries para o sinal enviado pelo formulário de edição.

    O formulário atual (osMappers.js) não lê os lançamentos: mostra o valor pago
    inteiro (advance_payment) e a lista de formas (payment_method) como uma única
    linha de sinal e a reenvia a cada gravação. Conciliar essa linha como sinal
    contaria de novo o parcial/restante/voucher que ela já inclui, e o valor pago
    cresceria a cada carregar e gravar. Por isso, quando nenhuma linha tem id:

    - a linha resumo sem alteração não muda o livro;
    - se o livro tem dinheiro fora do sinal, ou uma linha cita mais de uma forma,
      qualquer mudança no dinheiro do sinal é recusada: não há como saber quanto
      da linha é sinal. Reenviar o sinal real (mesma forma e valor) segue aceito.

    Linhas com id vêm de quem lê payment_details e seguem a conciliação normal.

    Sem id, nenhum dinheiro já recebido muda de dia: o valor pago que o livro não
    tem (OS de antes do livro) entra como lançamento legado no `legacy_date` (dia
    do pedido) e o que mudou ocupa o dia dos lançamentos que substitui; só a
    diferença a mais vira lançamento de hoje.
    """
    ledger = [copy.deepcopy(entry) for entry in (existing or [])]
    wanted = _valid_incoming(incoming)
    if not wanted or any(item["id"] for item in wanted):
        return reconcile_sinal_entries(ledger, incoming)

    if _is_paid_summary_echo(ledger, wanted, advance_payment, payment_method):
        return ledger

    gap = legacy_gap_entry(ledger, advance_payment, payment_method, legacy_date)
    base = ledger + [gap] if gap else ledger
    if gap and _is_paid_summary_echo(base, wanted, advance_payment, payment_method):
        return ledger

    result = reconcile_sinal_entries(base, incoming, keep_dates=True)
    ambiguous = any(len(_method_set(item["raw_method"])) > 1 for item in wanted) or any(
        entry.get("tipo") != "sinal" or _is_voucher(entry)
        for entry in _ledger_entries(base)
    )
    if ambiguous and _cash_sinal_amounts(result) != _cash_sinal_amounts(base):
        raise PaymentLedgerError(LEGACY_FORM_SINAL_ERROR)
    if gap and result == base:
        # Nada mudou: o lançamento legado só entra quando o sinal muda de fato.
        return ledger
    return result


def _entry_amount(raw):
    """Valor como o Financeiro sempre leu (Decimal do texto); None se não é número."""
    if isinstance(raw, bool):
        return None
    try:
        amount = Decimal(str(raw if raw is not None else 0))
    except (InvalidOperation, ValueError):
        return None
    return amount if amount.is_finite() else None


def _iso_day(value):
    if value is None:
        return None
    if isinstance(value, datetime):
        if timezone.is_aware(value):
            value = value.astimezone(SAO_PAULO)
        return value.date().isoformat()
    return value.isoformat() if hasattr(value, "isoformat") else str(value)[:10]


def _legacy_method(order):
    # OS sem livro só guarda o texto "pix, credito": não dá para repartir o valor,
    # então a linha fica com a primeira forma registrada.
    methods = _method_list(order.payment_method)
    return methods[0] if methods else NOT_INFORMED


def iter_transactions(order):
    """Cada entrada de dinheiro da OS, uma vez, como o caixa a enxerga.

    Leitor único do livro para Financeiro, Planilha e Dashboard: forma canônica
    (nao_informado quando vazia), estorno negativo, data e hora no relógio de São
    Paulo (hora None quando o lançamento só tem a data) e entry_id em toda linha
    que vem do livro. OS antigas sem livro geram a linha de sinal pelo valor pago
    e, se FINALIZADO, a de restante pelo valor restante; essas não têm entry_id.
    """
    details = order.payment_details
    has_ledger = isinstance(details, list) and bool(details)
    order_day = _iso_day(order.order_date)

    if has_ledger:
        for entry in details:
            if not isinstance(entry, dict):
                continue
            amount = _entry_amount(entry.get("amount"))
            tipo = entry.get("tipo", "sinal")
            if amount is None or (amount <= 0 and tipo != "estorno"):
                continue
            day, hour = entry_local_date_time(entry)
            if day is None:
                day, hour = order_day, None
            yield {
                "entry_id": entry.get("id"),
                "tipo": tipo,
                # Só o estorno sai do caixa; indenização é dinheiro do cliente.
                "amount": -abs(amount) if tipo == "estorno" else amount,
                "method": normalize_payment_method(entry.get("forma_pagamento"))
                or NOT_INFORMED,
                "parcelas": entry.get("parcelas") or None,
                "date": day,
                "time": hour,
            }
    else:
        paid = _entry_amount(order.advance_payment)
        if paid is not None and paid > 0:
            yield {
                "entry_id": None,
                "tipo": "sinal",
                "amount": paid,
                "method": _legacy_method(order),
                "parcelas": None,
                "date": order_day,
                "time": None,
            }

    phase = getattr(order, "service_order_phase", None)
    if phase is None or phase.name != "FINALIZADO":
        return
    remaining = _entry_amount(order.remaining_payment)
    if remaining is None or remaining <= 0:
        return
    if has_ledger and any(
        isinstance(entry, dict) and entry.get("tipo") == "restante" for entry in details
    ):
        return
    yield {
        "entry_id": None,
        "tipo": "restante",
        "amount": remaining,
        "method": _legacy_method(order),
        "parcelas": None,
        "date": _iso_day(order.data_devolvido) or order_day,
        "time": None,
    }

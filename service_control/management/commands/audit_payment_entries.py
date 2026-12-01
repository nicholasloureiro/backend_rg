"""Relatório do livro de pagamentos antes (e depois) da migração 0037.

Só lê: mostra o que a migração vai mudar no caixa de cada dia, para conferir com
a loja antes de aplicar em produção.
"""

from decimal import Decimal, InvalidOperation

from django.core.management.base import BaseCommand, CommandError

from service_control.models import ServiceOrder
from service_control.payments import (
    entry_local_date_time,
    is_readable_payment_date,
    normalize_payment_method,
    recompute_advance_payment,
)

KNOWN_METHODS = {"pix", "dinheiro", "credito", "debito", "transferencia", "link", "voucher"}
CENT = Decimal("0.01")


def _readable_amount(raw):
    if raw is None or raw == "":
        return True  # recompute_advance_payment lê vazio como zero
    try:
        return Decimal(str(raw)).is_finite()
    except (InvalidOperation, TypeError, ValueError):
        return False


def _old_day(raw):
    # Planilha, dashboard e Financeiro liam os 10 primeiros caracteres do texto.
    return raw[:10] if isinstance(raw, str) and raw.strip() else None


class Command(BaseCommand):
    help = (
        "Relatório (somente leitura) do livro de pagamentos: lançamentos que mudam de "
        "dia no relógio de São Paulo, formas fora da lista canônica, datas ilegíveis e "
        "OS cujo valor pago difere do livro."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Obrigatório: o comando nunca grava, só gera o relatório.",
        )
        parser.add_argument(
            "--limit",
            type=int,
            default=50,
            help="Máximo de linhas listadas por seção (os totais contam tudo).",
        )

    def handle(self, *args, **options):
        if not options["dry_run"]:
            raise CommandError("Este comando só gera relatório; rode com --dry-run.")
        limit = options["limit"]

        moved, unknown, drifted, unreadable, bad_dates = [], {}, [], [], []
        orders = (
            ServiceOrder.objects.exclude(payment_details__isnull=True)
            .only("id", "advance_payment", "payment_details")
            .order_by("id")
        )
        for order in orders.iterator(chunk_size=500):
            details = order.payment_details
            if not isinstance(details, list):
                continue
            entries = [entry for entry in details if isinstance(entry, dict)]
            for entry in entries:
                old_day = _old_day(entry.get("data"))
                new_day, _ = entry_local_date_time(entry)
                if old_day and new_day and old_day != new_day:
                    moved.append(
                        f"OS {order.id} lançamento {entry.get('id')}: {old_day} -> {new_day}"
                    )
                raw_date = entry.get("data")
                # Data presente mas ilegível sai dos relatórios filtrados por período.
                if raw_date not in (None, "") and not is_readable_payment_date(raw_date):
                    bad_dates.append(
                        f"OS {order.id} lançamento {entry.get('id')}: data {raw_date!r}"
                    )
                if not _readable_amount(entry.get("amount")):
                    unreadable.append(
                        f"OS {order.id} lançamento {entry.get('id')}: valor {entry.get('amount')!r}"
                    )
                method = normalize_payment_method(entry.get("forma_pagamento"))
                if method and method not in KNOWN_METHODS:
                    unknown.setdefault(method, []).append(order.id)
            # Valor ilegível já entrou na seção própria; somar o livro abortaria o relatório.
            if not entries or not all(_readable_amount(e.get("amount")) for e in entries):
                continue
            ledger = recompute_advance_payment(details).quantize(CENT)
            stored = Decimal(str(order.advance_payment or 0)).quantize(CENT)
            if stored != ledger:
                drifted.append(f"OS {order.id}: advance_payment {stored}, livro {ledger}")

        self._section("Lançamentos que mudam de dia (texto -> São Paulo)", moved, limit)
        unknown_lines = [
            f"{method}: {len(ids)} lançamento(s), OS {', '.join(map(str, sorted(set(ids))[:10]))}"
            for method, ids in sorted(unknown.items())
        ]
        self._section("Formas fora da lista canônica", unknown_lines, limit)
        self._section("OS com valor pago diferente do livro", drifted, limit)
        self._section("Lançamentos com valor ilegível", unreadable, limit)
        self._section("Lançamentos com data ilegível", bad_dates, limit)

    def _section(self, title, lines, limit):
        self.stdout.write(f"{title}: {len(lines)}")
        for line in lines[:limit]:
            self.stdout.write(f"  {line}")
        if len(lines) > limit:
            self.stdout.write(f"  ... e mais {len(lines) - limit}")

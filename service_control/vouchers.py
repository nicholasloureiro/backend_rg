"""Vouchers (crédito do cliente na loja).

Contrato, cláusulas 3 e 7: o dinheiro de um cancelamento e o crédito por problema
causado pela loja viram crédito válido por 12 meses.
"""

import calendar
from datetime import date

VOUCHER_VALIDITY_MONTHS = 12


def add_months(day, months):
    """`day` + `months`, caindo no último dia do mês quando ele não existe (31/01 + 1 = 28/02)."""
    month_index = day.month - 1 + months
    year = day.year + month_index // 12
    month = month_index % 12 + 1
    last_day = calendar.monthrange(year, month)[1]
    return date(year, month, min(day.day, last_day))


def default_expiry(issued_on):
    return add_months(issued_on, VOUCHER_VALIDITY_MONTHS)

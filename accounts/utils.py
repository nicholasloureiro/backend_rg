"""CPF: uma única leitura para todo o sistema.

Toda entrada de CPF (digitada com máscara, colada com espaço, enviada como número
ou ausente) passa por aqui, para que nenhum endpoint precise limpar o valor por
conta própria — cada limpeza caseira aceitava um formato e quebrava em outro.
"""

import re
import uuid

# Criança sem CPF recebe um identificador no campo cpf (que é UNIQUE). O sistema
# gera CRIANCA-; INFANT- é o prefixo que o código antigo procurava e pode existir
# em registros antigos.
PLACEHOLDER_CPF_PREFIXES = ("CRIANCA-", "INFANT-")


def normalize_cpf(raw) -> str:
    """Devolve só os dígitos do CPF; "" para qualquer coisa que não seja texto ou inteiro."""
    if isinstance(raw, bool):
        return ""
    if isinstance(raw, int):
        # Número JSON perde os zeros à esquerda do CPF.
        return str(raw).zfill(11) if raw > 0 else ""
    if not isinstance(raw, str):
        return ""
    return re.sub(r"\D", "", raw)


def is_placeholder_cpf(raw) -> bool:
    """True para o identificador de cliente infantil (não é um CPF)."""
    return isinstance(raw, str) and raw.strip().upper().startswith(PLACEHOLDER_CPF_PREFIXES)


def new_placeholder_cpf() -> str:
    return f"CRIANCA-{uuid.uuid4().hex[:12].upper()}"


def format_cpf(raw) -> str:
    """000.000.000-00, ou "" quando não há 11 dígitos."""
    cpf = normalize_cpf(raw)
    if len(cpf) != 11:
        return ""
    return f"{cpf[:3]}.{cpf[3:6]}.{cpf[6:9]}-{cpf[9:]}"


def validate_cpf(cpf) -> bool:
    """Valida os dígitos verificadores. Normaliza a entrada e nunca levanta exceção."""
    if is_placeholder_cpf(cpf):
        return False
    cpf = normalize_cpf(cpf)
    if len(cpf) != 11:
        return False

    # Sequências de um dígito só passam na conta, mas não são CPFs emitidos.
    if cpf == cpf[0] * 11:
        return False

    for position in (9, 10):
        total = sum(int(cpf[i]) * (position + 1 - i) for i in range(position))
        remainder = total % 11
        expected = 0 if remainder < 2 else 11 - remainder
        if int(cpf[position]) != expected:
            return False

    return True

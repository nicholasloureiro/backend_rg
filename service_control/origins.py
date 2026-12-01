"""Canais de origem do cliente (came_from).

LOCAL e ENCERRAMENTO existem em OS antigas e nunca são reescritos: continuam
aparecendo nos relatórios, mas não são mais oferecidos no cadastro.
"""

ACTIVE_ORIGINS = (
    ("CLIENTE", "Cliente"),
    ("SITE", "Site"),
    ("INSTAGRAM", "Instagram"),
    ("FACEBOOK", "Facebook"),
    ("GOOGLE", "Google"),
    ("INDICACAO", "Indicação"),
    ("LISTA", "Lista"),
    ("FACHADA", "Fachada"),
    ("OUTRO", "Outro"),
)

LEGACY_ORIGINS = (
    ("LOCAL", "Local"),
    ("ENCERRAMENTO", "Encerramento"),
)

ACTIVE_ORIGIN_VALUES = tuple(value for value, _ in ACTIVE_ORIGINS)


def origins_payload():
    def rows(pairs):
        return [{"value": value, "label": label} for value, label in pairs]

    return {"active": rows(ACTIVE_ORIGINS), "legacy": rows(LEGACY_ORIGINS)}

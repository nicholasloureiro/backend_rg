"""Itens e acessórios de uma OS: leitura para o payload e substituição na gravação.

Detalhe, listagens por fase (V1/V2) e histórico do cliente devolvem o mesmo
formato; a gravação estrita e o rascunho criam as mesmas linhas. Tudo passa por
aqui para que um campo novo de item entre em um lugar só.
"""

from django.db import transaction

from products.models import TemporaryProduct

from .models import ServiceOrderItem

# product_type de produto temporário (sem acento) que vai em "itens".
CLOTHING_TYPES = ("paleto", "camisa", "calca", "colete")
# Product.tipo do estoque vem da planilha, com acento.
STOCK_CLOTHING_TYPES = ("paleto", "camisa", "calça", "colete")
# Todo o resto (gravata, sapato, suspensorio, cinto, lenco, passante, meia) é
# acessório: a classificação é por exclusão para um tipo novo não sumir da OS.

# Tamanho máximo de cada campo de texto do formulário, igual à coluna onde ele é
# gravado. O serializer recusa (400) e o rascunho pula a entrada: estourar a
# coluna no meio da troca apagaria os itens antigos sem gravar os novos.
# Descrição/extras são TextField; 1000 é o teto de bom senso para o formulário.
ITEM_TEXT_LIMITS = {
    "tipo": 20,
    "numero": 50,
    "cor": 50,
    "manga": 50,
    "marca": 100,
    "ajuste": 255,
    "extras": 1000,
    "cintura": 50,
    "perna": 50,
    "ajuste_cintura": 255,
    "ajuste_comprimento": 255,
}
ACCESSORY_TEXT_LIMITS = {
    "tipo": 20,
    "cor": 50,
    "numero": 50,
    "descricao": 1000,
    "marca": 100,
}
MAX_CONJUNTO = 32767  # PositiveSmallIntegerField


def _serialize_temporary(item, temp_product):
    """Devolve ("itens" | "acessorios", payload) de um produto temporário."""
    if temp_product.product_type not in CLOTHING_TYPES:
        return "acessorios", {
            "tipo": temp_product.product_type,
            "numero": temp_product.size or "",
            "cor": temp_product.color or "",
            "descricao": temp_product.description or "",
            "marca": temp_product.brand or "",
            "extensor": temp_product.extensor or False,
            "venda": temp_product.venda or False,
        }

    item_data = {
        "tipo": temp_product.product_type,
        "cor": temp_product.color or "",
        "extras": temp_product.extras or temp_product.description or "",
        "venda": temp_product.venda or False,
        # Extensor só existe em passante, que é acessório.
        "extensor": False,
    }
    if temp_product.product_type in ("paleto", "camisa"):
        item_data.update(
            {
                "numero": temp_product.size or "",
                "manga": temp_product.sleeve_length or "",
                "marca": temp_product.brand or "",
                "ajuste": item.adjustment_notes or "",
            }
        )
    elif temp_product.product_type == "calca":
        item_data.update(
            {
                # Sem `or ""`: calça sem tamanho sempre saiu como null e o
                # frontend já lida com isso.
                "numero": temp_product.size,
                "cintura": temp_product.waist_size or "",
                "perna": temp_product.leg_length or "",
                "marca": temp_product.brand or "",
                "ajuste_cintura": temp_product.ajuste_cintura or "",
                "ajuste_comprimento": temp_product.ajuste_comprimento or "",
            }
        )
    elif temp_product.product_type == "colete":
        item_data.update({"marca": temp_product.brand or ""})
    return "itens", item_data


def _serialize_stock(item, product):
    """Devolve ("itens" | "acessorios", payload) de um produto do estoque."""
    tipo = product.tipo.lower()
    numero = str(product.tamanho) if product.tamanho else ""

    if tipo not in STOCK_CLOTHING_TYPES:
        return "acessorios", {
            "tipo": tipo,
            "numero": numero,
            "cor": product.cor or "",
            "descricao": product.nome_produto or "",
            "marca": product.marca or "",
            "extensor": False,
            "venda": False,
        }

    # Produto do estoque nunca é vendido nem tem extensor.
    item_data = {
        "tipo": tipo,
        "cor": product.cor or "",
        "extras": product.nome_produto or "",
        "venda": False,
        "extensor": False,
    }
    if tipo in ("paleto", "camisa"):
        item_data.update(
            {
                "numero": numero,
                "manga": "",
                "marca": product.marca or "",
                "ajuste": item.adjustment_notes or "",
            }
        )
    elif tipo == "calça":
        item_data.update(
            {
                "numero": numero,
                "cintura": "",
                "perna": "",
                "marca": product.marca or "",
                "ajuste_cintura": "",
                "ajuste_comprimento": "",
            }
        )
    elif tipo == "colete":
        item_data.update({"marca": product.marca or ""})
    return "itens", item_data


def serialize_order_items(order):
    """Devolve (itens, acessorios) da OS no formato do frontend.

    Usa order.items.all() para aproveitar o prefetch de
    items__temporary_product / items__product feito por quem chama.
    """
    buckets = {"itens": [], "acessorios": []}
    # Meta.ordering (conjunto, position, id) vale também para o prefetch.
    for item in order.items.all():
        if item.temporary_product:
            bucket, payload = _serialize_temporary(item, item.temporary_product)
        elif item.product:
            bucket, payload = _serialize_stock(item, item.product)
        else:
            # Produto apagado (SET_NULL): não há o que mostrar.
            continue
        buckets[bucket].append({"id": item.id, "conjunto": item.conjunto, **payload})
    return buckets["itens"], buckets["acessorios"]


FIELD_LABELS = {
    "tipo": "Tipo",
    "numero": "Número",
    "cor": "Cor",
    "manga": "Manga",
    "marca": "Marca",
    "ajuste": "Ajuste",
    "extras": "Extras",
    "cintura": "Cintura",
    "perna": "Perna",
    "ajuste_cintura": "Ajuste da cintura",
    "ajuste_comprimento": "Ajuste do comprimento",
    "descricao": "Descrição",
}


def _overlong_field(entry, limits):
    """(campo, limite) do primeiro texto maior que a coluna; None se cabe tudo."""
    for field, limit in limits.items():
        value = entry.get(field)
        # Número também vai para coluna de texto: conta pelos dígitos gravados.
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            value = str(value)
        if isinstance(value, str) and len(value.strip()) > limit:
            return field, limit
    return None


def first_overlong_entry(itens, acessorios):
    """Rascunho: aviso do primeiro campo maior que a coluna, ou None.

    O rascunho troca todos os itens de uma vez. Pular só a entrada longa apagava
    a peça salva (com as medidas) sem gravar a nova; por isso, com um campo longo,
    nenhum item é trocado e o aviso diz qual campo encurtar.
    """
    for entries, limits in ((itens, ITEM_TEXT_LIMITS), (acessorios, ACCESSORY_TEXT_LIMITS)):
        if not isinstance(entries, list):
            continue
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            found = _overlong_field(entry, limits)
            if found is None:
                continue
            field, limit = found
            tipo = str(entry.get("tipo") or "").strip()[:20]
            piece = f" ({tipo})" if tipo else ""
            return {
                "code": "itens_nao_salvos",
                "field": field,
                "limit": limit,
                "tipo": tipo or None,
                "message": (
                    f"Peças e acessórios não foram salvos neste rascunho: o campo "
                    f"{FIELD_LABELS.get(field, field)}{piece} passa de {limit} caracteres. "
                    "As peças já salvas continuam na OS; encurte o campo e salve de novo."
                ),
            }
    return None


def _conjunto(entry):
    """conjunto do item; o serializer já validou no estrito, o rascunho cai para 1."""
    try:
        value = int(entry.get("conjunto") or 1)
    except (TypeError, ValueError):
        return 1
    return value if 1 <= value <= MAX_CONJUNTO else 1


def _clean_field(value):
    if value is None:
        return None
    if isinstance(value, str):
        return value.strip() if value.strip() else None
    return value


def _create_item(order, item, tipo, user, position):
    temp_product = TemporaryProduct.objects.create(
        product_type=tipo,
        size=_clean_field(item.get("numero")),
        sleeve_length=_clean_field(item.get("manga")),
        color=_clean_field(item.get("cor")),
        brand=_clean_field(item.get("marca")),
        description=_clean_field(item.get("extras")),
        venda=item.get("venda", False),
        created_by=user,
    )
    if tipo == "calca":
        temp_product.waist_size = _clean_field(item.get("cintura"))
        temp_product.leg_length = _clean_field(item.get("perna"))
        temp_product.ajuste_cintura = _clean_field(item.get("ajuste_cintura"))
        temp_product.ajuste_comprimento = _clean_field(item.get("ajuste_comprimento"))
        temp_product.save()
    ServiceOrderItem.objects.create(
        service_order=order,
        temporary_product=temp_product,
        adjustment_needed=bool(_clean_field(item.get("ajuste"))),
        adjustment_notes=_clean_field(item.get("ajuste")),
        conjunto=_conjunto(item),
        position=position,
        created_by=user,
    )


def _create_accessory(order, acessorio, tipo, user, position):
    temp_product = TemporaryProduct.objects.create(
        product_type=tipo,
        size=_clean_field(acessorio.get("numero")),
        color=_clean_field(acessorio.get("cor")),
        brand=_clean_field(acessorio.get("marca")),
        description=_clean_field(acessorio.get("descricao")),
        extensor=acessorio.get("extensor", False),
        venda=acessorio.get("venda", False),
        created_by=user,
    )
    ServiceOrderItem.objects.create(
        service_order=order,
        temporary_product=temp_product,
        conjunto=_conjunto(acessorio),
        position=position,
        created_by=user,
    )


def replace_order_items(order, itens, acessorios, user, strict):
    """Troca os itens da OS pelos enviados. Devolve True se houve troca.

    strict=True (payload validado pelo serializer): `itens`/`acessorios` são None
    quando a chave não veio; basta uma das chaves vir — mesmo com lista vazia —
    para os itens antigos serem apagados, e qualquer erro aborta a troca inteira.

    strict=False (rascunho, payload cru): só troca quando há ao menos um item ou
    acessório, e uma entrada quebrada é pulada sem perder as demais.
    """
    if strict:
        should_replace = itens is not None or acessorios is not None
    else:
        should_replace = bool(itens or acessorios)
    if not should_replace:
        return False

    # Atômico para um erro no meio não deixar a OS sem os itens antigos nem
    # com os novos pela metade.
    with transaction.atomic():
        order.items.all().delete()
        # Posição corre pelas duas listas: o colete vem com os acessórios mas é
        # mostrado com os itens, e precisa de uma posição que não colida.
        position = 0
        for creator, entries in (
            (_create_item, itens),
            (_create_accessory, acessorios),
        ):
            for entry in entries or []:
                position += 1
                if strict:
                    creator(order, entry, entry["tipo"], user, position - 1)
                    continue
                try:
                    # Savepoint próprio: o erro de uma entrada não envenena a
                    # transação das outras.
                    with transaction.atomic():
                        creator(order, entry, entry.get("tipo", ""), user, position - 1)
                except Exception:
                    pass
    return True

"""
BDD — itens da OS em conjuntos, meia e limites de tamanho.

Conjuntos
    Given an OS
    When the form saves items in two conjuntos (1 and 2), in any order
    Then the detail returns every item with its id and conjunto,
         conjunto 1 first and, inside a conjunto, in the order they were sent

Limites
    Given an OS with items
    When a text field is longer than its column
    Then the strict save is a 400 and the old items survive
    And the draft keeps every saved item and warns naming the field

Meia
    Given a meia in acessorios
    When the OS is saved
    Then it is stored as product_type "meia" and comes back as an accessory
"""
from datetime import date
from decimal import Decimal

import pytest

from products.models import TemporaryProduct
from service_control.models import ServiceOrder, ServiceOrderItem, ServiceOrderPhase


@pytest.fixture
def order(db, client_person, attendant_user):
    phase, _ = ServiceOrderPhase.objects.get_or_create(name="PENDENTE")
    ServiceOrderPhase.objects.get_or_create(name="EM_PRODUCAO")
    order = ServiceOrder.objects.create(
        renter=client_person,
        employee=attendant_user,
        attendant=attendant_user,
        order_date=date(2026, 3, 10),
        service_order_phase=phase,
        total_value=Decimal("500.00"),
        service_type="Aluguel",
    )
    temp = TemporaryProduct.objects.create(product_type="colete", color="ANTIGO")
    ServiceOrderItem.objects.create(service_order=order, temporary_product=temp)
    return order


def _put(client, order, ordem_servico, draft=False):
    suffix = "?draft=true" if draft else ""
    return client.put(
        f"/api/v1/service-orders/{order.id}/update/{suffix}",
        {"ordem_servico": ordem_servico},
        format="json",
    )


def _detail(client, order):
    response = client.get(f"/api/v1/service-orders/{order.id}/")
    assert response.status_code == 200, response.content
    return response.data["ordem_servico"]


def _old_colors(order):
    return [i.temporary_product.color for i in order.items.all()]


TWO_CONJUNTOS = {
    "itens": [
        {"tipo": "paleto", "cor": "AZUL", "conjunto": 2},
        {"tipo": "paleto", "cor": "PRETO", "conjunto": 1},
        {"tipo": "camisa", "cor": "BRANCA", "conjunto": 1},
        {"tipo": "calca", "cor": "AZUL", "conjunto": 2},
    ],
    "acessorios": [
        {"tipo": "gravata", "cor": "VERMELHA", "conjunto": 2},
        {"tipo": "meia", "cor": "PRETA", "conjunto": 1},
        # colete vem com os acessórios mas volta em itens
        {"tipo": "colete", "cor": "CINZA", "conjunto": 1},
    ],
}


@pytest.mark.django_db
class TestConjuntos:
    @pytest.mark.parametrize("draft", [False, True])
    def test_two_conjuntos_round_trip(self, admin_client, order, draft):
        response = _put(admin_client, order, TWO_CONJUNTOS, draft=draft)
        assert response.status_code == 200, response.content

        ordem = _detail(admin_client, order)
        assert [(i["tipo"], i["cor"], i["conjunto"]) for i in ordem["itens"]] == [
            ("paleto", "PRETO", 1),
            ("camisa", "BRANCA", 1),
            ("colete", "CINZA", 1),
            ("paleto", "AZUL", 2),
            ("calca", "AZUL", 2),
        ]
        assert [(a["tipo"], a["cor"], a["conjunto"]) for a in ordem["acessorios"]] == [
            ("meia", "PRETA", 1),
            ("gravata", "VERMELHA", 2),
        ]
        stored_ids = set(order.items.values_list("id", flat=True))
        returned_ids = [i["id"] for i in ordem["itens"] + ordem["acessorios"]]
        assert set(returned_ids) == stored_ids
        assert len(returned_ids) == len(stored_ids)

    def test_resaving_what_the_detail_returned_keeps_the_conjuntos(
        self, admin_client, order
    ):
        _put(admin_client, order, TWO_CONJUNTOS)
        first = _detail(admin_client, order)
        _put(admin_client, order, {"itens": first["itens"], "acessorios": first["acessorios"]})
        second = _detail(admin_client, order)
        strip = lambda rows: [{k: v for k, v in r.items() if k != "id"} for r in rows]  # noqa: E731
        assert strip(second["itens"]) == strip(first["itens"])
        assert strip(second["acessorios"]) == strip(first["acessorios"])

    def test_conjunto_defaults_to_one(self, admin_client, order):
        _put(admin_client, order, {"itens": [{"tipo": "paleto"}], "acessorios": [{"tipo": "cinto"}]})
        ordem = _detail(admin_client, order)
        assert [i["conjunto"] for i in ordem["itens"] + ordem["acessorios"]] == [1, 1]

    @pytest.mark.parametrize("conjunto", [0, -1, "abc"])
    def test_invalid_conjunto_is_400_and_old_items_survive(
        self, admin_client, order, conjunto
    ):
        response = _put(admin_client, order, {"itens": [{"tipo": "paleto", "conjunto": conjunto}]})
        assert response.status_code == 400
        assert _old_colors(order) == ["ANTIGO"]

    def test_draft_with_invalid_conjunto_falls_back_to_one(self, admin_client, order):
        response = _put(
            admin_client, order, {"itens": [{"tipo": "paleto", "conjunto": "abc"}]}, draft=True
        )
        assert response.status_code == 200, response.content
        assert [i["conjunto"] for i in _detail(admin_client, order)["itens"]] == [1]

    def test_items_keep_their_order_by_position(self, admin_client, order):
        _put(admin_client, order, TWO_CONJUNTOS)
        rows = list(
            order.items.values_list("temporary_product__color", "conjunto", "position")
        )
        assert rows == [
            ("PRETO", 1, 1),
            ("BRANCA", 1, 2),
            ("PRETA", 1, 5),
            ("CINZA", 1, 6),
            ("AZUL", 2, 0),
            ("AZUL", 2, 3),
            ("VERMELHA", 2, 4),
        ]


@pytest.mark.django_db
class TestLimits:
    def test_widened_columns(self):
        field = TemporaryProduct._meta.get_field
        for name in ("size", "sleeve_length", "leg_length", "waist_size", "collar_size"):
            assert field(name).max_length == 50, name
        assert field("description").get_internal_type() == "TextField"
        assert field("extras").get_internal_type() == "TextField"

    def test_values_up_to_the_column_size_are_stored(self, admin_client, order):
        numero = "4" * 50
        descricao = "D" * 1000
        response = _put(
            admin_client,
            order,
            {
                "itens": [{"tipo": "paleto", "numero": numero, "manga": "M" * 50}],
                "acessorios": [{"tipo": "gravata", "descricao": descricao}],
            },
        )
        assert response.status_code == 200, response.content
        ordem = _detail(admin_client, order)
        assert ordem["itens"][0]["numero"] == numero
        assert ordem["acessorios"][0]["descricao"] == descricao

    @pytest.mark.parametrize(
        "itens, acessorios",
        [
            ([{"tipo": "paleto", "numero": "4" * 51}], None),
            ([{"tipo": "calca", "cintura": "8" * 51}], None),
            ([{"tipo": "paleto", "marca": "M" * 101}], None),
            ([{"tipo": "paleto", "ajuste": "A" * 256}], None),
            ([{"tipo": "paleto", "extras": "E" * 1001}], None),
            ([{"tipo": "p" * 21}], None),
            (None, [{"tipo": "gravata", "cor": "C" * 51}]),
            (None, [{"tipo": "gravata", "descricao": "D" * 1001}]),
        ],
    )
    def test_too_long_is_400_and_old_items_survive(self, admin_client, order, itens, acessorios):
        payload = {}
        if itens is not None:
            payload["itens"] = [{"tipo": "camisa"}] + itens
        if acessorios is not None:
            payload["acessorios"] = acessorios
        response = _put(admin_client, order, payload)
        assert response.status_code == 400, response.content
        assert _old_colors(order) == ["ANTIGO"]

    def test_draft_with_a_too_long_entry_keeps_old_items_and_warns(self, admin_client, order):
        # Antes o rascunho pulava só a entrada longa e trocava o resto: a peça
        # salva no lugar dela sumia da OS. Agora nada é trocado.
        response = _put(
            admin_client,
            order,
            {
                "itens": [{"tipo": "paleto", "numero": "4" * 51}, {"tipo": "camisa"}],
                "acessorios": [{"tipo": "gravata", "cor": "VERMELHA"}],
            },
            draft=True,
        )
        assert response.status_code == 200, response.content
        assert [w["code"] for w in response.data["warnings"]] == ["itens_nao_salvos"]
        assert response.data["warnings"][0]["field"] == "numero"
        assert _old_colors(order) == ["ANTIGO"]

    def test_draft_where_every_entry_is_too_long_keeps_old_items(self, admin_client, order):
        response = _put(
            admin_client, order, {"itens": [{"tipo": "paleto", "numero": "4" * 51}]}, draft=True
        )
        assert response.status_code == 200, response.content
        assert [w["code"] for w in response.data["warnings"]] == ["itens_nao_salvos"]
        assert _old_colors(order) == ["ANTIGO"]

    def test_draft_counts_a_non_text_value_by_its_digits(self, admin_client, order):
        response = _put(
            admin_client, order, {"itens": [{"tipo": "paleto", "numero": int("4" * 60)}]}, draft=True
        )
        assert response.status_code == 200, response.content
        assert [w["code"] for w in response.data["warnings"]] == ["itens_nao_salvos"]
        assert _old_colors(order) == ["ANTIGO"]


@pytest.mark.django_db
class TestMeia:
    def test_meia_is_a_choice_and_an_accessory(self, admin_client, order):
        assert ("meia", "Meia") in TemporaryProduct.PRODUCT_TYPE_CHOICES
        response = _put(
            admin_client,
            order,
            {"acessorios": [{"tipo": "meia", "cor": "PRETA", "descricao": "SOCIAL"}]},
        )
        assert response.status_code == 200, response.content
        assert order.items.get().temporary_product.product_type == "meia"
        ordem = _detail(admin_client, order)
        assert ordem["itens"] == []
        assert ordem["acessorios"] == [
            {
                "id": order.items.get().id,
                "conjunto": 1,
                "tipo": "meia",
                "numero": "",
                "cor": "PRETA",
                "descricao": "SOCIAL",
                "marca": "",
                "extensor": False,
                "venda": False,
            }
        ]

"""
Funcionalidade: rascunho com texto longo demais não apaga peça salva

  O rascunho pulava a entrada com texto maior que a coluna e depois trocava
  todos os itens: o paletó já salvo, com todas as medidas, sumia da OS, e a tela
  ainda dizia "Rascunho salvo!".

  Cenário: Extras do paletó com 1001 caracteres
    Dado uma OS com paletó, camisa, calça e colete salvos
    Quando o rascunho é salvo com o Extras do paletó acima de 1000 caracteres
    Então as quatro peças continuam na OS como estavam
    E a resposta avisa qual campo de qual peça passou de quantos caracteres
    E o resto do rascunho (observações) é salvo
"""
from datetime import date
from decimal import Decimal

import pytest

from products.models import TemporaryProduct
from service_control.models import ServiceOrder, ServiceOrderItem, ServiceOrderPhase


@pytest.fixture
def order(db, client_person, attendant_user):
    phase, _ = ServiceOrderPhase.objects.get_or_create(name="AGUARDANDO_RETIRADA")
    order = ServiceOrder.objects.create(
        renter=client_person, employee=attendant_user, attendant=attendant_user,
        order_date=date(2026, 11, 20), service_order_phase=phase,
        total_value=Decimal("500.00"), service_type="Aluguel",
    )
    for position, (tipo, size) in enumerate(
        [("paleto", "48"), ("camisa", "3"), ("calca", "44"), ("colete", "M")]
    ):
        temp = TemporaryProduct.objects.create(
            product_type=tipo, size=size, color="PRETO", sleeve_length="62"
        )
        ServiceOrderItem.objects.create(
            service_order=order, temporary_product=temp, position=position
        )
    return order


def _pieces(order):
    return [
        (i.temporary_product.product_type, i.temporary_product.size)
        for i in ServiceOrderItem.objects.filter(service_order=order).order_by("position")
    ]


def _draft(client, order, ordem_servico):
    response = client.put(
        f"/api/v1/service-orders/{order.id}/update/?draft=true",
        {"ordem_servico": ordem_servico}, format="json",
    )
    assert response.status_code == 200, response.content
    return response.json()


@pytest.mark.django_db
class TestDraftOverlong:
    def test_saved_pieces_survive_and_warning_names_field(self, admin_client, order):
        before = _pieces(order)
        body = _draft(admin_client, order, {
            "observacoes": "cliente volta sexta",
            "itens": [
                {"tipo": "paleto", "numero": "50", "extras": "E" * 1001},
                {"tipo": "camisa", "numero": "4"},
                {"tipo": "calca", "numero": "46"},
            ],
            "acessorios": [{"tipo": "colete", "numero": "G"}],
        })
        assert _pieces(order) == before
        warning = next(w for w in body["warnings"] if w["code"] == "itens_nao_salvos")
        assert warning["field"] == "extras"
        assert warning["limit"] == 1000
        assert warning["tipo"] == "paleto"
        assert "Extras" in warning["message"] and "1000" in warning["message"]
        order.refresh_from_db()
        assert order.observations == "cliente volta sexta"

    def test_accessory_description_names_the_accessory(self, admin_client, order):
        before = _pieces(order)
        body = _draft(admin_client, order, {
            "itens": [{"tipo": "camisa"}],
            "acessorios": [{"tipo": "gravata", "descricao": "D" * 1001}],
        })
        assert _pieces(order) == before
        warning = next(w for w in body["warnings"] if w["code"] == "itens_nao_salvos")
        assert (warning["field"], warning["limit"], warning["tipo"]) == (
            "descricao", 1000, "gravata"
        )
        assert "Descrição" in warning["message"]

    def test_valid_draft_still_replaces_items(self, admin_client, order):
        body = _draft(admin_client, order, {"itens": [{"tipo": "camisa", "numero": "5"}]})
        assert body["warnings"] == []
        assert _pieces(order) == [("camisa", "5")]

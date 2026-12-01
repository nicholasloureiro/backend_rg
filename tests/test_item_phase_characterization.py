"""
Characterization (golden) tests written BEFORE extracting the item, phase and
event-status helpers out of api_views.py.

They pin today's output — not the desired one. A later stage that changes a rule
(late rules, event status, item ids/conjunto) must change the golden here on
purpose, in the same commit. Item id and conjunto were added that way.

Given a legacy OS with temporary and stock items
When it is read through detail, V1 phase list, V2 phase list and client history
Then the four paths return the same itens/acessorios payload

Given item payloads on the strict and draft update paths
When the OS is saved
Then the stored TemporaryProduct/ServiceOrderItem rows match the golden rows
"""
from datetime import date, timedelta
from decimal import Decimal

import pytest

from products.models import Product, TemporaryProduct
from service_control.models import (
    Event,
    ServiceOrder,
    ServiceOrderItem,
    ServiceOrderPhase,
)

GOLDEN_ITENS = [
    {
        "tipo": "paleto",
        "cor": "PRETO",
        "extras": "EXTRA PALETO",
        "venda": False,
        "extensor": False,
        "numero": "48",
        "manga": "62",
        "marca": "MARCA A",
        "ajuste": "APERTAR",
    },
    {
        # extras vazio cai para description; ajuste/manga vazios viram ""
        "tipo": "camisa",
        "cor": "",
        "extras": "DESC CAMISA",
        "venda": True,
        "extensor": False,
        "numero": "",
        "manga": "",
        "marca": "",
        "ajuste": "",
    },
    {
        "tipo": "calca",
        "cor": "AZUL",
        "extras": "",
        "venda": False,
        "extensor": False,
        "numero": "42",
        "cintura": "80",
        "perna": "100",
        "marca": "MARCA B",
        "ajuste_cintura": "SOLTAR 2CM",
        "ajuste_comprimento": "",
    },
    {
        # calça sem tamanho devolve numero None (os outros tipos devolvem "")
        "tipo": "calca",
        "cor": "",
        "extras": "",
        "venda": False,
        "extensor": False,
        "numero": None,
        "cintura": "",
        "perna": "",
        "marca": "",
        "ajuste_cintura": "",
        "ajuste_comprimento": "",
    },
    {
        "tipo": "colete",
        "cor": "CINZA",
        "extras": "",
        "venda": False,
        "extensor": False,
        "marca": "MARCA C",
    },
    {
        "tipo": "paleto",
        "cor": "MARINHO",
        "extras": "PALETO ESTOQUE",
        "venda": False,
        "extensor": False,
        "numero": "50.00",
        "manga": "",
        "marca": "MARCA E",
        "ajuste": "BARRA",
    },
    {
        "tipo": "calça",
        "cor": "MARINHO",
        "extras": "CALCA ESTOQUE",
        "venda": False,
        "extensor": False,
        "numero": "44.00",
        "cintura": "",
        "perna": "",
        "marca": "MARCA E",
        "ajuste_cintura": "",
        "ajuste_comprimento": "",
    },
    {
        "tipo": "colete",
        "cor": "MARINHO",
        "extras": "COLETE ESTOQUE",
        "venda": False,
        "extensor": False,
        "marca": "MARCA E",
    },
]

GOLDEN_ACESSORIOS = [
    {
        "tipo": "gravata",
        "numero": "",
        "cor": "VERMELHA",
        "descricao": "SLIM",
        "marca": "MARCA D",
        "extensor": False,
        "venda": True,
    },
    {
        "tipo": "passante",
        "numero": "2",
        "cor": "",
        "descricao": "",
        "marca": "",
        "extensor": True,
        "venda": False,
    },
    {
        # tamanho 0 de produto de estoque vira ""
        "tipo": "sapato",
        "numero": "",
        "cor": "PRETO",
        "descricao": "SAPATO ESTOQUE",
        "marca": "MARCA F",
        "extensor": False,
        "venda": False,
    },
]


def _add_temp(order, adjustment_notes=None, **fields):
    temp = TemporaryProduct.objects.create(**fields)
    ServiceOrderItem.objects.create(
        service_order=order,
        temporary_product=temp,
        adjustment_needed=bool(adjustment_notes),
        adjustment_notes=adjustment_notes,
    )


def _add_stock(order, adjustment_notes=None, **fields):
    product = Product.objects.create(**fields)
    ServiceOrderItem.objects.create(
        service_order=order, product=product, adjustment_notes=adjustment_notes
    )


@pytest.fixture
def legacy_order(db, client_person, attendant_user):
    phase, _ = ServiceOrderPhase.objects.get_or_create(name="EM_PRODUCAO")
    order = ServiceOrder.objects.create(
        renter=client_person,
        employee=attendant_user,
        attendant=attendant_user,
        order_date=date(2026, 3, 10),
        service_order_phase=phase,
        total_value=Decimal("500.00"),
        service_type="Aluguel",
    )
    _add_temp(
        order,
        adjustment_notes="APERTAR",
        product_type="paleto",
        size="48",
        sleeve_length="62",
        color="PRETO",
        brand="MARCA A",
        extras="EXTRA PALETO",
        description="IGNORADA",
    )
    _add_temp(order, product_type="camisa", description="DESC CAMISA", venda=True)
    _add_temp(
        order,
        product_type="calca",
        size="42",
        waist_size="80",
        leg_length="100",
        color="AZUL",
        brand="MARCA B",
        ajuste_cintura="SOLTAR 2CM",
    )
    _add_temp(order, product_type="calca")
    _add_temp(order, product_type="colete", color="CINZA", brand="MARCA C")
    _add_temp(
        order,
        product_type="gravata",
        color="VERMELHA",
        brand="MARCA D",
        description="SLIM",
        venda=True,
    )
    _add_temp(order, product_type="passante", size="2", extensor=True)
    _add_stock(
        order,
        adjustment_notes="BARRA",
        tipo="Paleto",
        id_produto="P000001",
        nome_produto="PALETO ESTOQUE",
        marca="MARCA E",
        cor="MARINHO",
        tamanho=Decimal("50.00"),
    )
    _add_stock(
        order,
        tipo="Calça",
        id_produto="C000001",
        nome_produto="CALCA ESTOQUE",
        marca="MARCA E",
        cor="MARINHO",
        tamanho=Decimal("44.00"),
    )
    _add_stock(
        order,
        tipo="Colete",
        id_produto="V000001",
        nome_produto="COLETE ESTOQUE",
        marca="MARCA E",
        cor="MARINHO",
        tamanho=Decimal("50.00"),
    )
    _add_stock(
        order,
        tipo="Sapato",
        id_produto="S000001",
        nome_produto="SAPATO ESTOQUE",
        marca="MARCA F",
        cor="PRETO",
    )
    return order


def _assert_golden(ordem_servico):
    # Stage 2 (feat(items)) acrescentou id e conjunto a cada item, de propósito:
    # o id varia por execução, então é conferido contra o banco e retirado.
    rows = ordem_servico["itens"] + ordem_servico["acessorios"]
    ids = [row["id"] for row in rows]
    assert len(set(ids)) == len(ids)
    assert set(ids) == set(
        ServiceOrderItem.objects.filter(id__in=ids).values_list("id", flat=True)
    )

    def without_id(entries):
        return [{k: v for k, v in e.items() if k != "id"} for e in entries]

    assert without_id(ordem_servico["itens"]) == [
        {"conjunto": 1, **golden} for golden in GOLDEN_ITENS
    ]
    assert without_id(ordem_servico["acessorios"]) == [
        {"conjunto": 1, **golden} for golden in GOLDEN_ACESSORIOS
    ]


class TestItemReadPaths:
    def test_detail(self, admin_client, legacy_order):
        resp = admin_client.get(f"/api/v1/service-orders/{legacy_order.id}/")
        assert resp.status_code == 200, resp.data
        _assert_golden(resp.data["ordem_servico"])

    def test_v1_phase_list(self, admin_client, legacy_order, capsys):
        resp = admin_client.get("/api/v1/service-orders/phase/EM_PRODUCAO/")
        assert resp.status_code == 200, resp.data
        assert [o["id"] for o in resp.data] == [legacy_order.id]
        _assert_golden(resp.data[0]["ordem_servico"])
        # O V1 imprimia uma linha de DEBUG por item a cada requisição.
        assert "DEBUG" not in capsys.readouterr().out

    def test_v2_phase_list(self, admin_client, legacy_order):
        resp = admin_client.get("/api/v1/service-orders/v2/phase/EM_PRODUCAO/")
        assert resp.status_code == 200, resp.data
        assert [o["id"] for o in resp.data["results"]] == [legacy_order.id]
        _assert_golden(resp.data["results"][0]["ordem_servico"])

    def test_client_history(self, admin_client, legacy_order, client_person):
        resp = admin_client.get(f"/api/v1/service-orders/renter/{client_person.id}/")
        assert resp.status_code == 200, resp.data
        assert [o["id"] for o in resp.data] == [legacy_order.id]
        _assert_golden(resp.data[0]["ordem_servico"])

    def test_item_without_any_product_is_skipped(self, admin_client, legacy_order):
        # temporary_product é SET_NULL: o item fica órfão e some do payload.
        TemporaryProduct.objects.filter(product_type="colete").delete()
        resp = admin_client.get(f"/api/v1/service-orders/{legacy_order.id}/")
        tipos = [i["tipo"] for i in resp.data["ordem_servico"]["itens"]]
        assert tipos == ["paleto", "camisa", "calca", "calca", "paleto", "calça", "colete"]


TEMP_FIELDS = (
    "product_type",
    "size",
    "sleeve_length",
    "leg_length",
    "waist_size",
    "color",
    "brand",
    "description",
    "extras",
    "extensor",
    "venda",
    "ajuste_cintura",
    "ajuste_comprimento",
)


def _stored_rows(order):
    rows = []
    for item in order.items.select_related("temporary_product").order_by("id"):
        row = {f: getattr(item.temporary_product, f) for f in TEMP_FIELDS}
        row["adjustment_needed"] = item.adjustment_needed
        row["adjustment_notes"] = item.adjustment_notes
        row["created_by"] = item.created_by_id
        row["temp_created_by"] = item.temporary_product.created_by_id
        rows.append(row)
    return rows


def _row(user, **overrides):
    row = dict.fromkeys(TEMP_FIELDS)
    row.update(
        extensor=False,
        venda=False,
        adjustment_needed=False,
        adjustment_notes=None,
        created_by=user.id,
        temp_created_by=user.id,
    )
    row.update(overrides)
    return row


WRITE_ITENS = [
    {
        "tipo": "paleto",
        "numero": " 48 ",
        "manga": "62",
        "cor": "PRETO",
        "marca": "MARCA A",
        "extras": "DOIS BOTOES",
        "ajuste": " APERTAR ",
        "venda": True,
        # campos de calça são ignorados fora de calça
        "cintura": "99",
    },
    {
        "tipo": "calca",
        "numero": "42",
        "cintura": "80",
        "perna": "100",
        "cor": "   ",
        "marca": "",
        "ajuste_cintura": "SOLTAR",
        "ajuste_comprimento": "BARRA",
        # "ajuste" de calça também vira adjustment_notes
        "ajuste": "GERAL",
    },
]
WRITE_ACESSORIOS = [
    {
        "tipo": "passante",
        "numero": "2",
        "cor": "PRATA",
        "marca": "MARCA D",
        "descricao": "COM EXTENSOR",
        "extensor": True,
        "venda": True,
    },
    {"tipo": "gravata"},
]


def _golden_written(user):
    return [
        _row(
            user,
            product_type="paleto",
            size="48",
            sleeve_length="62",
            color="PRETO",
            brand="MARCA A",
            description="DOIS BOTOES",
            venda=True,
            adjustment_needed=True,
            adjustment_notes="APERTAR",
        ),
        _row(
            user,
            product_type="calca",
            size="42",
            waist_size="80",
            leg_length="100",
            ajuste_cintura="SOLTAR",
            ajuste_comprimento="BARRA",
            adjustment_needed=True,
            adjustment_notes="GERAL",
        ),
        _row(
            user,
            product_type="passante",
            size="2",
            color="PRATA",
            brand="MARCA D",
            description="COM EXTENSOR",
            extensor=True,
            venda=True,
        ),
        _row(user, product_type="gravata"),
    ]


@pytest.fixture
def order_with_one_item(db, client_person, attendant_user):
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
    _add_temp(order, product_type="colete", color="ANTIGO")
    return order


def _put(client, order, ordem_servico, draft=False):
    suffix = "?draft=true" if draft else ""
    return client.put(
        f"/api/v1/service-orders/{order.id}/update/{suffix}",
        {"ordem_servico": ordem_servico},
        format="json",
    )


class TestStrictItemWrite:
    def test_replaces_items_with_golden_rows(
        self, admin_client, admin_user, order_with_one_item
    ):
        resp = _put(
            admin_client,
            order_with_one_item,
            {"itens": WRITE_ITENS, "acessorios": WRITE_ACESSORIOS},
        )
        assert resp.status_code == 200, resp.data
        assert _stored_rows(order_with_one_item) == _golden_written(admin_user.user)
        order_with_one_item.refresh_from_db()
        assert order_with_one_item.service_order_phase.name == "EM_PRODUCAO"

    def test_empty_list_clears_items(self, admin_client, order_with_one_item):
        resp = _put(admin_client, order_with_one_item, {"itens": []})
        assert resp.status_code == 200, resp.data
        assert order_with_one_item.items.count() == 0

    def test_only_acessorios_key_also_clears_old_items(
        self, admin_client, admin_user, order_with_one_item
    ):
        resp = _put(
            admin_client, order_with_one_item, {"acessorios": [{"tipo": "gravata"}]}
        )
        assert resp.status_code == 200, resp.data
        assert _stored_rows(order_with_one_item) == [
            _row(admin_user.user, product_type="gravata")
        ]

    def test_without_item_keys_keeps_items(self, admin_client, order_with_one_item):
        resp = _put(admin_client, order_with_one_item, {"ocasiao": "PADRINHO"})
        assert resp.status_code == 200, resp.data
        assert [
            i.temporary_product.color for i in order_with_one_item.items.all()
        ] == ["ANTIGO"]

    def test_item_without_tipo_is_rejected(self, admin_client, order_with_one_item):
        resp = _put(admin_client, order_with_one_item, {"itens": [{"cor": "X"}]})
        assert resp.status_code == 400
        assert order_with_one_item.items.count() == 1


class TestDraftItemWrite:
    def test_replaces_items_with_golden_rows(
        self, admin_client, admin_user, order_with_one_item
    ):
        resp = _put(
            admin_client,
            order_with_one_item,
            {"itens": WRITE_ITENS, "acessorios": WRITE_ACESSORIOS},
            draft=True,
        )
        assert resp.status_code == 200, resp.data
        assert _stored_rows(order_with_one_item) == _golden_written(admin_user.user)
        order_with_one_item.refresh_from_db()
        assert order_with_one_item.service_order_phase.name == "PENDENTE"

    def test_empty_lists_keep_items(self, admin_client, order_with_one_item):
        resp = _put(
            admin_client, order_with_one_item, {"itens": [], "acessorios": []}, draft=True
        )
        assert resp.status_code == 200, resp.data
        assert order_with_one_item.items.count() == 1

    def test_item_without_tipo_is_stored_with_blank_type(
        self, admin_client, admin_user, order_with_one_item
    ):
        resp = _put(
            admin_client, order_with_one_item, {"itens": [{"cor": "X"}]}, draft=True
        )
        assert resp.status_code == 200, resp.data
        assert _stored_rows(order_with_one_item) == [
            _row(admin_user.user, product_type="", color="X")
        ]

    def test_broken_entry_is_skipped_and_the_rest_saved(
        self, admin_client, admin_user, order_with_one_item
    ):
        resp = _put(
            admin_client,
            order_with_one_item,
            {"itens": ["lixo", {"tipo": "colete"}], "acessorios": [None, {"tipo": "cinto"}]},
            draft=True,
        )
        assert resp.status_code == 200, resp.data
        assert _stored_rows(order_with_one_item) == [
            _row(admin_user.user, product_type="colete"),
            _row(admin_user.user, product_type="cinto"),
        ]


def _order(client_person, employee, phase_name, **fields):
    phase, _ = ServiceOrderPhase.objects.get_or_create(name=phase_name)
    return ServiceOrder.objects.create(
        renter=client_person,
        employee=employee,
        attendant=employee,
        order_date=date(2026, 3, 10),
        service_order_phase=phase,
        total_value=Decimal("100.00"),
        service_type="Aluguel",
        **fields,
    )


class TestEventStatusCharacterization:
    @pytest.fixture
    def events(self, db, client_person, attendant_user):
        today = date.today()
        past = today - timedelta(days=5)
        made = {
            "sem_data": Event.objects.create(name="SEM DATA"),
            "hoje": Event.objects.create(name="HOJE", event_date=today),
            "passado_vazio": Event.objects.create(name="PASSADO VAZIO", event_date=past),
            "finalizado": Event.objects.create(name="FINALIZADO", event_date=past),
            "pendencias": Event.objects.create(name="PENDENCIAS", event_date=past),
            "so_recusada": Event.objects.create(name="SO RECUSADA", event_date=past),
        }
        _order(client_person, attendant_user, "FINALIZADO", event=made["finalizado"])
        _order(client_person, attendant_user, "FINALIZADO", event=made["pendencias"])
        # Já retirada: a recusa automática por evento passado não mexe nela.
        _order(
            client_person,
            attendant_user,
            "AGUARDANDO_DEVOLUCAO",
            event=made["pendencias"],
            data_retirado=past,
        )
        _order(client_person, attendant_user, "FINALIZADO", event=made["so_recusada"])
        _order(client_person, attendant_user, "RECUSADA", event=made["so_recusada"])
        return made

    # Regra nova: evento passado sem OS em andamento é FINALIZADO (CANCELADO saiu).
    GOLDEN = {
        "sem_data": "N/A",
        "hoje": "AGENDADO",
        "passado_vazio": "FINALIZADO",
        "finalizado": "FINALIZADO",
        "pendencias": "POSSUI PENDÊNCIAS",
        "so_recusada": "FINALIZADO",
    }

    def test_list_with_status(self, admin_client, events):
        # A listagem esconde finalizados por padrão.
        resp = admin_client.get("/api/v1/events/list-with-status/?include_finalized=true")
        assert resp.status_code == 200, resp.data
        by_id = {e["id"]: e["status"] for e in resp.data["events"]}
        assert {k: by_id[ev.id] for k, ev in events.items()} == self.GOLDEN

    def test_detail(self, admin_client, events):
        got = {}
        for key, ev in events.items():
            resp = admin_client.get(f"/api/v1/events/{ev.id}/detail/")
            assert resp.status_code == 200, resp.data
            got[key] = resp.data["status"]
        assert got == self.GOLDEN


class TestPhaseTabCharacterization:
    @pytest.fixture
    def orders(self, db, client_person, attendant_user):
        today = date.today()
        past = today - timedelta(days=3)
        future = today + timedelta(days=3)
        evento_passado = Event.objects.create(name="PASSADO", event_date=past)
        return {
            "devolucao_vencida": _order(
                client_person, attendant_user, "AGUARDANDO_DEVOLUCAO", devolucao_date=past
            ),
            # A devolução vem dias depois do evento: com devolução futura, o
            # evento passado não atrasa (antes atrasava).
            "evento_passado_no_prazo": _order(
                client_person,
                attendant_user,
                "AGUARDANDO_DEVOLUCAO",
                devolucao_date=future,
                event=evento_passado,
                data_retirado=past,
            ),
            # Sem devolucao_date, o evento é a única referência.
            "so_evento": _order(
                client_person,
                attendant_user,
                "AGUARDANDO_DEVOLUCAO",
                event=evento_passado,
                data_retirado=past,
            ),
            "em_dia": _order(
                client_person, attendant_user, "AGUARDANDO_DEVOLUCAO", devolucao_date=future
            ),
            "devolvida": _order(
                client_person,
                attendant_user,
                "AGUARDANDO_DEVOLUCAO",
                devolucao_date=past,
                data_devolvido=today,
            ),
            "virtual": _order(
                client_person,
                attendant_user,
                "AGUARDANDO_DEVOLUCAO",
                devolucao_date=past,
                is_virtual=True,
            ),
            "retirada_vencida": _order(
                client_person, attendant_user, "AGUARDANDO_RETIRADA", retirada_date=past
            ),
            "retirada_em_dia": _order(
                client_person,
                attendant_user,
                "AGUARDANDO_RETIRADA",
                retirada_date=future,
                esta_atrasada=True,
            ),
        }

    @pytest.fixture(autouse=True)
    def atrasado_phase(self, db):
        ServiceOrderPhase.objects.get_or_create(name="ATRASADO")

    def _ids(self, orders, *keys):
        return sorted(orders[k].id for k in keys)

    def test_atrasado_tab_is_the_same_in_v1_v2_and_counts(self, admin_client, orders):
        expected = self._ids(orders, "devolucao_vencida", "so_evento")

        v1 = admin_client.get("/api/v1/service-orders/phase/ATRASADO/")
        assert v1.status_code == 200, v1.data
        assert sorted(o["id"] for o in v1.data) == expected

        v2 = admin_client.get("/api/v1/service-orders/v2/phase/ATRASADO/")
        assert v2.status_code == 200, v2.data
        assert sorted(o["id"] for o in v2.data["results"]) == expected

        counts = admin_client.get("/api/v1/service-orders/phase-counts/")
        assert counts.data["ATRASADO"] == 2
        assert counts.data["AGUARDANDO_DEVOLUCAO"] == 5

    def test_atrasado_justificativa(self, admin_client, orders):
        expected = {
            orders["devolucao_vencida"].id: "Cliente ainda não devolveu",
            orders["so_evento"].id: "Cliente ainda não devolveu (evento passou)",
        }
        v1 = admin_client.get("/api/v1/service-orders/phase/ATRASADO/")
        assert {o["id"]: o["justificativa_atraso"] for o in v1.data} == expected
        v2 = admin_client.get("/api/v1/service-orders/v2/phase/ATRASADO/")
        assert {
            o["id"]: o["justificativa_atraso"] for o in v2.data["results"]
        } == expected

    @pytest.mark.parametrize(
        "url, unwrap",
        [
            ("/api/v1/service-orders/phase/AGUARDANDO_RETIRADA/", lambda d: d),
            ("/api/v1/service-orders/v2/phase/AGUARDANDO_RETIRADA/", lambda d: d["results"]),
        ],
    )
    def test_awaiting_pickup_syncs_the_stored_late_flag(
        self, admin_client, orders, url, unwrap
    ):
        resp = admin_client.get(url)
        assert resp.status_code == 200, resp.data
        assert {o["id"]: o["esta_atrasada"] for o in unwrap(resp.data)} == {
            orders["retirada_vencida"].id: True,
            orders["retirada_em_dia"].id: False,
        }
        orders["retirada_vencida"].refresh_from_db()
        orders["retirada_em_dia"].refresh_from_db()
        assert orders["retirada_vencida"].esta_atrasada is True
        assert orders["retirada_em_dia"].esta_atrasada is False


class TestHelperModules:
    def test_old_names_stay_importable_from_api_views(self):
        from service_control import api_views, order_items, payments, phases

        assert api_views._build_payment_entry is payments.build_payment_entry
        assert api_views._recompute_advance_payment is payments.recompute_advance_payment
        assert api_views._orders_for_phase_tab is phases.orders_for_phase_tab
        assert api_views.ORDER_TAB_PHASES is phases.ORDER_TAB_PHASES
        assert api_views.serialize_order_items is order_items.serialize_order_items

    def test_closed_phases_feed_dashboard_and_planilha(self):
        from service_control import api_views, phases

        assert phases.CLOSED_PHASES == (
            "EM_PRODUCAO",
            "AGUARDANDO_RETIRADA",
            "AGUARDANDO_DEVOLUCAO",
            "FINALIZADO",
        )
        # Venda cancelada conta como fechada na conversão e no total vendido.
        assert phases.SOLD_PHASES == phases.CLOSED_PHASES + ("CANCELADA",)
        assert api_views.ServiceOrderDashboardAPIView.FASES_FECHADAS == phases.SOLD_PHASES
        assert api_views.ServiceOrderPlanilhaAPIView.CONFIRMED_PHASES == set(
            phases.SOLD_PHASES
        )

    def test_strict_replace_rolls_back_when_an_entry_fails(
        self, admin_user, order_with_one_item
    ):
        from service_control.order_items import replace_order_items

        with pytest.raises(KeyError):
            replace_order_items(
                order_with_one_item,
                [{"tipo": "paleto"}, {"cor": "SEM TIPO"}],
                None,
                admin_user.user,
                strict=True,
            )
        assert [
            i.temporary_product.color for i in order_with_one_item.items.all()
        ] == ["ANTIGO"]

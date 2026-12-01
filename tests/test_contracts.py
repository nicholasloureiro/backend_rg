"""Modelos de contrato versionados (contracts/)."""
import importlib
from pathlib import Path

import pytest
from django.apps import apps as django_apps
from django.db import IntegrityError, transaction

import service_control
from service_control.models import ContractTemplate

URL = "/api/v1/contracts/"

CLAUSES = [{"titulo": "CLÁUSULA 1a – DO OBJETO", "texto": "Texto um."}]


def seed_module():
    # O número da migração muda quando o ramo é rebaseado; o nome não.
    migrations_dir = Path(service_control.__file__).parent / "migrations"
    (path,) = migrations_dir.glob("*_seed_contract_template_v1.py")
    return importlib.import_module(f"service_control.migrations.{path.stem}")


def make(version, is_current=False, **kw):
    data = {"version": version, "title": f"V{version}", "clauses": CLAUSES, "declarations": ["Li."]}
    data.update(kw)
    return ContractTemplate.objects.create(is_current=is_current, **data)


class TestSeedText:
    def test_structure(self):
        mod = seed_module()
        assert mod.SEED_TITLE == "CONTRATO DE LOCAÇÃO"
        assert len(mod.SEED_CLAUSES) == 7
        assert len(mod.SEED_DECLARATIONS) == 2
        assert [c["titulo"] for c in mod.SEED_CLAUSES] == [
            "CLÁUSULA 1a – DO OBJETO",
            "CLÁUSULA 2a – DA ENTREGA",
            "CLÁUSULA 3a – DO CANCELAMENTO E DESISTÊNCIA",
            "CLÁUSULA 4a – DAS OBRIGAÇÕES DO (A) LOCATÁRIO (A)",
            "CLÁUSULA 5a – DA LIMPEZA EXTRAORDINÁRIA",
            "CLÁUSULA 6a – DO ATRASO NA DEVOLUÇÃO",
            "CLÁUSULA 7a – DA RESPONSABILIDADE DA LOCADORA",
        ]

    def test_sentences_byte_for_byte(self):
        mod = seed_module()
        c = mod.SEED_CLAUSES
        assert c[0]["texto"] == (
            "O presente contrato tem por objeto a locação dos trajes e acessórios descritos no "
            "pedido/comprovante de locação acima, que passa a fazer parte integrante deste contrato."
        )
        clause3 = c[2]["texto"].split("\n")
        assert clause3 == [
            "Em caso de desistência da locação por parte do (a) LOCATÁRIO (A):",
            "I – Se comunicada com antecedência mínima de 30 (trinta) dias da data prevista para retirada, "
            "os valores pagos não serão devolvidos em dinheiro, ficando disponíveis como crédito para "
            "utilização no prazo de até 12 (doze) meses;",
            "II – Se comunicada com antecedência inferior a 30 (trinta) dias da data prevista para retirada, "
            "será retida multa correspondente a 50% (cinquenta por cento) do valor total da locação, ficando "
            "o saldo remanescente disponível como credito pelo prazo de até 12 (doze) meses;",
        ]
        clause4 = c[3]["texto"].split("\n")
        assert len(clause4) == 4
        assert clause4[0] == "O (A) LOCATÁRIO (A) compromete-se a:"
        assert clause4[1].startswith("a) Não lavar, passar, ajustar, tingir")
        assert clause4[2].startswith("b) Devolver os itens locados")
        assert clause4[3] == (
            "Parágrafo único: Em caso de perda, extravio ou dano irreparável aos itens locados, o (a) "
            "LOCATÁRIO (A) deverá indenizar a LOCADORA no valor correspondente a até 4 (quatro) vezes o "
            "valor da locação da peça danificada ou não devolvida, sem prejuízo de eventual apuração de "
            "perdas adicionais."
        )
        assert c[4]["texto"].endswith("será cobrada taxa adicional no valor de R$ 100,00 (cem reais) por peça afetada.")
        assert "20% (vinte por cento) do valor total da locação por dia de atraso" in c[5]["texto"]
        assert c[6]["texto"].endswith(
            "a LOCADORA concederá ao (à) LOCATÁRIO (A) crédito correspondente ao valor da locação da peça "
            "afetada, para utilização no prazo de até 12 (doze) meses."
        )
        # Só a cláusula 3 tem itens em parágrafos separados além da 4.
        assert all("\n" not in x["texto"] for i, x in enumerate(c) if i not in (2, 3))
        assert mod.SEED_DECLARATIONS == [
            "Declaro que li e concordo com todas as cláusulas deste contrato.",
            "Declaro, ter recebido todos os itens locados em perfeito estado de conservação, limpeza e uso, "
            "comprometendo-se a devolvê-los conforme as condições estabelecidas neste contrato.",
        ]

    @pytest.mark.django_db
    def test_forward_and_reverse(self):
        mod = seed_module()
        mod.seed_v1(django_apps, None)
        mod.seed_v1(django_apps, None)  # idempotente
        (tpl,) = ContractTemplate.objects.all()
        assert (tpl.version, tpl.is_current, tpl.title) == (1, True, "CONTRATO DE LOCAÇÃO")
        assert tpl.clauses == mod.SEED_CLAUSES
        assert tpl.declarations == mod.SEED_DECLARATIONS
        mod.unseed_v1(django_apps, None)
        assert not ContractTemplate.objects.exists()


@pytest.mark.django_db
class TestModel:
    def test_only_one_current(self):
        make(1, is_current=True)
        with pytest.raises(IntegrityError), transaction.atomic():
            make(2, is_current=True)

    def test_version_unique(self):
        make(1)
        with pytest.raises(IntegrityError), transaction.atomic():
            make(1)


@pytest.mark.django_db
class TestRead:
    def test_current_any_employee(self, attendant_client):
        make(1)
        cur = make(2, is_current=True)
        body = attendant_client.get(f"{URL}current/").json()
        assert body["id"] == cur.id
        assert body["version"] == 2
        assert body["clauses"] == CLAUSES
        assert body["declarations"] == ["Li."]
        assert body["is_current"] is True

    def test_current_missing(self, attendant_client):
        resp = attendant_client.get(f"{URL}current/")
        assert resp.status_code == 404
        assert resp.json()["error"] == "Nenhum modelo de contrato vigente."

    def test_detail_any_employee(self, attendant_client):
        old = make(1)
        make(2, is_current=True)
        body = attendant_client.get(f"{URL}{old.id}/").json()
        assert body["version"] == 1 and body["is_current"] is False
        assert attendant_client.get(f"{URL}999999/").status_code == 404

    def test_list_forbidden_for_attendant(self, attendant_client):
        assert attendant_client.get(URL).status_code == 403

    def test_list_admin(self, admin_client):
        make(1)
        make(2, is_current=True)
        body = admin_client.get(URL).json()
        assert [t["version"] for t in body] == [2, 1]

    def test_requires_auth(self, api_client):
        assert api_client.get(f"{URL}current/").status_code == 401


@pytest.mark.django_db
class TestCreate:
    payload = {
        "title": "CONTRATO DE LOCAÇÃO",
        "clauses": [{"titulo": "CLÁUSULA 1a", "texto": "Linha 1\nLinha 2"}],
        "declarations": ["Declaro que li."],
    }

    def test_admin_creates_next_current_version(self, admin_client, admin_user):
        v1 = make(1, is_current=True)
        resp = admin_client.post(URL, self.payload, format="json")
        assert resp.status_code == 201, resp.data
        body = resp.json()
        assert body["version"] == 2 and body["is_current"] is True
        assert body["clauses"] == self.payload["clauses"]
        assert body["created_by"] == {"id": admin_user.id, "name": "ADMIN TEST"}
        v1.refresh_from_db()
        assert v1.is_current is False
        assert v1.clauses == CLAUSES  # versões antigas ficam intactas
        assert ContractTemplate.objects.filter(is_current=True).count() == 1

    def test_first_version_when_empty(self, admin_client):
        resp = admin_client.post(URL, self.payload, format="json")
        assert resp.status_code == 201
        assert resp.json()["version"] == 1

    def test_attendant_forbidden(self, attendant_client):
        resp = attendant_client.post(URL, self.payload, format="json")
        assert resp.status_code == 403
        assert not ContractTemplate.objects.exists()

    @pytest.mark.parametrize(
        "change,field",
        [
            ({"title": "  "}, "title"),
            ({"clauses": []}, "clauses"),
            ({"clauses": "texto"}, "clauses"),
            ({"clauses": [{"titulo": "", "texto": "x"}]}, "clauses"),
            ({"clauses": [{"titulo": "x", "texto": "  "}]}, "clauses"),
            ({"clauses": [{"titulo": "x"}]}, "clauses"),
            ({"declarations": "x"}, "declarations"),
            ({"declarations": ["ok", ""]}, "declarations"),
        ],
    )
    def test_validation(self, admin_client, change, field):
        current = make(1, is_current=True)
        resp = admin_client.post(URL, {**self.payload, **change}, format="json")
        assert resp.status_code == 400
        assert resp.json()["error"] == "Dados inválidos."
        assert field in resp.json()["errors"]
        current.refresh_from_db()
        assert current.is_current is True
        assert ContractTemplate.objects.count() == 1

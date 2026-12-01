"""Dono de um CPF: o que um formulário pode e não pode mudar nele.

O CPF identifica a pessoa. Quem digita um CPF que já é de outra pessoa (cliente,
colega, administrador) está, na melhor hipótese, atendendo o mesmo cliente e, na
pior, errou um dígito. Em nenhum dos dois casos o que foi digitado pode trocar o
nome ou os contatos de quem já tem o cadastro: antes este código renomeava o dono
do CPF e punha o telefone digitado como o mais recente dele. Por isso:

- sem escolha explícita do atendente, o servidor recusa com 409 e diz de quem é;
- com a escolha explícita, a OS passa a ser dessa pessoa e o cadastro dela fica
  como está; o que foi digitado só preenche um tipo de dado que ela não tem
  (telefone, e-mail, endereço), nunca substitui.
"""

from rest_framework import status
from rest_framework.response import Response

from .models import Person, PersonsAdresses, PersonsContacts

CPF_TAKEN_CODE = "cpf_ja_cadastrado"
CLIENT_TYPE = "CLIENTE"


def cpf_taken_message(person) -> str:
    return f"CPF já cadastrado para {person.name}. Use o cadastro existente ou corrija o CPF."


def cpf_taken_body(person) -> dict:
    return {
        "error": cpf_taken_message(person),
        "code": CPF_TAKEN_CODE,
        "person": {"id": person.id, "name": person.name},
    }


def cpf_taken_response(person) -> Response:
    return Response(cpf_taken_body(person), status=status.HTTP_409_CONFLICT)


def cpf_taken_warning(person) -> dict:
    """Mesmo aviso no rascunho, que nunca falha por causa do CPF."""
    return {
        "code": CPF_TAKEN_CODE,
        "field": "cpf",
        "message": cpf_taken_message(person),
        "person": {"id": person.id, "name": person.name},
    }


def cpf_owner(cpf, exclude=None):
    """Pessoa que já tem este CPF (só CPF válido e normalizado), fora `exclude`."""
    if not cpf:
        return None
    owners = Person.objects.select_related("person_type").filter(cpf=cpf)
    if exclude is not None:
        owners = owners.exclude(id=exclude.id)
    return owners.first()


def _is_true(value) -> bool:
    if isinstance(value, bool):
        return value
    return isinstance(value, str) and value.strip().lower() in ("true", "1", "sim")


def chose_existing(person, flag=None, chosen_id=None) -> bool:
    """O atendente escolheu usar o cadastro existente desta pessoa?

    Vale `usar_cliente_existente: true` ou o id do cliente igual ao dela. Um id
    de outra pessoa não é escolha: é o formulário falando de outro cadastro.
    """
    if _is_true(flag):
        return True
    if chosen_id in (None, "") or isinstance(chosen_id, bool):
        return False
    return str(chosen_id).strip() == str(person.id)


def is_client(person) -> bool:
    """Só cadastro de cliente é editável pelas telas de cliente e de OS.

    Funcionário (atendente, administrador...) tem tela própria; uma OS que aponta
    para ele não pode mexer no nome nem nos contatos.
    """
    return bool(person) and person.person_type.type == CLIENT_TYPE


def _has_value(queryset, field) -> bool:
    return queryset.exclude(**{f"{field}__isnull": True}).exclude(**{field: ""}).exists()


def add_missing_contact(person, phone, email, user):
    """Dá à pessoa o telefone/e-mail digitado só se ela não tiver nenhum desse tipo.

    A tela mostra o contato mais recente; acrescentar um contato a quem já tem
    seria, na prática, trocar o telefone do dono do CPF.
    """
    if not is_client(person):
        return None
    phone = (phone or "").strip() or None
    email = (email or "").strip() or None
    contacts = PersonsContacts.objects.filter(person=person)
    if phone and _has_value(contacts, "phone"):
        phone = None
    if email and _has_value(contacts, "email"):
        email = None
    if not (phone or email):
        return None
    return PersonsContacts.objects.create(
        person=person, phone=phone, email=email, created_by=user
    )


def add_missing_address(person, user, city, **fields):
    """Dá à pessoa o endereço digitado só se ela não tiver endereço nenhum."""
    if not is_client(person) or city is None:
        return None
    if PersonsAdresses.objects.filter(person=person).exists():
        return None
    clean = {key: (value or "") for key, value in fields.items()}
    return PersonsAdresses.objects.create(person=person, city=city, created_by=user, **clean)

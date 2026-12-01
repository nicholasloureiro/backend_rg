"""Vincular uma OS ao cadastro existente escolhido pelo atendente.

A triagem pode abrir a OS com uma pessoa temporária (sem CPF). Quando o CPF
digitado depois é de um cliente já cadastrado e o atendente escolhe esse
cadastro, a OS passa a ser dele. O temporário era o mesmo cliente digitado às
pressas: o que ele tem só preenche um tipo de dado que o cadastro existente não
tem (nunca substitui, ver accounts.client_identity), e ele só é apagado quando
nada mais aponta para ele — apagar levaria junto participação em evento
(CASCADE) e soltaria vale-crédito e reclamação do cliente (SET_NULL).
"""

from django.db import transaction
from django.db.models import F

from accounts.client_identity import add_missing_address, add_missing_contact, is_client
from accounts.models import Person

from .models import ServiceOrder


def is_temporary(person) -> bool:
    """Cliente criado pela triagem sem CPF (criança tem identificador, não entra)."""
    return (
        person is not None
        and not person.cpf
        and not person.is_infant
        and person.user_id is None
        and is_client(person)
    )


# Mais recente primeiro; registro antigo sem data vai para o fim (no Postgres um
# DESC simples poria os NULL na frente).
NEWEST_FIRST = (F("date_created").desc(nulls_last=True), "-id")


def _latest(values):
    return next((value for value in values if value), None)


def _absorb(temp, owner, user):
    contacts = temp.contacts.order_by(*NEWEST_FIRST)
    add_missing_contact(
        owner,
        _latest(contact.phone for contact in contacts),
        _latest(contact.email for contact in contacts),
        user,
    )
    address = temp.personsadresses_set.order_by(*NEWEST_FIRST).first()
    if address:
        add_missing_address(
            owner,
            user,
            address.city,
            street=address.street,
            number=address.number,
            cep=address.cep,
            neighborhood=address.neighborhood,
            complemento=address.complemento,
        )


def _still_referenced(temp) -> bool:
    return (
        ServiceOrder.objects.filter(renter=temp).exists()
        or temp.vouchers.exists()
        or temp.complaints_as_client.exists()
        or temp.event_participations.exists()
    )


def link_order_to_existing(order, owner, user):
    """A OS passa a ser de `owner`; o cadastro dele não muda de nome nem de CPF."""
    previous = order.renter
    with transaction.atomic():
        order.renter = owner
        order.save(update_fields=["renter"])
        if previous is None or previous.id == owner.id or not is_temporary(previous):
            return
        # Trava o temporário: duas OS da mesma triagem salvas juntas não podem
        # as duas concluir que ele está livre e apagá-lo duas vezes.
        temp = Person.objects.select_for_update().filter(id=previous.id).first()
        if temp is None:
            return
        _absorb(temp, owner, user)
        if not _still_referenced(temp):
            temp.delete()

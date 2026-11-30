"""OS RECUSADA com dinheiro recebido (somente leitura).

Antes da fase CANCELADA, a venda desfeita com pagamento era registrada como
RECUSADA. Este relatório lista essas OS para a loja decidir, caso a caso, se
viram cancelamento (crédito/estorno) — o comando não muda nada.
"""

from decimal import InvalidOperation

from django.core.management.base import BaseCommand

from service_control.models import ServiceOrder
from service_control.payments import net_paid


class Command(BaseCommand):
    help = (
        "Lista (somente leitura) as OS RECUSADA com valor pago líquido maior que zero, "
        "em CSV separado por ponto e vírgula."
    )

    def handle(self, *args, **options):
        orders = (
            ServiceOrder.objects.filter(is_virtual=False, service_order_phase__name="RECUSADA")
            .select_related("renter", "justification_reason")
            .order_by("data_recusa", "id")
        )
        self.stdout.write("id;cliente;data_pedido;data_recusa;total;pago_liquido;motivo")
        found = 0
        unreadable = []
        for order in orders.iterator(chunk_size=500):
            try:
                paid = net_paid(order)
            except (InvalidOperation, TypeError, ValueError):
                unreadable.append(order.id)
                continue
            if paid <= 0:
                continue
            found += 1
            client = order.renter.name if order.renter else (order.client_name or "")
            reason = order.justification_reason.name if order.justification_reason else ""
            self.stdout.write(
                ";".join(
                    [
                        str(order.id),
                        client.replace(";", ","),
                        str(order.order_date or ""),
                        str(order.data_recusa or ""),
                        f"{order.total_value or 0:.2f}",
                        f"{paid:.2f}",
                        reason.replace(";", ","),
                    ]
                )
            )
        self.stdout.write(f"\n{found} OS RECUSADA com pagamento.")
        if unreadable:
            self.stdout.write(
                "Livro ilegível (conferir à mão): " + ", ".join(str(i) for i in unreadable)
            )

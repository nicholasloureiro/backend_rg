"""OS RECUSADA com dinheiro recebido (somente leitura).

Antes da fase CANCELADA, a venda desfeita com pagamento era registrada como
RECUSADA. Este relatório lista essas OS para a loja decidir, caso a caso, se
viram cancelamento (crédito/estorno) — o comando não muda nada.
"""

from decimal import InvalidOperation
from types import SimpleNamespace

from django.core.management.base import BaseCommand

from service_control.models import ServiceOrder
from service_control.payments import net_paid


class Command(BaseCommand):
    help = (
        "Lista (somente leitura) as OS RECUSADA com valor pago líquido maior que zero, "
        "em CSV separado por ponto e vírgula."
    )

    def handle(self, *args, **options):
        # Roda antes do deploy, no banco ainda sem as migrações novas: values()
        # lista só colunas que já existiam (carregar o modelo inteiro pediria
        # data_cancelamento, kind etc. e quebraria com "column does not exist").
        orders = (
            ServiceOrder.objects.filter(is_virtual=False, service_order_phase__name="RECUSADA")
            .order_by("data_recusa", "id")
            .values(
                "id",
                "renter__name",
                "client_name",
                "order_date",
                "data_recusa",
                "total_value",
                "advance_payment",
                "payment_details",
                "justification_reason__name",
            )
        )
        self.stdout.write("id;cliente;data_pedido;data_recusa;total;pago_liquido;motivo")
        found = 0
        unreadable = []
        for row in orders.iterator(chunk_size=500):
            order = SimpleNamespace(**row)
            try:
                paid = net_paid(order)
            except (InvalidOperation, TypeError, ValueError):
                unreadable.append(order.id)
                continue
            if paid <= 0:
                continue
            found += 1
            client = order.renter__name or order.client_name or ""
            reason = order.justification_reason__name or ""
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

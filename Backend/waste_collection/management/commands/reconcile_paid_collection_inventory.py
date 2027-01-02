from django.core.management.base import BaseCommand

from waste_collection.models import SellerPayment
from waste_collection.services import reconcile_paid_collection_inventory


class Command(BaseCommand):
    help = "Create missing inventory batches for valid, confirmed paid collections."

    def handle(self, *args, **options):
        payment_ids = list(
            SellerPayment.objects.filter(payment_status="PAID")
            .filter(seller_confirmed_at__isnull=False)
            .values_list("pk", flat=True)
        )
        # Admin-verified paid payments may not have a seller confirmation time.
        payment_ids.extend(
            SellerPayment.objects.filter(
                payment_status="PAID",
                seller_confirmed_at__isnull=True,
                verified_at__isnull=False,
            ).values_list("pk", flat=True)
        )
        created = rejected = already_present = 0
        for payment_id in payment_ids:
            had_inventory = SellerPayment.objects.filter(
                pk=payment_id, collection__inventory_batch__isnull=False
            ).exists()
            if reconcile_paid_collection_inventory(payment_id):
                if had_inventory:
                    already_present += 1
                else:
                    created += 1
            else:
                rejected += 1

        self.stdout.write(
            self.style.SUCCESS(
                f"Reconciliation complete: {created} inventory batches created, "
                f"{already_present} already present, {rejected} ineligible paid "
                "payments skipped."
            )
        )

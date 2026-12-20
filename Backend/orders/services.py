from decimal import Decimal, DecimalException, InvalidOperation

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Sum

from inventory.models import Inventory
from materials.models import MaterialRate

from .models import BuyerOrder


def eligible_inventory_queryset():
    return (
        Inventory.objects.filter(
            available_quantity__gt=0,
            rate__status="ACTIVE",
            rate__material__status="ACTIVE",
            collection__warehouse_verification_status="VERIFIED",
            collection__collection_status="COMPLETED",
            collection__seller_offer_status="ACCEPTED",
        )
        .select_related("rate", "rate__material", "collection")
    )


def eligible_stock_by_rate():
    return dict(
        eligible_inventory_queryset()
        .values("rate_id")
        .annotate(available=Sum("available_quantity"))
        .values_list("rate_id", "available")
    )


def eligible_catalogue():
    stock_by_rate = eligible_stock_by_rate()
    if not stock_by_rate:
        return []

    rates = (
        MaterialRate.objects.filter(
            rate_id__in=stock_by_rate,
            status="ACTIVE",
            material__status="ACTIVE",
        )
        .select_related("material")
        .order_by("material__material_name", "quality_grade")
    )
    return [
        {
            "rate": rate,
            "available_quantity": stock_by_rate[rate.rate_id],
        }
        for rate in rates
    ]


def validate_requested_quantity(value):
    if value is None or isinstance(value, bool):
        raise ValidationError("Requested quantity must be a valid number.")
    if isinstance(value, str) and not value.strip():
        raise ValidationError("Requested quantity must be a valid number.")

    try:
        quantity = value if isinstance(value, Decimal) else Decimal(str(value).strip())
    except (DecimalException, InvalidOperation, ValueError, TypeError, AttributeError):
        raise ValidationError("Requested quantity must be a valid number.")

    if not quantity.is_finite():
        raise ValidationError("Requested quantity must be a finite number.")
    if quantity <= 0:
        raise ValidationError("Requested quantity must be greater than zero.")

    try:
        normalized = quantity.quantize(Decimal("0.001"))
    except (DecimalException, InvalidOperation):
        raise ValidationError("Requested quantity must use at most three decimal places.")

    if quantity != normalized:
        raise ValidationError("Requested quantity must use at most three decimal places.")
    if normalized.adjusted() + 1 > 9:
        raise ValidationError("Requested quantity is too large.")
    return normalized


def create_pending_order(*, user, organization, rate, requested_quantity, delivery_address, instructions=""):
    try:
        requested_quantity = validate_requested_quantity(requested_quantity)
    except ValidationError as error:
        return None, "; ".join(error.messages)

    if not isinstance(delivery_address, str) or not delivery_address.strip():
        return None, "Delivery address cannot be empty."
    delivery_address = delivery_address.strip()

    with transaction.atomic():
        locked_inventory = (
            eligible_inventory_queryset()
            .filter(rate_id=rate.rate_id)
            .order_by("inventory_id")
            .select_for_update()
        )
        locked_inventory = list(locked_inventory)
        available = sum(
            (row.available_quantity for row in locked_inventory),
            Decimal("0"),
        )
        if available <= 0:
            return None, "There is no eligible inventory available for this material and grade."

        pending_quantity = (
            BuyerOrder.objects
            .filter(rate_id=rate.rate_id, order_status="PENDING")
            .aggregate(total=Sum("requested_quantity"))["total"]
            or Decimal("0")
        )
        remaining = available - pending_quantity
        if remaining < 0:
            remaining = Decimal("0")
        if requested_quantity > remaining:
            return None, (
                f"Requested quantity exceeds remaining orderable stock "
                f"({remaining} kg)."
            )

        order = BuyerOrder.objects.create(
            organization=organization,
            requested_by=user,
            rate=rate,
            requested_quantity=requested_quantity,
            delivery_address=delivery_address,
            instructions=instructions.strip(),
            order_status="PENDING",
        )
    return order, None

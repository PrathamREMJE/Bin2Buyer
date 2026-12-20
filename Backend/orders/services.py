from dataclasses import dataclass
from decimal import (
    Decimal,
    DecimalException,
    InvalidOperation,
    ROUND_HALF_UP,
    localcontext,
)

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Sum
from django.contrib.auth import get_user_model
from django.utils import timezone

from inventory.models import Inventory
from materials.models import MaterialRate

from .models import BuyerOrder, BuyerOrderInventoryAllocation


ORDER_APPROVED = "ORDER_APPROVED"
ORDER_REJECTED = "ORDER_REJECTED"
ORDER_CANCELLED = "ORDER_CANCELLED"
ORDER_STALE = "ORDER_STALE"
ORDER_UNAUTHORIZED = "ORDER_UNAUTHORIZED"
ORDER_NOT_FOUND = "ORDER_NOT_FOUND"
ORDER_INVALID = "ORDER_INVALID"
ORDER_INELIGIBLE = "ORDER_INELIGIBLE"
ORDER_INSUFFICIENT_STOCK = "ORDER_INSUFFICIENT_STOCK"
ORDER_TOTAL_TOO_LARGE = "ORDER_TOTAL_TOO_LARGE"


@dataclass(frozen=True)
class BuyerOrderDecisionResult:
    outcome: str
    order_id: int | None = None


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
                instructions=(instructions or "").strip() if isinstance(instructions, str) else "",
            order_status="PENDING",
        )
    return order, None


def _authorized_platform_admin(admin_id):
        User = get_user_model()
        admin_user = User.objects.filter(pk=admin_id).first()
        if (
            not admin_user
            or admin_user.role != "ADMIN"
            or admin_user.status != "ACTIVE"
            or not admin_user.is_staff
            or not admin_user.has_perm("orders.review_buyer_order")
        ):
            return None
        return admin_user


def eligible_inventory_for_rate(rate_id):
        return (
            eligible_inventory_queryset()
            .filter(rate_id=rate_id)
            .order_by("inventory_id")
            .select_for_update()
        )


def get_buyer_order_review_snapshot(order):
        inventory = eligible_inventory_queryset().filter(rate_id=order.rate_id)
        total_eligible = inventory.aggregate(total=Sum("available_quantity"))["total"] or Decimal("0")
        pending_holds = (
            BuyerOrder.objects
            .filter(rate_id=order.rate_id, order_status="PENDING")
            .exclude(pk=order.pk)
            .aggregate(total=Sum("requested_quantity"))["total"]
            or Decimal("0")
        )
        remaining = total_eligible - pending_holds
        if remaining < 0:
            remaining = Decimal("0")
        return {
            "total_eligible": total_eligible,
            "pending_holds": pending_holds,
            "remaining": remaining,
        }


@transaction.atomic
def approve_buyer_order(order_id, admin_id, approved_quantity):
        try:
            order = BuyerOrder.objects.filter(pk=order_id).select_related("rate").first()
            if order is None:
                return BuyerOrderDecisionResult(ORDER_NOT_FOUND)
        except (ValueError, TypeError):
            return BuyerOrderDecisionResult(ORDER_NOT_FOUND)

        admin_user = _authorized_platform_admin(admin_id)
        if admin_user is None:
            return BuyerOrderDecisionResult(ORDER_UNAUTHORIZED, order.pk)

        locked_inventory = list(
            eligible_inventory_for_rate(order.rate_id)
        )
        try:
            locked_order = (
                BuyerOrder.objects
                .select_for_update()
                .select_related("rate", "rate__material", "organization", "requested_by")
                .get(pk=order.pk)
            )
        except (BuyerOrder.DoesNotExist, ValueError, TypeError):
            return BuyerOrderDecisionResult(ORDER_NOT_FOUND)

        if locked_order.order_status != "PENDING":
            return BuyerOrderDecisionResult(ORDER_STALE, locked_order.pk)
        if locked_order.rate_id != order.rate_id:
            return BuyerOrderDecisionResult(ORDER_STALE, locked_order.pk)

        rate = locked_order.rate
        if rate.status != "ACTIVE" or rate.material.status != "ACTIVE":
            return BuyerOrderDecisionResult(ORDER_INELIGIBLE, locked_order.pk)
        if rate.selling_rate is None or not rate.selling_rate.is_finite() or rate.selling_rate <= 0:
            return BuyerOrderDecisionResult(ORDER_INELIGIBLE, locked_order.pk)

        try:
            approved_quantity = validate_requested_quantity(approved_quantity)
        except ValidationError as error:
            return BuyerOrderDecisionResult(ORDER_INVALID, locked_order.pk)
        if approved_quantity > locked_order.requested_quantity:
            return BuyerOrderDecisionResult(ORDER_INVALID, locked_order.pk)

        total_eligible = sum(
            (row.available_quantity for row in locked_inventory),
            Decimal("0"),
        )
        if total_eligible <= 0:
            return BuyerOrderDecisionResult(ORDER_INSUFFICIENT_STOCK, locked_order.pk)

        pending_holds = (
            BuyerOrder.objects
            .filter(rate_id=locked_order.rate_id, order_status="PENDING")
            .exclude(pk=locked_order.pk)
            .aggregate(total=Sum("requested_quantity"))["total"]
            or Decimal("0")
        )
        remaining = total_eligible - pending_holds
        if remaining < 0:
            remaining = Decimal("0")
        if approved_quantity > remaining:
            return BuyerOrderDecisionResult(ORDER_INSUFFICIENT_STOCK, locked_order.pk)

        try:
            with localcontext() as context:
                context.prec = 50
                total_amount = (approved_quantity * rate.selling_rate).quantize(
                    Decimal("0.01"),
                    rounding=ROUND_HALF_UP,
                )
        except (DecimalException, InvalidOperation, ValueError, TypeError):
            return BuyerOrderDecisionResult(ORDER_TOTAL_TOO_LARGE, locked_order.pk)
        if not total_amount.is_finite():
            return BuyerOrderDecisionResult(ORDER_TOTAL_TOO_LARGE, locked_order.pk)
        maximum_total = Decimal("9999999999.99")
        if total_amount > maximum_total:
            return BuyerOrderDecisionResult(ORDER_TOTAL_TOO_LARGE, locked_order.pk)

        quantity_to_allocate = approved_quantity
        allocations = []
        for inventory in locked_inventory:
            if quantity_to_allocate <= 0:
                break
            allocated = min(inventory.available_quantity, quantity_to_allocate)
            if allocated <= 0:
                continue
            inventory.available_quantity -= allocated
            inventory.save(update_fields=("available_quantity", "last_updated"))
            allocations.append(
                BuyerOrderInventoryAllocation(
                    order=locked_order,
                    inventory=inventory,
                    allocated_quantity=allocated,
                    status="ALLOCATED",
                    created_by=admin_user,
                )
            )
            try:
                allocations[-1].clean()
            except ValidationError:
                raise IntegrityError("Allocation inventory rate does not match buyer order rate.")
            quantity_to_allocate -= allocated

        if quantity_to_allocate != 0:
            raise IntegrityError("Could not allocate the complete approved quantity.")

        try:
            BuyerOrderInventoryAllocation.objects.bulk_create(allocations)
        except IntegrityError:
            raise

        locked_order.approved_quantity = approved_quantity
        locked_order.selling_rate = rate.selling_rate
        locked_order.total_amount = total_amount
        locked_order.order_status = "APPROVED"
        locked_order.reviewed_by = admin_user
        locked_order.reviewed_at = timezone.now()
        locked_order.rejection_reason = ""
        locked_order.save(update_fields=(
            "approved_quantity",
            "selling_rate",
            "total_amount",
            "order_status",
            "reviewed_by",
            "reviewed_at",
            "rejection_reason",
        ))
        return BuyerOrderDecisionResult(ORDER_APPROVED, locked_order.pk)


@transaction.atomic
def reject_buyer_order(order_id, admin_id, rejection_reason):
        if not isinstance(rejection_reason, str):
            return BuyerOrderDecisionResult(ORDER_INVALID)
        rejection_reason = rejection_reason.strip()
        if not rejection_reason:
            return BuyerOrderDecisionResult(ORDER_INVALID)

        try:
            order = BuyerOrder.objects.filter(pk=order_id).select_related("rate").first()
            if order is None:
                return BuyerOrderDecisionResult(ORDER_NOT_FOUND)
        except (ValueError, TypeError):
            return BuyerOrderDecisionResult(ORDER_NOT_FOUND)

        admin_user = _authorized_platform_admin(admin_id)
        if admin_user is None:
            return BuyerOrderDecisionResult(ORDER_UNAUTHORIZED, order.pk)

        list(eligible_inventory_for_rate(order.rate_id))
        try:
            locked_order = BuyerOrder.objects.select_for_update().get(pk=order.pk)
        except (BuyerOrder.DoesNotExist, ValueError, TypeError):
            return BuyerOrderDecisionResult(ORDER_NOT_FOUND)
        if locked_order.rate_id != order.rate_id:
            return BuyerOrderDecisionResult(ORDER_STALE, locked_order.pk)
        if locked_order.order_status != "PENDING":
            return BuyerOrderDecisionResult(ORDER_STALE, locked_order.pk)

        locked_order.order_status = "REJECTED"
        locked_order.rejection_reason = rejection_reason
        locked_order.reviewed_by = admin_user
        locked_order.reviewed_at = timezone.now()
        locked_order.save(update_fields=(
            "order_status",
            "rejection_reason",
            "reviewed_by",
            "reviewed_at",
        ))
        return BuyerOrderDecisionResult(ORDER_REJECTED, locked_order.pk)


@transaction.atomic
def cancel_buyer_order(order_id, admin_id, cancellation_reason):
        if not isinstance(cancellation_reason, str):
            return BuyerOrderDecisionResult(ORDER_INVALID)
        cancellation_reason = cancellation_reason.strip()
        if not cancellation_reason:
            return BuyerOrderDecisionResult(ORDER_INVALID)

        try:
            order = BuyerOrder.objects.filter(pk=order_id).select_related("rate").first()
            if order is None:
                return BuyerOrderDecisionResult(ORDER_NOT_FOUND)
        except (ValueError, TypeError):
            return BuyerOrderDecisionResult(ORDER_NOT_FOUND)

        admin_user = _authorized_platform_admin(admin_id)
        if admin_user is None:
            return BuyerOrderDecisionResult(ORDER_UNAUTHORIZED, order.pk)

        locked_inventory = list(
            Inventory.objects
            .filter(rate_id=order.rate_id)
            .order_by("inventory_id")
            .select_for_update()
        )
        try:
            locked_order = BuyerOrder.objects.select_for_update().get(pk=order.pk)
        except (BuyerOrder.DoesNotExist, ValueError, TypeError):
            return BuyerOrderDecisionResult(ORDER_NOT_FOUND)
        if locked_order.rate_id != order.rate_id:
            return BuyerOrderDecisionResult(ORDER_STALE, locked_order.pk)

        if locked_order.order_status == "PENDING":
            locked_order.order_status = "CANCELLED"
            locked_order.cancelled_by = admin_user
            locked_order.cancelled_at = timezone.now()
            locked_order.cancellation_reason = cancellation_reason
            locked_order.save(update_fields=(
                "order_status",
                "cancelled_by",
                "cancelled_at",
                "cancellation_reason",
            ))
            return BuyerOrderDecisionResult(ORDER_CANCELLED, locked_order.pk)

        if locked_order.order_status != "APPROVED":
            return BuyerOrderDecisionResult(ORDER_STALE, locked_order.pk)

        allocations = list(
            BuyerOrderInventoryAllocation.objects
            .select_for_update()
            .filter(order=locked_order, status="ALLOCATED")
            .select_related("inventory")
            .order_by("inventory_id", "allocation_id")
        )
        if not allocations:
            return BuyerOrderDecisionResult(ORDER_STALE, locked_order.pk)

        inventory_by_id = {inventory.pk: inventory for inventory in locked_inventory}
        now = timezone.now()
        for allocation in allocations:
            inventory = inventory_by_id.get(allocation.inventory_id)
            if inventory is None:
                inventory = (
                    Inventory.objects
                    .select_for_update()
                    .get(pk=allocation.inventory_id)
                )
            inventory.available_quantity += allocation.allocated_quantity
            inventory.save(update_fields=("available_quantity", "last_updated"))
            allocation.status = "RELEASED"
            allocation.released_at = now
            allocation.release_reason = cancellation_reason
            allocation.save(update_fields=("status", "released_at", "release_reason"))

        locked_order.order_status = "CANCELLED"
        locked_order.cancelled_by = admin_user
        locked_order.cancelled_at = now
        locked_order.cancellation_reason = cancellation_reason
        locked_order.save(update_fields=(
            "order_status",
            "cancelled_by",
            "cancelled_at",
            "cancellation_reason",
        ))
        return BuyerOrderDecisionResult(ORDER_CANCELLED, locked_order.pk)

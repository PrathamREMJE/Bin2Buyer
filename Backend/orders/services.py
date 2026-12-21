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
from django.utils.timezone import localdate

from inventory.models import Inventory
from materials.models import MaterialRate

from .models import BuyerOrder, BuyerOrderInventoryAllocation, Delivery, DeliveryEvent, BuyerPayment
from interactions.services import (
    notify_admins_after_commit,
    notify_buyer_organization_after_commit,
    notify_driver_after_commit,
)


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
DELIVERY_OK = "DELIVERY_OK"
DELIVERY_INVALID = "DELIVERY_INVALID"
DELIVERY_STALE = "DELIVERY_STALE"
DELIVERY_UNAUTHORIZED = "DELIVERY_UNAUTHORIZED"
DELIVERY_NOT_FOUND = "DELIVERY_NOT_FOUND"
BUYER_PAYMENT_RECORDED = "BUYER_PAYMENT_RECORDED"
BUYER_PAYMENT_DUPLICATE = "BUYER_PAYMENT_DUPLICATE"
BUYER_PAYMENT_INVALID = "BUYER_PAYMENT_INVALID"
BUYER_PAYMENT_STALE = "BUYER_PAYMENT_STALE"
BUYER_PAYMENT_UNAUTHORIZED = "BUYER_PAYMENT_UNAUTHORIZED"
BUYER_PAYMENT_NOT_FOUND = "BUYER_PAYMENT_NOT_FOUND"
BUYER_PAYMENT_VERIFIED_PAID = "BUYER_PAYMENT_VERIFIED_PAID"
BUYER_PAYMENT_VERIFIED_FAILED = "BUYER_PAYMENT_VERIFIED_FAILED"
DELIVERY_RETURNED_CANCELLED = "DELIVERY_RETURNED_CANCELLED"


@dataclass(frozen=True)
class BuyerOrderDecisionResult:
    outcome: str
    order_id: int | None = None


@dataclass(frozen=True)
class BuyerPaymentResult:
    outcome: str
    payment_id: int | None = None


@dataclass(frozen=True)
class BuyerPaymentVerificationResult:
    outcome: str
    payment_id: int | None = None


@transaction.atomic
def submit_buyer_payment(order_id, buyer_id, payment_method, transaction_reference="", payment_proof=None):
    """Record one buyer payment attempt using the approved order total snapshot."""
    User = get_user_model()
    buyer = User.objects.filter(
        pk=buyer_id,
        status="ACTIVE",
        role__in=("BUYER_ADMIN", "BUYER_MANAGER"),
    ).first()
    if buyer is None:
        return BuyerPaymentResult(BUYER_PAYMENT_UNAUTHORIZED)
    if payment_method not in dict(BuyerPayment.METHOD_CHOICES):
        return BuyerPaymentResult(BUYER_PAYMENT_INVALID)
    reference = transaction_reference.strip() if isinstance(transaction_reference, str) else ""
    if payment_method == "UPI" and not reference:
        return BuyerPaymentResult(BUYER_PAYMENT_INVALID)
    try:
        order = BuyerOrder.objects.select_for_update().get(pk=order_id)
    except (BuyerOrder.DoesNotExist, ValueError, TypeError):
        return BuyerPaymentResult(BUYER_PAYMENT_NOT_FOUND)
    if buyer.organization_id != order.organization_id:
        return BuyerPaymentResult(BUYER_PAYMENT_UNAUTHORIZED)
    if order.order_status != "DELIVERED":
        return BuyerPaymentResult(BUYER_PAYMENT_STALE)
    amount = order.total_amount
    if amount is None or not amount.is_finite() or amount <= 0:
        return BuyerPaymentResult(BUYER_PAYMENT_INVALID)
    existing = BuyerPayment.objects.filter(order=order, payment_status__in=("PENDING", "PAID")).first()
    if existing:
        return BuyerPaymentResult(BUYER_PAYMENT_DUPLICATE, existing.pk)
    try:
        with transaction.atomic():
            payment = BuyerPayment.objects.create(
                order=order,
                organization=order.organization,
                paid_by=buyer,
                amount=amount,
                payment_method=payment_method,
                transaction_reference=reference,
                payment_status="PENDING",
                payment_proof=payment_proof,
            )
    except IntegrityError:
        existing = BuyerPayment.objects.filter(order=order, payment_status__in=("PENDING", "PAID")).first()
        return BuyerPaymentResult(BUYER_PAYMENT_DUPLICATE if existing else BUYER_PAYMENT_STALE,
                                  existing.pk if existing else None)
    notify_admins_after_commit(
        "orders.verify_buyer_payment",
        f"Payment #{payment.pk} was submitted for order #{order.pk}.",
        "PAYMENT",
    )
    return BuyerPaymentResult(BUYER_PAYMENT_RECORDED, payment.pk)


@transaction.atomic
def verify_buyer_payment(payment_id, admin_id, outcome):
    if outcome not in ("PAID", "FAILED"):
        return BuyerPaymentVerificationResult(BUYER_PAYMENT_INVALID)
    User = get_user_model()
    admin_user = User.objects.filter(
        pk=admin_id,
        role="ADMIN",
        status="ACTIVE",
        is_staff=True,
    ).first()
    if admin_user is None or not admin_user.has_perm("orders.verify_buyer_payment"):
        return BuyerPaymentVerificationResult(BUYER_PAYMENT_UNAUTHORIZED)
    try:
        payment = BuyerPayment.objects.select_for_update().get(pk=payment_id)
    except (BuyerPayment.DoesNotExist, ValueError, TypeError):
        return BuyerPaymentVerificationResult(BUYER_PAYMENT_NOT_FOUND)
    if payment.payment_status != "PENDING":
        return BuyerPaymentVerificationResult(BUYER_PAYMENT_STALE, payment.pk)
    now = timezone.now()
    payment.payment_status = outcome
    payment.payment_date = now if outcome == "PAID" else None
    payment.verified_by = admin_user
    payment.verified_at = now
    payment.save(update_fields=("payment_status", "payment_date", "verified_by", "verified_at"))
    notify_buyer_organization_after_commit(
        payment.organization_id,
        f"Payment #{payment.pk} for order #{payment.order_id} was marked {outcome.lower()}.",
        "PAYMENT",
    )
    return BuyerPaymentVerificationResult(
        BUYER_PAYMENT_VERIFIED_PAID if outcome == "PAID" else BUYER_PAYMENT_VERIFIED_FAILED,
        payment.pk,
    )


def _delivery_result(outcome, order=None):
    return BuyerOrderDecisionResult(outcome, order.pk if order else None)


def _active_driver(user_id):
    User = get_user_model()
    return User.objects.filter(pk=user_id, role="DRIVER", status="ACTIVE").first()


def _authorized_delivery_admin(admin_id):
    User = get_user_model()
    admin_user = User.objects.filter(
        pk=admin_id,
        role="ADMIN",
        status="ACTIVE",
        is_staff=True,
    ).first()
    if admin_user is None or not admin_user.has_perm("orders.assign_buyer_order_driver"):
        return None
    return admin_user


@transaction.atomic
def assign_order_driver(order_id, admin_id, driver_id):
    admin = _authorized_delivery_admin(admin_id)
    if admin is None:
        return _delivery_result(DELIVERY_UNAUTHORIZED)
    try:
        order = BuyerOrder.objects.select_for_update().get(pk=order_id)
    except (BuyerOrder.DoesNotExist, ValueError, TypeError):
        return _delivery_result(DELIVERY_NOT_FOUND)
    driver = _active_driver(driver_id)
    if driver is None:
        return _delivery_result(DELIVERY_INVALID, order)
    if order.order_status != "APPROVED":
        return _delivery_result(DELIVERY_STALE, order)
    allocations = list(BuyerOrderInventoryAllocation.objects.select_for_update()
                       .filter(order=order).order_by("allocation_id"))
    if (not allocations or any(a.status != "ALLOCATED" for a in allocations)
            or sum((a.allocated_quantity for a in allocations), Decimal("0")) != order.approved_quantity):
        return _delivery_result(DELIVERY_INVALID, order)
    delivery = Delivery.objects.select_for_update().filter(order=order).first()
    if delivery and delivery.delivery_status != "REJECTED":
        return _delivery_result(DELIVERY_STALE, order)
    if delivery:
        delivery.driver = driver
        delivery.delivery_status = "PENDING"
        delivery.buyer_confirmation = "PENDING"
        delivery.delivered_quantity = None
        delivery.delivery_photo = None
        delivery.delivery_date = None
        delivery.save(update_fields=("driver", "delivery_status", "buyer_confirmation",
                                     "delivered_quantity", "delivery_photo", "delivery_date"))
    else:
        delivery = Delivery.objects.create(order=order, driver=driver)
    order.assigned_driver = driver
    order.order_status = "ASSIGNED"
    order.save(update_fields=("assigned_driver", "order_status"))
    event = DeliveryEvent.objects.create(delivery=delivery, actor=admin, event_type="DRIVER_ASSIGNED")
    notify_driver_after_commit(driver.pk, f"You were assigned to buyer order #{order.pk} (update {event.pk}).", "DELIVERY")
    return _delivery_result(DELIVERY_OK, order)


@transaction.atomic
def redispatch_buyer_rejected_delivery(order_id, admin_id, driver_id, admin_note):
    admin_user = _authorized_delivery_admin(admin_id)
    if admin_user is None:
        return _delivery_result(DELIVERY_UNAUTHORIZED)
    note = admin_note.strip() if isinstance(admin_note, str) else ""
    if not note:
        return _delivery_result(DELIVERY_INVALID)
    try:
        order = BuyerOrder.objects.select_for_update().get(pk=order_id)
    except (BuyerOrder.DoesNotExist, ValueError, TypeError):
        return _delivery_result(DELIVERY_NOT_FOUND)
    try:
        delivery = Delivery.objects.select_for_update().get(order=order)
    except Delivery.DoesNotExist:
        return _delivery_result(DELIVERY_STALE, order)
    allocations = list(BuyerOrderInventoryAllocation.objects.select_for_update()
                       .filter(order=order).order_by("allocation_id"))
    driver = _active_driver(driver_id)
    if driver is None:
        return _delivery_result(DELIVERY_INVALID, order)
    if (order.order_status != "OUT_FOR_DELIVERY" or delivery.delivery_status != "REJECTED"
            or delivery.buyer_confirmation != "REJECTED"
            or not delivery.events.filter(event_type="BUYER_REJECTED").exists()):
        return _delivery_result(DELIVERY_STALE, order)
    if (not allocations or any(a.status != "ALLOCATED" for a in allocations)
            or sum((a.allocated_quantity for a in allocations), Decimal("0")) != order.approved_quantity
            or BuyerPayment.objects.filter(order=order, payment_status__in=("PENDING", "PAID")).exists()):
        return _delivery_result(DELIVERY_INVALID, order)

    delivery.driver = driver
    delivery.delivery_status = "PENDING"
    delivery.buyer_confirmation = "PENDING"
    delivery.rejection_reason = ""
    delivery.inspected_by = None
    delivery.inspected_at = None
    delivery.delivered_quantity = None
    delivery.delivery_photo = None
    delivery.delivery_date = None
    delivery.save(update_fields=("driver", "delivery_status", "buyer_confirmation", "rejection_reason",
                                 "inspected_by", "inspected_at", "delivered_quantity", "delivery_photo", "delivery_date"))
    order.assigned_driver = driver
    order.order_status = "ASSIGNED"
    order.save(update_fields=("assigned_driver", "order_status"))
    DeliveryEvent.objects.create(delivery=delivery, actor=admin_user,
                                 event_type="ADMIN_REDISPATCHED", reason=note)
    return _delivery_result(DELIVERY_OK, order)


@transaction.atomic
def return_buyer_rejected_delivery(order_id, admin_id, return_reason, *, confirmed=False):
    admin_user = _authorized_delivery_admin(admin_id)
    if admin_user is None:
        return _delivery_result(DELIVERY_UNAUTHORIZED)
    reason = return_reason.strip() if isinstance(return_reason, str) else ""
    if not reason or confirmed is not True:
        return _delivery_result(DELIVERY_INVALID)
    try:
        order_snapshot = BuyerOrder.objects.only("pk", "rate_id").get(pk=order_id)
    except (BuyerOrder.DoesNotExist, ValueError, TypeError):
        return _delivery_result(DELIVERY_NOT_FOUND)

    # Match approve_buyer_order() and cancel_buyer_order(): inventory rows by
    # rate are locked first, in inventory_id order, before locking the order.
    locked_inventories = list(
        Inventory.objects.filter(rate_id=order_snapshot.rate_id)
        .order_by("inventory_id")
        .select_for_update()
    )
    inventory_by_id = {item.pk: item for item in locked_inventories}
    try:
        order = BuyerOrder.objects.select_for_update().get(pk=order_id)
    except (BuyerOrder.DoesNotExist, ValueError, TypeError):
        return _delivery_result(DELIVERY_NOT_FOUND)
    if order.rate_id != order_snapshot.rate_id:
        return _delivery_result(DELIVERY_STALE, order)
    try:
        delivery = Delivery.objects.select_for_update().get(order=order)
    except Delivery.DoesNotExist:
        return _delivery_result(DELIVERY_STALE, order)
    allocations = list(BuyerOrderInventoryAllocation.objects.select_for_update()
                       .filter(order=order).order_by("allocation_id"))
    is_buyer_rejection = (delivery.delivery_status == "REJECTED"
                          and delivery.buyer_confirmation == "REJECTED"
                          and delivery.events.filter(event_type="BUYER_REJECTED").exists())
    if order.order_status != "OUT_FOR_DELIVERY" or not is_buyer_rejection:
        return _delivery_result(DELIVERY_STALE, order)
    if BuyerPayment.objects.filter(order=order, payment_status__in=("PENDING", "PAID")).exists():
        return _delivery_result(DELIVERY_INVALID, order)
    if (order.approved_quantity is None or delivery.delivered_quantity != order.approved_quantity
            or not allocations or any(a.status != "ALLOCATED" for a in allocations)
            or sum((a.allocated_quantity for a in allocations), Decimal("0")) != order.approved_quantity
            or not {a.inventory_id for a in allocations}.issubset(inventory_by_id)):
        return _delivery_result(DELIVERY_INVALID, order)

    now = timezone.now()
    for allocation in allocations:
        inventory = inventory_by_id[allocation.inventory_id]
        inventory.available_quantity += allocation.allocated_quantity
        inventory.save(update_fields=("available_quantity", "last_updated"))
        allocation.status = "RELEASED"
        allocation.released_at = now
        allocation.release_reason = reason
        allocation.save(update_fields=("status", "released_at", "release_reason"))
    order.order_status = "CANCELLED"
    order.cancelled_by = admin_user
    order.cancelled_at = now
    order.cancellation_reason = reason
    order.save(update_fields=("order_status", "cancelled_by", "cancelled_at", "cancellation_reason"))
    DeliveryEvent.objects.create(delivery=delivery, actor=admin_user,
                                 event_type="BUYER_RETURNED_CANCELLED", reason=reason)
    return _delivery_result(DELIVERY_RETURNED_CANCELLED, order)


@transaction.atomic
def driver_assignment_decision(order_id, driver_id, *, accept, reason=""):
    try:
        order = BuyerOrder.objects.select_for_update().get(pk=order_id)
    except (BuyerOrder.DoesNotExist, ValueError, TypeError):
        return _delivery_result(DELIVERY_NOT_FOUND)
    driver = _active_driver(driver_id)
    if driver is None or order.assigned_driver_id != driver.pk:
        return _delivery_result(DELIVERY_UNAUTHORIZED, order)
    delivery = Delivery.objects.select_for_update().filter(order=order).first()
    if order.order_status != "ASSIGNED" or not delivery or delivery.driver_id != driver.pk or delivery.delivery_status != "PENDING":
        return _delivery_result(DELIVERY_STALE, order)
    if accept:
        order.order_status = "OUT_FOR_DELIVERY"
        delivery.delivery_status = "OUT_FOR_DELIVERY"
        event_type = "DRIVER_ACCEPTED"
    else:
        reason = reason.strip() if isinstance(reason, str) else ""
        if not reason:
            return _delivery_result(DELIVERY_INVALID, order)
        order.order_status = "APPROVED"
        order.assigned_driver = None
        delivery.delivery_status = "REJECTED"
        delivery.rejection_reason = reason
        event_type = "DRIVER_REJECTED"
    order.save(update_fields=("order_status", "assigned_driver"))
    delivery.save(update_fields=("delivery_status", "rejection_reason"))
    event = DeliveryEvent.objects.create(delivery=delivery, actor=driver, event_type=event_type, reason=reason if not accept else "")
    notify_admins_after_commit(
        ("orders.assign_buyer_order_driver", "orders.review_buyer_order"),
        f"The driver {'accepted' if accept else 'rejected'} buyer order #{order.pk} (update {event.pk}).",
        "DELIVERY",
    )
    return _delivery_result(DELIVERY_OK, order)


@transaction.atomic
def submit_delivery(order_id, driver_id, quantity, photo):
    try:
        order = BuyerOrder.objects.select_for_update().get(pk=order_id)
    except (BuyerOrder.DoesNotExist, ValueError, TypeError):
        return _delivery_result(DELIVERY_NOT_FOUND)
    driver = _active_driver(driver_id)
    delivery = Delivery.objects.select_for_update().filter(order=order).first()
    if driver is None or order.assigned_driver_id != driver.pk or not delivery or delivery.driver_id != driver.pk:
        return _delivery_result(DELIVERY_UNAUTHORIZED, order)
    if order.order_status != "OUT_FOR_DELIVERY" or delivery.delivery_status != "OUT_FOR_DELIVERY":
        return _delivery_result(DELIVERY_STALE, order)
    try:
        quantity = validate_requested_quantity(quantity)
    except ValidationError:
        return _delivery_result(DELIVERY_INVALID, order)
    if quantity > order.approved_quantity or photo is None:
        return _delivery_result(DELIVERY_INVALID, order)
    delivery.delivered_quantity = quantity
    delivery.delivery_photo = photo
    delivery.delivery_status = "DELIVERED"
    delivery.delivery_date = timezone.now()
    delivery.save(update_fields=("delivered_quantity", "delivery_photo", "delivery_status", "delivery_date"))
    event = DeliveryEvent.objects.create(delivery=delivery, actor=driver, event_type="DELIVERY_SUBMITTED")
    notify_buyer_organization_after_commit(
        order.organization_id, f"Delivery update {event.pk} for buyer order #{order.pk} is ready for inspection.", "DELIVERY"
    )
    return _delivery_result(DELIVERY_OK, order)


@transaction.atomic
def inspect_delivery(order_id, buyer_id, *, accept, reason=""):
    User = get_user_model()
    buyer = User.objects.filter(pk=buyer_id, status="ACTIVE", role__in=("BUYER_ADMIN", "BUYER_MANAGER")).select_related("organization").first()
    try:
        order = BuyerOrder.objects.select_for_update().get(pk=order_id)
    except (BuyerOrder.DoesNotExist, ValueError, TypeError):
        return _delivery_result(DELIVERY_NOT_FOUND)
    if buyer is None or buyer.organization_id != order.organization_id:
        return _delivery_result(DELIVERY_UNAUTHORIZED, order)
    delivery = Delivery.objects.select_for_update().filter(order=order).first()
    if order.order_status != "OUT_FOR_DELIVERY" or not delivery or delivery.delivery_status != "DELIVERED" or delivery.buyer_confirmation != "PENDING" or not delivery.delivered_quantity or not delivery.delivery_photo:
        return _delivery_result(DELIVERY_STALE, order)
    now = timezone.now()
    delivery.inspected_by = buyer
    delivery.inspected_at = now
    if accept:
        order.order_status = "DELIVERED"
        if not order.invoice_number:
            order.invoice_number = f"INV-{localdate().year}-{order.pk:06d}"
        delivery.buyer_confirmation = "ACCEPTED"
        event_type = "BUYER_ACCEPTED"
    else:
        reason = reason.strip() if isinstance(reason, str) else ""
        if not reason:
            return _delivery_result(DELIVERY_INVALID, order)
        delivery.buyer_confirmation = "REJECTED"
        delivery.delivery_status = "REJECTED"
        delivery.rejection_reason = reason
        event_type = "BUYER_REJECTED"
    delivery.save(update_fields=("inspected_by", "inspected_at", "buyer_confirmation", "delivery_status", "rejection_reason"))
    if accept:
        order.save(update_fields=("order_status", "invoice_number"))
        BuyerOrderInventoryAllocation.objects.filter(order=order, status="ALLOCATED").update(status="FULFILLED", fulfilled_at=now)
    event = DeliveryEvent.objects.create(delivery=delivery, actor=buyer, event_type=event_type, reason=reason if not accept else "")
    notify_driver_after_commit(
        delivery.driver_id,
        f"Buyer {'accepted' if accept else 'rejected'} delivery for order #{order.pk} (update {event.pk}).",
        "DELIVERY",
    )
    notify_admins_after_commit(
        ("orders.assign_buyer_order_driver", "orders.review_buyer_order"),
        f"Buyer {'accepted' if accept else 'rejected'} delivery for order #{order.pk} (update {event.pk}).",
        "DELIVERY",
    )
    return _delivery_result(DELIVERY_OK, order)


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
        notify_admins_after_commit(
            "orders.review_buyer_order", f"Buyer order #{order.pk} was submitted for review.", "ORDER"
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
        notify_buyer_organization_after_commit(
            locked_order.organization_id, f"Buyer order #{locked_order.pk} was approved.", "ORDER"
        )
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
        notify_buyer_organization_after_commit(
            locked_order.organization_id, f"Buyer order #{locked_order.pk} was rejected.", "ORDER"
        )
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

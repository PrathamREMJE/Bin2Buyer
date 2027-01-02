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
from django.urls import reverse
from django.utils import timezone
from django.utils.timezone import localdate

from inventory.models import Inventory
from number_formatting import format_inr
from materials.models import MaterialRate

from .models import BuyerOrder, BuyerOrderInventoryAllocation, Delivery, DeliveryEvent, BuyerPayment
from interactions.services import (
    notify_admins_after_commit,
    notify_buyer_organization_after_commit,
    notify_driver_after_commit,
    notify_drivers_after_commit,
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
BUYER_PAYMENT_CONFIRMED = "BUYER_PAYMENT_CONFIRMED"
BUYER_PAYMENT_DISPUTED = "BUYER_PAYMENT_DISPUTED"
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
    if payment_method not in ("CASH", "UPI", "BANK"):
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
    delivery = Delivery.objects.select_for_update().filter(order=order).first()
    if (delivery is None or order.assigned_driver_id is None
            or delivery.driver_id != order.assigned_driver_id
            or delivery.delivery_status != "DELIVERED"
            or delivery.buyer_confirmation != "ACCEPTED"):
        return BuyerPaymentResult(BUYER_PAYMENT_STALE)
    assigned_driver = _active_driver(order.assigned_driver_id)
    if assigned_driver is None:
        return BuyerPaymentResult(BUYER_PAYMENT_STALE)
    amount = order.total_amount
    if amount is None or not amount.is_finite() or amount <= 0:
        return BuyerPaymentResult(BUYER_PAYMENT_INVALID)
    active_statuses = ("PENDING", "PENDING_BUYER_CONFIRMATION", "DISPUTED", "PAID")
    existing = BuyerPayment.objects.filter(order=order, payment_status__in=active_statuses).first()
    if existing:
        return BuyerPaymentResult(BUYER_PAYMENT_DUPLICATE, existing.pk)
    try:
        with transaction.atomic():
            payment = BuyerPayment.objects.create(
                order=order,
                organization=order.organization,
                paid_by=buyer,
                collected_by=assigned_driver,
                submitted_at=timezone.now(),
                amount=amount,
                payment_method=payment_method,
                transaction_reference=reference,
                payment_status="PENDING",
                payment_proof=payment_proof,
            )
    except IntegrityError:
        existing = BuyerPayment.objects.filter(order=order, payment_status__in=active_statuses).first()
        return BuyerPaymentResult(BUYER_PAYMENT_DUPLICATE if existing else BUYER_PAYMENT_STALE,
                                  existing.pk if existing else None)
    notify_driver_after_commit(
        order.assigned_driver_id,
        f"Buyer submitted payment details for order #{order.pk}; verify the actual receipt.",
        "PAYMENT",
        target_url=reverse("driver-buyer-payment-verification", args=(payment.pk,)),
        title=f"Verify buyer payment for order #{order.pk}",
    )
    return BuyerPaymentResult(BUYER_PAYMENT_RECORDED, payment.pk)


def _ensure_order_invoice(order, at=None):
    if not order.invoice_number:
        invoice_year = timezone.localtime(at or timezone.now()).year
        order.invoice_number = f"INV-{invoice_year}-{order.pk:06d}"
        order.save(update_fields=("invoice_number",))


@transaction.atomic
def record_driver_buyer_payment(order_id, driver_id, payment_method, transaction_reference=""):
    """Legacy entry point: payment details must be submitted by the buyer."""
    return BuyerPaymentResult(BUYER_PAYMENT_UNAUTHORIZED)


def _finalize_inventory_after_buyer_payment(order, delivery, allocations, inventory_by_id, now):
    """Consume only physically accepted quantity, once payment is confirmed."""
    if (order.order_status != "DELIVERED" or delivery is None
            or delivery.delivery_status != "DELIVERED"
            or delivery.buyer_confirmation != "ACCEPTED"
            or delivery.delivered_quantity is None or delivery.delivered_quantity <= 0):
        return False
    delivered_quantity = delivery.delivered_quantity
    if (not allocations
            or sum((allocation.fulfilled_quantity for allocation in allocations), Decimal("0"))
            != delivered_quantity):
        return False

    # Earlier completed orders already deducted stock when the buyer accepted
    # delivery. Their FULFILLED allocations are an idempotent historical state.
    if all(allocation.status in ("FULFILLED", "RELEASED") for allocation in allocations):
        return True
    if any(allocation.status not in ("ALLOCATED", "RELEASED") for allocation in allocations):
        return False

    for allocation in allocations:
        if allocation.status == "RELEASED":
            continue
        inventory = inventory_by_id.get(allocation.inventory_id)
        quantity = allocation.fulfilled_quantity
        if inventory is None or quantity <= 0 or inventory.reserved_quantity < quantity:
            return False

    for allocation in allocations:
        if allocation.status == "RELEASED":
            continue
        inventory = inventory_by_id[allocation.inventory_id]
        inventory.reserved_quantity -= allocation.fulfilled_quantity
        inventory.save(update_fields=("reserved_quantity", "last_updated"))
        allocation.status = "FULFILLED"
        allocation.fulfilled_at = now
        allocation.save(update_fields=("status", "fulfilled_at"))
    return True


@transaction.atomic
def confirm_buyer_payment(payment_id, buyer_id, *, accept, reason=""):
    try:
        payment_ref = BuyerPayment.objects.only("order_id").get(pk=payment_id)
        order_snapshot = BuyerOrder.objects.only("pk", "rate_id").get(pk=payment_ref.order_id)
        locked_inventories = list(
            Inventory.objects.filter(rate_id=order_snapshot.rate_id)
            .order_by("inventory_id").select_for_update()
        )
        order = BuyerOrder.objects.select_for_update().get(pk=payment_ref.order_id)
        payment = BuyerPayment.objects.select_for_update().get(pk=payment_id, order=order)
    except (BuyerPayment.DoesNotExist, BuyerOrder.DoesNotExist, ValueError, TypeError):
        return BuyerPaymentVerificationResult(BUYER_PAYMENT_NOT_FOUND)
    User = get_user_model()
    buyer = User.objects.filter(
        pk=buyer_id, status="ACTIVE", role__in=("BUYER_ADMIN", "BUYER_MANAGER"),
        organization_id=payment.organization_id, is_staff=False,
    ).first()
    if buyer is None:
        return BuyerPaymentVerificationResult(BUYER_PAYMENT_UNAUTHORIZED, payment.pk)
    if payment.payment_status != "PENDING_BUYER_CONFIRMATION":
        return BuyerPaymentVerificationResult(BUYER_PAYMENT_STALE, payment.pk)

    # A buyer's own click is not proof that funds settled. Only the authorized
    # payment verifier can mark a buyer transaction PAID.
    if accept:
        return BuyerPaymentVerificationResult(BUYER_PAYMENT_INVALID, payment.pk)

    now = timezone.now()
    issue = reason.strip() if isinstance(reason, str) else ""
    if not issue:
        return BuyerPaymentVerificationResult(BUYER_PAYMENT_INVALID, payment.pk)
    payment.payment_status = "DISPUTED"
    payment.payment_date = None
    payment.buyer_confirmed_by = buyer
    payment.buyer_confirmed_at = now
    payment.remarks = issue
    event_type = "BUYER_PAYMENT_DISPUTED"
    outcome = BUYER_PAYMENT_DISPUTED
    notice = f"Buyer reported an issue with payment #{payment.pk} for order #{order.pk}."
    payment.save(update_fields=(
        "payment_status", "payment_date", "buyer_confirmed_by", "buyer_confirmed_at", "remarks",
    ))
    delivery = Delivery.objects.select_for_update().filter(order=order).first()
    if delivery:
        DeliveryEvent.objects.create(delivery=delivery, actor=buyer, event_type=event_type, reason=payment.remarks)
    if payment.collected_by_id:
        notify_driver_after_commit(
            payment.collected_by_id, notice, "PAYMENT",
            target_url=reverse("driver-delivery-detail", args=(order.pk,)),
            title="Buyer payment update",
        )
    notify_buyer_organization_after_commit(
        payment.organization_id, notice, "PAYMENT",
        target_url=reverse("buyer-delivery-detail", args=(order.pk,)),
        title="Buyer payment update",
    )
    if not accept:
        notify_admins_after_commit(
            "orders.verify_buyer_payment", notice, "PAYMENT",
            target_url=reverse("admin-verify-buyer-payment", args=(payment.pk,)),
            title=f"Payment issue for order #{order.pk}",
        )
    return BuyerPaymentVerificationResult(outcome, payment.pk)


@transaction.atomic
def verify_buyer_payment(payment_id, admin_id, outcome):
    """Buyer-to-driver payments are verified only by the assigned driver."""
    return BuyerPaymentVerificationResult(BUYER_PAYMENT_UNAUTHORIZED)


@transaction.atomic
def verify_buyer_payment_by_driver(payment_id, driver_id, outcome, reason=""):
    if outcome not in ("PAID", "FAILED"):
        return BuyerPaymentVerificationResult(BUYER_PAYMENT_INVALID)
    try:
        payment_ref = BuyerPayment.objects.only("order_id", "collected_by_id").get(pk=payment_id)
        order_snapshot = BuyerOrder.objects.only("pk", "rate_id", "assigned_driver_id").get(pk=payment_ref.order_id)
        locked_inventories = list(
            Inventory.objects.filter(rate_id=order_snapshot.rate_id)
            .order_by("inventory_id").select_for_update()
        )
        order = BuyerOrder.objects.select_for_update().get(pk=payment_ref.order_id)
        payment = BuyerPayment.objects.select_for_update().get(pk=payment_id, order=order)
        delivery = Delivery.objects.select_for_update().filter(order=order).first()
    except (BuyerPayment.DoesNotExist, BuyerOrder.DoesNotExist, ValueError, TypeError):
        return BuyerPaymentVerificationResult(BUYER_PAYMENT_NOT_FOUND)

    driver = _active_driver(driver_id)
    if (driver is None or payment.collected_by_id not in (None, driver.pk)
            or order.assigned_driver_id != driver.pk or delivery is None
            or delivery.driver_id != driver.pk):
        return BuyerPaymentVerificationResult(BUYER_PAYMENT_UNAUTHORIZED, payment.pk)
    if payment.payment_method == "RAZORPAY":
        return BuyerPaymentVerificationResult(BUYER_PAYMENT_UNAUTHORIZED, payment.pk)
    if (payment.payment_status not in ("PENDING", "PENDING_BUYER_CONFIRMATION", "DISPUTED")
            or order.order_status != "DELIVERED"
            or delivery.delivery_status != "DELIVERED"
            or delivery.buyer_confirmation != "ACCEPTED"):
        return BuyerPaymentVerificationResult(BUYER_PAYMENT_STALE, payment.pk)

    cleaned_reason = reason.strip() if isinstance(reason, str) else ""
    if outcome == "FAILED" and not cleaned_reason:
        return BuyerPaymentVerificationResult(BUYER_PAYMENT_INVALID, payment.pk)
    now = timezone.now()
    if outcome == "PAID":
        allocations = list(
            BuyerOrderInventoryAllocation.objects.select_for_update()
            .filter(order=order).order_by("allocation_id")
        )
        inventory_by_id = {inventory.pk: inventory for inventory in locked_inventories}
        if not _finalize_inventory_after_buyer_payment(
            order, delivery, allocations, inventory_by_id, now,
        ):
            return BuyerPaymentVerificationResult(BUYER_PAYMENT_INVALID, payment.pk)

    payment.payment_status = outcome
    payment.collected_by = driver
    payment.payment_date = now if outcome == "PAID" else None
    payment.verified_by = driver
    payment.verified_at = now
    payment.remarks = "Driver verified receipt of payment." if outcome == "PAID" else cleaned_reason
    payment.save(update_fields=(
        "collected_by", "payment_status", "payment_date", "verified_by", "verified_at", "remarks",
    ))
    DeliveryEvent.objects.create(
        delivery=delivery,
        actor=driver,
        event_type="BUYER_PAYMENT_PAID" if outcome == "PAID" else "BUYER_PAYMENT_FAILED",
        reason=payment.remarks,
    )
    if outcome == "PAID":
        _ensure_order_invoice(order, now)
    notice = f"Driver marked payment #{payment.pk} for order #{order.pk} {outcome.lower()}."
    notify_buyer_organization_after_commit(
        payment.organization_id,
        notice,
        "PAYMENT",
        target_url=reverse("buyer-order-detail", args=(order.pk,)),
        title=f"Payment {outcome.lower()} for order #{order.pk}",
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
    if order.order_status not in ("APPROVED", "READY_FOR_DRIVER"):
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
    notify_driver_after_commit(
        driver.pk, f"You were assigned to buyer order #{order.pk} (update {event.pk}).", "DELIVERY",
        target_url=reverse("driver-delivery-detail", args=(order.pk,)),
        title=f"Delivery assigned: order #{order.pk}",
    )
    notify_buyer_organization_after_commit(
        order.organization_id, f"A driver was assigned to buyer order #{order.pk}.", "DELIVERY",
        target_url=reverse("buyer-delivery-detail", args=(order.pk,)),
        title=f"Driver assigned for order #{order.pk}",
    )
    return _delivery_result(DELIVERY_OK, order)


@transaction.atomic
def claim_buyer_delivery(order_id, driver_id):
    """Let one active driver claim a reserved buyer order, like a seller pickup claim."""
    driver = _active_driver(driver_id)
    if driver is None or driver.is_staff:
        return _delivery_result(DELIVERY_UNAUTHORIZED)
    try:
        order = (BuyerOrder.objects.select_for_update()
                 .select_related("organization", "rate", "rate__material")
                 .get(pk=order_id))
    except (BuyerOrder.DoesNotExist, ValueError, TypeError):
        return _delivery_result(DELIVERY_NOT_FOUND)

    if order.order_status != "READY_FOR_DRIVER" or order.assigned_driver_id is not None:
        if order.assigned_driver_id == driver.pk:
            return _delivery_result(DELIVERY_STALE, order)
        return _delivery_result(DELIVERY_STALE, order)
    allocations = list(
        BuyerOrderInventoryAllocation.objects.select_for_update()
        .filter(order=order).order_by("allocation_id")
    )
    if (not allocations or any(allocation.status != "ALLOCATED" for allocation in allocations)
            or sum((allocation.allocated_quantity for allocation in allocations), Decimal("0"))
            != order.approved_quantity):
        return _delivery_result(DELIVERY_INVALID, order)

    delivery = Delivery.objects.select_for_update().filter(order=order).first()
    if delivery and delivery.delivery_status != "REJECTED":
        return _delivery_result(DELIVERY_STALE, order)
    if delivery:
        delivery.driver = driver
        delivery.delivery_status = "PENDING"
        delivery.buyer_confirmation = "PENDING"
        delivery.rejection_reason = ""
        delivery.delivered_quantity = None
        delivery.delivery_photo = None
        delivery.delivery_date = None
        delivery.inspected_by = None
        delivery.inspected_at = None
        delivery.save(update_fields=(
            "driver", "delivery_status", "buyer_confirmation", "rejection_reason",
            "delivered_quantity", "delivery_photo", "delivery_date", "inspected_by", "inspected_at",
        ))
    else:
        delivery = Delivery.objects.create(order=order, driver=driver)
    order.assigned_driver = driver
    order.order_status = "ASSIGNED"
    order.save(update_fields=("assigned_driver", "order_status"))
    event = DeliveryEvent.objects.create(delivery=delivery, actor=driver, event_type="DRIVER_CLAIMED")
    notify_driver_after_commit(
        driver.pk, f"You claimed buyer delivery order #{order.pk} (update {event.pk}).", "DELIVERY",
        target_url=reverse("driver-delivery-detail", args=(order.pk,)),
        title=f"Delivery claimed: order #{order.pk}",
    )
    notify_buyer_organization_after_commit(
        order.organization_id, f"A driver claimed buyer order #{order.pk}.", "DELIVERY",
        target_url=reverse("buyer-delivery-detail", args=(order.pk,)),
        title=f"Driver claimed order #{order.pk}",
    )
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
            or BuyerPayment.objects.filter(order=order, payment_status__in=(
                "PENDING", "PENDING_BUYER_CONFIRMATION", "DISPUTED", "PAID",
            )).exists()):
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
    if BuyerPayment.objects.filter(order=order, payment_status__in=(
        "PENDING", "PENDING_BUYER_CONFIRMATION", "DISPUTED", "PAID",
    )).exists():
        return _delivery_result(DELIVERY_INVALID, order)
    if (order.approved_quantity is None or delivery.delivered_quantity is None
            or delivery.delivered_quantity > order.approved_quantity
            or not allocations or any(a.status != "ALLOCATED" for a in allocations)
            or sum((a.allocated_quantity for a in allocations), Decimal("0")) != order.approved_quantity
            or not {a.inventory_id for a in allocations}.issubset(inventory_by_id)):
        return _delivery_result(DELIVERY_INVALID, order)
    if any(inventory_by_id[item.inventory_id].reserved_quantity < item.allocated_quantity
           for item in allocations):
        return _delivery_result(DELIVERY_INVALID, order)

    now = timezone.now()
    for allocation in allocations:
        inventory = inventory_by_id[allocation.inventory_id]
        inventory.reserved_quantity -= allocation.allocated_quantity
        inventory.available_quantity += allocation.allocated_quantity
        inventory.save(update_fields=("available_quantity", "reserved_quantity", "last_updated"))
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
        order.order_status = "READY_FOR_DRIVER"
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
    notify_buyer_organization_after_commit(
        order.organization_id,
        f"The driver {'started delivery' if accept else 'declined'} for buyer order #{order.pk}.",
        "DELIVERY",
        target_url=reverse("buyer-delivery-detail", args=(order.pk,)),
        title=f"Delivery {'started' if accept else 'assignment declined'} for order #{order.pk}",
    )
    if not accept:
        notify_drivers_after_commit(
            f"Buyer delivery order #{order.pk} is available for another driver.", "DELIVERY",
            target_url=reverse("driver-available-delivery-list"),
            title=f"Delivery available: order #{order.pk}",
        )
    return _delivery_result(DELIVERY_OK, order)


@transaction.atomic
def submit_delivery(order_id, driver_id, quantity, photo=None):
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
    if quantity > order.approved_quantity:
        return _delivery_result(DELIVERY_INVALID, order)
    delivery.delivered_quantity = quantity
    delivery.delivery_status = "DELIVERED"
    delivery.delivery_date = timezone.now()
    delivery.save(update_fields=("delivered_quantity", "delivery_status", "delivery_date"))
    event = DeliveryEvent.objects.create(delivery=delivery, actor=driver, event_type="DELIVERY_SUBMITTED")
    notify_buyer_organization_after_commit(
        order.organization_id,
        f"Delivery update {event.pk} for buyer order #{order.pk} is ready for buyer confirmation.",
        "DELIVERY",
        target_url=reverse("buyer-delivery-detail", args=(order.pk,)),
        title=f"Delivery ready for confirmation: order #{order.pk}",
    )
    return _delivery_result(DELIVERY_OK, order)


@transaction.atomic
def inspect_delivery(order_id, buyer_id, *, accept, reason=""):
    User = get_user_model()
    buyer = User.objects.filter(pk=buyer_id, status="ACTIVE", role__in=("BUYER_ADMIN", "BUYER_MANAGER")).select_related("organization").first()
    try:
        order_snapshot = BuyerOrder.objects.only("pk", "rate_id").get(pk=order_id)
    except (BuyerOrder.DoesNotExist, ValueError, TypeError):
        return _delivery_result(DELIVERY_NOT_FOUND)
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
    if buyer is None or buyer.organization_id != order.organization_id:
        return _delivery_result(DELIVERY_UNAUTHORIZED, order)
    delivery = Delivery.objects.select_for_update().filter(order=order).first()
    if order.order_status != "OUT_FOR_DELIVERY" or not delivery or delivery.delivery_status != "DELIVERED" or delivery.buyer_confirmation != "PENDING" or not delivery.delivered_quantity:
        return _delivery_result(DELIVERY_STALE, order)
    allocations = list(
        BuyerOrderInventoryAllocation.objects.select_for_update()
        .filter(order=order)
        .order_by("allocation_id")
    )
    if (order.rate_id != order_snapshot.rate_id or not allocations
            or any(item.status != "ALLOCATED" for item in allocations)
            or sum((item.allocated_quantity for item in allocations), Decimal("0")) != order.approved_quantity
            or any(item.inventory_id not in inventory_by_id for item in allocations)
            or delivery.delivered_quantity > order.approved_quantity):
        return _delivery_result(DELIVERY_INVALID, order)
    if accept and any(
        inventory_by_id[item.inventory_id].reserved_quantity < item.allocated_quantity
        for item in allocations
    ):
        return _delivery_result(DELIVERY_INVALID, order)
    now = timezone.now()
    delivery.inspected_by = buyer
    delivery.inspected_at = now
    if accept:
        order.order_status = "DELIVERED"
        if order.selling_rate is None or order.selling_rate <= 0:
            return _delivery_result(DELIVERY_INVALID, order)
        try:
            order.total_amount = (delivery.delivered_quantity * order.selling_rate).quantize(
                Decimal("0.01"), rounding=ROUND_HALF_UP
            )
        except (DecimalException, InvalidOperation, ValueError, TypeError):
            return _delivery_result(DELIVERY_INVALID, order)
        if not order.total_amount.is_finite() or order.total_amount <= 0:
            return _delivery_result(DELIVERY_INVALID, order)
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
        order.save(update_fields=("order_status", "total_amount"))
        remaining_to_fulfill = delivery.delivered_quantity
        partial_release = delivery.delivered_quantity < order.approved_quantity
        for allocation in allocations:
            inventory = inventory_by_id[allocation.inventory_id]
            fulfilled_quantity = min(allocation.allocated_quantity, remaining_to_fulfill)
            remaining_to_fulfill -= fulfilled_quantity
            returned_quantity = allocation.allocated_quantity - fulfilled_quantity
            if returned_quantity:
                inventory.reserved_quantity -= returned_quantity
                inventory.available_quantity += returned_quantity
                inventory.save(update_fields=("available_quantity", "reserved_quantity", "last_updated"))
            allocation.fulfilled_quantity = fulfilled_quantity
            if not fulfilled_quantity:
                allocation.status = "RELEASED"
                allocation.released_at = now
                allocation.release_reason = "Buyer accepted a partial delivery; unused allocation returned to stock."
            allocation.save(update_fields=(
                "fulfilled_quantity", "status", "released_at", "release_reason",
            ))
    else:
        partial_release = False
    event_reason = reason if not accept else (
        f"Accepted {delivery.delivered_quantity} kg of the {order.approved_quantity} kg allocation; "
        "undelivered stock was returned." if partial_release else ""
    )
    event = DeliveryEvent.objects.create(delivery=delivery, actor=buyer, event_type=event_type, reason=event_reason)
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
    notify_buyer_organization_after_commit(
        order.organization_id,
        f"Buyer {'confirmed' if accept else 'reported an issue with'} delivery for order #{order.pk} (update {event.pk}).",
        "DELIVERY",
        target_url=reverse("buyer-order-detail", args=(order.pk,)),
        title=f"Delivery {'confirmed' if accept else 'issue reported'} for order #{order.pk}",
    )
    return _delivery_result(DELIVERY_OK, order)


def eligible_inventory_queryset():
    return (
        Inventory.objects.filter(
            rate__status="ACTIVE",
            rate__material__status="ACTIVE",
            collection__warehouse_verification_status="VERIFIED",
            collection__collection_status="COMPLETED",
            collection__seller_offer_status="ACCEPTED",
            collection__seller_payment__payment_status="PAID",
        )
        .select_related("rate", "rate__material", "collection")
    )


def eligible_stock_by_rate():
    return {
        row["rate_id"]: {
            "available_quantity": row["available"] or Decimal("0"),
            "reserved_quantity": row["reserved"] or Decimal("0"),
            "total_quantity": (row["available"] or Decimal("0"))
            + (row["reserved"] or Decimal("0")),
        }
        for row in (
            eligible_inventory_queryset()
            .values("rate_id")
            .annotate(available=Sum("available_quantity"), reserved=Sum("reserved_quantity"))
        )
    }


def pending_buyer_order_quantities(rate_ids=None):
    orders = BuyerOrder.objects.filter(order_status="PENDING")
    if rate_ids is not None:
        orders = orders.filter(rate_id__in=rate_ids)
    return dict(
        orders.values("rate_id")
        .annotate(total=Sum("requested_quantity"))
        .values_list("rate_id", "total")
    )


def remaining_orderable_quantity(available_quantity, pending_quantity=Decimal("0")):
    """Inventory available now, less unreserved buyer requests awaiting review."""
    return max(available_quantity - (pending_quantity or Decimal("0")), Decimal("0"))


def eligible_catalogue(*, include_unavailable=False):
    stock_by_rate = eligible_stock_by_rate()
    available_rate_ids = {
        rate_id for rate_id, stock in stock_by_rate.items()
        if stock["available_quantity"] > 0
    }
    if not available_rate_ids and not include_unavailable:
        return []

    rates = MaterialRate.objects.filter(
        status="ACTIVE",
        material__status="ACTIVE",
    )
    if not include_unavailable:
        rates = rates.filter(rate_id__in=available_rate_ids)
    rates = (
        rates
        .select_related("material")
        .order_by("material__material_name", "quality_grade")
    )
    pending_by_rate = pending_buyer_order_quantities(available_rate_ids)
    return [
        {
            "rate": rate,
            **(stock := stock_by_rate.get(rate.rate_id, {
                "available_quantity": Decimal("0"),
                "reserved_quantity": Decimal("0"),
                "total_quantity": Decimal("0"),
            })),
            "orderable_quantity": remaining_orderable_quantity(
                stock["available_quantity"], pending_by_rate.get(rate.rate_id),
            ),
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


def create_pending_order(*, user, organization, rate, requested_quantity, delivery_address, instructions="",
                         direct_to_drivers=False):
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
        remaining = remaining_orderable_quantity(available, pending_quantity)
        if requested_quantity > remaining:
            return None, (
                f"Requested quantity exceeds remaining orderable stock "
                f"({remaining} kg)."
            )

        selling_rate = None
        if direct_to_drivers:
            try:
                selling_rate = (rate.selling_rate if isinstance(rate.selling_rate, Decimal)
                                else Decimal(str(rate.selling_rate)))
            except (DecimalException, InvalidOperation, ValueError, TypeError):
                return None, "This material rate is no longer available for purchase."
            if (rate.status != "ACTIVE" or rate.material.status != "ACTIVE"
                    or not selling_rate.is_finite() or selling_rate <= 0):
                return None, "This material rate is no longer available for purchase."

        total_amount = None
        if direct_to_drivers:
            try:
                with localcontext() as context:
                    context.prec = 50
                    total_amount = (requested_quantity * selling_rate).quantize(
                        Decimal("0.01"), rounding=ROUND_HALF_UP,
                    )
            except (DecimalException, InvalidOperation, ValueError, TypeError):
                return None, "The order total is too large to process."
            if not total_amount.is_finite() or total_amount > Decimal("9999999999.99"):
                return None, "The order total is too large to process."

        order = BuyerOrder.objects.create(
            organization=organization,
            requested_by=user,
            rate=rate,
            requested_quantity=requested_quantity,
            approved_quantity=requested_quantity if direct_to_drivers else None,
            selling_rate=selling_rate if direct_to_drivers else None,
            total_amount=total_amount,
            delivery_address=delivery_address,
            instructions=(instructions or "").strip() if isinstance(instructions, str) else "",
            order_status="READY_FOR_DRIVER" if direct_to_drivers else "PENDING",
        )

        if direct_to_drivers:
            quantity_to_allocate = requested_quantity
            allocations = []
            for inventory in locked_inventory:
                if quantity_to_allocate <= 0:
                    break
                allocated = min(inventory.available_quantity, quantity_to_allocate)
                if allocated <= 0:
                    continue
                inventory.available_quantity -= allocated
                inventory.reserved_quantity += allocated
                inventory.save(update_fields=("available_quantity", "reserved_quantity", "last_updated"))
                allocations.append(BuyerOrderInventoryAllocation(
                    order=order,
                    inventory=inventory,
                    allocated_quantity=allocated,
                    status="ALLOCATED",
                    created_by=user,
                ))
                quantity_to_allocate -= allocated
            if quantity_to_allocate != 0:
                raise IntegrityError("Could not reserve the complete buyer order quantity.")
            BuyerOrderInventoryAllocation.objects.bulk_create(allocations)
            notify_drivers_after_commit(
                f"Buyer order #{order.pk} is ready for delivery assignment.", "DELIVERY",
                target_url=reverse("driver-available-delivery-list"),
                title=f"Buyer delivery available: order #{order.pk}",
            )
        else:
            notify_admins_after_commit(
                "orders.review_buyer_order", f"Buyer order #{order.pk} was submitted for review.", "ORDER",
                target_url=reverse("admin:orders_buyerorder_changelist"),
                title=f"Buyer order #{order.pk} submitted",
            )
        notify_buyer_organization_after_commit(
            organization.pk,
            (f"Buyer order #{order.pk} was submitted and is available to drivers."
             if direct_to_drivers else f"Buyer order #{order.pk} was submitted and is awaiting processing."),
            "ORDER",
            target_url=reverse("buyer-order-detail", args=(order.pk,)),
            title=f"Order request submitted: #{order.pk}",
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
            inventory.reserved_quantity += allocated
            inventory.save(update_fields=("available_quantity", "reserved_quantity", "last_updated"))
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

        if locked_order.order_status not in ("APPROVED", "READY_FOR_DRIVER"):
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
        if any(
            inventory_by_id.get(allocation.inventory_id) is None
            or inventory_by_id[allocation.inventory_id].reserved_quantity < allocation.allocated_quantity
            for allocation in allocations
        ):
            return BuyerOrderDecisionResult(ORDER_STALE, locked_order.pk)
        now = timezone.now()
        for allocation in allocations:
            inventory = inventory_by_id.get(allocation.inventory_id)
            if inventory is None:
                inventory = (
                    Inventory.objects
                    .select_for_update()
                    .get(pk=allocation.inventory_id)
                )
            inventory.reserved_quantity -= allocation.allocated_quantity
            inventory.available_quantity += allocation.allocated_quantity
            inventory.save(update_fields=("available_quantity", "reserved_quantity", "last_updated"))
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

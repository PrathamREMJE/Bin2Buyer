from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP

from django.db import DatabaseError, transaction
from django.db import IntegrityError
from django.urls import reverse
from django.utils import timezone
from django.contrib.auth import get_user_model
from inventory.models import Inventory
from number_formatting import format_inr, format_quantity

from materials.models import MaterialRate
from .models import Collection, PickupRequest, SellerPayment
from interactions.services import (
    notify_admins_after_commit,
    notify_driver_after_commit,
    notify_user_after_commit,
)


OFFER_GENERATED = "generated"
OFFER_MISSING_RATE = "missing_rate"
OFFER_AMBIGUOUS_RATE = "ambiguous_rate"
OFFER_INVALID_RATE = "invalid_rate"
OFFER_REJECTED_GRADE = "rejected_grade"
OFFER_INELIGIBLE = "ineligible"
OFFER_AMOUNT_OVERFLOW = "amount_overflow"
OFFER_DECISION_ACCEPTED = "accepted"
OFFER_DECISION_DECLINED = "declined"
OFFER_DECISION_INELIGIBLE = "ineligible"
OFFER_DECISION_NOT_FOUND = "not_found"
OFFER_DECISION_STALE = "stale"
COLLECTION_CONFIRMATION_CONFIRMED = "confirmed"
COLLECTION_CONFIRMATION_NOT_FOUND = "not_found"
COLLECTION_CONFIRMATION_STALE = "stale"
SELLER_PAYMENT_RECORDED = "recorded"
SELLER_PAYMENT_NOT_FOUND = "not_found"
SELLER_PAYMENT_INELIGIBLE = "ineligible"
SELLER_PAYMENT_DUPLICATE = "duplicate"
SELLER_PAYMENT_STALE = "stale"
SELLER_PAYMENT_VERIFIED_PAID = "verified_paid"
SELLER_PAYMENT_VERIFIED_FAILED = "verified_failed"
SELLER_PAYMENT_VERIFY_NOT_FOUND = "not_found"
SELLER_PAYMENT_VERIFY_UNAUTHORIZED = "unauthorized"
SELLER_PAYMENT_VERIFY_STALE = "stale"
SELLER_PAYMENT_VERIFY_INVALID = "invalid"
SELLER_PAYMENT_VERIFY_INVENTORY_FAILED = "inventory_failed"
SELLER_PAYMENT_CONFIRMED = "confirmed"
SELLER_PAYMENT_DISPUTED = "disputed"
SELLER_PAYMENT_CONFIRM_NOT_FOUND = "not_found"
SELLER_PAYMENT_CONFIRM_UNAUTHORIZED = "unauthorized"
SELLER_PAYMENT_CONFIRM_STALE = "stale"
WAREHOUSE_APPROVED = "approved"
WAREHOUSE_REJECTED = "rejected"
WAREHOUSE_NOT_FOUND = "not_found"
WAREHOUSE_UNAUTHORIZED = "unauthorized"
WAREHOUSE_STALE = "stale"
WAREHOUSE_INELIGIBLE = "ineligible"
WAREHOUSE_INVALID = "invalid"


@dataclass(frozen=True)
class OfferGenerationResult:
    outcome: str
    collection_id: int | None = None
    rate_id: int | None = None
    matching_rate_count: int = 0


@dataclass(frozen=True)
class OfferDecisionResult:
    outcome: str
    collection_id: int | None = None


@dataclass(frozen=True)
class CollectionConfirmationResult:
    outcome: str
    collection_id: int | None = None


@dataclass(frozen=True)
class SellerPaymentResult:
    outcome: str
    payment_id: int | None = None


@dataclass(frozen=True)
class SellerPaymentVerificationResult:
    outcome: str
    payment_id: int | None = None


@dataclass(frozen=True)
class WarehouseDecisionResult:
    outcome: str
    collection_id: int | None = None


@dataclass(frozen=True)
class PickupAssignmentResult:
    outcome: str
    pickup_id: int | None = None


PICKUP_ASSIGNMENT_OK = "assigned"
PICKUP_ASSIGNMENT_DUPLICATE = "duplicate"
PICKUP_ASSIGNMENT_UNAVAILABLE = "unavailable"
PICKUP_ASSIGNMENT_UNAUTHORIZED = "unauthorized"


@transaction.atomic
def accept_pickup_request(request_id, driver_id):
    """Atomically assign an available pickup to its one responsible driver."""
    User = get_user_model()
    driver = User.objects.select_for_update().filter(
        pk=driver_id, role="DRIVER", status="ACTIVE", is_staff=False
    ).first()
    if not driver:
        return PickupAssignmentResult(PICKUP_ASSIGNMENT_UNAUTHORIZED)
    try:
        pickup = PickupRequest.objects.select_for_update().get(pk=request_id)
    except (PickupRequest.DoesNotExist, ValueError, TypeError):
        return PickupAssignmentResult(PICKUP_ASSIGNMENT_UNAVAILABLE)

    if pickup.request_status != "PENDING" or pickup.assigned_driver_id is not None:
        if pickup.assigned_driver_id == driver.pk:
            return PickupAssignmentResult(PICKUP_ASSIGNMENT_DUPLICATE, pickup.pk)
        return PickupAssignmentResult(PICKUP_ASSIGNMENT_UNAVAILABLE, pickup.pk)

    pickup.assigned_driver = driver
    pickup.request_status = "ASSIGNED"
    pickup.save(update_fields=("assigned_driver", "request_status"))

    notify_driver_after_commit(
        driver.pk, f"You were assigned to seller pickup request #{pickup.pk}.", "PICKUP"
    )
    notify_user_after_commit(
        pickup.seller_id,
        f"Driver {driver.name} accepted pickup request #{pickup.pk}.",
        "PICKUP",
    )
    return PickupAssignmentResult(PICKUP_ASSIGNMENT_OK, pickup.pk)


def approve_warehouse_collection(collection_id, admin_id):
    """Verify a collection; inventory is created after seller payment becomes paid."""
    return _decide_warehouse_collection(collection_id, admin_id, "APPROVE")


def reject_warehouse_collection(collection_id, admin_id, rejection_reason):
    """Reject one eligible warehouse collection with a required reason."""
    if not isinstance(rejection_reason, str):
        return WarehouseDecisionResult(WAREHOUSE_INVALID)
    reason = rejection_reason.strip()
    if not reason:
        return WarehouseDecisionResult(WAREHOUSE_INVALID)
    return _decide_warehouse_collection(collection_id, admin_id, "REJECT", reason)


@transaction.atomic
def _decide_warehouse_collection(collection_id, admin_id, decision, rejection_reason=""):
    """Lock pickup then collection, authorize, recheck state, and apply one decision."""
    if decision not in ("APPROVE", "REJECT"):
        return WarehouseDecisionResult(WAREHOUSE_INVALID)

    try:
        request_id = PickupRequest.objects.filter(
            collection__collection_id=collection_id
        ).values_list("pk", flat=True).first()
        if request_id is None:
            return WarehouseDecisionResult(WAREHOUSE_NOT_FOUND)
        pickup = PickupRequest.objects.select_for_update().get(pk=request_id)
    except (PickupRequest.DoesNotExist, ValueError, TypeError):
        return WarehouseDecisionResult(WAREHOUSE_NOT_FOUND)

    try:
        collection = Collection.objects.select_for_update().get(
            pk=collection_id, request_id=pickup.pk
        )
    except Collection.DoesNotExist:
        return WarehouseDecisionResult(WAREHOUSE_NOT_FOUND)

    User = get_user_model()
    admin_user = User.objects.filter(pk=admin_id).first()
    if (
        not admin_user
        or admin_user.role != "ADMIN"
        or admin_user.status != "ACTIVE"
        or not admin_user.is_staff
        or not admin_user.has_perm("waste_collection.verify_warehouse_collection")
    ):
        return WarehouseDecisionResult(WAREHOUSE_UNAUTHORIZED, collection.pk)

    if (
        pickup.request_status != "COMPLETED"
        or collection.collection_status != "WAREHOUSE_PENDING"
        or collection.warehouse_verification_status != "PENDING"
        or collection.seller_offer_status != "ACCEPTED"
    ):
        return WarehouseDecisionResult(WAREHOUSE_STALE, collection.pk)

    if Inventory.objects.filter(collection_id=collection.pk).exists():
        return WarehouseDecisionResult(WAREHOUSE_STALE, collection.pk)

    if decision == "APPROVE":
        if not _has_valid_offer_snapshots(collection, pickup):
            return WarehouseDecisionResult(WAREHOUSE_INELIGIBLE, collection.pk)
        if collection.purchase_rate <= 0 or collection.total_amount <= 0:
            return WarehouseDecisionResult(WAREHOUSE_INELIGIBLE, collection.pk)

        collection.warehouse_verification_status = "VERIFIED"
        collection.warehouse_reviewed_by = admin_user
        collection.warehouse_reviewed_at = timezone.now()
        collection.warehouse_rejection_reason = ""
        collection.save(update_fields=(
            "warehouse_verification_status",
            "warehouse_reviewed_by",
            "warehouse_reviewed_at",
            "warehouse_rejection_reason",
        ))
        return WarehouseDecisionResult(WAREHOUSE_APPROVED, collection.pk)

    collection.warehouse_verification_status = "REJECTED"
    collection.collection_status = "REJECTED"
    collection.warehouse_reviewed_by = admin_user
    collection.warehouse_reviewed_at = timezone.now()
    collection.warehouse_rejection_reason = rejection_reason
    collection.save(update_fields=(
        "warehouse_verification_status",
        "collection_status",
        "warehouse_reviewed_by",
        "warehouse_reviewed_at",
        "warehouse_rejection_reason",
    ))
    return WarehouseDecisionResult(WAREHOUSE_REJECTED, collection.pk)


@transaction.atomic
def record_seller_payment(collection_id, driver_id, payment_method, transaction_reference):
    """Record driver supplied payment details using the accepted offer snapshot."""
    User = get_user_model()
    driver = User.objects.filter(pk=driver_id).first()
    if payment_method not in dict(SellerPayment.PAYMENT_METHOD_CHOICES):
        return SellerPaymentResult(SELLER_PAYMENT_INELIGIBLE)
    transaction_reference = (transaction_reference or "").strip()
    if payment_method == "CASH":
        transaction_reference = ""
    elif payment_method == "UPI" and (
        not transaction_reference
        or len(transaction_reference) > SellerPayment._meta.get_field("transaction_reference").max_length
    ):
        return SellerPaymentResult(SELLER_PAYMENT_INELIGIBLE)

    try:
        pickup = PickupRequest.objects.select_for_update().get(
            collection__collection_id=collection_id,
        )
    except (PickupRequest.DoesNotExist, ValueError, TypeError):
        return SellerPaymentResult(SELLER_PAYMENT_NOT_FOUND)

    if pickup.assigned_driver_id != driver_id:
        return SellerPaymentResult(SELLER_PAYMENT_NOT_FOUND)
    if not driver or driver.role != "DRIVER" or driver.status != "ACTIVE" or driver.is_staff:
        return SellerPaymentResult(SELLER_PAYMENT_INELIGIBLE)

    try:
        collection = Collection.objects.select_for_update().get(
            pk=collection_id, request_id=pickup.pk
        )
    except Collection.DoesNotExist:
        return SellerPaymentResult(SELLER_PAYMENT_NOT_FOUND)
    if collection.driver_id != driver_id:
        return SellerPaymentResult(SELLER_PAYMENT_INELIGIBLE, collection.pk)

    if pickup.request_status != "COMPLETED" or collection.collection_status != "WAREHOUSE_PENDING":
        return SellerPaymentResult(SELLER_PAYMENT_STALE, collection.pk)
    if (
        collection.warehouse_verification_status not in ("PENDING", "VERIFIED")
        or collection.seller_offer_status != "ACCEPTED"
        or not _has_valid_offer_snapshots(collection, pickup)
        or collection.total_amount is None
        or not collection.total_amount.is_finite()
        or collection.total_amount <= 0
    ):
        return SellerPaymentResult(SELLER_PAYMENT_INELIGIBLE, collection.pk)

    existing = SellerPayment.objects.filter(collection=collection).first()
    if existing:
        return SellerPaymentResult(SELLER_PAYMENT_DUPLICATE, existing.pk)

    try:
        with transaction.atomic():
            payment = SellerPayment.objects.create(
                collection=collection,
                seller=pickup.seller,
                amount=collection.total_amount,
                payment_method=payment_method,
                transaction_reference=transaction_reference,
                payment_status="PENDING_SELLER_CONFIRMATION",
                submitted_by=driver,
                submitted_at=timezone.now(),
            )
    except IntegrityError:
        existing = SellerPayment.objects.filter(collection=collection).first()
        return SellerPaymentResult(
            SELLER_PAYMENT_DUPLICATE if existing else SELLER_PAYMENT_STALE,
            existing.pk if existing else None,
        )
    notify_user_after_commit(
        payment.seller_id,
        f"Money to receive: driver {driver.name} recorded {format_inr(payment.amount)} "
        f"for pickup request #{pickup.pk}. Please confirm receipt or report a problem.",
        "PAYMENT",
    )
    return SellerPaymentResult(SELLER_PAYMENT_RECORDED, payment.pk)


@transaction.atomic
def confirm_seller_payment_received(payment_id, seller_id):
    """Record the seller's own confirmation that the submitted amount arrived."""
    User = get_user_model()
    seller = User.objects.filter(
        pk=seller_id, role="SELLER", status="ACTIVE", is_staff=False
    ).first()
    if seller is None:
        return SellerPaymentVerificationResult(SELLER_PAYMENT_CONFIRM_UNAUTHORIZED)
    locked = _lock_seller_payment_context(payment_id, seller_id=seller_id)
    if locked is None:
        return SellerPaymentVerificationResult(SELLER_PAYMENT_CONFIRM_NOT_FOUND)
    pickup, collection, payment = locked
    if payment.payment_status != "PENDING_SELLER_CONFIRMATION":
        return SellerPaymentVerificationResult(SELLER_PAYMENT_CONFIRM_STALE, payment.pk)
    if not _add_collection_to_inventory(collection, pickup):
        return SellerPaymentVerificationResult(SELLER_PAYMENT_VERIFY_INVENTORY_FAILED, payment.pk)
    now = timezone.now()
    payment.payment_status = "PAID"
    payment.payment_date = now
    payment.seller_confirmed_at = now
    payment.save(update_fields=("payment_status", "payment_date", "seller_confirmed_at"))
    notify_driver_after_commit(
        payment.collection.driver_id,
        f"The seller confirmed receipt of payment for pickup request #{payment.collection.request_id}.",
        "PAYMENT",
    )
    notify_admins_after_commit(
        "waste_collection.change_sellerpayment",
        f"Seller confirmed payment #{payment.pk} for pickup request #{payment.collection.request_id}.",
        "PAYMENT",
    )
    return SellerPaymentVerificationResult(SELLER_PAYMENT_CONFIRMED, payment.pk)


@transaction.atomic
def reconcile_paid_collection_inventory(payment_id):
    """Repair a paid collection whose inventory batch was not created historically.

    This deliberately requires a persisted successful payment and an explicit
    seller or admin confirmation timestamp. It uses the same locked, idempotent
    inventory creation path as payment confirmation.
    """
    locked = _lock_seller_payment_context(payment_id)
    if locked is None:
        return False
    pickup, collection, payment = locked
    if (
        payment.payment_status != "PAID"
        or not (payment.seller_confirmed_at or payment.verified_at)
        or payment.seller_id != pickup.seller_id
        or payment.amount != collection.total_amount
    ):
        return False
    return _add_collection_to_inventory(collection, pickup)


@transaction.atomic
def dispute_seller_payment(payment_id, seller_id, reason):
    """Flag an unconfirmed payment for admin review without treating it as paid."""
    reason = reason.strip() if isinstance(reason, str) else ""
    if not reason:
        return SellerPaymentVerificationResult(SELLER_PAYMENT_VERIFY_INVALID)
    User = get_user_model()
    seller = User.objects.filter(
        pk=seller_id, role="SELLER", status="ACTIVE", is_staff=False
    ).first()
    if seller is None:
        return SellerPaymentVerificationResult(SELLER_PAYMENT_CONFIRM_UNAUTHORIZED)
    try:
        payment = SellerPayment.objects.select_for_update().select_related(
            "collection__driver", "collection__request"
        ).get(pk=payment_id, seller_id=seller_id, collection__request__seller_id=seller_id)
    except (SellerPayment.DoesNotExist, ValueError, TypeError):
        return SellerPaymentVerificationResult(SELLER_PAYMENT_CONFIRM_NOT_FOUND)
    if payment.payment_status != "PENDING_SELLER_CONFIRMATION":
        return SellerPaymentVerificationResult(SELLER_PAYMENT_CONFIRM_STALE, payment.pk)
    payment.payment_status = "DISPUTED"
    payment.remarks = reason
    payment.save(update_fields=("payment_status", "remarks"))
    notify_admins_after_commit(
        "waste_collection.change_sellerpayment",
        f"Seller disputed payment #{payment.pk} for pickup request #{payment.collection.request_id}.",
        "PAYMENT",
    )
    notify_driver_after_commit(
        payment.collection.driver_id,
        f"The seller reported a problem with payment for pickup request #{payment.collection.request_id}. Admin review is required.",
        "PAYMENT",
    )
    return SellerPaymentVerificationResult(SELLER_PAYMENT_DISPUTED, payment.pk)


@transaction.atomic
def verify_seller_payment(payment_id, admin_id, outcome):
    """Apply an audited admin decision to a pending seller payment."""
    if outcome not in ("PAID", "FAILED"):
        return SellerPaymentVerificationResult(SELLER_PAYMENT_VERIFY_INVALID)
    User = get_user_model()
    admin_user = User.objects.filter(pk=admin_id).first()
    if (
        not admin_user
        or admin_user.role != "ADMIN"
        or admin_user.status != "ACTIVE"
        or not admin_user.is_staff
        or not admin_user.has_perm("waste_collection.change_sellerpayment")
    ):
        return SellerPaymentVerificationResult(SELLER_PAYMENT_VERIFY_UNAUTHORIZED)
    locked = _lock_seller_payment_context(payment_id)
    if locked is None:
        return SellerPaymentVerificationResult(SELLER_PAYMENT_VERIFY_NOT_FOUND)
    pickup, collection, payment = locked
    if payment.payment_status not in ("PENDING_SELLER_CONFIRMATION", "DISPUTED"):
        return SellerPaymentVerificationResult(SELLER_PAYMENT_VERIFY_STALE, payment.pk)

    if outcome == "PAID" and not _add_collection_to_inventory(collection, pickup):
        return SellerPaymentVerificationResult(SELLER_PAYMENT_VERIFY_INVENTORY_FAILED, payment.pk)

    now = timezone.now()
    payment.payment_status = outcome
    payment.payment_date = now if outcome == "PAID" else None
    payment.verified_by = admin_user
    payment.verified_at = now
    payment.save(update_fields=("payment_status", "payment_date", "verified_by", "verified_at"))
    return SellerPaymentVerificationResult(
        SELLER_PAYMENT_VERIFIED_PAID if outcome == "PAID" else SELLER_PAYMENT_VERIFIED_FAILED,
        payment.pk,
    )


def _lock_seller_payment_context(payment_id, seller_id=None):
    """Lock pickup, collection, then payment in the same order as warehouse review."""
    payments = SellerPayment.objects.filter(pk=payment_id)
    if seller_id is not None:
        payments = payments.filter(
            seller_id=seller_id,
            collection__request__seller_id=seller_id,
        )
    try:
        references = payments.values("collection_id", "collection__request_id").first()
        if references is None:
            return None
        pickup = PickupRequest.objects.select_for_update().get(
            pk=references["collection__request_id"]
        )
        collection = Collection.objects.select_for_update().get(
            pk=references["collection_id"], request_id=pickup.pk
        )
        payment = payments.select_for_update().get(pk=payment_id)
    except (PickupRequest.DoesNotExist, Collection.DoesNotExist, SellerPayment.DoesNotExist,
            ValueError, TypeError):
        return None
    return pickup, collection, payment


def _add_collection_to_inventory(collection, pickup):
    """Create one inventory batch and expose it to catalogue queries atomically."""
    if (
        pickup.request_status != "COMPLETED"
        or collection.seller_offer_status != "ACCEPTED"
        or not _has_valid_offer_snapshots(collection, pickup)
    ):
        return False

    try:
        with transaction.atomic():
            Inventory.objects.get_or_create(
                collection_id=collection.pk,
                defaults={
                    "rate_id": collection.rate_id,
                    "available_quantity": collection.actual_weight,
                },
            )
            collection.warehouse_verification_status = "VERIFIED"
            collection.collection_status = "COMPLETED"
            collection.save(update_fields=(
                "warehouse_verification_status",
                "collection_status",
            ))
    except DatabaseError:
        return False
    return True


def _has_valid_offer_snapshots(collection, pickup):
    """Validate a generated offer using its stored seller-facing price snapshots."""
    if (
        collection.rate_id is None
        or collection.actual_weight is None
        or not collection.actual_weight.is_finite()
        or collection.actual_weight <= 0
        or collection.purchase_rate is None
        or not collection.purchase_rate.is_finite()
        or collection.total_amount is None
        or not collection.total_amount.is_finite()
        or not collection.quality_grade
        or collection.quality_grade == "REJECTED"
    ):
        return False

    valid_grades = {grade for grade, _label in MaterialRate.QUALITY_CHOICES}
    if collection.quality_grade not in valid_grades:
        return False

    rate = collection.rate
    if (
        rate.material_id != pickup.material_id
        or rate.quality_grade != collection.quality_grade
    ):
        return False

    expected_total = (collection.actual_weight * collection.purchase_rate).quantize(
        Decimal("0.01"), rounding=ROUND_HALF_UP
    )
    return collection.total_amount == expected_total


@transaction.atomic
def decide_seller_offer(request_id, seller_id, decision):
    """Apply one seller decision to an eligible offer, locking pickup then collection."""
    if decision not in ("ACCEPTED", "DECLINED"):
        return OfferDecisionResult(OFFER_DECISION_INELIGIBLE)

    try:
        pickup = PickupRequest.objects.select_for_update().get(
            request_id=request_id, seller_id=seller_id
        )
    except (PickupRequest.DoesNotExist, ValueError, TypeError):
        return OfferDecisionResult(OFFER_DECISION_NOT_FOUND)

    try:
        collection = Collection.objects.select_for_update().get(request_id=pickup.pk)
    except Collection.DoesNotExist:
        return OfferDecisionResult(OFFER_DECISION_INELIGIBLE)

    if pickup.request_status != "IN_PROGRESS":
        return OfferDecisionResult(OFFER_DECISION_STALE, collection.pk)
    if (
        collection.seller_offer_status != "PENDING"
        or collection.collection_status != "OFFER_PENDING"
    ):
        return OfferDecisionResult(OFFER_DECISION_STALE, collection.pk)
    if not _has_valid_offer_snapshots(collection, pickup):
        return OfferDecisionResult(OFFER_DECISION_INELIGIBLE, collection.pk)

    collection.seller_offer_status = decision
    collection.collection_status = decision
    collection.save(update_fields=("seller_offer_status", "collection_status"))
    if decision == "DECLINED":
        pickup.request_status = "REJECTED"
        pickup.save(update_fields=("request_status",))

    return OfferDecisionResult(
        OFFER_DECISION_ACCEPTED if decision == "ACCEPTED" else OFFER_DECISION_DECLINED,
        collection.pk,
    )


@transaction.atomic
def confirm_physical_collection(request_id, driver_id):
    """Confirm an accepted offer's physical collection, locking pickup then collection."""
    try:
        pickup = PickupRequest.objects.select_for_update().get(request_id=request_id)
    except (PickupRequest.DoesNotExist, ValueError, TypeError):
        return CollectionConfirmationResult(COLLECTION_CONFIRMATION_NOT_FOUND)
    if pickup.assigned_driver_id != driver_id:
        return CollectionConfirmationResult(COLLECTION_CONFIRMATION_NOT_FOUND)

    if pickup.request_status != "IN_PROGRESS":
        return CollectionConfirmationResult(COLLECTION_CONFIRMATION_STALE)

    try:
        collection = Collection.objects.select_for_update().get(request_id=pickup.pk)
    except Collection.DoesNotExist:
        return CollectionConfirmationResult(COLLECTION_CONFIRMATION_STALE)
    if collection.driver_id != driver_id:
        return CollectionConfirmationResult(COLLECTION_CONFIRMATION_STALE, collection.pk)

    if (
        collection.seller_offer_status != "ACCEPTED"
        or collection.collection_status != "ACCEPTED"
        or not _has_valid_offer_snapshots(collection, pickup)
    ):
        return CollectionConfirmationResult(COLLECTION_CONFIRMATION_STALE, collection.pk)

    collection.collection_status = "COLLECTED"
    collection.collection_date = (
        timezone.localdate()
        if Collection._meta.get_field("collection_date").get_internal_type() == "DateField"
        else timezone.now()
    )
    collection.collection_status = "WAREHOUSE_PENDING"
    collection.save(update_fields=("collection_status", "collection_date"))

    pickup.request_status = "COMPLETED"
    pickup.save(update_fields=("request_status",))
    return CollectionConfirmationResult(COLLECTION_CONFIRMATION_CONFIRMED, collection.pk)


@transaction.atomic
def generate_seller_offer(collection_or_id):
    """Generate an offer only when an inspected collection has one matching active rate."""
    collection_id = getattr(collection_or_id, "pk", collection_or_id)
    if collection_id is None:
        return OfferGenerationResult(OFFER_INELIGIBLE)

    try:
        collection = (
            Collection.objects.select_for_update()
            .select_related("request__material")
            .get(pk=collection_id)
        )
    except (Collection.DoesNotExist, ValueError, TypeError):
        return OfferGenerationResult(OFFER_INELIGIBLE)

    if (
        collection.collection_status != "INSPECTED"
        or collection.request.request_status != "IN_PROGRESS"
        or collection.seller_offer_status != "PENDING"
        or collection.rate_id is not None
        or collection.purchase_rate is not None
        or collection.total_amount is not None
        or collection.actual_weight is None
        or collection.actual_weight <= 0
        or not collection.quality_grade
    ):
        return OfferGenerationResult(OFFER_INELIGIBLE, collection_id=collection.pk)

    if collection.quality_grade == "REJECTED":
        collection.collection_status = "REJECTED"
        collection.save(update_fields=("collection_status",))
        return OfferGenerationResult(OFFER_REJECTED_GRADE, collection_id=collection.pk)

    valid_grades = {grade for grade, _label in MaterialRate.QUALITY_CHOICES}
    if collection.quality_grade not in valid_grades:
        return OfferGenerationResult(OFFER_INELIGIBLE, collection_id=collection.pk)

    material_id = collection.request.material_id
    if material_id is None:
        return OfferGenerationResult(OFFER_INELIGIBLE, collection_id=collection.pk)

    matching_rates = list(
        MaterialRate.objects.select_for_update().filter(
            material_id=material_id,
            quality_grade=collection.quality_grade,
            status="ACTIVE",
        )
    )
    if not matching_rates:
        return OfferGenerationResult(
            OFFER_MISSING_RATE, collection_id=collection.pk, matching_rate_count=0
        )
    if len(matching_rates) != 1:
        return OfferGenerationResult(
            OFFER_AMBIGUOUS_RATE,
            collection_id=collection.pk,
            matching_rate_count=len(matching_rates),
        )

    rate = matching_rates[0]
    if (
        rate.purchase_rate is None
        or not rate.purchase_rate.is_finite()
        or rate.purchase_rate <= 0
    ):
        return OfferGenerationResult(
            OFFER_INVALID_RATE,
            collection_id=collection.pk,
            rate_id=rate.pk,
            matching_rate_count=1,
        )
    total_amount = (collection.actual_weight * rate.purchase_rate).quantize(
        Decimal("0.01"), rounding=ROUND_HALF_UP
    )
    amount_field = Collection._meta.get_field("total_amount")
    maximum_amount = (
        Decimal(10) ** (amount_field.max_digits - amount_field.decimal_places)
        - Decimal(1).scaleb(-amount_field.decimal_places)
    )
    if abs(total_amount) > maximum_amount:
        return OfferGenerationResult(
            OFFER_AMOUNT_OVERFLOW,
            collection_id=collection.pk,
            rate_id=rate.pk,
            matching_rate_count=1,
        )

    collection.rate = rate
    collection.purchase_rate = rate.purchase_rate
    collection.total_amount = total_amount
    collection.seller_offer_status = "PENDING"
    collection.collection_status = "OFFER_PENDING"
    collection.save(
        update_fields=(
            "rate",
            "purchase_rate",
            "total_amount",
            "seller_offer_status",
            "collection_status",
        )
    )
    notify_user_after_commit(
        collection.request.seller_id,
        "Your waste inspection is complete. "
        f"{collection.request.material.material_name}, Grade {collection.quality_grade}: "
        f"{format_inr(collection.purchase_rate)}/kg for {format_quantity(collection.actual_weight)} kg, "
        f"total {format_inr(collection.total_amount)}. Review pickup request #{collection.request_id}.",
        "PICKUP",
        target_url=reverse("seller_pickup_detail", args=(collection.request_id,)),
        title=f"New offer: {collection.request.material.material_name}",
    )
    return OfferGenerationResult(
        OFFER_GENERATED,
        collection_id=collection.pk,
        rate_id=rate.pk,
        matching_rate_count=1,
    )

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import hmac
import hashlib

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.urls import reverse
from django.utils import timezone

from inventory.models import Inventory
from interactions.services import notify_buyer_organization_after_commit, notify_driver_after_commit

from .models import BuyerOrder, BuyerOrderInventoryAllocation, BuyerPayment, Delivery, RazorpayWebhookEvent
from .services import _ensure_order_invoice, _finalize_inventory_after_buyer_payment


RZP_READY = "ready"
RZP_PAID = "paid"
RZP_PENDING = "pending"
RZP_FAILED = "failed"
RZP_UNAVAILABLE = "unavailable"
RZP_INVALID = "invalid"
RZP_UNAUTHORIZED = "unauthorized"
RZP_STALE = "stale"
RZP_DUPLICATE = "duplicate"


class RazorpayUnavailable(Exception):
    pass


@dataclass(frozen=True)
class RazorpayResult:
    outcome: str
    payment_id: int | None = None
    gateway_order_id: str = ""
    amount_paise: int | None = None
    method: str = ""


def amount_to_paise(amount):
    try:
        value = amount if isinstance(amount, Decimal) else Decimal(str(amount))
        if not value.is_finite() or value <= 0 or value != value.quantize(Decimal("0.01")):
            return None
        paise = value * 100
        if paise != paise.to_integral_value() or paise > 999999999999:
            return None
        return int(paise)
    except (InvalidOperation, TypeError, ValueError):
        return None


def razorpay_is_configured():
    key_id = getattr(settings, "RAZORPAY_KEY_ID", None)
    key_secret = getattr(settings, "RAZORPAY_KEY_SECRET", None)
    return bool(
        getattr(settings, "RAZORPAY_TEST_MODE", False)
        and isinstance(key_id, str) and key_id.startswith("rzp_test_")
        and isinstance(key_secret, str) and key_secret.strip()
    )


def razorpay_webhook_is_configured():
    secret = getattr(settings, "RAZORPAY_WEBHOOK_SECRET", None)
    return isinstance(secret, str) and bool(secret.strip())


def _client():
    if not razorpay_is_configured():
        raise RazorpayUnavailable("Razorpay Test Mode credentials are not configured.")
    try:
        import razorpay
    except ImportError as error:
        raise RazorpayUnavailable("Razorpay SDK is unavailable.") from error
    client = razorpay.Client(auth=(settings.RAZORPAY_KEY_ID, settings.RAZORPAY_KEY_SECRET))
    client.set_app_details({"title": "Bin2Buyer", "version": "1.0"})
    return client


def _final_payable_amount(order, delivery):
    if (order.order_status != "DELIVERED" or delivery is None
            or delivery.delivery_status != "DELIVERED"
            or delivery.buyer_confirmation != "ACCEPTED"
            or delivery.delivered_quantity is None
            or order.selling_rate is None or order.selling_rate <= 0):
        return None
    try:
        calculated = (delivery.delivered_quantity * order.selling_rate).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP,
        )
    except (InvalidOperation, TypeError, ValueError):
        return None
    if order.total_amount != calculated or amount_to_paise(calculated) is None:
        return None
    return calculated


def _remote_order_create(client, amount_paise, receipt, local_order_id, payment_id):
    return client.order.create({
        "amount": amount_paise,
        "currency": "INR",
        "receipt": receipt,
        "partial_payment": False,
        "notes": {
            "buyer_order_id": str(local_order_id),
            "buyer_payment_id": str(payment_id),
        },
    })


@transaction.atomic
def create_razorpay_order(order_id, buyer_id):
    User = get_user_model()
    buyer = User.objects.filter(
        pk=buyer_id, status="ACTIVE", role__in=("BUYER_ADMIN", "BUYER_MANAGER"), is_staff=False,
    ).first()
    if buyer is None:
        return RazorpayResult(RZP_UNAUTHORIZED)
    if not razorpay_is_configured():
        return RazorpayResult(RZP_UNAVAILABLE)

    try:
        order = BuyerOrder.objects.select_for_update().select_related("organization").get(pk=order_id)
        delivery = Delivery.objects.select_for_update().filter(order=order).first()
    except (BuyerOrder.DoesNotExist, ValueError, TypeError):
        return RazorpayResult(RZP_STALE)
    if buyer.organization_id != order.organization_id:
        return RazorpayResult(RZP_UNAUTHORIZED)

    amount = _final_payable_amount(order, delivery)
    if amount is None:
        return RazorpayResult(RZP_STALE)
    amount_paise = amount_to_paise(amount)

    paid = order.payments.filter(payment_status="PAID").first()
    if paid:
        return RazorpayResult(RZP_PAID, paid.pk, paid.razorpay_order_id, amount_paise)

    active = order.payments.filter(payment_status__in=(
        "PENDING", "PENDING_BUYER_CONFIRMATION", "DISPUTED",
    )).order_by("-payment_id").first()
    if active:
        if active.payment_method != "RAZORPAY":
            return RazorpayResult(RZP_STALE, active.pk)
        if active.amount != amount or active.currency != "INR":
            return RazorpayResult(RZP_STALE, active.pk)
        if active.razorpay_order_id:
            return RazorpayResult(RZP_READY, active.pk, active.razorpay_order_id, amount_paise)
        return RazorpayResult(RZP_PENDING, active.pk, amount_paise=amount_paise)

    payment = BuyerPayment.objects.create(
        order=order,
        organization=order.organization,
        paid_by=buyer,
        collected_by=order.assigned_driver,
        submitted_at=timezone.now(),
        amount=amount,
        payment_method="RAZORPAY",
        currency="INR",
        payment_status="PENDING",
    )
    try:
        client = _client()
        gateway_order = _remote_order_create(
            client, amount_paise, f"B2B-PAY-{payment.pk}", order.pk, payment.pk,
        )
        gateway_order_id = str(gateway_order.get("id", ""))
        remote_amount = gateway_order.get("amount")
        remote_currency = gateway_order.get("currency")
        if (not gateway_order_id or remote_amount != amount_paise or remote_currency != "INR"):
            raise RazorpayUnavailable("Razorpay returned an invalid order response.")
    except Exception:
        payment.payment_status = "FAILED"
        payment.remarks = "Razorpay order creation could not be confirmed. Retry payment from the order page."
        payment.save(update_fields=("payment_status", "remarks"))
        return RazorpayResult(RZP_UNAVAILABLE, payment.pk)

    payment.razorpay_order_id = gateway_order_id
    payment.save(update_fields=("razorpay_order_id",))
    return RazorpayResult(RZP_READY, payment.pk, gateway_order_id, amount_paise)


def _gateway_payment_matches(payment, gateway_order_id, entity):
    try:
        amount = int(entity.get("amount"))
    except (TypeError, ValueError):
        return False
    return (
        gateway_order_id == payment.razorpay_order_id
        and entity.get("order_id") == payment.razorpay_order_id
        and amount == amount_to_paise(payment.amount)
        and entity.get("currency") == "INR"
    )


def _lock_gateway_payment(payment_id):
    try:
        reference = BuyerPayment.objects.only("order_id").get(pk=payment_id)
        snapshot = BuyerOrder.objects.only("pk", "rate_id").get(pk=reference.order_id)
    except (BuyerPayment.DoesNotExist, BuyerOrder.DoesNotExist, ValueError, TypeError):
        return None
    inventories = list(
        Inventory.objects.filter(rate_id=snapshot.rate_id).order_by("inventory_id").select_for_update()
    )
    try:
        order = BuyerOrder.objects.select_for_update().get(pk=reference.order_id)
        payment = BuyerPayment.objects.select_for_update().get(pk=payment_id, order=order)
        delivery = Delivery.objects.select_for_update().filter(order=order).first()
    except (BuyerPayment.DoesNotExist, BuyerOrder.DoesNotExist, ValueError, TypeError):
        return None
    return order, delivery, payment, inventories


@transaction.atomic
def _store_gateway_payment_state(payment_id, gateway_order_id, entity, *, signature_verified):
    locked = _lock_gateway_payment(payment_id)
    if locked is None:
        return RazorpayResult(RZP_STALE)
    order, delivery, payment, inventories = locked
    if (payment.payment_method != "RAZORPAY"
            or not _gateway_payment_matches(payment, gateway_order_id, entity)):
        return RazorpayResult(RZP_INVALID, payment.pk)
    gateway_payment_id = str(entity.get("id", ""))
    if not gateway_payment_id:
        return RazorpayResult(RZP_INVALID, payment.pk)
    if BuyerPayment.objects.filter(razorpay_payment_id=gateway_payment_id).exclude(pk=payment.pk).exists():
        return RazorpayResult(RZP_DUPLICATE, payment.pk)
    state = entity.get("status")
    captured = entity.get("captured") is True or state == "captured"
    now = timezone.now()

    if payment.payment_status == "PAID":
        if payment.razorpay_payment_id == gateway_payment_id:
            if signature_verified and not payment.signature_verified:
                payment.signature_verified = True
                payment.save(update_fields=("signature_verified",))
            return RazorpayResult(RZP_PAID, payment.pk, payment.razorpay_order_id,
                                  amount_to_paise(payment.amount), payment.razorpay_method)
        return RazorpayResult(RZP_DUPLICATE, payment.pk)

    if captured:
        other_paid = BuyerPayment.objects.filter(order=order, payment_status="PAID").exclude(pk=payment.pk).exists()
        if other_paid:
            return RazorpayResult(RZP_DUPLICATE, payment.pk)
        allocations = list(
            BuyerOrderInventoryAllocation.objects.select_for_update()
            .filter(order=order).order_by("allocation_id")
        )
        inventory_by_id = {inventory.pk: inventory for inventory in inventories}
        if not _finalize_inventory_after_buyer_payment(
            order, delivery, allocations, inventory_by_id, now,
        ):
            return RazorpayResult(RZP_INVALID, payment.pk)
        payment.payment_status = "PAID"
        payment.payment_date = now
        payment.verified_at = now
        payment.razorpay_payment_id = gateway_payment_id
        payment.transaction_reference = gateway_payment_id
        payment.razorpay_method = str(entity.get("method", ""))[:40]
        payment.signature_verified = payment.signature_verified or signature_verified
        payment.remarks = "Razorpay payment captured and verified."
        payment.save(update_fields=(
            "payment_status", "payment_date", "verified_at", "razorpay_payment_id",
            "transaction_reference", "razorpay_method", "signature_verified", "remarks",
        ))
        _ensure_order_invoice(order, now)
        notice = f"Razorpay payment for order #{order.pk} is captured and confirmed."
        notify_buyer_organization_after_commit(
            payment.organization_id, notice, "PAYMENT",
            target_url=reverse("buyer-order-detail", args=(order.pk,)),
            title=f"Payment completed for order #{order.pk}",
        )
        if payment.collected_by_id:
            notify_driver_after_commit(
                payment.collected_by_id, notice, "PAYMENT",
                target_url=reverse("driver-delivery-detail", args=(order.pk,)),
                title=f"Buyer payment completed for order #{order.pk}",
            )
        return RazorpayResult(RZP_PAID, payment.pk, payment.razorpay_order_id,
                              amount_to_paise(payment.amount), payment.razorpay_method)

    if state == "failed":
        payment.payment_status = "FAILED"
        payment.payment_date = None
        payment.verified_at = now
        payment.razorpay_payment_id = gateway_payment_id
        payment.transaction_reference = gateway_payment_id
        payment.razorpay_method = str(entity.get("method", ""))[:40]
        payment.signature_verified = payment.signature_verified or signature_verified
        payment.remarks = "Razorpay reported that this payment attempt failed."
        payment.save(update_fields=(
            "payment_status", "payment_date", "verified_at", "razorpay_payment_id",
            "transaction_reference", "razorpay_method", "signature_verified", "remarks",
        ))
        return RazorpayResult(RZP_FAILED, payment.pk, payment.razorpay_order_id,
                              amount_to_paise(payment.amount), payment.razorpay_method)

    payment.razorpay_payment_id = gateway_payment_id
    payment.transaction_reference = gateway_payment_id
    payment.razorpay_method = str(entity.get("method", ""))[:40]
    payment.signature_verified = payment.signature_verified or signature_verified
    payment.save(update_fields=(
        "razorpay_payment_id", "transaction_reference", "razorpay_method", "signature_verified",
    ))
    return RazorpayResult(RZP_PENDING, payment.pk, payment.razorpay_order_id,
                          amount_to_paise(payment.amount), payment.razorpay_method)


def verify_checkout_payment(payment_id, buyer_id, gateway_order_id, gateway_payment_id, signature):
    User = get_user_model()
    buyer = User.objects.filter(
        pk=buyer_id, status="ACTIVE", role__in=("BUYER_ADMIN", "BUYER_MANAGER"), is_staff=False,
    ).first()
    if buyer is None:
        return RazorpayResult(RZP_UNAUTHORIZED)
    if not all(isinstance(value, str) and value for value in (
        gateway_order_id, gateway_payment_id, signature,
    )):
        return RazorpayResult(RZP_INVALID)
    try:
        payment = BuyerPayment.objects.select_related("order").get(pk=payment_id)
    except (BuyerPayment.DoesNotExist, ValueError, TypeError):
        return RazorpayResult(RZP_STALE)
    if payment.organization_id != buyer.organization_id:
        return RazorpayResult(RZP_UNAUTHORIZED)
    if (payment.payment_method != "RAZORPAY"
            or payment.razorpay_order_id != gateway_order_id
            or payment.payment_status not in ("PENDING", "FAILED", "PAID")):
        return RazorpayResult(RZP_INVALID, payment.pk)
    try:
        client = _client()
        client.utility.verify_payment_signature({
            "razorpay_order_id": payment.razorpay_order_id,
            "razorpay_payment_id": gateway_payment_id,
            "razorpay_signature": signature,
        })
        entity = client.payment.fetch(gateway_payment_id)
        return _store_gateway_payment_state(
            payment.pk, payment.razorpay_order_id, dict(entity), signature_verified=True,
        )
    except RazorpayUnavailable:
        return RazorpayResult(RZP_UNAVAILABLE, payment.pk)
    except Exception:
        return RazorpayResult(RZP_INVALID, payment.pk)


def verify_webhook_signature(raw_body, signature):
    secret = getattr(settings, "RAZORPAY_WEBHOOK_SECRET", None)
    if not isinstance(secret, str) or not secret.strip() or not isinstance(signature, str) or not signature:
        return False
    expected = hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature)


def fetch_captured_payment_for_order(gateway_order_id):
    """Resolve order.paid notifications to the provider's captured payment."""
    try:
        response = _client().order.payments(gateway_order_id)
        payments = response.get("items", [])
    except Exception as error:
        raise RazorpayUnavailable("Razorpay payment status is temporarily unavailable.") from error
    for payment in payments:
        if (payment.get("order_id") == gateway_order_id
                and (payment.get("captured") is True or payment.get("status") == "captured")):
            return dict(payment)
    return None


@transaction.atomic
def process_razorpay_webhook(event_id, event_type, entity):
    if event_type not in ("payment.captured", "payment.failed", "order.paid"):
        return RazorpayResult(RZP_STALE)
    event, created = RazorpayWebhookEvent.objects.get_or_create(
        event_id=event_id,
        defaults={"event_type": event_type},
    )
    if not created:
        return RazorpayResult(RZP_DUPLICATE, event.payment_id)

    gateway_order_id = entity.get("order_id")
    gateway_payment_id = entity.get("id")
    if not isinstance(gateway_order_id, str) or not gateway_order_id:
        return RazorpayResult(RZP_INVALID)
    payment = BuyerPayment.objects.filter(
        razorpay_order_id=gateway_order_id, payment_method="RAZORPAY",
    ).order_by("-payment_id").first()
    if payment is None:
        return RazorpayResult(RZP_STALE)
    event.payment = payment
    event.save(update_fields=("payment",))
    if not _gateway_payment_matches(payment, gateway_order_id, entity):
        return RazorpayResult(RZP_INVALID, payment.pk)
    if event_type in ("payment.captured", "order.paid"):
        if entity.get("status") != "captured" and entity.get("captured") is not True:
            return RazorpayResult(RZP_INVALID, payment.pk)
    elif entity.get("status") != "failed":
        return RazorpayResult(RZP_INVALID, payment.pk)
    return _store_gateway_payment_state(
        payment.pk, gateway_order_id, entity, signature_verified=True,
    )

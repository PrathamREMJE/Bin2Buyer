from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP

from django.db import transaction

from materials.models import MaterialRate
from .models import Collection


OFFER_GENERATED = "generated"
OFFER_MISSING_RATE = "missing_rate"
OFFER_AMBIGUOUS_RATE = "ambiguous_rate"
OFFER_REJECTED_GRADE = "rejected_grade"
OFFER_INELIGIBLE = "ineligible"
OFFER_AMOUNT_OVERFLOW = "amount_overflow"


@dataclass(frozen=True)
class OfferGenerationResult:
    outcome: str
    collection_id: int | None = None
    rate_id: int | None = None
    matching_rate_count: int = 0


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
    return OfferGenerationResult(
        OFFER_GENERATED,
        collection_id=collection.pk,
        rate_id=rate.pk,
        matching_rate_count=1,
    )

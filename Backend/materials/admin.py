from django import forms
from django.contrib import admin
from django.core.exceptions import ValidationError
from django.db.models import Q

from .models import Material, MaterialRate


class MaterialRateAdminForm(forms.ModelForm):
    class Meta:
        model = MaterialRate
        fields = "__all__"

    def clean(self):
        cleaned_data = super().clean()
        material = cleaned_data.get("material")
        quality_grade = cleaned_data.get("quality_grade")
        status = cleaned_data.get("status")

        if material and quality_grade and status == "ACTIVE":
            duplicates = MaterialRate.objects.filter(
                material=material,
                quality_grade=quality_grade,
                status="ACTIVE",
            )
            if self.instance.pk:
                duplicates = duplicates.exclude(pk=self.instance.pk)
            if duplicates.exists():
                self.add_error(
                    None,
                    ValidationError(
                        "An active rate already exists for this material and grade. "
                        "Deactivate that rate before creating or activating a replacement."
                    ),
                )
        return cleaned_data


@admin.register(Material)
class MaterialAdmin(admin.ModelAdmin):
    list_display = (
        "material_id",
        "material_name",
        "category",
        "status",
        "created_at",
    )

    list_filter = ("category", "status")
    search_fields = ("material_name", "category", "description")
    readonly_fields = ("created_at",)


@admin.register(MaterialRate)
class MaterialRateAdmin(admin.ModelAdmin):
    form = MaterialRateAdminForm

    list_display = (
        "rate_id",
        "material",
        "quality_grade",
        "age_band",
        "quality_criteria_summary",
        "purchase_rate",
        "selling_rate",
        "status",
        "created_at",
        "updated_at",
    )
    list_filter = (
        "material",
        "quality_grade",
        "status",
    )
    search_fields = (
        "material__material_name",
        "age_band",
        "quality_criteria",
    )
    list_select_related = ("material",)
    list_editable = ("status",)
    readonly_fields = ("created_at", "updated_at")

    historical_rate_fields = (
        "material",
        "quality_grade",
        "age_band",
        "quality_criteria",
        "purchase_rate",
        "selling_rate",
    )

    def get_readonly_fields(self, request, obj=None):
        readonly_fields = list(super().get_readonly_fields(request, obj))
        if obj is not None and self._has_offer_history(obj):
            readonly_fields.extend(self.historical_rate_fields)
        return tuple(dict.fromkeys(readonly_fields))

    @staticmethod
    def _has_offer_history(rate):
        return rate.collections.filter(
            Q(collection_status__in=(
                "OFFER_PENDING",
                "ACCEPTED",
                "DECLINED",
                "COLLECTED",
                "WAREHOUSE_PENDING",
                "COMPLETED",
            ))
            | Q(seller_offer_status__in=("ACCEPTED", "DECLINED"))
            | Q(purchase_rate__isnull=False)
            | Q(total_amount__isnull=False)
        ).exists()

    @admin.display(description="Quality criteria")
    def quality_criteria_summary(self, obj):
        if len(obj.quality_criteria) <= 60:
            return obj.quality_criteria
        return f"{obj.quality_criteria[:57]}..."

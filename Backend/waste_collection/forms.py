from django import forms
from django.utils import timezone

from materials.models import Material
from materials.models import MaterialRate
from .models import Collection, PickupRequest, SellerPayment


MAX_WASTE_PHOTO_SIZE = 5 * 1024 * 1024


class LimitedImageField(forms.ImageField):
    def clean(self, data, initial=None):
        if data and data.size > MAX_WASTE_PHOTO_SIZE:
            raise forms.ValidationError("Image must be 5 MB or smaller.")
        return super().clean(data, initial)


class PickupRequestForm(forms.ModelForm):
    class Meta:
        model = PickupRequest
        fields = (
            "material",
            "estimated_weight",
            "waste_photo",
            "pickup_address",
            "preferred_date",
            "preferred_time",
            "workers_required",
            "instructions",
        )
        widgets = {
            "estimated_weight": forms.NumberInput(attrs={"min": "1", "step": "1"}),
            "preferred_date": forms.DateInput(attrs={"type": "date"}),
            "preferred_time": forms.TimeInput(attrs={"type": "time"}),
            "instructions": forms.Textarea(attrs={"rows": 4}),
        }
        error_messages = {
            "material": {"required": "Choose a material."},
            "estimated_weight": {"required": "Enter the estimated weight."},
            "waste_photo": {"required": "Upload a photo of the waste."},
            "pickup_address": {"required": "Enter the pickup address."},
            "preferred_date": {"required": "Choose a preferred pickup date."},
            "workers_required": {"required": "Enter the number of workers required."},
        }

    waste_photo = LimitedImageField(error_messages={"required": "Upload a photo of the waste."})
    pickup_address = forms.CharField(
        max_length=PickupRequest._meta.get_field("pickup_address").max_length,
        error_messages={"required": "Pickup address cannot be empty."},
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["material"].queryset = Material.objects.filter(status="ACTIVE").order_by("material_name")
        self.fields["waste_photo"].help_text = "Image file up to 5 MB."

    def clean_estimated_weight(self):
        weight = self.cleaned_data["estimated_weight"]
        if weight <= 0:
            raise forms.ValidationError("Estimated weight must be greater than zero.")
        return weight

    def clean_workers_required(self):
        workers = self.cleaned_data["workers_required"]
        if workers < 1:
            raise forms.ValidationError("Worker count must be at least 1.")
        return workers

    def clean_preferred_date(self):
        pickup_date = self.cleaned_data["preferred_date"]
        if pickup_date < timezone.localdate():
            raise forms.ValidationError("Preferred date cannot be in the past.")
        return pickup_date

    def clean_material(self):
        material = self.cleaned_data["material"]
        if material.status != "ACTIVE":
            raise forms.ValidationError("Choose an active material.")
        return material

    def clean_pickup_address(self):
        address = self.cleaned_data["pickup_address"].strip()
        if not address:
            raise forms.ValidationError("Pickup address cannot be empty.")
        return address

    def clean_instructions(self):
        # Normalize surrounding whitespace without imposing a new model limit.
        return self.cleaned_data["instructions"].strip()

    def clean_waste_photo(self):
        # ImageField's form field opens and verifies the image contents with Pillow.
        return self.cleaned_data["waste_photo"]


class InspectionForm(forms.ModelForm):
    inspection_photo = LimitedImageField(
        error_messages={
            "required": "Upload an inspection photo.",
            "invalid_image": "Upload a valid image file.",
        }
    )

    class Meta:
        model = Collection
        fields = ("actual_weight", "quality_grade", "inspection_photo")
        widgets = {"actual_weight": forms.NumberInput(attrs={"step": "0.001", "min": "0.001"})}
        error_messages = {
            "actual_weight": {"required": "Enter the actual inspected weight."},
            "quality_grade": {"required": "Choose an inspection grade."},
        }

    quality_grade = forms.ChoiceField(choices=MaterialRate.QUALITY_CHOICES)

    def clean_actual_weight(self):
        weight = self.cleaned_data["actual_weight"]
        if weight <= 0:
            raise forms.ValidationError("Actual weight must be greater than zero.")
        return weight

    def clean_inspection_photo(self):
        return self.cleaned_data["inspection_photo"]


class SellerPaymentForm(forms.ModelForm):
    class Meta:
        model = SellerPayment
        fields = ("payment_method", "transaction_reference")

    def clean_transaction_reference(self):
        return self.cleaned_data["transaction_reference"].strip()

    def clean(self):
        cleaned_data = super().clean()
        method = cleaned_data.get("payment_method")
        reference = cleaned_data.get("transaction_reference", "")
        if method == "CASH":
            cleaned_data["transaction_reference"] = ""
        elif method == "UPI" and not reference:
            self.add_error("transaction_reference", "Enter the UPI transaction reference.")
        return cleaned_data


class SellerPaymentDisputeForm(forms.Form):
    reason = forms.CharField(
        max_length=2000,
        widget=forms.Textarea(attrs={"rows": 3}),
        error_messages={"required": "Describe the payment problem."},
    )

    def clean_reason(self):
        reason = self.cleaned_data["reason"].strip()
        if not reason:
            raise forms.ValidationError("Describe the payment problem.")
        return reason


class WarehouseRejectionForm(forms.Form):
    rejection_reason = forms.CharField(
        label="Warehouse rejection reason",
        widget=forms.Textarea(attrs={"rows": 4}),
        error_messages={"required": "Enter a reason for rejecting this collection."},
    )

    def clean_rejection_reason(self):
        reason = self.cleaned_data["rejection_reason"].strip()
        if not reason:
            raise forms.ValidationError("Enter a reason for rejecting this collection.")
        return reason
class WastePhotoForm(forms.Form):
    waste_photo = LimitedImageField()

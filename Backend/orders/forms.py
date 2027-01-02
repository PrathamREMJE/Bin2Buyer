from django import forms
from django.core.exceptions import ValidationError
from django.contrib.auth import get_user_model
from waste_collection.forms import LimitedImageField, MAX_WASTE_PHOTO_SIZE

from .models import BuyerOrder, BuyerPayment
from .services import eligible_catalogue, validate_requested_quantity


class BuyerOrderForm(forms.ModelForm):
    class Meta:
        model = BuyerOrder
        fields = ("rate", "requested_quantity", "delivery_address", "instructions")
        widgets = {
            "requested_quantity": forms.NumberInput(attrs={"step": "0.001", "min": "0.001"}),
            "delivery_address": forms.TextInput(),
            "instructions": forms.Textarea(attrs={"rows": 4}),
        }
        error_messages = {
            "rate": {"required": "Choose a material and grade."},
            "requested_quantity": {"required": "Enter the requested quantity."},
            "delivery_address": {"required": "Enter the delivery address."},
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        catalogue = eligible_catalogue()
        self.orderable_by_rate = {
            item["rate"].rate_id: item["orderable_quantity"]
            for item in catalogue
        }
        self.available_by_rate = self.orderable_by_rate
        self.fields["rate"].queryset = BuyerOrder._meta.get_field("rate").remote_field.model.objects.filter(
            rate_id__in=self.available_by_rate
        ).select_related("material").order_by("material__material_name", "quality_grade")
        self.fields["instructions"].required = False

    def clean_requested_quantity(self):
        quantity = self.cleaned_data["requested_quantity"]
        try:
            return validate_requested_quantity(quantity)
        except ValidationError as error:
            raise forms.ValidationError(error.messages[0])

    def clean_delivery_address(self):
        address = self.cleaned_data["delivery_address"].strip()
        if not address:
            raise forms.ValidationError("Delivery address cannot be empty.")
        return address

    def clean_instructions(self):
        return self.cleaned_data.get("instructions", "").strip()

    def clean(self):
        cleaned_data = super().clean()
        rate = cleaned_data.get("rate")
        quantity = cleaned_data.get("requested_quantity")
        if rate and quantity:
            available = self.orderable_by_rate.get(rate.rate_id)
            if available is None:
                self.add_error("rate", "This stock is no longer available.")
            else:
                if quantity > available:
                    self.add_error(
                        "requested_quantity",
                        f"Requested quantity exceeds remaining orderable stock ({available} kg).",
                    )
        return cleaned_data


class BuyerOrderApprovalForm(forms.Form):
    approved_quantity = forms.DecimalField(
        max_digits=12,
        decimal_places=3,
        min_value=0,
        widget=forms.NumberInput(attrs={"step": "0.001", "min": "0.001"}),
    )

    def clean_approved_quantity(self):
        quantity = self.cleaned_data["approved_quantity"]
        if quantity <= 0:
            raise forms.ValidationError("Approved quantity must be greater than zero.")
        return quantity


class BuyerOrderRejectionForm(forms.Form):
    rejection_reason = forms.CharField(
        widget=forms.Textarea(attrs={"rows": 4}),
        error_messages={"required": "Enter a reason for rejecting this order."},
    )

    def clean_rejection_reason(self):
        reason = self.cleaned_data["rejection_reason"].strip()
        if not reason:
            raise forms.ValidationError("Enter a reason for rejecting this order.")
        return reason


class BuyerOrderCancellationForm(forms.Form):
    cancellation_reason = forms.CharField(
        widget=forms.Textarea(attrs={"rows": 4}),
        error_messages={"required": "Enter a reason for cancelling this order."},
    )

    def clean_cancellation_reason(self):
        reason = self.cleaned_data["cancellation_reason"].strip()
        if not reason:
            raise forms.ValidationError("Enter a reason for cancelling this order.")
        return reason


class DriverAssignmentForm(forms.Form):
    driver = forms.ModelChoiceField(queryset=get_user_model().objects.none())

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["driver"].queryset = get_user_model().objects.filter(role="DRIVER", status="ACTIVE").order_by("name")


class BuyerRejectedRedispatchForm(forms.Form):
    driver = forms.ModelChoiceField(queryset=get_user_model().objects.none())
    admin_note = forms.CharField(widget=forms.Textarea(attrs={"rows": 3}))

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["driver"].queryset = get_user_model().objects.filter(
            role="DRIVER", status="ACTIVE"
        ).order_by("name")

    def clean_admin_note(self):
        note = self.cleaned_data["admin_note"].strip()
        if not note:
            raise forms.ValidationError("Enter an admin note for redispatch.")
        return note


class BuyerRejectedReturnForm(forms.Form):
    return_reason = forms.CharField(widget=forms.Textarea(attrs={"rows": 3}))
    confirm_return = forms.BooleanField(required=True, label="I confirm the goods have physically returned")

    def clean_return_reason(self):
        reason = self.cleaned_data["return_reason"].strip()
        if not reason:
            raise forms.ValidationError("Enter a return and cancellation reason.")
        return reason


class DeliveryRejectionForm(forms.Form):
    rejection_reason = forms.CharField(
        widget=forms.Textarea(attrs={"rows": 3}),
        error_messages={"required": "Enter a reason for rejecting this assignment."},
    )

    def clean_rejection_reason(self):
        reason = self.cleaned_data["rejection_reason"].strip()
        if not reason:
            raise forms.ValidationError("Enter a reason for rejecting this assignment.")
        return reason


class DeliverySubmissionForm(forms.Form):
    delivered_quantity = forms.DecimalField(max_digits=12, decimal_places=3, min_value=0.001,
                                             widget=forms.NumberInput(attrs={"step": "0.001", "min": "0.001"}))


class BuyerInspectionRejectionForm(forms.Form):
    rejection_reason = forms.CharField(widget=forms.Textarea(attrs={"rows": 3}))

    def clean_rejection_reason(self):
        reason = self.cleaned_data["rejection_reason"].strip()
        if not reason:
            raise forms.ValidationError("Enter a reason for rejecting this delivery.")
        return reason


class BuyerPaymentSubmissionForm(forms.Form):
    payment_method = forms.ChoiceField(choices=(('CASH', 'Cash to driver'), ('UPI', 'UPI'), ('BANK', 'Bank Transfer')))
    transaction_reference = forms.CharField(max_length=100, required=False)
    payment_proof = LimitedImageField(required=False, error_messages={"invalid_image": "Upload a valid payment proof image."})

    def clean_transaction_reference(self):
        return self.cleaned_data.get("transaction_reference", "").strip()

    def clean_payment_proof(self):
        proof = self.cleaned_data.get("payment_proof")
        if proof and proof.size > MAX_WASTE_PHOTO_SIZE:
            raise forms.ValidationError("Image must be 5 MB or smaller.")
        return proof

    def clean(self):
        cleaned_data = super().clean()
        if cleaned_data.get("payment_method") == "UPI" and not cleaned_data.get("transaction_reference"):
            self.add_error("transaction_reference", "Enter the UPI transaction reference.")
        return cleaned_data


class DriverBuyerPaymentVerificationForm(forms.Form):
    outcome = forms.ChoiceField(choices=(('PAID', 'Confirm payment received'), ('FAILED', 'Reject payment')))
    reason = forms.CharField(max_length=1000, required=False, widget=forms.Textarea(attrs={"rows": 3}))

    def clean(self):
        cleaned_data = super().clean()
        if cleaned_data.get("outcome") == "FAILED" and not cleaned_data.get("reason", "").strip():
            self.add_error("reason", "Explain why the payment was not received.")
        cleaned_data["reason"] = cleaned_data.get("reason", "").strip()
        return cleaned_data


class BuyerPaymentIssueForm(forms.Form):
    reason = forms.CharField(
        max_length=2000,
        widget=forms.Textarea(attrs={"rows": 3}),
        error_messages={"required": "Describe the payment issue."},
    )

    def clean_reason(self):
        reason = self.cleaned_data["reason"].strip()
        if not reason:
            raise forms.ValidationError("Describe the payment issue.")
        return reason

from django import forms

from waste_collection.models import PickupRequest

from .models import Complaint, Feedback


class SellerComplaintForm(forms.ModelForm):
    class Meta:
        model = Complaint
        fields = ("pickup_request", "subject", "description")
        widgets = {
            "description": forms.Textarea(attrs={"rows": 5}),
        }

    def __init__(self, *args, user, **kwargs):
        super().__init__(*args, **kwargs)
        self.user = user
        self.fields["pickup_request"].required = False
        self.fields["pickup_request"].queryset = PickupRequest.objects.filter(
            seller=user
        ).order_by("-created_at")
        self.fields["pickup_request"].empty_label = "General account or service issue"

    def clean_subject(self):
        return self.cleaned_data["subject"].strip()

    def clean_description(self):
        return self.cleaned_data["description"].strip()

    def save(self, commit=True):
        complaint = super().save(commit=False)
        complaint.user = self.user
        if commit:
            complaint.save()
        return complaint


class SellerFeedbackForm(forms.ModelForm):
    RATING_CHOICES = tuple((value, f"{value} out of 5") for value in range(1, 6))
    rating = forms.TypedChoiceField(choices=RATING_CHOICES, coerce=int)

    class Meta:
        model = Feedback
        fields = ("pickup_request", "rating", "comment")
        widgets = {
            "comment": forms.Textarea(attrs={"rows": 4}),
        }

    def __init__(self, *args, user, **kwargs):
        super().__init__(*args, **kwargs)
        self.user = user
        self.fields["pickup_request"].queryset = (
            PickupRequest.objects.filter(
                seller=user,
                request_status="COMPLETED",
                assigned_driver__isnull=False,
            )
            .exclude(feedback__user=user)
            .order_by("-created_at")
        )

    def clean_comment(self):
        return self.cleaned_data["comment"].strip()

    def save(self, commit=True):
        feedback = super().save(commit=False)
        feedback.user = self.user
        feedback.driver = feedback.pickup_request.assigned_driver
        if commit:
            feedback.save()
        return feedback

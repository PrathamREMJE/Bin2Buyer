
import re

from django import forms
from django.contrib.auth import get_user_model
from django.contrib.auth.password_validation import validate_password


User = get_user_model()


class RegistrationForm(forms.Form):

    ACCOUNT_TYPES = [
        ("individual", "Individual"),
        ("business", "Business"),
    ]

    account_type = forms.ChoiceField(choices=ACCOUNT_TYPES)

    first_name = forms.CharField(max_length=50)
    last_name = forms.CharField(max_length=50)

    email = forms.EmailField(max_length=254)
    phone = forms.CharField(max_length=20)

    password = forms.CharField(
        min_length=8,
        widget=forms.PasswordInput
    )

    confirm_password = forms.CharField(
        widget=forms.PasswordInput
    )

    organisation_name = forms.CharField(
        max_length=150,
        required=False
    )

    company_address = forms.CharField(
        max_length=255,
        required=False
    )

    business_type = forms.CharField(
        max_length=100,
        required=False
    )

    authorized = forms.BooleanField(required=False)

    def clean_email(self):
        email = self.cleaned_data["email"].strip().lower()

        if User.objects.filter(email__iexact=email).exists():
            raise forms.ValidationError(
                "An account with this email already exists."
            )

        return email

    def clean_phone(self):
        phone = self.cleaned_data["phone"]
        digits = re.sub(r"\D", "", phone)

        if len(digits) != 10:
            raise forms.ValidationError(
                "Enter a valid 10-digit mobile number."
            )

        return digits

    def clean(self):
        cleaned_data = super().clean()

        account_type = cleaned_data.get("account_type")
        password = cleaned_data.get("password")
        confirm_password = cleaned_data.get("confirm_password")

        if password and confirm_password:
            if password != confirm_password:
                self.add_error(
                    "confirm_password",
                    "Passwords do not match."
                )

            else:
                try:
                    validate_password(password)
                except forms.ValidationError as error:
                    self.add_error("password", error)

        if account_type == "business":

            if not cleaned_data.get("organisation_name"):
                self.add_error(
                    "organisation_name",
                    "Organisation name is required."
                )

            if not cleaned_data.get("company_address"):
                self.add_error(
                    "company_address",
                    "Company address is required."
                )

            if not cleaned_data.get("business_type"):
                self.add_error(
                    "business_type",
                    "Business type is required."
                )

            if not cleaned_data.get("authorized"):
                self.add_error(
                    "authorized",
                    "Please confirm your authorisation."
                )

        return cleaned_data


class LoginForm(forms.Form):

    email = forms.EmailField()
    password = forms.CharField(
        widget=forms.PasswordInput
    )

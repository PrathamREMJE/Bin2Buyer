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

    account_type = forms.ChoiceField(
        choices=ACCOUNT_TYPES,
        error_messages={
            "required": "Please select whether you are registering as a Seller or Buyer.",
            "invalid_choice": "Please choose a valid account type.",
        },
    )

    first_name = forms.CharField(
        max_length=50,
        error_messages={
            "required": "Please enter your first name.",
            "max_length": "First name cannot be longer than 50 characters.",
        },
    )
    last_name = forms.CharField(
        max_length=50,
        error_messages={
            "required": "Please enter your last name.",
            "max_length": "Last name cannot be longer than 50 characters.",
        },
    )

    email = forms.EmailField(
        max_length=254,
        error_messages={
            "required": "Please enter your email address.",
            "invalid": "Enter a valid email address.",
            "max_length": "Email address is too long.",
        },
    )
    phone = forms.CharField(
        max_length=20,
        error_messages={
            "required": "Please enter your 10-digit mobile number.",
            "max_length": "Enter a valid 10-digit mobile number.",
        },
    )

    password = forms.CharField(
        min_length=8,
        widget=forms.PasswordInput,
        error_messages={
            "required": "Please create a password.",
            "min_length": "Password must contain at least 8 characters.",
        },
    )

    confirm_password = forms.CharField(
        widget=forms.PasswordInput,
        error_messages={
            "required": "Please re-enter your password to confirm.",
        },
    )

    organisation_name = forms.CharField(
        max_length=150,
        required=False,
        error_messages={
            "max_length": "Organisation name cannot be longer than 150 characters.",
        },
    )

    company_address = forms.CharField(
        max_length=255,
        required=False,
        error_messages={
            "max_length": "Company address cannot be longer than 255 characters.",
        },
    )

    business_type = forms.CharField(
        max_length=100,
        required=False,
        error_messages={
            "max_length": "Business type cannot be longer than 100 characters.",
        },
    )

    authorized = forms.BooleanField(required=False)

    @staticmethod
    def _validate_name_part(value, label):
        cleaned = " ".join((value or "").split())
        if not cleaned:
            raise forms.ValidationError(f"Please enter your {label}.")
        if not any(ch.isalpha() for ch in cleaned):
            raise forms.ValidationError(
                f"Enter a valid {label} using letters."
            )
        return cleaned

    def clean_first_name(self):
        return self._validate_name_part(
            self.cleaned_data.get("first_name"),
            "first name",
        )

    def clean_last_name(self):
        return self._validate_name_part(
            self.cleaned_data.get("last_name"),
            "last name",
        )

    def clean_email(self):
        email = self.cleaned_data["email"].strip().lower()

        if User.objects.filter(email__iexact=email).exists():
            raise forms.ValidationError(
                "An account with this email already exists. Please log in instead."
            )

        return email

    def clean_phone(self):
        phone = self.cleaned_data["phone"]
        digits = re.sub(r"\D", "", phone)

        if len(digits) != 10 or digits == "0000000000":
            raise forms.ValidationError(
                "Enter a valid 10-digit mobile number."
            )

        return digits

    def clean(self):
        cleaned_data = super().clean()

        account_type = cleaned_data.get("account_type")
        first_name = cleaned_data.get("first_name", "")
        last_name = cleaned_data.get("last_name", "")
        full_name = f"{first_name} {last_name}".strip()

        if first_name and last_name and len(full_name) > 100:
            self.add_error(
                "last_name",
                "Combined first and last name must be 100 characters or fewer.",
            )

        password = cleaned_data.get("password")
        confirm_password = cleaned_data.get("confirm_password")

        if password and confirm_password:
            if password != confirm_password:
                self.add_error(
                    "confirm_password",
                    "Both passwords must match.",
                )
            else:
                temp_user = User(
                    email=cleaned_data.get("email", ""),
                    name=full_name or "User",
                    phone=cleaned_data.get("phone", ""),
                )
                try:
                    validate_password(password, user=temp_user)
                except forms.ValidationError as error:
                    self.add_error("password", error)

        if account_type == "business":
            org_name = " ".join((cleaned_data.get("organisation_name") or "").split())
            company_address = " ".join((cleaned_data.get("company_address") or "").split())
            business_type = " ".join((cleaned_data.get("business_type") or "").split())

            cleaned_data["organisation_name"] = org_name
            cleaned_data["company_address"] = company_address
            cleaned_data["business_type"] = business_type

            if not org_name:
                self.add_error(
                    "organisation_name",
                    "Please enter your registered or commonly used organisation name.",
                )
            elif len(org_name) < 2:
                self.add_error(
                    "organisation_name",
                    "Organisation name must be at least 2 characters.",
                )

            if not company_address:
                self.add_error(
                    "company_address",
                    "Please enter your business or warehouse address.",
                )
            elif len(company_address) < 5:
                self.add_error(
                    "company_address",
                    "Please enter a complete business address.",
                )

            if not business_type:
                self.add_error(
                    "business_type",
                    "Please enter your business type (for example, Manufacturer or Recycler).",
                )
            elif len(business_type) < 2:
                self.add_error(
                    "business_type",
                    "Business type must be at least 2 characters.",
                )

            if not cleaned_data.get("authorized"):
                self.add_error(
                    "authorized",
                    "Please confirm that you are authorised to register this organisation.",
                )

        return cleaned_data


class LoginForm(forms.Form):

    email = forms.EmailField(
        error_messages={
            "required": "Please enter your email address.",
            "invalid": "Enter a valid email address.",
        }
    )
    password = forms.CharField(
        widget=forms.PasswordInput,
        error_messages={
            "required": "Please enter your password.",
        },
    )


class SellerProfileForm(forms.ModelForm):
    class Meta:
        model = User
        fields = ("name", "phone", "address")
        widgets = {
            "name": forms.TextInput(attrs={"autocomplete": "name"}),
            "phone": forms.TelInput(attrs={"autocomplete": "tel"}),
            "address": forms.Textarea(attrs={"rows": 3, "autocomplete": "street-address"}),
        }

    def clean_name(self):
        name = " ".join(self.cleaned_data["name"].split())
        if not name or not any(character.isalpha() for character in name):
            raise forms.ValidationError("Enter a valid full name.")
        return name

    def clean_phone(self):
        digits = re.sub(r"\D", "", self.cleaned_data["phone"])
        if len(digits) != 10 or digits == "0000000000":
            raise forms.ValidationError("Enter a valid 10-digit mobile number.")
        return digits

    def clean_address(self):
        return self.cleaned_data["address"].strip()

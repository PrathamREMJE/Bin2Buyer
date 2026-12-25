import re

from django import forms
from django.contrib.auth import get_user_model
from django.contrib.auth.password_validation import validate_password


User = get_user_model()


class BuyerManagerForm(forms.Form):
    name = forms.CharField(max_length=100)
    email = forms.EmailField(max_length=254)
    phone = forms.CharField(max_length=20)
    password = forms.CharField(widget=forms.PasswordInput)
    confirm_password = forms.CharField(widget=forms.PasswordInput)

    def clean_name(self):
        name = " ".join(self.cleaned_data["name"].split())
        if not name:
            raise forms.ValidationError("Please enter the manager's name.")
        if not any(character.isalpha() for character in name):
            raise forms.ValidationError("Enter a valid manager name.")
        return name

    def clean_email(self):
        email = self.cleaned_data["email"].strip().lower()
        if User.objects.filter(email__iexact=email).exists():
            raise forms.ValidationError("An account with this email already exists.")
        return email

    def clean_phone(self):
        digits = re.sub(r"\D", "", self.cleaned_data["phone"])
        if len(digits) != 10 or digits == "0000000000":
            raise forms.ValidationError("Enter a valid 10-digit mobile number.")
        return digits

    def clean(self):
        cleaned_data = super().clean()
        password = cleaned_data.get("password")
        confirm_password = cleaned_data.get("confirm_password")
        if password and confirm_password:
            if password != confirm_password:
                self.add_error("confirm_password", "Both passwords must match.")
            else:
                temp_user = User(
                    email=cleaned_data.get("email", ""),
                    name=cleaned_data.get("name", "Buyer Manager"),
                    phone=cleaned_data.get("phone", ""),
                )
                try:
                    validate_password(password, user=temp_user)
                except forms.ValidationError as error:
                    self.add_error("password", error)
        return cleaned_data

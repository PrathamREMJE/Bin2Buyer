document.addEventListener("DOMContentLoaded", function () {
    const individualTab = document.getElementById("individual-tab");
    const businessTab = document.getElementById("business-tab");
    const registrationForm = document.getElementById("registration-form");
    const organisationField = document.getElementById("organisation-field");
    const organisationInput = document.getElementById("organisation-name");
    const authorisationField = document.getElementById("authorisation-field");
    const authorisationInput = document.getElementById("business-authorized");
    const submitLabel = document.getElementById("register-submit-label");
    let accountType = "individual";

    function clearErrors(form) {
        form.querySelectorAll(".field-error").forEach(function (message) {
            message.textContent = "";
        });
        form.querySelectorAll("[aria-invalid='true']").forEach(function (field) {
            field.removeAttribute("aria-invalid");
        });
    }

    function activateAccountType(type) {
        if (!individualTab || !businessTab) return;
        accountType = type;
        const isBusiness = type === "business";
        individualTab.classList.toggle("is-active", !isBusiness);
        businessTab.classList.toggle("is-active", isBusiness);
        individualTab.setAttribute("aria-pressed", String(!isBusiness));
        businessTab.setAttribute("aria-pressed", String(isBusiness));

        if (organisationField && authorisationField) {
            organisationField.hidden = !isBusiness;
            authorisationField.hidden = !isBusiness;
            organisationInput.disabled = !isBusiness;
            organisationInput.required = isBusiness;
            authorisationInput.disabled = !isBusiness;
            authorisationInput.required = isBusiness;
        }

        if (submitLabel) {
            submitLabel.textContent = isBusiness ? "Create business account" : "Create individual account";
        }
        if (registrationForm) {
            clearErrors(registrationForm);
            const message = registrationForm.querySelector(".form-message");
            if (message) message.hidden = true;
        }
    }

    if (individualTab && businessTab) {
        individualTab.addEventListener("click", function () { activateAccountType("individual"); });
        businessTab.addEventListener("click", function () { activateAccountType("business"); });
        activateAccountType("individual");
    }

    function validateForm(form) {
        clearErrors(form);
        const fields = Array.from(form.querySelectorAll("input:not(:disabled)"));
        let firstInvalid = null;

        fields.forEach(function (field) {
            if (field.checkValidity()) return;
            firstInvalid = firstInvalid || field;
            field.setAttribute("aria-invalid", "true");
            const errorIds = {
                "organisation-name": "organisation-error",
                "register-phone": "phone-error",
                "register-password": "password-error",
                "business-authorized": "authorisation-error"
            };
            const error = document.getElementById(errorIds[field.id] || (field.id + "-error"));
            if (error) {
                if (field.validity.valueMissing && field.type === "checkbox") {
                    error.textContent = "Please confirm your authorisation to continue.";
                } else if (field.validity.valueMissing) {
                    error.textContent = "This field is required.";
                } else if (field.validity.typeMismatch) {
                    error.textContent = "Enter a valid email address.";
                } else if (field.validity.patternMismatch) {
                    error.textContent = "Enter a valid 10-digit mobile number.";
                } else if (field.validity.tooShort) {
                    error.textContent = "Use at least 8 characters.";
                } else {
                    error.textContent = "Please check this field.";
                }
            }
        });
        if (firstInvalid) firstInvalid.focus();
        return !firstInvalid;
    }

    document.querySelectorAll("form[data-placeholder-form]").forEach(function (form) {
        function handlePlaceholderSubmit(event) {
            if (event) event.preventDefault();
            const message = form.querySelector(".form-message");
            if (!validateForm(form)) {
                if (message) message.hidden = true;
                return false;
            }

            if (message) {
                message.textContent = "This form is a design preview and is not connected to account services yet. No information has been submitted.";
                message.hidden = false;
                message.focus();
            }
            const password = form.querySelector("input[name='password']");
            if (password) password.value = "";
            return false;
        }

        form.addEventListener("submit", handlePlaceholderSubmit);
        const submitButton = form.querySelector("[data-placeholder-submit]");
        if (submitButton) {
            submitButton.addEventListener("click", function (event) {
                handlePlaceholderSubmit(event);
            });
        }
        form.addEventListener("keydown", function (event) {
            if (event.key === "Enter" && event.target.matches("input:not([type='checkbox'])")) {
                event.preventDefault();
                if (submitButton) submitButton.click();
            }
        });
    });

    document.querySelectorAll("[data-forgot-password]").forEach(function (button) {
        button.addEventListener("click", function () {
            const form = button.closest("form");
            const message = form && form.querySelector(".form-message");
            if (!message) return;
            message.textContent = "Password recovery is not available in this design preview.";
            message.hidden = false;
        });
    });
});

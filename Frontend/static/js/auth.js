
document.addEventListener("DOMContentLoaded", function () {

    const individualTab = document.getElementById("individual-tab");
    const businessTab = document.getElementById("business-tab");

    const accountTypeInput = document.getElementById("account-type");

    const organisationField = document.getElementById("organisation-field");
    const organisationInput = document.getElementById("organisation-name");

    const companyAddressField = document.getElementById("company-address-field");
    const companyAddressInput = document.getElementById("company-address");

    const businessTypeField = document.getElementById("business-type-field");
    const businessTypeInput = document.getElementById("business-type");

    const authorisationField = document.getElementById("authorisation-field");
    const authorisationInput = document.getElementById("business-authorized");

    const submitLabel = document.getElementById("register-submit-label");

    function activateAccountType(type) {

        if (!individualTab || !businessTab) {
            return;
        }

        const isBusiness = type === "business";

        individualTab.classList.toggle("is-active", !isBusiness);
        businessTab.classList.toggle("is-active", isBusiness);

        individualTab.setAttribute("aria-pressed", String(!isBusiness));
        businessTab.setAttribute("aria-pressed", String(isBusiness));

        accountTypeInput.value = type;

        const businessFields = [
            [organisationField, organisationInput],
            [companyAddressField, companyAddressInput],
            [businessTypeField, businessTypeInput],
            [authorisationField, authorisationInput]
        ];

        businessFields.forEach(function ([field, input]) {

            if (!field || !input) {
                return;
            }

            field.hidden = !isBusiness;
            input.disabled = !isBusiness;
            input.required = isBusiness;

        });

        if (submitLabel) {

            submitLabel.textContent = isBusiness
                ? "Create business account"
                : "Create individual account";

        }
    }

    if (individualTab && businessTab && accountTypeInput) {

        individualTab.addEventListener("click", function () {
            activateAccountType("individual");
        });

        businessTab.addEventListener("click", function () {
            activateAccountType("business");
        });

        activateAccountType(accountTypeInput.value);

    }

    const registrationForm = document.getElementById("registration-form");

    if (registrationForm) {

        registrationForm.addEventListener("submit", function (event) {

            const password = document.getElementById("register-password");
            const confirmPassword = document.getElementById("register-confirm-password");

            if (password && confirmPassword) {

                if (password.value !== confirmPassword.value) {

                    event.preventDefault();

                    confirmPassword.setCustomValidity("Passwords do not match.");
                    confirmPassword.reportValidity();

                } else {

                    confirmPassword.setCustomValidity("");

                }
            }

        });

    }

});

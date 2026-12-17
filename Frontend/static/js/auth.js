document.addEventListener("DOMContentLoaded", function () {
    const emailPattern = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;

    function setFieldState(input, errorEl, message) {
        if (!input || !errorEl) return true;
        if (message) {
            input.setAttribute("aria-invalid", "true");
            input.classList.remove("is-valid");
            errorEl.textContent = message;
            return false;
        }
        input.removeAttribute("aria-invalid");
        if (input.value && input.value.trim() !== "") {
            input.classList.add("is-valid");
        } else {
            input.classList.remove("is-valid");
        }
        errorEl.textContent = "";
        return true;
    }

    function setSubmitLoading(button, labelEl, loadingText) {
        if (!button) return;
        button.disabled = true;
        button.classList.add("is-loading");
        if (labelEl && loadingText) {
            labelEl.textContent = loadingText;
        }
    }

    /* ---------- Login validation ---------- */
    const loginForm = document.getElementById("login-form");
    if (loginForm) {
        const loginEmail = document.getElementById("login-email");
        const loginEmailErr = document.getElementById("login-email-error");
        const loginPass = document.getElementById("login-password");
        const loginPassErr = document.getElementById("login-password-error");
        const loginSubmit = document.getElementById("login-submit");
        const loginSubmitLabel = document.getElementById("login-submit-label");

        function validateLoginEmail() {
            const val = (loginEmail.value || "").trim();
            if (!val) return setFieldState(loginEmail, loginEmailErr, "Please enter your email address.");
            if (!emailPattern.test(val)) return setFieldState(loginEmail, loginEmailErr, "Enter a valid email address.");
            return setFieldState(loginEmail, loginEmailErr, "");
        }

        function validateLoginPassword() {
            const val = loginPass.value || "";
            if (!val) return setFieldState(loginPass, loginPassErr, "Please enter your password.");
            return setFieldState(loginPass, loginPassErr, "");
        }

        if (loginEmail) loginEmail.addEventListener("blur", validateLoginEmail);
        if (loginPass) loginPass.addEventListener("blur", validateLoginPassword);

        loginForm.addEventListener("submit", function (event) {
            const okEmail = validateLoginEmail();
            const okPass = validateLoginPassword();
            if (!okEmail || !okPass) {
                event.preventDefault();
                if (!okEmail && loginEmail) loginEmail.focus();
                else if (!okPass && loginPass) loginPass.focus();
                return;
            }
            setSubmitLoading(loginSubmit, loginSubmitLabel, "Logging in...");
        });
    }

    /* ---------- Registration tabs & validation ---------- */
    const individualTab = document.getElementById("individual-tab");
    const businessTab = document.getElementById("business-tab");
    const accountTypeInput = document.getElementById("account-type");

    const roleTitle = document.getElementById("role-callout-title");
    const roleDesc = document.getElementById("role-callout-desc");

    const organisationField = document.getElementById("organisation-field");
    const organisationInput = document.getElementById("organisation-name");
    const companyAddressField = document.getElementById("company-address-field");
    const companyAddressInput = document.getElementById("company-address");
    const businessTypeField = document.getElementById("business-type-field");
    const businessTypeInput = document.getElementById("business-type");
    const authorisationField = document.getElementById("authorisation-field");
    const authorisationInput = document.getElementById("business-authorized");
    const submitBtn = document.getElementById("register-submit");
    const submitLabel = document.getElementById("register-submit-label");

    function activateAccountType(type) {
        if (!individualTab || !businessTab || !accountTypeInput) return;

        const isBusiness = type === "business";
        individualTab.classList.toggle("is-active", !isBusiness);
        businessTab.classList.toggle("is-active", isBusiness);
        individualTab.setAttribute("aria-pressed", String(!isBusiness));
        businessTab.setAttribute("aria-pressed", String(isBusiness));
        accountTypeInput.value = isBusiness ? "business" : "individual";

        if (roleTitle && roleDesc) {
            if (isBusiness) {
                roleTitle.textContent = "Creating a Buyer (Business) account";
                roleDesc.textContent = "Register your organisation to explore verified recyclable inventory and coordinate material orders.";
            } else {
                roleTitle.textContent = "Creating a Seller (Individual) account";
                roleDesc.textContent = "Submit recyclable waste pickup requests, get materials weighed at your doorstep, and receive transparent payments.";
            }
        }

        const businessFields = [
            [organisationField, organisationInput],
            [companyAddressField, companyAddressInput],
            [businessTypeField, businessTypeInput],
            [authorisationField, authorisationInput]
        ];

        businessFields.forEach(function ([field, input]) {
            if (!field || !input) return;
            field.hidden = !isBusiness;
            input.disabled = !isBusiness;
            input.required = isBusiness;
        });

        if (submitLabel) {
            submitLabel.textContent = isBusiness
                ? "Create Buyer account"
                : "Create Seller account";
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
        const firstName = document.getElementById("first-name");
        const firstNameErr = document.getElementById("first-name-error");
        const lastName = document.getElementById("last-name");
        const lastNameErr = document.getElementById("last-name-error");
        const regEmail = document.getElementById("register-email");
        const regEmailErr = document.getElementById("register-email-error");
        const regPhone = document.getElementById("register-phone");
        const regPhoneErr = document.getElementById("register-phone-error");
        const regPassword = document.getElementById("register-password");
        const regPasswordErr = document.getElementById("register-password-error");
        const regConfirm = document.getElementById("register-confirm-password");
        const regConfirmErr = document.getElementById("confirm-password-error");
        const confirmHint = document.getElementById("confirm-password-hint");
        const strengthWrap = document.getElementById("password-strength");
        const strengthLabel = document.getElementById("strength-label");

        const orgErr = document.getElementById("organisation-error");
        const bizTypeErr = document.getElementById("business-type-error");
        const addrErr = document.getElementById("company-address-error");
        const authErr = document.getElementById("authorized-error");

        function updatePasswordStrength() {
            if (!regPassword || !strengthWrap || !strengthLabel) return;
            const val = regPassword.value || "";
            if (!val) {
                strengthWrap.hidden = true;
                return;
            }
            strengthWrap.hidden = false;
            let score = 0;
            if (val.length >= 8) score += 1;
            if (/[A-Za-z]/.test(val) && /[0-9]/.test(val)) score += 1;
            if (/[A-Z]/.test(val) && /[a-z]/.test(val)) score += 1;
            if (/[^A-Za-z0-9]/.test(val) && val.length >= 10) score += 1;

            const labels = ["Too short", "Weak", "Fair", "Good", "Strong"];
            const level = val.length < 8 ? 1 : Math.max(2, score);
            strengthWrap.setAttribute("data-level", String(level));
            strengthLabel.textContent = labels[level];
        }

        function validateName(input, errEl, label) {
            const val = (input.value || "").trim();
            if (!val) return setFieldState(input, errEl, "Please enter your " + label + ".");
            if (!/[A-Za-z\u00C0-\u024F]/.test(val)) return setFieldState(input, errEl, "Enter a valid " + label + " using letters.");
            return setFieldState(input, errEl, "");
        }

        function validateEmail() {
            const val = (regEmail.value || "").trim();
            if (!val) return setFieldState(regEmail, regEmailErr, "Please enter your email address.");
            if (!emailPattern.test(val)) return setFieldState(regEmail, regEmailErr, "Enter a valid email address.");
            return setFieldState(regEmail, regEmailErr, "");
        }

        function validatePhone() {
            const digits = (regPhone.value || "").replace(/\D/g, "");
            if (!digits) return setFieldState(regPhone, regPhoneErr, "Please enter your 10-digit mobile number.");
            if (digits.length !== 10 || digits === "0000000000") {
                return setFieldState(regPhone, regPhoneErr, "Enter a valid 10-digit mobile number.");
            }
            return setFieldState(regPhone, regPhoneErr, "");
        }

        function validatePassword() {
            const val = regPassword.value || "";
            if (!val) return setFieldState(regPassword, regPasswordErr, "Please create a password.");
            if (val.length < 8) return setFieldState(regPassword, regPasswordErr, "Password must contain at least 8 characters.");
            return setFieldState(regPassword, regPasswordErr, "");
        }

        function validateConfirmPassword() {
            const p1 = regPassword.value || "";
            const p2 = regConfirm.value || "";
            if (!p2) {
                if (confirmHint) {
                    confirmHint.classList.remove("is-match");
                    confirmHint.textContent = "Re-enter the exact same password above.";
                }
                return setFieldState(regConfirm, regConfirmErr, "Please re-enter your password to confirm.");
            }
            if (p1 !== p2) {
                if (confirmHint) {
                    confirmHint.classList.remove("is-match");
                    confirmHint.textContent = "Re-enter the exact same password above.";
                }
                return setFieldState(regConfirm, regConfirmErr, "Both passwords must match.");
            }
            if (confirmHint) {
                confirmHint.classList.add("is-match");
                confirmHint.textContent = "Passwords match.";
            }
            return setFieldState(regConfirm, regConfirmErr, "");
        }

        function validateBusinessFields() {
            if (!accountTypeInput || accountTypeInput.value !== "business") return true;
            let ok = true;
            const orgVal = (organisationInput.value || "").trim();
            const bizVal = (businessTypeInput.value || "").trim();
            const addrVal = (companyAddressInput.value || "").trim();

            if (!orgVal) ok = setFieldState(organisationInput, orgErr, "Please enter your registered or commonly used organisation name.") && ok;
            else if (orgVal.length < 2) ok = setFieldState(organisationInput, orgErr, "Organisation name must be at least 2 characters.") && ok;
            else setFieldState(organisationInput, orgErr, "");

            if (!bizVal) ok = setFieldState(businessTypeInput, bizTypeErr, "Please enter your business type (for example, Manufacturer or Recycler).") && ok;
            else if (bizVal.length < 2) ok = setFieldState(businessTypeInput, bizTypeErr, "Business type must be at least 2 characters.") && ok;
            else setFieldState(businessTypeInput, bizTypeErr, "");

            if (!addrVal) ok = setFieldState(companyAddressInput, addrErr, "Please enter your business or warehouse address.") && ok;
            else if (addrVal.length < 5) ok = setFieldState(companyAddressInput, addrErr, "Please enter a complete business address.") && ok;
            else setFieldState(companyAddressInput, addrErr, "");

            if (!authorisationInput.checked) {
                if (authErr) authErr.textContent = "Please confirm that you are authorised to register this organisation.";
                ok = false;
            } else if (authErr) {
                authErr.textContent = "";
            }
            return ok;
        }

        if (firstName) firstName.addEventListener("blur", function () { validateName(firstName, firstNameErr, "first name"); });
        if (lastName) lastName.addEventListener("blur", function () { validateName(lastName, lastNameErr, "last name"); });
        if (regEmail) regEmail.addEventListener("blur", validateEmail);
        if (regPhone) regPhone.addEventListener("blur", validatePhone);
        if (regPassword) {
            regPassword.addEventListener("input", function () {
                updatePasswordStrength();
                if (regConfirm && regConfirm.value) validateConfirmPassword();
            });
            regPassword.addEventListener("blur", validatePassword);
        }
        if (regConfirm) {
            regConfirm.addEventListener("input", function () {
                if (regConfirm.value) validateConfirmPassword();
            });
            regConfirm.addEventListener("blur", validateConfirmPassword);
        }

        registrationForm.addEventListener("submit", function (event) {
            const checks = [
                validateName(firstName, firstNameErr, "first name"),
                validateName(lastName, lastNameErr, "last name"),
                validateBusinessFields(),
                validateEmail(),
                validatePhone(),
                validatePassword(),
                validateConfirmPassword()
            ];

            if (checks.includes(false)) {
                event.preventDefault();
                const firstInvalid = registrationForm.querySelector("[aria-invalid='true']");
                if (firstInvalid) firstInvalid.focus();
                else if (authorisationInput && !authorisationInput.disabled && !authorisationInput.checked) authorisationInput.focus();
                return;
            }

            setSubmitLoading(submitBtn, submitLabel, "Creating account...");
        });
    }
});

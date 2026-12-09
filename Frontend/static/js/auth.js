
document.addEventListener("DOMContentLoaded", function () {

    const individualTab = document.getElementById("individual-tab");
    const businessTab = document.getElementById("business-tab");

    const individualForm = document.getElementById("individual-form");
    const businessForm = document.getElementById("business-form");

    if (!individualTab || !businessTab || !individualForm || !businessForm) {
        return;
    }

    function setFormEnabled(form, enabled) {
        form.querySelectorAll("input, button, select, textarea").forEach(function (element) {
            element.disabled = !enabled;
        });
    }

    function showIndividualForm() {
        individualForm.classList.remove("hidden");
        businessForm.classList.add("hidden");

        setFormEnabled(individualForm, true);
        setFormEnabled(businessForm, false);

        individualTab.className =
            "rounded-lg bg-white px-3 py-3 text-sm font-bold text-brand shadow-sm";

        businessTab.className =
            "rounded-lg px-3 py-3 text-sm font-semibold text-gray-500";

        individualTab.setAttribute("aria-pressed", "true");
        businessTab.setAttribute("aria-pressed", "false");
    }

    function showBusinessForm() {
        businessForm.classList.remove("hidden");
        individualForm.classList.add("hidden");

        setFormEnabled(businessForm, true);
        setFormEnabled(individualForm, false);

        businessTab.className =
            "rounded-lg bg-white px-3 py-3 text-sm font-bold text-brand shadow-sm";

        individualTab.className =
            "rounded-lg px-3 py-3 text-sm font-semibold text-gray-500";

        businessTab.setAttribute("aria-pressed", "true");
        individualTab.setAttribute("aria-pressed", "false");
    }

    individualTab.addEventListener("click", showIndividualForm);
    businessTab.addEventListener("click", showBusinessForm);

    // Initial state
    showIndividualForm();

});

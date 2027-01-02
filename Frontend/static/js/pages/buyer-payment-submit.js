(() => {
  const form = document.querySelector("[data-buyer-payment-form]");
  if (!form) return;

  const methods = [...form.querySelectorAll('input[name="payment_method"]')];
  const referenceWrap = form.querySelector("[data-buyer-reference-field]");
  const reference = form.querySelector('[name="transaction_reference"]');
  const referenceLabel = referenceWrap?.querySelector("label");

  const syncReference = () => {
    const method = methods.find((input) => input.checked)?.value;
    const isUpi = method === "UPI";
    if (reference) {
      reference.required = isUpi;
      reference.setAttribute("aria-required", String(isUpi));
    }
    if (referenceLabel) {
      referenceLabel.textContent = isUpi ? "Transaction reference (required for UPI)" : "Transaction reference (optional)";
    }
  };

  methods.forEach((input) => input.addEventListener("change", syncReference));
  syncReference();

  form.addEventListener("submit", (event) => {
    if (form.dataset.submitting === "true") {
      event.preventDefault();
      return;
    }
    form.dataset.submitting = "true";
    form.classList.add("is-submitting");
    form.querySelectorAll('button[type="submit"]').forEach((button) => {
      button.disabled = true;
      const loadingLabel = form.dataset.loadingLabel;
      if (loadingLabel) button.textContent = loadingLabel;
    });
  });
})();

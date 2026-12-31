document.addEventListener("DOMContentLoaded", () => {
  document.querySelectorAll(".driver-payment-form").forEach((form) => {
    const method = form.querySelector('[name="payment_method"]');
    const reference = form.querySelector('[name="transaction_reference"]');
    const referenceField = form.querySelector("[data-payment-reference-field]");
    if (!method || !reference || !referenceField) return;

    const syncReferenceField = () => {
      const isUpi = method.value === "UPI";
      referenceField.style.display = isUpi ? "" : "none";
      reference.required = isUpi;
      if (!isUpi) reference.value = "";
    };

    method.addEventListener("change", syncReferenceField);
    syncReferenceField();
  });
});

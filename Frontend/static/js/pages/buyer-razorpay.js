(() => {
  const form = document.querySelector("[data-razorpay-order-form]");
  const button = form?.querySelector("[data-razorpay-pay-button]");
  const feedback = form?.querySelector("[data-razorpay-feedback]");
  if (!form || !button || !feedback) return;

  const showFeedback = (message) => {
    feedback.textContent = message;
    feedback.hidden = !message;
  };

  button.addEventListener("click", async () => {
    button.disabled = true;
    showFeedback("Preparing secure checkout…");
    try {
      const csrf = form.querySelector("[name=csrfmiddlewaretoken]")?.value || "";
      const response = await fetch(form.dataset.orderUrl, {
        method: "POST",
        headers: { "X-CSRFToken": csrf, "X-Requested-With": "XMLHttpRequest" },
        credentials: "same-origin",
      });
      const checkout = await response.json();
      if (!response.ok || checkout.status !== "ready") {
        throw new Error(checkout.detail || "Online payment is unavailable.");
      }
      if (!window.Razorpay) throw new Error("Razorpay Checkout did not load. Please try again.");

      const gateway = new window.Razorpay({
        key: checkout.key_id,
        order_id: checkout.order_id,
        amount: checkout.amount,
        currency: checkout.currency,
        name: "Bin2Buyer",
        description: "Confirmed buyer delivery",
        prefill: { name: checkout.name, email: checkout.email, contact: checkout.contact },
        notes: { local_payment_id: String(checkout.payment_id) },
        theme: { color: "#075c46" },
        handler: async (result) => {
          showFeedback("Verifying captured payment with Razorpay…");
          const verifyResponse = await fetch(checkout.verify_url, {
            method: "POST",
            headers: {
              "X-CSRFToken": csrf,
              "Content-Type": "application/x-www-form-urlencoded;charset=UTF-8",
              "X-Requested-With": "XMLHttpRequest",
            },
            credentials: "same-origin",
            body: new URLSearchParams({
              razorpay_payment_id: result.razorpay_payment_id || "",
              razorpay_order_id: result.razorpay_order_id || "",
              razorpay_signature: result.razorpay_signature || "",
            }),
          });
          const verified = await verifyResponse.json();
          if (verified.status === "paid") {
            window.location.assign(verified.invoice_url || checkout.order_detail_url);
            return;
          }
          if (verified.status === "pending") {
            showFeedback(verified.detail || "Payment is awaiting capture confirmation. Refresh shortly.");
            return;
          }
          showFeedback(verified.detail || "Payment was not confirmed. Check the status before retrying.");
          button.disabled = false;
        },
        modal: {
          ondismiss: () => {
            showFeedback("Checkout was closed. Your payment status is unchanged; you can safely retry.");
            button.disabled = false;
          },
        },
      });
      gateway.on("payment.failed", (event) => {
        const description = event?.error?.description || "Razorpay reported a failed payment attempt.";
        showFeedback(`${description} You can retry after checking payment status.`);
        button.disabled = false;
      });
      gateway.open();
    } catch (error) {
      showFeedback(error instanceof Error ? error.message : "Online payment could not be started.");
      button.disabled = false;
    }
  });
})();

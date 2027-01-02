document.addEventListener("DOMContentLoaded", () => {
  const dataElement = document.getElementById("buyer-order-catalogue-data");
  const quote = document.querySelector("[data-buyer-order-quote]");
  const rateField = document.getElementById("id_rate");
  const quantityField = document.getElementById("id_requested_quantity");
  if (!dataElement || !quote || !rateField || !quantityField) return;

  let catalogue;
  try {
    catalogue = JSON.parse(dataElement.textContent);
  } catch {
    return;
  }
  const byId = new Map(catalogue.map((item) => [String(item.id), item]));
  const material = quote.querySelector("[data-quote-material]");
  const rate = quote.querySelector("[data-quote-rate]");
  const available = quote.querySelector("[data-quote-available]");
  const quantity = quote.querySelector("[data-quote-quantity]");
  const total = quote.querySelector("[data-quote-total]");
  const stockHint = document.querySelector("[data-buyer-stock-hint]");

  const decimalParts = (value) => {
    const text = String(value).trim();
    if (!/^\d+(?:\.\d+)?$/.test(text)) return null;
    const [whole, fraction = ""] = text.split(".");
    return { digits: BigInt(whole + fraction), scale: fraction.length };
  };
  const formatQuantity = (value) => {
    const parts = decimalParts(value);
    if (!parts) return "";
    const fixed = parts.digits.toString().padStart(parts.scale + 1, "0");
    if (!parts.scale) return fixed;
    return `${fixed.slice(0, -parts.scale)}.${fixed.slice(-parts.scale)}`.replace(/0+$/, "").replace(/\.$/, "");
  };
  const formatMoneyProduct = (quantityValue, rateValue) => {
    const q = decimalParts(quantityValue);
    const r = decimalParts(rateValue);
    if (!q || !r) return "₹—";
    const product = q.digits * r.digits;
    const scale = q.scale + r.scale;
    const cents = scale <= 2
      ? product * (10n ** BigInt(2 - scale))
      : (product + (10n ** BigInt(scale - 2)) / 2n) / (10n ** BigInt(scale - 2));
    const rupees = String(cents / 100n).replace(/\B(?=(\d{2})+(\d{3})+$)/g, ",");
    return `₹${rupees}.${String(cents % 100n).padStart(2, "0")}`;
  };

  const update = () => {
    const selected = byId.get(rateField.value);
    const requestedText = quantityField.value.trim();
    const requested = Number(requestedText);
    if (!selected) {
      quote.hidden = true;
      if (stockHint) stockHint.textContent = "Choose a material grade to see remaining orderable stock.";
      return;
    }
    quote.hidden = false;
    if (stockHint) stockHint.textContent = `Remaining orderable stock: ${formatQuantity(selected.available)} kg`;
    material.textContent = `${selected.material} · Grade ${selected.grade}`;
    rate.textContent = `${formatMoneyProduct("1", selected.rate)} / kg`;
    available.textContent = `${formatQuantity(selected.available)} kg`;
    quantity.textContent = Number.isFinite(requested) && requested > 0
      ? `${formatQuantity(requestedText)} kg`
      : "Enter a quantity";
    total.textContent = Number.isFinite(requested) && requested > 0
      ? formatMoneyProduct(requestedText, selected.rate)
      : "—";
  };

  rateField.addEventListener("change", update);
  quantityField.addEventListener("input", update);
  update();
});

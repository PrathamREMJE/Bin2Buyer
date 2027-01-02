from decimal import Decimal
from textwrap import wrap


def _pdf_text(value):
    text = str(value or "").replace("₹", "INR ").replace("–", "-").replace("—", "-")
    text = text.encode("ascii", "replace").decode("ascii")
    return text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def build_invoice_pdf(order, payment, delivery):
    """Build a small, dependency-free, one-page PDF from a paid order snapshot."""
    quantity = delivery.delivered_quantity or Decimal("0")
    lines = [
        ("BIN2BUYER", 18),
        ("Buyer Invoice", 14),
        (f"Invoice number: {order.invoice_number}", 10),
        (f"Invoice date: {payment.payment_date:%d %b %Y %H:%M}" if payment.payment_date else "Invoice date: -", 10),
        (f"Order number: #{order.pk}", 10),
        (f"Order date: {order.order_date:%d %b %Y %H:%M}", 10),
        ("", 10),
        ("BILL TO", 11),
        (order.organization.company_name, 10),
        (order.organization.company_address, 10),
        (f"{order.organization.company_email} | {order.organization.company_phone}", 10),
        ("", 10),
        ("ITEM DETAILS", 11),
        (f"Material: {order.rate.material.material_name} / Grade {order.rate.quality_grade}", 10),
        (f"Description: {order.rate.material.description or 'No description provided'}", 10),
        (f"Quantity ordered: {order.requested_quantity} kg", 10),
        (f"Quantity delivered: {quantity} kg", 10),
        (f"Unit price: INR {order.selling_rate} / kg", 10),
        (f"Subtotal: INR {order.total_amount}", 10),
        ("Taxes: Not applied", 10),
        (f"TOTAL PAID: INR {order.total_amount}", 12),
        ("", 10),
        ("PAYMENT", 11),
        (f"Method: {payment.get_payment_method_display()}", 10),
        (f"Reference: {payment.transaction_reference or 'Not provided'}", 10),
        (f"Status: {payment.get_payment_status_display()}", 10),
        (f"Payment date: {payment.payment_date:%d %b %Y %H:%M}" if payment.payment_date else "Payment date: -", 10),
        (f"Delivery status: {delivery.get_delivery_status_display()}", 10),
        (f"Delivered to: {order.delivery_address}", 10),
        ("Thank you for choosing Bin2Buyer.", 10),
    ]

    expanded_lines = []
    for line, size in lines:
        if not line:
            expanded_lines.append((line, size))
            continue
        wrapped = wrap(line, width=78, break_long_words=True, break_on_hyphens=False) or [""]
        expanded_lines.extend((part, size) for part in wrapped)

    commands = ["BT", "50 755 Td"]
    for index, (line, size) in enumerate(expanded_lines):
        if index:
            commands.append("0 -20 Td")
        commands.append(f"/F1 {size} Tf ({_pdf_text(line)}) Tj")
    commands.append("ET")
    stream = "\n".join(commands).encode("ascii")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Length " + str(len(stream)).encode("ascii") + b" >>\nstream\n" + stream + b"\nendstream",
    ]
    pdf = bytearray(b"%PDF-1.4\n%Bin2Buyer\n")
    offsets = [0]
    for number, body in enumerate(objects, start=1):
        offsets.append(len(pdf))
        pdf.extend(f"{number} 0 obj\n".encode("ascii"))
        pdf.extend(body)
        pdf.extend(b"\nendobj\n")
    xref_offset = len(pdf)
    pdf.extend(f"xref\n0 {len(objects) + 1}\n".encode("ascii"))
    pdf.extend(b"0000000000 65535 f \n")
    for offset in offsets[1:]:
        pdf.extend(f"{offset:010d} 00000 n \n".encode("ascii"))
    pdf.extend(
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref_offset}\n%%EOF\n".encode("ascii")
    )
    return bytes(pdf)

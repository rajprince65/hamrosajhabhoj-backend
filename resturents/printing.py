"""Plain-text bill/receipt formatting.

The output is wrapped to `restaurant.printer_width` characters per line —
the value an admin picks from Restaurant.PRINTER_WIDTH_CHOICES — so the
same bill renders correctly on a 58mm, 70mm, 80mm or wide-format printer
without any per-printer template changes. Feed the returned string to an
ESC/POS text-mode print job or a browser print view as-is.
"""


def build_bill_text(restaurant, payload):
    width = restaurant.printer_width
    items = payload.get("items", [])
    table = payload.get("table", "")

    lines = [_center(restaurant.name, width)]
    if restaurant.address:
        lines.append(_center(restaurant.address, width))
    if restaurant.contact_phone:
        lines.append(_center(restaurant.contact_phone, width))
    lines.append("-" * width)

    if table:
        lines.append(f"Table: {table}")
    if restaurant.code:
        lines.append(f"Bill #: {restaurant.code}")
    lines.append("-" * width)

    total = 0
    for item in items:
        name = str(item.get("name", ""))
        qty = item.get("qty", 1)
        price = item.get("price", 0)
        line_total = qty * price
        total += line_total

        left = f"{name} x{qty}"[: width - 9]
        right = f"{line_total:.2f}"
        lines.append(_justify(left, right, width))

    lines.append("-" * width)
    lines.append(_justify("TOTAL", f"{total:.2f}", width))
    lines.append("-" * width)

    bank_qr_codes = restaurant.bank_qr_codes.all()
    if bank_qr_codes:
        lines.append(_center("Scan to Pay", width))
        for bank in bank_qr_codes:
            lines.append(_center(bank.bank_name, width))

    lines.append(_center("Thank you!", width))
    return "\n".join(lines)


def _center(text, width):
    return text.center(width)[:width]


def _justify(left, right, width):
    space = max(1, width - len(left) - len(right))
    return f"{left}{' ' * space}{right}"[:width]
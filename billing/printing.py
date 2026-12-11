"""Printable receipt formatting for a settled Bill.

Reuses resturents.printing's centering/right-justifying helpers so a bill
wraps to the same restaurant.printer_width every other printed thing in the
app uses (see resturents.printing.build_bill_text for the pre-settle draft
version of this).
"""

import textwrap

from resturents.printing import _center, _justify

from .models import Bill


def build_bill_text(bill: Bill) -> str:
    width = bill.restaurant.printer_width

    lines = [_center("RECEIPT", width), _center(bill.restaurant.name, width), ""]

    lines.append(_justify("Order Code:", bill.order_code or "-", width))
    lines.append(_justify("Date:", bill.created_at.strftime("%Y-%m-%d %H:%M"), width))
    if bill.table_name:
        lines.append(_justify("Table:", bill.table_name, width))

    # Delivery details (only stored on bills that have a delivery line).
    if bill.delivery_customer_name:
        lines.append(_justify("Name:", bill.delivery_customer_name, width))
    if bill.delivery_customer_phone:
        lines.append(_justify("Phone:", bill.delivery_customer_phone, width))
    if bill.delivery_address:
        lines.extend(textwrap.wrap(f"Address: {bill.delivery_address}", width) or [])

    lines.append("-" * width)
    lines.append(_justify("Item", "Total", width))
    lines.append("-" * width)

    for line in bill.lines.all():
        label = f"{line.name} ({line.variant_name})" if line.variant_name else line.name
        lines.append(_justify(label, f"{line.line_total:.2f}", width))
        lines.append(f"  {line.quantity} x {line.unit_price:.2f}")
        if line.packaging_amount > 0:
            lines.append(
                _justify(
                    f"  + Packaging {line.quantity} x {line.packaging_cost:.2f}",
                    f"{line.packaging_amount:.2f}",
                    width,
                )
            )

    lines.append("-" * width)
    lines.append(_justify("Subtotal:", f"{bill.subtotal:.2f}", width))
    lines.append(_justify("Service Chg:", f"{bill.service_charge_amount:.2f}", width))
    lines.append(_justify("VAT:", f"{bill.vat_amount:.2f}", width))
    if bill.packaging_charge_amount > 0:
        lines.append(_justify("Packaging:", f"{bill.packaging_charge_amount:.2f}", width))
    if bill.delivery_charge_amount > 0:
        label = f"Delivery charge:" if bill.delivery_charge_name else "Delivery:"
        lines.append(_justify(label, f"{bill.delivery_charge_amount:.2f}", width))
    if bill.table_charge_amount > 0:
        label = f"Table Chg ({bill.table_name}):" if bill.table_name else "Table Charge:"
        lines.append(_justify(label, f"{bill.table_charge_amount:.2f}", width))
        if bill.table_billed_minutes:
            lines.append(f"  Table time: {_format_minutes(bill.table_billed_minutes)}")
    lines.append(_justify("Discount:", f"{bill.discount_amount:.2f}", width))
    lines.append(_justify("Grand Total:", f"{bill.grand_total:.2f}", width))
    lines.append(_justify("Payment Type:", _payment_type_label(bill), width))
    lines.append(_justify("Tip:", f"{bill.tip_amount:.2f}", width))
    if bill.due_amount > 0:
        # Not fully paid: show what was put on the customer's due instead of
        # an "Amount Paid" for the full bill (plus any part-payment received).
        paid_now = bill.cash_amount + bill.digital_amount
        if paid_now > 0:
            lines.append(_justify("Paid:", f"{paid_now:.2f}", width))
        lines.append(_justify("Added to Due:", f"{bill.due_amount:.2f}", width))
    else:
        lines.append(_justify("Amount Paid:", f"{bill.grand_total + bill.tip_amount:.2f}", width))
    lines.append("-" * width)

    if bill.note:
        lines.append("")
        lines.append(f"Note: {bill.note}")

    lines.append("")
    lines.append(_center("Thank you!", width))
    return "\n".join(lines)


def _format_minutes(total: int) -> str:
    hours, minutes = divmod(total, 60)
    if hours and minutes:
        return f"{hours}h {minutes}m"
    return f"{hours}h" if hours else f"{minutes}m"


def _payment_type_label(bill: Bill) -> str:
    has_cash = bill.cash_amount > 0
    has_digital = bill.digital_amount > 0
    if has_cash and has_digital:
        return f"Cash + {bill.digital_provider}" if bill.digital_provider else "Split"
    if has_digital:
        return bill.digital_provider or "Digital"
    if has_cash:
        return "Cash"
    if bill.due_amount > 0:
        return "Due"
    return "-"
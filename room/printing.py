"""Printable receipt formatting for a room StayInvoice.

Reuses resturents.printing's centering/right-justifying helpers so the
receipt wraps to the restaurant's configured printer_width.
"""
from resturents.printing import _center, _justify

from .models import StayInvoice


def build_invoice_text(invoice: StayInvoice) -> str:
    width = invoice.restaurant.printer_width

    lines = [_center("ROOM INVOICE", width), _center(invoice.restaurant.name, width), ""]

    lines.append(_justify("Invoice:", invoice.invoice_code, width))
    lines.append(_justify("Date:", invoice.created_at.strftime("%Y-%m-%d %H:%M"), width))
    lines.append(_justify("Guest:", invoice.guest_name_snapshot, width))
    if invoice.guest_phone_snapshot:
        lines.append(_justify("Phone:", invoice.guest_phone_snapshot, width))
    if invoice.room_numbers_snapshot:
        lines.append(_justify("Room(s):", invoice.room_numbers_snapshot, width))
    lines.append(_justify("Check-in:", invoice.check_in_at.strftime("%Y-%m-%d %H:%M"), width))
    lines.append(_justify("Check-out:", invoice.check_out_at.strftime("%Y-%m-%d %H:%M"), width))

    lines.append("-" * width)
    lines.append(_justify("Description", "Amount", width))
    lines.append("-" * width)

    for line in invoice.lines.all():
        lines.append(_justify(line.description, f"{line.amount:.2f}", width))
        if line.quantity != 1:
            lines.append(f"  {line.quantity} x {line.unit_price:.2f}")

    lines.append("-" * width)
    lines.append(_justify("Subtotal:", f"{invoice.subtotal:.2f}", width))
    if invoice.discount_amount > 0:
        lines.append(_justify("Discount:", f"-{invoice.discount_amount:.2f}", width))
    if invoice.service_charge_amount > 0:
        lines.append(_justify("Service Chg:", f"{invoice.service_charge_amount:.2f}", width))
    if invoice.vat_amount > 0:
        lines.append(_justify("VAT:", f"{invoice.vat_amount:.2f}", width))
    lines.append(_justify("Grand Total:", f"{invoice.grand_total:.2f}", width))

    if invoice.advance_paid > 0:
        lines.append(_justify("Advance Paid:", f"{invoice.advance_paid:.2f}", width))
    if invoice.cash_amount > 0:
        lines.append(_justify("Cash:", f"{invoice.cash_amount:.2f}", width))
    if invoice.digital_amount > 0:
        label = invoice.digital_provider or "Digital"
        lines.append(_justify(f"{label}:", f"{invoice.digital_amount:.2f}", width))
    if invoice.tip_amount > 0:
        lines.append(_justify("Tip:", f"{invoice.tip_amount:.2f}", width))
    if invoice.change_returned > 0:
        lines.append(_justify("Change:", f"{invoice.change_returned:.2f}", width))
    if invoice.due_amount > 0:
        lines.append(_justify("Added to Due:", f"{invoice.due_amount:.2f}", width))

    lines.append("-" * width)
    lines.append("")
    lines.append(_center("Thank you for staying with us!", width))
    return "\n".join(lines)

from django.db.models.signals import post_delete, post_save
from django.dispatch import receiver

from .models import (
    CATEGORY_INVOICE_PAYMENT,
    Invoice,
    ReleasedInvoiceNumber,
    Transaction,
    invoice_number_value,
)


@receiver(post_delete, sender=Invoice)
def release_invoice_number(sender, instance, **kwargs):
    """Free the number again only when the invoice was never sent to the customer."""
    if instance.pdf_emailed:
        return
    number = invoice_number_value(instance.invoice_number)
    if number is not None:
        ReleasedInvoiceNumber.objects.get_or_create(number=number)


@receiver(post_save, sender=Invoice)
def sync_paid_invoice_transaction(sender, instance, **kwargs):
    if instance.status == "paid":
        Transaction.objects.update_or_create(
            source_invoice=instance,
            defaults={
                "transaction_type": "income",
                "date": instance.paid_date or instance.issue_date,
                "merchant": instance.customer.name,
                "category": CATEGORY_INVOICE_PAYMENT,
                "description": f"Payment for invoice {instance.invoice_number}"[:200],
                "subtotal": instance.final_amount,
                "tax_amount": "0.00",
                "amount": instance.final_amount,
                "payment_method": instance.payment_method,
                "paid_into_account": instance.paid_into_account,
                "payment_reference": instance.payment_reference,
            },
        )
    else:
        Transaction.objects.filter(source_invoice=instance).delete()

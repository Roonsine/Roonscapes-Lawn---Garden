import uuid
import datetime
import io
import math
from decimal import Decimal
from django.db import models, transaction
from django.core.validators import FileExtensionValidator, MaxValueValidator, MinValueValidator
from django.core.mail import EmailMessage
from django.core.exceptions import ValidationError
from django.template.loader import render_to_string
from xhtml2pdf import pisa
from django.utils import timezone
from django.utils.deconstruct import deconstructible

from .storage import PrivateReceiptStorage


@deconstructible
class ReceiptSizeValidator:
    limit = 10 * 1024 * 1024

    def __call__(self, value):
        if value.size > self.limit:
            raise ValidationError("Receipt images must be 10 MB or smaller.")

    def __eq__(self, other):
        return isinstance(other, self.__class__)


def receipt_upload_path(instance, filename):
    extension = filename.rsplit('.', 1)[-1].lower() if '.' in filename else 'jpg'
    return f"receipts/{timezone.localdate():%Y/%m}/{uuid.uuid4().hex}.{extension}"

class Customer(models.Model):
    name = models.CharField(max_length=150)
    email = models.EmailField(unique=True)
    phone = models.CharField(max_length=20, blank=True, null=True)
    billing_address = models.TextField(
        blank=True,
        default='',
        verbose_name='Billing address',
        help_text='Where the bill goes.',
    )
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return self.name


class Property(models.Model):
    """One place where work happens. A customer can have more than one."""

    customer = models.ForeignKey(Customer, on_delete=models.CASCADE, related_name='properties')
    label = models.CharField(
        max_length=100,
        default='Main property',
        help_text='A short name for this place, for example Home or King St rental.',
    )
    service_address = models.TextField(verbose_name='Service address')
    estimated_square_footage = models.PositiveIntegerField(
        default=0,
        verbose_name='Estimated square footage',
        validators=[MaxValueValidator(1000000)],
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ('customer__name', 'label')
        verbose_name = 'property'
        verbose_name_plural = 'properties'

    def __str__(self):
        return f"{self.customer.name} — {self.label}"


class Quote(models.Model):
    STATUS_CHOICES = [
        ('pending', 'Pending Review'),
        ('converted', 'Converted to Invoice'),
        ('expired', 'Expired / Rejected'),
    ]
    TIME_WINDOW_CHOICES = [
        ('morning', 'Morning (8 am - 12 pm)'),
        ('afternoon', 'Afternoon (12 pm - 4 pm)'),
        ('evening', 'Evening (4 pm - 8 pm)'),
        ('anytime', 'Any time that day'),
    ]
    customer = models.ForeignKey(Customer, on_delete=models.CASCADE, related_name='quotes')
    property = models.ForeignKey(
        Property,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='quotes',
        verbose_name='Property',
        help_text='Where the work happens.',
    )
    service_type = models.CharField(max_length=100)
    estimated_square_footage = models.PositiveIntegerField(
        default=0,
        validators=[MaxValueValidator(1000000)],
    )
    notes = models.TextField(blank=True, null=True)
    estimated_total = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        validators=[MaxValueValidator(Decimal('99999999.99'))],
    )
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='pending')
    requested_date = models.DateField(
        null=True,
        blank=True,
        verbose_name='Requested date',
        help_text='The day the customer asked for.',
    )
    requested_time_window = models.CharField(
        max_length=20,
        choices=TIME_WINDOW_CHOICES,
        default='anytime',
        verbose_name='Requested time',
    )
    scheduled_start = models.DateTimeField(
        null=True,
        blank=True,
        verbose_name='Scheduled start',
        help_text='When you will start the work.',
    )
    scheduled_end = models.DateTimeField(
        null=True,
        blank=True,
        verbose_name='Scheduled end',
        help_text='When you expect to finish.',
    )
    created_at = models.DateTimeField(auto_now_add=True)

    def clean(self):
        super().clean()
        if self.scheduled_start and self.scheduled_end and self.scheduled_end <= self.scheduled_start:
            raise ValidationError({'scheduled_end': 'The end time must be after the start time.'})

    @classmethod
    def schedule_clashes(cls, start, end=None, exclude_id=None):
        """Return the booked quotes whose time overlaps the given start and end."""
        if start is None:
            return cls.objects.none()
        end = end or start
        clashes = (
            cls.objects.select_related('customer')
            .exclude(status='expired')
            .filter(scheduled_start__lt=end)
            .filter(
                models.Q(scheduled_end__gt=start)
                | models.Q(scheduled_end__isnull=True, scheduled_start__gte=start)
            )
        )
        if exclude_id:
            clashes = clashes.exclude(pk=exclude_id)
        return clashes.order_by('scheduled_start')

    def __str__(self):
        return f"Quote #{self.id} - {self.customer.name} ({self.service_type})"


class InvoiceNumberSequence(models.Model):
    """The highest invoice number handed out so far. It only goes up."""

    last_number = models.PositiveIntegerField(default=1000)


class ReleasedInvoiceNumber(models.Model):
    """A number from a deleted invoice that was never sent, free to use again."""

    number = models.PositiveIntegerField(unique=True)
    released_at = models.DateTimeField(auto_now_add=True)


class Invoice(models.Model):
    STATUS_CHOICES = [
        ('unpaid', 'Unpaid'),
        ('paid', 'Paid'),
        ('cancelled', 'Cancelled'),
    ]
    customer = models.ForeignKey(Customer, on_delete=models.CASCADE, related_name='invoices')
    originating_quote = models.OneToOneField(Quote, on_delete=models.SET_NULL, null=True, blank=True, related_name='invoice')
    invoice_number = models.CharField(max_length=50, unique=True, editable=False)
    issue_date = models.DateField(auto_now_add=True)
    paid_date = models.DateField(null=True, blank=True)
    due_date = models.DateField()
    final_amount = models.DecimalField(max_digits=10, decimal_places=2)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='unpaid')
    billing_address = models.TextField(
        blank=True,
        null=True,
        verbose_name='Billing address',
        help_text='Filled from the customer when left empty.',
    )
    service_address = models.TextField(
        blank=True,
        null=True,
        verbose_name='Service address',
        help_text='Filled from the customer when left empty.',
    )
    created_at = models.DateTimeField(auto_now_add=True)

    # Tracking fields for pdf management
    pdf_generated = models.BooleanField(default=False, verbose_name="PDF Generated")
    pdf_emailed = models.BooleanField(default=False, verbose_name="Emailed to Client")

    def save(self, *args, **kwargs):
            if self.status == 'paid' and self.paid_date is None:
                self.paid_date = timezone.localdate()
            elif self.status != 'paid':
                self.paid_date = None

            update_fields = kwargs.get('update_fields')
            if update_fields is not None and 'status' in update_fields:
                kwargs['update_fields'] = set(update_fields) | {'paid_date'}

            # Assign sequential invoice numbers (e.g., INV-1001).
            if not self.invoice_number:
                self.invoice_number = f"INV-{allocate_invoice_number()}"
                
            if not self.due_date:
                self.due_date = datetime.date.today() + datetime.timedelta(days=14)

            # Copy the addresses onto this bill the first time it is saved.
            if self.customer_id:
                customer = self.customer
                if not self.billing_address:
                    self.billing_address = customer.billing_address
                if not self.service_address:
                    self.service_address = self.default_service_address(customer)
                
            super().save(*args, **kwargs)

    def default_service_address(self, customer):
        """Return the service address of the property this bill was quoted for."""
        quote = self.originating_quote if self.originating_quote_id else None
        if quote is not None and quote.property_id:
            return quote.property.service_address
        first_property = customer.properties.first()
        if first_property is not None:
            return first_property.service_address
        return customer.billing_address

    def __str__(self):
        return f"{self.invoice_number} - {self.customer.name} (${self.final_amount})"

    def build_line_items(self):
        """Return the priced line items and subtotal used in the invoice PDF."""
        quote = self.originating_quote
        if quote is None:
            return (
                [{
                    'description': 'Custom Groundskeeping Assignment / General Services',
                    'metric': 'Flat Rate',
                    'total': self.final_amount,
                }],
                self.final_amount,
            )

        line_items = []
        subtotal = Decimal('0.00')
        sq_ft = quote.estimated_square_footage

        if "Basic Cut" in quote.service_type:
            if sq_ft <= 5000:
                cut_price = Decimal('35.00')
            else:
                intervals = math.ceil((sq_ft - 5000) / 1000)
                cut_price = Decimal('35.00') + (Decimal(str(intervals)) * Decimal('5.00'))

            line_items.append({
                'description': 'Lawn Maintenance: Basic Cut (Mow & Blow)',
                'metric': f'{sq_ft:,} Sq Ft',
                'total': cut_price,
            })
            subtotal += cut_price

            if "Edging" in quote.service_type:
                edge_price = Decimal('10.00')
                if sq_ft > 5000:
                    intervals = math.ceil((sq_ft - 5000) / 1000)
                    edge_price += (Decimal(str(intervals)) * Decimal('5.00'))

                line_items.append({
                    'description': 'Lawn Maintenance Add-on: Professional Edging',
                    'metric': f'{sq_ft:,} Sq Ft',
                    'total': edge_price,
                })
                subtotal += edge_price

        elif "Weeding" in quote.service_type:
            hours = 1
            if "(" in quote.service_type and "Hours)" in quote.service_type:
                try:
                    first_split = quote.service_type.split('(')[1]
                    hours = int(first_split.split(' ')[0])
                except (ValueError, IndexError):
                    hours = 1

            weeding_price = Decimal(str(hours)) * Decimal('40.00')
            line_items.append({
                'description': 'Property Garden Maintenance: Routine Weeding',
                'metric': f'{hours} Hours billed @ $40/hr',
                'total': weeding_price,
            })
            subtotal += weeding_price

        else:
            line_items.append({
                'description': quote.service_type or 'Groundskeeping Service',
                'metric': f'{sq_ft:,} Sq Ft' if sq_ft else 'Flat Rate',
                'total': self.final_amount,
            })
            subtotal = self.final_amount

        return line_items, subtotal

    def send_billing_email(self):
        """Compiles an itemized spreadsheet-styled PDF and emails it directly to the customer."""
        subject = f"Invoice {self.invoice_number} from Roonscapes Lawn & Garden"
        
        message_body = (
            f"Hello {self.customer.name},\n\n"
            f"Thank you for your business! Your latest property maintenance invoice is ready for review.\n\n"
            f"Invoice Number: {self.invoice_number}\n"
            f"Total Due:      ${self.final_amount:,.2f}\n"
            f"Due Date:       {self.due_date}\n\n"
            f"We have attached a complete itemized spreadsheet breakdown copy to this email for your financial records.\n\n"
            f"Best regards,\n"
            f"Roonscapes Lawn & Garden Team"
        )
        
        line_items, subtotal = self.build_line_items()

        context_data = {
            'invoice': self,
            'line_items': line_items,
            'subtotal': subtotal,
        }
        
        html_string = render_to_string('admin/invoice_pdf.html', context_data)
        
        pdf_buffer = io.BytesIO()
        pisa.CreatePDF(io.BytesIO(html_string.encode("utf-8")), dest=pdf_buffer)
        pdf_data = pdf_buffer.getvalue()
        pdf_buffer.close()

        email = EmailMessage(
            subject=subject,
            body=message_body,
            to=[self.customer.email]
        )

        filename = f"Invoice_{self.invoice_number}.pdf"
        email.attach(filename, pdf_data, 'application/pdf')
        email.send(fail_silently=False)

        self.pdf_generated = True
        self.pdf_emailed = True
        self.save()


def invoice_number_value(text):
    """Return the number in INV-1001, or None when the text is not that shape."""
    if not text:
        return None
    try:
        return int(str(text).split('-')[1])
    except (IndexError, ValueError):
        return None


def highest_invoice_number():
    """Return the highest number used by an invoice that still exists."""
    numbers = [invoice_number_value(value) for value in Invoice.objects.values_list('invoice_number', flat=True)]
    return max((number for number in numbers if number is not None), default=1000)


def allocate_invoice_number():
    """Next number: the lowest released number, else one past the highest number used.

    The counter is locked for the whole call, and it always ends at or above the
    number handed out, so a number is never handed out twice.
    """
    with transaction.atomic():
        sequence, created = InvoiceNumberSequence.objects.select_for_update().get_or_create(pk=1)
        if created:
            sequence.last_number = max(sequence.last_number, highest_invoice_number())
            sequence.save(update_fields=['last_number'])

        released = ReleasedInvoiceNumber.objects.select_for_update().order_by('number').first()
        if released is None:
            sequence.last_number += 1
            sequence.save(update_fields=['last_number'])
            return sequence.last_number

        number = released.number
        released.delete()
        if number > sequence.last_number:
            sequence.last_number = number
            sequence.save(update_fields=['last_number'])
        return number


class Transaction(models.Model):
    TYPE_CHOICES = [
        ('income', 'Income'),
        ('expense', 'Expense'),
    ]

    transaction_type = models.CharField(max_length=10, choices=TYPE_CHOICES)
    date = models.DateField(default=timezone.localdate)
    merchant = models.CharField(max_length=120, blank=True)
    category = models.CharField(max_length=80)
    description = models.CharField(max_length=200, blank=True)
    subtotal = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    tax_amount = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default=Decimal('0.00'),
        validators=[MinValueValidator(Decimal('0.00'))],
    )
    amount = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        validators=[MinValueValidator(Decimal('0.01'))],
    )
    receipt = models.ImageField(
        upload_to=receipt_upload_path,
        storage=PrivateReceiptStorage(),
        blank=True,
        validators=[
            FileExtensionValidator(allowed_extensions=['jpg', 'jpeg', 'png', 'webp']),
            ReceiptSizeValidator(),
        ],
    )
    source_invoice = models.OneToOneField(
        Invoice,
        on_delete=models.CASCADE,
        related_name='income_transaction',
        null=True,
        blank=True,
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ('-date', '-created_at')
        verbose_name = 'income / expense entry'
        verbose_name_plural = 'income / expense entries'

    def __str__(self):
        return f"{self.get_transaction_type_display()}: ${self.amount:,.2f} - {self.category}"
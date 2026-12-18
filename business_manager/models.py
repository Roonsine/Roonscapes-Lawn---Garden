import uuid
import datetime
import io
import math
from decimal import Decimal, ROUND_HALF_UP
from django.conf import settings
from django.db import models, transaction
from django.core.validators import FileExtensionValidator, MaxValueValidator, MinValueValidator
from django.core.mail import EmailMessage, send_mail
from django.core.exceptions import ValidationError
from django.template.loader import render_to_string
from xhtml2pdf import pisa
from django.utils import timezone
from django.utils.deconstruct import deconstructible

from .storage import PrivateReceiptStorage

# Payment line used on invoices and reminders when the business profile footer is blank.
DEFAULT_PAYMENT_NOTE = 'Remit Payment via Interac e-Transfer to: Roonsine@roonscapeslawngarden.com'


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

class BusinessProfile(models.Model):
    """The one record with your business details, shown on every invoice."""

    business_name = models.CharField(max_length=150, default='Roonscapes Lawn & Garden')
    email = models.EmailField(blank=True, default='')
    phone = models.CharField(max_length=30, blank=True, default='')
    address = models.TextField(
        blank=True,
        default='',
        verbose_name='Business address',
        help_text='Shown at the top of every invoice.',
    )
    hst_number = models.CharField(
        max_length=30,
        blank=True,
        default='',
        verbose_name='HST number',
        help_text='Leave blank if you are not registered for HST.',
    )
    tax_rate = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        default=Decimal('0.00'),
        verbose_name='HST rate (%)',
        help_text='Tax percent added to new invoices. Leave at 0 if you do not charge HST.',
    )
    invoice_footer = models.TextField(
        blank=True,
        default='',
        verbose_name='Invoice footer',
        help_text='Payment note shown at the bottom of every invoice. Leave blank for the default e-transfer line.',
    )

    class Meta:
        verbose_name = 'business profile'
        verbose_name_plural = 'Business profile'

    @classmethod
    def load(cls):
        profile, _ = cls.objects.get_or_create(pk=1)
        return profile

    def __str__(self):
        return self.business_name or 'Business profile'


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
    notes = models.TextField(
        blank=True,
        default='',
        help_text='General notes about this customer. Shown on the overview page.',
    )
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return self.name

    def delete(self, *args, **kwargs):
        """Keep a customer that has an emailed bill, so the bill and its number stay."""
        sent_invoices = self.invoices.filter(pdf_emailed=True)
        if sent_invoices.exists():
            raise models.ProtectedError(
                'This customer has an invoice that was emailed to them. '
                'That bill and its number must stay, so the customer cannot be deleted.',
                sent_invoices,
            )
        return super().delete(*args, **kwargs)


class Property(models.Model):
    """One place where work happens. A customer can have more than one."""

    customer = models.ForeignKey(Customer, on_delete=models.CASCADE, related_name='properties')
    label = models.CharField(
        max_length=100,
        blank=True,
        default='',
        help_text='Filled from the customer name and address when left blank. Edit it if you want a shorter name.',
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

    def auto_label(self):
        """Return the default label: Customer name - Customer address."""
        name = ' '.join((self.customer.name or '').split()) if self.customer_id else ''
        address = self.service_address or (self.customer.billing_address if self.customer_id else '')
        address = ' '.join((address or '').split())
        return ' - '.join(part for part in (name, address) if part)[:100]

    def save(self, *args, **kwargs):
        if not (self.label or '').strip():
            self.label = self.auto_label()
            update_fields = kwargs.get('update_fields')
            if update_fields is not None:
                kwargs['update_fields'] = set(update_fields) | {'label'}
        super().save(*args, **kwargs)

    def __str__(self):
        if self.label and self.customer_id and self.label.startswith(self.customer.name):
            return self.label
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
    JOB_STATUS_CHOICES = [
        ('booked', 'Booked'),
        ('done', 'Done'),
        ('cancelled', 'Cancelled'),
        ('no_show', 'No-show'),
    ]
    FREQUENCY_CHOICES = [
        ('one_off', 'One-off'),
        ('weekly', 'Every week'),
        ('biweekly', 'Every 2 weeks'),
        ('monthly', 'Every month'),
    ]
    FREQUENCY_DAYS = {'weekly': 7, 'biweekly': 14, 'monthly': 30}
    job_status = models.CharField(
        max_length=20,
        choices=JOB_STATUS_CHOICES,
        default='booked',
        verbose_name='Job status',
        help_text='Set Done, Cancelled or No-show after the visit.',
    )
    completed_at = models.DateTimeField(
        null=True,
        blank=True,
        verbose_name='Completed at',
        help_text='When the work was finished. Filled in when you mark the job Done.',
    )
    job_notes = models.TextField(
        blank=True,
        default='',
        verbose_name='Job notes',
        help_text='What was done on site, access details, anything to remember.',
    )
    service_frequency = models.CharField(
        max_length=20,
        choices=FREQUENCY_CHOICES,
        default='one_off',
        verbose_name='Repeat',
    )
    repeat_until = models.DateField(
        null=True,
        blank=True,
        verbose_name='Repeat until',
        help_text='Leave blank to keep repeating until you stop it.',
    )
    created_at = models.DateTimeField(auto_now_add=True)

    def clean(self):
        super().clean()
        if self.scheduled_start and self.scheduled_end and self.scheduled_end <= self.scheduled_start:
            raise ValidationError({'scheduled_end': 'The end time must be after the start time.'})

    def save(self, *args, **kwargs):
        if self.job_status == 'done' and self.completed_at is None:
            self.completed_at = timezone.now()
            update_fields = kwargs.get('update_fields')
            if update_fields is not None:
                kwargs['update_fields'] = set(update_fields) | {'completed_at'}
        super().save(*args, **kwargs)

    def book_next_visit(self):
        """Book the next visit of a repeating job. Returns the new quote, or None."""
        days = self.FREQUENCY_DAYS.get(self.service_frequency)
        if not days or self.job_status != 'done' or self.scheduled_start is None or not self.customer_id:
            return None

        next_start = self.scheduled_start + datetime.timedelta(days=days)
        next_end = self.scheduled_end + datetime.timedelta(days=days) if self.scheduled_end else None
        next_day = timezone.localtime(next_start).date()
        if self.repeat_until and next_day > self.repeat_until:
            return None

        already_booked = Quote.objects.filter(
            customer_id=self.customer_id,
            property_id=self.property_id,
            scheduled_start=next_start,
        ).exclude(job_status__in=['cancelled', 'no_show']).exists()
        if already_booked:
            return None

        return Quote.objects.create(
            customer_id=self.customer_id,
            property_id=self.property_id,
            service_type=self.service_type,
            estimated_square_footage=self.estimated_square_footage,
            notes=self.notes,
            estimated_total=self.estimated_total,
            status='pending',
            requested_date=next_day,
            requested_time_window=self.requested_time_window,
            scheduled_start=next_start,
            scheduled_end=next_end,
            service_frequency=self.service_frequency,
            repeat_until=self.repeat_until,
            job_status='booked',
        )

    @classmethod
    def schedule_clashes(cls, start, end=None, exclude_id=None):
        """Return the booked quotes whose time overlaps the given start and end."""
        if start is None:
            return cls.objects.none()
        end = end or start
        clashes = (
            cls.objects            .select_related('customer')
            .exclude(status='expired')
            .exclude(job_status__in=['cancelled', 'no_show'])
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


PAYMENT_METHOD_CHOICES = [
    ('etransfer', 'e-Transfer'),
    ('cash', 'Cash'),
    ('cheque', 'Cheque'),
    ('card', 'Card'),
    ('other', 'Other'),
]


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
    subtotal = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        null=True,
        verbose_name='Subtotal (before tax)',
        help_text='The price before tax. The tax and the total are worked out when you save.',
    )
    tax_rate = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        default=Decimal('0.00'),
        verbose_name='HST rate (%)',
        help_text='Leave at 0 if you do not charge HST.',
    )
    tax_amount = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default=Decimal('0.00'),
        verbose_name='HST amount',
    )
    final_amount = models.DecimalField(max_digits=10, decimal_places=2)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='unpaid')
    payment_method = models.CharField(
        max_length=20,
        choices=PAYMENT_METHOD_CHOICES,
        blank=True,
        default='',
        verbose_name='Payment method',
        help_text='How the customer paid.',
    )
    paid_into_account = models.CharField(
        max_length=100,
        blank=True,
        default='',
        verbose_name='Paid into account',
        help_text='For example Business chequing or Cash on hand.',
    )
    payment_reference = models.CharField(
        max_length=200,
        blank=True,
        default='',
        verbose_name='Reference or note',
        help_text='Optional. For example an e-transfer reference or cheque number.',
    )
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
    last_reminder_sent = models.DateTimeField(
        null=True,
        blank=True,
        editable=False,
        verbose_name='Last reminder sent',
    )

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

            # The subtotal is the price before tax. The tax and total follow from it.
            if self.subtotal is None:
                self.subtotal = self.final_amount if self.final_amount is not None else Decimal('0.00')
            self.subtotal = Decimal(str(self.subtotal))
            self.tax_rate = Decimal(str(self.tax_rate)) if self.tax_rate is not None else Decimal('0.00')
            self.tax_amount = (self.subtotal * self.tax_rate / Decimal('100')).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
            self.final_amount = self.subtotal + self.tax_amount
            if update_fields is not None and {'subtotal', 'tax_rate'} & set(update_fields):
                kwargs['update_fields'] = set(update_fields) | {'tax_amount', 'final_amount'}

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
        profile = BusinessProfile.load()
        business_name = profile.business_name or 'Roonscapes Lawn & Garden'
        subject = f"Invoice {self.invoice_number} from {business_name}"

        tax_lines = ''
        if self.tax_amount:
            tax_lines = (
                f"Subtotal:       ${self.subtotal:,.2f}\n"
                f"HST ({self.tax_rate:g}%):    ${self.tax_amount:,.2f}\n"
            )

        message_body = (
            f"Hello {self.customer.name},\n\n"
            f"Thank you for your business! Your latest property maintenance invoice is ready for review.\n\n"
            f"Invoice Number: {self.invoice_number}\n"
            f"{tax_lines}"
            f"Total Due:      ${self.final_amount:,.2f}\n"
            f"Due Date:       {self.due_date}\n\n"
            f"We have attached a complete itemized spreadsheet breakdown copy to this email for your financial records.\n\n"
            f"Best regards,\n"
            f"{business_name}"
        )
        
        line_items, subtotal = self.build_line_items()

        context_data = {
            'invoice': self,
            'profile': profile,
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

    def payment_note(self):
        """Return the payment note shown on the invoice, or the default e-transfer line."""
        profile = BusinessProfile.load()
        return (profile.invoice_footer or '').strip() or DEFAULT_PAYMENT_NOTE

    def send_payment_reminder(self):
        """Email the customer a short reminder that this invoice is past due."""
        profile = BusinessProfile.load()
        business_name = profile.business_name or 'Roonscapes Lawn & Garden'
        days_overdue = (timezone.localdate() - self.due_date).days
        day_word = 'day' if days_overdue == 1 else 'days'
        subject = f"Payment reminder: Invoice {self.invoice_number} from {business_name}"
        lines = [
            f"Hello {self.customer.name},",
            "",
            f"This is a friendly reminder that invoice {self.invoice_number} is now {days_overdue} {day_word} past due.",
            "",
            f"Invoice number: {self.invoice_number}",
            f"Amount due: ${self.final_amount:,.2f}",
            f"Due date: {self.due_date:%b} {self.due_date.day}, {self.due_date.year}",
            "",
            self.payment_note(),
        ]
        contact = []
        if profile.phone:
            contact.append(f"call {profile.phone}")
        if profile.email:
            contact.append(f"email {profile.email}")
        if contact:
            lines.extend(['', 'If you have any questions, ' + ' or '.join(contact) + '.'])
        lines.extend(['', 'Thank you,', business_name])
        send_mail(
            subject,
            '\n'.join(lines),
            settings.DEFAULT_FROM_EMAIL,
            [self.customer.email],
            fail_silently=False,
        )
        self.last_reminder_sent = timezone.now()
        self.save(update_fields=['last_reminder_sent'])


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


CATEGORY_INVOICE_PAYMENT = 'Invoice payment'
CATEGORY_OTHER_INCOME = 'Other income'
CATEGORY_RECEIPT_PURCHASE = 'Receipt purchase'
CATEGORY_OTHER_EXPENSE = 'Other expense'
INCOME_CATEGORY_GROUP = 'Income'


def _category_group(group, labels):
    return (group, [(label, label) for label in labels])


CATEGORY_CHOICES = [
    _category_group(INCOME_CATEGORY_GROUP, [CATEGORY_INVOICE_PAYMENT, CATEGORY_OTHER_INCOME]),
    _category_group('Job materials & supplies', ['Plants, soil & mulch', 'Tools & supplies', 'Equipment & repairs']),
    _category_group('Vehicle & equipment', ['Fuel', 'Vehicle maintenance', 'Equipment rental']),
    _category_group('Business overhead', [
        'Insurance',
        'Phone & internet',
        'Software & bank fees',
        'Advertising & marketing',
        'Licences & permits',
        'Professional fees',
    ]),
    _category_group('Other', [CATEGORY_RECEIPT_PURCHASE, CATEGORY_OTHER_EXPENSE]),
]

INCOME_CATEGORIES = {CATEGORY_INVOICE_PAYMENT, CATEGORY_OTHER_INCOME}


def category_group_for(category):
    """Return the heading of the group that holds this category."""
    for group, options in CATEGORY_CHOICES:
        if any(value == category for value, _ in options):
            return group
    return ''


class Transaction(models.Model):
    TYPE_CHOICES = [
        ('income', 'Income'),
        ('expense', 'Expense'),
    ]

    transaction_type = models.CharField(max_length=10, choices=TYPE_CHOICES)
    date = models.DateField(default=timezone.localdate)
    merchant = models.CharField(max_length=120, blank=True)
    category = models.CharField(max_length=80, choices=CATEGORY_CHOICES)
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
    payment_method = models.CharField(
        max_length=20,
        choices=PAYMENT_METHOD_CHOICES,
        blank=True,
        default='',
        verbose_name='Payment method',
        help_text='How the money was received.',
    )
    paid_into_account = models.CharField(
        max_length=100,
        blank=True,
        default='',
        verbose_name='Paid into account',
        help_text='Where the money went.',
    )
    payment_reference = models.CharField(
        max_length=200,
        blank=True,
        default='',
        verbose_name='Reference or note',
        help_text='Optional. For example an e-transfer reference or cheque number.',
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

    def clean(self):
        super().clean()
        if not self.category:
            return
        if self.transaction_type == 'income' and self.category not in INCOME_CATEGORIES:
            raise ValidationError({'category': 'Income entries need an income category, such as Invoice payment or Other income.'})
        if self.transaction_type == 'expense' and self.category in INCOME_CATEGORIES:
            raise ValidationError({'category': 'Expense entries need an expense category, not an income category.'})

    def __str__(self):
        return f"{self.get_transaction_type_display()}: ${self.amount:,.2f} - {self.get_category_display()}"
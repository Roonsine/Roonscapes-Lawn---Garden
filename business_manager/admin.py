import logging
import mimetypes
import datetime
from decimal import Decimal
from django import forms
from django.contrib import admin
from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.http import FileResponse, HttpResponseNotAllowed, HttpResponseNotFound, JsonResponse
from django.db.models import Sum
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import path
from unfold.admin import ModelAdmin, TabularInline
from django.urls import reverse
from django.utils.dateparse import parse_datetime
from django.utils.html import format_html
from django.utils import timezone

# Import your database tables directly from models.py
from .models import BusinessProfile, Customer, Property, Quote, Invoice, Transaction, category_group_for
from .receipt_ocr import OCRUnavailable, ReceiptOCRError, extract_receipt_image

logger = logging.getLogger(__name__)

# ========================================================
# 1. MODEL DASHBOARDS & AUTOMATION UTILITIES
# ========================================================

class CustomerChoiceField(forms.ModelChoiceField):
    """Show the customer name plus the first address line in the dropdown."""

    def label_from_instance(self, obj):
        address = obj.billing_address
        if address:
            first_line = address.strip().splitlines()[0].strip()
            if first_line:
                return f"{obj.name} — {first_line}"
        return obj.name


class CustomerAddressMixin:
    """Show the addresses that belong to the quote or invoice on its form."""

    @admin.display(description='Addresses on file')
    def customer_address(self, obj):
        if not (obj and obj.customer_id):
            return '—'
        rows = []
        selected_property = getattr(obj, 'property', None)
        if selected_property is not None:
            rows.append(f'{selected_property.label}: {selected_property.service_address}')
        if obj.customer.billing_address:
            rows.append(f'Billing: {obj.customer.billing_address}')
        if not rows:
            return '↳ No address on file yet. Add a property to the customer.'
        return format_html(
            '<div style="white-space: pre-line;">{}</div>',
            '\n'.join(rows),
        )

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == 'customer':
            kwargs['form_class'] = CustomerChoiceField
        return super().formfield_for_foreignkey(db_field, request, **kwargs)


def job_range(quote):
    """Return the booked start and end of a quote as local times."""
    start = timezone.localtime(quote.scheduled_start)
    end = timezone.localtime(quote.scheduled_end) if quote.scheduled_end else start
    return start, end


def jobs_overlap(first, second):
    """Return True when the booked times of two quotes overlap."""
    first_start, first_end = job_range(first)
    second_start, second_end = job_range(second)
    return first_start < second_end and second_start < first_end


class PropertyInline(TabularInline):
    model = Property
    extra = 1
    fields = ('label', 'service_address', 'estimated_square_footage')

    class Media:
        js = ('business_manager/property_label.js',)


class BusinessProfileAdmin(ModelAdmin):
    """The single business profile record."""

    fieldsets = [
        ('Business details', {'fields': ('business_name', 'email', 'phone', 'address')}),
        ('Tax', {
            'fields': ('hst_number', 'tax_rate'),
            'description': 'Leave the HST number blank and the rate at 0 if you do not charge HST.',
        }),
        ('Invoice footer', {'fields': ('invoice_footer',)}),
    ]

    def has_add_permission(self, request):
        return not BusinessProfile.objects.exists()

    def has_delete_permission(self, request, obj=None):
        return False

    def changelist_view(self, request, extra_context=None):
        profile = BusinessProfile.load()
        return redirect(reverse('admin:business_manager_businessprofile_change', args=[profile.pk]))


class CustomerAdmin(ModelAdmin):
    list_display = ('name', 'email', 'phone', 'billing_address', 'property_count', 'created_at', 'overview_link')
    search_fields = ('name', 'email', 'phone', 'billing_address', 'properties__service_address')
    list_per_page = 25
    inlines = [PropertyInline]
    readonly_fields = ('overview_link',)
    fieldsets = [
        ('Customer details', {
            'fields': ('overview_link', 'name', 'email', 'phone', 'billing_address', 'notes'),
        }),
    ]

    @admin.display(description='Properties')
    def property_count(self, obj):
        return obj.properties.count()

    @admin.display(description='Overview')
    def overview_link(self, obj):
        if not obj or not obj.pk:
            return 'Save this customer first to open the overview.'
        url = reverse('admin:business_manager_customer_overview', args=[obj.pk])
        return format_html(
            '<a href="{}" class="inline-block bg-emerald-700 hover:bg-emerald-800 text-white font-bold py-1 px-3 rounded text-xs">'
            'Open overview</a>',
            url,
        )

    def get_urls(self):
        custom_urls = [
            path(
                '<int:customer_id>/overview/',
                self.admin_site.admin_view(self.overview_view),
                name='business_manager_customer_overview',
            ),
        ]
        return custom_urls + super().get_urls()

    def overview_view(self, request, customer_id):
        """Show one customer's details, quotes, jobs, invoices and notes in one place."""
        if not self.has_view_permission(request):
            raise PermissionDenied
        customer = get_object_or_404(Customer, pk=customer_id)
        can_change = self.has_change_permission(request, customer)

        if request.method == 'POST':
            if not can_change:
                raise PermissionDenied
            customer.notes = (request.POST.get('notes') or '').strip()
            customer.save(update_fields=['notes'])
            self.message_user(request, 'Customer notes saved.', messages.SUCCESS)
            return redirect('admin:business_manager_customer_overview', customer_id=customer.pk)

        today = timezone.localdate()
        now = timezone.now()
        properties = list(customer.properties.all().order_by('label'))
        quotes = list(customer.quotes.select_related('property').order_by('-created_at', '-id'))
        scheduled_jobs = list(
            customer.quotes.select_related('property')
            .filter(scheduled_start__isnull=False)
            .order_by('scheduled_start', 'id')
        )
        jobs = [job for job in scheduled_jobs if job.scheduled_start >= now] + [
            job for job in reversed(scheduled_jobs) if job.scheduled_start < now
        ]
        invoices = list(customer.invoices.order_by('-issue_date', '-id'))
        for invoice in invoices:
            invoice.is_overdue = invoice.status == 'unpaid' and invoice.due_date < today

        amount_owed = customer.invoices.filter(status='unpaid').aggregate(
            total=Sum('final_amount')
        )['total'] or Decimal('0.00')
        overdue_amount = customer.invoices.filter(
            status='unpaid', due_date__lt=today
        ).aggregate(total=Sum('final_amount'))['total'] or Decimal('0.00')
        open_quotes_count = customer.quotes.filter(status='pending').count()
        can_view_quotes = (
            request.user.has_perm('business_manager.view_quote')
            or request.user.has_perm('business_manager.change_quote')
        )
        can_view_invoices = (
            request.user.has_perm('business_manager.view_invoice')
            or request.user.has_perm('business_manager.change_invoice')
        )
        context = {
            **self.admin_site.each_context(request),
            'title': f'Overview: {customer.name}',
            'customer': customer,
            'properties': properties,
            'quotes': quotes,
            'jobs': jobs,
            'invoices': invoices,
            'amount_owed': amount_owed,
            'overdue_amount': overdue_amount,
            'open_quotes_count': open_quotes_count,
            'can_edit_notes': can_change,
            'can_change_customer': can_change,
            'can_view_quotes': can_view_quotes,
            'can_view_invoices': can_view_invoices,
        }
        return render(request, 'admin/customer_overview.html', context)

    def has_delete_permission(self, request, obj=None):
        """A customer with an emailed bill stays, because the bill and its number must stay."""
        if obj is not None and obj.invoices.filter(pdf_emailed=True).exists():
            return False
        return super().has_delete_permission(request, obj)

    def get_deleted_objects(self, objs, request):
        deleted_objects, model_count, perms_needed, protected = super().get_deleted_objects(objs, request)
        if any(obj.invoices.filter(pdf_emailed=True).exists() for obj in objs):
            perms_needed.add('customers with an invoice that was emailed to them')
        return deleted_objects, model_count, perms_needed, protected


class PropertyAdmin(ModelAdmin):
    list_display = ('label', 'customer', 'service_address', 'estimated_square_footage', 'created_at')
    list_filter = ('customer',)
    search_fields = ('label', 'service_address', 'customer__name', 'customer__email')
    list_per_page = 25

    class Media:
        js = ('business_manager/property_label.js',)


class QuoteAdmin(CustomerAddressMixin, ModelAdmin):
    list_display = ('id', 'customer', 'property', 'service_type', 'estimated_total', 'status', 'job_status', 'requested_date', 'requested_time_window', 'scheduled_start', 'scheduled_end')
    list_filter = ('status', 'service_type', 'property', 'requested_date', 'requested_time_window', 'scheduled_start', 'created_at')
    search_fields = ('customer__name', 'customer__email', 'customer__billing_address', 'property__label', 'property__service_address', 'service_type')
    ordering = ('-created_at',)
    readonly_fields = ('customer_address', 'schedule_clashes', 'created_at')
    fieldsets = [
        ('Customer & Property', {'fields': ('customer', 'property', 'customer_address')}),
        ('Quote Details', {
            'fields': ('service_type', 'estimated_square_footage', 'estimated_total', 'status', 'notes'),
        }),
        ('Requested Time', {'fields': ('requested_date', 'requested_time_window')}),
        ('Scheduling', {
            'fields': ('scheduled_start', 'scheduled_end', 'schedule_clashes'),
            'description': 'Set the day, the start time and the end time you will do the work.',
        }),
        ('Job', {
            'fields': ('job_status', 'completed_at', 'job_notes', 'service_frequency', 'repeat_until'),
            'description': 'Fill this in after the visit. A repeating job books its next visit when you set it to Done.',
        }),
        ('System Timestamps', {'fields': ('created_at',), 'classes': ('collapse',)}),
    ]
    
    # Dropdown menu action shortcut to convert quotes
    actions = ['convert_quotes_to_invoices']

    class Media:
        js = ('business_manager/quote_schedule_check.js',)

    def get_urls(self):
        custom_urls = [
            path(
                'schedule/',
                self.admin_site.admin_view(self.schedule_view),
                name='business_manager_quote_schedule',
            ),
            path(
                'clashes/',
                self.admin_site.admin_view(self.clashes_view),
                name='business_manager_quote_clashes',
            ),
        ]
        return custom_urls + super().get_urls()

    @admin.display(description='Clashes')
    def schedule_clashes(self, obj):
        """Placeholder the form script fills with any clashing booking."""
        return format_html(
            '<div id="schedule-clash-warning" class="text-sm font-semibold" '
            'data-check-url="{}" data-quote-id="{}"></div>',
            reverse('admin:business_manager_quote_clashes'),
            obj.pk if obj else '',
        )

    @staticmethod
    def read_datetime(value):
        if not value:
            return None
        moment = parse_datetime(value)
        if moment is not None and timezone.is_naive(moment):
            moment = timezone.make_aware(moment)
        return moment

    def clashes_view(self, request):
        """Return the booked quotes that overlap a proposed time, for the quote form."""
        start = self.read_datetime(request.GET.get('start'))
        end = self.read_datetime(request.GET.get('end')) or start
        exclude_id = request.GET.get('exclude') or None
        if start is None:
            return JsonResponse({'clashes': []})

        clashes = Quote.schedule_clashes(start, end, exclude_id=exclude_id)
        payload = [
            {
                'id': quote.id,
                'customer': quote.customer.name,
                'start': timezone.localtime(quote.scheduled_start).strftime('%b %d, %I:%M %p'),
                'end': timezone.localtime(quote.scheduled_end).strftime('%I:%M %p') if quote.scheduled_end else '',
                'url': reverse('admin:business_manager_quote_change', args=[quote.id]),
            }
            for quote in clashes
        ]
        return JsonResponse({'clashes': payload})

    def save_model(self, request, obj, form, change):
        previous_job_status = None
        if change and obj.pk:
            previous_job_status = (
                Quote.objects.filter(pk=obj.pk).values_list('job_status', flat=True).first()
            )
        super().save_model(request, obj, form, change)
        clashes = Quote.schedule_clashes(obj.scheduled_start, obj.scheduled_end, exclude_id=obj.pk)
        if clashes:
            names = ', '.join(f'#{quote.id} {quote.customer.name}' for quote in clashes)
            self.message_user(request, f'This booking overlaps: {names}.', messages.WARNING)
        if obj.job_status == 'done' and previous_job_status != 'done':
            next_visit = obj.book_next_visit()
            if next_visit is not None:
                day = timezone.localtime(next_visit.scheduled_start).strftime('%b %d, %Y at %I:%M %p')
                self.message_user(
                    request,
                    f'Next visit booked: quote #{next_visit.id} on {day}.',
                    messages.SUCCESS,
                )

    def schedule_view(self, request):
        """Show the booked work for the next 30 days and mark jobs that overlap."""
        today = timezone.localdate()
        horizon = today + datetime.timedelta(days=30)

        upcoming = (
            Quote.objects.select_related('customer', 'property')
            .exclude(status='expired')
            .filter(scheduled_start__date__gte=today, scheduled_start__date__lte=horizon)
            .order_by('scheduled_start')
        )

        jobs_by_day = {}
        for quote in upcoming:
            day = timezone.localtime(quote.scheduled_start).date()
            jobs_by_day.setdefault(day, []).append(quote)

        days = []
        for day in sorted(jobs_by_day):
            jobs = sorted(jobs_by_day[day], key=lambda job: job.scheduled_start)
            active_jobs = [job for job in jobs if job.job_status not in ('cancelled', 'no_show')]
            for job in active_jobs:
                clashes = [other for other in active_jobs if other.id != job.id and jobs_overlap(job, other)]
                job.clash_text = ', '.join(f'#{other.id}' for other in clashes)
            days.append({'date': day, 'jobs': jobs})

        waiting = (
            Quote.objects.select_related('customer', 'property')
            .filter(scheduled_start__isnull=True, status='pending')
            .order_by('requested_date', 'id')
        )

        context = {
            **self.admin_site.each_context(request),
            'title': 'Schedule',
            'days': days,
            'waiting': waiting,
            'horizon': horizon,
            'can_change_quotes': self.has_change_permission(request),
        }
        return render(request, 'admin/quote_schedule.html', context)

    @admin.action(description="Convert selected pending quotes to unpaid invoices", permissions=['change'])
    def convert_quotes_to_invoices(self, request, queryset):
        """Batch processes selected pending customer estimates into official unpaid bills."""
        pending_quotes = queryset.filter(status='pending')
        converted_count = 0

        profile = BusinessProfile.load()
        for quote in pending_quotes:
            Invoice.objects.create(
                customer=quote.customer,
                originating_quote=quote,
                due_date=datetime.date.today() + datetime.timedelta(days=14),
                subtotal=quote.estimated_total,
                tax_rate=profile.tax_rate,
                status='unpaid'
            )
            quote.status = 'converted'
            quote.save()
            converted_count += 1

        if converted_count > 0:
            self.message_user(request, f"Successfully processed {converted_count} quote(s) into actionable invoices.", messages.SUCCESS)
        else:
            self.message_user(request, "No invoices were created. Make sure the quotes you selected are marked as 'Pending Review'.", messages.WARNING)


class InvoiceAdmin(CustomerAddressMixin, ModelAdmin):
    list_display = ('invoice_number', 'customer', 'final_amount', 'status', 'paid_date', 'payment_method', 'paid_into_account', 'pdf_generated', 'pdf_emailed', 'download_pdf_button', 'due_date')
    list_filter = ('status', 'pdf_generated', 'pdf_emailed', 'due_date')
    search_fields = ('invoice_number', 'customer__name', 'customer__email', 'customer__billing_address', 'service_address')
    readonly_fields = ('invoice_number', 'issue_date', 'created_at', 'customer_address', 'tax_amount', 'final_amount', 'last_reminder_sent')
    ordering = ('-issue_date',)

    def get_changeform_initial_data(self, request):
        initial = super().get_changeform_initial_data(request)
        initial.setdefault('tax_rate', BusinessProfile.load().tax_rate)
        return initial
    
    actions = ['email_selected_invoices']


    def download_pdf_button(self, obj):
            """Generates a styled, clickable down-arrow button right inside the table row grid."""
            download_url = reverse('download_invoice_pdf', args=[obj.id])
            return format_html(
                '<a href="{}" class="bg-slate-800 text-white hover:bg-slate-700 font-bold py-1 px-3 rounded text-xs transition-colors inline-block">⬇️ Download PDF</a>',
                download_url
            )
    download_pdf_button.short_description = "Actions" # Table column header text title


    def has_delete_permission(self, request, obj=None):
        """A bill that was emailed to a customer keeps its record and its number."""
        if obj is not None and obj.pdf_emailed:
            return False
        return super().has_delete_permission(request, obj)

    def get_deleted_objects(self, objs, request):
        deleted_objects, model_count, perms_needed, protected = super().get_deleted_objects(objs, request)
        if any(obj.pdf_emailed for obj in objs):
            perms_needed.add('invoices that were emailed to a customer')
        return deleted_objects, model_count, perms_needed, protected

    def get_urls(self):
        custom_urls = [
            path(
                'overdue/',
                self.admin_site.admin_view(self.overdue_view),
                name='business_manager_invoice_overdue',
            ),
            path(
                'overdue/<int:invoice_id>/send-reminder/',
                self.admin_site.admin_view(self.send_reminder_view),
                name='business_manager_invoice_send_reminder',
            ),
        ]
        return custom_urls + super().get_urls()

    def overdue_view(self, request):
        """Show unpaid invoices whose due date has passed, oldest first."""
        if not self.has_view_permission(request):
            raise PermissionDenied
        today = timezone.localdate()
        invoices = list(
            Invoice.objects.select_related('customer')
            .filter(status='unpaid', due_date__lt=today)
            .order_by('due_date', 'invoice_number')
        )
        for invoice in invoices:
            invoice.days_overdue = (today - invoice.due_date).days
        total_owed = sum((invoice.final_amount for invoice in invoices), Decimal('0.00'))
        context = {
            **self.admin_site.each_context(request),
            'title': 'Overdue invoices',
            'invoices': invoices,
            'total_owed': total_owed,
            'can_send': self.has_change_permission(request),
        }
        return render(request, 'admin/invoice_overdue.html', context)

    def send_reminder_view(self, request, invoice_id):
        """Send one payment reminder email, then return to the overdue list."""
        if request.method != 'POST':
            return HttpResponseNotAllowed(['POST'])
        if not self.has_change_permission(request):
            raise PermissionDenied
        invoice = get_object_or_404(Invoice.objects.select_related('customer'), pk=invoice_id)
        if invoice.status != 'unpaid' or invoice.due_date >= timezone.localdate():
            self.message_user(
                request,
                f"Invoice {invoice.invoice_number} is not overdue, so no reminder was sent.",
                messages.WARNING,
            )
            return redirect('admin:business_manager_invoice_overdue')
        try:
            invoice.send_payment_reminder()
        except Exception:
            logger.exception('Could not send the payment reminder for %s', invoice.invoice_number)
            self.message_user(
                request,
                f"The reminder for {invoice.invoice_number} could not be sent. Check the mail settings and try again.",
                messages.ERROR,
            )
        else:
            self.message_user(
                request,
                f"Reminder sent to {invoice.customer.email} for {invoice.invoice_number}.",
                messages.SUCCESS,
            )
        return redirect('admin:business_manager_invoice_overdue')

    @admin.action(description="Email selected invoices to customers", permissions=['change'])
    def email_selected_invoices(self, request, queryset):
        """Batch triggers individual outbound email notifications with PDF spreadsheet attachments."""
        sent_count = 0
        for invoice in queryset:
            invoice.send_billing_email()
            sent_count += 1
            
        self.message_user(request, f"Successfully emailed {sent_count} invoice notification alert(s).", messages.SUCCESS)

    fieldsets = [
        ('Core Parameters', {'fields': ('invoice_number', 'customer', 'customer_address', 'originating_quote')}),
        ('Addresses', {
            'fields': ('billing_address', 'service_address'),
            'description': 'Filled from the customer when empty. Edit them to change this bill only.',
        }),
        ('Financial Terms', {
            'fields': ('subtotal', 'tax_rate', 'tax_amount', 'final_amount', 'status', 'paid_date', 'due_date'),
            'description': 'Enter the price before tax in Subtotal. The HST and the total are worked out when you save.',
        }),
        ('Payment details', {
            'fields': ('payment_method', 'paid_into_account', 'payment_reference'),
            'description': 'Fill this in when you mark the invoice Paid. These details are copied to the income entry.',
        }),
        ('System Timestamps', {'fields': ('issue_date', 'created_at', 'last_reminder_sent'), 'classes': ('collapse',)}),
    ]


class TransactionAdmin(ModelAdmin):
    list_display = ('date', 'transaction_type', 'merchant', 'category_group', 'category', 'description', 'payment_method', 'amount', 'tax_amount', 'receipt_link')
    list_filter = ('transaction_type', 'category', 'date')
    search_fields = ('merchant', 'category', 'description')
    ordering = ('-date', '-created_at')
    date_hierarchy = 'date'
    readonly_fields = ('source_invoice', 'created_at', 'read_receipt_button', 'receipt_preview')
    fieldsets = [
        ('Transaction details', {
            'fields': ('transaction_type', 'date', 'merchant', 'category', 'description'),
        }),
        ('Amounts', {'fields': ('subtotal', 'tax_amount', 'amount')}),
        ('Payment details', {
            'fields': ('payment_method', 'paid_into_account', 'payment_reference'),
            'description': 'How the money was received and where it went. Invoice payments copy these details from the invoice.',
        }),
        ('Receipt', {
            'fields': ('receipt', 'read_receipt_button', 'receipt_preview'),
            'description': 'Choose a receipt photo, then press Read receipt. Review the suggested values before saving.',
        }),
        ('Invoice link', {'fields': ('source_invoice', 'created_at')}),
    ]

    class Media:
        js = ('business_manager/receipt_ocr.js', 'business_manager/transaction_category.js')

    @admin.display(description='Group')
    def category_group(self, obj):
        return category_group_for(obj.category) or '—'

    invoice_managed_fields = (
        'transaction_type', 'date', 'merchant', 'category', 'description',
        'subtotal', 'tax_amount', 'amount',
        'payment_method', 'paid_into_account', 'payment_reference',
    )

    def get_readonly_fields(self, request, obj=None):
        readonly_fields = tuple(super().get_readonly_fields(request, obj))
        if obj and obj.source_invoice_id:
            return readonly_fields + self.invoice_managed_fields
        return readonly_fields

    def get_deleted_objects(self, objs, request):
        deleted_objects, model_count, perms_needed, protected = super().get_deleted_objects(objs, request)
        if any(obj.source_invoice_id for obj in objs):
            perms_needed.add('invoice payments (change the invoice instead)')
        return deleted_objects, model_count, perms_needed, protected

    def render_change_form(self, request, context, add=False, change=False, form_url='', obj=None):
        if obj and obj.source_invoice_id:
            context['show_delete'] = False
        return super().render_change_form(request, context, add, change, form_url, obj)

    def get_fieldsets(self, request, obj=None):
        """Hide the Read receipt button from view-only users."""
        fieldsets = super().get_fieldsets(request, obj)
        if self.has_change_permission(request, obj):
            return fieldsets
        trimmed = []
        for title, options in fieldsets:
            if 'read_receipt_button' in options.get('fields', ()):
                options = {
                    **options,
                    'fields': [f for f in options['fields'] if f != 'read_receipt_button'],
                    'description': 'Receipt and photo on file.',
                }
            trimmed.append((title, options))
        return trimmed

    def get_urls(self):
        custom_urls = [
            path(
                'receipt-ocr/',
                self.admin_site.admin_view(self.receipt_ocr_view),
                name='business_manager_transaction_receipt_ocr',
            ),
            path(
                'receipt-file/<path:receipt_name>/',
                self.admin_site.admin_view(self.receipt_file_view),
                name='business_manager_transaction_receipt_file',
            ),
        ]
        return custom_urls + super().get_urls()

    def receipt_file_view(self, request, receipt_name):
        transaction = get_object_or_404(
            self.get_queryset(request),
            receipt=receipt_name,
        )
        if not transaction.receipt:
            return HttpResponseNotFound('No receipt image is attached to this entry.')
        content_type = mimetypes.guess_type(transaction.receipt.name)[0] or 'application/octet-stream'
        return FileResponse(transaction.receipt.open('rb'), content_type=content_type)

    def receipt_ocr_view(self, request):
        if request.method != 'POST':
            return HttpResponseNotAllowed(['POST'])
        if not self.has_change_permission(request):
            raise PermissionDenied

        receipt = request.FILES.get('receipt')
        if receipt is None:
            return JsonResponse({'error': 'Choose a receipt image first.'}, status=400)

        try:
            suggested_fields = extract_receipt_image(receipt)
        except OCRUnavailable as exc:
            return JsonResponse({'error': str(exc)}, status=503)
        except ReceiptOCRError as exc:
            return JsonResponse({'error': str(exc)}, status=422)

        return JsonResponse({'fields': suggested_fields})

    @admin.display(description='Read receipt')
    def read_receipt_button(self, obj):
        if obj and obj.source_invoice_id:
            return 'Invoice payment amounts come from the invoice.'
        url = reverse('admin:business_manager_transaction_receipt_ocr')
        return format_html(
            '<button type="button" id="read-receipt-button" data-ocr-url="{}" '
            'class="bg-emerald-700 hover:bg-emerald-800 text-white font-semibold py-3 px-4 rounded w-full sm:w-auto">'
            'Read receipt</button>'
            '<p id="receipt-ocr-status" class="mt-2 text-sm text-gray-600 dark:text-gray-300" aria-live="polite">'
            'The photo stays on this PC. Review every suggested value before saving.'
            '</p>',
            url,
        )

    @admin.display(description='Receipt')
    def receipt_link(self, obj):
        if not obj or not obj.receipt:
            return '—'
        url = obj.receipt.url
        return format_html('<a href="{}">View receipt</a>', url)

    @admin.display(description='Uploaded receipt')
    def receipt_preview(self, obj):
        return self.receipt_link(obj)


# ========================================================
# 2. SYSTEM REGISTRATIONS
# ========================================================
# Safely clear out any lingering registration memory to prevent duplicate table crash errors
try:
    admin.site.unregister(Customer)
    admin.site.unregister(Quote)
    admin.site.unregister(Invoice)
except admin.sites.NotRegistered:
    pass

admin.site.register(BusinessProfile, BusinessProfileAdmin)
admin.site.register(Customer, CustomerAdmin)
admin.site.register(Property, PropertyAdmin)
admin.site.register(Quote, QuoteAdmin)
admin.site.register(Invoice, InvoiceAdmin)
admin.site.register(Transaction, TransactionAdmin)


def dashboard_callback(request, context):
    """
    Native hook executed globally by Unfold to pass your database
    numbers directly into the templates/admin/index.html view layer.
    """
    # 1. Fetch real-time row calculations from the database
    pending_quotes_count = Quote.objects.filter(status='pending').count()
    unpaid_invoices_count = Invoice.objects.filter(status='unpaid').count()
    
    # 2. Sum your unpaid financials safely with a fallback default of 0
    raw_revenue = Invoice.objects.filter(status='unpaid').aggregate(Sum('final_amount'))['final_amount__sum'] or 0
    unpaid_financials = f"${raw_revenue:,.2f}"

    today = timezone.localdate()
    month_start = today.replace(day=1)
    month_transactions = Transaction.objects.filter(date__gte=month_start, date__lte=today)
    monthly_income = month_transactions.filter(transaction_type='income').aggregate(
        total=Sum('amount')
    )['total'] or 0
    monthly_expenses = month_transactions.filter(transaction_type='expense').aggregate(
        total=Sum('amount')
    )['total'] or 0
    monthly_net = monthly_income - monthly_expenses

    # 3. CRITICAL INTERNALS CONNECT: Map these directly into a dictionary loop list for your index template
    pending_quotes_url = reverse('admin:business_manager_quote_changelist') + '?status__exact=pending'
    unpaid_invoices_url = reverse('admin:business_manager_invoice_changelist') + '?status__exact=unpaid'
    income_url = reverse('admin:business_manager_transaction_changelist') + '?transaction_type__exact=income'
    expenses_url = reverse('admin:business_manager_transaction_changelist') + '?transaction_type__exact=expense'

    context.update({
        "kpi_metrics": [
            {
                "title": "Pending Quote Requests",
                "metric": pending_quotes_count,
                "description": "Incoming client estimates requiring manual review.",
                "url": pending_quotes_url,
            },
            {
                "title": "Outstanding Invoices",
                "metric": unpaid_invoices_count,
                "description": "Active bills currently waiting on client payment clearance.",
                "url": unpaid_invoices_url,
            },
            {
                "title": "Unpaid Revenue Pipeline",
                "metric": unpaid_financials,
                "description": "Total gross capital currently sitting out in the field.",
                "url": unpaid_invoices_url,
            },
        ]
        + [
            {
                "title": "Income This Month",
                "metric": f"${monthly_income:,.2f}",
                "description": "Payments and other income recorded this month.",
                "url": income_url,
            },
            {
                "title": "Expenses This Month",
                "metric": f"${monthly_expenses:,.2f}",
                "description": "Business expenses recorded this month.",
                "url": expenses_url,
            },
            {
                "title": "Net This Month",
                "metric": f"${monthly_net:,.2f}",
                "description": "Recorded income minus recorded expenses this month.",
                "url": reverse('admin:business_manager_transaction_changelist'),
            },
        ],
        "recent_transactions": Transaction.objects.all()[:5],
        "transaction_add_url": reverse('admin:business_manager_transaction_add'),
        "transaction_list_url": reverse('admin:business_manager_transaction_changelist'),
        "schedule_url": reverse('admin:business_manager_quote_schedule'),
        "can_add_transaction": request.user.has_perm('business_manager.add_transaction'),
    })
    
    return context
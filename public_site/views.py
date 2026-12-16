from django.shortcuts import render, redirect
from django.contrib import messages
from django.utils import timezone
from django.utils.dateparse import parse_date
from business_manager.models import Customer, Property, Quote, BusinessProfile
from decimal import Decimal
import math

from .models import GalleryPhoto, WebsiteContent

def whole_number(raw):
    """Return the whole number in raw, or None when the text is not a whole number."""
    text = (raw or '').strip()
    if text == '':
        return 0
    if not text.lstrip('+').isdigit():
        return None
    return int(text)


def page_context(form=None):
    """Return the editable website content for the customer page."""
    context = {
        'content': WebsiteContent.load(),
        'photos': GalleryPhoto.objects.filter(is_published=True),
        'profile': BusinessProfile.load(),
    }
    if form is not None:
        context['form'] = form
    return context


# Create your views here.
def home_page(request):
    if request.method == "POST":
        # 1. Capture the fields from the upgraded HTML form.
        name = request.POST.get('name', '')
        email = (request.POST.get('email') or '').strip().lower()
        phone = request.POST.get('phone')
        service_address = (request.POST.get('service_address') or '').strip()
        billing_same_as_service = request.POST.get('billing_same_as_service') == 'yes'
        billing_address = (request.POST.get('billing_address') or '').strip()
        if billing_same_as_service:
            billing_address = service_address
        requested_date = parse_date(request.POST.get('requested_date') or '')
        requested_time_window = request.POST.get('requested_time_window', 'anytime')
        if requested_time_window not in dict(Quote.TIME_WINDOW_CHOICES):
            requested_time_window = 'anytime'

        # The service address is required, so a quote always says where the work happens.
        if not service_address:
            messages.error(request, 'Please add the address where the work happens.')
            return render(request, 'public_site/index.html', page_context(request.POST))

        # A bill needs an address. The checkbox copies the service address.
        if not billing_address:
            messages.error(
                request,
                'Please add the billing address, or tick the box if it is the same as the service address.',
            )
            return render(request, 'public_site/index.html', page_context(request.POST))

        # The requested date is required, so the customer books a day for the work.
        if requested_date is None:
            messages.error(request, 'Please choose the day you would like the work done.')
            return render(request, 'public_site/index.html', page_context(request.POST))
        if requested_date < timezone.localdate():
            messages.error(request, 'Please choose today or a later date.')
            return render(request, 'public_site/index.html', page_context(request.POST))

        service_type = request.POST.get('service_type', 'Lawn Maintenance')
        include_edging = request.POST.get('include_edging') == 'yes'
        notes = request.POST.get('notes', '')

        # Keep the numbers sane. A huge value makes an amount the database cannot read back.
        sq_ft = whole_number(request.POST.get('sq_ft'))
        if sq_ft is None:
            messages.error(request, 'Please enter the lawn size as a whole number, for example 2000.')
            return render(request, 'public_site/index.html', page_context(request.POST))
        if not 0 <= sq_ft <= 1000000:
            messages.error(request, 'Please enter a lawn size between 0 and 1,000,000 square feet.')
            return render(request, 'public_site/index.html', page_context(request.POST))

        weeding_hours = whole_number(request.POST.get('weeding_hours'))
        if weeding_hours is None:
            messages.error(request, 'Please enter the maintenance time as a whole number of hours.')
            return render(request, 'public_site/index.html', page_context(request.POST))
        if not 0 <= weeding_hours <= 100:
            messages.error(request, 'Please enter between 0 and 100 maintenance hours.')
            return render(request, 'public_site/index.html', page_context(request.POST))


        # 2. Get or create the customer profile using their email as a unique identifier.
        customer, created = Customer.objects.get_or_create(
            email = email,
            defaults={
                'name': name,
                'phone': phone,
                'billing_address': billing_address,
            }
        )

        # Keep the billing address current, since the customer just told us where to bill.
        if billing_address and customer.billing_address != billing_address:
            customer.billing_address = billing_address
            customer.save(update_fields=['billing_address'])

        # 3. Each address is its own property, so a customer can have more than one.
        service_property, _ = Property.objects.get_or_create(
            customer = customer,
            service_address = service_address,
            defaults = {'label': service_address.splitlines()[0][:100]},
        )

        calculated_total = Decimal('0.00')
        summary_lines = []

        # 3. Run backend calculations for estimates.
        if service_type == "Lawn Maintenance":
            # Rule: Basic Cut is $35 up to 5000 sq ft, then $5 per 1000 sq ft over
            if sq_ft <= 5000:
                calculated_total += Decimal('35.00')
            else:
                over_sqft = sq_ft - 5000
                intervals = math.ceil(over_sqft / 1000)
                calculated_total += Decimal('35.00') + (Decimal(str(intervals)) * Decimal('5.00'))
            summary_lines.append("Basic Cut (Mow/Blow)")

            # Rule: Edging is a flat $10, plus $5 per 1000 sq ft over 5000
            if include_edging:
                calculated_total += Decimal('10.00')
                if sq_ft > 5000:
                    over_sqft = sq_ft - 5000
                    intervals = math.ceil(over_sqft / 1000)
                    calculated_total += Decimal(str(intervals)) * Decimal('5.00')
                summary_lines.append("Professional Edging Add-on")


        elif service_type == 'Weeding Maintenance':
            # Rule: Weeding/Routine Gardening is $40 per hour
            calculated_total += Decimal(str(weeding_hours)) * Decimal('40.00')
            summary_lines.append(f"Weeding & Routine Gardening ({weeding_hours} Hours)")

        # Combine items for service_type field in database entry
        final_service_desc = " + ".join(summary_lines) if summary_lines else service_type


        # 4. Save the new quote directly into your business manager tables
        Quote.objects.create(
            customer = customer,
            property = service_property,
            service_type = final_service_desc,
            estimated_square_footage = sq_ft,
            notes = notes,
            estimated_total = calculated_total,
            status = 'pending',
            requested_date = requested_date,
            requested_time_window = requested_time_window,
        )

        messages.success(
            request,
            f"Thanks {name}! We got your request for {requested_date:%b} {requested_date.day}. "
            f"Your estimate is ${calculated_total:,.2f}.",
        )
        return redirect('home')
    return render(request, 'public_site/index.html', page_context())

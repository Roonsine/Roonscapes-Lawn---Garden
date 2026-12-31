import json
import logging
import math
import re
import urllib.parse
import urllib.request
from decimal import Decimal

from django.conf import settings
from django.contrib import messages
from django.core.exceptions import ValidationError
from django.core.mail import send_mail
from django.core.validators import validate_email
from django.http import HttpResponse, JsonResponse
from django.shortcuts import render, redirect
from django.urls import reverse
from django.utils import timezone
from django.utils.dateparse import parse_date
from django.views.decorators.http import require_GET
from business_manager.models import Customer, Property, Quote, BusinessProfile

from .models import GalleryPhoto, WebsiteContent

logger = logging.getLogger(__name__)

SERVICE_TYPES = ('Lawn Maintenance', 'Weeding Maintenance')
PHONE_HELP = 'Please enter a 10-digit phone number, for example 519-555-0123.'
ADDRESS_HELP = (
    'Please enter a full address with street number, street and city. '
    'For example: 12 Oak St, Chatham, ON N7L 1A1.'
)
GEOAPIFY_AUTOCOMPLETE_URL = 'https://api.geoapify.com/v1/geocode/autocomplete'
# Prefer places near Chatham-Kent when the text could match many places.
ADDRESS_SEARCH_BIAS = 'proximity:-82.1910,42.4048'


def whole_number(raw):
    """Return the whole number in raw, or None when the text is blank or not a whole number."""
    text = (raw or '').strip()
    if not text.isdigit():
        return None
    return int(text)


def clean_email(raw):
    """Return the email in a standard form, or '' when it is not a valid address."""
    email = (raw or '').strip().lower()
    if not email or len(email) > 254:
        return ''
    try:
        validate_email(email)
    except ValidationError:
        return ''
    return email


def clean_phone(raw):
    """Return the phone as 519-555-0123, or '' when it is not a 10-digit North American number."""
    text = (raw or '').strip()
    if not text or not re.fullmatch(r'[\d\s().+-]+', text):
        return ''
    digits = re.sub(r'\D', '', text)
    if len(digits) == 11 and digits.startswith('1'):
        digits = digits[1:]
    if len(digits) != 10:
        return ''
    # North American area codes and exchange numbers cannot start with 0 or 1.
    if digits[0] not in '23456789' or digits[3] not in '23456789':
        return ''
    return f'{digits[:3]}-{digits[3:6]}-{digits[6:]}'


def address_problem(address):
    """Return an error when the address is incomplete, or '' when it looks like a full address."""
    text = (address or '').strip()
    if not text:
        return ADDRESS_HELP
    if len(text) > 300:
        return 'Please keep the address under 300 characters.'
    parts = [part.strip() for part in text.split(',') if part.strip()]
    has_number = any(char.isdigit() for char in text)
    has_street_name = bool(re.search(r'[A-Za-z]{2,}', text))
    if (
        not has_number
        or not has_street_name
        or len(text) < 10
        or len(parts) < 2
        or not any(char.isdigit() for char in parts[0])
    ):
        return ADDRESS_HELP
    return ''


DEFAULT_SITE_URL = 'https://roonscapeslawngarden.com'


def site_url():
    """Return the main public address of the website without a trailing slash."""
    return (getattr(settings, 'SITE_URL', '') or DEFAULT_SITE_URL).rstrip('/')


def seo_context(content, profile):
    """Build the page title, description and search engine data for the public page."""
    base_url = site_url()
    canonical_url = f'{base_url}/'
    business_name = profile.business_name or 'Roonscapes Lawn & Garden'
    page_title = (content.meta_title or '').strip() or f'{business_name} | {content.hero_title}'
    meta_description = (content.meta_description or '').strip() or (
        f'{content.hero_subtitle} {content.service_area_text}'
    ).strip()
    og_image_url = ''
    if content.hero_image:
        og_image_url = urllib.parse.urljoin(canonical_url, content.hero_image.url)

    structured = {
        '@context': 'https://schema.org',
        '@type': 'LandscapingBusiness',
        'name': business_name,
        'url': canonical_url,
        'description': meta_description,
    }
    if profile.phone:
        structured['telephone'] = profile.phone
    if profile.email:
        structured['email'] = profile.email
    area = (content.service_area_text or '').strip()
    if area:
        structured['areaServed'] = area
    if og_image_url:
        structured['image'] = og_image_url
    service_names = [
        name.strip()
        for name in (content.service_1_title, content.service_2_title, content.service_3_title)
        if name and name.strip()
    ]
    if service_names:
        structured['hasOfferCatalog'] = {
            '@type': 'OfferCatalog',
            'name': (content.services_title or '').strip() or 'Services',
            'itemListElement': [
                {'@type': 'Offer', 'itemOffered': {'@type': 'Service', 'name': name}}
                for name in service_names
            ],
        }
    structured_data = json.dumps(structured, ensure_ascii=False).replace('<', '\\u003c').replace('>', '\\u003e').replace('&', '\\u0026')

    return {
        'page_title': page_title,
        'meta_description': meta_description,
        'canonical_url': canonical_url,
        'og_image_url': og_image_url,
        'structured_data': structured_data,
    }


def page_context(form=None, errors=None):
    """Return the editable website content for the customer page."""
    content = WebsiteContent.load()
    profile = BusinessProfile.load()
    context = {
        'content': content,
        'photos': GalleryPhoto.objects.filter(is_published=True),
        'profile': profile,
        'today': timezone.localdate().isoformat(),
        'errors': errors or {},
        'address_suggestions': bool((settings.GEOAPIFY_API_KEY or '').strip()),
    }
    context.update(seo_context(content, profile))
    if form is not None:
        context['form'] = form
    return context


def send_quote_emails(request, quote):
    """Email the owner about a new quote request and send the customer a copy."""
    profile = BusinessProfile.load()
    content = WebsiteContent.load()
    business_name = profile.business_name or 'Roonscapes Lawn & Garden'
    from_email = settings.DEFAULT_FROM_EMAIL
    requested = quote.requested_date
    date_text = f"{requested:%a %b} {requested.day}, {requested.year}" if requested else 'not chosen'
    time_text = quote.get_requested_time_window_display()
    estimate_text = f"${quote.estimated_total:,.2f}"
    service_address = quote.property.service_address if quote.property else 'not given'

    owner_email = (profile.email or '').strip() or settings.EMAIL_HOST_USER
    if owner_email:
        admin_url = request.build_absolute_uri(
            reverse('admin:business_manager_quote_change', args=[quote.pk])
        )
        owner_body = (
            "New quote request from the website.\n\n"
            f"Name: {quote.customer.name}\n"
            f"Email: {quote.customer.email}\n"
            f"Phone: {quote.customer.phone or 'not given'}\n"
            f"Service address: {service_address}\n"
            f"Billing address: {quote.customer.billing_address or 'not given'}\n"
            f"Requested date: {date_text}\n"
            f"Requested time: {time_text}\n"
            f"Service: {quote.service_type}\n"
            f"Lawn size: {quote.estimated_square_footage:,} sq ft\n"
            f"Estimate: {estimate_text}\n"
            f"Notes: {quote.notes or 'none'}\n\n"
            f"Open in admin: {admin_url}\n"
        )
        try:
            send_mail(
                f"New quote request from {quote.customer.name}",
                owner_body,
                from_email,
                [owner_email],
                fail_silently=False,
            )
        except Exception:
            logger.exception('Could not send the quote request alert to %s', owner_email)

    customer_lines = [
        f"Hello {quote.customer.name},",
        "",
        "Thank you for your quote request. We received it and will be in touch to confirm the details.",
        "",
        f"Service: {quote.service_type}",
        f"Requested date: {date_text} ({time_text})",
        f"Service address: {service_address}",
        f"Estimated price: {estimate_text}",
    ]
    estimate_note = (content.estimate_note or '').strip()
    if estimate_note:
        customer_lines.extend(['', estimate_note])
    if profile.phone:
        customer_lines.extend(['', f"If anything changes, reply to this email or call {profile.phone}."])
    else:
        customer_lines.extend(['', "If anything changes, just reply to this email."])
    customer_lines.extend(['', 'Thank you,', business_name])
    try:
        send_mail(
            f"We got your quote request - {business_name}",
            "\n".join(customer_lines),
            from_email,
            [quote.customer.email],
            fail_silently=False,
        )
    except Exception:
        logger.exception('Could not send the quote confirmation to %s', quote.customer.email)


def suggestion_text(item):
    """Build one clean address line from a Geoapify result. Return '' when it is not a street address."""
    house_number = (item.get('housenumber') or '').strip()
    street = (item.get('street') or '').strip()
    if not house_number or not street:
        return ''
    city = (item.get('city') or '').strip()
    region = ' '.join(
        part
        for part in (
            (item.get('state_code') or item.get('state') or '').strip(),
            (item.get('postcode') or '').strip(),
        )
        if part
    )
    return ', '.join(part for part in (f'{house_number} {street}', city, region) if part)


@require_GET
def address_suggest(request):
    """Return up to 5 address suggestions for the text typed in the quote form."""
    query = (request.GET.get('q') or '').strip()
    key = (settings.GEOAPIFY_API_KEY or '').strip()
    if not key or len(query) < 4 or len(query) > 200:
        return JsonResponse({'suggestions': []})
    params = urllib.parse.urlencode({
        'text': query,
        'filter': 'countrycode:ca',
        'bias': ADDRESS_SEARCH_BIAS,
        'limit': 5,
        'lang': 'en',
        'format': 'json',
        'apiKey': key,
    })
    try:
        api_request = urllib.request.Request(
            f'{GEOAPIFY_AUTOCOMPLETE_URL}?{params}',
            headers={'User-Agent': 'RoonscapesWebsite/1.0'},
        )
        with urllib.request.urlopen(api_request, timeout=5) as response:
            payload = json.loads(response.read().decode('utf-8'))
        suggestions = []
        for item in payload.get('results', [])[:5]:
            text = suggestion_text(item)
            if text and text not in suggestions:
                suggestions.append(text)
    except Exception:
        logger.exception('Address suggestion lookup failed')
        return JsonResponse({'suggestions': []})
    return JsonResponse({'suggestions': suggestions})


# Create your views here.
def home_page(request):
    if request.method == "POST":
        # 1. Check every field. Keep a short error for each field the customer must fix.
        errors = {}

        name = (request.POST.get('name') or '').strip()
        if len(name) < 2:
            errors['name'] = 'Please enter your full name.'
        elif len(name) > 150:
            errors['name'] = 'Please keep your name under 150 characters.'

        email = clean_email(request.POST.get('email'))
        if not email:
            errors['email'] = 'Please enter a valid email address, for example name@example.com.'

        phone = clean_phone(request.POST.get('phone'))
        if not phone:
            errors['phone'] = PHONE_HELP

        # The service address is required, so a quote always says where the work happens.
        service_address = (request.POST.get('service_address') or '').strip()
        address_error = address_problem(service_address)
        if address_error:
            errors['service_address'] = address_error

        # A bill needs an address. The checkbox copies the service address.
        billing_same_as_service = request.POST.get('billing_same_as_service') == 'yes'
        billing_address = (request.POST.get('billing_address') or '').strip()
        if billing_same_as_service:
            billing_address = service_address
        elif not billing_address:
            errors['billing_address'] = (
                'Please add the billing address, or tick the box if it is the same as the service address.'
            )
        else:
            address_error = address_problem(billing_address)
            if address_error:
                errors['billing_address'] = address_error

        # The requested date is required, so the customer books a day for the work.
        requested_date = parse_date(request.POST.get('requested_date') or '')
        requested_time_window = request.POST.get('requested_time_window', 'anytime')
        if requested_time_window not in dict(Quote.TIME_WINDOW_CHOICES):
            requested_time_window = 'anytime'
        if requested_date is None:
            errors['requested_date'] = 'Please choose the day you would like the work done.'
        elif requested_date < timezone.localdate():
            errors['requested_date'] = 'Please choose today or a later date.'

        service_type = request.POST.get('service_type', 'Lawn Maintenance')
        if service_type not in SERVICE_TYPES:
            errors['service_type'] = 'Please choose a service from the list.'

        include_edging = request.POST.get('include_edging') == 'yes'
        notes = (request.POST.get('notes') or '').strip()
        if len(notes) > 2000:
            errors['notes'] = 'Please keep the notes under 2,000 characters.'

        # Keep the numbers sane. A huge value makes an amount the database cannot read back.
        sq_ft = whole_number(request.POST.get('sq_ft'))
        if service_type == 'Lawn Maintenance':
            if sq_ft is None:
                errors['sq_ft'] = 'Please enter the lawn size as a whole number, for example 2000.'
            elif not 0 <= sq_ft <= 1000000:
                errors['sq_ft'] = 'Please enter a lawn size between 0 and 1,000,000 square feet.'

        weeding_hours = whole_number(request.POST.get('weeding_hours'))
        if service_type == 'Weeding Maintenance':
            if weeding_hours is None:
                errors['weeding_hours'] = 'Please enter the time as a whole number of hours.'
            elif not 1 <= weeding_hours <= 100:
                errors['weeding_hours'] = 'Please enter between 1 and 100 hours.'

        if errors:
            return render(request, 'public_site/index.html', page_context(request.POST, errors))

        # The service field that the customer did not use is blank or invalid. Store a safe zero.
        if sq_ft is None:
            sq_ft = 0
        if weeding_hours is None:
            weeding_hours = 0

        # 2. Find the customer by email, ignoring letter case. Create one on the first request.
        customer = Customer.objects.filter(email__iexact=email).first()
        if customer is None:
            customer = Customer.objects.create(
                email=email,
                name=name,
                phone=phone,
                billing_address=billing_address,
            )

        # Keep the customer details current, since the customer just told us.
        changed_fields = []
        if customer.name != name:
            customer.name = name
            changed_fields.append('name')
        if customer.phone != phone:
            customer.phone = phone
            changed_fields.append('phone')
        if customer.billing_address != billing_address:
            customer.billing_address = billing_address
            changed_fields.append('billing_address')
        if changed_fields:
            customer.save(update_fields=changed_fields)

        # 3. Each address is its own property, so a customer can have more than one.
        service_property, _ = Property.objects.get_or_create(
            customer = customer,
            service_address = service_address,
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
        quote = Quote.objects.create(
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
        send_quote_emails(request, quote)

        messages.success(
            request,
            f"Thanks {name}! We got your request for {requested_date:%b} {requested_date.day}. "
            f"Your estimate is ${calculated_total:,.2f}.",
        )
        return redirect('home')
    return render(request, 'public_site/index.html', page_context())


@require_GET
def robots_txt(request):
    """Tell search engines what they may read and where the sitemap is."""
    lines = [
        'User-agent: *',
        'Allow: /',
        'Disallow: /admin/',
        '',
        f'Sitemap: {site_url()}/sitemap.xml',
    ]
    return HttpResponse('\n'.join(lines) + '\n', content_type='text/plain; charset=utf-8')

import io
import json
import shutil
import tempfile
from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch

from django.core import mail
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from business_manager.models import BusinessProfile, Customer, Quote

from .models import GalleryPhoto, WebsiteContent


PNG_BYTES = (
    b'\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01'
    b'\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0'
    b'\x00\x00\x03\x01\x01\x00\x18\xdd\x8d\xb0\x00\x00\x00\x00IEND\xaeB`\x82'
)


class PublicPageContentTests(TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._media_root = tempfile.mkdtemp(prefix='roonscapes-test-media-')
        cls._settings_override = override_settings(MEDIA_ROOT=cls._media_root)
        cls._settings_override.enable()

    @classmethod
    def tearDownClass(cls):
        cls._settings_override.disable()
        shutil.rmtree(cls._media_root, ignore_errors=True)
        super().tearDownClass()

    def test_home_page_uses_website_content(self):
        content = WebsiteContent.load()
        content.hero_title = 'Custom Hero Title'
        content.service_2_title = 'Custom Garden Work'
        content.save()

        response = self.client.get('/')

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Custom Hero Title')
        self.assertContains(response, 'Custom Garden Work')

    def test_home_page_shows_business_contact_in_footer(self):
        from business_manager.models import BusinessProfile

        profile = BusinessProfile.load()
        profile.phone = '555-0100'
        profile.email = 'hello@roonscapes.example'
        profile.save()

        response = self.client.get('/')

        self.assertContains(response, '555-0100')
        self.assertContains(response, 'hello@roonscapes.example')

    def test_about_section_hidden_when_empty(self):
        content = WebsiteContent.load()
        self.assertEqual(content.about_text, '')
        response = self.client.get('/')
        self.assertNotContains(response, 'id="about"')

        content.about_title = 'Meet the owner'
        content.about_text = 'Local lawn care in town.'
        content.save()
        response = self.client.get('/')
        self.assertContains(response, 'Meet the owner')
        self.assertContains(response, 'Local lawn care in town.')

    def test_published_gallery_photos_show_and_lightbox_is_present(self):
        published = GalleryPhoto.objects.create(
            image=SimpleUploadedFile('lawn.png', PNG_BYTES, content_type='image/png'),
            caption='Fresh cut lawn',
            is_published=True,
        )
        GalleryPhoto.objects.create(
            image=SimpleUploadedFile('hidden.png', PNG_BYTES, content_type='image/png'),
            caption='Hidden photo',
            is_published=False,
        )

        response = self.client.get('/')

        self.assertContains(response, published.image.url)
        self.assertContains(response, 'Fresh cut lawn')
        self.assertNotContains(response, 'Hidden photo')
        self.assertContains(response, 'function openLightbox')
        self.assertContains(response, 'id="lightbox"')

    def test_hero_image_is_used_when_uploaded(self):
        content = WebsiteContent.load()
        content.hero_image = SimpleUploadedFile('hero.png', PNG_BYTES, content_type='image/png')
        content.save()

        response = self.client.get('/')

        self.assertContains(response, content.hero_image.url)
        self.assertNotContains(response, 'unsplash.com')

    def test_service_area_line_shows_and_hides(self):
        content = WebsiteContent.load()
        content.service_area_text = 'Serving Kent County and Essex.'
        content.save()

        response = self.client.get('/')
        self.assertContains(response, 'Serving Kent County and Essex.')

        content.service_area_text = ''
        content.save()
        response = self.client.get('/')
        self.assertNotContains(response, 'hero-service-area')

    def test_estimate_note_shows_under_price(self):
        content = WebsiteContent.load()
        content.estimate_note = 'Estimate only. Final price after we visit.'
        content.save()

        response = self.client.get('/')
        self.assertContains(response, 'Estimate only. Final price after we visit.')

        content.estimate_note = ''
        content.save()
        response = self.client.get('/')
        self.assertNotContains(response, 'quote-estimate-note')

    def test_insured_badge_shows_only_when_ticked(self):
        content = WebsiteContent.load()
        self.assertFalse(content.is_insured)
        response = self.client.get('/')
        self.assertNotContains(response, 'Fully insured')
        self.assertNotContains(response, 'id="about"')

        content.is_insured = True
        content.save()
        response = self.client.get('/')
        self.assertContains(response, 'id="about"')
        self.assertContains(response, 'Fully insured')


class WebsiteAdminTests(TestCase):
    def setUp(self):
        from django.contrib.auth import get_user_model

        User = get_user_model()
        self.owner = User.objects.create_superuser('owner', 'owner@example.com', 'pass12345')
        self.client.force_login(self.owner)

    def test_website_content_menu_opens_the_change_page(self):
        response = self.client.get('/admin/public_site/websitecontent/', follow=True)

        self.assertEqual(response.status_code, 200)
        content = WebsiteContent.load()
        self.assertContains(response, 'Hero title')
        self.assertEqual(response.redirect_chain[-1][0], f'/admin/public_site/websitecontent/{content.pk}/change/')

    def test_admin_pages_load(self):
        for url in (
            f'/admin/public_site/websitecontent/{WebsiteContent.load().pk}/change/',
            '/admin/public_site/galleryphoto/',
            '/admin/public_site/galleryphoto/add/',
        ):
            response = self.client.get(url)
            self.assertEqual(response.status_code, 200, url)

    def test_owner_can_edit_text_from_admin(self):
        content = WebsiteContent.load()
        response = self.client.post(
            f'/admin/public_site/websitecontent/{content.pk}/change/',
            {
                'hero_title': 'New Title From Admin',
                'hero_subtitle': content.hero_subtitle,
                'hero_button_text': content.hero_button_text,
                'service_area_text': content.service_area_text,
                'about_title': content.about_title,
                'about_text': '',
                'services_title': content.services_title,
                'service_1_title': content.service_1_title,
                'service_1_text': content.service_1_text,
                'service_2_title': content.service_2_title,
                'service_2_text': content.service_2_text,
                'service_3_title': content.service_3_title,
                'service_3_text': content.service_3_text,
                'gallery_title': content.gallery_title,
                'quote_title': content.quote_title,
                'quote_text': content.quote_text,
                'estimate_note': content.estimate_note,
            },
        )

        self.assertEqual(response.status_code, 302)
        self.assertContains(self.client.get('/'), 'New Title From Admin')


    def test_owner_can_edit_search_title_and_description_from_admin(self):
        content = WebsiteContent.load()
        response = self.client.post(
            f'/admin/public_site/websitecontent/{content.pk}/change/',
            {
                'hero_title': content.hero_title,
                'hero_subtitle': content.hero_subtitle,
                'hero_button_text': content.hero_button_text,
                'service_area_text': content.service_area_text,
                'about_title': content.about_title,
                'about_text': content.about_text,
                'services_title': content.services_title,
                'service_1_title': content.service_1_title,
                'service_1_text': content.service_1_text,
                'service_2_title': content.service_2_title,
                'service_2_text': content.service_2_text,
                'service_3_title': content.service_3_title,
                'service_3_text': content.service_3_text,
                'gallery_title': content.gallery_title,
                'quote_title': content.quote_title,
                'quote_text': content.quote_text,
                'estimate_note': content.estimate_note,
                'meta_title': 'Edited Search Title',
                'meta_description': 'Edited search description.',
            },
        )

        self.assertEqual(response.status_code, 302)
        content.refresh_from_db()
        self.assertEqual(content.meta_title, 'Edited Search Title')
        self.assertEqual(content.meta_description, 'Edited search description.')
        self.assertContains(self.client.get('/'), '<title>Edited Search Title</title>')


class QuoteRequestEmailTests(TestCase):
    def setUp(self):
        profile = BusinessProfile.load()
        profile.email = 'owner@roonscapes.example'
        profile.phone = '555-0100'
        profile.save()
        content = WebsiteContent.load()
        content.estimate_note = 'Estimate only. Final price after we visit.'
        content.save()

    def quote_data(self):
        return {
            'name': 'Pat Doe',
            'email': 'pat@example.com',
            'phone': '519-555-0199',
            'service_address': '12 Oak St, Chatham, ON N7L 1A1',
            'billing_address': '12 Oak St, Chatham, ON N7L 1A1',
            'requested_date': (timezone.localdate() + timedelta(days=1)).isoformat(),
            'requested_time_window': 'morning',
            'service_type': 'Lawn Maintenance',
            'sq_ft': '5000',
            'include_edging': 'yes',
            'notes': 'Gate is unlocked.',
        }

    def test_quote_request_emails_owner_and_customer(self):
        response = self.client.post(reverse('home'), self.quote_data())

        self.assertEqual(response.status_code, 302)
        quote = Quote.objects.get()
        self.assertEqual(len(mail.outbox), 2)
        owner_mail, customer_mail = mail.outbox
        self.assertEqual(owner_mail.to, ['owner@roonscapes.example'])
        self.assertIn('New quote request from Pat Doe', owner_mail.subject)
        self.assertIn('12 Oak St', owner_mail.body)
        self.assertIn('519-555-0199', owner_mail.body)
        self.assertIn('$45.00', owner_mail.body)
        self.assertIn('Gate is unlocked.', owner_mail.body)
        self.assertIn(f'/admin/business_manager/quote/{quote.pk}/change/', owner_mail.body)
        self.assertEqual(customer_mail.to, ['pat@example.com'])
        self.assertIn('We got your quote request', customer_mail.subject)
        self.assertIn('$45.00', customer_mail.body)
        self.assertIn('Estimate only. Final price after we visit.', customer_mail.body)
        self.assertIn('555-0100', customer_mail.body)

    def test_email_failure_does_not_stop_quote_request(self):
        with patch('public_site.views.send_mail', side_effect=Exception('Mail is down')):
            response = self.client.post(reverse('home'), self.quote_data())

        self.assertEqual(response.status_code, 302)
        self.assertTrue(Quote.objects.filter(customer__email='pat@example.com').exists())

    def test_owner_alert_uses_account_email_when_profile_email_blank(self):
        profile = BusinessProfile.load()
        profile.email = ''
        profile.save()

        with self.settings(EMAIL_HOST_USER='account@example.com'):
            response = self.client.post(reverse('home'), self.quote_data())

        self.assertEqual(response.status_code, 302)
        self.assertIn(['account@example.com'], [message.to for message in mail.outbox])


class QuoteFormValidationTests(TestCase):
    def quote_data(self, **overrides):
        data = {
            'name': 'Pat Doe',
            'email': 'Pat@Example.com',
            'phone': '(519) 555-0199',
            'service_address': '12 Oak St, Chatham, ON N7L 1A1',
            'billing_same_as_service': 'yes',
            'requested_date': (timezone.localdate() + timedelta(days=1)).isoformat(),
            'requested_time_window': 'morning',
            'service_type': 'Lawn Maintenance',
            'sq_ft': '5000',
            'notes': '',
        }
        data.update(overrides)
        return data

    def test_valid_request_saves_clean_phone_email_and_address(self):
        response = self.client.post(reverse('home'), self.quote_data())

        self.assertEqual(response.status_code, 302)
        quote = Quote.objects.get()
        self.assertEqual(quote.customer.email, 'pat@example.com')
        self.assertEqual(quote.customer.phone, '519-555-0199')
        self.assertEqual(quote.customer.billing_address, '12 Oak St, Chatham, ON N7L 1A1')
        self.assertEqual(quote.property.service_address, '12 Oak St, Chatham, ON N7L 1A1')
        self.assertEqual(quote.property.label, 'Pat Doe - 12 Oak St, Chatham, ON N7L 1A1')

    def test_phone_with_country_code_is_accepted(self):
        response = self.client.post(reverse('home'), self.quote_data(phone='1-519-555-0199'))

        self.assertEqual(response.status_code, 302)
        self.assertEqual(Quote.objects.get().customer.phone, '519-555-0199')

    def test_separate_billing_address_is_required_and_checked(self):
        response = self.client.post(
            reverse('home'),
            self.quote_data(billing_same_as_service='', billing_address=''),
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Please add the billing address, or tick the box')
        self.assertEqual(Quote.objects.count(), 0)

        response = self.client.post(
            reverse('home'),
            self.quote_data(billing_same_as_service='', billing_address='Oak St'),
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Please enter a full address')
        self.assertEqual(Quote.objects.count(), 0)

        response = self.client.post(
            reverse('home'),
            self.quote_data(billing_same_as_service='', billing_address='9 King St, Chatham, ON N7L 2A2'),
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(Quote.objects.get().customer.billing_address, '9 King St, Chatham, ON N7L 2A2')

    def test_weeding_service_checks_hours(self):
        response = self.client.post(
            reverse('home'),
            self.quote_data(service_type='Weeding Maintenance', weeding_hours='0'),
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Please enter between 1 and 100 hours.')
        self.assertEqual(Quote.objects.count(), 0)

        response = self.client.post(
            reverse('home'),
            self.quote_data(service_type='Weeding Maintenance', weeding_hours='3'),
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(Quote.objects.get().estimated_total, Decimal('120.00'))

    def test_invalid_fields_show_an_error_and_save_nothing(self):
        cases = [
            ({'name': 'A'}, 'Please enter your full name.'),
            ({'name': 'A' * 151}, 'Please keep your name under 150 characters.'),
            ({'email': 'not-an-email'}, 'Please enter a valid email address'),
            ({'email': ''}, 'Please enter a valid email address'),
            ({'phone': ''}, 'Please enter a 10-digit phone number'),
            ({'phone': '12345'}, 'Please enter a 10-digit phone number'),
            ({'phone': '519-155-0199'}, 'Please enter a 10-digit phone number'),
            ({'phone': 'call me'}, 'Please enter a 10-digit phone number'),
            ({'service_address': ''}, 'Please enter a full address'),
            ({'service_address': 'Oak St, Chatham'}, 'Please enter a full address'),
            ({'service_address': '12 Oak St Chatham'}, 'Please enter a full address'),
            ({'requested_date': ''}, 'Please choose the day you would like the work done.'),
            (
                {'requested_date': (timezone.localdate() - timedelta(days=1)).isoformat()},
                'Please choose today or a later date.',
            ),
            ({'service_type': 'Free work'}, 'Please choose a service from the list.'),
            ({'sq_ft': ''}, 'Please enter the lawn size as a whole number'),
            ({'sq_ft': 'abc'}, 'Please enter the lawn size as a whole number'),
            ({'sq_ft': '1000001'}, 'Please enter a lawn size between 0 and 1,000,000 square feet.'),
            ({'notes': 'x' * 2001}, 'Please keep the notes under 2,000 characters.'),
        ]
        for overrides, message in cases:
            with self.subTest(overrides=overrides):
                response = self.client.post(reverse('home'), self.quote_data(**overrides))
                self.assertEqual(response.status_code, 200)
                self.assertContains(response, message)
                self.assertEqual(Quote.objects.count(), 0)

    def test_entered_values_stay_in_the_form_after_an_error(self):
        response = self.client.post(reverse('home'), self.quote_data(phone='12345'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'value="Pat Doe"')
        self.assertContains(response, 'value="12345"')
        self.assertContains(response, 'value="12 Oak St, Chatham, ON N7L 1A1"')

    def test_returning_customer_email_letter_case_does_not_matter(self):
        customer = Customer.objects.create(name='Pat Doe', email='Pat@Example.com')
        response = self.client.post(reverse('home'), self.quote_data(email='pat@example.com'))

        self.assertEqual(response.status_code, 302)
        self.assertEqual(Customer.objects.count(), 1)
        self.assertEqual(Quote.objects.get().customer, customer)

    def test_returning_customer_gets_new_phone_and_name(self):
        self.client.post(reverse('home'), self.quote_data())
        response = self.client.post(
            reverse('home'),
            self.quote_data(name='Patricia Doe', phone='519-555-0100'),
        )

        self.assertEqual(response.status_code, 302)
        customer = Quote.objects.order_by('-pk').first().customer
        self.assertEqual(customer.name, 'Patricia Doe')
        self.assertEqual(customer.phone, '519-555-0100')
        self.assertEqual(Quote.objects.count(), 2)


class AddressSuggestTests(TestCase):
    def fake_response(self, results):
        class FakeResponse(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *exc_info):
                self.close()

        return FakeResponse(json.dumps({'results': results}).encode('utf-8'))

    def test_no_key_returns_no_suggestions(self):
        with self.settings(GEOAPIFY_API_KEY=''):
            with patch('public_site.views.urllib.request.urlopen') as mock_open:
                response = self.client.get(reverse('address_suggest'), {'q': '12 Oak St'})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {'suggestions': []})
        mock_open.assert_not_called()

    def test_short_query_returns_no_suggestions(self):
        with self.settings(GEOAPIFY_API_KEY='test-key'):
            with patch('public_site.views.urllib.request.urlopen') as mock_open:
                response = self.client.get(reverse('address_suggest'), {'q': '12'})

        self.assertEqual(response.json(), {'suggestions': []})
        mock_open.assert_not_called()

    def test_suggestions_are_clean_canadian_street_addresses(self):
        payload = [
            {'housenumber': '12', 'street': 'Oak St', 'city': 'Chatham', 'state_code': 'ON', 'postcode': 'N7L 1A1'},
            {'housenumber': '12', 'street': 'Oak St', 'city': 'Chatham', 'state_code': 'ON', 'postcode': 'N7L 1A1'},
            {'street': 'Oak St', 'city': 'Chatham', 'state_code': 'ON', 'postcode': 'N7L 1A1'},
        ]
        with self.settings(GEOAPIFY_API_KEY='test-key'):
            with patch(
                'public_site.views.urllib.request.urlopen',
                return_value=self.fake_response(payload),
            ) as mock_open:
                response = self.client.get(reverse('address_suggest'), {'q': '12 Oak St, Chatham'})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {'suggestions': ['12 Oak St, Chatham, ON N7L 1A1']})
        called_url = mock_open.call_args[0][0].full_url
        self.assertIn('text=12+Oak+St', called_url)
        self.assertIn('countrycode%3Aca', called_url)
        self.assertIn('apiKey=test-key', called_url)
        self.assertNotIn('test-key', response.content.decode())

    def test_upstream_failure_returns_empty_list(self):
        with self.settings(GEOAPIFY_API_KEY='test-key'):
            with patch('public_site.views.urllib.request.urlopen', side_effect=OSError('network down')):
                response = self.client.get(reverse('address_suggest'), {'q': '12 Oak St, Chatham'})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {'suggestions': []})


class SearchEngineTests(TestCase):
    def test_home_page_has_search_and_sharing_tags(self):
        content = WebsiteContent.load()
        content.meta_title = 'Custom Search Title'
        content.meta_description = 'Custom search description for the lawn service.'
        content.save()
        profile = BusinessProfile.load()
        profile.phone = '519-555-0100'
        profile.save()

        response = self.client.get('/')

        self.assertContains(response, '<title>Custom Search Title</title>')
        self.assertContains(response, '<meta name="description" content="Custom search description for the lawn service.">')
        self.assertContains(response, '<link rel="canonical" href="https://roonscapeslawngarden.com/">')
        self.assertContains(response, '<meta property="og:title" content="Custom Search Title">')
        self.assertContains(response, '<meta property="og:url" content="https://roonscapeslawngarden.com/">')
        self.assertContains(response, '<script type="application/ld+json">')
        self.assertContains(response, '"@type": "HomeAndConstructionBusiness"')
        self.assertContains(response, '"areaServed": {"@type": "City", "name": "Chatham-Kent"}')
        self.assertContains(response, '"telephone": "519-555-0100"')
        self.assertContains(response, '"description": "Custom search description for the lawn service."')

    def test_page_title_and_description_fall_back_to_website_text(self):
        content = WebsiteContent.load()
        content.meta_title = ''
        content.meta_description = ''
        content.save()

        response = self.client.get('/')

        self.assertContains(
            response,
            '<title>Roonscapes Lawn &amp; Garden | Professional Lawn Care &amp; Landscaping</title>',
        )
        self.assertContains(
            response,
            '<meta name="description" content="From precision mowing to beautiful garden transformations',
        )

    def test_hero_title_is_the_main_page_heading(self):
        response = self.client.get('/')

        self.assertEqual(response.content.decode().count('<h1'), 1)
        self.assertContains(response, '<h1>Professional Lawn Care &amp; Landscaping</h1>')

    def test_robots_txt_allows_search_engines_and_points_to_sitemap(self):
        response = self.client.get('/robots.txt')

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response['Content-Type'].startswith('text/plain'))
        self.assertContains(response, 'User-agent: *')
        self.assertContains(response, 'Disallow: /admin/')
        self.assertContains(response, 'Sitemap: https://roonscapeslawngarden.com/sitemap.xml')

    def test_sitemap_lists_the_home_page(self):
        response = self.client.get('/sitemap.xml')

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, '<loc>https://roonscapeslawngarden.com/</loc>')

    def test_site_address_without_scheme_still_builds_links(self):
        with self.settings(SITE_URL='roonscapeslawngarden.com/'):
            response = self.client.get('/sitemap.xml')

        self.assertContains(response, '<loc>https://roonscapeslawngarden.com/</loc>')

import shutil
import tempfile

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse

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

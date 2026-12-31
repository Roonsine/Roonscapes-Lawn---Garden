import uuid

from django.core.exceptions import ValidationError
from django.core.validators import FileExtensionValidator
from django.db import models
from django.utils import timezone
from django.utils.deconstruct import deconstructible


@deconstructible
class ImageSizeValidator:
    limit = 10 * 1024 * 1024

    def __call__(self, value):
        if value.size > self.limit:
            raise ValidationError("Website pictures must be 10 MB or smaller.")

    def __eq__(self, other):
        return isinstance(other, self.__class__)


IMAGE_VALIDATORS = [
    FileExtensionValidator(allowed_extensions=['jpg', 'jpeg', 'png', 'webp']),
    ImageSizeValidator(),
]


def website_upload_path(instance, filename, folder):
    extension = filename.rsplit('.', 1)[-1].lower() if '.' in filename else 'jpg'
    return f"website/{folder}/{timezone.localdate():%Y/%m}/{uuid.uuid4().hex}.{extension}"


def hero_image_upload_path(instance, filename):
    return website_upload_path(instance, filename, 'hero')


def gallery_image_upload_path(instance, filename):
    return website_upload_path(instance, filename, 'gallery')


class WebsiteContent(models.Model):
    """The words and hero photo on the public website. There is only one record."""

    hero_title = models.CharField(
        max_length=150,
        default='Professional Lawn Care & Landscaping',
        verbose_name='Hero title',
    )
    hero_subtitle = models.TextField(
        default='From precision mowing to beautiful garden transformations, we keep your property looking its best.',
        verbose_name='Hero paragraph',
    )
    hero_button_text = models.CharField(
        max_length=60,
        default='Get a Free Estimate',
        verbose_name='Hero button text',
    )
    hero_image = models.ImageField(
        upload_to=hero_image_upload_path,
        blank=True,
        validators=IMAGE_VALIDATORS,
        verbose_name='Hero photo',
        help_text='Wide photo for the top banner. About 1600 x 900 pixels works well. Leave empty to use the green banner.',
    )
    service_area_text = models.CharField(
        max_length=200,
        blank=True,
        default='Serving Chatham-Kent and surrounding areas.',
        verbose_name='Service area line',
        help_text='Shown in the top banner under the button. Leave empty to hide it.',
    )

    about_title = models.CharField(
        max_length=150,
        default='About Us',
        verbose_name='About title',
    )
    about_text = models.TextField(
        blank=True,
        default='',
        verbose_name='About text',
        help_text='A few lines about your business. Leave empty to hide this section on the website.',
    )
    is_insured = models.BooleanField(
        default=False,
        verbose_name='Show "Fully insured" in About',
        help_text='Tick only if you have business liability insurance. Shows a short line in the About section.',
    )

    services_title = models.CharField(
        max_length=150,
        default='Our Services',
        verbose_name='Services heading',
    )
    service_1_title = models.CharField(max_length=100, default='Lawn Maintenance', verbose_name='Service 1 title')
    service_1_text = models.TextField(
        default='Scheduled mowing, trimming, edging, and bagger cleaning to keep your turf lush, healthy, and sharp.',
        verbose_name='Service 1 text',
    )
    service_2_title = models.CharField(max_length=100, default='Landscaping Design', verbose_name='Service 2 title')
    service_2_text = models.TextField(
        default='Enhancing your curb appeal with perennial planting, mulch installation, and custom garden bed cleanups.',
        verbose_name='Service 2 text',
    )
    service_3_title = models.CharField(max_length=100, default='Property Cleanups', verbose_name='Service 3 title')
    service_3_text = models.TextField(
        default='Seasonal leaf removal, brush clearing, and detailing to maintain a manicured landscape year-round.',
        verbose_name='Service 3 text',
    )

    gallery_title = models.CharField(
        max_length=150,
        default='Our Work',
        verbose_name='Gallery heading',
    )
    quote_title = models.CharField(
        max_length=150,
        default='Request an Instant Quote',
        verbose_name='Quote form heading',
    )
    quote_text = models.TextField(
        default="Share a few details about your property and the service you need. We'll follow up about your estimate.",
        verbose_name='Quote form text',
    )
    estimate_note = models.CharField(
        max_length=300,
        blank=True,
        default='This is an estimate only. We will confirm the final price after we see your property.',
        verbose_name='Estimate note',
        help_text='Shown under the estimated price on the quote form. Leave empty to hide it.',
    )

    meta_title = models.CharField(
        max_length=150,
        blank=True,
        default='',
        verbose_name='Search title',
        help_text='Title shown in search results and browser tabs. About 50 to 60 characters works well. Leave empty to use the business name and hero title.',
    )
    meta_description = models.CharField(
        max_length=300,
        blank=True,
        default='',
        verbose_name='Search description',
        help_text='Short text shown under the title in search results and link previews. About 150 to 160 characters works well. Leave empty to use the hero paragraph and service area.',
    )

    class Meta:
        verbose_name = 'website content'
        verbose_name_plural = 'Website content'

    @classmethod
    def load(cls):
        content, _ = cls.objects.get_or_create(pk=1)
        return content

    def __str__(self):
        return 'Website content'


class GalleryPhoto(models.Model):
    """One photo in the Our Work gallery on the public website."""

    image = models.ImageField(
        upload_to=gallery_image_upload_path,
        validators=IMAGE_VALIDATORS,
        verbose_name='Photo',
    )
    caption = models.CharField(
        max_length=200,
        blank=True,
        default='',
        help_text='Short text shown on the photo and in the pop-up. For example: Backyard cleanup, King St.',
    )
    order = models.PositiveIntegerField(
        default=0,
        help_text='Lower numbers show first.',
    )
    is_published = models.BooleanField(
        default=True,
        verbose_name='Show on website',
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ('order', 'created_at')
        verbose_name = 'gallery photo'
        verbose_name_plural = 'Gallery photos'

    def __str__(self):
        return self.caption or f'Gallery photo {self.pk}'

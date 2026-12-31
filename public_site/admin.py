from django.contrib import admin
from django.shortcuts import redirect
from django.urls import reverse
from django.utils.html import format_html
from unfold.admin import ModelAdmin

from .models import GalleryPhoto, WebsiteContent


class WebsiteContentAdmin(ModelAdmin):
    """The single website content record."""

    fieldsets = [
        ('Top banner', {
            'fields': ('hero_title', 'hero_subtitle', 'hero_button_text', 'service_area_text', 'hero_image', 'hero_preview'),
        }),
        ('About section', {
            'fields': ('about_title', 'about_text', 'is_insured'),
            'description': 'Shown between the services and the gallery. Leave the text empty and the insured box unticked to hide it.',
        }),
        ('Service cards', {
            'fields': (
                'services_title',
                'service_1_title', 'service_1_text',
                'service_2_title', 'service_2_text',
                'service_3_title', 'service_3_text',
            ),
        }),
        ('Gallery and quote form headings', {
            'fields': ('gallery_title', 'quote_title', 'quote_text', 'estimate_note'),
        }),
        ('Search and sharing', {
            'fields': ('meta_title', 'meta_description'),
            'description': 'Used by search engines and link previews. Leave a field empty to use the website text.',
        }),
    ]
    readonly_fields = ('hero_preview',)

    @admin.display(description='Current hero photo')
    def hero_preview(self, obj):
        if obj and obj.hero_image:
            return format_html(
                '<img src="{}" alt="Hero photo" style="max-width: 320px; max-height: 200px; border-radius: 6px;">',
                obj.hero_image.url,
            )
        return 'No hero photo yet. The page shows the green banner.'

    def has_add_permission(self, request):
        return not WebsiteContent.objects.exists()

    def has_delete_permission(self, request, obj=None):
        return False

    def changelist_view(self, request, extra_context=None):
        content = WebsiteContent.load()
        return redirect(reverse('admin:public_site_websitecontent_change', args=[content.pk]))


class GalleryPhotoAdmin(ModelAdmin):
    list_display = ('preview', 'caption', 'order', 'is_published', 'created_at')
    list_display_links = ('caption',)
    list_filter = ('is_published',)
    search_fields = ('caption',)
    fields = ('image', 'preview', 'caption', 'order', 'is_published')
    readonly_fields = ('preview',)
    actions = ('show_on_website', 'hide_from_website')

    @admin.display(description='Photo')
    def preview(self, obj):
        if obj and obj.image:
            return format_html(
                '<img src="{}" alt="{}" style="height: 70px; width: 110px; object-fit: cover; border-radius: 6px;">',
                obj.image.url,
                obj.caption or 'Gallery photo',
            )
        return '—'

    @admin.action(description='Show selected photos on the website')
    def show_on_website(self, request, queryset):
        updated = queryset.update(is_published=True)
        self.message_user(request, f'{updated} photo(s) now show on the website.')

    @admin.action(description='Hide selected photos from the website')
    def hide_from_website(self, request, queryset):
        updated = queryset.update(is_published=False)
        self.message_user(request, f'{updated} photo(s) are now hidden.')


admin.site.register(WebsiteContent, WebsiteContentAdmin)
admin.site.register(GalleryPhoto, GalleryPhotoAdmin)

from types import SimpleNamespace
from urllib.parse import urlparse

from django.contrib.sitemaps import Sitemap
from django.urls import reverse

from .seo import site_url


class StaticViewSitemap(Sitemap):
    """List the public pages for search engines."""

    protocol = 'https'
    changefreq = 'weekly'
    priority = 1.0

    def items(self):
        return ['home']

    def location(self, item):
        return reverse(item)

    def get_urls(self, page=1, site=None, protocol=None):
        # Always list the main public address, even when the page is reached through www.
        domain = urlparse(site_url()).netloc
        return super().get_urls(page=page, site=SimpleNamespace(domain=domain), protocol=self.protocol)

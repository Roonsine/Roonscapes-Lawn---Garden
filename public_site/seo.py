from django.conf import settings

DEFAULT_SITE_URL = 'https://roonscapeslawngarden.com'


def site_url():
    """Return the main public address of the website without a trailing slash."""
    url = (getattr(settings, 'SITE_URL', '') or DEFAULT_SITE_URL).strip().rstrip('/')
    if not url.startswith(('http://', 'https://')):
        url = f'https://{url}'
    return url

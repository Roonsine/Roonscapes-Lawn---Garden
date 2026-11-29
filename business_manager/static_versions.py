import os


def versioned_static(path):
    """Static URL with the file's modified time appended, so browsers fetch edited files instead of cached copies."""
    from django.contrib.staticfiles import finders
    from django.templatetags.static import static

    url = static(path)
    file_path = finders.find(path)
    if not file_path:
        return url
    return f"{url}?v={int(os.path.getmtime(file_path))}"

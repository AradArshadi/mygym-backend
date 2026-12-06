import logging
import re

from django.utils.cache import add_never_cache_headers


_SLASH = r'(?:/|%2f)'
_QR_PATH = re.compile(
    rf'({_SLASH}bookings{_SLASH}(?:sessions|memberships){_SLASH}check-in{_SLASH})'
    r'[^/\s?&#\x27\x22]+',
    re.IGNORECASE,
)
_QR_RESPONSE = re.compile(
    r'^/(?:bookings/(?:sessions(?:/\d+)?|memberships)(?:/|$)|'
    r'api/v1/(?:owner/check-in|customer/(?:visit|memberships/\d+/refresh))(?:/|$))',
)


def redact_qr_path(value):
    return _QR_PATH.sub(r'\1[redacted]', value)


class RedactQRLogFilter(logging.Filter):
    def filter(self, record):
        message = record.getMessage()
        redacted = redact_qr_path(message)
        if redacted != message:
            record.msg = redacted
            record.args = ()
        return True


class QRResponseProtection:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        destination = request.GET.get('next', '')
        if _QR_RESPONSE.match(request.path_info) or redact_qr_path(destination) != destination:
            add_never_cache_headers(response)
            response['Referrer-Policy'] = 'no-referrer'
            response['X-Robots-Tag'] = 'noindex, nofollow'
        return response

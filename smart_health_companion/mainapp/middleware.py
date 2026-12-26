import secrets

from django.utils.cache import add_never_cache_headers


class SecurityHeadersMiddleware:
    """Content-Security-Policy and Permissions-Policy for every response.

    Only scripts served by this site, or carrying this request's nonce, may run.
    Signed-in pages are also marked "do not store".
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        request.csp_nonce = secrets.token_urlsafe(16)
        response = self.get_response(request)
        # Signed-in pages hold health data: no copy may be left to show after logout.
        user = getattr(request, 'user', None)
        if user is not None and user.is_authenticated:
            add_never_cache_headers(response)
        response.headers.setdefault('Content-Security-Policy', '; '.join([
            "default-src 'self'",
            f"script-src 'self' 'nonce-{request.csp_nonce}'",
            # The templates rely on inline styles; scripts are what matter for XSS.
            "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com https://cdnjs.cloudflare.com",
            "font-src 'self' https://fonts.gstatic.com https://cdnjs.cloudflare.com",
            "img-src 'self' data:",
            "connect-src 'self'",
            "object-src 'none'",
            "base-uri 'self'",
            "form-action 'self'",
            "frame-ancestors 'none'",
        ]))
        response.headers.setdefault(
            'Permissions-Policy', 'camera=(), microphone=(), geolocation=(), payment=(), usb=()'
        )
        return response

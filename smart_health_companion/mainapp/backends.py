from django.contrib.auth.backends import ModelBackend
from django.core.exceptions import PermissionDenied

from .ratelimit import clear, client_ip, hit, login_ident, remember, remembered

WINDOW = 15 * 60
FAILURES_PER_ACCOUNT_AND_ADDRESS = 5
FAILURES_PER_ADDRESS = 20
# Across all addresses, so changing address does not buy more guesses.
FAILURES_PER_ACCOUNT = 30
ACCOUNT_WINDOW = 60 * 60
# An address that signed in to an account recently is not shut out by strangers' failures.
KNOWN_ADDRESS = 30 * 24 * 60 * 60


class RateLimitedModelBackend(ModelBackend):
    """Stops password guessing on the site login and the admin login alike."""

    def authenticate(self, request, username=None, password=None, **kwargs):
        if request is None or username is None:
            return super().authenticate(request, username=username, password=password, **kwargs)

        ident = login_ident(request, username)
        attempts = []

        def allowed(scope, key, limit, window):
            record = hit(scope, key, limit, window)
            if record:
                attempts.append(record)
            return bool(record)

        if not (
            allowed('login-ip', client_ip(request), FAILURES_PER_ADDRESS, WINDOW)
            and allowed('login', ident, FAILURES_PER_ACCOUNT_AND_ADDRESS, WINDOW)
            and (remembered('known-address', ident)
                 or allowed('login-account', username, FAILURES_PER_ACCOUNT, ACCOUNT_WINDOW))
        ):
            request.rate_limited = True
            raise PermissionDenied

        user = super().authenticate(request, username=username, password=password, **kwargs)
        if user:
            # Only failures count.
            for record in attempts:
                record.delete()
            clear('login', ident)
            remember('known-address', ident, KNOWN_ADDRESS)
        return user

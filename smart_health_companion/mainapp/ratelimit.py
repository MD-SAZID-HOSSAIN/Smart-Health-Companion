"""Small database-backed rate limiter, shared by every worker process."""
import hashlib
import ipaddress
from datetime import timedelta

from django.conf import settings
from django.utils import timezone

from .models import RateLimitHit


def _bucket(address):
    """One IPv6 subscriber owns a whole /64, so count the network, not the address."""
    try:
        parsed = ipaddress.ip_address(address)
    except ValueError:
        return address
    if parsed.version == 6:
        if parsed.ipv4_mapped:
            return str(parsed.ipv4_mapped)
        return str(ipaddress.IPv6Network((int(parsed), 64), strict=False))
    return address


def client_ip(request):
    """Who to count a request against."""
    hops = settings.TRUSTED_PROXY_COUNT
    if hops:
        chain = [part.strip() for part in request.META.get('HTTP_X_FORWARDED_FOR', '').split(',') if part.strip()]
        if len(chain) >= hops:
            return _bucket(chain[-hops])
    return _bucket(request.META.get('REMOTE_ADDR', ''))


def _key(scope, ident):
    # Hashed so the table holds no e-mail addresses or IPs.
    return hashlib.sha256(f'{scope}:{ident}'.encode()).hexdigest()


def _record(key, window):
    return RateLimitHit.objects.create(key=key, expires_at=timezone.now() + timedelta(seconds=window))


def hit(scope, ident, limit, window):
    """Record one attempt in the last `window` seconds.

    Returns the record, or None when the limit is already used up. The attempt is
    saved before counting, so parallel requests cannot slip past the limit.
    """
    key = _key(scope, ident)
    RateLimitHit.objects.filter(expires_at__lte=timezone.now()).delete()
    record = _record(key, window)
    if RateLimitHit.objects.filter(key=key).count() > limit:
        record.delete()
        return None
    return record


def remember(scope, ident, window):
    """Note something for `window` seconds; see `remembered`."""
    clear(scope, ident)
    _record(_key(scope, ident), window)


def remembered(scope, ident):
    return RateLimitHit.objects.filter(key=_key(scope, ident), expires_at__gt=timezone.now()).exists()


def clear(scope, ident):
    RateLimitHit.objects.filter(key=_key(scope, ident)).delete()


def login_ident(request, username):
    # The username exactly as typed: logins are case-sensitive, so "Ann" and "ann" are different accounts.
    return f'{client_ip(request)}|{username}'

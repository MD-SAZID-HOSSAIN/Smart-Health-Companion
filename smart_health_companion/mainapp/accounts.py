"""E-mail verification by code.

Anyone can open an account and sign in; generating a health report needs a verified
address. The user presses "Verify email", receives a code and types it in. Only one
account can hold an address as verified.
"""
import logging
import re
import secrets
from datetime import timedelta

from django.conf import settings
from django.core.mail import send_mail
from django.db import IntegrityError, transaction
from django.db.models import F
from django.urls import reverse
from django.utils import timezone
from django.utils.crypto import salted_hmac

from .models import EmailCode, VerifiedEmail
from .ratelimit import client_ip, hit

logger = logging.getLogger(__name__)

# Eight digits: a patient attacker who keeps asking for codes for someone else's
# address could eventually guess a six-digit one.
CODE_DIGITS = 8
CODE_LIFETIME = timedelta(minutes=10)
ATTEMPTS_PER_CODE = 5
# Mails per hour. The smaller, per-sender limit stops one stranger using up
# the owner's share; the larger one caps what any address can be sent.
MAILS_PER_SENDER_AND_ADDRESS = 3
MAILS_PER_ADDRESS = 10

# What send_code did. LIMITED: the hourly limit was reached, so no mail left.
SENT, LIMITED, FAILED = 'sent', 'limited', 'failed'


def is_verified(user):
    return bool(user.email) and VerifiedEmail.objects.filter(user=user, email=user.email.lower()).exists()


def verified_owner_id(email):
    """The id of the account that verified this address, or None."""
    return VerifiedEmail.objects.filter(email=email.lower()).values_list('user_id', flat=True).first()


def held_by_another_account(user):
    return verified_owner_id(user.email) not in (None, user.pk)


def mark_verified(user):
    """False if the account has no address, or another account already holds it."""
    if not user.email:
        return False
    try:
        with transaction.atomic():
            VerifiedEmail.objects.update_or_create(user=user, defaults={'email': user.email.lower()})
    except IntegrityError:
        return False
    return True


def _hash(user, code):
    return salted_hmac(f'mainapp.email-code:{user.pk}', code, algorithm='sha256').hexdigest()


def _send(subject, body, address):
    try:
        send_mail(subject, body, settings.DEFAULT_FROM_EMAIL, [address])
    except Exception:
        logger.exception("Could not send an account email")
        return False
    return True


def send_code(request, user):
    """Mail a code, or a notice if another account already verified the address.

    The person at the keyboard cannot tell which was sent. Returns SENT, LIMITED, or
    FAILED when the mail provider could not be reached.
    """
    if not user.email:
        return FAILED
    # Counted the same way in both cases, so the limits reveal nothing either.
    address = user.email.lower()
    if not (hit('verify-mail-from', f'{client_ip(request)}|{address}', MAILS_PER_SENDER_AND_ADDRESS, 60 * 60)
            and hit('verify-mail', address, MAILS_PER_ADDRESS, 60 * 60)):
        return LIMITED

    if held_by_another_account(user):
        sent = _send(
            'Your address is already verified on a Smart Health Companion account',
            'Someone, maybe you, entered this address on another account. It cannot be verified there.\n\n'
            'If you forgot the password of your own account, reset it here:\n'
            f'{request.build_absolute_uri(reverse("forgot_password"))}\n\n'
            'If this was not you, ignore this email.\n',
            user.email,
        )
        return SENT if sent else FAILED

    code = f'{secrets.randbelow(10 ** CODE_DIGITS):0{CODE_DIGITS}d}'
    minutes = int(CODE_LIFETIME.total_seconds() // 60)
    sent = _send(
        'Your Smart Health Companion verification code',
        f'Your verification code is: {code}\n\n'
        f'Enter it on the "Verify email" page within {minutes} minutes.\n\n'
        'If you did not ask for it, ignore this email and do not share the code.\n',
        user.email,
    )
    if sent:
        # One row per account: only the newest code works.
        EmailCode.objects.update_or_create(user=user, defaults={
            'email': address, 'code_hash': _hash(user, code), 'attempts': 0,
            'expires_at': timezone.now() + CODE_LIFETIME,
        })
    return SENT if sent else FAILED


def check_code(user, code):
    """True once: the code must be the newest one, fresh, for the current address, with tries left."""
    if not user.email:
        return False
    live = EmailCode.objects.filter(user=user, email=user.email.lower(), expires_at__gt=timezone.now())
    # Count the try before comparing, so parallel requests cannot get extra ones.
    if not live.filter(attempts__lt=ATTEMPTS_PER_CODE).update(attempts=F('attempts') + 1):
        return False
    used, _ = live.filter(code_hash=_hash(user, re.sub(r'\s', '', code))).delete()
    return bool(used)


def notify_email_changed(request, old_address):
    _send(
        'The email on your Smart Health Companion account was changed',
        'The email address on your account was just changed to a different one.\n\n'
        'If this was not you, someone knows your password. Log in now and change the address back:\n'
        f'{request.build_absolute_uri(reverse("login"))}\n',
        old_address,
    )

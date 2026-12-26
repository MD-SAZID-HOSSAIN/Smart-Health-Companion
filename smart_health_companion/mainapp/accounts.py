"""E-mail verification.

Anyone can open an account and sign in; generating a health report needs a verified
address. Only a verified account holds an address, so signing up with someone else's
neither blocks them nor reveals that they already have an account.
"""
import logging

from django.conf import settings
from django.contrib.auth.models import User
from django.contrib.auth.tokens import PasswordResetTokenGenerator
from django.core.mail import send_mail
from django.db import IntegrityError, transaction
from django.urls import reverse
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_decode, urlsafe_base64_encode

from .models import VerifiedEmail
from .ratelimit import client_ip, hit

logger = logging.getLogger(__name__)

# Verification mails per hour. The smaller, per-sender limit stops one stranger using up
# the owner's share; the larger one caps what any address can be sent.
MAILS_PER_SENDER_AND_ADDRESS = 3
MAILS_PER_ADDRESS = 10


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


class EmailTokenGenerator(PasswordResetTokenGenerator):
    # Its own salt: a verification link can never be used to reset a password.
    key_salt = 'mainapp.accounts.EmailTokenGenerator'

    def _make_hash_value(self, user, timestamp):
        # Changing the address or password, or verifying, ends the link.
        return f'{user.pk}{user.password}{user.email}{is_verified(user)}{timestamp}'


email_tokens = EmailTokenGenerator()


def _send(subject, body, address):
    try:
        send_mail(subject, body, settings.DEFAULT_FROM_EMAIL, [address])
    except Exception:
        logger.exception("Could not send an account email")
        return False
    return True


def send_verification(request, user):
    """Mail a verification link, or a notice if another account already verified the address.

    The person at the keyboard cannot tell which was sent. Returns False only when the
    mail provider could not be reached.
    """
    if not user.email:
        return False
    # Counted the same way in both cases, so the limits reveal nothing either.
    address = user.email.lower()
    if not (hit('verify-mail-from', f'{client_ip(request)}|{address}', MAILS_PER_SENDER_AND_ADDRESS, 60 * 60)
            and hit('verify-mail', address, MAILS_PER_ADDRESS, 60 * 60)):
        return True

    if held_by_another_account(user):
        return _send(
            'Your address is already verified on a Smart Health Companion account',
            'Someone, maybe you, entered this address on another account. It cannot be verified there.\n\n'
            'If you forgot the password of your own account, reset it here:\n'
            f'{request.build_absolute_uri(reverse("forgot_password"))}\n\n'
            'If this was not you, ignore this email.\n',
            user.email,
        )

    path = reverse('confirm_email', args=[urlsafe_base64_encode(force_bytes(user.pk)),
                                          email_tokens.make_token(user)])
    return _send(
        'Verify your email for Smart Health Companion',
        'Open this link within 1 hour and enter your account password:\n'
        f'{request.build_absolute_uri(path)}\n\n'
        'If you did not open an account, ignore this email and nothing happens.\n',
        user.email,
    )


def notify_email_changed(request, old_address):
    _send(
        'The email on your Smart Health Companion account was changed',
        'The email address on your account was just changed to a different one.\n\n'
        'If this was not you, someone knows your password. Log in now and change the address back:\n'
        f'{request.build_absolute_uri(reverse("login"))}\n',
        old_address,
    )


def user_for_link(uidb64, token):
    """The account a verification link belongs to, or None if the link is no good."""
    try:
        user = User.objects.get(pk=urlsafe_base64_decode(uidb64).decode(), is_active=True)
    except (ValueError, OverflowError, User.DoesNotExist):
        return None
    if not email_tokens.check_token(user, token) or held_by_another_account(user):
        return None
    return user

"""Security regression tests. Each one describes an attack that must not work."""
import io
import os
import pickle
import re
import subprocess
import sys
import tempfile
import threading
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock, patch

from django.conf import settings
from django.contrib.auth.models import Group, User
from django.contrib.auth.tokens import PasswordResetTokenGenerator
from django.core import mail
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, TransactionTestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from PIL import Image

from mainapp.models import DailyLog, Doctor, Tip

PASSWORD = "Str0ng-Test-Passw0rd!"
NEW_PASSWORD = "An0ther-Good-Passw0rd!"
BASE_DIR = Path(settings.BASE_DIR)

MALICIOUS_PLAN = (
    '<h2 style="color: #1B7A72; position: fixed; top: 0">Plan</h2>'
    '<script>steal()</script>'
    '<img src="x" onerror="steal()">'
    '<a href="javascript:steal()">click</a>'
    '<iframe src="https://evil.example"></iframe>'
    '<form action="https://evil.example"><input name="password"></form>'
)


def image_upload(size=(64, 64), fmt="JPEG", name="food.jpg"):
    buffer = io.BytesIO()
    Image.new("RGB", size, "orange").save(buffer, format=fmt)
    return SimpleUploadedFile(name, buffer.getvalue(), content_type=f"image/{fmt.lower()}")


def mailed_path(prefix):
    """The path of the link under `prefix` in the newest e-mail, or None."""
    found = mail.outbox and re.search(rf"http://testserver(/{prefix}/\S+)", mail.outbox[-1].body)
    return found.group(1) if found else None


MAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend.send_messages"


@override_settings(SECURE_SSL_REDIRECT=False)
class Base(TestCase):
    def make_user(self, username="alice", email="alice@example.com", **extra):
        return User.objects.create_user(username, email, PASSWORD, **extra)

    def fill_profile(self, user):
        profile = user.profile
        profile.age, profile.height, profile.current_weight = 30, 170, 80
        profile.target_weight, profile.gender, profile.goal = 70, "M", "lose_weight"
        profile.save()
        return profile

    def verify(self, user):
        from mainapp.models import VerifiedEmail

        VerifiedEmail.objects.create(user=user, email=user.email.lower())

    def is_verified(self, user):
        from mainapp.models import VerifiedEmail

        user.refresh_from_db()
        return VerifiedEmail.objects.filter(user=user, email=user.email.lower()).exists()


class PasswordResetTests(Base):
    def setUp(self):
        self.user = self.make_user()
        # Send within the request so the mail can be checked; ResetTimingTests covers the thread.
        inline = patch("mainapp.views.run_in_background", side_effect=lambda task: task())
        inline.start()
        self.addCleanup(inline.stop)

    def request_link(self, email="alice@example.com", client=None, **extra):
        response = (client or self.client).post(reverse("forgot_password"), {"email": email}, **extra)
        self.assertEqual(response.status_code, 302)
        return mailed_path("reset-password")

    def use_link(self, path, password=NEW_PASSWORD):
        self.assertIsNotNone(path, "no reset link was mailed")
        client = self.client_class()
        page = client.get(path, follow=True)
        url = page.redirect_chain[-1][0] if page.redirect_chain else path
        return client.post(url, {"new_password1": password, "new_password2": password})

    def password_is(self, raw):
        self.user.refresh_from_db()
        return self.user.check_password(raw)

    def test_emailed_link_resets_password(self):
        response = self.use_link(self.request_link())
        self.assertRedirects(response, reverse("login"), fetch_redirect_response=False)
        self.assertTrue(self.password_is(NEW_PASSWORD))

    def test_an_altered_link_is_rejected(self):
        path = self.request_link()
        self.assertIsNotNone(path, "no reset link was mailed")
        altered = path[:-2] + ("a" if path[-2] != "a" else "b") + "/"
        self.use_link(altered)
        self.assertTrue(self.password_is(PASSWORD))

    def test_link_works_only_once(self):
        path = self.request_link()
        self.use_link(path)
        self.use_link(path, "Third-Passw0rd-Value!")
        self.assertTrue(self.password_is(NEW_PASSWORD))

    def test_link_expires_after_an_hour(self):
        path = self.request_link()
        with patch.object(PasswordResetTokenGenerator, "_now", return_value=datetime.now() + timedelta(minutes=61)):
            self.use_link(path)
        self.assertTrue(self.password_is(PASSWORD))

    def test_weak_and_empty_passwords_are_rejected(self):
        path = self.request_link()
        for weak in ("", "123", "password"):
            self.use_link(path, weak)
            self.assertTrue(self.password_is(PASSWORD), f"accepted {weak!r}")

    def test_a_stranger_cannot_cancel_or_block_the_owners_reset(self):
        stranger = self.client_class()
        first = self.request_link()
        for _ in range(5):
            self.request_link(client=stranger, REMOTE_ADDR="10.9.9.9")
        self.assertLessEqual(len(mail.outbox), 3)
        self.use_link(first)
        self.assertTrue(self.password_is(NEW_PASSWORD))

    def test_admin_and_staff_accounts_cannot_be_reset_by_email(self):
        User.objects.create_superuser("root", "root@example.com", PASSWORD)
        self.make_user("editor", "editor@example.com", is_staff=True)
        self.make_user("odd", "odd@example.com", is_superuser=True)
        for email in ("root@example.com", "editor@example.com", "odd@example.com"):
            self.request_link(email)
        self.assertEqual(len(mail.outbox), 0)

    def test_a_link_stops_working_once_the_account_becomes_staff(self):
        path = self.request_link()
        User.objects.filter(pk=self.user.pk).update(is_staff=True)
        self.use_link(path)
        self.assertTrue(self.password_is(PASSWORD))

    def test_resetting_by_email_also_verifies_the_address(self):
        self.use_link(self.request_link())
        self.assertTrue(self.is_verified(self.user))

    def test_only_the_verified_account_gets_the_link(self):
        self.verify(self.user)
        User.objects.create_user("squatter", "alice@example.com", PASSWORD)
        self.request_link()
        self.assertEqual(len(mail.outbox), 1)
        self.assertNotIn("squatter", mail.outbox[0].body)

    def test_copycat_accounts_cannot_turn_one_request_into_a_mail_flood(self):
        for i in range(12):
            User.objects.create_user(f"copy{i}", "alice@example.com", PASSWORD)
        self.request_link()
        self.assertLessEqual(len(mail.outbox), 5)
        self.assertTrue(any("Hello alice," in message.body for message in mail.outbox))

    def test_resetting_the_password_lifts_a_lockout(self):
        for i in range(40):
            self.client_class().post(reverse("login"), {"username": "alice", "password": "x"}, REMOTE_ADDR=f"10.0.{i}.1")
        self.use_link(self.request_link())
        response = self.client.post(reverse("login"), {"username": "alice", "password": NEW_PASSWORD})
        self.assertEqual(response.status_code, 302)

    def test_unknown_email_looks_the_same_as_known_email(self):
        known = self.client.post(reverse("forgot_password"), {"email": "alice@example.com"}, follow=True)
        unknown = self.client_class().post(reverse("forgot_password"), {"email": "nobody@example.com"}, follow=True)
        self.assertEqual(known.redirect_chain, unknown.redirect_chain)
        self.assertEqual(
            [str(m) for m in known.context["messages"]],
            [str(m) for m in unknown.context["messages"]],
        )

    def test_blank_email_never_matches_an_account(self):
        User.objects.create_user("noemail", "", PASSWORD)
        self.client.post(reverse("forgot_password"), {"email": ""})
        self.assertEqual(len(mail.outbox), 0)

    def test_reset_requests_are_rate_limited(self):
        for _ in range(10):
            self.client.post(reverse("forgot_password"), {"email": "alice@example.com"})
        self.assertLessEqual(len(mail.outbox), 3)

    def test_mail_errors_are_not_shown_to_visitors(self):
        with patch(MAIL_BACKEND, side_effect=OSError("smtp-internal-detail")):
            response = self.client.post(reverse("forgot_password"), {"email": "alice@example.com"}, follow=True)
        self.assertNotIn(b"smtp-internal-detail", response.content)


@override_settings(SECURE_SSL_REDIRECT=False)
class ResetTimingTests(TransactionTestCase):
    """A reply that waits for the mail server only for real accounts gives them away."""

    def test_the_reply_does_not_wait_for_the_mail_server(self):
        User.objects.create_user("alice", "alice@example.com", PASSWORD)
        release, sent = threading.Event(), threading.Event()

        def slow_send(backend, messages):
            release.wait(3)
            sent.set()
            return len(messages)

        with patch(MAIL_BACKEND, autospec=True, side_effect=slow_send):
            response = self.client.post(reverse("forgot_password"), {"email": "alice@example.com"})
            waited = sent.is_set()
            release.set()
            self.assertTrue(sent.wait(5), "the mail was never sent")
        self.assertEqual(response.status_code, 302)
        self.assertFalse(waited, "the reply waited for the mail server")


class SignUpTests(Base):
    def sign_up(self, username="bob", email="bob@example.com", client=None, **extra):
        return (client or self.client_class()).post(reverse("register"), {
            "username": username, "first_name": "B", "last_name": "B", "email": email,
            "password1": NEW_PASSWORD, "password2": NEW_PASSWORD,
        }, **extra)

    def confirm(self, path, password=NEW_PASSWORD):
        self.assertIsNotNone(path, "no verification link was mailed")
        return self.client.post(path, {"password": password})

    def can_log_in(self, username):
        client = self.client_class()
        client.post(reverse("login"), {"username": username, "password": NEW_PASSWORD})
        return "_auth_user_id" in client.session

    def user(self, username="bob"):
        return User.objects.get(username=username)

    def test_an_account_can_be_used_before_the_email_is_verified(self):
        self.sign_up()
        self.assertTrue(self.can_log_in("bob"))
        self.assertFalse(self.is_verified(self.user()))

    def test_the_mailed_link_and_the_password_verify_the_email(self):
        self.sign_up()
        path = mailed_path("verify-email")
        self.assertIsNotNone(path, "no verification link was mailed")
        self.client.get(path)  # opening the link, as a mail scanner does, is not enough
        self.assertFalse(self.is_verified(self.user()))
        self.confirm(path, "not-the-password")
        self.assertFalse(self.is_verified(self.user()))
        self.confirm(path)
        self.assertTrue(self.is_verified(self.user()))

    def test_the_link_stops_working_after_an_hour(self):
        self.sign_up()
        path = mailed_path("verify-email")
        with patch.object(PasswordResetTokenGenerator, "_now", return_value=datetime.now() + timedelta(minutes=61)):
            self.confirm(path)
        self.assertFalse(self.is_verified(self.user()))

    def test_the_link_dies_when_the_email_changes(self):
        self.sign_up()
        path = mailed_path("verify-email")
        User.objects.filter(username="bob").update(email="other@example.com")
        self.confirm(path)
        self.assertFalse(self.is_verified(self.user()))

    def test_a_taken_email_looks_the_same_as_a_new_one(self):
        self.verify(self.make_user())

        def observe(username, email):
            mail.outbox.clear()
            client = self.client_class()
            response = self.sign_up(username, email, client=client)
            page = client.get(response["Location"]) if response.status_code == 302 else response
            mails = len(mail.outbox)
            retry = self.sign_up(username, f"spare-{username}@example.com")
            return (response.status_code, response.headers.get("Location"), page.context.get("success_message"),
                    mails, self.can_log_in(username), "already exists" in retry.content.decode())

        self.assertEqual(observe("bob", "bob@example.com"), observe("mallory", "ALICE@example.com"))

    def test_a_verified_address_cannot_be_verified_by_a_second_account(self):
        self.verify(self.make_user())
        self.sign_up("mallory", "ALICE@example.com")
        self.assertIsNone(mailed_path("verify-email"))  # a notice, not a link
        self.assertFalse(self.is_verified(self.user("mallory")))

    def test_the_second_link_for_one_address_is_refused(self):
        self.sign_up("first", "bob@example.com")
        first = mailed_path("verify-email")
        self.sign_up("second", "bob@example.com")
        second = mailed_path("verify-email")
        self.confirm(first)
        self.confirm(second)
        self.assertTrue(self.is_verified(self.user("first")))
        self.assertFalse(self.is_verified(self.user("second")))

    def test_someone_elses_unverified_account_does_not_block_the_owner(self):
        self.sign_up("squatter", "bob@example.com")
        self.sign_up("bob", "bob@example.com", REMOTE_ADDR="10.2.2.2")
        self.confirm(mailed_path("verify-email"))
        self.assertTrue(self.is_verified(self.user()))

    def test_sign_up_cannot_be_used_to_flood_a_mailbox(self):
        for i in range(15):
            self.sign_up(f"bot{i}", "victim@example.com", REMOTE_ADDR=f"10.3.{i}.1")
        self.assertLessEqual(len(mail.outbox), 10)

    def test_one_stranger_cannot_use_up_your_verification_mails(self):
        for i in range(8):
            self.sign_up(f"copy{i}", "bob@example.com", REMOTE_ADDR="10.9.9.9")
        mail.outbox.clear()
        self.sign_up("bob", "bob@example.com", REMOTE_ADDR="10.2.2.2")
        self.assertIsNotNone(mailed_path("verify-email"), "the owner got no link")

    def test_an_overlong_email_is_rejected(self):
        self.sign_up("bob", "b" * 250 + "@example.com")
        self.assertFalse(User.objects.filter(username="bob").exists())

    def test_a_mail_failure_neither_loses_the_account_nor_leaks_details(self):
        with patch(MAIL_BACKEND, side_effect=OSError("provider-internal-detail")):
            response = self.sign_up()
        self.assertEqual(response.status_code, 302)
        self.assertTrue(self.can_log_in("bob"))


class ReportGateTests(Base):
    PROFILE = {"age": 30, "height": 170, "current_weight": 80, "gender": "M", "goal": "lose_weight"}

    def setUp(self):
        self.user = self.make_user()
        self.client.force_login(self.user)

    def dashboard(self):
        return self.client.get(reverse("dashboard_username", args=["alice"]))

    def save_profile(self):
        with patch("mainapp.views.AIPlan") as ai:
            ai.return_value.generate_plan.return_value = "<p>report</p>"
            response = self.client.post(reverse("complete_profile"), self.PROFILE, follow=True)
        return response, ai.return_value.generate_plan

    def log_a_day_far_from_target(self):
        self.fill_profile(self.user)
        data = {"date": timezone.localdate().isoformat(), "calories": 5000, "sleep_hours": 4, "exercise_minutes": 0}
        with patch("mainapp.views.AIPlan") as ai:
            ai.return_value.generate_plan.return_value = "<p>report</p>"
            self.client.post(reverse("dashboard_username", args=["alice"]), data)
        return ai.return_value.generate_plan

    def test_no_report_is_generated_before_the_email_is_verified(self):
        response, generate = self.save_profile()
        generate.assert_not_called()
        self.assertContains(response, "Verify your email")
        self.log_a_day_far_from_target().assert_not_called()
        self.assertEqual(DailyLog.objects.count(), 1)  # logging itself still works

    def test_reports_are_generated_once_verified(self):
        self.verify(self.user)
        self.save_profile()[1].assert_called_once()
        self.log_a_day_far_from_target().assert_called_once()

    def test_only_unverified_users_are_asked_to_verify(self):
        self.assertContains(self.dashboard(), reverse("verify_email"))
        self.verify(self.user)
        self.assertNotContains(self.dashboard(), reverse("verify_email"))


class AIReportTests(Base):
    SAVED = "<p>my saved report</p>"

    def setUp(self):
        self.user = self.make_user()
        self.verify(self.user)
        profile = self.fill_profile(self.user)
        profile.weight_loss_plan = self.SAVED
        profile.save()
        self.client.force_login(self.user)

    def saved_report(self):
        self.user.profile.refresh_from_db()
        return self.user.profile.weight_loss_plan

    def ai(self, content=None, error=None):
        """Replace the provider's client: reply with `content`, or raise `error`."""
        client = patch("mainapp.ai_service.openai.OpenAI").start()
        self.addCleanup(patch.stopall)
        create = client.return_value.chat.completions.create
        create.side_effect = error
        create.return_value.choices[0].message.content = content
        return create

    def test_a_failed_call_keeps_the_saved_report(self):
        self.ai(error=Exception("404 provider"))
        response = self.client.post(reverse("complete_profile"), ReportGateTests.PROFILE, follow=True)
        self.assertEqual(self.saved_report(), self.SAVED)
        self.assertContains(response, "could not generate your report")

    def test_an_empty_reply_keeps_the_saved_report(self):
        self.ai(content="")
        self.client.post(reverse("complete_profile"), ReportGateTests.PROFILE)
        self.assertEqual(self.saved_report(), self.SAVED)

    def test_a_failed_update_after_logging_a_day_keeps_the_saved_report(self):
        self.ai(error=Exception("429 rate limited"))
        data = {"date": timezone.localdate().isoformat(), "calories": 5000, "sleep_hours": 4, "exercise_minutes": 0}
        response = self.client.post(reverse("dashboard_username", args=["alice"]), data, follow=True)
        self.assertEqual(self.saved_report(), self.SAVED)
        self.assertEqual(DailyLog.objects.count(), 1)
        self.assertContains(response, "could not be updated")

    def test_thinking_is_switched_off_on_openrouter_only(self):
        from mainapp.ai_service import AIPlan

        create = self.ai(content="<p>ok</p>")
        with override_settings(OPENAI_BASE_URL="https://openrouter.ai/api/v1"):
            AIPlan().generate_plan({})
        self.assertEqual(create.call_args.kwargs["extra_body"], {"reasoning": {"enabled": False}})
        with override_settings(OPENAI_BASE_URL="https://api.example.com/v1"):
            AIPlan().generate_plan({})
        self.assertIsNone(create.call_args.kwargs["extra_body"])


@override_settings(OPENAI_MODEL="main/model", OPENAI_BACKUP_MODEL="backup/model",
                   OPENAI_BASE_URL="https://openrouter.ai/api/v1")
class BackupModelTests(Base):
    HEALTHY = {"age": 30, "gender": "M", "height": 170, "current_weight": 80, "goal": "lose_weight",
               "food_allergies": "None", "health_problems": [], "other_health_problems": "None"}

    def provider(self, main, backup):
        """Each model replies with the given text, or raises the given exception."""
        client = patch("mainapp.ai_service.openai.OpenAI").start()
        self.addCleanup(patch.stopall)

        def answer(**kwargs):
            reply = main if kwargs["model"] == "main/model" else backup
            if isinstance(reply, Exception):
                raise reply
            result = MagicMock()
            result.choices[0].message.content = reply
            return result

        create = client.return_value.chat.completions.create
        create.side_effect = answer
        return create

    def generate(self, **changes):
        from mainapp.ai_service import AIPlan

        return AIPlan().generate_plan({**self.HEALTHY, **changes})

    def asked(self, create):
        return [call.kwargs["model"] for call in create.call_args_list]

    def test_the_main_model_is_used_when_it_works(self):
        create = self.provider(main="<p>main</p>", backup="<p>backup</p>")
        self.assertEqual(self.generate(), "<p>main</p>")
        self.assertEqual(self.asked(create), ["main/model"])

    def test_the_backup_answers_when_the_main_model_fails(self):
        for failure in (Exception("429 busy"), ""):
            create = self.provider(main=failure, backup="<p>from backup</p>")
            plan = self.generate()
            self.assertEqual(self.asked(create), ["main/model", "backup/model"])
            self.assertIn("<p>from backup</p>", plan)
            self.assertIn("Short backup report", plan)  # the reader is told

    def test_the_backup_gets_a_short_request_and_thinks_as_little_as_it_can(self):
        create = self.provider(main=Exception("429"), backup="<p>ok</p>")
        self.generate()
        main, backup = create.call_args_list
        self.assertEqual(backup.kwargs["extra_body"], {"reasoning": {"effort": "low"}})
        length = lambda call: len(call.kwargs["messages"][-1]["content"])
        self.assertLess(length(backup), length(main) / 2)

    def test_conditions_or_allergies_are_never_given_to_the_backup(self):
        for change in ({"health_problems": ["kidney"]}, {"other_health_problems": "heart condition"},
                       {"food_allergies": "peanuts"}):
            create = self.provider(main=Exception("429"), backup="<p>ok</p>")
            self.assertIsNone(self.generate(**change), change)
            self.assertEqual(self.asked(create), ["main/model"], change)

    def test_typing_no_is_not_a_condition(self):
        create = self.provider(main=Exception("429"), backup="<p>ok</p>")
        self.assertIsNotNone(self.generate(food_allergies="No", other_health_problems="n/a"))

    def test_nothing_is_returned_when_both_fail(self):
        self.provider(main=Exception("429"), backup="")
        self.assertIsNone(self.generate())


class VerifyPageTests(Base):
    def setUp(self):
        self.user = self.make_user()
        self.client.force_login(self.user)

    def send(self):
        return self.client.post(reverse("verify_email"), {"action": "send"}, follow=True)

    def change(self, email, password=PASSWORD):
        data = {"action": "change", "email": email, "password": password}
        return self.client.post(reverse("verify_email"), data, follow=True)

    def email_now(self):
        self.user.refresh_from_db()
        return self.user.email

    def test_it_needs_a_login(self):
        response = self.client_class().get(reverse("verify_email"))
        self.assertIn("/login/", response["Location"])

    def test_the_link_can_be_sent_again(self):
        self.send()
        self.assertIsNotNone(mailed_path("verify-email"))

    def test_sending_is_rate_limited(self):
        for _ in range(10):
            self.send()
        self.assertLessEqual(len(mail.outbox), 3)

    def test_an_account_without_an_email_can_add_one(self):
        User.objects.filter(pk=self.user.pk).update(email="")
        self.change("new@example.com")
        self.assertEqual(self.email_now(), "new@example.com")
        self.assertEqual(mail.outbox[-1].to, ["new@example.com"])

    def test_changing_the_email_needs_the_password(self):
        self.change("thief@example.com", "not-the-password")
        self.assertEqual(self.email_now(), "alice@example.com")

    def test_the_password_cannot_be_guessed_through_that_form(self):
        for _ in range(5):
            self.change("thief@example.com", "not-the-password")
        self.change("thief@example.com")
        self.assertEqual(self.email_now(), "alice@example.com")

    def test_a_new_email_must_be_verified_and_the_old_one_is_told(self):
        self.verify(self.user)
        self.change("new@example.com")
        self.assertFalse(self.is_verified(self.user))
        self.assertEqual(sorted(m.to[0] for m in mail.outbox), ["alice@example.com", "new@example.com"])


class LoginTests(Base):
    def setUp(self):
        self.user = self.make_user()

    def login(self, password, url=None, **data):
        return self.client.post(url or reverse("login"), {"username": "alice", "password": password, **data})

    def is_logged_in(self):
        return "_auth_user_id" in self.client.session

    def test_password_guessing_is_locked_out(self):
        for _ in range(5):
            self.login("wrong-password")
        response = self.login(PASSWORD)
        self.assertEqual(response.status_code, 429)
        self.assertFalse(self.is_logged_in())

    def test_spoofed_forwarded_header_does_not_dodge_the_lockout(self):
        for i in range(5):
            self.client.post(reverse("login"), {"username": "alice", "password": "x"}, HTTP_X_FORWARDED_FOR=f"10.0.0.{i}")
        self.login(PASSWORD)
        self.assertFalse(self.is_logged_in())

    def test_successful_logins_do_not_count_towards_the_lockout(self):
        for _ in range(8):
            self.client.logout()
            self.login(PASSWORD)
        self.assertTrue(self.is_logged_in())

    def test_admin_login_is_locked_out_too(self):
        self.user.is_staff = True
        self.user.save()
        url = reverse("admin:login")
        for _ in range(5):
            self.login("wrong-password", url=url)
        self.login(PASSWORD, url=url)
        self.assertFalse(self.is_logged_in())

    def test_next_cannot_send_users_to_another_site(self):
        for target in ("https://evil.example/x", "//evil.example/x", "javascript:alert(1)"):
            self.client.logout()
            response = self.login(PASSWORD, next=target)
            self.assertNotIn("evil.example", response["Location"])
            self.assertFalse(response["Location"].startswith("javascript:"))

    def test_next_still_works_for_pages_on_this_site(self):
        response = self.login(PASSWORD, next="/logs/")
        self.assertEqual(response["Location"], "/logs/")

    def test_logout_cannot_be_forced_by_a_link(self):
        self.client.force_login(self.user)
        self.client.get(reverse("logout"))
        self.assertTrue(self.is_logged_in())
        self.client.post(reverse("logout"))
        self.assertFalse(self.is_logged_in())

    def guess(self, password, ip, username="alice"):
        data = {"username": username, "password": password}
        return self.client_class().post(reverse("login"), data, REMOTE_ADDR=ip)

    def test_guessing_from_many_addresses_is_locked_out(self):
        for i in range(30):
            self.guess("wrong-password", f"10.0.{i}.1")
        self.assertEqual(self.guess(PASSWORD, "10.7.7.7").status_code, 429)

    def test_addresses_in_one_ipv6_network_share_a_limit(self):
        for i in range(1, 6):
            self.guess("wrong-password", f"2001:db8:1:1::{i}")
        self.assertEqual(self.guess(PASSWORD, "2001:db8:1:1:ffff::9").status_code, 429)

    def test_the_owner_still_gets_in_from_their_usual_address(self):
        self.assertEqual(self.guess(PASSWORD, "192.0.2.10").status_code, 302)
        for i in range(40):
            self.guess("wrong-password", f"10.0.{i}.1")
        self.assertEqual(self.guess(PASSWORD, "10.7.7.7").status_code, 429)
        self.assertEqual(self.guess(PASSWORD, "192.0.2.10").status_code, 302)

    def test_a_look_alike_username_cannot_reset_the_counter(self):
        self.make_user("\u00e9mile", "emile@example.com")
        self.make_user("\u00c9mile", "twin@example.com")
        allowed = 0
        for _ in range(3):
            for _ in range(4):
                allowed += self.guess("wrong-password", "10.1.1.1", "\u00e9mile").status_code != 429
            self.guess(PASSWORD, "10.1.1.1", "\u00c9mile")
        self.assertEqual(allowed, 5)


class AccessControlTests(Base):
    def test_private_pages_require_login(self):
        for name, args in [("dashboard", []), ("dashboard_username", ["alice"]), ("logs", []),
                           ("complete_profile", []), ("download_plan", []),
                           ("food_calorie", []), ("food_calorie_save", [])]:
            response = self.client.get(reverse(name, args=args))
            self.assertEqual(response.status_code, 302, name)
            self.assertIn("/login/", response["Location"], name)

    def test_the_browser_is_told_not_to_keep_signed_in_pages(self):
        user = self.make_user()
        profile = self.fill_profile(user)
        profile.weight_loss_plan = "<p>private</p>"
        profile.save()
        self.client.force_login(user)
        for name, args in [("dashboard_username", ["alice"]), ("logs", []),
                           ("complete_profile", []), ("download_plan", [])]:
            response = self.client.get(reverse(name, args=args))
            self.assertEqual(response.status_code, 200, name)
            self.assertIn("no-store", response.headers.get("Cache-Control", ""), name)

    def test_users_cannot_open_each_others_dashboard(self):
        alice, bob = self.make_user(), self.make_user("bob", "bob@example.com")
        self.client.force_login(bob)
        response = self.client.get(reverse("dashboard_username", args=[alice.username]))
        self.assertRedirects(response, "/dashboard/bob/", fetch_redirect_response=False)

    def test_regular_users_cannot_open_admin(self):
        self.client.force_login(self.make_user())
        response = self.client.get(reverse("admin:auth_user_changelist"))
        self.assertEqual(response.status_code, 302)

    def test_content_editors_manage_content_but_not_accounts(self):
        editor = self.make_user("editor", "editor@example.com", is_staff=True)
        editor.groups.add(Group.objects.get(name="Content editors"))
        self.client.force_login(editor)
        self.assertEqual(self.client.get(reverse("admin:mainapp_tip_changelist")).status_code, 200)
        self.assertEqual(self.client.get(reverse("admin:mainapp_doctor_changelist")).status_code, 200)
        self.assertEqual(self.client.get(reverse("admin:auth_user_changelist")).status_code, 403)

    def test_admin_address_is_configurable(self):
        self.assertEqual(reverse("admin:index"), "/" + settings.ADMIN_URL)


class XSSTests(Base):
    def setUp(self):
        self.user = self.make_user()
        profile = self.fill_profile(self.user)
        profile.weight_loss_plan = MALICIOUS_PLAN
        profile.save()
        self.client.force_login(self.user)

    def assert_clean(self, html):
        for bad in ("steal()", "onerror", "javascript:", "<iframe", "evil.example", "position"):
            self.assertNotIn(bad, html)
        self.assertIn(">Plan</h2>", html)
        self.assertIn("color:#1B7A72", html.replace(" ", ""))

    def test_dashboard_sanitizes_the_ai_plan(self):
        page = self.client.get(reverse("dashboard_username", args=["alice"])).content.decode()
        self.assert_clean(page.split('id="planContent"')[1].split('class="tips-section"')[0])

    def test_downloaded_plan_is_sanitized(self):
        self.assert_clean(self.client.get(reverse("download_plan")).content.decode())

    def test_doctor_filter_does_not_build_html_from_data(self):
        Doctor.objects.create(name="A", specialty="Cardiology")
        page = self.client.get(reverse("doctor")).content.decode()
        self.assertNotIn("innerHTML", page)

    def test_ai_errors_do_not_leak_server_details(self):
        from mainapp.ai_service import AIPlan
        with patch("mainapp.ai_service.openai.OpenAI") as client:
            client.return_value.chat.completions.create.side_effect = Exception("401 internal-detail")
            html = AIPlan().generate_plan({})
        self.assertIsNone(html)  # nothing from the provider reaches the page


class InputLimitTests(Base):
    def setUp(self):
        self.user = self.make_user()
        self.client.force_login(self.user)

    def save_food(self, body):
        return self.client.post(reverse("food_calorie_save"), body, content_type="application/json")

    def test_bad_calorie_payloads_get_400_not_a_crash(self):
        for body in ('{"calories": 1e400}', '{"calories": 99999999999999999999}', '[1]', '"x"',
                     '{"calories": -5}', '{"calories": 10, "date": "0001-01-01"}',
                     '{"calories": 10, "date": "2999-01-01"}', 'not json'):
            self.assertEqual(self.save_food(body).status_code, 400, body)
        self.assertFalse(DailyLog.objects.exists())

    def test_valid_calories_are_saved_and_added_up(self):
        self.save_food('{"calories": 200}')
        response = self.save_food('{"calories": 300}')
        self.assertEqual(response.json()["total_calories"], 500)

    def test_huge_daily_log_values_are_rejected(self):
        response = self.client.post(reverse("dashboard_username", args=["alice"]), {
            "date": timezone.localdate().isoformat(), "calories": "99999999999999999999",
            "sleep_hours": "99", "exercise_minutes": "99999999999999999999",
        })
        self.assertEqual(response.status_code, 200)
        self.assertFalse(DailyLog.objects.exists())

    def scan(self, upload):
        with patch("mainapp.views._predict_food", return_value=("biryani", 90.0, ["biryani"])) as predict:
            response = self.client.post(reverse("food_calorie"), {"image": upload, "weight_grams": 200})
        return response, predict

    def test_normal_photo_is_accepted(self):
        response, _ = self.scan(image_upload())
        self.assertEqual(response.status_code, 200)

    def test_oversized_file_is_rejected(self):
        upload = image_upload()
        padded = SimpleUploadedFile("food.jpg", upload.read() + b"0" * (11 * 1024 * 1024), "image/jpeg")
        response, predict = self.scan(padded)
        self.assertEqual(response.status_code, 400)
        predict.assert_not_called()

    def test_huge_pixel_dimensions_are_rejected(self):
        response, predict = self.scan(image_upload(size=(8000, 8000), fmt="PNG", name="big.png"))
        self.assertEqual(response.status_code, 400)
        predict.assert_not_called()

    def test_unexpected_image_formats_are_rejected(self):
        response, predict = self.scan(image_upload(fmt="TIFF", name="food.tiff"))
        self.assertEqual(response.status_code, 400)
        predict.assert_not_called()

    def test_other_image_decoders_never_see_the_upload(self):
        from PIL.TiffImagePlugin import TiffImageFile

        upload = image_upload(fmt="TIFF", name="food.jpg")
        with patch.object(TiffImageFile, "_open", autospec=True, side_effect=SyntaxError) as decoder:
            response, _ = self.scan(upload)
        self.assertEqual(response.status_code, 400)
        decoder.assert_not_called()

    def test_prediction_errors_are_not_shown(self):
        with patch("mainapp.views._predict_food", side_effect=RuntimeError("model-internal-detail")):
            response = self.client.post(reverse("food_calorie"), {"image": image_upload(), "weight_grams": 200})
        self.assertNotIn(b"model-internal-detail", response.content)


class RateLimitTests(Base):
    def setUp(self):
        self.user = self.make_user()
        self.verify(self.user)
        self.client.force_login(self.user)

    def test_logging_a_day_saves_it_and_updates_the_plan_at_most_5_times_an_hour(self):
        self.fill_profile(self.user)
        data = {"date": timezone.localdate().isoformat(), "calories": 5000, "sleep_hours": 4, "exercise_minutes": 0}
        with patch("mainapp.views.AIPlan") as ai:
            ai.return_value.generate_plan.return_value = "<p>updated</p>"
            for _ in range(7):
                response = self.client.post(reverse("dashboard_username", args=["alice"]), data)
                self.assertEqual(response.status_code, 302)
        self.assertEqual(ai.return_value.generate_plan.call_count, 5)
        self.assertEqual(DailyLog.objects.get().calories, 5000)
        self.user.profile.refresh_from_db()
        self.assertEqual(self.user.profile.weight_loss_plan, "<p>updated</p>")

    def test_food_scanner_is_rate_limited(self):
        with patch("mainapp.views._predict_food", return_value=("biryani", 90.0, ["biryani"])):
            codes = [
                self.client.post(reverse("food_calorie"), {"image": image_upload(), "weight_grams": 100}).status_code
                for _ in range(21)
            ]
        self.assertEqual(codes[-1], 429)

    def test_paid_ai_plan_generation_is_rate_limited(self):
        data = {"age": 30, "height": 170, "current_weight": 80, "gender": "M", "goal": "lose_weight"}
        with patch("mainapp.views.AIPlan") as ai:
            ai.return_value.generate_plan.return_value = "<p>ok</p>"
            for _ in range(10):
                self.client.post(reverse("complete_profile"), data)
        self.assertLessEqual(ai.return_value.generate_plan.call_count, 5)

    def test_registration_is_rate_limited(self):
        self.client.logout()
        for i in range(15):
            self.client.post(reverse("register"), {
                "username": f"bot{i}", "first_name": "B", "last_name": "B", "email": f"bot{i}@example.com",
                "password1": NEW_PASSWORD, "password2": NEW_PASSWORD,
            })
        self.assertLessEqual(User.objects.filter(username__startswith="bot").count(), 10)


class HeaderTests(Base):
    def pages(self):
        user = self.make_user()
        profile = self.fill_profile(user)
        profile.weight_loss_plan = "<p>ok</p>"
        profile.save()
        Tip.objects.create(title="T", slug="t", content="word " * 40)
        Doctor.objects.create(name="A", specialty="Cardiology")
        for name in ("home", "about", "login", "register", "forgot_password", "tips_list", "doctor"):
            yield name, self.client.get(reverse(name))
        self.client.force_login(user)
        yield "dashboard", self.client.get(reverse("dashboard_username", args=["alice"]))
        for name in ("logs", "complete_profile", "verify_email"):
            yield name, self.client.get(reverse(name))

    def test_every_page_has_a_strict_script_policy_that_its_scripts_satisfy(self):
        for name, response in self.pages():
            self.assertEqual(response.status_code, 200, name)
            policy = dict(
                part.strip().split(" ", 1) for part in response.headers.get("Content-Security-Policy", "").split(";") if part.strip()
            )
            self.assertNotIn("unsafe-inline", policy.get("script-src", "unsafe-inline"), name)
            nonce = re.search(r"'nonce-([^']+)'", policy["script-src"]).group(1)
            html = response.content.decode()
            for tag in re.findall(r"<script\b[^>]*>", html):
                self.assertTrue("src=" in tag or f'nonce="{nonce}"' in tag, f"{name}: {tag} would be blocked")
            self.assertIsNone(re.search(r"<[^>]+\son\w+\s*=", html), f"{name} has an inline event handler")

    def test_browser_protection_headers(self):
        headers = self.client.get(reverse("home")).headers
        self.assertEqual(headers["X-Frame-Options"], "DENY")
        self.assertEqual(headers["X-Content-Type-Options"], "nosniff")
        self.assertIn("camera=()", headers.get("Permissions-Policy", ""))

    def test_no_cross_origin_access_is_granted(self):
        headers = self.client.get(reverse("home"), HTTP_ORIGIN="https://evil.example").headers
        self.assertNotIn("Access-Control-Allow-Origin", headers)


class ModelLoadingTests(Base):
    def test_a_tampered_model_file_cannot_run_code(self):
        from mainapp import apps

        with tempfile.TemporaryDirectory() as folder:
            marker = os.path.join(folder, "pwned")
            model_file = os.path.join(folder, "evil.pt")

            class Payload:
                def __reduce__(self):
                    return (os.mkdir, (marker,))

            with open(model_file, "wb") as handle:
                pickle.dump(Payload(), handle)

            config = apps.MainappConfig("mainapp", sys.modules["mainapp"])
            with patch.object(apps, "food_model", None), patch.object(apps, "food_class_names", None), \
                    patch.object(apps.os.path, "join", return_value=model_file):
                config.ready()
            self.assertFalse(os.path.exists(marker))


class ProductionSettingsTests(TestCase):
    """Load the settings in a fresh process, the way a server would."""

    KEYS = ("SECRET_KEY", "OPENAI_API_KEY", "BREVO_API_KEY", "EMAIL_FROM")

    def run_settings(self, code, **env):
        clean = {k: v for k, v in os.environ.items()
                 if not k.startswith(("DJANGO_", "OPENAI_", "EMAIL_")) and k not in self.KEYS}
        clean.update({"DJANGO_ENV_FILE": os.devnull, "PYTHONDONTWRITEBYTECODE": "1", **env})
        return subprocess.run([sys.executable, "-c", code], cwd=BASE_DIR, env=clean, capture_output=True, text=True)

    PRODUCTION = dict(
        DJANGO_SECRET_KEY="t3st-only-" + "k9Qz7Lm2Xv4Rb8Np" * 3,
        DJANGO_ALLOWED_HOSTS="health.example.com",
        DJANGO_ADMIN_URL="staff-area-test/",
        DJANGO_TRUSTED_PROXY_COUNT="0",
        BREVO_API_KEY="test-key-not-real",
        EMAIL_FROM="Smart Health Companion <no-reply@example.com>",
    )
    SHOW = ("from smart_health_companion import settings as s;"
            "print(s.DEBUG, s.SESSION_COOKIE_SECURE, s.CSRF_COOKIE_SECURE, s.SECURE_SSL_REDIRECT, s.SECURE_HSTS_SECONDS > 0)")

    def test_defaults_are_safe_for_production(self):
        result = self.run_settings(self.SHOW, **self.PRODUCTION)
        self.assertEqual(result.stdout.split(), ["False", "True", "True", "True", "True"], result.stderr)

    def test_refuses_to_start_without_a_secret_key_or_admin_address(self):
        for missing in ("DJANGO_SECRET_KEY", "DJANGO_ADMIN_URL", "DJANGO_TRUSTED_PROXY_COUNT",
                        "BREVO_API_KEY", "EMAIL_FROM"):
            env = {k: v for k, v in self.PRODUCTION.items() if k != missing}
            result = self.run_settings(self.SHOW, **env)
            self.assertNotEqual(result.returncode, 0, missing)
            self.assertIn(missing, result.stderr)

    def test_mail_goes_through_brevo(self):
        result = self.run_settings("from smart_health_companion import settings as s; print(s.EMAIL_BACKEND)",
                                   **self.PRODUCTION)
        self.assertEqual(result.stdout.split()[-1:], ["anymail.backends.brevo.EmailBackend"], result.stderr)

    def test_a_wildcard_host_is_refused(self):
        # E-mailed links are built from the host name, so "*" would let an attacker choose it.
        result = self.run_settings(self.SHOW, **{**self.PRODUCTION, "DJANGO_ALLOWED_HOSTS": "*"})
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("DJANGO_ALLOWED_HOSTS", result.stderr)

    def test_the_example_config_does_not_turn_debug_on(self):
        result = self.run_settings("from smart_health_companion import settings as s; print(s.DEBUG)",
                                   DJANGO_ENV_FILE=".env.example", **self.PRODUCTION)
        self.assertEqual(result.stdout.split()[-1:], ["False"], result.stderr)

    def test_default_admin_address_is_gone_when_renamed(self):
        code = ("import django, os; os.environ['DJANGO_SETTINGS_MODULE']='smart_health_companion.settings';"
                "django.setup(); from django.urls import resolve, Resolver404;\n"
                "try:\n    resolve('/admin/'); print('found')\n"
                "except Resolver404:\n    print('missing')")
        result = self.run_settings(code, **self.PRODUCTION)
        self.assertEqual(result.stdout.split()[-1:], ["missing"], result.stderr)


class RepositoryHygieneTests(TestCase):
    def test_no_credentials_are_written_in_the_source(self):
        source = (BASE_DIR / "smart_health_companion" / "settings.py").read_text(encoding="utf-8")
        self.assertIsNone(re.search(r"sk-or-v1-|sk-[A-Za-z0-9]{20}|django-insecure-", source))
        self.assertIsNone(re.search(r"(PASSWORD|SECRET_KEY|API_KEY|HOST_USER)\s*=\s*['\"][^'\"]+['\"]", source))

    def test_no_mail_key_is_written_in_any_project_file(self):
        files = [p for p in BASE_DIR.rglob("*") if p.suffix in (".py", ".html", ".txt", ".md", ".example")
                 and ".venv" not in p.parts]
        files.append(BASE_DIR.parent / "README.md")
        for path in files:
            self.assertIsNone(re.search(r"xkeysib-[0-9a-f]{20}", path.read_text(encoding="utf-8")), path)

    def test_private_files_are_ignored_by_git(self):
        for path in (".env", "db.sqlite3", "db.sqlite3.bak-2026-12-26", "mainapp/__pycache__/x.pyc", ".venv/x"):
            result = subprocess.run(["git", "check-ignore", "--no-index", "-q", path], cwd=BASE_DIR)
            self.assertEqual(result.returncode, 0, path)

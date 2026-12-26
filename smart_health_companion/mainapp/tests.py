"""Security regression tests. Each one describes an attack that must not work."""
import io
import os
import pickle
import re
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock, patch

from django.conf import settings
from django.contrib.auth.models import Group, User
from django.contrib.auth.tokens import PasswordResetTokenGenerator
from django.core import mail
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import OperationalError
from django.test import TestCase, TransactionTestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from django.utils.html import escape
from PIL import Image

from mainapp.models import DailyLog, Doctor, Profile, Tip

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


def mailed_code():
    """The verification code in the newest e-mail, or None."""
    found = mail.outbox and re.search(r"\b(\d{8})\b", mail.outbox[-1].body)
    return found.group(1) if found else None


def pdf_text(content):
    from pypdf import PdfReader

    return "\n".join(page.extract_text() for page in PdfReader(io.BytesIO(content)).pages)


MAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend.send_messages"


@override_settings(SECURE_SSL_REDIRECT=False)
class Base(TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.enterClassContext(patch("mainapp.reports.run_report_in_background", lambda job: job()))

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

    def test_resetting_the_password_does_not_count_as_verifying(self):
        self.use_link(self.request_link())
        self.assertFalse(self.is_verified(self.user))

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
    def sign_up(self, username="bob", email="bob@example.com", client=None):
        return (client or self.client_class()).post(reverse("register"), {
            "username": username, "first_name": "B", "last_name": "B", "email": email,
            "password1": NEW_PASSWORD, "password2": NEW_PASSWORD,
        })

    def can_log_in(self, username):
        client = self.client_class()
        client.post(reverse("login"), {"username": username, "password": NEW_PASSWORD})
        return "_auth_user_id" in client.session

    def test_signing_up_opens_an_unverified_account_and_sends_nothing(self):
        self.sign_up()
        self.assertTrue(self.can_log_in("bob"))
        self.assertFalse(self.is_verified(User.objects.get(username="bob")))
        self.assertEqual(len(mail.outbox), 0)  # the code is sent when the user asks for it

    def test_a_taken_email_looks_the_same_as_a_new_one(self):
        self.verify(self.make_user())

        def observe(username, email):
            client = self.client_class()
            response = self.sign_up(username, email, client=client)
            page = client.get(response["Location"]) if response.status_code == 302 else response
            retry = self.sign_up(username, f"spare-{username}@example.com")
            return (response.status_code, response.headers.get("Location"), page.context.get("success_message"),
                    len(mail.outbox), self.can_log_in(username), "already exists" in retry.content.decode())

        self.assertEqual(observe("bob", "bob@example.com"), observe("mallory", "ALICE@example.com"))

    def test_an_overlong_email_is_rejected(self):
        self.sign_up("bob", "b" * 250 + "@example.com")
        self.assertFalse(User.objects.filter(username="bob").exists())


class ReportGateTests(Base):
    PROFILE = {"age": 30, "height": 170, "current_weight": 80, "gender": "M", "goal": "lose_weight"}

    def setUp(self):
        self.user = self.make_user()
        self.client.force_login(self.user)

    def dashboard(self):
        return self.client.get(reverse("dashboard_username", args=["alice"]))

    def save_profile(self):
        with patch("mainapp.reports.AIPlan") as ai:
            ai.return_value.generate_plan.return_value = "<p>report</p>"
            response = self.client.post(reverse("complete_profile"), self.PROFILE, follow=True)
        return response, ai.return_value.generate_plan

    def log_a_day_far_from_target(self):
        self.fill_profile(self.user)
        data = {"date": timezone.localdate().isoformat(), "calories": 5000, "sleep_hours": 4, "exercise_minutes": 0}
        with patch("mainapp.reports.AIPlan") as ai:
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
        self.assertContains(response, "could not generate your report")

    def test_thinking_is_switched_off_on_openrouter_only(self):
        from mainapp.ai_service import AIPlan

        create = self.ai(content="<p>ok</p>")
        with override_settings(OPENAI_BASE_URL="https://openrouter.ai/api/v1"):
            AIPlan().generate_plan({})
        self.assertEqual(create.call_args.kwargs["extra_body"], {"reasoning": {"enabled": False}})
        with override_settings(OPENAI_BASE_URL="https://api.example.com/v1"):
            AIPlan().generate_plan({})
        self.assertIsNone(create.call_args.kwargs["extra_body"])


@override_settings(OPENAI_MODEL="main/model", OPENAI_SECOND_MODEL="", OPENAI_BACKUP_MODEL="backup/model",
                   OPENAI_BASE_URL="https://openrouter.ai/api/v1")
class BackupModelTests(Base):
    HEALTHY = {"age": 30, "gender": "M", "height": 170, "current_weight": 80, "goal": "lose_weight",
               "food_allergies": "None", "health_problems": [], "other_health_problems": "None"}

    def provider(self, main, backup, second=None):
        """Each model replies with the given text, or raises the given exception."""
        client = patch("mainapp.ai_service.openai.OpenAI").start()
        self.addCleanup(patch.stopall)

        def answer(**kwargs):
            reply = {"main/model": main, "second/model": second}.get(kwargs["model"], backup)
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
        self.provider(main=Exception("429"), backup="<p>ok</p>")
        self.assertIsNotNone(self.generate(food_allergies="No", other_health_problems="n/a"))

    @override_settings(OPENAI_SECOND_MODEL="second/model")
    def test_a_second_model_writes_the_full_report_before_the_short_one_is_used(self):
        create = self.provider(main=Exception("429"), second="<p>full report</p>", backup="<p>short</p>")
        for conditions in ([], ["kidney"]):
            create.reset_mock()
            self.assertEqual(self.generate(health_problems=conditions), "<p>full report</p>")
            self.assertEqual(self.asked(create), ["main/model", "second/model"])
            main, second = create.call_args_list
            self.assertEqual(second.kwargs["messages"], main.kwargs["messages"])  # the same full request

    @override_settings(OPENAI_SECOND_MODEL="second/model")
    def test_the_short_report_is_the_last_resort(self):
        create = self.provider(main=Exception("429"), second="", backup="<p>short</p>")
        self.assertIn("<p>short</p>", self.generate())
        self.assertEqual(self.asked(create), ["main/model", "second/model", "backup/model"])

    def test_nothing_is_returned_when_both_fail(self):
        self.provider(main=Exception("429"), backup="")
        self.assertIsNone(self.generate())


class PdfDownloadTests(Base):
    REPORT = ('<header style="background:linear-gradient(135deg, #2c3e50 0%, #4a6b99 100%);color:white">'
              '<h1>Weight plan banner</h1></header>'
              '<div style="font-family:&quot;Segoe UI&quot;, sans-serif; display:grid; gap:15px">'
              '<h2>\U0001F34E Breakfast</h2><p>Oats and \u00bd banana \u2192 300 kcal</p>'
              '<table><tr><th>Week</th></tr><tr><td>Weeks 1-2</td></tr></table></div>')

    def setUp(self):
        self.user = self.make_user()
        self.client.force_login(self.user)

    def download(self, report):
        profile = self.user.profile
        profile.weight_loss_plan = report
        profile.save()
        return self.client.get(reverse("download_plan"))

    def test_the_download_is_a_pdf_holding_the_report(self):
        response = self.download(self.REPORT)
        self.assertEqual(response["Content-Type"], "application/pdf")
        self.assertIn('filename="weight_loss_plan.pdf"', response["Content-Disposition"])
        self.assertTrue(response.content.startswith(b"%PDF"))
        text = pdf_text(response.content)
        for expected in ("Weight plan banner", "Breakfast", "\u00bd banana \u2192 300 kcal", "Weeks 1-2"):
            self.assertIn(expected, text)
        self.assertNotIn("\U0001F34E", text)  # the font has no emoji; no empty boxes

    def test_colored_banners_stay_boxes_so_white_text_shows(self):
        from mainapp.pdf import prepare

        html = prepare(self.REPORT)
        self.assertNotIn("<header", html)
        self.assertIn("background-color:#2c3e50", html.replace(" ", ""))
        self.assertNotIn("grid", html)

    def test_a_layout_too_big_to_draw_still_gives_a_pdf(self):
        cell = "".join(f"<p>line {i}</p>" for i in range(300))
        response = self.download(f"<table><tr><td>{cell}</td></tr></table>")
        self.assertEqual(response.status_code, 200)
        self.assertIn("line 299", pdf_text(response.content))

    def test_the_converter_fetches_nothing_from_the_network(self):
        from mainapp.pdf import render

        requests = []

        class Spy(BaseHTTPRequestHandler):
            def do_GET(self):
                requests.append(self.path)
                self.send_response(404)
                self.end_headers()

            def log_message(self, *args):
                pass

        server = HTTPServer(("127.0.0.1", 0), Spy)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        base = f"http://127.0.0.1:{server.server_port}"
        render(f'<img src="{base}/image.png"><link rel="stylesheet" href="{base}/style.css"><p>text</p>')
        self.assertEqual(requests, [])

    def test_the_button_says_download_pdf(self):
        self.download("<p>ok</p>")
        page = self.client.get(reverse("dashboard_username", args=["alice"]))
        self.assertContains(page, "Download PDF")
        self.assertNotContains(page, "Download Plan")

    def test_downloads_are_rate_limited(self):
        self.download("<p>ok</p>")
        codes = [self.client.get(reverse("download_plan")).status_code for _ in range(12)]
        self.assertEqual(codes[-1], 429)


class ProfileFormTests(Base):
    def setUp(self):
        self.user = self.make_user()
        self.client.force_login(self.user)

    def page(self):
        return self.client.get(reverse("complete_profile")).content.decode()

    def checked(self, html, name):
        tags = re.findall(rf'<input[^>]*name="{name}"[^>]*>', html)
        return [re.search(r'value="([^"]*)"', tag).group(1) for tag in tags if " checked" in tag]

    def test_saved_answers_come_back_selected(self):
        profile = self.fill_profile(self.user)
        profile.gender, profile.goal, profile.exercise_place = "F", "build_muscle", "home"
        profile.health_problems = ["kidney", "asthma"]
        profile.save()
        html = self.page()
        self.assertEqual(self.checked(html, "gender"), ["F"])
        self.assertEqual(self.checked(html, "goal"), ["build_muscle"])
        self.assertEqual(self.checked(html, "exercise_place"), ["home"])
        self.assertEqual(self.checked(html, "health_problems"), ["kidney", "asthma"])
        self.assertIn('value="170.0"', html)

    def test_required_questions_offer_no_blank_answer(self):
        html = self.page()
        for name in ("gender", "goal"):
            values = re.findall(rf'<input[^>]*name="{name}"[^>]*value="([^"]*)"', html)
            values += re.findall(rf'<input[^>]*value="([^"]*)"[^>]*name="{name}"', html)
            self.assertTrue(values, name)
            self.assertNotIn("", values, name)

    def test_the_save_button_says_what_will_happen(self):
        self.assertIn(">Save profile</button>", self.page())
        self.verify(self.user)
        self.assertIn(">Save and create my report</button>", self.page())

    def test_every_answer_can_be_sent_back(self):
        data = {"age": 30, "height": 170, "current_weight": 80, "target_weight": 70, "gender": "F",
                "goal": "both", "exercise_place": "", "activity_level": "", "food_allergies": "peanuts",
                "health_problems": ["kidney"], "other_health_problems": ""}
        response = self.client.post(reverse("complete_profile"), data)
        self.assertEqual(response.status_code, 302)
        self.user.profile.refresh_from_db()
        self.assertEqual(self.user.profile.goal, "both")
        self.assertEqual(self.user.profile.health_problems, ["kidney"])


class VerificationCodeTests(Base):
    def setUp(self):
        self.user = self.make_user()
        self.client.force_login(self.user)

    def send(self, client=None, **extra):
        data = {"action": "send"}
        return (client or self.client).post(reverse("verify_email"), data, follow=True, **extra)

    def enter(self, code, client=None):
        self.assertIsNotNone(code, "no code was mailed")
        data = {"action": "confirm", "code": code}
        return (client or self.client).post(reverse("verify_email"), data, follow=True)

    def other_code(self, code):
        return "00000000" if code != "00000000" else "11111111"

    def logged_in(self, username, email="alice@example.com"):
        user = self.make_user(username, email)
        client = self.client_class()
        client.force_login(user)
        return user, client

    def test_the_dashboard_has_a_button_that_sends_the_code(self):
        page = self.client.get(reverse("dashboard_username", args=["alice"]))
        self.assertContains(page, f'action="{reverse("verify_email")}"')
        self.assertContains(page, 'name="action" value="send"')
        self.send()
        self.assertEqual(mail.outbox[-1].to, ["alice@example.com"])
        self.assertIsNotNone(mailed_code())

    def test_the_code_verifies_the_email(self):
        self.send()
        response = self.enter(mailed_code())
        self.assertTrue(self.is_verified(self.user))
        self.assertContains(response, "Email verified")

    def test_a_code_typed_with_spaces_works(self):
        self.send()
        code = mailed_code()
        self.enter(f" {code[:4]} {code[4:]} " if code else code)
        self.assertTrue(self.is_verified(self.user))

    def test_a_wrong_code_does_not_verify(self):
        self.send()
        response = self.enter(self.other_code(mailed_code()))
        self.assertFalse(self.is_verified(self.user))
        self.assertContains(response, "wrong or has expired")

    def test_the_code_cannot_be_guessed(self):
        self.send()
        code = mailed_code()
        for _ in range(5):
            self.enter(self.other_code(code))
        self.enter(code)
        self.assertFalse(self.is_verified(self.user))

    def test_the_code_works_only_once(self):
        from mainapp.models import VerifiedEmail

        self.send()
        code = mailed_code()
        self.enter(code)
        VerifiedEmail.objects.all().delete()
        self.enter(code)
        self.assertFalse(self.is_verified(self.user))

    def test_the_code_expires_after_ten_minutes(self):
        self.send()
        with patch("mainapp.accounts.timezone.now", return_value=timezone.now() + timedelta(minutes=11)):
            self.enter(mailed_code())
        self.assertFalse(self.is_verified(self.user))

    def test_only_the_newest_code_works(self):
        self.send()
        first = mailed_code()
        self.send()
        second = mailed_code()
        if first != second:
            self.enter(first)
            self.assertFalse(self.is_verified(self.user))
        self.enter(second)
        self.assertTrue(self.is_verified(self.user))

    def test_a_code_dies_when_the_email_changes(self):
        self.send()
        User.objects.filter(pk=self.user.pk).update(email="other@example.com")
        self.enter(mailed_code())
        self.assertFalse(self.is_verified(self.user))

    def test_another_account_cannot_use_my_code(self):
        self.send()
        bob, client = self.logged_in("bob", "bob@example.com")
        self.enter(mailed_code(), client=client)
        self.assertFalse(self.is_verified(bob))

    def test_the_code_is_not_stored_in_plain_text(self):
        from mainapp.models import EmailCode

        self.send()
        stored = [v for row in EmailCode.objects.values() for v in row.values() if isinstance(v, str)]
        self.assertNotIn(mailed_code(), stored)

    def test_sending_is_rate_limited(self):
        for _ in range(10):
            self.send()
        self.assertLessEqual(len(mail.outbox), 3)

    def test_a_verified_address_gets_a_notice_instead_of_a_code(self):
        normal = self.send()
        self.enter(mailed_code())
        mallory, client = self.logged_in("mallory", "ALICE@example.com")
        response = self.send(client=client)
        self.assertIsNone(mailed_code())
        said = lambda page: [str(m).lower() for m in page.context["messages"]]
        self.assertEqual(said(response), said(normal))  # nothing gives the other account away

    def test_the_second_account_for_one_address_is_refused(self):
        self.send()
        first = mailed_code()
        second_user, client = self.logged_in("second")
        self.send(client=client)
        second = mailed_code()
        self.enter(first)
        self.enter(second, client=client)
        self.assertTrue(self.is_verified(self.user))
        self.assertFalse(self.is_verified(second_user))

    def test_one_stranger_cannot_use_up_your_codes(self):
        for i in range(8):
            _, client = self.logged_in(f"copy{i}", "bob@example.com")
            self.send(client=client, REMOTE_ADDR="10.9.9.9")
        mail.outbox.clear()
        _, bob = self.logged_in("bob", "bob@example.com")
        self.send(client=bob, REMOTE_ADDR="10.2.2.2")
        self.assertIsNotNone(mailed_code(), "the owner got no code")

    def test_the_app_cannot_be_used_to_flood_a_mailbox(self):
        for i in range(15):
            _, client = self.logged_in(f"bot{i}", "victim@example.com")
            self.send(client=client, REMOTE_ADDR=f"10.3.{i}.1")
        self.assertLessEqual(len(mail.outbox), 10)

    def test_a_mail_failure_shows_no_internal_details(self):
        with patch(MAIL_BACKEND, side_effect=OSError("provider-internal-detail")):
            response = self.send()
        self.assertContains(response, "could not send")
        self.assertNotContains(response, "provider-internal-detail")


class CodeLimitMessageTests(Base):
    """The page must not promise a mail that the limits stopped."""

    def setUp(self):
        self.user = self.make_user()
        self.client.force_login(self.user)

    def post(self, **data):
        return self.client.post(reverse("verify_email"), data, follow=True)

    def change(self, email):
        return self.post(action="change", email=email, password=PASSWORD)

    def test_asking_again_after_the_limit_says_so(self):
        self.change("new@example.com")
        self.post(action="send")
        self.post(action="send")
        mailed = len(mail.outbox)
        response = self.post(action="send")
        self.assertEqual(len(mail.outbox), mailed)
        self.assertNotContains(response, "We sent a code")
        self.assertContains(response, "Too many codes")

    def test_changing_back_to_an_address_that_hit_the_limit_says_so(self):
        self.change("new@example.com")
        self.post(action="send")
        self.post(action="send")
        self.change("other@example.com")
        mailed = len(mail.outbox)
        response = self.change("new@example.com")
        self.assertEqual(len(mail.outbox), mailed)
        self.assertNotContains(response, "We sent a code")
        self.assertContains(response, "too many codes")


class VerifyPageTests(Base):
    def setUp(self):
        self.user = self.make_user()
        self.client.force_login(self.user)

    def change(self, email, password=PASSWORD):
        data = {"action": "change", "email": email, "password": password}
        return self.client.post(reverse("verify_email"), data, follow=True)

    def email_now(self):
        self.user.refresh_from_db()
        return self.user.email

    def test_it_needs_a_login(self):
        response = self.client_class().get(reverse("verify_email"))
        self.assertIn("/login/", response["Location"])

    def test_an_account_without_an_email_can_add_one_and_gets_a_code(self):
        User.objects.filter(pk=self.user.pk).update(email="")
        self.change("new@example.com")
        self.assertEqual(self.email_now(), "new@example.com")
        self.assertEqual(mail.outbox[-1].to, ["new@example.com"])
        self.assertIsNotNone(mailed_code())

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

    def test_a_full_document_from_the_ai_does_not_show_its_title_as_text(self):
        from mainapp.sanitize import sanitize_plan

        page = "<!DOCTYPE html><html><head><title>Stray title</title></head><body><h1>Plan</h1></body></html>"
        clean = sanitize_plan(page)
        self.assertNotIn("Stray title", clean)
        self.assertIn("<h1>Plan</h1>", clean)

    def test_downloaded_plan_is_sanitized(self):
        text = pdf_text(self.client.get(reverse("download_plan")).content)
        self.assertIn("Plan", text)
        for bad in ("steal()", "evil.example", "javascript:", "<script"):
            self.assertNotIn(bad, text)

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

    def test_food_scanner_is_rate_limited(self):
        with patch("mainapp.views._predict_food", return_value=("biryani", 90.0, ["biryani"])):
            codes = [
                self.client.post(reverse("food_calorie"), {"image": image_upload(), "weight_grams": 100}).status_code
                for _ in range(21)
            ]
        self.assertEqual(codes[-1], 429)

    def test_paid_ai_plan_generation_is_rate_limited(self):
        data = {"age": 30, "height": 170, "current_weight": 80, "gender": "M", "goal": "lose_weight"}
        with patch("mainapp.reports.AIPlan") as ai:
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


class DailyLogMessageTests(Base):
    def test_a_rejected_day_says_what_is_wrong_with_each_field(self):
        self.make_user()
        self.client.login(username="alice", password=PASSWORD)
        data = {"date": (timezone.localdate() + timedelta(days=30)).isoformat(),
                "calories": 99999, "sleep_hours": 30, "exercise_minutes": 5000}
        response = self.client.post(reverse("dashboard_username", args=["alice"]), data)
        errors = response.context["log_form"].errors
        self.assertEqual(set(errors), {"date", "calories", "sleep_hours", "exercise_minutes"})
        for messages in errors.values():
            for message in messages:
                self.assertContains(response, escape(message))


class AutoReportUpdateTests(Base):
    """A saved day rewrites the report only when it is news, and at most once a day."""

    def setUp(self):
        self.user = self.make_user()
        self.verify(self.user)
        self.fill_profile(self.user)
        self.client.force_login(self.user)
        client = self.enterContext(patch("mainapp.ai_service.openai.OpenAI"))
        self.create = client.return_value.chat.completions.create
        self.create.return_value.choices[0].message.content = "<p>ok</p>"

    def log(self, days_ago=0, calories=5000):
        day = timezone.localdate() - timedelta(days=days_ago)
        data = {"date": day.isoformat(), "calories": calories, "sleep_hours": 4, "exercise_minutes": 0}
        self.client.post(reverse("dashboard_username", args=["alice"]), data)

    def today_is_already_logged(self):
        DailyLog.objects.create(user=self.user, date=timezone.localdate(), calories=5000,
                                sleep_hours=4, exercise_minutes=0)

    def test_filling_in_an_older_day_does_not_rewrite_it(self):
        self.today_is_already_logged()
        self.log(days_ago=3)
        self.assertEqual(self.create.call_count, 0)

    def test_saving_the_same_numbers_again_does_not_rewrite_it(self):
        self.today_is_already_logged()
        self.log()
        self.assertEqual(self.create.call_count, 0)

    def test_new_numbers_rewrite_it_at_most_once_a_day(self):
        for calories in (5000, 4500, 4000):
            self.log(calories=calories)
        self.assertEqual(self.create.call_count, 1)
        self.assertEqual(DailyLog.objects.get().calories, 4000)


class ReportStatusTests(Base):
    """What the user sees while a report is written, and which reply wins."""

    SAVED = "<p>my saved report</p>"

    def setUp(self):
        self.user = self.make_user()
        self.verify(self.user)
        profile = self.fill_profile(self.user)
        profile.weight_loss_plan = self.SAVED
        profile.save()
        self.client.force_login(self.user)
        self.jobs = []
        self.enterContext(patch("mainapp.reports.run_report_in_background", self.jobs.append))

    def save_profile(self):
        return self.client.post(reverse("complete_profile"), ReportGateTests.PROFILE, follow=True)

    def status(self):
        return self.client.get(reverse("report_status")).json()["status"]

    def dashboard(self):
        return self.client.get(reverse("dashboard_username", args=["alice"]))

    def run_job(self, job, reply):
        with patch("mainapp.reports.AIPlan") as ai:
            ai.return_value.generate_plan.return_value = reply
            job()
        return ai.return_value.generate_plan

    def saved_report(self):
        return Profile.objects.get(user=self.user).weight_loss_plan

    def test_the_page_says_the_report_is_being_written(self):
        self.assertContains(self.save_profile(), "being written")
        self.assertEqual(self.status(), "pending")
        self.assertEqual(self.saved_report(), self.SAVED)
        self.run_job(self.jobs[0], "<p>new</p>")
        self.assertEqual(self.status(), "ready")
        self.assertEqual(self.saved_report(), "<p>new</p>")
        self.assertNotContains(self.dashboard(), 'id="reportPending"')

    def test_a_replaced_request_is_not_sent_to_the_model(self):
        self.save_profile()
        self.save_profile()
        first, second = self.jobs
        self.run_job(second, "<p>newest</p>")
        self.run_job(first, "<p>older</p>").assert_not_called()
        self.assertEqual(self.saved_report(), "<p>newest</p>")

    def test_a_reply_that_arrives_after_newer_answers_is_dropped(self):
        self.save_profile()

        def answers_change_meanwhile(data):
            self.save_profile()
            return "<p>older</p>"

        with patch("mainapp.reports.AIPlan") as ai:
            ai.return_value.generate_plan.side_effect = answers_change_meanwhile
            self.jobs[0]()
        self.assertEqual(self.saved_report(), self.SAVED)
        self.assertEqual(self.status(), "pending")

    def test_a_failure_is_shown_once_and_the_old_report_kept(self):
        self.save_profile()
        self.run_job(self.jobs[0], None)
        self.assertEqual(self.status(), "failed")
        self.assertContains(self.dashboard(), "could not generate your report")
        self.assertNotContains(self.dashboard(), "could not generate your report")
        self.assertEqual(self.saved_report(), self.SAVED)

    def test_a_report_lost_in_a_restart_does_not_stay_pending(self):
        self.save_profile()
        Profile.objects.filter(user=self.user).update(report_requested_at=timezone.now() - timedelta(minutes=11))
        self.assertEqual(self.status(), "failed")

    def test_the_status_needs_a_login(self):
        response = self.client_class().get(reverse("report_status"))
        self.assertIn("/login/", response["Location"])


@override_settings(SECURE_SSL_REDIRECT=False)
class ReportInBackgroundTests(TransactionTestCase):
    def test_saving_the_profile_does_not_wait_for_the_model(self):
        from mainapp.models import VerifiedEmail

        user = User.objects.create_user("alice", "alice@example.com", PASSWORD)
        VerifiedEmail.objects.create(user=user, email=user.email)
        self.client.force_login(user)
        release, replied = threading.Event(), threading.Event()
        reply = MagicMock()
        reply.choices[0].message.content = "<p>new report</p>"

        def slow_model(**request):
            release.wait(20)
            replied.set()
            return reply

        saved = None
        with patch("mainapp.ai_service.openai.OpenAI") as client:
            client.return_value.chat.completions.create.side_effect = slow_model
            try:
                self.client.post(reverse("complete_profile"), ReportGateTests.PROFILE)
                waited_for_the_model = replied.is_set()
            finally:
                release.set()
            for _ in range(100):
                try:
                    saved = Profile.objects.get(user=user).weight_loss_plan
                except OperationalError:  # the in-memory test database locks whole tables
                    saved = None
                if saved:
                    break
                time.sleep(0.1)
        self.assertFalse(waited_for_the_model)
        self.assertEqual(saved, "<p>new report</p>")


class SaveAtOnceTests(TestCase):
    """A real database file with the project's own options, and several writers at once."""

    SCRIPT = """
import sys, threading
from datetime import date, timedelta
import django
from django.conf import settings
settings.DATABASES["default"]["NAME"] = sys.argv[1]
django.setup()
from django.contrib.auth.models import User
from django.core.management import call_command
from django.db import connections
from mainapp.models import DailyLog
call_command("migrate", verbosity=0)
users = [User.objects.create(username=f"u{number}") for number in range(8)]
connections.close_all()
start, failed = threading.Barrier(len(users)), []

def work(user):
    start.wait()
    try:
        for day in range(20):
            DailyLog.objects.update_or_create(user=user, date=date(2026, 1, 1) + timedelta(days=day),
                                              defaults={"calories": 2000})
    except Exception as error:
        failed.append(str(error))
    finally:
        connections.close_all()

threads = [threading.Thread(target=work, args=(user,)) for user in users]
for thread in threads:
    thread.start()
for thread in threads:
    thread.join()
print("failed:", len(failed), failed[:1])
"""

    def test_people_saving_a_day_at_the_same_moment_all_succeed(self):
        env = {**os.environ, "DJANGO_SETTINGS_MODULE": "smart_health_companion.settings", "DJANGO_DEBUG": "True",
               "DJANGO_SECRET_KEY": "t3st-only-load", "DJANGO_ENV_FILE": os.devnull, "PYTHONDONTWRITEBYTECODE": "1"}
        with tempfile.TemporaryDirectory() as folder:
            result = subprocess.run([sys.executable, "-c", self.SCRIPT, str(Path(folder) / "load.sqlite3")],
                                    cwd=BASE_DIR, env=env, capture_output=True, text=True, timeout=300)
        self.assertEqual(result.stdout.strip().splitlines()[-1:], ["failed: 0 []"], result.stderr[-2000:])


class HomeCardTests(Base):
    def test_the_hero_card_is_a_labelled_example_day_not_a_made_up_member(self):
        page = self.client.get(reverse("home"))
        for wording in ("Example day", "540", "kcal left", "of 2,160 kcal", "of 7 h sleep", "of exercise"):
            self.assertContains(page, wording)
        self.assertNotContains(page, "Member since")
        self.assertNotContains(page, "live-dot")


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

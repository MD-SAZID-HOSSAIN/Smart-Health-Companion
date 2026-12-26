import calendar
import json
import logging
from datetime import date as dt_date

from django.contrib import messages
from django.contrib.auth import authenticate, login, logout
from django.contrib.auth.decorators import login_required
from django.contrib.auth.views import PasswordResetConfirmView, PasswordResetView
from django.core.paginator import Paginator
from django.db.models import F
from django.http import HttpResponse, HttpResponseRedirect, JsonResponse
from django.shortcuts import render, redirect
from django.urls import reverse_lazy
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.safestring import mark_safe
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_POST

from .accounts import (is_verified, mark_verified, notify_email_changed, send_verification,
                       user_for_link)
from .ai_service import AIPlan
from .background import run_in_background
from .food_calories import FOOD_CALORIES, DISPLAY_NAMES
from .forms import (RegisterForm, ProfileForm, DailyLogForm, FoodPhotoForm, FoodLogForm,
                    SelfServicePasswordResetForm, EmailChangeForm, can_reset_by_email)
from .models import Tip, Doctor, DailyLog
from .ratelimit import clear, client_ip, hit, login_ident
from .sanitize import sanitize_plan

logger = logging.getLogger(__name__)

HOUR = 60 * 60
SIGNUP_DONE = ("Your account is ready and you can log in. To unlock your health report, open the link "
               "we email you, or ask for a new one after logging in.")
RESET_SENT = ("If an account uses that email, a reset link is on its way. It works for 1 hour. "
              "If you asked recently, use the newest email you have.")
TOO_MANY = "Too many requests. Please wait a while and try again."


def may_generate_plan(user):
    """Reports need a verified address. AI calls cost money, so a few per hour."""
    return is_verified(user) and bool(hit('ai-plan', user.pk, 5, HOUR))


def calculate_calorie_target(profile):
    #Calculate daily calories based on profile data
    if not (profile and profile.age and profile.height and profile.current_weight and profile.gender):
        return None, None
    
    # BMR calculation
    height_cm = profile.height
    weight_kg = profile.current_weight
    age_years = profile.age
    is_male = profile.gender == 'M'
    
    if is_male:
        bmr = 10 * weight_kg + 6.25 * height_cm - 5 * age_years + 5
    else:
        bmr = 10 * weight_kg + 6.25 * height_cm - 5 * age_years - 161
    
    # Activity level multipliers
    activity_factors = {
        'sedentary': 1.2,
        'lightly_active': 1.375,
        'moderately_active': 1.55,
        'very_active': 1.725,
        'extra_active': 1.9
    }
    activity_level = profile.activity_level or 'moderately_active'
    activity_factor = activity_factors.get(activity_level, 1.55)
    tdee = bmr * activity_factor
    
    # Goal-based calorie adjustment
    goal = profile.goal or ''
    if goal == 'lose_weight':
        calories = tdee - 500
    elif goal == 'maintain_weight':
        calories = tdee
    elif goal == 'build_muscle':
        calories = tdee + 300
    elif goal == 'both':
        calories = tdee
    else:
        calories = tdee
    
    return round(calories), tdee


def calculate_sleep_target(profile):

    #Calculate recommended sleep hours based on age
    if not (profile and profile.age):
        return None
    
    age_years = profile.age
    if 16 <= age_years <= 18:
        return 8
    elif 19 <= age_years <= 64:
        return 7
    elif 65 <= age_years <= 80:
        return 7.5
    else:
        return 8


def estimate_goal_time(profile, calorie_target):

    if not (profile and profile.current_weight and profile.target_weight and calorie_target):
        return None, None

    # Calculate total weight difference
    weight_diff = profile.target_weight - profile.current_weight

    # If already at target
    if abs(weight_diff) < 0.1:
        return "Already at target weight", None

    # Determine direction and calorie change per day
    goal = profile.goal
    if goal == 'lose_weight' and weight_diff < 0:
        daily_diff = 500  # kcal deficit
    elif goal == 'build_muscle' and weight_diff > 0:
        daily_diff = 300  # kcal surplus
    elif goal == 'both':
        daily_diff = 400  # mixed recomposition rate
    else:
        daily_diff = 300  # default mild rate

    # Calculate estimated days
    total_kcal_needed = abs(weight_diff) * 7700
    estimated_days = total_kcal_needed / daily_diff
    estimated_weeks = estimated_days / 7
    estimated_months = estimated_days / 30.44

    return round(estimated_weeks, 1), round(estimated_months, 1)


def register_view(request):
    if request.method == "POST":
        ip = client_ip(request)
        if not hit('register-attempt', ip, 30, HOUR):
            return render(request, "mainapp/register.html",
                          {"form": RegisterForm(), "errors": TOO_MANY}, status=429)

        form = RegisterForm(request.POST)
        if form.is_valid():
            if not hit('register', ip, 10, HOUR):
                return render(request, "mainapp/register.html",
                              {"form": RegisterForm(), "errors": TOO_MANY}, status=429)
            try:
                user = form.save()
            except Exception:
                logger.exception("Registration failed")
                return render(request, "mainapp/register.html", {
                    "form": form,
                    "errors": "Registration failed. Please try again."
                })
            send_verification(request, user)
            # success message to session for display on login page
            request.session['registration_success'] = SIGNUP_DONE
            return redirect("login")
        else:
            return render(request, "mainapp/register.html", {
                "form": form,
                "errors": "Please correct the errors below."
            })
    else:
        form = RegisterForm()
    return render(request, "mainapp/register.html", {"form": form})


@login_required
@sensitive_post_parameters('password')
def verify_email_view(request):
    """Shows whether the address is verified; sends the link again or changes the address."""
    user = request.user
    if request.method == "POST":
        if request.POST.get("action") == "change":
            change_email(request)
        elif not user.email:
            messages.error(request, "Add an email address first.")
        elif is_verified(user):
            messages.success(request, "Your email is already verified.")
        elif not hit('verify-resend', user.pk, 3, HOUR):
            messages.error(request, TOO_MANY)
        elif send_verification(request, user):
            messages.success(request, f"Check {user.email}. If nothing arrives in a few minutes, "
                                      "look in spam or try again in an hour.")
        else:
            messages.error(request, "We could not send the email. Please try again later.")
        return redirect("verify_email")
    return render(request, "mainapp/verify_email.html", {"verified": is_verified(user)})


def change_email(request):
    user = request.user
    if not hit('email-change', user.pk, 5, 15 * 60):
        messages.error(request, TOO_MANY)
        return
    form = EmailChangeForm(request.POST, user=user)
    if not form.is_valid():
        messages.error(request, form_error_text(form))
        return
    old_address, new_address = user.email, form.cleaned_data["email"]
    if new_address.lower() == old_address.lower():
        messages.success(request, "That is already your email address.")
        return

    was_verified = is_verified(user)
    user.email = new_address
    user.save(update_fields=["email"])
    if was_verified:
        notify_email_changed(request, old_address)
    if send_verification(request, user):
        messages.success(request, f"Saved. Check {new_address} to verify it.")
    else:
        messages.error(request, "Saved, but the verification email could not be sent. Try again later.")


@never_cache
@sensitive_post_parameters('password')
def confirm_email_view(request, uidb64, token):
    """The link alone is not enough: the person must also know the account's password."""
    user = user_for_link(uidb64, token)
    signed_in = request.user.is_authenticated
    if not user:
        messages.error(request, "That verification link is invalid, expired or already used.")
        return redirect("verify_email" if signed_in else "login")

    if request.method == "POST":
        if not hit('confirm-email', f'{client_ip(request)}|{user.pk}', 5, 15 * 60):
            messages.error(request, TOO_MANY)
            return render(request, "mainapp/confirm_email.html", status=429)
        if user.check_password(request.POST.get("password", "")):
            if mark_verified(user):
                messages.success(request, "Email verified. Save your profile to generate your health report.")
            else:
                messages.error(request, "That address is already verified on another account.")
            return redirect("dashboard" if signed_in else "login")
        messages.error(request, "That password is not right.")
    return render(request, "mainapp/confirm_email.html")


@sensitive_post_parameters('password')
def login_view(request):
    if request.user.is_authenticated:
        return redirect("dashboard")

    # Check for registration success message
    success_message = None
    if 'registration_success' in request.session:
        success_message = request.session.pop('registration_success')

    if request.method == "POST":
        username = request.POST.get("username")
        password = request.POST.get("password")
        next_url = request.POST.get("next") or request.GET.get("next")

        if not username or not password:
            return render(request, "mainapp/login.html", {
                "error": "Please provide both username and password.",
                "success_message": success_message
            })

        user = authenticate(request, username=username, password=password)
        if user is not None:
            if user.is_active:
                login(request, user)
                # Never send people to another site after they sign in.
                if next_url and url_has_allowed_host_and_scheme(
                        next_url, allowed_hosts={request.get_host()}, require_https=request.is_secure()):
                    return HttpResponseRedirect(next_url)
                return redirect('dashboard_username', username=user.username)
            else:
                return render(request, "mainapp/login.html", {
                    "error": "Your account is disabled. Please contact support.",
                    "success_message": success_message
                })
        elif getattr(request, 'rate_limited', False):
            return render(request, "mainapp/login.html", {
                "error": "Too many failed attempts. Please try again in 15 minutes.",
                "success_message": success_message
            }, status=429)
        else:
            return render(request, "mainapp/login.html", {
                "error": "Invalid username or password.",
                "success_message": success_message
            })

    return render(request, "mainapp/login.html", {"success_message": success_message})


@require_POST
def logout_view(request):
    logout(request)
    return redirect("home")


def home_view(request):
    return render(request, "mainapp/home.html")


def about_view(request):
    """About page with creators info"""
    return render(request, "mainapp/about.html")


@login_required
def dashboard_redirect_self(request):
    return redirect('dashboard_username', username=request.user.username)


@login_required
def dashboard_view(request, username=None):

    if username and username != request.user.username:
        return redirect('dashboard_username', username=request.user.username)
    calories = None
    calorie_message = ""
    sleep_recommendation = ""
    sleep_message = ""

    # Handle DailyLog submission
    if request.method == 'POST':
        log_form = DailyLogForm(request.POST)
        if log_form.is_valid():
            date = log_form.cleaned_data['date']
            calories_val = log_form.cleaned_data['calories']
            sleep_hours = log_form.cleaned_data['sleep_hours']
            exercise_minutes = log_form.cleaned_data['exercise_minutes']

            # Create or update the log for this user and date
            log, created = DailyLog.objects.update_or_create(
                user=request.user,
                date=date,
                defaults={
                    'calories': calories_val,
                    'sleep_hours': sleep_hours,
                    'exercise_minutes': exercise_minutes,
                    'is_ai_estimated': False,
                }
            )
            # Add success message
            if created:
                messages.success(request, f"Daily log created for {date}")
            else:
                messages.success(request, f"Daily log updated for {date}")
            # Set start tracking date on first submission
            try:
                profile = request.user.profile
                if not profile.start_tracking_date:
                    profile.start_tracking_date = date
                    profile.save(update_fields=["start_tracking_date"])
            except Exception:
                pass

            # Check if plan needs updating based on log deviation
            try:
                profile = request.user.profile
                calories_target, _ = calculate_calorie_target(profile)
                recommended_sleep_hours = calculate_sleep_target(profile)
                
                latest_log = DailyLog.objects.filter(user=request.user).order_by('-date').first()
                
                # Check deviation thresholds
                if latest_log and calories_target and recommended_sleep_hours:
                    calorie_diff = abs(latest_log.calories - calories_target)
                    sleep_diff = abs(float(latest_log.sleep_hours) - recommended_sleep_hours)
                    
                    significant = calorie_diff > 100 or sleep_diff > 1.0
                    if significant and may_generate_plan(request.user):
                        # Regenerate plan with log data
                        profile_data = {
                            'age': profile.age, 'height': profile.height, 'current_weight': profile.current_weight,
                            'target_weight': profile.target_weight, 'gender': profile.gender, 'goal': profile.goal,
                            'exercise_place': profile.exercise_place, 'activity_level': profile.activity_level,
                            'food_allergies': profile.food_allergies or 'None', 'health_problems': profile.health_problems or [],
                            'other_health_problems': profile.other_health_problems or 'None', 'bmi': profile.bmi,
                            'daily_log': {
                                'date': str(latest_log.date), 'calories': latest_log.calories,
                                'sleep_hours': float(latest_log.sleep_hours), 'exercise_minutes': latest_log.exercise_minutes,
                                'recommended_calories': calories_target, 'recommended_sleep': recommended_sleep_hours,
                            }
                        }
                        # Attach estimated goal timeline
                        try:
                            goal_weeks, goal_months = estimate_goal_time(profile, calories_target)
                            profile_data['goal_timeline_weeks'] = goal_weeks
                            profile_data['goal_timeline_months'] = goal_months
                        except Exception:
                            pass
                        try:
                            new_plan = AIPlan().generate_plan(profile_data)
                        except Exception:
                            logger.exception("Plan update failed")  # Don't break logging if AI fails
                            new_plan = None
                        # Keep the report the user already has when there is no new one.
                        if new_plan:
                            profile.weight_loss_plan = new_plan
                            profile.save(update_fields=["weight_loss_plan"])
                        else:
                            messages.warning(request, "Your day is saved, but your report could not be updated right now.")
            except Exception:
                pass  # Don't break logging flow
            return redirect('dashboard_username', username=request.user.username)
        else:
            # Form is not valid, show errors
            messages.error(request, "Please correct the errors below.")
    else:
        log_form = DailyLogForm()

    profile = getattr(request.user, "profile", None)
    
    # Calculate calorie and sleep recommendations
    calories, _ = calculate_calorie_target(profile)
    recommended_sleep_hours = calculate_sleep_target(profile)
    goal_weeks, goal_months = estimate_goal_time(profile, calories)
    
    # Set calorie message based on goal
    calorie_message = ""
    if calories and profile:
        goal = profile.goal or ''
        if goal == 'lose_weight':
            calorie_message = "Recommended ~500 kcal deficit for weight loss."
        elif goal == 'maintain_weight':
            calorie_message = "Maintain around your TDEE to keep current weight."
        elif goal == 'build_muscle':
            calorie_message = "Slight surplus (~+300 kcal) with higher protein for muscle gain."
        elif goal == 'both':
            calorie_message = "Recomposition: around TDEE with high protein and resistance training."
        else:
            calorie_message = "Balanced intake to support overall fitness."
    
    # Set sleep recommendation and message
    sleep_recommendation = ""
    sleep_message = ""
    if recommended_sleep_hours and profile:
        age_years = profile.age
        if 16 <= age_years <= 18:
            sleep_recommendation = "8 hours/night"
        elif 19 <= age_years <= 64:
            sleep_recommendation = "7 hours/night"
        elif 65 <= age_years <= 80:
            sleep_recommendation = "7–8 hours/night"
        else:
            sleep_recommendation = "7–9 hours/night"
        
        goal = profile.goal or ''
        if goal == 'build_muscle':
            sleep_message = "Aim toward upper end (8–9h) to support muscle recovery."
        elif goal == 'lose_weight':
            sleep_message = "Consistent 7–9h improves appetite control and fat loss."
        elif goal == 'both':
            sleep_message = "Prioritize 8h for recomposition and training performance."
        elif goal == 'maintain_weight':
            sleep_message = "Keep a steady schedule in the mid-range."
        elif goal == 'improve_fitness':
            sleep_message = "7–8h supports training adaptation and recovery."

    return render(request, "mainapp/dashboard.html", {
        "calories": calories,
        "calorie_message": calorie_message,
        "sleep_recommendation": sleep_recommendation,
        "sleep_message": sleep_message,
        # Sanitized here, so the template never sees the raw model output.
        "weight_loss_plan": mark_safe(sanitize_plan(profile.weight_loss_plan)) if profile else None,
        "log_form": log_form,
        "email_verified": is_verified(request.user),
        "goal_weeks": goal_weeks,
        "goal_months": goal_months,
    })


@login_required
def complete_profile_view(request):
    # Ensure profile exists
    if not hasattr(request.user, 'profile'):
        from .models import Profile
        profile = Profile.objects.create(user=request.user)
    else:
        profile = request.user.profile

    if request.method == "POST":
        form = ProfileForm(request.POST, instance=profile)
        if form.is_valid():
            profile = form.save()

            if not is_verified(request.user):
                messages.warning(request, "Profile saved. Verify your email to generate your health report.")
                return redirect("dashboard")
            if not may_generate_plan(request.user):
                messages.warning(request, "Profile saved. The plan was not regenerated: the hourly limit is reached.")
                return redirect("dashboard")

            # Generate and save weight loss plan
            try:
                profile_data = {
                    'age': profile.age,
                    'height': profile.height,
                    'current_weight': profile.current_weight,
                    'target_weight': profile.target_weight,
                    'gender': profile.gender,
                    'goal': profile.goal,
                    'exercise_place': profile.exercise_place,
                    'activity_level': profile.activity_level,
                    'food_allergies': profile.food_allergies or 'None',
                    'health_problems': profile.health_problems or [],
                    'other_health_problems': profile.other_health_problems or 'None',
                    'bmi': profile.bmi
                }

                # Attach estimated goal timeline
                try:
                    calories_target, _ = calculate_calorie_target(profile)
                    goal_weeks, goal_months = estimate_goal_time(profile, calories_target)
                    profile_data['goal_timeline_weeks'] = goal_weeks
                    profile_data['goal_timeline_months'] = goal_months
                except Exception:
                    pass

                weight_loss_plan = AIPlan().generate_plan(profile_data)

            except Exception:
                logger.exception("Plan generation failed")
                weight_loss_plan = None

            # Keep the report the user already has when the AI cannot give a new one.
            if weight_loss_plan:
                profile.weight_loss_plan = weight_loss_plan
                profile.save(update_fields=["weight_loss_plan"])
            else:
                messages.warning(request, "Profile saved, but we could not generate your report right now. "
                                          "Please try again later.")
            return redirect("dashboard")
        else:
            return render(request, "mainapp/complete_profile.html", {
                "form": form,
                "errors": "Please correct the errors below."
            })
    else:
        form = ProfileForm(instance=profile)
    return render(request, "mainapp/complete_profile.html", {"form": form})


def tips_list_view(request):
    tips = Tip.objects.filter(is_published=True)
    return render(request, "mainapp/tips_list.html", {"tips": tips})


def doctor_view(request):
    doctors = Doctor.objects.filter(is_published=True)
    return render(request, "mainapp/doctor.html", {"doctors": doctors})


@login_required
def download_plan_view(request):
    profile = getattr(request.user, "profile", None)
    plan_content = sanitize_plan(profile.weight_loss_plan) if profile else ""

    if not plan_content:
        return redirect("dashboard")

    response = HttpResponse(plan_content, content_type='text/plain')
    response['Content-Disposition'] = 'attachment; filename="weight_loss_plan.html"'
    return response


@login_required
def logs_view(request):
    logs_qs = DailyLog.objects.filter(user=request.user).order_by('-date')
    paginator = Paginator(logs_qs, 10)
    page_number = request.GET.get('page')
    page_obj = paginator.get_page(page_number)

    #  month calendar highlighting the start tracking date
    profile = getattr(request.user, 'profile', None)
    start_date = getattr(profile, 'start_tracking_date', None) if profile else None
    base_date = start_date or dt_date.today()

    cal = calendar.Calendar(firstweekday=6)  # 6 = Sunday
    month_days = cal.monthdayscalendar(base_date.year, base_date.month)
    # collect days with logs for the displayed month/year
    logged_days_set = set(
        DailyLog.objects.filter(
            user=request.user,
            date__year=base_date.year,
            date__month=base_date.month,
        ).values_list('date__day', flat=True)
    )
    #  for start date and logged markers
    month_weeks = []
    today = dt_date.today()
    for week in month_days:
        week_cells = []
        for day in week:
            is_blank = day == 0
            is_today = (not is_blank and today.year == base_date.year and today.month == base_date.month and today.day == day)
            cell = {
                'num': day,
                'is_blank': is_blank,
                'is_start': bool(start_date and day == start_date.day and base_date.month == start_date.month and base_date.year == start_date.year),
                'is_logged': bool(day and (day in logged_days_set)),
                'is_today': is_today,
            }
            week_cells.append(cell)
        month_weeks.append(week_cells)

    month_name = calendar.month_name[base_date.month]

    return render(request, "mainapp/logs.html", {
        "page_obj": page_obj,
        "total_count": logs_qs.count(),
        "calendar_weeks": month_weeks,
        "calendar_month_name": month_name,
        "calendar_year": base_date.year,
    })
# Forgot password: Django's signed, single-use links, with rate limits
class ForgotPasswordView(PasswordResetView):
    form_class = SelfServicePasswordResetForm
    template_name = "mainapp/forgot_password.html"
    email_template_name = "mainapp/emails/password_reset.txt"
    subject_template_name = "mainapp/emails/password_reset_subject.txt"
    success_url = reverse_lazy("forgot_password")

    def form_valid(self, form):
        if not hit('forgot-ip', client_ip(self.request), 10, HOUR):
            messages.error(self.request, TOO_MANY)
            return self.render_to_response(self.get_context_data(form=form), status=429)

        # Same answer whether or not the account exists, so addresses cannot be probed.
        # A new link does not cancel earlier ones, so strangers cannot lock the owner out.
        if hit('forgot-email', form.cleaned_data["email"].lower(), 3, HOUR):
            # Only a real address costs time (finding the account, talking to the mail
            # server), so none of that happens while the visitor waits for the reply.
            send_link = super().form_valid
            run_in_background(lambda: send_link(form))

        messages.success(self.request, RESET_SENT)
        return redirect("forgot_password")

    def form_invalid(self, form):
        messages.error(self.request, "Enter a valid email address.")
        return super().form_invalid(form)


class ResetPasswordView(PasswordResetConfirmView):
    template_name = "mainapp/reset_password.html"
    success_url = reverse_lazy("login")

    def get_user(self, uidb64):
        # Also covers a link mailed before the account was given staff rights.
        user = super().get_user(uidb64)
        return user if user and can_reset_by_email(user) else None

    def form_valid(self, form):
        response = super().form_valid(form)
        # The owner proved they control the mailbox: that verifies it, and lifts any lockout.
        mark_verified(self.user)
        username = self.user.get_username()
        clear('login-account', username)
        clear('login', login_ident(self.request, username))
        messages.success(self.request, "Password changed successfully.")
        return response


# ---------------------------------------------------------------------------
# Food Photo Calorie Scanner
# ---------------------------------------------------------------------------
def _predict_food(image_file):
    """
    Run EfficientNet-B0 inference on an uploaded image.
    Returns (predicted_class_name, confidence_pct, all_classes_list).
    """
    import torch
    from torchvision import transforms
    from PIL import Image
    from mainapp.apps import food_model, food_class_names

    if food_model is None or food_class_names is None:
        raise RuntimeError("Food recognition model is not loaded.")

    # Preprocessing must match training pipeline
    preprocess = transforms.Compose([
        transforms.Resize((224, 224)),
        transforms.ToTensor(),
        transforms.Normalize(
            mean=[0.485, 0.456, 0.406],
            std=[0.229, 0.224, 0.225],
        ),
    ])

    img = Image.open(image_file).convert('RGB')
    tensor = preprocess(img).unsqueeze(0)  # (1, 3, 224, 224)

    with torch.no_grad():
        outputs = food_model(tensor)
        probs = torch.nn.functional.softmax(outputs, dim=1)[0]
        confidence, idx = torch.max(probs, dim=0)

    predicted_class = food_class_names[idx.item()]
    confidence_pct = round(confidence.item() * 100, 1)
    return predicted_class, confidence_pct, list(food_class_names)


def form_error_text(form):
    return ' '.join(message for errors in form.errors.values() for message in errors)


@login_required
def food_calorie_view(request):
    """AJAX endpoint: accept food photo + weight, return prediction & calories."""
    if request.method != 'POST':
        return JsonResponse({'error': 'POST required'}, status=405)
    # Running the model is CPU-heavy.
    if not hit('food-scan', request.user.pk, 20, 60):
        return JsonResponse({'error': TOO_MANY}, status=429)

    form = FoodPhotoForm(request.POST, request.FILES)
    if not form.is_valid():
        return JsonResponse({'error': form_error_text(form)}, status=400)

    weight_grams = form.cleaned_data['weight_grams']
    image_file = form.cleaned_data['image']

    try:
        predicted_class, confidence_pct, all_classes = _predict_food(image_file)
    except Exception:
        logger.exception("Food prediction failed")
        return JsonResponse({'error': 'Could not analyse this photo. Please try another one.'}, status=500)

    # Build calorie lookup for all classes (sent for low-confidence fallback)
    all_dishes = [
        {
            'name': name,
            'display_name': DISPLAY_NAMES.get(name, name),
            'cal_per_100g': FOOD_CALORIES.get(name, 0),
        }
        for name in all_classes
    ]

    if confidence_pct >= 60:
        cal_per_100g = FOOD_CALORIES.get(predicted_class, 0)
        estimated_calories = round((cal_per_100g / 100) * weight_grams)
        return JsonResponse({
            'low_confidence': False,
            'predicted_class': predicted_class,
            'predicted_display_name': DISPLAY_NAMES.get(predicted_class, predicted_class),
            'confidence': confidence_pct,
            'cal_per_100g': cal_per_100g,
            'weight_grams': weight_grams,
            'estimated_calories': estimated_calories,
            'all_dishes': all_dishes,
        })
    else:
        return JsonResponse({
            'low_confidence': True,
            'predicted_class': predicted_class,
            'predicted_display_name': DISPLAY_NAMES.get(predicted_class, predicted_class),
            'confidence': confidence_pct,
            'weight_grams': weight_grams,
            'all_dishes': all_dishes,
        })


@login_required
def food_calorie_save_view(request):
    """AJAX endpoint: save AI-estimated calories to today's DailyLog."""
    if request.method != 'POST':
        return JsonResponse({'error': 'POST required'}, status=405)
    if not hit('food-save', request.user.pk, 60, 60):
        return JsonResponse({'error': TOO_MANY}, status=429)

    try:
        data = json.loads(request.body)
    except (ValueError, RecursionError):
        data = None
    if not isinstance(data, dict):
        return JsonResponse({'error': 'Invalid data.'}, status=400)

    form = FoodLogForm(data)
    if not form.is_valid():
        return JsonResponse({'error': form_error_text(form)}, status=400)
    calories = form.cleaned_data['calories']
    target_date = form.cleaned_data['date'] or dt_date.today()

    # Create or update the DailyLog for this user + date
    log, _ = DailyLog.objects.get_or_create(user=request.user, date=target_date)
    # Added inside the database, so two quick saves cannot overwrite each other.
    DailyLog.objects.filter(pk=log.pk).update(calories=F('calories') + calories, is_ai_estimated=True)
    log.refresh_from_db()

    # Set start tracking date if first entry
    try:
        profile = request.user.profile
        if not profile.start_tracking_date:
            profile.start_tracking_date = target_date
            profile.save(update_fields=["start_tracking_date"])
    except Exception:
        pass

    return JsonResponse({
        'success': True,
        'date': str(target_date),
        'total_calories': log.calories,
        'message': f'Added {calories} kcal to {target_date} log'
    })


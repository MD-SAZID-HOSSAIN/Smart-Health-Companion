<h1 align="center">
  <img src="https://img.shields.io/badge/Smart%20Health-Companion-00b894?style=for-the-badge&logo=heart&logoColor=white" alt="Smart Health Companion" />
</h1>

<p align="center">
  <strong>A Django-powered personal health management web application with AI-driven fitness planning and ML-based Bangladeshi food calorie recognition.</strong>
</p>

<p align="center">
  <img src="https://img.shields.io/badge/Python-3.11%2B-3776AB?style=flat-square&logo=python&logoColor=white" />
  <img src="https://img.shields.io/badge/Django-5.2%20LTS-092E20?style=flat-square&logo=django&logoColor=white" />
  <img src="https://img.shields.io/badge/PyTorch-2.0%2B-EE4C2C?style=flat-square&logo=pytorch&logoColor=white" />
  <img src="https://img.shields.io/badge/OpenRouter-AI-6C63FF?style=flat-square&logo=openai&logoColor=white" />
  <img src="https://img.shields.io/badge/License-MIT-green?style=flat-square" />
</p>


---

## Table of Contents

- [Overview](#overview)
- [Key Features](#key-features)
- [Tech Stack](#tech-stack)
- [Project Structure](#project-structure)
- [How It Works](#how-it-works)
  - [User Onboarding & Profile](#user-onboarding--profile)
  - [AI-Powered Health Plan](#ai-powered-health-plan)
  - [Food Calorie Recognition (ML)](#food-calorie-recognition-ml)
  - [Daily Activity Logging](#daily-activity-logging)
  - [Health Tips & Doctors](#health-tips--doctors)
  - [Password Reset](#password-reset)
- [Data Models](#data-models)
- [Getting Started](#getting-started)
  - [Prerequisites](#prerequisites)
  - [Installation](#installation)
  - [Environment Configuration](#environment-configuration)
  - [Running the Application](#running-the-application)
- [URL Routes](#url-routes)
- [Screenshots](#screenshots)
- [Contributing](#contributing)

---

## Overview

**Smart Health Companion** is a full-stack web application built with Django that helps users actively manage their health journey. It combines traditional health tracking (calories, sleep, exercise) with cutting-edge AI — an LLM-powered personalized fitness planner and a custom-trained computer vision model capable of recognizing **16 Bangladeshi/South Asian food dishes** and estimating their calorie content from a photo.

Whether you're trying to lose weight, build muscle, or simply improve your lifestyle, Smart Health Companion gives you:
- A data-driven starting point from your health profile
- A fully personalized, AI-generated plan
- Tools to log and track your daily progress
- Visual feedback on how you're trending toward your goal

---

## Key Features

| Feature | Description |
|---|---|
| 🔐 **Authentication** | Secure registration, login, and logout with session management |
| 👤 **Health Profile** | Detailed user profile: age, height, weight, gender, fitness goals, activity level, food allergies, and health conditions |
| 📊 **BMI Calculation** | Automatic BMI computation from height and current weight |
| 🤖 **AI Health Plan** | Personalized weekly/monthly plan (meal & exercise) generated via an OpenRouter model (set `OPENAI_MODEL`; default Google Gemma 4 31B, free; if it fails, `OPENAI_SECOND_MODEL` (NVIDIA Nemotron 3.5 Lightning) writes the same full report; `OPENAI_BACKUP_MODEL` (LiquidAI LFM3) is a short last resort, only for users with no health conditions or allergies) |
| 📅 **Goal Timeline** | Estimated weeks/months to reach target weight using safe calorie deficit/surplus math |
| 🍽️ **Food Calorie Recognition** | Upload a food photo → ML model (EfficientNet-B0) identifies the dish and estimates calories based on entered weight |
| 📝 **Daily Logging** | Log daily calorie intake, sleep hours, and exercise minutes |
| 📈 **Progress Dashboard** | Interactive charts showing calorie, sleep, and exercise trends over time |
| 💡 **Health Tips** | Curated tip articles categorized by fitness, nutrition, exercise, recovery, and lifestyle |
| 🩺 **Doctor Directory** | Browse healthcare professionals with contact details |
| 📧 **Email Verification & Password Reset** | Health reports unlock after verifying your email; single-use reset links |
| 📄 **PDF Download** | Download your AI-generated health report as a PDF |

---

## Tech Stack

| Layer | Technology |
|---|---|
| **Backend Framework** | Django 5.2 LTS |
| **Database** | SQLite (default), easily swappable to PostgreSQL |
| **AI / LLM** | OpenRouter API (OpenAI-compatible) — `OPENAI_MODEL` |
| **Computer Vision** | PyTorch 2.0+, TorchVision, EfficientNet-B0 |
| **Image Processing** | Pillow |
| **Email** | Brevo API (django-anymail) |
| **Frontend** | Django Templates, HTML5, CSS3, JavaScript |
| **Admin** | Django Admin Panel |

---

## Project Structure

```
Smart-Health-Companion-with-food-calorie-/
└── Smart-Health-Companion/
    └── smart_health_companion/          # Django project root
        ├── manage.py
        ├── requirements.txt
        ├── .env.example                 # Copy to .env and fill in
        ├── db.sqlite3                   # SQLite database (local only, not in git)
        ├── smart_health_companion/      # Django settings & URLs
        │   ├── settings.py
        │   ├── urls.py
        │   └── wsgi.py
        └── mainapp/                     # Core application
            ├── models.py                # DB models: Profile, DailyLog, Tip, Doctor, VerifiedEmail
            ├── views.py                 # All view logic (~664 lines)
            ├── forms.py                 # Django forms
            ├── urls.py                  # URL routing
            ├── ai_service.py            # OpenRouter / LLM integration
            ├── food_calories.py         # Calorie lookup table (16 dishes)
            ├── apps.py                  # App config + ML model loader
            ├── ratelimit.py                 # Login lockout and request limits
            ├── admin.py                 # Django admin registration
            ├── ml_models/
            │   └── food_model.pt        # Trained EfficientNet-B0 checkpoint (~16 MB)
            └── templates/mainapp/
                ├── home.html
                ├── dashboard.html
                ├── complete_profile.html
                ├── logs.html
                ├── tips_list.html
                ├── doctor.html
                ├── login.html
                ├── register.html
                ├── forgot_password.html
                ├── reset_password.html
                ├── verify_email.html
                └── about.html
```

---

## How It Works

### User Onboarding & Profile

1. A new visitor **registers** (username, email, password) and can log in straight away. Generating a health report needs a verified email.
2. After logging in they are directed to **Complete Profile** where they fill in:
   - Personal stats: age, height, current weight, target weight, gender
   - Fitness goal: *Lose Weight / Maintain / Build Muscle / Both / Improve Fitness*
   - Activity level: sedentary → extra active
   - Preferred exercise location: gym, home, or outdoor
   - Food allergies and known health conditions
3. A `Profile` record is automatically created for every new user via a Django signal.
4. **BMI** is computed on the fly as a model property: `weight_kg / (height_m)²`

### AI-Powered Health Plan

The `AIPlan` class in [`ai_service.py`](Smart-Health-Companion/smart_health_companion/mainapp/ai_service.py) communicates with the **OpenRouter API** (OpenAI-compatible endpoint):

1. User profile data is formatted into a detailed prompt that includes personal stats, fitness goal, activity level, allergies, and health conditions.
2. If the user has recent daily log data, that is appended so the AI can adjust the plan to correct any deviations (e.g., under-eating or insufficient exercise).
3. An **estimated goal timeline** (weeks/months) is calculated using:
   - Safe calorie deficit of **500 kcal/day** for weight loss → ~0.45 kg/week
   - Safe calorie surplus of **300 kcal/day** for muscle gain
4. The LLM returns a full **HTML-formatted plan** with:
   - Personalised meal plan (breakfast, lunch, dinner, snacks)
   - Exercise schedule (3–4 days/week)
   - Hydration and sleep guidelines
   - Weekly milestones aligned to the estimated timeline
5. The plan can be **downloaded** from the dashboard.

### Food Calorie Recognition (ML)

The app ships with a custom-trained **EfficientNet-B0** model (`food_model.pt`, ~16 MB) that classifies **16 Bangladeshi and South Asian dishes**:

| Dish | Dish | Dish | Dish |
|---|---|---|---|
| Khichuri | Biryani | Haleem | Kabab |
| Chickpeas (Cholar Dal) | Egg Omelette | Roshgolla | Nehari |
| Morog Polao | Roshmalai | Hilsha Fish | Yogurt (Doi) |
| Beguni | Kala Bhuna | Porota | Bakorkhani |

**Flow:**
1. The model is loaded **once at startup** via `MainappConfig.ready()` and stored in module-level globals to avoid repeated disk I/O.
2. The user visits `/food-calorie/`, uploads a photo, and enters the food weight in grams.
3. The image is pre-processed (resize to 224×224, ImageNet normalization) and fed through the model.
4. If **confidence ≥ 60%** → the predicted dish name and estimated calories (`cal_per_100g / 100 × weight_g`) are returned immediately.
5. If **confidence < 60%** → a manual selection fallback is offered, listing all 16 dish options with their calorie values.
6. The user can save the estimated calories directly to today's **Daily Log**.

### Daily Activity Logging

- Users log **calories consumed**, **sleep hours**, and **exercise minutes** for any date.
- Each `(user, date)` pair is unique — re-submitting updates the existing record.
- The **Dashboard** displays:
  - Today's vs. recommended calorie target (Mifflin-St Jeor BMR × activity factor, ± goal adjustment)
  - Recommended sleep hours based on age bracket
  - Progress charts showing the last N days of activity
  - Calorie, sleep, and exercise history in a calendar-style log view

### Health Tips & Doctors

- **Tips** are content articles managed via the Django Admin panel.
  - Categories: Fitness, Exercise, Nutrition, Recovery, Lifestyle
  - Paginated list view with images
- **Doctors** are likewise admin-managed entries containing name, specialty, contact info, bio, and photo.

### Email Verification

1. After signing up, the user logs in and presses **Verify email** on the dashboard.
2. An 8-digit code is emailed. It expires after 10 minutes, allows 5 tries and works once; only the newest code counts.
3. The user types it on `/verify-email/`. Until then no health report is generated.
4. The same page adds or changes the address (password required). Only one account can hold an address as verified.

### Password Reset

1. The user enters their email at `/forgot-password/`. The reply reads the same, and takes the same time, whether or not an account exists.
2. A signed reset link is emailed. It works once and expires after 1 hour.
3. Asking again does not cancel earlier links, so a stranger cannot block the owner.
4. Admin and staff accounts cannot be reset by email. Use `python manage.py changepassword <username>`.

### Login Protection

- 5 wrong passwords from one address lock that account for that address for 15 minutes.
- 30 wrong passwords for one account from anywhere lock it for up to an hour, except from addresses
  that signed in to it in the last 30 days. Resetting the password lifts the lock.

---

## Data Models

```
Profile          — One-to-one with Django User; stores all health & goal data
DailyLog         — Per-user per-date record of calories, sleep, and exercise
Tip              — Health tip article with category, slug, image, and publish flag
Doctor           — Healthcare professional directory entry
VerifiedEmail    — The email address an account has proved it controls
EmailCode        — The live verification code of an account (hashed)
```

---

## Getting Started

### Prerequisites

- Python **3.11+**
- pip
- Git
- A [Brevo](https://www.brevo.com/) account with an API key and a verified sender (for verification and reset emails)
- An [OpenRouter](https://openrouter.ai/) API key (free tier available)

### Installation

```bash
# 1. Clone the repository
git clone https://github.com/MD-SAZID-HOSSAIN/Smart-Health-Companion-with-food-calorie-.git
cd Smart-Health-Companion-with-food-calorie-/Smart-Health-Companion/smart_health_companion

# 2. Create and activate a virtual environment
python -m venv venv

# On Windows:
venv\Scripts\activate
# On macOS/Linux:
source venv/bin/activate

# 3. Install dependencies
pip install -r requirements.txt
```

### Environment Configuration

Secrets are read from environment variables, or from a `.env` file next to `manage.py`.
Copy the example and fill it in:

```bash
cp .env.example .env
python -c "import secrets; print(secrets.token_urlsafe(50))"   # value for DJANGO_SECRET_KEY
```

`.env` is ignored by git. Never put keys or passwords in the code.

> **Tip:** Put the Brevo key in `BREVO_API_KEY` and your verified sender in `EMAIL_FROM`. Turn on two-factor
> login for the Brevo account: it can read the reset links it sends.
> For local development set `DJANGO_DEBUG=True`. With no mail settings, verification and reset links
> are then printed in the terminal.

### Running the Application

```bash
python manage.py migrate                  # create the database
python manage.py createsuperuser          # optional: admin account
python manage.py runserver
python manage.py test mainapp             # security tests
```

Open **http://127.0.0.1:8000/**. The Django admin is at the address set in `DJANGO_ADMIN_URL`.

### Roles

| Role | Can do |
|---|---|
| Visitor | Public pages |
| User | Their own profile, logs, plan and food scans |
| Content editor (staff account in the *Content editors* group) | Manage tips and doctors in the admin |
| Superuser | Everything |

### Deploying

- Keep `DJANGO_DEBUG=False`, and set `DJANGO_SECRET_KEY`, `DJANGO_ALLOWED_HOSTS` (real host names) and `DJANGO_ADMIN_URL`.
- Set `DJANGO_TRUSTED_PROXY_COUNT`: usually `1` on hosting platforms, `0` without a proxy.
- Set `BREVO_API_KEY` and `EMAIL_FROM` (required). Authenticate your own domain in Brevo so mail is not marked as spam.
- Django does not serve static or uploaded files with debug off. Run `python manage.py collectstatic`
  and serve `staticfiles/` and `media/` from the web server (or add WhiteNoise for static files).
- Limit request bodies to about 12 MB at the web server.
- Start with a fresh database; do not upload a development `db.sqlite3`.
- Run `python manage.py check --deploy` on the server.

---

## URL Routes

| URL | View | Description |
|---|---|---|
| `/` | `home_view` | Public landing page |
| `/about/` | `about_view` | About the project & team |
| `/register/` | `register_view` | New user registration |
| `/login/` | `login_view` | User login |
| `/logout/` | `logout_view` | Session logout |
| `/dashboard/` | `dashboard_redirect_self` | Redirects to `/dashboard/<username>/` |
| `/dashboard/<username>/` | `dashboard_view` | Personal health dashboard |
| `/complete-profile/` | `complete_profile_view` | Health profile setup |
| `/tips/` | `tips_list_view` | Browse health tips |
| `/doctors/` | `doctor_view` | Browse doctor directory |
| `/logs/` | `logs_view` | Daily activity log history |
| `/download-plan/` | `download_plan_view` | Download AI health plan |
| `/food-calorie/` | `food_calorie_view` | Upload food photo for calorie estimate (AJAX) |
| `/food-calorie/save/` | `food_calorie_save_view` | Save AI-estimated calories to log (AJAX) |
| `/forgot-password/` | `ForgotPasswordView` | Request a reset link |
| `/reset-password/<uid>/<token>/` | `ResetPasswordView` | Set a new password |
| `/verify-email/` | `verify_email_view` | Send and enter the verification code; change the address |

---

## Screenshots

> *(Add screenshots here by placing images in the repo and linking them below)*

```
docs/screenshots/
├── home.png
├── dashboard.png
├── food-calorie.png
└── ai-plan.png
```

---

## Contributing

Contributions are welcome! Please follow these steps:

1. **Fork** this repository
2. Create a feature branch: `git checkout -b feature/your-feature-name`
3. Commit your changes: `git commit -m "feat: add your feature"`
4. Push to your fork: `git push origin feature/your-feature-name`
5. Open a **Pull Request**

Please make sure your code follows PEP 8 style guidelines and that existing functionality is not broken.

---
### Food-classifier model link - https://github.com/MD-SAZID-HOSSAIN/Food-classifier



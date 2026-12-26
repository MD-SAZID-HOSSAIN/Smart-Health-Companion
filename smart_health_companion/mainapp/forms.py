from datetime import date, timedelta

from django import forms
from django.contrib.auth.models import User
from django.contrib.auth.forms import PasswordResetForm, UserCreationForm
from django.utils import timezone
from PIL import Image
from .accounts import verified_owner_id
from .models import Profile, DailyLog

MAX_IMAGE_BYTES = 10 * 1024 * 1024
MAX_IMAGE_PIXELS = 50_000_000
# Only these decoders ever parse an upload. (JPEG also covers the MPO files many phones produce.)
IMAGE_DECODERS = ('JPEG', 'PNG', 'WEBP')
MAX_DAILY_CALORIES = 20_000


def check_log_date(value):
    # One day of slack: visitors east of UTC are already in "tomorrow".
    if value and not date(2000, 1, 1) <= value <= timezone.now().date() + timedelta(days=1):
        raise forms.ValidationError('Enter a date between 2000 and today.')


def can_reset_by_email(user):
    """Admin and staff accounts open everyone's data, so a mailbox alone must not be enough."""
    return not (user.is_staff or user.is_superuser)


class SelfServicePasswordResetForm(PasswordResetForm):
    MAX_ACCOUNTS = 5  # one request never sends more mails than this

    def get_users(self, email):
        users = [user for user in super().get_users(email) if can_reset_by_email(user)]
        owner = verified_owner_id(email)
        if owner:
            # A verified account holds the address: copycat sign-ups are ignored.
            users = [user for user in users if user.pk == owner]
        # Oldest first, so later copycats cannot push the real account out.
        return sorted(users, key=lambda user: (user.date_joined, user.pk))[:self.MAX_ACCOUNTS]


class EmailChangeForm(forms.Form):
    """Changing the address needs the password: whoever holds the address can reset the account."""
    email = forms.EmailField(max_length=254)
    password = forms.CharField(strip=False)

    def __init__(self, *args, user, **kwargs):
        super().__init__(*args, **kwargs)
        self.user = user

    def clean_password(self):
        password = self.cleaned_data['password']
        if not self.user.check_password(password):
            raise forms.ValidationError('That password is not right.')
        return password


class RegisterForm(UserCreationForm):
    email = forms.EmailField(required=True, max_length=254)
    first_name = forms.CharField(max_length=30, required=True)
    last_name = forms.CharField(max_length=30, required=True)

    class Meta:
        model = User
        fields = ['username', 'first_name', 'last_name', 'email', 'password1', 'password2']

    def save(self, commit=True):
        user = super().save(commit=False)
        user.email = self.cleaned_data['email']
        user.first_name = self.cleaned_data['first_name']
        user.last_name = self.cleaned_data['last_name']
        if commit:
            user.save()
        return user


class ProfileForm(forms.ModelForm):
    """Short lists are shown as buttons and cards, so they use radio widgets."""
    GENDER_CHOICES = [
        ('M', 'Male'),
        ('F', 'Female'),
        ('O', 'Other'),
    ]

    GOAL_CHOICES = [
        ('lose_weight', 'Lose weight'),
        ('maintain_weight', 'Maintain weight'),
        ('build_muscle', 'Gain muscle'),
        ('both', 'Gain muscle & lose fat'),
        ('improve_fitness', 'Improve fitness'),
    ]

    # The blank choice is a real answer for the optional questions.
    EXERCISE_PLACE_CHOICES = [
        ('gym', 'Gym'),
        ('home', 'Home'),
        ('outdoor', 'Outdoor'),
        ('', 'No preference'),
    ]

    ACTIVITY_LEVEL_CHOICES = [
        ('sedentary', 'Sedentary – little or no exercise'),
        ('lightly_active', 'Lightly active – light exercise 1–3 days a week'),
        ('moderately_active', 'Moderately active – moderate exercise 3–5 days a week'),
        ('very_active', 'Very active – hard exercise 6–7 days a week'),
        ('extra_active', 'Extra active – intense training or a physical job'),
        ('', 'Not sure'),
    ]

    HEALTH_PROBLEM_CHOICES = [
        ('diabetes', 'Diabetes'),
        ('blood_pressure', 'Blood pressure'),
        ('kidney', 'Kidney disease'),
        ('thyroid', 'Thyroid problems'),
        ('asthma', 'Asthma'),
        ('other', 'Other'),
    ]

    age = forms.IntegerField(
        required=True, min_value=16, max_value=80,
        widget=forms.NumberInput(attrs={'inputmode': 'numeric', 'placeholder': '25'}),
    )
    height = forms.FloatField(
        required=True, min_value=50.0, max_value=300.0,
        widget=forms.NumberInput(attrs={'inputmode': 'decimal', 'placeholder': '170'}),
    )
    current_weight = forms.FloatField(
        label='Current weight', required=True, min_value=20.0, max_value=500.0,
        widget=forms.NumberInput(attrs={'inputmode': 'decimal', 'placeholder': '70'}),
    )
    target_weight = forms.FloatField(
        label='Target weight', required=False, min_value=20.0, max_value=500.0,
        widget=forms.NumberInput(attrs={'inputmode': 'decimal', 'placeholder': '65'}),
    )
    gender = forms.ChoiceField(choices=GENDER_CHOICES, required=True, widget=forms.RadioSelect)
    food_allergies = forms.CharField(
        label='Food allergies or foods you avoid', required=False, max_length=500,
        widget=forms.Textarea(attrs={'rows': 2, 'placeholder': 'For example: peanuts, shellfish'}),
    )
    goal = forms.ChoiceField(choices=GOAL_CHOICES, required=True, widget=forms.RadioSelect)
    exercise_place = forms.ChoiceField(
        label='Where do you like to exercise?', choices=EXERCISE_PLACE_CHOICES, required=False,
        widget=forms.RadioSelect,
    )
    activity_level = forms.ChoiceField(
        label='How active are you now?', choices=ACTIVITY_LEVEL_CHOICES, required=False,
        widget=forms.RadioSelect,
    )
    health_problems = forms.MultipleChoiceField(
        label='Health conditions', choices=HEALTH_PROBLEM_CHOICES, required=False,
        widget=forms.CheckboxSelectMultiple(),
    )
    other_health_problems = forms.CharField(
        label='Anything else we should know?', required=False, max_length=500,
        widget=forms.Textarea(attrs={'rows': 2, 'placeholder': 'For example: knee injury, pregnancy'}),
    )

    class Meta:
        model = Profile
        fields = ['age', 'height', 'current_weight', 'target_weight', 'gender', 'food_allergies', 'goal', 'exercise_place', 'activity_level', 'health_problems',
                  'other_health_problems']

    def clean_health_problems(self):
        values = self.cleaned_data.get('health_problems') or []
        return list(values)


class DailyLogForm(forms.ModelForm):
    date = forms.DateField(widget=forms.DateInput(attrs={'type': 'date'}), validators=[check_log_date])
    calories = forms.IntegerField(min_value=0, max_value=MAX_DAILY_CALORIES)
    sleep_hours = forms.DecimalField(min_value=0, max_value=24, max_digits=4, decimal_places=1)
    exercise_minutes = forms.IntegerField(min_value=0, max_value=24 * 60)

    class Meta:
        model = DailyLog
        fields = ['date', 'calories', 'sleep_hours', 'exercise_minutes']


class PhotoField(forms.ImageField):
    """An ImageField that vets size and format before Django hands the file to Pillow."""

    def to_python(self, data):
        if data:
            if data.size > MAX_IMAGE_BYTES:
                raise forms.ValidationError('The photo must be 10 MB or smaller.')
            try:
                # Reads the header only.
                width, height = Image.open(data, formats=IMAGE_DECODERS).size
            except Exception:
                raise forms.ValidationError('Use a JPEG, PNG or WebP photo.')
            if width * height > MAX_IMAGE_PIXELS:
                raise forms.ValidationError('The photo has too many pixels.')
            data.seek(0)
        return super().to_python(data)


class FoodPhotoForm(forms.Form):
    """Form for the food photo calorie scanner."""
    image = PhotoField(
        required=True,
        help_text="Upload a photo of your food"
    )
    weight_grams = forms.FloatField(
        required=True,
        min_value=1,
        max_value=10_000,
        help_text="Enter the weight of the food in grams"
    )


class FoodLogForm(forms.Form):
    """JSON body of the "save to log" request."""
    calories = forms.IntegerField(min_value=1, max_value=MAX_DAILY_CALORIES)
    date = forms.DateField(required=False, validators=[check_log_date])

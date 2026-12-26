from django.urls import path
from . import views

urlpatterns = [
    path("", views.home_view, name="home"),
    path("about/", views.about_view, name="about"),
    path("register/", views.register_view, name="register"),
    path("login/", views.login_view, name="login"),
    path("logout/", views.logout_view, name="logout"),
    path("dashboard/", views.dashboard_redirect_self, name="dashboard"),
    path("dashboard/<str:username>/", views.dashboard_view, name="dashboard_username"),
    path("complete-profile/", views.complete_profile_view, name="complete_profile"),
    path("tips/", views.tips_list_view, name="tips_list"),
    path("doctors/", views.doctor_view, name="doctor"),
    path("download-plan/", views.download_plan_view, name="download_plan"),
    path("logs/", views.logs_view, name="logs"),
    path('forgot-password/', views.ForgotPasswordView.as_view(), name='forgot_password'),
    path('reset-password/<uidb64>/<token>/', views.ResetPasswordView.as_view(), name='password_reset_confirm'),
    path('verify-email/', views.verify_email_view, name='verify_email'),
    path('verify-email/<uidb64>/<token>/', views.confirm_email_view, name='confirm_email'),
    path('food-calorie/', views.food_calorie_view, name='food_calorie'),
    path('food-calorie/save/', views.food_calorie_save_view, name='food_calorie_save'),
    
]


from django.urls import path
from . import views
from reporting.intelligence_views import AnalysisView

urlpatterns = [
    path('auth/register', views.RegisterView.as_view(), name='register'),
    path('auth/register/verify', views.RegistrationConfirmView.as_view(), name='registration-verify'),
    path('auth/login', views.LoginView.as_view(), name='login'),
    path('auth/refresh', views.RefreshView.as_view(), name='refresh'),
    path('auth/logout', views.LogoutView.as_view(), name='logout'),
    path('auth/verification/request', views.VerificationRequestView.as_view()),
    path('auth/verification/confirm', views.VerificationConfirmView.as_view()),
    path('auth/password/forgot', views.ForgotPasswordView.as_view()),
    path('auth/password/reset', views.ResetPasswordView.as_view()),
    path('me', views.MeView.as_view()),
    path('me/preferences', views.PreferencesView.as_view()),
    path('me/qualifications', views.QualificationListView.as_view()),
    path('me/qualifications/<uuid:pk>', views.QualificationDetailView.as_view()),
    path('me/profile-completeness', views.ProfileCompletenessView.as_view()),
    path('me/profile-analysis', AnalysisView.as_view(kind='profile')),
    path('me/onboarding/complete', views.OnboardingView.as_view()),
    path('admin/students', views.StudentListView.as_view()),
    path('admin/students/<uuid:pk>', views.StudentDetailView.as_view()),
    path('admin/students/<uuid:pk>/status', views.StudentStatusView.as_view()),
]

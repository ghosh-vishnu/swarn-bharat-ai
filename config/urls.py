from django.contrib import admin
from django.urls import include, path
from drf_spectacular.views import SpectacularAPIView, SpectacularSwaggerView

urlpatterns = [
    path('api/v1/', include('operations.urls')),
    path('api/v1/', include('subscriptions.billing_urls')),
    path('api/v1/', include('challenges.urls')),
    path('api/v1/', include('universities.intelligence_urls')),
    path('api/v1/', include('universities.urls')),
    path('api/v1/', include('portfolio.urls')),
    path('api/v1/', include('skills.urls')),
    path('api/v1/', include('careers.urls')),
    path('api/v1/', include('communication.urls')),
    path("admin/", admin.site.urls),
    path("api/v1/", include("accounts.urls")),
    path("api/v1/", include("knowledge.urls")),
    path("api/v1/", include("ai_providers.urls")),
    path("api/v1/", include("prompts.urls")),
    path("api/v1/", include("ai_tutor.urls")),
    path("api/v1/", include("usage.urls")),
    path("api/v1/", include("documents.urls")),
    path("api/v1/", include("assessments.urls")),
    path("api/v1/", include("subscriptions.urls")),
    path("api/v1/", include("workspace.urls")),
    path("api/v1/", include("student_tools.urls")),
    path('api/v1/', include('coursework.urls')),
    path('api/v1/', include('coding.urls')),
    path("api/v1/", include("reporting.urls")),
    path("api/v1/schema", SpectacularAPIView.as_view(), name="schema"),
    path("api/v1/docs", SpectacularSwaggerView.as_view(url_name="schema")),
]

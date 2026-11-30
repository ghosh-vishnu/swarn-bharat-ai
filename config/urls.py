from django.contrib import admin
from django.urls import include, path
from drf_spectacular.views import SpectacularAPIView, SpectacularSwaggerView

urlpatterns = [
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
    path("api/v1/", include("reporting.urls")),
    path("api/v1/schema", SpectacularAPIView.as_view(), name="schema"),
    path("api/v1/docs", SpectacularSwaggerView.as_view(url_name="schema")),
]

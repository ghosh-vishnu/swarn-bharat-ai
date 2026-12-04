from rest_framework.routers import SimpleRouter

from .views import (
    CategoryViewSet,
    IndustryViewSet,
    InterestViewSet,
    MappingViewSet,
    RoleViewSet,
    SkillViewSet,
    TrendViewSet,
)

router = SimpleRouter(trailing_slash=False)
for prefix, view, name in [
    ("career-categories", CategoryViewSet, "career-category"),
    ("career-roles", RoleViewSet, "career-role"),
    ("industries", IndustryViewSet, "industry"),
    ("industry-skills", SkillViewSet, "industry-skill"),
    ("role-skill-mappings", MappingViewSet, "role-skill-mapping"),
    ("industry/trends", TrendViewSet, "industry-trend"),
    ("career-interests", InterestViewSet, "career-interest"),
]:
    router.register(prefix, view, basename=name)
urlpatterns = router.urls

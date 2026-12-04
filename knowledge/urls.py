from django.urls import path
from rest_framework.routers import SimpleRouter

from . import views
from .catalog import ContentQualityView, KnowledgeGraphView
from .search import SearchView

router = SimpleRouter(trailing_slash=False)
router.register("topics", views.TopicViewSet, basename="topic")
router.register("contents", views.PublishedContentViewSet, basename="content")
router.register("admin/subjects", views.SubjectAdminViewSet, basename="admin-subject")
router.register("admin/topics", views.TopicAdminViewSet, basename="admin-topic")
router.register('admin/topic-relations', views.TopicRelationViewSet, basename='admin-topic-relation')
router.register("admin/contents", views.ContentAdminViewSet, basename="admin-content")
router.register(
    "admin/content-versions",
    views.ContentVersionViewSet,
    basename="admin-content-version",
)
urlpatterns = [path("subjects", views.SubjectListView.as_view()),
               path('search', SearchView.as_view()),
               path('knowledge-graph', KnowledgeGraphView.as_view()),
               path('admin/content-quality', ContentQualityView.as_view())] + router.urls

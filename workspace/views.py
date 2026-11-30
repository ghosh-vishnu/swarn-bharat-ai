from django.db import transaction
from rest_framework import viewsets

from reporting.services import audit

from .models import StudyItem
from .serializers import StudyItemSerializer


class StudyItemViewSet(viewsets.ModelViewSet):
    serializer_class = StudyItemSerializer
    queryset = StudyItem.objects.all()

    def get_queryset(self):
        qs = StudyItem.objects.filter(owner=self.request.user).select_related(
            "answer__conversation", "conversation", "document", "topic", "question"
        )
        if self.request.query_params.get("kind"):
            qs = qs.filter(kind=self.request.query_params["kind"])
        return qs

    @transaction.atomic
    def perform_create(self, serializer):
        item = serializer.save(owner=self.request.user)
        audit(self.request.user, "workspace.create", item)

    @transaction.atomic
    def perform_update(self, serializer):
        item = serializer.save()
        audit(self.request.user, "workspace.update", item)

    @transaction.atomic
    def perform_destroy(self, instance):
        audit(self.request.user, "workspace.delete", instance)
        instance.delete()

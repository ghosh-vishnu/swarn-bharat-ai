from drf_spectacular.utils import extend_schema
from rest_framework import mixins, serializers, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response

from .permissions import IsContentReviewer
from .review import edit_revision, new_revision, transition


class ReviewNoteSerializer(serializers.Serializer):
    note = serializers.CharField(
        max_length=3000, required=False, allow_blank=True, default=""
    )


class RevisionViewSet(
    mixins.ListModelMixin,
    mixins.RetrieveModelMixin,
    mixins.CreateModelMixin,
    mixins.UpdateModelMixin,
    viewsets.GenericViewSet,
):
    permission_classes = [IsContentReviewer]
    http_method_names = ["get", "post", "patch", "head", "options"]
    parent_field = ""

    def perform_create(self, serializer):
        data = serializer.validated_data.copy()
        parent = data.pop(self.parent_field)
        serializer.instance = new_revision(
            parent, self.queryset.model, self.parent_field, self.request.user, data
        )

    def perform_update(self, serializer):
        data = serializer.validated_data.copy()
        parent = data.pop(self.parent_field, None)
        if parent and parent.pk != getattr(
            serializer.instance, self.parent_field + "_id"
        ):
            raise serializers.ValidationError(
                "A version cannot be moved to a different parent."
            )
        serializer.instance = edit_revision(
            serializer.instance, self.request.user, data
        )

    def review_operation(self, request, operation):
        serializer = ReviewNoteSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        instance = transition(
            self.get_object(),
            self.parent_field,
            request.user,
            operation,
            serializer.validated_data["note"],
        )
        return Response(self.get_serializer(instance).data)

    @extend_schema(request=ReviewNoteSerializer)
    @action(detail=True, methods=["post"])
    def submit(self, request, pk=None):
        return self.review_operation(request, "submit")

    @extend_schema(request=ReviewNoteSerializer)
    @action(detail=True, methods=["post"])
    def publish(self, request, pk=None):
        return self.review_operation(request, "publish")

    @extend_schema(request=ReviewNoteSerializer)
    @action(detail=True, methods=["post"])
    def reject(self, request, pk=None):
        return self.review_operation(request, "reject")

    @extend_schema(request=ReviewNoteSerializer)
    @action(detail=True, methods=["post"])
    def rollback(self, request, pk=None):
        return self.review_operation(request, "rollback")


def uuid_filter(queryset, params, field_map):
    for name, lookup in field_map.items():
        if name in params:
            value = serializers.UUIDField().run_validation(params[name])
            queryset = queryset.filter(**{lookup: value})
    return queryset

from rest_framework import serializers

from knowledge.models import visible_topic_ids

from .models import StudyItem


class StudyItemSerializer(serializers.ModelSerializer):
    class Meta:
        model = StudyItem
        exclude = ["owner"]
        read_only_fields = ["created_at", "updated_at"]

    def validate(self, attrs):
        user = self.context["request"].user
        kind = attrs.get("kind", getattr(self.instance, "kind", None))
        targets = {
            field: attrs.get(field, getattr(self.instance, field, None))
            for field in ["topic", "question", "answer", "conversation", "document"]
        }
        chosen = [key for key, value in targets.items() if value is not None]
        if kind in {"note", "revision"}:
            if (
                chosen
                or not attrs.get("body", getattr(self.instance, "body", "")).strip()
            ):
                raise serializers.ValidationError(
                    "Notes/revision items require text and no resource reference."
                )
        elif chosen != [kind]:
            raise serializers.ValidationError(
                "Select exactly the reference matching the saved-item kind."
            )
        for field, obj in targets.items():
            if obj is None:
                continue
            if field == "topic" and obj.pk not in visible_topic_ids():
                raise serializers.ValidationError("Topic unavailable.")
            if field == "question" and obj.status != "published":
                raise serializers.ValidationError("Question unavailable.")
            if field == "answer" and (
                obj.conversation.owner_id != user.pk
                or obj.role != "assistant"
                or obj.status != "completed"
            ):
                raise serializers.ValidationError("Answer unavailable.")
            if field in {"conversation", "document"} and obj.owner_id != user.pk:
                raise serializers.ValidationError("Resource unavailable.")
            if field == "document" and obj.state == "deleting":
                raise serializers.ValidationError("Document unavailable.")
        if len(attrs.get("body", "")) > 50000:
            raise serializers.ValidationError("Note is too long.")
        return attrs

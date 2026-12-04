from django.db import transaction
from django.db.models import Count, Q, Sum
from django.db.models.functions import Coalesce
from django.contrib.auth import get_user_model
from rest_framework.generics import get_object_or_404
from drf_spectacular.utils import extend_schema
from django.utils import timezone
from rest_framework import serializers, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response

from reporting.services import audit

from .models import (
    AcademicEvent,
    Flashcard,
    FlashcardDeck,
    FlashcardReview,
    StudyPlan,
    StudyTask,
)
from .serializers import (
    AcademicEventSerializer,
    FlashcardDeckSerializer,
    FlashcardReviewSerializer,
    FlashcardSerializer,
    ReviewOutcomeSerializer,
    StudyPlanSerializer,
    StudyTaskSerializer,
    StudyTaskFilterSerializer,
)


def lock_planner_owner(user):
    get_user_model().objects.select_for_update().get(pk=user.pk)


def check_planner_version(serializer, current):
    from ai_tutor.services import Conflict
    expected = serializer.validated_data.get('expected_updated_at', serializer.instance.updated_at)
    if expected != current.updated_at:
        raise Conflict('This record changed. Reload the latest version before editing.')


class StudyPlanViewSet(viewsets.ModelViewSet):
    queryset = StudyPlan.objects.none()
    serializer_class = StudyPlanSerializer
    http_method_names = ["get", "post", "patch", "delete", "head", "options"]

    def get_queryset(self):
        queryset = (
            StudyPlan.objects.filter(owner=self.request.user)
            .select_related("subject")
            .annotate(tasks_count=Count('tasks'), completed_tasks=Count('tasks', filter=Q(tasks__status='completed')),
                      skipped_tasks=Count('tasks', filter=Q(tasks__status='skipped')),
                      overdue_tasks=Count('tasks', filter=Q(tasks__status='planned', tasks__scheduled_on__lt=timezone.localdate())),
                      total_minutes=Coalesce(Sum('tasks__estimated_minutes'), 0))
        )
        if self.action == 'list' and self.request.query_params.get('status'):
            status = serializers.ChoiceField(
                choices=StudyPlan.Status.choices
            ).run_validation(self.request.query_params["status"])
            queryset = queryset.filter(status=status)
        return queryset

    @transaction.atomic
    def perform_create(self, serializer):
        lock_planner_owner(self.request.user)
        serializer.validated_data.pop('expected_updated_at', None)
        plan = serializer.save(owner=self.request.user)
        audit(self.request.user, "study_plan.create", plan)
        serializer.instance = self.get_queryset().get(pk=plan.pk)

    @transaction.atomic
    def perform_update(self, serializer):
        lock_planner_owner(self.request.user)
        plan = get_object_or_404(StudyPlan.objects.select_for_update(), owner=self.request.user, pk=serializer.instance.pk)
        check_planner_version(serializer, plan)
        current = self.get_serializer(plan, data=self.request.data, partial=serializer.partial)
        current.is_valid(raise_exception=True)
        current.validated_data.pop('expected_updated_at', None)
        plan = current.save()
        audit(self.request.user, "study_plan.update", plan)
        serializer.instance = self.get_queryset().get(pk=plan.pk)

    @transaction.atomic
    def perform_destroy(self, instance):
        lock_planner_owner(self.request.user)
        instance = get_object_or_404(StudyPlan.objects.select_for_update(), owner=self.request.user, pk=instance.pk)
        audit(self.request.user, "study_plan.delete", instance)
        instance.delete()


@extend_schema(parameters=[StudyTaskFilterSerializer])
class StudyTaskViewSet(viewsets.ModelViewSet):
    queryset = StudyTask.objects.none()
    serializer_class = StudyTaskSerializer
    http_method_names = ["get", "post", "patch", "delete", "head", "options"]

    def get_queryset(self):
        queryset = StudyTask.objects.filter(
            plan__owner=self.request.user
        ).select_related("plan", "topic", "topic__subject")
        if self.action == 'list':
            filters = StudyTaskFilterSerializer(data={key: value for key, value in self.request.query_params.items() if value})
            filters.is_valid(raise_exception=True)
            for key, field in [('plan', 'plan_id'), ('scheduled_on', 'scheduled_on'), ('status', 'status'),
                               ('date_from', 'scheduled_on__gte'), ('date_to', 'scheduled_on__lte')]:
                if key in filters.validated_data:
                    queryset = queryset.filter(**{field: filters.validated_data[key]})
        return queryset

    @transaction.atomic
    def perform_create(self, serializer):
        lock_planner_owner(self.request.user)
        current = self.get_serializer(data=self.request.data)
        current.is_valid(raise_exception=True)
        current.validated_data.pop('expected_updated_at', None)
        task = current.save()
        serializer.instance = task
        audit(self.request.user, "study_task.create", task)

    @transaction.atomic
    def perform_update(self, serializer):
        lock_planner_owner(self.request.user)
        task = get_object_or_404(StudyTask.objects.select_for_update(), plan__owner=self.request.user, pk=serializer.instance.pk)
        check_planner_version(serializer, task)
        current = self.get_serializer(task, data=self.request.data, partial=serializer.partial)
        current.is_valid(raise_exception=True)
        current.validated_data.pop('expected_updated_at', None)
        task = current.save()
        serializer.instance = task
        audit(self.request.user, "study_task.update", task)

    @transaction.atomic
    def perform_destroy(self, instance):
        lock_planner_owner(self.request.user)
        instance = get_object_or_404(StudyTask.objects.select_for_update(), plan__owner=self.request.user, pk=instance.pk)
        if instance.plan.status != 'active':
            raise ValidationError('Reopen the study plan before deleting tasks.')
        audit(self.request.user, "study_task.delete", instance)
        instance.delete()


class FlashcardDeckViewSet(viewsets.ModelViewSet):
    queryset = FlashcardDeck.objects.none()
    serializer_class = FlashcardDeckSerializer
    http_method_names = ["get", "post", "patch", "delete", "head", "options"]

    def get_queryset(self):
        queryset = (
            FlashcardDeck.objects.filter(owner=self.request.user)
            .select_related("subject", "topic")
            .annotate(cards_count=Count("cards"))
        )
        if "subject" in self.request.query_params:
            subject_id = serializers.UUIDField().run_validation(
                self.request.query_params["subject"]
            )
            queryset = queryset.filter(subject_id=subject_id)
        return queryset

    @transaction.atomic
    def perform_create(self, serializer):
        deck = serializer.save(owner=self.request.user)
        audit(self.request.user, "flashcard_deck.create", deck)

    @transaction.atomic
    def perform_update(self, serializer):
        deck = serializer.save()
        audit(self.request.user, "flashcard_deck.update", deck)

    @transaction.atomic
    def perform_destroy(self, instance):
        audit(self.request.user, "flashcard_deck.delete", instance)
        instance.delete()


class FlashcardViewSet(viewsets.ModelViewSet):
    queryset = Flashcard.objects.none()
    serializer_class = FlashcardSerializer
    http_method_names = ["get", "post", "patch", "delete", "head", "options"]

    def get_queryset(self):
        queryset = Flashcard.objects.filter(
            deck__owner=self.request.user
        ).select_related("deck")
        if "deck" in self.request.query_params:
            deck_id = serializers.UUIDField().run_validation(
                self.request.query_params["deck"]
            )
            queryset = queryset.filter(deck_id=deck_id)
        if "difficult" in self.request.query_params:
            difficult = serializers.BooleanField().run_validation(
                self.request.query_params["difficult"]
            )
            queryset = queryset.filter(is_difficult=difficult)
        return queryset

    @transaction.atomic
    def perform_create(self, serializer):
        card = serializer.save()
        audit(self.request.user, "flashcard.create", card)

    @transaction.atomic
    def perform_update(self, serializer):
        card = serializer.save()
        audit(self.request.user, "flashcard.update", card)

    @transaction.atomic
    def perform_destroy(self, instance):
        audit(self.request.user, "flashcard.delete", instance)
        instance.delete()

    @action(detail=True, methods=["post"], serializer_class=ReviewOutcomeSerializer)
    @transaction.atomic
    def review(self, request, pk=None):
        lock_planner_owner(request.user)
        card = get_object_or_404(self.get_queryset().select_for_update(of=('self',)), pk=pk)
        input_serializer = self.get_serializer(data=request.data)
        input_serializer.is_valid(raise_exception=True)
        outcome = input_serializer.validated_data["outcome"]
        request_id = input_serializer.validated_data.get('request_id')
        if request_id:
            previous = FlashcardReview.objects.filter(owner=request.user, request_id=request_id).first()
            if previous:
                if previous.card_id != card.pk or previous.outcome != outcome:
                    from ai_tutor.services import Conflict
                    raise Conflict('Review request key was reused with a different card or outcome.')
                return Response(FlashcardSerializer(card, context=self.get_serializer_context()).data)
        now = timezone.now()
        review = FlashcardReview.objects.create(
            owner=request.user,
            card=card,
            outcome=outcome,
            reviewed_at=now,
            request_id=request_id,
        )
        card.is_difficult = outcome == FlashcardReview.Outcome.DIFFICULT
        card.last_reviewed_at = now
        card.save(update_fields=["is_difficult", "last_reviewed_at", "updated_at"])
        audit(
            request.user,
            "flashcard.review",
            card,
            {"outcome": outcome, "review_id": str(review.pk)},
        )
        return Response(
            FlashcardSerializer(card, context=self.get_serializer_context()).data
        )


class FlashcardReviewViewSet(viewsets.ReadOnlyModelViewSet):
    serializer_class = FlashcardReviewSerializer
    queryset = FlashcardReview.objects.none()

    def get_queryset(self):
        queryset = FlashcardReview.objects.filter(
            owner=self.request.user
        ).select_related("card", "card__deck")
        if self.request.query_params.get('deck'):
            deck_id = serializers.UUIDField().run_validation(self.request.query_params['deck'])
            queryset = queryset.filter(card__deck_id=deck_id)
        if "card" in self.request.query_params:
            card_id = serializers.UUIDField().run_validation(
                self.request.query_params["card"]
            )
            queryset = queryset.filter(card_id=card_id)
        return queryset


class AcademicEventViewSet(viewsets.ModelViewSet):
    queryset = AcademicEvent.objects.none()
    serializer_class = AcademicEventSerializer
    http_method_names = ["get", "post", "patch", "delete", "head", "options"]

    def get_queryset(self):
        queryset = AcademicEvent.objects.filter(owner=self.request.user).select_related(
            "subject", "topic", "topic__subject"
        )
        if "kind" in self.request.query_params:
            kind = serializers.ChoiceField(
                choices=AcademicEvent.Kind.choices
            ).run_validation(self.request.query_params["kind"])
            queryset = queryset.filter(kind=kind)
        for param, lookup in (("from", "starts_at__gte"), ("to", "starts_at__lt")):
            if param in self.request.query_params:
                value = serializers.DateTimeField().run_validation(
                    self.request.query_params[param]
                )
                queryset = queryset.filter(**{lookup: value})
        if "from" in self.request.query_params and "to" in self.request.query_params:
            start = serializers.DateTimeField().run_validation(
                self.request.query_params["from"]
            )
            end = serializers.DateTimeField().run_validation(
                self.request.query_params["to"]
            )
            if end <= start:
                raise ValidationError({"to": "The end of the range must be later."})
        if "completed" in self.request.query_params:
            completed = serializers.BooleanField().run_validation(
                self.request.query_params["completed"]
            )
            queryset = queryset.filter(completed=completed)
        return queryset

    @transaction.atomic
    def perform_create(self, serializer):
        event = serializer.save(owner=self.request.user)
        audit(self.request.user, "academic_event.create", event)

    @transaction.atomic
    def perform_update(self, serializer):
        if serializer.instance.course_class_id:
            raise ValidationError('Course class events are managed through the course schedule.')
        event = serializer.save()
        audit(self.request.user, "academic_event.update", event)

    @transaction.atomic
    def perform_destroy(self, instance):
        if instance.course_class_id:
            raise ValidationError('Course class events are managed through the course schedule.')
        audit(self.request.user, "academic_event.delete", instance)
        instance.delete()


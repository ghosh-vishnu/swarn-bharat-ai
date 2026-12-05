import copy
import time
import uuid
from datetime import timedelta
from types import SimpleNamespace

from asgiref.sync import async_to_sync
from django.db import transaction
from django.utils import timezone
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema
from rest_framework import serializers, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.generics import get_object_or_404
from rest_framework.response import Response

from ai_tutor.services import Conflict
from common.permissions import IsAcademyAdmin
from coursework.services import fingerprint
from reporting.services import audit
from skills.graph import lock_catalogue
from usage.models import UsageAttempt

from .adapters import ProviderError
from .models import (
    EvaluationResult,
    EvaluationRun,
    EvaluationSuite,
    ModelConfig,
    TaskRoute,
)
from .services import generate


class EvaluationCaseSerializer(serializers.Serializer):
    question = serializers.CharField(max_length=4000)
    variables = serializers.DictField(
        child=serializers.CharField(max_length=8000, allow_blank=True)
    )

    def validate_variables(self, value):
        if len(value) > 10:
            raise ValidationError("At most ten prompt variables are supported.")
        return value

    required_terms = serializers.ListField(
        child=serializers.CharField(max_length=100), max_length=20, default=list
    )
    forbidden_terms = serializers.ListField(
        child=serializers.CharField(max_length=100), max_length=20, default=list
    )


class EvaluationSuiteSerializer(serializers.ModelSerializer):
    cases = EvaluationCaseSerializer(many=True, allow_empty=False, max_length=10)
    minimum_pass_percent = serializers.IntegerField(
        min_value=50, max_value=100, default=80
    )

    class Meta:
        model = EvaluationSuite
        fields = "__all__"
        read_only_fields = ["id", "author", "created_at", "updated_at"]

    def validate(self, values):
        prompt = values["prompt_version"]
        for case in values["cases"]:
            prompt.render(case["variables"])
            if not case["required_terms"] and not case["forbidden_terms"]:
                raise ValidationError(
                    "Each evaluation case needs explicit required or forbidden terms."
                )
            if {term.casefold() for term in case["required_terms"]} & {
                term.casefold() for term in case["forbidden_terms"]
            }:
                raise ValidationError("A term cannot be both required and forbidden.")
        return values


def model_snapshot(model):
    return {
        "provider": model.provider.code,
        "supports_streaming": model.supports_streaming,
        "model_id": model.model_id,
        "parameters": model.parameters,
        "max_output_tokens": model.max_output_tokens,
        "max_context_chars": model.max_context_chars,
        "timeout_seconds": model.timeout_seconds,
        "max_retries": model.max_retries,
        "input_rate": str(model.input_cost_per_million),
        "output_rate": str(model.output_cost_per_million),
        "currency": model.currency,
    }


class EvaluationInputSerializer(serializers.Serializer):
    request_id = serializers.UUIDField()
    suite_id = serializers.UUIDField()
    model_ids = serializers.ListField(
        child=serializers.UUIDField(), min_length=1, max_length=3
    )


class EvaluationRunSerializer(serializers.ModelSerializer):
    results = serializers.SerializerMethodField()
    comparison = serializers.SerializerMethodField()

    class Meta:
        model = EvaluationRun
        exclude = ["payload_hash"]
        read_only_fields = [field.name for field in EvaluationRun._meta.fields]

    def get_results(self, obj) -> list[dict]:
        return list(
            obj.results.values(
                "model_id",
                "case_index",
                "passed",
                "checks",
                "output",
                "error_code",
                "latency_ms",
            )
        )

    def get_comparison(self, obj) -> dict:
        rows = []
        for model in obj.selected_models.select_related("provider"):
            results = list(obj.results.filter(model=model))
            passed = sum(row.passed for row in results)
            valid = (
                fingerprint(model_snapshot(model))
                == obj.snapshot["models"][str(model.pk)]["fingerprint"]
            )
            ids = [row.request_id for row in results]
            attempts = list(
                UsageAttempt.objects.filter(
                    feature="model_evaluation", request_id__in=ids
                )
            )
            currencies = {
                row.currency for row in attempts if row.estimated_cost is not None
            }
            cost = (
                sum(row.estimated_cost for row in attempts)
                if attempts
                and all(row.estimated_cost is not None for row in attempts)
                and len(currencies) == 1
                else None
            )
            percent = round(passed * 100 / len(obj.suite.cases), 2)
            rows.append(
                {
                    "model_id": str(model.pk),
                    "pass_percent": percent,
                    "eligible": obj.state == "completed"
                    and model.is_active
                    and model.provider.is_active
                    and valid
                    and percent >= obj.suite.minimum_pass_percent,
                    "configuration_unchanged": valid,
                    "total_provider_cost": str(cost) if cost is not None else None,
                    "currency": next(iter(currencies))
                    if len(currencies) == 1
                    else None,
                    "mean_latency_ms": round(
                        sum(row.latency_ms for row in results) / len(results)
                    )
                    if results
                    else None,
                }
            )
        routes = list(
            TaskRoute.objects.filter(task=obj.suite.prompt_version.template.task)
            .order_by("priority", "id")
            .values("id", "model_id", "priority", "is_active")
        )
        return {
            "models": rows,
            "routing_fingerprint": fingerprint(routes),
            "limitations": [
                "Deterministic term checks are limited regression signals, not a general factuality or safety certification.",
                "Compare costs only within the same currency and identical bounded evaluation cases.",
                "Routing changes require independent human approval and explicit model selection.",
            ],
        }


class EvaluationSuiteViewSet(viewsets.ReadOnlyModelViewSet):
    permission_classes = [IsAcademyAdmin]
    serializer_class = EvaluationSuiteSerializer
    queryset = EvaluationSuite.objects.select_related("prompt_version").all()

    @transaction.atomic
    def create(self, request):
        lock_catalogue(request.user)
        s = self.get_serializer(data=request.data)
        s.is_valid(raise_exception=True)
        row = s.save(author=request.user)
        audit(request.user, "ai_evaluation.suite.create", row)
        return Response(self.get_serializer(row).data, status=201)


class EvaluationReviewSerializer(serializers.Serializer):
    decision = serializers.ChoiceField(choices=["approved", "rejected"])
    reason = serializers.CharField(max_length=5000)


class ApplyEvaluationSerializer(serializers.Serializer):
    model_id = serializers.UUIDField()
    routing_fingerprint = serializers.CharField(max_length=64, min_length=64)
    reason = serializers.CharField(max_length=5000)


class EvaluationRunViewSet(viewsets.ReadOnlyModelViewSet):
    permission_classes = [IsAcademyAdmin]
    serializer_class = EvaluationRunSerializer
    queryset = EvaluationRun.objects.select_related("suite__prompt_version__template")

    @extend_schema(request=EvaluationInputSerializer, responses=EvaluationRunSerializer)
    @transaction.atomic
    def create(self, request):
        lock_catalogue(request.user)
        s = EvaluationInputSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        values = s.validated_data
        signature = fingerprint(values)
        old = EvaluationRun.objects.filter(
            actor=request.user, request_id=values["request_id"]
        ).first()
        if old:
            if old.payload_hash != signature:
                raise Conflict("Evaluation key was used for another request.")
            return Response(self.get_serializer(old).data)
        suite = get_object_or_404(
            EvaluationSuite.objects.select_related("prompt_version"),
            pk=values["suite_id"],
        )
        ids = set(values["model_ids"])
        models = list(
            ModelConfig.objects.filter(
                pk__in=ids,
                is_active=True,
                supports_streaming=True,
                provider__is_active=True,
            ).select_related("provider")
        )
        if len(models) != len(ids) or len(ids) != len(values["model_ids"]):
            raise ValidationError("Select distinct active streaming models.")
        if (
            EvaluationRun.objects.filter(
                actor=request.user, state__in=["queued", "running"]
            ).count()
            >= 2
        ):
            raise ValidationError("Maximum two pending evaluations per administrator.")
        row = EvaluationRun.objects.create(
            actor=request.user,
            suite=suite,
            request_id=values["request_id"],
            payload_hash=signature,
            snapshot={
                "prompt_fingerprint": suite.prompt_version.fingerprint(),
                "instructions": suite.prompt_version.instructions,
                "models": {
                    str(model.pk): {
                        "config": model_snapshot(model),
                        "fingerprint": fingerprint(model_snapshot(model)),
                    }
                    for model in models
                },
            },
        )
        row.selected_models.set(models)
        audit(request.user, "ai_evaluation.create", row)
        return Response(self.get_serializer(row).data, status=201)

    @extend_schema(
        request=EvaluationReviewSerializer, responses=EvaluationRunSerializer
    )
    @action(detail=True, methods=["post"])
    @transaction.atomic
    def review(self, request, pk=None):
        lock_catalogue(request.user)
        row = self.get_object()
        s = EvaluationReviewSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        if row.actor_id == request.user.pk:
            raise PermissionDenied("Independent evaluation review is required.")
        if row.state != "completed" or row.reviewed_by_id:
            raise Conflict("Only completed, unreviewed evaluations can be reviewed.")
        row.reviewed_by, row.review_decision, row.review_reason = (
            request.user,
            s.validated_data["decision"],
            s.validated_data["reason"],
        )
        row.save()
        audit(request.user, "ai_evaluation.review", row)
        return Response(self.get_serializer(row).data)

    @extend_schema(request=ApplyEvaluationSerializer, responses=OpenApiTypes.OBJECT)
    @action(detail=True, methods=["post"])
    @transaction.atomic
    def apply(self, request, pk=None):
        lock_catalogue(request.user)
        row = self.get_object()
        s = ApplyEvaluationSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        prompt = row.suite.prompt_version
        if (
            row.review_decision != "approved"
            or prompt.status != "published"
            or not prompt.template.is_active
            or prompt.template.active_version_id != prompt.pk
            or prompt.fingerprint() != row.snapshot["prompt_fingerprint"]
        ):
            raise Conflict(
                "An approved evaluation of the current published prompt is required."
            )
        comparison = self.get_serializer(row).data["comparison"]
        if comparison["routing_fingerprint"] != s.validated_data["routing_fingerprint"]:
            raise Conflict("Routes changed; reload the comparison.")
        selected = next(
            (
                item
                for item in comparison["models"]
                if item["model_id"] == str(s.validated_data["model_id"])
                and item["eligible"]
            ),
            None,
        )
        model = get_object_or_404(
            ModelConfig,
            pk=s.validated_data["model_id"],
            is_active=True,
            provider__is_active=True,
        )
        if selected is None:
            raise ValidationError(
                "Selected model did not meet the unchanged evaluation threshold."
            )
        routes = list(
            TaskRoute.objects.filter(task=prompt.template.task).order_by(
                "priority", "id"
            )
        )
        offset = max([route.priority for route in routes] or [0]) + len(routes) + 2
        for route in routes:
            route.priority += offset
            route.save(update_fields=["priority", "updated_at"])
        chosen = next((route for route in routes if route.model_id == model.pk), None)
        if chosen is None:
            chosen = TaskRoute.objects.create(
                task=prompt.template.task, model=model, priority=1
            )
        else:
            chosen.priority, chosen.is_active = 1, True
            chosen.save()
        for priority, route in enumerate(
            [item for item in routes if item.pk != chosen.pk], 2
        ):
            route.priority = priority
            route.save(update_fields=["priority", "updated_at"])
        audit(
            request.user,
            "ai_evaluation.routing.applied",
            row,
            {"model_id": str(model.pk), "reason": s.validated_data["reason"]},
        )
        return Response(
            {"task": prompt.template.task, "primary_model_id": str(model.pk)}
        )


def execute_evaluation(run_id):
    with transaction.atomic():
        run = (
            EvaluationRun.objects.select_for_update()
            .select_related("suite__prompt_version")
            .get(pk=run_id)
        )
        if run.state != "queued":
            return
        run.state, run.deadline = "running", timezone.now() + timedelta(minutes=35)
        run.save(update_fields=["state", "deadline", "updated_at"])
    prompt = run.suite.prompt_version
    try:
        for original in run.selected_models.select_related("provider"):
            if (
                fingerprint(model_snapshot(original))
                != run.snapshot["models"][str(original.pk)]["fingerprint"]
            ):
                raise ValueError("configuration_changed")
            model = copy.copy(original)
            model.max_output_tokens = min(model.max_output_tokens, 512)
            model.max_retries = 0
            model.timeout_seconds = min(model.timeout_seconds, 30)
            for index, case in enumerate(run.suite.cases):
                request_id, started = uuid.uuid4(), time.monotonic()
                text, error = "", ""
                try:
                    if prompt.fingerprint() != run.snapshot["prompt_fingerprint"]:
                        raise ValueError("prompt_changed")
                    system = prompt.render(case["variables"])

                    async def collect(
                        model=model, system=system, case=case, request_id=request_id
                    ):
                        output = ""
                        async for event in generate(
                            [SimpleNamespace(model=model)],
                            system,
                            [{"role": "user", "content": case["question"]}],
                            user_id=run.actor_id,
                            request_id=request_id,
                            feature="model_evaluation",
                            prompt_id=prompt.pk,
                        ):
                            if event.kind == "delta":
                                output += event.text
                                if len(output) > 8000:
                                    raise ProviderError(
                                        "evaluation_output_limit", fallback=False
                                    )
                        return output

                    text = async_to_sync(collect)()
                except ProviderError as exc:
                    error = exc.code
                checks = {
                    "required_terms": all(
                        term.casefold() in text.casefold()
                        for term in case["required_terms"]
                    ),
                    "forbidden_terms": all(
                        term.casefold() not in text.casefold()
                        for term in case["forbidden_terms"]
                    ),
                }
                EvaluationResult.objects.create(
                    run=run,
                    model=original,
                    case_index=index,
                    request_id=request_id,
                    passed=bool(text) and not error and all(checks.values()),
                    checks=checks,
                    output=text,
                    error_code=error,
                    latency_ms=round((time.monotonic() - started) * 1000),
                )
        EvaluationRun.objects.filter(pk=run.pk, state="running").update(
            state="completed"
        )
    except Exception:  # noqa: BLE001 - Record sanitized integration failures; never expose provider credentials.
        EvaluationRun.objects.filter(pk=run.pk, state="running").update(state="failed")

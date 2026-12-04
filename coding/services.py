import logging
from datetime import timedelta

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from rest_framework.exceptions import ValidationError
from rest_framework.generics import get_object_or_404

from ai_tutor.services import Conflict
from coursework.services import fingerprint
from knowledge.models import visible_topic_ids
from reporting.services import audit
from subscriptions.services import consume, refund

from . import runner
from .models import CodingQuestion, Execution

logger = logging.getLogger(__name__)


def public_questions():
    return CodingQuestion.objects.filter(is_active=True).filter(
        Q(topic__isnull=True) | Q(topic_id__in=visible_topic_ids())
    )


def enqueue(pk):
    from .tasks import process_execution

    try:
        process_execution.delay(str(pk))
    except Exception:
        logger.warning(
            "Coding job retained for queue recovery", extra={"execution_id": str(pk)}
        )


def create_execution(user, data, *, graded=False):
    signature = fingerprint({"kind": "submission" if graded else "run", **data})
    with transaction.atomic():
        get_user_model().objects.select_for_update().get(pk=user.pk)
        old = Execution.objects.filter(
            owner=user, request_id=data["request_id"]
        ).first()
        if old:
            if old.payload_hash != signature:
                raise Conflict(
                    "Execution request key was reused with different code or settings."
                )
            return old
    available = runner.runtimes()
    if data["language_id"] not in {row["id"] for row in available}:
        raise ValidationError("Runtime is not allowed.")
    with transaction.atomic():
        active = get_user_model().objects.select_for_update().get(pk=user.pk)
        old = Execution.objects.filter(
            owner=user, request_id=data["request_id"]
        ).first()
        if old:
            if old.payload_hash != signature:
                raise Conflict("Execution request key was reused.")
            return old
        if not active.is_active or active.status != "active":
            raise Conflict("Account is inactive.")
        if (
            Execution.objects.filter(
                owner=user,
                state__in=["pending", "dispatching", "running"],
                deadline__gt=timezone.now(),
            ).count()
            >= settings.CODING_MAX_CONCURRENT
        ):
            raise Conflict("Too many code executions in progress.")
        if (
            Execution.objects.filter(
                owner=user, created_at__date=timezone.localdate()
            ).count()
            >= settings.CODING_DAILY_LIMIT
        ):
            raise ValidationError("Daily coding execution limit reached.")
        question = (
            get_object_or_404(public_questions(), pk=data["question_id"])
            if graded
            else None
        )
        cases = (
            [dict(case) for case in question.tests]
            if question
            else [{"stdin": data["stdin"]}]
        )
        if not cases or len(cases) > 20:
            raise ValidationError("Question test cases are unavailable.")
        feature = "coding_submit" if graded else "coding_run"
        consume(
            user,
            feature,
            data["request_id"],
            subject=question.topic.subject_id
            if question and question.topic_id
            else None,
        )
        row = Execution.objects.create(
            owner=user,
            request_id=data["request_id"],
            payload_hash=signature,
            question=question,
            kind="submission" if graded else "run",
            language_id=data["language_id"],
            source_code=data["source_code"],
            stdin="" if graded else data["stdin"],
            cases=cases,
            provider_url=settings.CODING_SANDBOX_URL,
            deadline=timezone.now() + timedelta(seconds=settings.CODING_JOB_TIMEOUT),
        )
        audit(user, "coding." + row.kind, row)
        transaction.on_commit(lambda: enqueue(row.pk))
        return row


@transaction.atomic
def fail(pk, code):
    owner_id = Execution.objects.values_list("owner_id", flat=True).get(pk=pk)
    user = get_user_model().objects.select_for_update().get(pk=owner_id)
    row = Execution.objects.select_for_update().get(pk=pk)
    if row.state in {"completed", "failed"}:
        return
    row.state, row.error_code, row.lease_until = "failed", code, None
    row.save(update_fields=["state", "error_code", "lease_until", "updated_at"])
    refund(
        user,
        "coding_submit" if row.kind == "submission" else "coding_run",
        row.request_id,
    )


def process(pk):
    with transaction.atomic():
        metadata = Execution.objects.filter(pk=pk).values("owner_id").first()
        if not metadata:
            return
        owner = (
            get_user_model().objects.select_for_update().get(pk=metadata["owner_id"])
        )
        row = Execution.objects.select_for_update().get(pk=pk)
        if row.state in {"completed", "failed"}:
            return
        if (
            not owner.is_active
            or owner.status != "active"
            or row.deadline <= timezone.now()
        ):
            fail(pk, "execution_expired_or_account_inactive")
            return
        if row.lease_until and row.lease_until > timezone.now():
            return
        if row.state == "dispatching":
            if all(case.get("token") for case in row.cases):
                row.state = "running"
            else:
                # A lost remote acknowledgement cannot safely be replayed.
                fail(pk, "dispatch_outcome_unknown")
                return
        dispatch = row.state == "pending"
        row.state = "dispatching" if dispatch else "running"
        row.lease_until = min(
            row.deadline,
            timezone.now() + timedelta(seconds=settings.CODING_JOB_TIMEOUT),
        )
        row.save(update_fields=["state", "lease_until", "updated_at"])
    try:
        if dispatch:
            runner.runtimes()  # Validate networking and language policy before sending code.
            for index, case in enumerate(row.cases):
                token = runner.create(row, case["stdin"])
                row.cases[index]["token"] = token
                with transaction.atomic():
                    current = Execution.objects.select_for_update().get(pk=pk)
                    if (
                        current.state != "dispatching"
                        or current.deadline <= timezone.now()
                    ):
                        return
                    current.cases = row.cases
                    current.save(update_fields=["cases", "updated_at"])
            Execution.objects.filter(pk=pk, state="dispatching").update(state="running")
        completed = True
        for case in row.cases:
            if "result" not in case:
                result = runner.poll(row, case["token"])
                if result is None:
                    completed = False
                else:
                    case["result"] = result
        with transaction.atomic():
            active = get_user_model().objects.select_for_update().get(pk=row.owner_id)
            current = Execution.objects.select_for_update().get(pk=pk)
            if current.state != "running":
                return
            if (
                current.deadline <= timezone.now()
                or not active.is_active
                or active.status != "active"
            ):
                fail(pk, "execution_expired_or_account_inactive")
                return
            current.cases, current.lease_until = row.cases, None
            if completed:
                current.state = "completed"
                current.error_code = ""
                if row.kind == "run":
                    current.result = row.cases[0]["result"]
                else:

                    def normalized(text):
                        return text.replace("\r\n", "\n").rstrip("\n")

                    passed = sum(
                        case["result"]["status_id"] == 3
                        and not case["result"]["output_truncated"]
                        and normalized(case["result"]["stdout"])
                        == normalized(case["expected_output"])
                        for case in row.cases
                    )
                    current.result = {
                        "passed": passed,
                        "total": len(row.cases),
                        "accepted": passed == len(row.cases),
                        "score_percent": round(passed / len(row.cases) * 100, 2),
                        "evaluation": "hidden_test_cases",
                    }
            current.save(
                update_fields=[
                    "state",
                    "cases",
                    "lease_until",
                    "result",
                    "error_code",
                    "updated_at",
                ]
            )
    except Exception:
        # Never automatically resend remote POSTs: a timeout may already have started a sandbox.
        if (
            all(case.get("token") for case in row.cases)
            and row.deadline > timezone.now()
        ):
            Execution.objects.filter(pk=pk, state="running").update(
                lease_until=None, error_code="sandbox_temporarily_unavailable"
            )
        else:
            fail(pk, "dispatch_outcome_unknown" if dispatch else "sandbox_unavailable")

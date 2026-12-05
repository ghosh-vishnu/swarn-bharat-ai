import hashlib
import hmac
import json
from datetime import timedelta

import requests
from celery import shared_task
from django.conf import settings
from django.db import transaction
from django.utils import timezone

from .models import DatabaseBackup, OperationalAlert, WorkerHeartbeat
from .policy import platform_policy


@shared_task
def run_database_backup(row_id):
    from .backups import create_backup

    create_backup(row_id)


@shared_task
def verify_database_backup(row_id):
    from .backups import verify_backup

    with transaction.atomic():
        row = DatabaseBackup.objects.select_for_update().get(pk=row_id)
        if row.verification_state != "queued":
            return
        row.verification_state = "running"
        row.save(update_fields=["verification_state", "updated_at"])
    try:
        verify_backup(row)
        DatabaseBackup.objects.filter(pk=row.pk).update(verification_state="verified")
    except Exception:  # noqa: BLE001 - Record sanitized integration failures; never expose provider credentials.
        DatabaseBackup.objects.filter(pk=row.pk).update(
            verification_state="failed",
            verified_at=None,
            error_code="backup_verification_failed",
        )


def queue_alert(kind, summary):
    now = timezone.now()
    key = f"{kind}:{now.strftime('%Y%m%d%H')}"
    return OperationalAlert.objects.get_or_create(
        key=key, defaults={"kind": kind, "summary": summary}
    )[0]


def deliver_alert(alert_id):
    with transaction.atomic():
        row = OperationalAlert.objects.select_for_update().get(pk=alert_id)
        if row.state in ["sent", "sending"] or row.attempts >= 3:
            return
        if (
            not settings.OPS_WEBHOOK_URL.startswith("https://")
            or not settings.OPS_WEBHOOK_SECRET
        ):
            row.error_code = "alert_integration_unconfigured"
            row.save(update_fields=["error_code", "updated_at"])
            return
        row.attempts += 1
        row.state, row.lease_until = "sending", timezone.now() + timedelta(minutes=2)
        row.save(update_fields=["attempts", "state", "lease_until", "updated_at"])
    raw = json.dumps(
        {"event_id": str(row.pk), "kind": row.kind, "summary": row.summary},
        sort_keys=True,
    ).encode()
    signature = hmac.new(
        settings.OPS_WEBHOOK_SECRET.encode(), raw, hashlib.sha256
    ).hexdigest()
    try:
        response = requests.post(
            settings.OPS_WEBHOOK_URL,
            data=raw,
            headers={
                "Content-Type": "application/json",
                "X-Swarn-Signature": signature,
            },
            timeout=(3, 10),
            allow_redirects=False,
        )
        if not 200 <= response.status_code < 300:
            raise RuntimeError("alert_delivery_failed")
        OperationalAlert.objects.filter(pk=row.pk).update(
            state="sent", error_code="", lease_until=None
        )
    except Exception:  # noqa: BLE001 - Record sanitized integration failures; never expose provider credentials.
        OperationalAlert.objects.filter(pk=row.pk).update(
            state="failed", error_code="alert_delivery_failed", lease_until=None
        )


@shared_task
def monitor_operations():
    from usage.models import UsageAttempt

    from .monitoring import service_health

    WorkerHeartbeat.objects.update_or_create(
        key="celery", defaults={"last_seen_at": timezone.now()}
    )
    OperationalAlert.objects.filter(
        state="sending", lease_until__lt=timezone.now()
    ).update(state="failed", error_code="alert_worker_lost", lease_until=None)
    health = service_health()
    if not all(health.values()):
        queue_alert("service_health", health)
    recent = UsageAttempt.objects.filter(
        created_at__gte=timezone.now() - timedelta(hours=1)
    ).exclude(status__in=["running", "cancelled"])
    count = recent.count()
    errors = recent.filter(status__in=["failed", "partial"]).count()
    if count >= 10 and errors * 100 / count >= platform_policy().alert_failure_percent:
        queue_alert("ai_error_rate", {"attempts": count, "failed": errors})
    if (
        settings.BACKUPS_ENABLED
        and not DatabaseBackup.objects.filter(
            status="completed",
            completed_at__gte=timezone.now()
            - timedelta(hours=platform_policy().backup_max_age_hours),
        ).exists()
    ):
        queue_alert(
            "backup_overdue",
            {"maximum_age_hours": platform_policy().backup_max_age_hours},
        )
    for pk in (
        OperationalAlert.objects.exclude(state="sent")
        .filter(attempts__lt=3)
        .values_list("pk", flat=True)[:20]
    ):
        deliver_alert(pk)
    for pk in DatabaseBackup.objects.filter(status="queued").values_list(
        "pk", flat=True
    )[:1]:
        run_database_backup.delay(str(pk))
    for pk in DatabaseBackup.objects.filter(verification_state="queued").values_list(
        "pk", flat=True
    )[:2]:
        verify_database_backup.delay(str(pk))
    DatabaseBackup.objects.filter(
        status="running", updated_at__lt=timezone.now() - timedelta(minutes=20)
    ).update(status="failed", error_code="backup_worker_lost")


@shared_task
def schedule_database_backup():
    if not settings.BACKUPS_ENABLED:
        return
    from django.db import connection

    from .backups import backup_configured

    with transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_xact_lock(%s)", [731930])
        backup_configured()
        if not DatabaseBackup.objects.filter(status__in=["queued", "running"]).exists():
            DatabaseBackup.objects.create()

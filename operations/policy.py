from types import SimpleNamespace

from .models import PlatformPolicy


def platform_policy():
    return PlatformPolicy.objects.filter(key="default").first() or SimpleNamespace(
        revision=1,
        registration_enabled=True,
        trial_enabled=True,
        trial_valid_days=14,
        default_credit_rate=1,
        alert_failure_percent=20,
        backup_max_age_hours=48,
    )

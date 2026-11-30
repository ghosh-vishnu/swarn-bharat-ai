from .models import AuditEvent


def audit(actor, action, obj, metadata=None):
    return AuditEvent.objects.create(
        actor=actor,
        action=action,
        object_type=obj._meta.label_lower,
        object_id=str(obj.pk),
        metadata=metadata or {},
    )

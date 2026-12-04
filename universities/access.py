from django.db.models import Q
from rest_framework.generics import get_object_or_404

from .models import Cohort, CohortMembership, InstitutionMembership


def active_memberships(user):
    return InstitutionMembership.objects.filter(
        user=user,
        status="active",
        institution__status="active",
        user__is_active=True,
        user__status="active",
    )


def tenant_admin(user, institution_id):
    return get_object_or_404(
        active_memberships(user),
        institution_id=institution_id,
        role="institution_admin",
    )


def staff_cohorts(user):
    memberships = active_memberships(user)
    return (
        Cohort.objects.filter(
            institution__status="active",
            is_active=True,
            program__is_active=True,
            program__department__is_active=True,
            term__is_active=True,
        )
        .filter(
            Q(
                institution_id__in=memberships.filter(role="institution_admin").values(
                    "institution_id"
                )
            )
            | Q(
                enrollments__membership__in=memberships.filter(
                    role__in=["faculty", "mentor"]
                ),
                enrollments__is_active=True,
            )
        )
        .distinct()
    )


def student_enrollments(cohort, *, learning=False, readiness=False):
    qs = CohortMembership.objects.filter(
        cohort=cohort,
        is_active=True,
        membership__institution_id=cohort.institution_id,
        membership__status="active",
        membership__role="student",
        membership__user__is_active=True,
        membership__user__status="active",
    )
    if learning:
        qs = qs.filter(membership__share_learning_data=True)
    if readiness:
        qs = qs.filter(membership__share_readiness_data=True)
    return qs


def scoped_student(
    user, student_id, cohort_id=None, *, learning=False, readiness=False
):
    cohorts = staff_cohorts(user)
    if cohort_id:
        cohorts = cohorts.filter(pk=cohort_id)
    qs = InstitutionMembership.objects.filter(
        user_id=student_id,
        status="active",
        role="student",
        institution__status="active",
        user__is_active=True,
        user__status="active",
        cohort_enrollments__cohort__in=cohorts,
        cohort_enrollments__is_active=True,
    )
    if learning:
        qs = qs.filter(share_learning_data=True)
    if readiness:
        qs = qs.filter(share_readiness_data=True)
    return get_object_or_404(
        qs.distinct(),
        **(
            {"institution_id": get_object_or_404(cohorts, pk=cohort_id).institution_id}
            if cohort_id
            else {}
        ),
    )

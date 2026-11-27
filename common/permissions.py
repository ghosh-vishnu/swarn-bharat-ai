from rest_framework.permissions import BasePermission


class IsAcademyAdmin(BasePermission):
    def has_permission(self, request, view):
        user = request.user
        return bool(user.is_authenticated and user.is_active and
                    user.status == 'active' and
                    (user.is_superuser or user.groups.filter(name='admin').exists()))


class IsContentReviewer(BasePermission):
    def has_permission(self, request, view):
        user = request.user
        return bool(user.is_authenticated and user.is_active and
                    user.status == 'active' and
                    (user.is_superuser or user.groups.filter(name__in=['admin', 'content_reviewer']).exists()))

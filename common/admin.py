from django.contrib import admin


class ReadOnlyAdmin(admin.ModelAdmin):
    """Workflow-controlled objects are edited through validated REST services."""

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

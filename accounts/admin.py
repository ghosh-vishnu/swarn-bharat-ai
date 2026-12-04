from django.contrib import admin
from django.contrib.auth.admin import UserAdmin
from django.contrib.auth.forms import UserChangeForm, UserCreationForm

from .models import StudentProfile, User


class AcademyUserCreationForm(UserCreationForm):
    class Meta(UserCreationForm.Meta):
        model = User
        fields = ('email', 'full_name')


class AcademyUserChangeForm(UserChangeForm):
    class Meta(UserChangeForm.Meta):
        model = User
        fields = '__all__'


@admin.register(User)
class AcademyUserAdmin(UserAdmin):
    add_form = AcademyUserCreationForm
    form = AcademyUserChangeForm
    ordering = ('email',)
    list_display = ('email', 'full_name', 'status', 'email_verified', 'is_staff')
    search_fields = ('email', 'full_name')
    list_filter = ('status', 'email_verified', 'is_staff')
    fieldsets = (
        (None, {'fields': ('email', 'password')}),
        ('Profile', {'fields': ('full_name', 'mobile', 'email_verified', 'mobile_verified')}),
        ('Access', {'fields': ('status', 'is_active', 'is_staff', 'is_superuser', 'groups', 'user_permissions')}),
        ('Dates', {'fields': ('last_login', 'date_joined')}),
    )
    add_fieldsets = ((None, {'classes': ('wide',), 'fields': ('email', 'full_name', 'password1', 'password2')}),)

    def get_queryset(self, request):
        queryset = super().get_queryset(request)
        if request.user.is_superuser:
            return queryset
        return queryset.filter(is_staff=False, is_superuser=False, groups__name='student').exclude(
            groups__name__in=['admin', 'content_reviewer'],
        )

    def get_readonly_fields(self, request, obj=None):
        if request.user.is_superuser:
            return super().get_readonly_fields(request, obj)
        return ('is_superuser', 'is_staff', 'groups', 'user_permissions',
                'email_verified', 'mobile_verified', 'is_active')

    def has_add_permission(self, request):
        return request.user.is_superuser

    def has_delete_permission(self, request, obj=None):
        return request.user.is_superuser

    def save_model(self, request, obj, form, change):
        if not request.user.is_superuser:
            obj.is_active = obj.status == User.Status.ACTIVE
        super().save_model(request, obj, form, change)
        if change and {'status', 'is_active'}.intersection(form.changed_data):
            from .services import set_account_status
            set_account_status(obj, obj.status)

    def formfield_for_manytomany(self, db_field, request, **kwargs):
        # Role/permission assignment belongs exclusively to the super admin.
        if not request.user.is_superuser and db_field.name in ('groups', 'user_permissions'):
            kwargs['disabled'] = True
        return super().formfield_for_manytomany(db_field, request, **kwargs)


@admin.register(StudentProfile)
class ProfileAdmin(admin.ModelAdmin):
    list_display = ('user', 'institution', 'department', 'course', 'semester', 'preferred_language', 'onboarding_completed_at')
    readonly_fields = ('onboarding_completed_at', 'created_at', 'updated_at')
    list_select_related = ('user',)

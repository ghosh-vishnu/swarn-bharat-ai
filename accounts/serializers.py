from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import transaction
from django.utils import timezone
from rest_framework import serializers
from rest_framework_simplejwt.exceptions import InvalidToken
from rest_framework_simplejwt.serializers import (
    TokenObtainPairSerializer,
    TokenRefreshSerializer,
)

from .models import Qualification, StudentProfile, User
from .services import register_student


class ProfileSerializer(serializers.ModelSerializer):
    academic_history = serializers.CharField(required=False, allow_blank=True, max_length=4000)
    career_interests = serializers.CharField(required=False, allow_blank=True, max_length=1000)
    onboarding_completed = serializers.SerializerMethodField()

    class Meta:
        model = StudentProfile
        fields = [
            'institution', 'qualification', 'course', 'department', 'semester',
            'academic_history', 'career_interests', 'ai_experience', 'learning_goal',
            'preferred_language', 'onboarding_completed', 'onboarding_completed_at',
        ]
        read_only_fields = ['onboarding_completed', 'onboarding_completed_at']

    def get_onboarding_completed(self, obj) -> bool:
        return obj.onboarding_completed_at is not None


class RegistrationStartedSerializer(serializers.Serializer):
    registration_id = serializers.UUIDField()
    detail = serializers.CharField()
    expires_in = serializers.IntegerField()


class RegistrationConfirmSerializer(serializers.Serializer):
    registration_id = serializers.UUIDField()
    otp = serializers.RegexField(r'^\d{6}$', trim_whitespace=False)


class RegistrationSerializer(serializers.ModelSerializer):
    password = serializers.CharField(write_only=True, trim_whitespace=False, max_length=128)
    profile = ProfileSerializer(write_only=True, required=False)

    class Meta:
        model = User
        fields = ['id', 'email', 'full_name', 'mobile', 'password', 'profile']
        read_only_fields = ['id']

    def validate_email(self, value):
        value = value.strip().lower()
        if User.objects.filter(email__iexact=value).exists():
            raise serializers.ValidationError('An account with this email already exists.')
        return value

    def validate(self, attrs):
        try:
            validate_password(attrs['password'], User(email=attrs['email'], full_name=attrs['full_name']))
        except DjangoValidationError as exc:
            raise serializers.ValidationError({'password': exc.messages})
        return attrs

    def create(self, validated_data):
        profile_data = validated_data.pop('profile', {})
        return register_student(validated_data, profile_data=profile_data)


class QualificationSerializer(serializers.ModelSerializer):
    class Meta:
        model = Qualification
        exclude = ['owner']
        read_only_fields = ['id', 'created_at', 'updated_at']

    def validate(self, attrs):
        start = attrs.get('start_year', getattr(self.instance, 'start_year', None))
        end = attrs.get('end_year', getattr(self.instance, 'end_year', None))
        status = attrs.get('status', getattr(self.instance, 'status', None))
        year = timezone.localdate().year
        if start is None or not 1900 <= start <= year:
            raise serializers.ValidationError({'start_year': 'Use a year between 1900 and the current year.'})
        if end is not None and (end < start or end > year + 10):
            raise serializers.ValidationError({'end_year': 'End year must follow the start year and be within the next 10 years.'})
        if status == 'completed' and (end is None or end > year):
            raise serializers.ValidationError({'end_year': 'Completed qualifications need an end year no later than the current year.'})
        return attrs


    def create(self, validated_data):
        from .profiles import save_qualification
        return save_qualification(self.context['request'].user, validated_data)

    def update(self, instance, validated_data):
        from .profiles import save_qualification
        return save_qualification(self.context['request'].user, validated_data, instance=instance)


class CompletenessSerializer(serializers.Serializer):
    percent = serializers.IntegerField()
    completed_fields = serializers.IntegerField()
    total_fields = serializers.IntegerField()
    missing_fields = serializers.ListField(child=serializers.CharField())
    suggestions = serializers.ListField(child=serializers.DictField())
    method = serializers.CharField()


class UserSerializer(serializers.ModelSerializer):
    profile = ProfileSerializer(read_only=True)
    roles = serializers.SlugRelatedField(source='groups', slug_field='name', many=True, read_only=True)
    is_admin = serializers.SerializerMethodField()
    qualifications = QualificationSerializer(many=True, read_only=True)

    class Meta:
        model = User
        fields = ['id', 'email', 'full_name', 'mobile', 'email_verified',
                  'mobile_verified', 'status', 'roles', 'is_admin', 'profile', 'qualifications', 'date_joined']
        read_only_fields = fields

    def get_is_admin(self, obj) -> bool:
        return obj.is_superuser or any(group.name == 'admin' for group in obj.groups.all())


class LoginSerializer(TokenObtainPairSerializer):
    @classmethod
    def get_token(cls, user):
        token = super().get_token(user)
        token['token_version'] = user.token_version
        return token

    @transaction.atomic
    def validate(self, attrs):
        attrs['email'] = attrs['email'].strip().lower()
        # Serialize login with suspension/reset so freshly issued tokens reflect current state.
        User.objects.select_for_update().filter(email=attrs['email']).first()
        data = super().validate(attrs)
        if self.user.status != User.Status.ACTIVE:
            raise InvalidToken('Account is not active.')
        return data


class RefreshSerializer(TokenRefreshSerializer):
    @transaction.atomic
    def validate(self, attrs):
        token = self.token_class(attrs['refresh'])
        user = User.objects.select_for_update().filter(pk=token['user_id'], is_active=True, status='active').first()
        if not user:
            raise InvalidToken('Account is not active.')
        if token.get('token_version') != user.token_version:
            raise InvalidToken('Session has been revoked.')
        # Re-check under the user lock: concurrent refreshes must not both rotate.
        token.check_blacklist()
        # Password changes invalidate refresh tokens as well as access tokens.
        from django.conf import settings
        from rest_framework_simplejwt.utils import get_md5_hash_password
        claim = settings.SIMPLE_JWT.get('REVOKE_TOKEN_CLAIM', 'hash_password')
        if token.get(claim) != get_md5_hash_password(user.password):
            raise InvalidToken('Password has changed.')
        return super().validate(attrs)


class RefreshInputSerializer(serializers.Serializer):
    refresh = serializers.CharField(max_length=4096)


class EmailInputSerializer(serializers.Serializer):
    email = serializers.EmailField()


class VerificationRequestSerializer(serializers.Serializer):
    channel = serializers.ChoiceField(choices=['email', 'mobile'])


class VerificationConfirmSerializer(VerificationRequestSerializer):
    token = serializers.CharField(max_length=256)


class PasswordResetSerializer(serializers.Serializer):
    token = serializers.CharField(max_length=256)
    email = serializers.EmailField(required=False)
    password = serializers.CharField(write_only=True, trim_whitespace=False, max_length=128)

    def validate(self, attrs):
        if 'email' in attrs:
            attrs['email'] = attrs['email'].strip().lower()
            if not attrs['token'].isdigit() or len(attrs['token']) != 6:
                raise serializers.ValidationError(
                    {'token': 'Enter the 6-digit code sent to your email.'}
                )
        return attrs


class AccountStatusSerializer(serializers.Serializer):
    status = serializers.ChoiceField(choices=User.Status.choices)


class DetailSerializer(serializers.Serializer):
    detail = serializers.CharField()


class IdentityUpdateSerializer(serializers.ModelSerializer):
    class Meta:
        model = User
        fields = ['full_name', 'mobile']

    def validate_mobile(self, value):
        return value or None


class StudentAdminUpdateSerializer(IdentityUpdateSerializer):
    profile = ProfileSerializer(required=False)

    class Meta(IdentityUpdateSerializer.Meta):
        fields = IdentityUpdateSerializer.Meta.fields + ['profile']

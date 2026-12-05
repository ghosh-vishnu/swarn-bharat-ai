from django.db import transaction
from drf_spectacular.utils import extend_schema
from rest_framework import generics, status
from rest_framework.exceptions import ValidationError
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView
from rest_framework_simplejwt.exceptions import TokenError
from rest_framework_simplejwt.tokens import RefreshToken
from rest_framework_simplejwt.views import TokenObtainPairView, TokenRefreshView

from common.permissions import IsAcademyAdmin

from . import serializers as s
from . import services
from .models import Qualification, User


class PublicAuthMixin:
    permission_classes = [AllowAny]
    authentication_classes = []
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = 'auth'


class RegisterView(PublicAuthMixin, generics.CreateAPIView):
    serializer_class = s.RegistrationSerializer

    @extend_schema(request=s.RegistrationSerializer, responses={202: s.RegistrationStartedSerializer})
    def post(self, request):
        from .registration import start_registration
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        pending = start_registration(serializer.validated_data)
        return Response({'registration_id': str(pending.pk), 'expires_in': 600,
                         'detail': 'Registration OTP sent. Verify your email to create your account.'}, status=202)


class RegistrationConfirmView(PublicAuthMixin, APIView):
    @extend_schema(request=s.RegistrationConfirmSerializer, responses={201: s.UserSerializer})
    def post(self, request):
        from .registration import confirm_registration
        serializer = s.RegistrationConfirmSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user = confirm_registration(**serializer.validated_data)
        return Response(s.UserSerializer(user).data, status=201)


class LoginView(PublicAuthMixin, TokenObtainPairView):
    serializer_class = s.LoginSerializer


class RefreshView(PublicAuthMixin, TokenRefreshView):
    serializer_class = s.RefreshSerializer


class LogoutView(APIView):
    @extend_schema(request=s.RefreshInputSerializer, responses=s.DetailSerializer)
    def post(self, request):
        serializer = s.RefreshInputSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            token = RefreshToken(serializer.validated_data['refresh'])
            if str(token['user_id']) != str(request.user.pk):
                raise ValidationError({'refresh': 'Token does not belong to this account.'})
            token.blacklist()
        except TokenError:
            raise ValidationError({'refresh': 'Invalid or expired refresh token.'})
        return Response({'detail': 'Logged out.'})


class MeView(generics.RetrieveAPIView):
    serializer_class = s.UserSerializer

    def get_object(self):
        return User.objects.select_related('profile').prefetch_related('groups', 'qualifications').get(pk=self.request.user.pk)

    @extend_schema(request=s.IdentityUpdateSerializer, responses=s.UserSerializer)
    def patch(self, request):
        serializer = s.IdentityUpdateSerializer(request.user, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        user = services.update_identity(request.user, serializer.validated_data)
        return Response(s.UserSerializer(user).data)


class PreferencesView(APIView):
    @extend_schema(request=s.ProfileSerializer, responses=s.ProfileSerializer)
    def patch(self, request):
        serializer = s.ProfileSerializer(data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        profile = services.update_preferences(request.user, serializer.validated_data)
        return Response(s.ProfileSerializer(profile).data)


class QualificationListView(generics.ListCreateAPIView):
    serializer_class = s.QualificationSerializer

    def get_queryset(self):
        return Qualification.objects.filter(owner=self.request.user)


class QualificationDetailView(generics.RetrieveUpdateDestroyAPIView):
    serializer_class = s.QualificationSerializer
    http_method_names = ['get', 'patch', 'delete', 'head', 'options']

    def get_queryset(self):
        return Qualification.objects.filter(owner=self.request.user)

    def perform_destroy(self, instance):
        from .profiles import delete_qualification
        delete_qualification(self.request.user, instance)


class ProfileCompletenessView(APIView):
    serializer_class = s.CompletenessSerializer

    def get(self, request):
        from .profiles import completeness
        return Response(completeness(request.user))


class OnboardingView(APIView):
    @extend_schema(request=None, responses=s.ProfileSerializer)
    def post(self, request):
        return Response(s.ProfileSerializer(services.complete_onboarding(request.user)).data)


class VerificationRequestView(APIView):
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = 'auth'

    @extend_schema(request=s.VerificationRequestSerializer, responses=s.DetailSerializer)
    def post(self, request):
        serializer = s.VerificationRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        services.issue_account_token(request.user, serializer.validated_data['channel'])
        return Response({'detail': 'Verification sent.'}, status=status.HTTP_202_ACCEPTED)


class VerificationConfirmView(PublicAuthMixin, APIView):
    @extend_schema(request=s.VerificationConfirmSerializer, responses=s.DetailSerializer)
    def post(self, request):
        serializer = s.VerificationConfirmSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        services.consume_account_token(serializer.validated_data['token'], serializer.validated_data['channel'])
        return Response({'detail': 'Verification completed.'})


class ForgotPasswordView(PublicAuthMixin, APIView):
    @extend_schema(request=s.EmailInputSerializer, responses=s.DetailSerializer)
    def post(self, request):
        serializer = s.EmailInputSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user = User.objects.filter(email__iexact=serializer.validated_data['email'], is_active=True, status='active').first()
        if user:
            try:
                services.issue_account_token(user, 'reset')
            except services.DeliveryUnavailable:
                # Do not disclose which emails exist when the delivery service is down.
                pass
        return Response({'detail': 'If the account is eligible, reset instructions have been sent.'}, status=202)


class ResetPasswordView(PublicAuthMixin, APIView):
    @extend_schema(request=s.PasswordResetSerializer, responses=s.DetailSerializer)
    def post(self, request):
        serializer = s.PasswordResetSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        services.consume_account_token(
            serializer.validated_data['token'],
            'reset',
            serializer.validated_data['password'],
            email=serializer.validated_data.get('email'),
        )
        return Response({'detail': 'Password reset completed.'})


class StudentQuerysetMixin:
    def get_queryset(self):
        return (
            User.objects.filter(is_superuser=False, is_staff=False, groups__name='student')
            .exclude(groups__name__in=['admin', 'content_reviewer'])
            .select_related('profile').prefetch_related('groups', 'qualifications').order_by('-date_joined', 'pk')
        )


class StudentListView(StudentQuerysetMixin, generics.ListCreateAPIView):
    permission_classes = [IsAcademyAdmin]
    serializer_class = s.UserSerializer

    @extend_schema(request=s.RegistrationSerializer, responses=s.UserSerializer)
    def create(self, request, *args, **kwargs):
        serializer = s.RegistrationSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user = serializer.save()
        return Response(s.UserSerializer(user).data, status=status.HTTP_201_CREATED)


class StudentDetailView(StudentQuerysetMixin, generics.GenericAPIView):
    permission_classes = [IsAcademyAdmin]
    serializer_class = s.StudentAdminUpdateSerializer

    @extend_schema(responses=s.UserSerializer)
    def get(self, request, pk):
        return Response(s.UserSerializer(self.get_object()).data)

    @extend_schema(request=s.StudentAdminUpdateSerializer, responses=s.UserSerializer)
    @transaction.atomic
    def patch(self, request, pk):
        user = self.get_object()
        serializer = self.get_serializer(user, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        values = serializer.validated_data.copy()
        profile_data = values.pop('profile', None)
        if values:
            user = services.update_identity(user, values)
        if profile_data is not None:
            services.update_preferences(user, profile_data)
        user = User.objects.select_related('profile').prefetch_related('groups').get(pk=user.pk)
        return Response(s.UserSerializer(user).data)

    @extend_schema(responses=s.UserSerializer)
    @transaction.atomic
    def delete(self, request, pk):
        user = services.set_account_status(self.get_object(), User.Status.INACTIVE)
        return Response(s.UserSerializer(user).data)


class StudentStatusView(StudentQuerysetMixin, generics.GenericAPIView):
    permission_classes = [IsAcademyAdmin]
    serializer_class = s.AccountStatusSerializer

    @extend_schema(responses=s.UserSerializer)
    @transaction.atomic
    def patch(self, request, pk):
        user = self.get_object()
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user = services.set_account_status(user, serializer.validated_data['status'])
        return Response(s.UserSerializer(user).data)

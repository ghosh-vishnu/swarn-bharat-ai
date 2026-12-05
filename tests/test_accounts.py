import hashlib
import re
import secrets
from datetime import timedelta

import pytest
from django.contrib.auth.models import Group
from django.core import mail
from django.core.cache import cache
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import AccountToken, User
from accounts.services import register_student

pytestmark = pytest.mark.django_db
PASSWORD = 'A-strong-study-password-25!'


@pytest.fixture(autouse=True)
def clear_cache():
    cache.clear()


@pytest.fixture
def client():
    return APIClient()


@pytest.fixture
def student():
    return register_student({'email': 'student@example.com', 'full_name': 'Student', 'password': PASSWORD})


def login(client, email='student@example.com', password=PASSWORD):
    response = client.post('/api/v1/auth/login', {'email': email, 'password': password})
    assert response.status_code == 200, response.data
    client.credentials(HTTP_AUTHORIZATION='Bearer ' + response.data['access'])
    return response.data


def delivered_token():
    return re.search(r'One-time token: (\S+)', mail.outbox[-1].body).group(1)


def delivered_reset_otp():
    return re.search(r'Your password reset OTP is: (\d{6})', mail.outbox[-1].body).group(1)


def finish_registration(client, response):
    assert response.status_code == 202, response.data
    otp = re.search(r'registration OTP is: (\d{6})', mail.outbox[-1].body).group(1)
    verified = client.post('/api/v1/auth/register/verify', {
        'registration_id': response.data['registration_id'], 'otp': otp,
    })
    assert verified.status_code == 201, verified.data
    return verified


def test_register_and_duplicate_email(client):
    payload = {'email': 'Student@Example.com', 'full_name': 'Student', 'password': PASSWORD,
               'is_superuser': True, 'is_staff': True}
    response = client.post('/api/v1/auth/register', payload)
    assert not User.objects.exists()
    response = finish_registration(client, response)
    user = User.objects.get()
    assert user.check_password(PASSWORD)
    assert not user.is_superuser and not user.is_staff
    assert user.groups.filter(name='student').exists()
    assert user.profile.preferred_language == 'en'
    assert 'password' not in response.data
    assert client.post('/api/v1/auth/register', payload).status_code == 400
    assert response.json()['success'] is True


def test_registration_and_self_service_profile_include_academic_fields(client):
    response = client.post('/api/v1/auth/register', {
        'email': 'profile@example.com',
        'full_name': 'Profile Student',
        'password': PASSWORD,
        'profile': {
            'institution': 'North University',
            'qualification': 'B.Tech',
            'course': 'Computer Science',
            'department': 'Engineering',
            'semester': '5',
            'academic_history': 'Diploma in computing, completed 2024.',
            'career_interests': 'Machine learning; data engineering.',
        },
    }, format='json')
    finish_registration(client, response)

    login(client, email='profile@example.com')
    profile = client.get('/api/v1/me').data['profile']
    assert profile['institution'] == 'North University'
    assert profile['department'] == 'Engineering'
    assert profile['semester'] == '5'
    assert profile['academic_history'] == 'Diploma in computing, completed 2024.'
    assert profile['career_interests'] == 'Machine learning; data engineering.'

    updated = client.patch('/api/v1/me/preferences', {
        'institution': 'Central University',
        'semester': '6',
        'career_interests': 'Applied AI',
    }, format='json')
    assert updated.status_code == 200, updated.data
    assert updated.data['institution'] == 'Central University'
    assert updated.data['semester'] == '6'
    assert updated.data['career_interests'] == 'Applied AI'
    too_long = client.patch('/api/v1/me/preferences', {
        'academic_history': 'x' * 4001,
    }, format='json')
    assert too_long.status_code == 400


def test_weak_password_and_mobile_validation(client):
    payload = {'email': 'new@example.com', 'full_name': 'New', 'password': '123'}
    assert client.post('/api/v1/auth/register', payload).status_code == 400
    payload['password'] = 'Xy!47'
    assert client.post('/api/v1/auth/register', payload).status_code == 400
    payload.update(password=PASSWORD, mobile='123456')
    assert client.post('/api/v1/auth/register', payload).status_code == 400


def test_login_refresh_logout_and_isolation(client, student):
    assert client.get('/api/v1/me').status_code == 401
    tokens = login(client, email='STUDENT@EXAMPLE.COM')
    me = client.get('/api/v1/me').data
    assert me['email'] == student.email
    assert me['is_admin'] is False
    refreshed = client.post('/api/v1/auth/refresh', {'refresh': tokens['refresh']})
    assert refreshed.status_code == 200
    assert client.post('/api/v1/auth/refresh', {'refresh': tokens['refresh']}).status_code == 401
    other = register_student({'email': 'other@example.com', 'full_name': 'Other', 'password': PASSWORD})
    other_client = APIClient()
    other_tokens = login(other_client, other.email)
    assert client.post('/api/v1/auth/logout', {'refresh': other_tokens['refresh']}).status_code == 400
    assert client.post('/api/v1/auth/logout', {'refresh': refreshed.data['refresh']}).status_code == 200
    assert client.post('/api/v1/auth/refresh', {'refresh': refreshed.data['refresh']}).status_code == 401


def test_me_identifies_admin_group(client, student):
    student.groups.add(Group.objects.get_or_create(name='admin')[0])
    login(client)
    assert client.get('/api/v1/me').data['is_admin'] is True


def test_onboarding(client, student):
    login(client)
    assert client.post('/api/v1/me/onboarding/complete').status_code == 400
    response = client.patch('/api/v1/me/preferences', {
        'qualification': 'BCA', 'course': 'AI', 'learning_goal': 'Build AI applications',
        'preferred_language': 'hinglish', 'onboarding_completed': True,
    }, format='json')
    assert response.status_code == 200
    assert response.data['onboarding_completed'] is False
    assert client.post('/api/v1/me/onboarding/complete').data['onboarding_completed'] is True
    assert client.patch('/api/v1/me/preferences', {'preferred_language': 'invalid'}).status_code == 400
    assert client.patch('/api/v1/me/preferences', {'course': ''}).data['onboarding_completed'] is False


def test_email_verification_expiry_and_replay(client, student):
    login(client)
    url = '/api/v1/auth/verification/'
    assert client.post(url + 'request', {'channel': 'email'}).status_code == 202
    token = delivered_token()
    assert AccountToken.objects.get().digest != token
    data = {'channel': 'email', 'token': token}
    assert client.post(url + 'confirm', data).status_code == 200
    student.refresh_from_db()
    assert student.email_verified
    assert client.post(url + 'confirm', data).status_code == 400
    client.post(url + 'request', {'channel': 'email'})
    token = delivered_token()
    AccountToken.objects.filter(consumed_at=None).update(expires_at=timezone.now() - timedelta(seconds=1))
    assert client.post(url + 'confirm', {'channel': 'email', 'token': token}).status_code == 400


def test_password_reset_revokes_all_tokens(client, student):
    tokens = login(client)
    response = client.post('/api/v1/auth/password/forgot', {'email': student.email})
    assert response.status_code == 202
    otp = delivered_reset_otp()
    assert client.post('/api/v1/auth/password/reset', {
        'email': student.email, 'token': otp, 'password': '123',
    }).status_code == 400
    new_password = 'Changed-strong-study-password-26!'
    reset_payload = {'email': student.email.upper(), 'token': otp, 'password': new_password}
    assert client.post('/api/v1/auth/password/reset', reset_payload).status_code == 200
    assert client.get('/api/v1/me').status_code == 401
    assert client.post('/api/v1/auth/refresh', {'refresh': tokens['refresh']}).status_code == 401
    assert client.post('/api/v1/auth/password/reset', reset_payload).status_code == 400
    login(client, password=new_password)


def test_reset_otp_expires_and_is_locked_after_five_wrong_attempts(client, student):
    client.post('/api/v1/auth/password/forgot', {'email': student.email})
    otp = delivered_reset_otp()
    record = AccountToken.objects.get(user=student, purpose='reset')
    assert len(otp) == 6 and otp.isdigit()
    assert record.digest != hashlib.sha256(otp.encode()).hexdigest()

    wrong_otp = '000000' if otp != '000000' else '000001'
    payload = {'email': student.email, 'token': wrong_otp, 'password': 'Changed-strong-study-password-26!'}
    for _ in range(5):
        assert client.post('/api/v1/auth/password/reset', payload).status_code == 400
    record.refresh_from_db()
    assert record.failed_attempts == 5
    assert record.consumed_at is not None
    assert client.post('/api/v1/auth/password/reset', {
        **payload, 'token': otp,
    }).status_code == 400


def test_reset_otp_expires(client, student):
    client.post('/api/v1/auth/password/forgot', {'email': student.email})
    otp = delivered_reset_otp()
    AccountToken.objects.filter(user=student, purpose='reset').update(
        expires_at=timezone.now() - timedelta(seconds=1)
    )
    response = client.post('/api/v1/auth/password/reset', {
        'email': student.email.upper(),
        'token': otp,
        'password': 'Changed-strong-study-password-26!',
    })
    assert response.status_code == 400
    assert response.data['token'] == 'Invalid or expired reset code.'


def test_password_reset_accepts_legacy_opaque_token(client, student):
    token = secrets.token_urlsafe(32)
    AccountToken.objects.create(
        user=student,
        purpose='reset',
        digest=hashlib.sha256(token.encode()).hexdigest(),
        destination=student.email,
        expires_at=timezone.now() + timedelta(minutes=10),
    )
    response = client.post('/api/v1/auth/password/reset', {
        'token': token,
        'password': 'Changed-strong-study-password-26!',
    })
    assert response.status_code == 200


def test_reset_does_not_disclose_account_existence(client, student):
    a = client.post('/api/v1/auth/password/forgot', {'email': student.email})
    b = client.post('/api/v1/auth/password/forgot', {'email': 'unknown@example.com'})
    assert a.data == b.data
    assert a.status_code == b.status_code == 202
    assert len(mail.outbox) == 1


def test_admin_suspension_rejects_existing_tokens(client, student):
    tokens = login(client)
    assert client.get('/api/v1/admin/students').status_code == 403
    admin = register_student({'email': 'admin@example.com', 'full_name': 'Admin', 'password': PASSWORD})
    admin.groups.add(Group.objects.create(name='admin'))
    admin_client = APIClient()
    login(admin_client, admin.email)
    assert admin_client.get('/api/v1/admin/students').status_code == 200
    url = f'/api/v1/admin/students/{student.pk}/status'
    assert admin_client.patch(url, {'status': 'suspended'}).status_code == 200
    assert client.get('/api/v1/me').status_code == 401
    assert client.post('/api/v1/auth/refresh', {'refresh': tokens['refresh']}).status_code == 401
    assert client.post('/api/v1/auth/login', {'email': student.email, 'password': PASSWORD}).status_code == 401
    assert admin_client.patch(url, {'status': 'active'}).status_code == 200
    assert client.get('/api/v1/me').status_code == 401
    assert client.post('/api/v1/auth/refresh', {'refresh': tokens['refresh']}).status_code == 401
    login(client)


def test_admin_student_crud_uses_soft_deactivation(client):
    regular = register_student({'email': 'regular@example.com', 'full_name': 'Regular', 'password': PASSWORD})
    login(client, regular.email)
    assert client.post('/api/v1/admin/students', {}, format='json').status_code == 403

    admin = register_student({'email': 'crud-admin@example.com', 'full_name': 'Admin', 'password': PASSWORD})
    admin.groups.add(Group.objects.get_or_create(name='admin')[0])
    admin_client = APIClient()
    login(admin_client, admin.email)

    created = admin_client.post('/api/v1/admin/students', {
        'email': 'managed@example.com',
        'full_name': 'Managed Student',
        'password': 'Managed-strong-study-password-26!',
        'mobile': '+919876543210',
        'profile': {
            'institution': 'North University',
            'department': 'Engineering',
            'course': 'Computer Science',
            'semester': '3',
        },
    }, format='json')
    assert created.status_code == 201, created.data
    student_id = created.data['id']
    assert created.data['email'] == 'managed@example.com'
    assert 'password' not in created.data
    managed_profile = User.objects.get(pk=student_id).profile
    assert managed_profile.institution == 'North University'
    assert managed_profile.semester == '3'

    detail = admin_client.get(f'/api/v1/admin/students/{student_id}')
    assert detail.status_code == 200
    assert detail.data['profile']['institution'] == 'North University'
    assert 'password' not in detail.data and 'token_version' not in detail.data
    assert client.get(f'/api/v1/admin/students/{student_id}').status_code == 403

    updated = admin_client.patch(f'/api/v1/admin/students/{student_id}', {
        'full_name': 'Updated Student',
        'mobile': '+919876543211',
        'profile': {
            'institution': 'Central University',
            'semester': '4',
            'career_interests': 'Robotics',
        },
    }, format='json')
    assert updated.status_code == 200, updated.data
    assert updated.data['full_name'] == 'Updated Student'
    assert updated.data['mobile'] == '+919876543211'
    assert updated.data['profile']['institution'] == 'Central University'
    assert updated.data['profile']['semester'] == '4'
    assert updated.data['profile']['career_interests'] == 'Robotics'

    deactivated = admin_client.delete(f'/api/v1/admin/students/{student_id}')
    assert deactivated.status_code == 200
    managed = User.objects.get(pk=student_id)
    assert managed.status == User.Status.INACTIVE and not managed.is_active

    restored = admin_client.patch(f'/api/v1/admin/students/{student_id}/status', {
        'status': 'active',
    }, format='json')
    assert restored.status_code == 200
    managed.refresh_from_db()
    assert managed.status == User.Status.ACTIVE and managed.is_active


@pytest.mark.parametrize('privilege', ['admin', 'content_reviewer', 'staff', 'superuser'])
def test_student_admin_endpoints_exclude_privileged_accounts(client, student, privilege):
    admin = register_student({'email': 'admin@example.com', 'full_name': 'Admin', 'password': PASSWORD})
    admin.groups.add(Group.objects.get_or_create(name='admin')[0])
    if privilege in ('staff', 'superuser'):
        setattr(student, 'is_' + privilege, True)
        student.save()
    else:
        student.groups.add(Group.objects.get_or_create(name=privilege)[0])
    login(client, admin.email)
    listing = client.get('/api/v1/admin/students')
    assert listing.status_code == 200
    assert str(student.pk) not in {str(row['id']) for row in listing.data['results']}
    url = f'/api/v1/admin/students/{student.pk}'
    assert client.get(url).status_code == 404
    assert client.patch(url, {'full_name': 'Changed'}).status_code == 404
    assert client.delete(url).status_code == 404
    assert client.patch(url + '/status', {'status': 'suspended'}).status_code == 404
    student.refresh_from_db()
    assert student.full_name == 'Student' and student.status == User.Status.ACTIVE


def test_admin_nested_updates_are_atomic_and_delete_revokes_sessions(client, student):
    admin = register_student({'email': 'admin@example.com', 'full_name': 'Admin', 'password': PASSWORD,
                              'mobile': '+919876543210'})
    admin.groups.add(Group.objects.get_or_create(name='admin')[0])
    login(client, admin.email)
    student_client = APIClient()
    tokens = login(student_client)
    url = f'/api/v1/admin/students/{student.pk}'
    for changes in (
        {'full_name': 'Changed', 'profile': {'institution': 'x' * 201}},
        {'mobile': admin.mobile, 'profile': {'institution': 'Should not persist'}},
    ):
        response = client.patch(url, changes, format='json')
        assert response.status_code == 400, response.data
        student.refresh_from_db()
        assert student.full_name == 'Student' and student.mobile is None
        assert student.profile.institution == ''
    assert client.delete(url).status_code == 200
    assert student_client.get('/api/v1/me').status_code == 401
    assert student_client.post('/api/v1/auth/refresh', {'refresh': tokens['refresh']}).status_code == 401
    assert client.get(url).data['status'] == 'inactive'
    assert client.patch(url + '/status', {'status': 'active'}).status_code == 200
    assert student_client.get('/api/v1/me').status_code == 401
    login(student_client)


def test_student_detail_requires_authentication_and_unknown_student_is_404(client, student):
    assert client.get(f'/api/v1/admin/students/{student.pk}').status_code == 401
    student.groups.add(Group.objects.get_or_create(name='admin')[0])
    login(client)
    assert client.get('/api/v1/admin/students/00000000-0000-0000-0000-000000000000').status_code == 404


def test_sms_adapter_and_missing_configuration(client, student, settings):
    login(client)
    assert client.post('/api/v1/auth/verification/request', {'channel': 'mobile'}).status_code == 400
    student.mobile = '+919876543210'
    student.save()
    settings.SMS_BACKEND = 'tests.test_accounts.capture_sms'
    assert client.post('/api/v1/auth/verification/request', {'channel': 'mobile'}).status_code == 202
    token = SMS_MESSAGES[-1][1]
    assert client.post('/api/v1/auth/verification/confirm', {'channel': 'mobile', 'token': token}).status_code == 200
    student.refresh_from_db()
    assert student.mobile_verified


SMS_MESSAGES = []


def capture_sms(destination, token):
    SMS_MESSAGES.append((destination, token))


def test_auth_throttling(client):
    for _ in range(20):
        assert client.post('/api/v1/auth/login', {'email': 'a@example.com', 'password': 'invalid'}).status_code == 401
    assert client.post('/api/v1/auth/login', {'email': 'a@example.com', 'password': 'invalid'}).status_code == 429


def test_error_envelope(client):
    response = client.get('/api/v1/me')
    assert response.json()['success'] is False
    assert response.json()['data'] is None
    assert 'detail' in response.json()['errors']


def test_openapi_matches_transport_and_auth(client):
    response = client.get('/api/v1/schema', HTTP_ACCEPT='application/vnd.oai.openapi+json')
    assert response.status_code == 200
    schema = response.data
    assert schema['components']['securitySchemes']['jwtAuth']['scheme'] == 'bearer'
    me = schema['paths']['/api/v1/me']['get']
    assert me['security'] == [{'jwtAuth': []}]
    properties = me['responses']['200']['content']['application/json']['schema']['properties']
    assert set(properties) == {'success', 'data', 'errors'}
    detail = schema['paths']['/api/v1/admin/students/{id}']['get']
    assert detail['security'] == [{'jwtAuth': []}]
    assert schema['components']['schemas']['User']['properties']['is_admin']['type'] == 'boolean'


def test_role_bootstrap_and_admin_password_hashing():
    from django.core.management import call_command

    from accounts.admin import AcademyUserCreationForm
    call_command('bootstrap_roles')
    call_command('bootstrap_roles')
    assert Group.objects.filter(name__in=['student', 'content_reviewer', 'admin']).count() == 3
    form = AcademyUserCreationForm(data={
        'email': 'staff@example.com', 'full_name': 'Staff',
        'password1': PASSWORD, 'password2': PASSWORD,
    })
    assert form.is_valid(), form.errors
    assert form.save().check_password(PASSWORD)


def test_identity_update_reverification_and_ownership(client, student):
    login(client)
    student.mobile = '+919876543210'
    student.mobile_verified = True
    student.save()
    response = client.patch('/api/v1/me', {
        'full_name': 'Updated Name', 'mobile': '+919876543211',
        'is_superuser': True, 'email_verified': True, 'status': 'suspended',
    })
    assert response.status_code == 200
    student.refresh_from_db()
    assert student.full_name == 'Updated Name'
    assert student.mobile_verified is False
    assert student.email_verified is False
    assert student.is_superuser is False and student.status == 'active'


def test_empty_mobile_is_nullable_for_multiple_students(client):
    for email in ['one@example.com', 'two@example.com']:
        response = client.post('/api/v1/auth/register', {
            'email': email, 'full_name': 'Student', 'password': PASSWORD, 'mobile': '',
        })
        finish_registration(client, response)
    assert User.objects.filter(mobile__isnull=True).count() == 2


def test_manager_created_users_have_profiles():
    user = User.objects.create_superuser('super@example.com', PASSWORD, full_name='Super Admin')
    assert user.profile.user_id == user.pk


def test_blank_mobile_update_and_duplicate_contact(client, student):
    other = register_student({'email': 'other@example.com', 'full_name': 'Other', 'password': PASSWORD, 'mobile': '+919876543210'})
    login(client)
    assert client.patch('/api/v1/me', {'mobile': other.mobile}).status_code == 400
    assert client.patch('/api/v1/me', {'mobile': ''}).status_code == 200
    student.refresh_from_db()
    assert student.mobile is None


def test_reviewer_cannot_manage_student_accounts(client, student):
    from django.test import RequestFactory

    from common.permissions import IsContentReviewer
    student.groups.add(Group.objects.create(name='content_reviewer'))
    login(client)
    assert client.get('/api/v1/admin/students').status_code == 403
    assert client.patch(f'/api/v1/admin/students/{student.pk}/status', {'status': 'suspended'}).status_code == 403
    request = RequestFactory().get('/')
    request.user = student
    assert IsContentReviewer().has_permission(request, None)


def test_delivery_failure_is_controlled_and_rolls_back(client, student, monkeypatch, caplog):
    login(client)
    client.post('/api/v1/auth/verification/request', {'channel': 'email'})
    old = AccountToken.objects.get()

    def fail(*args, **kwargs):
        raise OSError('private SMTP failure details')

    monkeypatch.setattr('accounts.services.send_mail', fail)
    response = client.post('/api/v1/auth/verification/request', {'channel': 'email'})
    assert response.status_code == 503
    assert 'private SMTP' not in str(response.data)
    assert 'OSError' in caplog.text
    assert 'private SMTP failure details' not in caplog.text
    assert AccountToken.objects.count() == 1
    old.refresh_from_db()
    assert old.consumed_at is None
    a = client.post('/api/v1/auth/password/forgot', {'email': student.email})
    b = client.post('/api/v1/auth/password/forgot', {'email': 'unknown@example.com'})
    assert a.status_code == b.status_code == 202 and a.data == b.data


def test_changed_contact_invalidates_old_verification(client, student):
    login(client)
    client.post('/api/v1/auth/verification/request', {'channel': 'email'})
    token = delivered_token()
    student.email = 'changed@example.com'
    student.save()
    response = client.post('/api/v1/auth/verification/confirm', {'channel': 'email', 'token': token})
    assert response.status_code == 400


def test_local_delivery_backends(client, student, settings, capsys):
    settings.DEBUG = True
    settings.EMAIL_BACKEND = 'django.core.mail.backends.console.EmailBackend'
    settings.SMS_BACKEND = 'accounts.delivery.console_sms'
    student.mobile = '+919876543210'
    student.save()
    login(client)
    for channel in ('email', 'mobile'):
        response = client.post('/api/v1/auth/verification/request', {'channel': channel})
        assert response.status_code == 202
        token = re.search(r'One-time token: (\S+)', capsys.readouterr().out).group(1)
        assert client.post('/api/v1/auth/verification/confirm', {'channel': channel, 'token': token}).status_code == 200


def test_staff_admin_cannot_elevate_privileges(student):
    from django.contrib.admin.sites import AdminSite
    from django.test import RequestFactory

    from accounts.admin import AcademyUserAdmin
    admin = register_student({'email': 'staff@example.com', 'full_name': 'Staff', 'password': PASSWORD})
    admin.is_staff = True
    admin.save()
    admin.groups.add(Group.objects.create(name='admin'))
    request = RequestFactory().get('/admin/')
    request.user = admin
    model_admin = AcademyUserAdmin(User, AdminSite())
    fields = model_admin.get_readonly_fields(request, student)
    assert {'is_staff', 'is_superuser', 'groups', 'user_permissions'}.issubset(fields)
    assert not model_admin.has_add_permission(request)
    assert not model_admin.has_delete_permission(request, student)
    assert not model_admin.get_queryset(request).filter(pk=admin.pk).exists()


def test_registration_otp_attempt_limit_expiry_resend_and_replay(client, settings, monkeypatch):
    from accounts.models import PendingRegistration
    payload = {'email': 'otp@example.com', 'full_name': 'OTP Student', 'password': PASSWORD}
    started = client.post('/api/v1/auth/register', payload)
    assert started.status_code == 202
    pending = PendingRegistration.objects.get()
    assert pending.password_hash != PASSWORD and PASSWORD not in mail.outbox[-1].body
    assert client.post('/api/v1/auth/login', {'email': payload['email'], 'password': PASSWORD}).status_code == 401
    assert client.post('/api/v1/auth/register', payload).status_code == 429
    otp = re.search(r'registration OTP is: (\d{6})', mail.outbox[-1].body).group(1)
    wrong = '000000' if otp != '000000' else '000001'
    body = {'registration_id': str(pending.pk), 'otp': wrong}
    for _ in range(5):
        assert client.post('/api/v1/auth/register/verify', body).status_code == 400
    pending.refresh_from_db()
    assert pending.failed_attempts == 5
    body['otp'] = otp
    assert client.post('/api/v1/auth/register/verify', body).status_code == 400
    PendingRegistration.objects.filter(pk=pending.pk).update(sent_at=timezone.now()-timedelta(minutes=2))
    started = client.post('/api/v1/auth/register', payload)
    PendingRegistration.objects.filter(pk=pending.pk).update(expires_at=timezone.now()-timedelta(seconds=1))
    assert client.post('/api/v1/auth/register/verify', body).status_code == 400
    PendingRegistration.objects.filter(pk=pending.pk).update(sent_at=timezone.now()-timedelta(minutes=2))
    started = client.post('/api/v1/auth/register', payload)
    verified = finish_registration(client, started)
    assert verified.data['email_verified'] is True
    pending.refresh_from_db()
    assert pending.password_hash == '' and pending.profile == {}
    body['otp'] = re.search(r'registration OTP is: (\d{6})', mail.outbox[-1].body).group(1)
    assert client.post('/api/v1/auth/register/verify', body).status_code == 400
    assert User.objects.get(email=payload['email']).check_password(PASSWORD)


def test_registration_delivery_failure_creates_no_user_or_pending(client, monkeypatch):
    from accounts.models import PendingRegistration
    monkeypatch.setattr('accounts.registration.send_mail', lambda *args, **kwargs: 0)
    response = client.post('/api/v1/auth/register', {
        'email': 'failure@example.com', 'full_name': 'Failure Student', 'password': PASSWORD,
    })
    assert response.status_code == 503
    assert not User.objects.exists() and not PendingRegistration.objects.exists()

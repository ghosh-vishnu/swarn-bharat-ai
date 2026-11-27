from rest_framework.exceptions import AuthenticationFailed
from rest_framework_simplejwt.authentication import JWTAuthentication
from drf_spectacular.contrib.rest_framework_simplejwt import SimpleJWTScheme


class ActiveJWTAuthentication(JWTAuthentication):
    def get_user(self, validated_token):
        user = super().get_user(validated_token)
        if user.status != 'active':
            raise AuthenticationFailed('Account is not active.')
        if validated_token.get('token_version') != user.token_version:
            raise AuthenticationFailed('Session has been revoked. Log in again.')
        return user


class ActiveJWTScheme(SimpleJWTScheme):
    target_class = 'common.authentication.ActiveJWTAuthentication'

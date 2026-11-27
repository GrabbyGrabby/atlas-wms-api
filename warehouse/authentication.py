"""Versioned JWT authentication ensuring immediate revocation on role/password/access changes."""

from django.contrib.auth.models import AbstractBaseUser
from rest_framework_simplejwt.authentication import JWTAuthentication
from rest_framework_simplejwt.exceptions import AuthenticationFailed
from rest_framework_simplejwt.tokens import RefreshToken

from warehouse.models import UserProfile, UserRole


def get_or_create_profile(user: AbstractBaseUser) -> UserProfile:
    """Return user's profile, defaulting Django superusers to ADMIN if created outside API."""
    profile, _ = UserProfile.objects.get_or_create(
        user=user,
        defaults={
            "role": UserRole.ADMIN if getattr(user, "is_superuser", False) else UserRole.AUDITOR,
        },
    )
    return profile


def issue_tokens_for_user(user: AbstractBaseUser) -> dict[str, str]:
    """Mint access and refresh JWTs stamped with the user's current token_version."""
    profile = get_or_create_profile(user)
    refresh = RefreshToken.for_user(user)
    refresh["token_version"] = profile.token_version
    refresh["role"] = profile.role
    access = refresh.access_token
    access["token_version"] = profile.token_version
    access["role"] = profile.role
    return {
        "access": str(access),
        "refresh": str(refresh),
    }


class VersionedJWTAuthentication(JWTAuthentication):
    """Rejects tokens belonging to inactive users or superseded token_version epochs."""

    def get_user(self, validated_token):
        user = super().get_user(validated_token)
        if not user.is_active:
            raise AuthenticationFailed(
                "Account access has been revoked or deactivated.",
                code="account_inactive",
            )
        profile = get_or_create_profile(user)
        token_version = validated_token.get("token_version")
        if token_version != profile.token_version:
            raise AuthenticationFailed(
                "Session is no longer valid. Please sign in again.",
                code="token_revoked",
            )
        return user

"""Backend RBAC permission classes reflecting brief role matrix."""

from rest_framework.permissions import BasePermission

from warehouse.authentication import get_or_create_profile
from warehouse.models import UserRole


def get_user_role(user) -> str | None:
    if not user or not user.is_authenticated or not user.is_active:
        return None
    return get_or_create_profile(user).role


class HasWarehouseRole(BasePermission):
    """Base permission checking active user against allowed warehouse roles."""

    allowed_roles: tuple[str, ...] = ()
    message = "You do not have permission to perform this action."

    def has_permission(self, request, view) -> bool:
        role = get_user_role(request.user)
        return role in self.allowed_roles


class IsAdminRole(HasWarehouseRole):
    allowed_roles = (UserRole.ADMIN,)
    message = "Administrator access is required."


class IsAuditorOrAdmin(HasWarehouseRole):
    allowed_roles = (UserRole.AUDITOR, UserRole.ADMIN)
    message = "Auditor or Administrator access is required."


class IsTechnicianOrAdmin(HasWarehouseRole):
    allowed_roles = (UserRole.TECHNICIAN, UserRole.ADMIN)
    message = "Technician or Administrator access is required."

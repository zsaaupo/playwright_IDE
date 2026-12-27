from rest_framework.permissions import BasePermission


class IsVerifiedAccount(BasePermission):
    message = "Sign in with a verified account to continue."

    def has_permission(self, request, view):
        user = request.user
        return user.is_authenticated and user.is_active and user.email_verified_at is not None

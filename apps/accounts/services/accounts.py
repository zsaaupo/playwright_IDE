from django.contrib.auth import authenticate, login, logout, update_session_auth_hash
from django.contrib.auth.hashers import make_password
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from ..models import OTPVerification, User, UserPreference
from .otp import consume_code, issue_code, send_code

VERIFY_EMAIL = OTPVerification.Purpose.VERIFY_EMAIL
RESET_PASSWORD = OTPVerification.Purpose.RESET_PASSWORD
PENDING_SIGNUP = "pending_signup"


def locked_account(email):
    return User.objects.select_for_update().filter(email=email).first()


def is_pending(user):
    return (
        user is not None and not user.is_active
        and user.email_verified_at is None and not user.has_usable_password()
    )


def is_verified(user):
    return user is not None and user.is_active and user.email_verified_at is not None


def signup(request, *, email, password):
    candidate = User(email=email)
    try:
        validate_password(password, candidate)
    except ValidationError as error:
        raise ValidationError({"password": error.messages}) from error

    encoded_password = make_password(password)
    with transaction.atomic():
        user, _ = User.objects.select_for_update().get_or_create(
            email=email, defaults={"is_active": False, "password": make_password(None)}
        )
        delivery = issue_code(user, VERIFY_EMAIL) if is_pending(user) else None

    request.session[PENDING_SIGNUP] = {"email": email, "password_hash": encoded_password}
    send_code(delivery)


def resend_otp(request, *, email):
    if request.session.get(PENDING_SIGNUP, {}).get("email") != email:
        return
    with transaction.atomic():
        user = locked_account(email)
        delivery = issue_code(user, VERIFY_EMAIL) if is_pending(user) else None
    send_code(delivery)


def verify_otp(request, *, email, code):
    pending = request.session.get(PENDING_SIGNUP, {})
    if pending.get("email") != email:
        raise invalid_code()

    with transaction.atomic():
        user = locked_account(email)
        verified = is_pending(user) and consume_code(user, VERIFY_EMAIL, code)
        if verified:
            user.password = pending["password_hash"]
            user.email_verified_at = timezone.now()
            user.is_active = True
            user.save(update_fields=["password", "email_verified_at", "is_active"])

    if not verified:
        raise invalid_code()
    request.session.pop(PENDING_SIGNUP, None)


def login_account(request, *, email, password):
    user = authenticate(request, email=email, password=password)
    if user is None:
        raise ValidationError("The email or password is incorrect, or the account is unavailable.")
    login(request, user)
    return user


def logout_account(request):
    from apps.terminal.sessions import stop_login_terminals

    user_id = request.user.pk
    session_key = request.session.session_key
    logout(request)
    if user_id and session_key:
        stop_login_terminals(user_id, session_key)


def forgot_password(request, *, email):
    with transaction.atomic():
        user = locked_account(email)
        delivery = issue_code(user, RESET_PASSWORD) if is_verified(user) else None
    send_code(delivery)


def invalid_code():
    return ValidationError({"code": "The code is invalid, expired, or unavailable. Request another code."})


def set_new_password(user, password):
    try:
        validate_password(password, user)
    except ValidationError as error:
        raise ValidationError({"new_password": error.messages}) from error
    user.set_password(password)
    user.save(update_fields=["password"])


def reset_password(request, *, email, code, new_password):
    with transaction.atomic():
        user = locked_account(email)
        verified = is_verified(user) and consume_code(user, RESET_PASSWORD, code)
        if verified:
            set_new_password(user, new_password)

    if not verified:
        raise invalid_code()


def change_password(request, *, current_password, new_password):
    with transaction.atomic():
        user = User.objects.select_for_update().get(pk=request.user.pk)
        if not is_verified(user) or not user.check_password(current_password):
            raise ValidationError({"current_password": "The current password is incorrect."})
        set_new_password(user, new_password)
        OTPVerification.objects.filter(
            user=user, purpose=RESET_PASSWORD, consumed_at__isnull=True
        ).update(consumed_at=timezone.now())
    update_session_auth_hash(request, user)


@transaction.atomic
def update_profile(user, **values):
    theme = values.pop("theme", None)
    if values:
        User.objects.filter(pk=user.pk).update(**values)
        for field, value in values.items():
            setattr(user, field, value)
    if theme is not None:
        UserPreference.objects.update_or_create(user=user, defaults={"theme": theme})
        user.refresh_from_db()
    return user

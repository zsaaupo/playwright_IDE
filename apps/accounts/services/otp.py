from datetime import timedelta
from secrets import randbelow

from django.conf import settings
from django.contrib.auth.hashers import check_password, make_password
from django.utils import timezone
from django.utils.crypto import salted_hmac

from apps.common.email import deliver_email

from ..models import OTPVerification


def code_material(challenge, code):
    value = f"{challenge.user_id}:{challenge.purpose}:{code}"
    return salted_hmac("eqa.accounts.otp", value, algorithm="sha256").hexdigest()


def issue_code(user, purpose):
    """Issue or refresh the challenge while the caller holds the user row lock."""
    now = timezone.now()
    challenge = OTPVerification.objects.filter(user=user, purpose=purpose).first()
    if challenge and challenge.updated_at + timedelta(seconds=settings.OTP_RESEND_SECONDS) > now:
        return None

    if challenge is None:
        challenge = OTPVerification(user=user, purpose=purpose)
    code = f"{randbelow(1_000_000):06d}"
    challenge.code_hash = make_password(code_material(challenge, code))
    challenge.expires_at = now + timedelta(seconds=settings.OTP_TTL_SECONDS)
    challenge.attempts = 0
    challenge.consumed_at = None
    challenge.save()
    return challenge, code


def send_code(delivery):
    if delivery is None:
        return

    challenge, code = delivery
    action = challenge.get_purpose_display().lower()
    minutes = settings.OTP_TTL_SECONDS // 60
    sent = deliver_email(
        f"eQA code to {action}",
        f"Your eQA code to {action} is {code}. It expires in {minutes} minutes.\n\n"
        "If you did not request this code, you can ignore this email.",
        challenge.user.email,
    )
    if not sent:
        OTPVerification.objects.filter(pk=challenge.pk, code_hash=challenge.code_hash).update(
            consumed_at=timezone.now()
        )


def consume_code(user, purpose, code):
    """Consume a matching code while the caller holds the user row lock."""
    challenge = OTPVerification.objects.filter(user=user, purpose=purpose).first()
    now = timezone.now()
    if (
        challenge is None
        or challenge.consumed_at is not None
        or challenge.expires_at <= now
        or challenge.attempts >= settings.OTP_MAX_ATTEMPTS
    ):
        return False

    if not check_password(code_material(challenge, code), challenge.code_hash):
        challenge.attempts += 1
        challenge.save(update_fields=["attempts"])
        return False

    challenge.consumed_at = now
    challenge.save(update_fields=["consumed_at"])
    return True

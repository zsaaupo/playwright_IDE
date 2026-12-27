import re

from django.core import mail
from django.utils import timezone

from apps.accounts.models import User

ACCOUNT_EMAIL = "tester@example.com"
ACCOUNT_PASSWORD = "Copper-river-81%fable"
NEW_PASSWORD = "Quartz-field-58%trail"


def create_verified_user(email=ACCOUNT_EMAIL, password=ACCOUNT_PASSWORD):
    return User.objects.create_user(email=email, password=password, email_verified_at=timezone.now())


def latest_code():
    match = re.search(r"\b[0-9]{6}\b", mail.outbox[-1].body)
    if match is None:
        raise AssertionError("The latest email does not contain a six-digit code.")
    return match.group()

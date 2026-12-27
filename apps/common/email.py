import logging
from smtplib import SMTPResponseException

from django.core.mail import EmailMessage

logger = logging.getLogger(__name__)


def deliver_email(subject, body, recipient):
    try:
        sent = EmailMessage(subject, body, to=[recipient]).send() == 1
    except SMTPResponseException as error:
        logger.warning("Account email delivery failed (%s, SMTP %s)", type(error).__name__, error.smtp_code)
        return False
    except OSError as error:
        logger.warning("Account email delivery failed (%s)", type(error).__name__)
        return False
    if not sent:
        logger.warning("Account email backend did not accept the message")
    return sent

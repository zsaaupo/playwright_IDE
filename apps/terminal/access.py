import ctypes
import os
import re
from secrets import token_urlsafe
from urllib.parse import urlsplit

from django.conf import settings
from django.core.cache import cache

from .operator import OperatorSettingError, configured_operator_id

LOCAL_HOSTS = {"127.0.0.1", "::1", "localhost"}
FORWARDED_HEADERS = {b"forwarded", b"x-forwarded-for", b"x-forwarded-host", b"x-forwarded-proto", b"x-real-ip"}
FORWARDED_HTTP_HEADERS = {
    "HTTP_" + header.decode().upper().replace("-", "_") for header in FORWARDED_HEADERS
}
TICKET_LIFETIME = 30
TICKET_PATTERN = re.compile(r"[A-Za-z0-9_-]{43}")


def normalized_local_origin(value):
    try:
        origin = urlsplit(value.strip())
        port = origin.port
    except ValueError:
        return ""
    if (
        origin.scheme not in {"http", "https"} or origin.hostname not in LOCAL_HOSTS
        or origin.username is not None or origin.password is not None or port == 0
        or origin.path not in {"", "/"} or origin.query or origin.fragment
    ):
        return ""
    host = f"[{origin.hostname}]" if origin.hostname == "::1" else origin.hostname
    default_port = 443 if origin.scheme == "https" else 80
    authority = f"{host}:{port}" if port not in {None, default_port} else host
    return f"{origin.scheme}://{authority}"


def local_origin():
    return normalized_local_origin(settings.TERMINAL_ORIGIN)


def native_terminal_allowed(user, *, operator_id=None):
    if not (
        settings.DEBUG and settings.TERMINAL_ENABLED and os.name == "nt" and local_origin()
        and settings.TERMINAL_BACKEND in {"native", "podman"}
        and user.is_authenticated and user.is_active and user.email_verified_at is not None
    ):
        return False
    # A host shell can read the server's database and encryption key. Restrict it
    # to the trusted Windows operator, including on reconnect and periodic checks.
    if (
        settings.TERMINAL_BACKEND == "native" and settings.AI_ENCRYPTION_KEY
        and str(user.pk) != (settings.TERMINAL_OWNER_ID if operator_id is None else operator_id)
    ):
        return False
    return not ctypes.windll.shell32.IsUserAnAdmin()


def terminal_allowed(user):
    if settings.TERMINAL_BACKEND == "native" and settings.AI_ENCRYPTION_KEY and user.is_authenticated:
        try:
            operator_id = configured_operator_id()
        except OperatorSettingError:
            return False
        return native_terminal_allowed(user, operator_id=operator_id)
    return native_terminal_allowed(user)


def local_http_request(request):
    origin = local_origin()
    return (
        bool(origin) and request.META.get("REMOTE_ADDR") in {"127.0.0.1", "::1"}
        and not FORWARDED_HTTP_HEADERS.intersection(request.META)
        and normalized_local_origin(request.build_absolute_uri("/")) == origin
    )


def local_websocket(scope):
    peer, *_ = scope.get("client") or (None,)
    return peer in {"127.0.0.1", "::1"} and not any(
        header.lower() in FORWARDED_HEADERS for header, _ in scope.get("headers", ())
    )


def issue_ticket(user_id, project_id, session_key):
    ticket = token_urlsafe(32)
    cache.set(f"terminal:ticket:{ticket}", (user_id, str(project_id), session_key), timeout=TICKET_LIFETIME)
    return ticket


def claim_ticket(ticket, user_id, project_id, session_key):
    if not TICKET_PATTERN.fullmatch(ticket):
        return False
    key = f"terminal:ticket:{ticket}"
    if cache.get(key) != (user_id, str(project_id), session_key):
        return False
    if not cache.add(f"{key}:claimed", True, timeout=TICKET_LIFETIME):
        return False
    cache.delete(key)
    return True

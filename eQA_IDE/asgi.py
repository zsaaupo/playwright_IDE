"""ASGI entry point for Django HTTP and the authenticated local terminal."""

import os

from channels.auth import AuthMiddlewareStack
from channels.routing import ProtocolTypeRouter, URLRouter
from channels.security.websocket import OriginValidator
from django.core.asgi import get_asgi_application

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "eQA_IDE.settings")

django_application = get_asgi_application()

from apps.terminal.access import local_origin  # noqa: E402
from apps.terminal.routing import websocket_urlpatterns  # noqa: E402
from apps.targets.upload_limit import guard_upload_storage  # noqa: E402

origin = local_origin()
application = ProtocolTypeRouter({
    "http": guard_upload_storage(django_application),
    "websocket": OriginValidator(
        AuthMiddlewareStack(URLRouter(websocket_urlpatterns)), [origin] if origin else []
    ),
})

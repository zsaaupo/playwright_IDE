from django.urls import path

from .consumers import LocalTerminalConsumer

websocket_urlpatterns = [
    path("ws/projects/<uuid:project_id>/terminal/", LocalTerminalConsumer.as_asgi()),
]

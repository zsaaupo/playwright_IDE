from django.urls import path

from .views import ConversationAPI, ConversationsAPI, GenerateAPI, ReviewAPI

app_name = "assistant"

urlpatterns = [
    path("", ConversationsAPI.as_view(), name="conversations"),
    path("<uuid:conversation_id>/", ConversationAPI.as_view(), name="conversation"),
    path("<uuid:conversation_id>/generate/", GenerateAPI.as_view(), name="generate"),
    path("<uuid:conversation_id>/proposals/<uuid:proposal_id>/", ReviewAPI.as_view(), name="proposal"),
]

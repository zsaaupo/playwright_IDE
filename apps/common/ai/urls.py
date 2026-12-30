from django.urls import path

from .views import CompletionAPI, ConversationAPI, ConversationsAPI, GenerateAPI, QASetupAPI, ReviewAPI

app_name = "assistant"

urlpatterns = [
    path("complete/", CompletionAPI.as_view(), name="complete"),
    path("", ConversationsAPI.as_view(), name="conversations"),
    path("<uuid:conversation_id>/", ConversationAPI.as_view(), name="conversation"),
    path("<uuid:conversation_id>/generate/", GenerateAPI.as_view(), name="generate"),
    path("<uuid:conversation_id>/qa/<uuid:turn_id>/setup/", QASetupAPI.as_view(), name="qa-setup"),
    path("<uuid:conversation_id>/proposals/<uuid:proposal_id>/", ReviewAPI.as_view(), name="proposal"),
]

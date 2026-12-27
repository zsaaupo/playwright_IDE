import asyncio
import json
import logging

from channels.db import database_sync_to_async
from django.core.cache import cache
from django.http import Http404, StreamingHttpResponse
from django.utils.decorators import method_decorator
from django.views.decorators.cache import never_cache
from rest_framework import serializers
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.files.storage import MAX_PATH, WorkspaceProblem
from apps.files.view_api import FileAPIError, validated

from . import services
from .providers import PROVIDERS, ProviderProblem, available_models, stream_provider

logger = logging.getLogger(__name__)


class Attachment(serializers.Serializer):
    name = serializers.CharField(max_length=255)
    content = serializers.CharField(
        max_length=services.MAX_ATTACHMENT_BYTES, allow_blank=True, trim_whitespace=False,
    )


class Generation(serializers.Serializer):
    provider = serializers.ChoiceField(choices=tuple(PROVIDERS))
    model = serializers.CharField(max_length=120)
    message = serializers.CharField(max_length=8000)
    files = serializers.ListField(
        child=serializers.CharField(max_length=MAX_PATH), max_length=services.MAX_FILES, default=list,
    )
    attachments = Attachment(many=True, max_length=services.MAX_ATTACHMENTS, default=list)


class Decision(serializers.Serializer):
    decision = serializers.ChoiceField(choices=("apply", "reject"))


def operation(function, *args, **kwargs):
    try:
        return function(*args, **kwargs)
    except WorkspaceProblem as error:
        raise FileAPIError(error.code, str(error), error.status) from error
    except FileNotFoundError as error:
        raise FileAPIError("item_missing", "The conversation, workspace file or destination folder was not found.", 404) from error
    except FileExistsError as error:
        raise FileAPIError("edit_conflict", "A file already exists at the proposed path.", 409) from error
    except OSError as error:
        raise FileAPIError("assistant_storage", "Assistant storage is unavailable.", 503) from error


def event(kind, **fields):
    return json.dumps({"type": kind, **fields}, ensure_ascii=True) + "\n"


async def generate_events(user, project_id, conversation_id, prompt):
    lease = f"assistant:generate:{project_id}:{conversation_id}"
    if not await cache.aadd(lease, True, timeout=180):
        yield event("error", message="A response is already being generated for this conversation.")
        return
    chunks = []
    total = 0
    sent = 0
    marker = services.DELIMITER
    summary = ""
    seen_marker = False
    usage = {}
    try:
        yield event("activity", message="Waiting for the provider…")
        async with asyncio.timeout(120):
            async for kind, value in stream_provider(
                prompt["provider"], prompt["model"], prompt["instructions"], prompt["context"],
            ):
                if kind == "usage":
                    usage = value
                    continue
                total += len(value)
                if total > services.MAX_RESPONSE:
                    raise ProviderProblem("The response exceeded the proposal size limit.")
                chunks.append(value)
                if not seen_marker and len(summary) < 6000 + len(marker):
                    summary, delimiter, _ = (summary + value).partition(marker)
                    seen_marker = bool(delimiter)
                    stop = min(6000, len(summary) if seen_marker else max(0, len(summary) - len(marker)))
                    if stop > sent:
                        yield event("delta", text=summary[sent:stop])
                        sent = stop
                    if seen_marker:
                        yield event("activity", message="Receiving file proposals…")
        conversation = await database_sync_to_async(services.finish_prompt)(
            user, project_id, conversation_id, prompt, "".join(chunks), usage,
        )
        yield event("complete", conversation=conversation)
    except (ProviderProblem, WorkspaceProblem) as error:
        yield event("error", message=str(error))
    except TimeoutError:
        yield event("error", message="The provider request timed out.")
    except (OSError, Http404):
        yield event("error", message="The project or conversation became unavailable.")
    except Exception:
        logger.warning("Assistant generation failed unexpectedly", exc_info=False)
        yield event("error", message="The response could not be saved.")
    finally:
        await cache.adelete(lease)


@method_decorator(never_cache, name="dispatch")
class AssistantAPI(APIView):
    pass


class ConversationsAPI(AssistantAPI):
    def get(self, request, project_id):
        conversations = operation(services.list_conversations, request.user, project_id)
        return Response({
            "conversations": conversations,
            "providers": [
                {"id": key, "label": PROVIDERS[key], "models": models}
                for key, models in available_models().items()
            ],
        })

    def post(self, request, project_id):
        return Response(operation(services.create_conversation, request.user, project_id), status=201)


class ConversationAPI(AssistantAPI):
    def get(self, request, project_id, conversation_id):
        return Response(operation(services.get_conversation, request.user, project_id, conversation_id))

    def delete(self, request, project_id, conversation_id):
        operation(services.delete_conversation, request.user, project_id, conversation_id)
        return Response(status=204)


class GenerateAPI(AssistantAPI):
    throttle_scope = "assistant-generate"

    def post(self, request, project_id, conversation_id):
        data = validated(Generation, request.data)
        user = request.user
        prompt = operation(services.prepare_prompt, user, project_id, conversation_id, **data)
        response = StreamingHttpResponse(
            generate_events(user, project_id, conversation_id, prompt),
            content_type="application/x-ndjson; charset=utf-8",
        )
        response["X-Accel-Buffering"] = "no"
        return response


class ReviewAPI(AssistantAPI):
    def post(self, request, project_id, conversation_id, proposal_id):
        data = validated(Decision, request.data)
        proposal = operation(
            services.review_proposal, request.user, project_id, conversation_id, proposal_id, data["decision"],
        )
        return Response(proposal)

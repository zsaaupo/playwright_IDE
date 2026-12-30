import asyncio
import random
import time
from contextlib import aclosing
from email.utils import parsedate_to_datetime

from django.views.decorators.debug import sensitive_variables

from apps.common.ai.http import ConnectionUnavailable, event_stream, http_problem
from apps.common.ai.provider import Provider, ProviderProblem

from .drafts import GeminiDraftProtocol

# Even a short Helium reply can take roughly 150 seconds before the first token.
GEMINI_IDLE_SECONDS = 210
UNAVAILABLE_STATUS = (502, 503, 504)


class GeminiUnavailable(ProviderProblem):
    def __init__(self, message, retry_after=None):
        super().__init__(message)
        self.retry_after = retry_after


def retry_delay(header, attempt):
    delay = 2 ** attempt + random.random()
    if not header:
        return delay
    try:
        seconds = int(header) if header.isdecimal() else parsedate_to_datetime(header).timestamp() - time.time()
    except (ValueError, TypeError, OverflowError, OSError):
        return delay
    return max(seconds, delay)


@sensitive_variables()
def request_data(model, instructions, context, credential):
    return {"Authorization": f"Bearer {credential.token}"}, {
        "model": model, "stream": True, "max_tokens": 8192,
        **({"reasoning_effort": "low"} if model == "gemini-helium" else {}),
        "messages": [{"role": "system", "content": instructions}, {"role": "user", "content": context}],
    }


async def stream_once(model, instructions, context, credential):
    headers, body = request_data(model, instructions, context, credential)

    async def on_http_error(response):
        if response.status_code == 429:
            return ProviderProblem(
                f"Gemini {model} returned HTTP 429. Check this model's quota in Google AI Studio, "
                "wait for the limit to reset, or select another available model."
            )
        if response.status_code in UNAVAILABLE_STATUS:
            return GeminiUnavailable(
                f"Gemini is temporarily unavailable (HTTP {response.status_code}). Try again later.",
                response.headers.get("Retry-After"),
            )
        return await http_problem(response)

    usage = {}
    stop_reason = None
    async with event_stream(
        "gemini", "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions",
        headers, body, on_http_error, read_timeout=GEMINI_IDLE_SECONDS,
    ) as events:
        async for event in events:
            if error := event.get("error"):
                if isinstance(error, dict) and error.get("code") in UNAVAILABLE_STATUS:
                    raise GeminiUnavailable("Gemini is temporarily unavailable. Try again later.")
                raise ProviderProblem("Gemini could not complete this request.")
            if counts := event.get("usage"):
                usage = {"input_tokens": counts.get("prompt_tokens"), "output_tokens": counts.get("completion_tokens")}
            for choice in event.get("choices") or []:
                if content := (choice.get("delta") or {}).get("content"):
                    if not isinstance(content, str):
                        raise ProviderProblem("Gemini sent an unsupported response format.")
                    yield "delta", content
                stop_reason = choice.get("finish_reason") or stop_reason
            if stop_reason == "length":
                raise ProviderProblem("Gemini reached its output limit. Ask for a smaller change.")
            if stop_reason == "content_filter":
                raise ProviderProblem("Gemini stopped the response because of a content filter.")
            if stop_reason == "stop":
                yield "usage", usage
                return


async def stream(model, instructions, context, credential):
    # Only retry explicit unavailability or a failure to establish a connection.
    # A read timeout can already represent a billable generation.
    started = False
    for attempt in range(3):
        try:
            async with aclosing(stream_once(model, instructions, context, credential)) as events:
                async for kind, value in events:
                    if kind == "delta":
                        started = True
                    yield kind, value
            return
        except (ConnectionUnavailable, GeminiUnavailable) as error:
            if started or attempt == 2:
                raise
            delay = retry_delay(getattr(error, "retry_after", None), attempt)
            if delay > 15:
                raise
            yield "activity", f"Gemini is temporarily unavailable. Retrying in {delay:.1f}s ({attempt + 1}/2)…"
            await asyncio.sleep(delay)
            yield "activity", "Waiting for Gemini…"


INTEGRATION = Provider(
    stream=stream,
    key_label="Gemini API key",
    setup_hint="Use Gemini model IDs without the models/ prefix.",
    key_url="https://aistudio.google.com/apikey",
    credential_prefixes=("AIza",),
    check_timeout=GEMINI_IDLE_SECONDS + 30,
    generation_timeout=GEMINI_IDLE_SECONDS + 300,
    qa_protocol=GeminiDraftProtocol,
)

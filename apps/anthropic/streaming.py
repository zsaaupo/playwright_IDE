from django.views.decorators.debug import sensitive_variables

from apps.common.ai.http import event_stream
from apps.common.ai.provider import Provider, ProviderProblem


@sensitive_variables()
def request_data(model, instructions, context, credential):
    return {"x-api-key": credential.token, "anthropic-version": "2023-06-01"}, {
        "model": model, "system": instructions, "messages": [{"role": "user", "content": context}],
        "max_tokens": 8192, "stream": True,
    }


async def stream(model, instructions, context, credential):
    headers, body = request_data(model, instructions, context, credential)
    usage = {}
    stop_reason = None
    async with event_stream("anthropic", "https://api.anthropic.com/v1/messages", headers, body) as events:
        async for event in events:
            kind = event["type"]
            if kind == "error":
                raise ProviderProblem("Anthropic reported an error while streaming the response.")
            if kind == "content_block_delta" and event["delta"]["type"] == "text_delta":
                yield "delta", event["delta"]["text"]
            elif kind == "message_start":
                usage.update(event["message"].get("usage") or {})
            elif kind == "message_delta":
                stop_reason = event["delta"].get("stop_reason") or stop_reason
                usage.update(event.get("usage") or {})
            elif kind == "message_stop":
                if stop_reason != "end_turn":
                    raise ProviderProblem("The provider did not finish generating the proposal.")
                yield "usage", usage
                return


INTEGRATION = Provider(
    stream=stream,
    key_label="Anthropic API key",
    setup_hint="Use Claude model IDs from your Anthropic account.",
    key_url="https://console.anthropic.com/settings/keys",
    credential_prefixes=("sk-ant-",),
)

from contextlib import aclosing

from apps.agents.models import AIConnection
from apps.anthropic.streaming import INTEGRATION as ANTHROPIC
from apps.copilot.runtime import INTEGRATION as COPILOT
from apps.gemini.streaming import INTEGRATION as GEMINI
from apps.openai.streaming import INTEGRATION as OPENAI

from .provider import ProviderProblem

Choice = AIConnection.Provider
PROVIDERS = dict(Choice.choices)
INTEGRATIONS = {
    Choice.OPENAI: OPENAI,
    Choice.ANTHROPIC: ANTHROPIC,
    Choice.GEMINI: GEMINI,
    Choice.GITHUB: COPILOT,
}


def get_provider(provider):
    try:
        return INTEGRATIONS[provider]
    except KeyError:
        raise ProviderProblem("Unsupported provider.") from None


async def stream_provider(provider, model, instructions, context, credential):
    integration = get_provider(provider)
    async with aclosing(integration.stream(model, instructions, context, credential)) as events:
        async for event in events:
            yield event

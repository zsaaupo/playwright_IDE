import json
import logging
from contextlib import aclosing, asynccontextmanager

import httpx

from .provider import ProviderProblem

logger = logging.getLogger(__name__)


class ConnectionUnavailable(ProviderProblem):
    pass


async def http_problem(response):
    if response.status_code in (401, 403):
        return ProviderProblem("Access denied. Check your credential and model permissions in AI setup.")
    if response.status_code == 429:
        return ProviderProblem("Provider rate limit or quota reached. Check your plan or try later.")
    return ProviderProblem(f"The configured provider returned HTTP {response.status_code}.")


async def read_events(response):
    async for line in response.aiter_lines():
        if not line.startswith("data:"):
            continue
        if len(line) > 512 * 1024:
            raise ProviderProblem("The provider sent an oversized event.")
        payload = line[5:].strip()
        if payload == "[DONE]":
            break
        if payload:
            yield json.loads(payload)
    raise ProviderProblem("The provider stream ended before completion.")


@asynccontextmanager
async def event_stream(provider, endpoint, headers, body, on_http_error=http_problem, *, read_timeout=45):
    timeout = httpx.Timeout(45, connect=10, read=read_timeout)
    try:
        async with httpx.AsyncClient(timeout=timeout, trust_env=False) as client:
            async with client.stream("POST", endpoint, headers=headers, json=body) as response:
                if response.status_code >= 400:
                    raise await on_http_error(response)
                async with aclosing(read_events(response)) as events:
                    yield events
    except (httpx.ConnectTimeout, httpx.ConnectError):
        raise ConnectionUnavailable(
            "Could not connect to the provider. Check network access and try again.",
        ) from None
    except httpx.ReadTimeout:
        raise ProviderProblem(
            f"The provider sent no data for {timeout.read:g} seconds. Try later or select another model.",
        ) from None
    except httpx.HTTPError as error:
        logger.warning("%s stream transport error (%s)", provider, type(error).__name__)
        raise ProviderProblem("The network connection to the provider dropped before completion.") from None
    except (ValueError, KeyError, TypeError, AttributeError) as error:
        logger.warning("%s stream format error (%s)", provider, type(error).__name__)
        raise ProviderProblem("The provider sent an unreadable streaming response.") from None

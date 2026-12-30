"""One disposable, tool-free Copilot runtime per request."""
import asyncio
import logging
import os
from contextlib import aclosing
from tempfile import TemporaryDirectory

from apps.common.ai.provider import Provider, ProviderProblem
from apps.common.ai.qa import QA_RESULT_PREFIX
from apps.common.ai.workspace_tools import ACTION_PREFIX

from .protocol import CopilotWorkspaceProtocol

logger = logging.getLogger(__name__)
COPILOT_STATUS_MESSAGES = {
    401: "GitHub rejected the Copilot credential. Check the token in AI setup.",
    402: "Copilot could not use the account's available quota. Check your Copilot plan and usage.",
    403: "GitHub denied access. Check Copilot token permissions and model access.",
    404: "Copilot could not find the requested resource. Check model availability in AI setup.",
    429: "Copilot hit a rate or usage limit. Check your Copilot usage or retry later.",
}


def response_problem(status):
    if type(status) is int and status in COPILOT_STATUS_MESSAGES:
        logger.warning("Copilot request failed (HTTP %s)", status)
        return ProviderProblem(COPILOT_STATUS_MESSAGES[status])
    return None


async def stream_copilot(credential, model, instructions, context):
    from copilot import CopilotClient, RuntimeConnection
    from copilot.session import PermissionDecisionUserNotAvailable
    from copilot.session_events import AssistantMessageData, AssistantUsageData, SessionErrorData

    queue = asyncio.Queue()
    loop = asyncio.get_running_loop()

    def receive(event):
        if isinstance(event.data, AssistantMessageData):
            # One SDK turn can include progress, a request, then a speculative
            # answer. Hand protocol candidates to eQA for validation.
            content = (event.data.content or "").strip()
            header = content.partition("\n")[0].rstrip("\r")
            if header + "\n" in (ACTION_PREFIX, QA_RESULT_PREFIX):
                loop.call_soon_threadsafe(queue.put_nowait, ("protocol", content))
        elif isinstance(event.data, AssistantUsageData):
            loop.call_soon_threadsafe(queue.put_nowait, ("usage", {
                "input_tokens": event.data.input_tokens, "output_tokens": event.data.output_tokens,
            }))
        elif isinstance(event.data, SessionErrorData) and not getattr(event, "agent_id", None):
            loop.call_soon_threadsafe(queue.put_nowait, ("response_status", event.data.status_code))

    with TemporaryDirectory(prefix="eqa-copilot-") as directory:
        env = {k: v for k, v in os.environ.items() if k.upper() in {
            "SYSTEMROOT", "WINDIR", "PATH", "PATHEXT", "COMSPEC", "LANG", "SYSTEMDRIVE",
        }}
        env.update(dict.fromkeys(("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "TEMP", "TMP"), directory))
        runtime = RuntimeConnection.for_spawned_stdio(
            working_directory=directory, base_directory=directory, env=env,
        )
        async with CopilotClient(
            mode="empty", runtime=runtime,
            github={"token": credential.token, "use_logged_in_user": False},
        ) as client:
            async with await client.create_session(
                model=model, working_directory=directory, config_directory=directory,
                enable_config_discovery=False, tools={"available_tools": []},
                permissions={"on_request": lambda *_: PermissionDecisionUserNotAvailable()},
                system_message={"mode": "replace", "content": instructions},
                events={"streaming": True, "on_event": receive},
            ) as session:
                task = asyncio.create_task(session.send_and_wait(context, timeout=110))
                task.add_done_callback(lambda _: queue.put_nowait(None))
                response_status = None
                try:
                    while (event := await queue.get()) is not None:
                        if event[0] == "protocol":
                            # Return control to eQA for validation and tool execution.
                            yield "delta", event[1]
                            return
                        if event[0] == "response_status":
                            response_status = event[1]
                        else:
                            yield event
                    try:
                        result = await task
                    except Exception:
                        problem = response_problem(response_status)
                        if problem:
                            raise problem from None
                        raise
                    content = getattr(getattr(result, "data", None), "content", None)
                    if not isinstance(content, str) or not content.strip():
                        raise ProviderProblem("Copilot finished without an assistant response.")
                    yield "delta", content
                finally:
                    if not task.done():
                        task.cancel()
                    await asyncio.gather(task, return_exceptions=True)


async def stream(model, instructions, context, credential):
    try:
        from copilot import JsonRpcError
    except ImportError:
        logger.warning("The Copilot SDK could not be imported")
        raise ProviderProblem("The Copilot SDK is unavailable on the server.") from None

    try:
        async with aclosing(stream_copilot(credential, model, instructions, context)) as events:
            async for event in events:
                yield event
    except ProviderProblem:
        raise
    except TimeoutError:
        raise ProviderProblem("Copilot timed out waiting for a response.") from None
    except JsonRpcError as error:
        status = error.data.get("statusCode") if isinstance(error.data, dict) else None
        if problem := response_problem(status):
            raise problem from None
        code = error.code if type(error.code) is int and -32768 <= error.code <= 32767 else "unknown"
        logger.warning("Copilot runtime request failed (RPC code %s)", code)
        raise ProviderProblem("The Copilot runtime rejected the request. Check model access and server logs.") from None
    except Exception as error:
        logger.warning("Copilot runtime or session failed (%s)", type(error).__name__)
        raise ProviderProblem("The Copilot runtime or session failed. Check the server logs.") from None


USER_TOKEN_PREFIXES = ("github_pat_", "gho_", "ghu_")


def validate_token(token):
    if not token.startswith(USER_TOKEN_PREFIXES):
        return "Use a fine-grained token or a GitHub user access token."
    return None


INTEGRATION = Provider(
    stream=stream,
    key_label="GitHub token",
    setup_hint="Use a fine-grained token with Copilot access and a model available to your Copilot account.",
    key_url="https://github.com/settings/personal-access-tokens",
    credential_prefixes=(*USER_TOKEN_PREFIXES, "ghp_"),
    validate_token=validate_token,
    workspace_protocol=CopilotWorkspaceProtocol,
)

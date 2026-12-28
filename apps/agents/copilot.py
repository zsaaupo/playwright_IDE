"""One disposable, tool-free Copilot runtime per request."""
import asyncio
import os
from contextlib import suppress
from tempfile import TemporaryDirectory


async def stream_copilot(credential, model, instructions, context):
    from copilot import CopilotClient, RuntimeConnection
    from copilot.session import PermissionDecisionUserNotAvailable
    from copilot.session_events import AssistantMessageDeltaData, AssistantUsageData

    queue = asyncio.Queue()
    loop = asyncio.get_running_loop()

    def receive(event):
        if isinstance(event.data, AssistantMessageDeltaData):
            loop.call_soon_threadsafe(queue.put_nowait, ("delta", event.data.delta_content))
        elif isinstance(event.data, AssistantUsageData):
            loop.call_soon_threadsafe(queue.put_nowait, ("usage", {
                "input_tokens": event.data.input_tokens, "output_tokens": event.data.output_tokens,
            }))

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
                streamed = False
                try:
                    while (event := await queue.get()) is not None:
                        if event[0] == "delta" and event[1]:
                            streamed = True
                        yield event
                    result = await task
                    if not result or not getattr(result.data, "content", ""):
                        raise ValueError("No assistant message")
                    if not streamed:
                        yield "delta", result.data.content
                finally:
                    if not task.done():
                        task.cancel()
                        with suppress(asyncio.CancelledError):
                            await task

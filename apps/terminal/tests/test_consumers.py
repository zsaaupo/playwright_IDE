import asyncio
from contextlib import asynccontextmanager, suppress
from time import monotonic
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import UUID

from channels.security.websocket import OriginValidator
from channels.testing import WebsocketCommunicator
from django.contrib.auth.models import AnonymousUser
from django.test import SimpleTestCase

from apps.terminal.consumers import LocalTerminalConsumer
from apps.terminal.sessions import HUBS

from .test_access import ORIGIN, fake_user

PROJECT = UUID(int=1)


class FakePTY:
    def __init__(self, cwd, cols, rows):
        self.cwd = cwd
        self.size = (cols, rows)
        self.input = []
        self.closed = False
        self.output = ["PS workspace> "]

    def poll(self):
        return (self.output.pop(0) if self.output else ""), self.closed

    def write(self, data):
        self.input.append(data)

    def resize(self, cols, rows):
        self.size = (cols, rows)

    def close(self):
        self.closed = True


@asynccontextmanager
async def terminal_fixture(*, ticket_valid=True, project_allowed=True):
    shells = []
    sockets = []
    consumer = LocalTerminalConsumer.as_asgi()

    def fake_shell(cwd, cols, rows):
        shell = FakePTY(cwd, cols, rows)
        shells.append(shell)
        return shell

    def socket(*, login="first-session", origin=ORIGIN):
        async def identified(scope, receive, send):
            await consumer(
                {
                    **scope, "client": ("127.0.0.1", 12345),
                    "user": fake_user(), "session": SimpleNamespace(session_key=login),
                    "url_route": {"kwargs": {"project_id": PROJECT}},
                },
                receive,
                send,
            )

        communicator = WebsocketCommunicator(
            OriginValidator(identified, [ORIGIN]),
            f"/ws/projects/{PROJECT}/terminal/",
            headers=[(b"origin", origin.encode())],
            subprotocols=["eqa-terminal", "eqa-ticket.fixture"],
        )
        sockets.append(communicator)
        return communicator

    with (
        patch.dict(HUBS, clear=True),
        patch("apps.terminal.consumers.native_terminal_allowed", side_effect=lambda user: user.is_authenticated),
        patch("apps.terminal.consumers.consume_ticket", new_callable=AsyncMock, return_value=ticket_valid) as claim,
        patch("apps.terminal.consumers.project_exists", new_callable=AsyncMock, return_value=project_allowed),
        patch("apps.terminal.consumers.prepare_workspace", new_callable=AsyncMock, return_value="private/project"),
        patch("apps.terminal.sessions.WindowsTerminal", side_effect=fake_shell),
    ):
        try:
            yield socket, shells, claim
        finally:
            try:
                for communicator in sockets:
                    if communicator.future.done():
                        await communicator.wait()
                    else:
                        await communicator.disconnect()
            finally:
                for hub in tuple(HUBS.values()):
                    await hub.shutdown()
                    if hub.monitor_task is not None:
                        hub.monitor_task.cancel()
                        with suppress(asyncio.CancelledError):
                            await hub.monitor_task


async def connect(communicator):
    return await communicator.connect(), await communicator.receive_json_from()


async def create_shell(communicator):
    await communicator.send_json_to({"action": "create", "cols": 100, "rows": 28})
    opened = await communicator.receive_json_from()
    output = await communicator.receive_json_from()
    return opened["sessions"][0]["id"], output


class LocalTerminalSocketTests(SimpleTestCase):
    async def test_rejects_wrong_origin_and_invalid_ticket_without_starting_a_shell(self):
        async with terminal_fixture(ticket_valid=False) as (socket, shells, claim):
            foreign = socket(origin="https://example.com")
            accepted, _ = await foreign.connect()
            self.assertFalse(accepted)
            claim.assert_not_awaited()

            local = socket()
            accepted, _ = await local.connect()
            self.assertFalse(accepted)
            claim.assert_awaited_once_with("fixture", 7, PROJECT, "first-session")
            self.assertEqual(shells, [])

    async def test_missing_project_access_does_not_open_a_terminal_connection(self):
        async with terminal_fixture(project_allowed=False) as (socket, shells, _):
            accepted, _ = await socket().connect()

        self.assertFalse(accepted)
        self.assertEqual(shells, [])

    async def test_streams_output_and_routes_input_resize_interrupt_rename_and_clear(self):
        async with terminal_fixture() as (socket, shells, _):
            client = socket()
            accepted, initial = await connect(client)
            self.assertEqual(accepted, (True, "eqa-terminal"))
            self.assertEqual(initial, {"type": "snapshot", "sessions": []})
            await client.send_json_to({"action": "create", "cols": 0, "rows": 24})
            self.assertEqual((await client.receive_json_from())["type"], "error")
            self.assertEqual(shells, [])

            session_id, output = await create_shell(client)
            self.assertEqual(output, {"type": "output", "id": session_id, "data": "PS workspace> ", "sequence": 1})
            self.assertEqual(shells[0].cwd, "private/project")
            for data in (
                {"action": "input", "data": "Get-Location\r"},
                {"action": "resize", "cols": 90, "rows": 30},
                {"action": "interrupt"},
                {"action": "rename", "name": "QA shell"},
            ):
                await client.send_json_to({**data, "id": session_id})
            renamed = await client.receive_json_from()
            self.assertEqual(renamed["sessions"][0]["name"], "QA shell")
            self.assertEqual(shells[0].input, ["Get-Location\r", "\x03"])
            self.assertEqual(shells[0].size, (90, 30))

            await client.send_json_to({"action": "clear", "id": session_id})
            self.assertEqual(await client.receive_json_from(), {"type": "cleared", "id": session_id, "sequence": 2})
            await client.send_json_to({"action": "sync"})
            self.assertEqual((await client.receive_json_from())["sessions"][0]["history"], "")
            await client.send_json_to({"action": "close", "id": session_id})
            self.assertEqual(await client.receive_json_from(), {"type": "sessions", "sessions": []})
            self.assertTrue(shells[0].closed)

    async def test_reconnect_shares_history_only_with_the_same_login(self):
        async with terminal_fixture() as (socket, shells, _):
            first = socket()
            await connect(first)
            session_id, _ = await create_shell(first)
            await first.disconnect()
            self.assertFalse(shells[0].closed)

            reconnected = socket()
            _, shared = await connect(reconnected)
            self.assertEqual(shared["sessions"][0]["id"], session_id)
            self.assertEqual(shared["sessions"][0]["history"], "PS workspace> ")
            self.assertEqual(len(shells), 1)

            separate = socket(login="different-login")
            _, empty = await connect(separate)
            self.assertEqual(empty["sessions"], [])
            await separate.send_json_to({"action": "input", "id": session_id, "data": "unauthorized"})
            self.assertEqual((await separate.receive_json_from())["type"], "error")
            self.assertEqual(shells[0].input, [])

    async def test_revoked_session_closes_the_socket_and_owned_process(self):
        async with terminal_fixture() as (socket, shells, _):
            client = socket()
            await connect(client)
            await create_shell(client)

            with (
                patch("apps.terminal.consumers.monotonic", return_value=monotonic() + 60),
                patch("apps.terminal.consumers.get_user", new_callable=AsyncMock, return_value=AnonymousUser()),
            ):
                await client.send_json_to({"action": "sync"})
                closed = await client.receive_output()

            self.assertEqual(closed["type"], "websocket.close")
            self.assertEqual(closed["code"], 4403)
            self.assertTrue(shells[0].closed)

    async def test_rejects_non_object_messages_before_dispatch(self):
        async with terminal_fixture() as (socket, shells, _):
            client = socket()
            await connect(client)
            await client.send_json_to(["create", 80, 24])
            response = await client.receive_output()

        self.assertEqual(response["type"], "websocket.close")
        self.assertEqual(response["code"], 4400)
        self.assertEqual(shells, [])

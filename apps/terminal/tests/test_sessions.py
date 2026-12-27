import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, call, patch
from uuid import UUID

from django.test import SimpleTestCase

from apps.terminal.sessions import (
    DISCONNECT_SECONDS, HUBS, IDLE_SECONDS, TerminalHub, TerminalSession, TerminalUnavailable,
)


class TerminalSessionTests(SimpleTestCase):
    async def test_history_is_bounded_and_clear_keeps_monotonic_event_order(self):
        hub = SimpleNamespace(publish=AsyncMock())
        session = TerminalSession(hub, "PowerShell", Mock(), 80, 24)
        with patch("apps.terminal.sessions.HISTORY_LIMIT", 8):
            await session.add_output("old\n")
            await session.add_output("latest")

        self.assertEqual(session.snapshot()["history"], "latest")
        self.assertEqual(session.snapshot()["sequence"], 2)
        await session.clear()
        self.assertEqual(session.snapshot()["history"], "")
        self.assertEqual(hub.publish.await_args_list, [
            call("output", id=session.id, data="old\n", sequence=1),
            call("output", id=session.id, data="latest", sequence=2),
            call("cleared", id=session.id, sequence=3),
        ])

    async def test_stop_closes_native_process_once_and_prevents_further_writes(self):
        native = Mock()
        session = TerminalSession(SimpleNamespace(publish=AsyncMock()), "PowerShell", native, 80, 24)
        await session.resize(80, 24)
        native.resize.assert_not_called()
        await session.resize(100, 28)
        native.resize.assert_called_once_with(100, 28)

        await session.stop()
        await session.stop()
        self.assertFalse(session.metadata()["running"])
        native.close.assert_called_once()
        with self.assertRaises(TerminalUnavailable):
            await session.write("input")
        native.write.assert_not_called()


class TerminalExpiryTests(SimpleTestCase):
    async def test_last_detach_expires_hub_and_stops_shell_after_grace_period(self):
        with patch.dict(HUBS, clear=True):
            hub = TerminalHub((7, UUID(int=1), "first-login"))
            HUBS[hub.key] = hub
            native = Mock()
            session = TerminalSession(hub, "PowerShell", native, 80, 24)
            hub.sessions[session.id] = session
            hub.clients = {"fixture-channel"}
            with patch("apps.terminal.sessions.monotonic", return_value=100):
                hub.detach("fixture-channel")
            immediate_timer = SimpleNamespace(sleep=AsyncMock(), gather=asyncio.gather, to_thread=asyncio.to_thread)
            with (
                patch("apps.terminal.sessions.asyncio", immediate_timer),
                patch("apps.terminal.sessions.monotonic", return_value=100 + DISCONNECT_SECONDS),
            ):
                await hub.monitor()

            self.assertTrue(hub.closed)
            self.assertNotIn(hub.key, HUBS)
            native.close.assert_called_once()

    async def test_idle_session_expires_while_the_browser_is_connected(self):
        hub = TerminalHub((7, UUID(int=1), "first-login"))
        hub.layer = SimpleNamespace(group_send=AsyncMock())
        hub.clients.add("fixture-channel")
        native = Mock()
        session = TerminalSession(hub, "PowerShell", native, 80, 24)
        session.last_activity = 100
        hub.sessions[session.id] = session
        immediate_timer = SimpleNamespace(
            sleep=AsyncMock(side_effect=[None, asyncio.CancelledError()]), to_thread=asyncio.to_thread,
        )
        with (
            patch("apps.terminal.sessions.asyncio", immediate_timer),
            patch("apps.terminal.sessions.monotonic", return_value=100 + IDLE_SECONDS),
        ):
            with self.assertRaises(asyncio.CancelledError):
                await hub.monitor()

        native.close.assert_called_once()
        self.assertFalse(hub.closed)
        self.assertEqual(hub.snapshot(), {"type": "snapshot", "sessions": []})

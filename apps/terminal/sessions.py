import asyncio
import logging
from collections import deque
from time import monotonic
from uuid import uuid4

from channels.layers import get_channel_layer
from django.conf import settings

from .podman import PodmanTerminal, PodmanUnavailable
from .windows import WindowsTerminal

logger = logging.getLogger(__name__)

MAX_TABS = 4
MAX_PROCESSES = 8
HISTORY_LIMIT = 48_000
DISCONNECT_SECONDS = 300
IDLE_SECONDS = 1800
HUBS = {}
PENDING_STARTS = 0


class TerminalUnavailable(Exception):
    pass


async def close_abandoned_start(opening):
    global PENDING_STARTS
    try:
        shell = await opening
    except (Exception, asyncio.CancelledError):
        return
    else:
        try:
            await asyncio.to_thread(shell.close)
        except Exception:
            logger.warning("Abandoned terminal cleanup failed")
    finally:
        PENDING_STARTS -= 1


class TerminalSession:
    def __init__(self, hub, name, native, cols, rows):
        self.hub = hub
        self.id = uuid4().hex
        self.name = name
        self.native = native
        self.cols = cols
        self.rows = rows
        self.history = deque()
        self.history_size = 0
        self.sequence = 0
        self.last_activity = monotonic()
        self.lock = asyncio.Lock()

    def metadata(self):
        return {
            "id": self.id, "name": self.name, "running": self.native is not None,
            "cols": self.cols, "rows": self.rows,
        }

    def snapshot(self):
        return {**self.metadata(), "history": "".join(self.history), "sequence": self.sequence}

    async def write(self, data):
        async with self.lock:
            if self.native is None:
                raise TerminalUnavailable("This terminal has exited.")
            await asyncio.to_thread(self.native.write, data)
            self.last_activity = monotonic()

    async def resize(self, cols, rows):
        async with self.lock:
            if self.native is not None and (cols, rows) != (self.cols, self.rows):
                await asyncio.to_thread(self.native.resize, cols, rows)
                self.cols, self.rows = cols, rows

    async def clear(self):
        self.history.clear()
        self.history_size = 0
        self.sequence += 1
        await self.hub.publish("cleared", id=self.id, sequence=self.sequence)

    async def add_output(self, text):
        self.last_activity = monotonic()
        for start in range(0, len(text), 4096):
            chunk = text[start:start + 4096]
            self.history.append(chunk)
            self.history_size += len(chunk)
            while self.history_size > HISTORY_LIMIT:
                self.history_size -= len(self.history.popleft())
            self.sequence += 1
            await self.hub.publish("output", id=self.id, data=chunk, sequence=self.sequence)

    async def read_output(self):
        try:
            while True:
                async with self.lock:
                    if self.native is None:
                        return
                    text, ended = await asyncio.to_thread(self.native.poll)
                if text:
                    await self.add_output(text)
                if ended:
                    break
                if not text:
                    await asyncio.sleep(0.035)
        except Exception:
            logger.warning("Local terminal output stream ended unexpectedly")
        finally:
            await self.stop()
            if self.hub.sessions.get(self.id) is self:
                await self.hub.send_sessions()

    async def stop(self):
        async with self.lock:
            native, self.native = self.native, None
            if native is not None:
                try:
                    await asyncio.to_thread(native.close)
                except Exception:
                    logger.warning("Local terminal process cleanup failed")


class TerminalHub:
    def __init__(self, key):
        self.key = key
        self.group = f"terminal.{uuid4().hex}"
        self.loop = asyncio.get_running_loop()
        self.layer = get_channel_layer()
        self.sessions = {}
        self.clients = set()
        self.detached_at = None
        self.closed = False
        self.next_number = 1
        self.lock = asyncio.Lock()
        self.monitor_task = None

    def attach(self, channel):
        self.clients.add(channel)
        self.detached_at = None
        if self.monitor_task is None:
            self.monitor_task = asyncio.create_task(self.monitor())

    def detach(self, channel):
        self.clients.discard(channel)
        if not self.clients:
            self.detached_at = monotonic()

    def snapshot(self):
        return {"type": "snapshot", "sessions": [session.snapshot() for session in self.sessions.values()]}

    async def publish(self, event, **data):
        await self.layer.group_send(self.group, {"type": "terminal.event", "payload": {"type": event, **data}})

    async def send_sessions(self):
        await self.publish("sessions", sessions=[session.metadata() for session in self.sessions.values()])

    async def start(self, cwd, cols, rows):
        global PENDING_STARTS
        async with self.lock:
            if self.closed:
                raise TerminalUnavailable("The terminal connection has expired.")
            total = PENDING_STARTS + sum(len(hub.sessions) for hub in HUBS.values())
            if len(self.sessions) >= MAX_TABS or total >= MAX_PROCESSES:
                raise TerminalUnavailable("Close a terminal tab before creating another one.")
            if settings.TERMINAL_BACKEND == "podman":
                backend, name = PodmanTerminal, "Bash"
            elif settings.TERMINAL_BACKEND == "native":
                backend, name = WindowsTerminal, "PowerShell"
            else:
                raise TerminalUnavailable("The configured terminal backend is unavailable.")
            PENDING_STARTS += 1
            opening = asyncio.create_task(asyncio.to_thread(backend, cwd, cols, rows))
            abandoned = False
            try:
                native = await asyncio.shield(opening)
            except asyncio.CancelledError:
                abandoned = True
                asyncio.create_task(close_abandoned_start(opening))
                raise
            except PodmanUnavailable as error:
                raise TerminalUnavailable(str(error)) from error
            except Exception as error:
                logger.warning("%s terminal failed to start (%s)", name, type(error).__name__)
                raise TerminalUnavailable(f"{name} could not start. Check the local terminal configuration.") from error
            finally:
                if not abandoned:
                    PENDING_STARTS -= 1
            session = TerminalSession(self, f"{name} {self.next_number}", native, cols, rows)
            self.next_number += 1
            self.sessions[session.id] = session
            await self.send_sessions()
            asyncio.create_task(session.read_output())

    def require_session(self, session_id):
        session = self.sessions.get(session_id)
        if session is None or self.closed:
            raise TerminalUnavailable("This terminal session is unavailable.")
        return session

    async def close_session(self, session_id):
        session = self.sessions.pop(session_id, None)
        if session is not None:
            await session.stop()
            await self.send_sessions()

    async def shutdown(self):
        async with self.lock:
            if self.closed:
                return
            self.closed = True
            sessions = tuple(self.sessions.values())
            self.sessions.clear()
            await asyncio.gather(*(session.stop() for session in sessions))
            if self.clients:
                await self.publish("revoked")
            if HUBS.get(self.key) is self:
                del HUBS[self.key]

    async def monitor(self):
        while not self.closed:
            await asyncio.sleep(10)
            now = monotonic()
            if not self.clients and (
                not self.sessions or self.detached_at is not None and now - self.detached_at >= DISCONNECT_SECONDS
            ):
                await self.shutdown()
                return
            for session in tuple(self.sessions.values()):
                if now - session.last_activity >= IDLE_SECONDS:
                    await self.close_session(session.id)


def terminal_hub(user_id, project_id, session_key):
    key = (user_id, project_id, session_key)
    hub = HUBS.get(key)
    if hub is None or hub.closed:
        hub = HUBS[key] = TerminalHub(key)
    return hub


def stop_project_terminals(user_id, project_id):
    for key, hub in tuple(HUBS.items()):
        if key[:2] == (user_id, project_id) and hub.loop.is_running():
            future = asyncio.run_coroutine_threadsafe(hub.shutdown(), hub.loop)
            try:
                future.result(timeout=10)
            except Exception:
                logger.warning("Could not stop the deleted project's local terminal sessions")


def stop_login_terminals(user_id, session_key):
    for key, hub in tuple(HUBS.items()):
        if key[0] == user_id and key[2] == session_key and hub.loop.is_running():
            asyncio.run_coroutine_threadsafe(hub.shutdown(), hub.loop)

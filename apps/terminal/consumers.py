import asyncio
import json
import logging
from importlib import import_module
from time import monotonic

from channels.auth import get_user
from channels.db import database_sync_to_async
from channels.generic.websocket import AsyncWebsocketConsumer
from django.conf import settings
from django.db import transaction

from apps.files.storage import WorkspaceProblem, provision_workspace
from apps.projects.models import Project

from .access import claim_ticket, local_websocket, terminal_allowed as native_terminal_allowed
from .sessions import TerminalUnavailable, terminal_hub

logger = logging.getLogger(__name__)

RECHECK_SECONDS = 12
MAX_MESSAGE_LENGTH = 32_768
MAX_INPUT_LENGTH = 8_192


@database_sync_to_async
def project_exists(user_id, project_id):
    return Project.objects.filter(pk=project_id, owner_id=user_id).exists()


@database_sync_to_async
def prepare_workspace(user_id, project_id):
    with transaction.atomic():
        project = Project.objects.select_for_update().filter(pk=project_id, owner_id=user_id).first()
        if project is None:
            raise TerminalUnavailable("This project is unavailable.")
        try:
            return provision_workspace(user_id, project.pk)
        except (OSError, WorkspaceProblem) as error:
            raise TerminalUnavailable("The project workspace is unavailable.") from error


@database_sync_to_async
def consume_ticket(ticket, user_id, project_id, session_key):
    return claim_ticket(ticket, user_id, project_id, session_key)


def dimensions(data):
    cols, rows = data.get("cols"), data.get("rows")
    if type(cols) is not int or type(rows) is not int or not (8 <= cols <= 400 and 4 <= rows <= 200):
        raise TerminalUnavailable("Invalid terminal dimensions.")
    return cols, rows


class LocalTerminalConsumer(AsyncWebsocketConsumer):
    hub = None
    guard = None

    async def connect(self):
        user = self.scope["user"]
        self.project_id = self.scope["url_route"]["kwargs"]["project_id"]
        self.session_key = self.scope["session"].session_key
        protocols = self.scope.get("subprotocols", ())
        tickets = [value.removeprefix("eqa-ticket.") for value in protocols if value.startswith("eqa-ticket.")]
        if (
            not local_websocket(self.scope) or not await asyncio.to_thread(native_terminal_allowed, user)
            or not self.session_key or "eqa-terminal" not in protocols or len(tickets) != 1
        ):
            await self.close(code=4403)
            return
        self.user_id = user.pk
        if (
            not await consume_ticket(tickets[0], self.user_id, self.project_id, self.session_key)
            or not await project_exists(self.user_id, self.project_id)
        ):
            await self.close(code=4403)
            return
        self.hub = terminal_hub(self.user_id, self.project_id, self.session_key)
        self.hub.attach(self.channel_name)
        await self.channel_layer.group_add(self.hub.group, self.channel_name)
        if self.hub.closed:
            await self.close(code=4403)
            return
        await self.accept(subprotocol="eqa-terminal")
        await self.send_packet(self.hub.snapshot())
        self.next_check = monotonic() + RECHECK_SECONDS
        self.guard = asyncio.create_task(self.guard_access())

    async def still_authorized(self):
        session_store = import_module(settings.SESSION_ENGINE).SessionStore
        user = await get_user({"session": session_store(session_key=self.session_key)})
        return (
            user.pk == self.user_id and await asyncio.to_thread(native_terminal_allowed, user)
            and await project_exists(self.user_id, self.project_id)
        )

    async def refresh_access(self):
        try:
            if await self.still_authorized():
                self.next_check = monotonic() + RECHECK_SECONDS
                return True
        except Exception:
            logger.warning("Could not verify the local terminal session")
        await self.hub.shutdown()
        return False

    async def guard_access(self):
        while self.hub and not self.hub.closed:
            await asyncio.sleep(RECHECK_SECONDS)
            if monotonic() >= self.next_check and not await self.refresh_access():
                return

    async def disconnect(self, code):
        if self.guard is not None:
            self.guard.cancel()
        if self.hub is not None:
            self.hub.detach(self.channel_name)
            await self.channel_layer.group_discard(self.hub.group, self.channel_name)

    async def send_packet(self, payload):
        await self.send(text_data=json.dumps(payload, ensure_ascii=False))

    async def terminal_event(self, event):
        if event["payload"]["type"] == "revoked":
            await self.close(code=4403)
        else:
            await self.send_packet(event["payload"])

    async def receive(self, text_data=None, bytes_data=None):
        if self.hub is None or self.hub.closed:
            await self.close(code=4403)
            return
        if monotonic() >= self.next_check and not await self.refresh_access():
            return
        if text_data is None or len(text_data) > MAX_MESSAGE_LENGTH:
            await self.close(code=4400)
            return
        try:
            data = json.loads(text_data)
            if not isinstance(data, dict):
                raise ValueError
        except (ValueError, RecursionError):
            await self.close(code=4400)
            return
        try:
            await self.handle_command(data)
        except TerminalUnavailable as error:
            await self.send_packet({"type": "error", "message": str(error)})
        except Exception as error:
            logger.warning("Local terminal operation failed (%s)", type(error).__name__)
            await self.send_packet({"type": "error", "message": "The terminal operation could not be completed."})

    async def handle_command(self, data):
        action = data.get("action")
        if action == "sync":
            await self.send_packet(self.hub.snapshot())
            return
        if action == "create":
            cols, rows = dimensions(data)
            cwd = await prepare_workspace(self.user_id, self.project_id)
            await self.hub.start(cwd, cols, rows)
            return
        session_id = data.get("id")
        if not isinstance(session_id, str):
            raise TerminalUnavailable("Select a terminal session.")
        session = self.hub.require_session(session_id)
        if action == "input":
            text = data.get("data")
            if not isinstance(text, str) or not text or len(text) > MAX_INPUT_LENGTH:
                raise TerminalUnavailable("Terminal input exceeds the allowed size.")
            await session.write(text)
        elif action == "interrupt":
            await session.write("\x03")
        elif action == "resize":
            await session.resize(*dimensions(data))
        elif action == "rename":
            name = data.get("name")
            if not isinstance(name, str) or not 1 <= len(name.strip()) <= 32 or not name.strip().isprintable():
                raise TerminalUnavailable("Enter a terminal name of up to 32 characters.")
            session.name = name.strip()
            await self.hub.send_sessions()
        elif action == "clear":
            await session.clear()
        elif action == "close":
            await self.hub.close_session(session_id)
        else:
            raise TerminalUnavailable("Unknown terminal action.")

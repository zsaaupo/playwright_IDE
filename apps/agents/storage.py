import json
import logging
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

from django.conf import settings

from apps.files.storage import WorkspaceProblem, discard_entry, entry_kind, require_directory

logger = logging.getLogger(__name__)
MAX_HISTORY_BYTES = 6 * 1024 * 1024
MAX_CONVERSATIONS = 24


def history_root(project, *, create=False):
    root = settings.PRIVATE_STORAGE_ROOT
    if create:
        root.mkdir(exist_ok=True, parents=True)
    require_directory(root)
    for part in ("assistant", str(project.owner_id), str(project.pk)):
        root /= part
        if create:
            root.mkdir(exist_ok=True)
        require_directory(root)
    return root


def load_conversation(root, conversation_id):
    path = root / f"{conversation_id}.json"
    before = path.lstat()
    if entry_kind(before) != "file":
        raise WorkspaceProblem("history_unavailable", "Conversation storage is unavailable.", 503)
    with path.open("rb") as stream:
        opened = os.fstat(stream.fileno())
        if entry_kind(opened) != "file" or not os.path.samestat(before, opened):
            raise WorkspaceProblem("history_unavailable", "Conversation storage changed.", 503)
        data = stream.read(MAX_HISTORY_BYTES + 1)
    if len(data) > MAX_HISTORY_BYTES:
        raise WorkspaceProblem("history_limit", "This conversation is too large.", 409)
    try:
        return json.loads(data)
    except (ValueError, RecursionError) as error:
        raise WorkspaceProblem("history_unavailable", "Conversation history could not be read.", 503) from error


def store_conversation(root, conversation):
    data = json.dumps(conversation, ensure_ascii=True).encode("ascii")
    if len(data) > MAX_HISTORY_BYTES:
        raise WorkspaceProblem("history_limit", "This conversation is full. Start a new one.", 409)
    temp = None
    try:
        with NamedTemporaryFile(prefix=".write-", dir=root, delete=False) as stream:
            temp = Path(stream.name)
            stream.write(data)
        temp.replace(root / f"{conversation['id']}.json")
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)


def discard_project_conversations(owner_id, project_id):
    try:
        path = require_directory(settings.PRIVATE_STORAGE_ROOT)
        for part in ("assistant", str(owner_id), str(project_id)):
            path = require_directory(path / part)
        discard_entry(path, path.parent.resolve(strict=True))
    except FileNotFoundError:
        return
    except (OSError, WorkspaceProblem):
        logger.warning("Could not remove deleted project conversations")

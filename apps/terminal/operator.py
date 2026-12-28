"""The single trusted operator for the local Windows host shell."""

import json
import os
from contextlib import suppress
from tempfile import NamedTemporaryFile
from threading import Lock

from django.conf import settings

from apps.files.storage import WorkspaceProblem, entry_kind, require_directory


FILENAME = "terminal-operator.json"
OPERATOR_LOCK = Lock()
STORAGE_ERROR = "The trusted terminal operator setting is unavailable."


class OperatorSettingError(Exception):
    pass


def configured_operator_id():
    with OPERATOR_LOCK:
        return _read_operator_id()


def _read_operator_id():
    try:
        root = require_directory(settings.PRIVATE_STORAGE_ROOT)
        path = root / FILENAME
        before = path.lstat()
        if entry_kind(before) != "file":
            raise OperatorSettingError(STORAGE_ERROR)
        with path.open("rb") as source:
            opened = os.fstat(source.fileno())
            if entry_kind(opened) != "file" or not os.path.samestat(before, opened):
                raise OperatorSettingError(STORAGE_ERROR)
            data = source.read(129)
            if len(data) > 128:
                raise OperatorSettingError(STORAGE_ERROR)
            value = json.loads(data)
    except FileNotFoundError:
        return settings.TERMINAL_OWNER_ID
    except (OSError, WorkspaceProblem, ValueError, RecursionError) as error:
        raise OperatorSettingError(STORAGE_ERROR) from error
    if value is None:
        return ""
    if type(value) is int and value > 0:
        return str(value)
    raise OperatorSettingError(STORAGE_ERROR)


def set_terminal_operator(account_id, enabled):
    with OPERATOR_LOCK:
        if not enabled and _read_operator_id() != str(account_id):
            return
        root = settings.PRIVATE_STORAGE_ROOT
        temp = None
        try:
            root.mkdir(parents=True, exist_ok=True)
            require_directory(root)
            with NamedTemporaryFile(mode="w", encoding="ascii", dir=root, prefix=".terminal-operator-", delete=False) as output:
                temp = root / os.path.basename(output.name)
                json.dump(account_id if enabled else None, output)
            temp.replace(root / FILENAME)
        except (OSError, WorkspaceProblem) as error:
            raise OperatorSettingError("The trusted terminal operator setting could not be saved.") from error
        finally:
            if temp is not None:
                with suppress(OSError):
                    temp.unlink(missing_ok=True)

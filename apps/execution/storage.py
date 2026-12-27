import logging

from django.conf import settings

from apps.files.storage import WorkspaceProblem, discard_entry, require_directory

logger = logging.getLogger(__name__)


def discard_run_storage(owner_id, project_id):
    """Remove evidence from retired worker runs when their project is deleted."""
    try:
        path = require_directory(settings.PRIVATE_STORAGE_ROOT)
        for part in ("runs", str(owner_id), str(project_id)):
            path = require_directory(path / part)
        discard_entry(path, path.parent.resolve(strict=True))
    except FileNotFoundError:
        return
    except (OSError, WorkspaceProblem):
        logger.warning("Could not remove deleted project run storage")

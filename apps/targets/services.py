from pathlib import Path
from tempfile import mkdtemp
from uuid import uuid4

from django.db import transaction

from apps.files.storage import cleanup_staged, workspace_path
from apps.projects.services import create_project

from .archives import extract_archive, extract_folder


def import_workspace(owner, *, archive, folder, paths, project_data, target_url=""):
    pending = workspace_path(owner.pk, uuid4(), create=True)
    parent = pending.parent.resolve(strict=True)
    staging = Path(mkdtemp(prefix=".eqa-import-", dir=parent))
    published = None
    try:
        profile = extract_archive(archive.file, staging) if archive else extract_folder(folder, paths, staging)
        with transaction.atomic():
            project = create_project(owner, project_data=project_data, target_url=target_url)
            workspace = parent / str(project.pk)
            if workspace.exists() or workspace.is_symlink():
                raise FileExistsError("This project workspace already exists.")
            staging.rename(workspace)
            published = workspace
    except BaseException:
        if published is not None:
            cleanup_staged(published, parent)
        raise
    finally:
        if staging.exists():
            cleanup_staged(staging, parent)
    return project, profile

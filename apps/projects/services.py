from functools import partial

from django.db import transaction
from django.shortcuts import get_object_or_404
from django.utils import timezone

from apps.common.ai.storage import discard_project_conversations

from apps.execution.storage import discard_run_storage
from apps.files.storage import discard_project_workspace
from apps.terminal.sessions import stop_project_terminals

from .models import Project, ProjectRevision, ProjectSettings, ProjectTarget


class ProjectChanged(Exception):
    """The project has changed since the caller loaded its settings."""


def owned_projects(owner):
    return Project.objects.filter(owner=owner).select_related("target", "settings")


def owned_project(owner, project_id, *, lock=False):
    if lock:
        # Read related rows after acquiring the lock so a concurrent save is visible.
        projects = Project.objects.select_for_update().filter(owner=owner)
    else:
        projects = owned_projects(owner)
    return get_object_or_404(projects, pk=project_id)


def record_revision(project, target, settings):
    ProjectRevision.objects.create(
        project=project,
        number=project.revision,
        configuration={
            "name": project.name,
            "description": project.description,
            "target_url": target.url,
            "settings": {field: getattr(settings, field) for field in ProjectSettings.CONFIG_FIELDS},
        },
    )


@transaction.atomic
def create_project(owner, *, project_data, target_url, settings_data=None):
    project = Project.objects.create(owner=owner, last_opened_at=timezone.now(), **project_data)
    target = ProjectTarget.objects.create(project=project, url=target_url)
    settings = ProjectSettings.objects.create(project=project, **(settings_data or {}))
    record_revision(project, target, settings)
    return project


def apply_changes(instance, values):
    changed = []
    for field, value in values.items():
        if getattr(instance, field) != value:
            setattr(instance, field, value)
            changed.append(field)
    return changed


@transaction.atomic
def update_project(
    owner, project_id, *, project_data, target_url=None, settings_data=None, expected_revision=None
):
    project = owned_project(owner, project_id, lock=True)
    if expected_revision is not None and expected_revision != project.revision:
        raise ProjectChanged

    changed_project = apply_changes(project, project_data)
    target = project.target
    settings = project.settings
    changed_target = target_url is not None and target.url != target_url
    changed_settings = apply_changes(settings, settings_data or {})
    if not (changed_project or changed_target or changed_settings):
        return project

    if changed_target:
        target.url = target_url
        target.save(update_fields=["url", "updated_at"])
    if changed_settings:
        settings.save(update_fields=[*changed_settings, "updated_at"])
    project.revision += 1
    project.save(update_fields=[*changed_project, "revision", "updated_at"])
    record_revision(project, target, settings)
    return project


@transaction.atomic
def open_project(owner, project_id):
    project = owned_project(owner, project_id, lock=True)
    project.last_opened_at = timezone.now()
    project.save(update_fields=["last_opened_at"])
    return owned_project(owner, project_id)


@transaction.atomic
def delete_project(owner, project_id):
    project = owned_project(owner, project_id, lock=True)
    project.delete()
    transaction.on_commit(partial(stop_project_terminals, owner.pk, project_id), robust=True)
    transaction.on_commit(partial(discard_project_workspace, owner.pk, project_id), robust=True)
    transaction.on_commit(partial(discard_run_storage, owner.pk, project_id), robust=True)
    transaction.on_commit(partial(discard_project_conversations, owner.pk, project_id), robust=True)

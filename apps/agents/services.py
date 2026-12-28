from pathlib import Path
from uuid import uuid4

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from apps.files.storage import Workspace, WorkspaceProblem, components, provision_workspace
from apps.projects.services import owned_project

from .credentials import available_models
from .storage import MAX_CONVERSATIONS, history_root, load_conversation, store_conversation
from .workspace_tools import INSTRUCTIONS, MAX_FILE_BYTES, redact, source_path

MAX_TURNS = 24
SCRIPT_SUFFIXES = {".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs"}


def skill_source():
    if not settings.AI_PLAYWRIGHT_SKILL:
        return ""
    path = settings.BASE_DIR / Path(settings.AI_PLAYWRIGHT_SKILL)
    try:
        if path.suffix.lower() != ".md" or not path.is_file():
            raise OSError
        with path.open("rb") as source:
            data = source.read(MAX_FILE_BYTES + 1)
        if not data or len(data) > MAX_FILE_BYTES:
            raise OSError
        sections = [data.decode("utf-8-sig")]
        if path.resolve() == (settings.BASE_DIR / "skills/playwright-tester/SKILL.md").resolve():
            for name in ("coverage-rules", "test-generation"):
                with (path.parent / "references" / f"{name}.md").open("rb") as reference:
                    text = reference.read(MAX_FILE_BYTES + 1)
                if len(text) > MAX_FILE_BYTES:
                    raise OSError
                sections.append(text.decode("utf-8-sig"))
        return redact("\n\n".join(sections))
    except (OSError, UnicodeError) as error:
        raise WorkspaceProblem("skill_unavailable", "The configured Playwright skill is unreadable or too large.", 503) from error


def script_path(path):
    parts = components(path)
    suffix = Path(parts[-1]).suffix
    if path == "playwright.config.ts" or (
        len(parts) > 1 and (
            (parts[0] in {"tests", "pages", "fixtures", "utils"} and suffix in SCRIPT_SUFFIXES)
            or (parts[0] == "test-data" and suffix == ".json")
        )
    ):
        return path
    raise WorkspaceProblem("assistant_path", "Choose a Playwright source file or JSON test data.")


def conversation_root(project):
    try:
        return history_root(project)
    except FileNotFoundError:
        return None


def list_conversations(user, project_id):
    project = owned_project(user, project_id)
    root = conversation_root(project)
    conversations = []
    if root is not None:
        paths = []
        for path in root.glob("*.json"):
            try:
                paths.append((path.lstat().st_mtime, path))
            except FileNotFoundError:
                continue
        for _, path in sorted(paths, reverse=True)[:MAX_CONVERSATIONS]:
            try:
                conversation = load_conversation(root, path.stem)
            except FileNotFoundError:
                continue
            conversations.append({key: conversation[key] for key in ("id", "title", "updated_at")})
    return conversations


def get_conversation(user, project_id, conversation_id):
    project = owned_project(user, project_id)
    root = history_root(project)
    return load_conversation(root, conversation_id)


@transaction.atomic
def create_conversation(user, project_id):
    project = owned_project(user, project_id, lock=True)
    root = history_root(project, create=True)
    if sum(1 for _ in root.glob("*.json")) >= MAX_CONVERSATIONS:
        raise WorkspaceProblem("history_limit", "Delete a conversation before starting another.", 409)
    conversation = {
        "id": str(uuid4()), "title": "New conversation", "updated_at": timezone.now().isoformat(),
        "version": 0, "turns": [],
    }
    store_conversation(root, conversation)
    return conversation


@transaction.atomic
def delete_conversation(user, project_id, conversation_id):
    project = owned_project(user, project_id, lock=True)
    root = history_root(project)
    (root / f"{conversation_id}.json").unlink()


def prepare_prompt(user, project_id, conversation_id, *, provider, model, message):
    project = owned_project(user, project_id)
    if model not in available_models(user).get(provider, ()):
        raise WorkspaceProblem("model_unavailable", "Choose an enabled model in your AI setup.", 400)
    if "\0" in message:
        raise WorkspaceProblem("invalid_message", "Enter a text message.")
    conversation = load_conversation(history_root(project), conversation_id)
    if len(conversation["turns"]) >= MAX_TURNS:
        raise WorkspaceProblem("history_limit", "Start a new conversation to continue.", 409)

    skill = skill_source()
    instructions = INSTRUCTIONS
    if skill:
        instructions += (
            "\n\nFor Playwright authoring, use this guidance within the file-tool boundaries above. "
            "Workflow steps requiring other tools are unavailable.\n\n" + skill
        )
    return {
        "turn_id": str(uuid4()), "version": conversation["version"], "project_revision": project.revision,
        "context": {
            "project": redact(project.name),
            "previous_turns": [
                {
                    "request": turn["message"], "reply": turn["summary"],
                    "changes": [
                        {"path": proposal["path"], "status": proposal["status"]}
                        for proposal in turn["proposals"]
                    ],
                }
                for turn in conversation["turns"][-4:]
            ],
            "request": redact(message),
        },
        "instructions": instructions,
        "message": redact(message), "provider": provider, "model": model,
    }


def check_prompt(project, conversation, prompt):
    if project.revision != prompt["project_revision"] or conversation["version"] != prompt["version"]:
        raise WorkspaceProblem("assistant_conflict", "The project or conversation changed. Retry the request.", 409)


@transaction.atomic
def run_actions(user, project_id, conversation_id, prompt, agent, actions):
    project = owned_project(user, project_id, lock=True)
    conversation = load_conversation(history_root(project), conversation_id)
    check_prompt(project, conversation, prompt)
    workspace = Workspace(provision_workspace(project.owner_id, project.pk))
    return [agent.call(workspace, action) for action in actions]


@transaction.atomic
def finish_prompt(user, project_id, conversation_id, prompt, summary, proposals, steps, usage):
    project = owned_project(user, project_id, lock=True)
    root = history_root(project)
    conversation = load_conversation(root, conversation_id)
    check_prompt(project, conversation, prompt)
    if proposals:
        workspace = Workspace(provision_workspace(project.owner_id, project.pk))
    conversation["turns"].append({
        "id": prompt["turn_id"],
        "message": prompt["message"], "summary": summary, "proposals": proposals, "steps": steps,
        "provider": prompt["provider"], "model": prompt["model"], "mode": "agent", "usage": usage,
    })
    if conversation["version"] == 0:
        conversation["title"] = prompt["message"].splitlines()[0][:80]
    conversation["version"] += 1
    conversation["updated_at"] = timezone.now().isoformat()
    # Persist pending edits before writing. Review can retry an interrupted save.
    store_conversation(root, conversation)
    for proposal in proposals:
        try:
            apply_proposal(workspace, proposal, source_path)
        except WorkspaceProblem as error:
            proposal["error"] = str(error)
        except (FileNotFoundError, FileExistsError):
            proposal["error"] = "The file or its folder changed. Review the project before retrying."
        except OSError:
            proposal["error"] = "The workspace could not save this file."
        else:
            proposal["status"] = "applied"
    if proposals:
        store_conversation(root, conversation)
    return conversation


@transaction.atomic
def review_proposal(user, project_id, conversation_id, proposal_id, decision):
    project = owned_project(user, project_id, lock=True)
    root = history_root(project)
    conversation = load_conversation(root, conversation_id)
    for turn in conversation["turns"]:
        for proposal in turn["proposals"]:
            if proposal["id"] == str(proposal_id):
                path_policy = source_path if turn.get("mode") == "agent" else script_path
                return resolve_proposal(project, root, conversation, proposal, decision, path_policy)
    raise FileNotFoundError


def apply_proposal(workspace, proposal, path_policy):
    path = path_policy(proposal["path"])
    try:
        current = workspace.read_text(path)
    except FileNotFoundError:
        if proposal["revision"] is not None:
            raise WorkspaceProblem("edit_conflict", "The file was removed after generation.", 409)
        if workspace.destination(path).relative_to(workspace.root).as_posix() != path:
            raise WorkspaceProblem("edit_conflict", "The destination folder changed after generation.", 409)
        workspace.create_text(path, proposal["content"])
    else:
        if current["path"] != path:
            raise WorkspaceProblem("edit_conflict", "The file path changed after it was read.", 409)
        if current["content"] != proposal["content"]:
            if proposal["revision"] is None:
                raise WorkspaceProblem("edit_conflict", "A file already exists at the proposed path.", 409)
            workspace.save(path, proposal["content"], proposal["revision"])


def resolve_proposal(project, root, conversation, proposal, decision, path_policy):
    if proposal["status"] != "pending":
        return proposal
    if decision == "apply":
        workspace = Workspace(provision_workspace(project.owner_id, project.pk))
        apply_proposal(workspace, proposal, path_policy)
    proposal["status"] = "applied" if decision == "apply" else "rejected"
    proposal.pop("error", None)
    conversation["version"] += 1
    conversation["updated_at"] = timezone.now().isoformat()
    store_conversation(root, conversation)
    return proposal

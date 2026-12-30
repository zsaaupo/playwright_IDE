from hashlib import sha256
from pathlib import Path
from uuid import uuid4

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from apps.files.storage import (
    Workspace, WorkspaceProblem, components, provision_workspace, require_directory, workspace_path,
)
from apps.projects.services import owned_project

from . import skill_files
from .credentials import available_models
from .qa import QA_INSTRUCTIONS, QA_INTENT, check_evidence, qa_coverage, qa_write_path, workspace_context
from .storage import MAX_CONVERSATIONS, history_root, load_conversation, store_conversation
from .workspace_tools import CHAT_INSTRUCTIONS, INSTRUCTIONS, MAX_FILE_BYTES, redact, source_path

MAX_TURNS = 24
SCRIPT_SUFFIXES = {".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs"}
WRITE_TOOLS = {"write_file", "edit_file"}


def skill_source(*, files=None):
    if not settings.AI_PLAYWRIGHT_SKILL:
        return ""
    path = settings.BASE_DIR / Path(settings.AI_PLAYWRIGHT_SKILL)
    try:
        if path == settings.BASE_DIR / skill_files.BUNDLED:
            snapshot = skill_files.load_bundle()
            if files is not None:
                files.update(snapshot)
            return skill_files.guidance(snapshot)
        # An explicitly configured single Markdown file never grants folder access.
        if path.suffix.lower() != ".md" or not path.is_file():
            raise OSError
        with path.open("rb") as source:
            data = source.read(MAX_FILE_BYTES + 1)
        if not data or len(data) > MAX_FILE_BYTES:
            raise OSError
        return redact(data.decode("utf-8-sig"))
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
    return report_conversation(load_conversation(root, conversation_id))


def report_conversation(conversation):
    for turn in conversation["turns"]:
        add_workspace_report(turn)
    return conversation


def add_workspace_report(turn):
    if turn.get("intent") == QA_INTENT:
        return
    proposals = turn["proposals"]
    if not proposals:
        turn["workspace_notice"] = "No workspace files were saved."
    if any(
        step.get("error") or (not proposals and step.get("tool") in WRITE_TOOLS)
        for step in turn.get("steps", ())
    ) or any(proposal.get("error") for proposal in proposals):
        turn["summary"] = ""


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


@transaction.atomic
def prepare_prompt(user, project_id, conversation_id, *, provider, model, message, intent="chat"):
    project = owned_project(user, project_id, lock=intent == QA_INTENT)
    if model not in available_models(user).get(provider, ()):
        raise WorkspaceProblem("model_unavailable", "Choose an enabled model in your AI setup.", 400)
    if "\0" in message:
        raise WorkspaceProblem("invalid_message", "Enter a text message.")
    conversation = load_conversation(history_root(project), conversation_id)
    if len(conversation["turns"]) >= MAX_TURNS:
        raise WorkspaceProblem("history_limit", "Start a new conversation to continue.", 409)
    for turn in conversation["turns"][-4:]:
        add_workspace_report(turn)

    snapshot = {}
    skill = skill_source(files=snapshot)
    instructions = INSTRUCTIONS if intent == QA_INTENT else f"{INSTRUCTIONS}\n\n{CHAT_INSTRUCTIONS}"
    if skill:
        instructions += (
            "\n\nFor Playwright authoring, use this guidance within the file-tool boundaries above. "
            "Workflow steps requiring other tools are unavailable.\n\n" + skill
        )
    prompt = {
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
        "skill_files": snapshot,  # Internal only. provider_context serializes context, not the snapshot.
        "message": redact(message), "provider": provider, "model": model, "intent": intent,
    }
    if intent == QA_INTENT:
        if not skill.strip():
            raise WorkspaceProblem("skill_unavailable", "Enable the Playwright skill before generating QA tests.", 503)
        workspace = Workspace(provision_workspace(project.owner_id, project.pk))
        target = getattr(project, "target", None)
        prompt["context"]["qa"] = workspace_context(workspace, target.url if target else "")
        prompt["instructions"] += "\n\n" + QA_INSTRUCTIONS
        prompt["skill_revision"] = sha256(skill.encode("utf-8")).hexdigest()
    return prompt


def check_prompt(project, conversation, prompt):
    if project.revision != prompt["project_revision"] or conversation["version"] != prompt["version"]:
        raise WorkspaceProblem("assistant_conflict", "The project or conversation changed. Retry the request.", 409)


def draft_workspace(project):
    try:
        root = require_directory(workspace_path(project.owner_id, project.pk)).resolve(strict=True)
    except FileNotFoundError as error:
        raise WorkspaceProblem("edit_conflict", "The QA workspace is no longer available.", 409) from error
    return Workspace(root)


@transaction.atomic
def run_actions(user, project_id, conversation_id, prompt, agent, actions):
    project = owned_project(user, project_id, lock=True)
    conversation = load_conversation(history_root(project), conversation_id)
    check_prompt(project, conversation, prompt)
    if prompt.get("intent") == QA_INTENT:
        workspace = draft_workspace(project)
    else:
        workspace = Workspace(provision_workspace(project.owner_id, project.pk))
    return [
        skill_files.read_skill_file(prompt.get("skill_files", {}), action)
        if isinstance(action, dict) and action.get("tool") == "read_skill_file"
        else agent.call(workspace, action)
        for action in actions
    ]


@transaction.atomic
def finish_prompt(user, project_id, conversation_id, prompt, reply, agent, steps, usage, *, interruption=""):
    project = owned_project(user, project_id, lock=True)
    root = history_root(project)
    conversation = load_conversation(root, conversation_id)
    check_prompt(project, conversation, prompt)
    proposals = agent.proposals
    qa = prompt.get("intent") == QA_INTENT
    if qa:
        workspace = draft_workspace(project)
    elif proposals and not interruption:
        workspace = Workspace(provision_workspace(project.owner_id, project.pk))
    turn = {
        "id": prompt["turn_id"],
        "message": prompt["message"], "summary": redact(reply)[:6000], "proposals": proposals, "steps": steps,
        "provider": prompt["provider"], "model": prompt["model"], "mode": "agent", "usage": usage,
    }
    if interruption:
        turn.update(interruption=redact(interruption)[:600], project_revision=project.revision)
    if qa:
        for proposal in proposals:
            qa_write_path(proposal["path"])
        coverage = qa_coverage(reply, agent)
        summary = ""
        if not coverage:
            summary = (
                "No workflow summary was verified. Review the drafts against saved evidence." if proposals else
                "No QA changes were proposed and no coverage was verified. Provide saved source or approved UI evidence."
            )
        turn.update(
            intent=QA_INTENT, skill_revision=prompt["skill_revision"], project_revision=project.revision,
            summary=summary, coverage=coverage, evidence=agent.evidence, qa_script=prompt["context"]["qa"]["qa_script"],
        )
        check_evidence(workspace, turn)
    add_workspace_report(turn)
    conversation["turns"].append(turn)
    if conversation["version"] == 0:
        conversation["title"] = prompt["message"].splitlines()[0][:80]
    conversation["version"] += 1
    conversation["updated_at"] = timezone.now().isoformat()
    # Persist pending edits before writing. Review can retry an interrupted save.
    store_conversation(root, conversation)
    if qa or interruption:
        return report_conversation(conversation)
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
        add_workspace_report(turn)
        store_conversation(root, conversation)
    return report_conversation(conversation)


@transaction.atomic
def review_proposal(user, project_id, conversation_id, proposal_id, decision):
    project = owned_project(user, project_id, lock=True)
    root = history_root(project)
    conversation = load_conversation(root, conversation_id)
    for turn in conversation["turns"]:
        for proposal in turn["proposals"]:
            if proposal["id"] == str(proposal_id):
                return resolve_proposal(project, root, conversation, turn, proposal, decision)
    raise FileNotFoundError


def apply_proposal(workspace, proposal, path_policy, *, before_write=None):
    path = path_policy(proposal["path"])
    try:
        current = workspace.read_text(path)
    except FileNotFoundError:
        if proposal["revision"] is not None:
            raise WorkspaceProblem("edit_conflict", "The file was removed after generation.", 409)
        if workspace.destination(path).relative_to(workspace.root).as_posix() != path:
            raise WorkspaceProblem("edit_conflict", "The destination folder changed after generation.", 409)
        if before_write:
            before_write()
        return workspace.create_text(path, proposal["content"])["revision"]
    else:
        if current["path"] != path:
            raise WorkspaceProblem("edit_conflict", "The file path changed after it was read.", 409)
        if before_write is None and current["content"] == proposal["content"]:
            return current["revision"]
        if proposal["revision"] is None:
            raise WorkspaceProblem("edit_conflict", "A file already exists at the proposed path.", 409)
        if before_write:
            if current["revision"] != proposal["revision"]:
                raise WorkspaceProblem("edit_conflict", "The file changed after generation. Generate a new QA draft.", 409)
            before_write()
        return workspace.save(path, proposal["content"], proposal["revision"])["revision"]


def resolve_proposal(project, root, conversation, turn, proposal, decision):
    if proposal["status"] != "pending":
        return proposal
    if turn.get("intent") == QA_INTENT:
        revision = review_qa_proposal(project, root, conversation, turn, proposal, decision)
        if revision:
            proposal["applied_revision"] = revision
            decision = "apply"
        proposal.pop("apply_started", None)
    elif decision == "apply":
        if turn.get("interruption") and project.revision != turn["project_revision"]:
            raise WorkspaceProblem("assistant_conflict", "Project settings changed. Generate fresh changes.", 409)
        workspace = Workspace(provision_workspace(project.owner_id, project.pk))
        path_policy = source_path if turn.get("mode") == "agent" else script_path
        apply_proposal(workspace, proposal, path_policy)
    proposal["status"] = "applied" if decision == "apply" else "rejected"
    proposal.pop("error", None)
    conversation["version"] += 1
    conversation["updated_at"] = timezone.now().isoformat()
    store_conversation(root, conversation)
    return proposal


def review_qa_proposal(project, root, conversation, turn, proposal, decision):
    if decision == "reject" and not proposal.get("apply_started"):
        return None
    workspace = draft_workspace(project)
    path = qa_write_path(proposal["path"])
    if proposal.get("apply_started"):
        # Recover if the file write succeeded before conversation history was saved.
        try:
            current = workspace.read_text(path, max_bytes=MAX_FILE_BYTES)
        except (FileNotFoundError, WorkspaceProblem):
            pass
        else:
            if current["path"] == path and current["content"] == proposal["content"]:
                return current["revision"]
    if decision == "reject":
        return None
    if project.revision != turn["project_revision"]:
        raise WorkspaceProblem("assistant_conflict", "Project settings changed. Generate a new QA draft.", 409)
    check_evidence(workspace, turn, proposal)

    def record_apply():
        proposal["apply_started"] = True
        store_conversation(root, conversation)

    try:
        return apply_proposal(workspace, proposal, qa_write_path, before_write=record_apply)
    except FileNotFoundError as error:
        raise WorkspaceProblem("edit_conflict", "The destination folder changed after generation.", 409) from error

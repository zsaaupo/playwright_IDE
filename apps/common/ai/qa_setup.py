"""Preview and apply user-reviewed setup using the installed Playwright report bundle."""
import json
import logging
from hashlib import sha256
from pathlib import Path

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from apps.files.storage import WorkspaceProblem, require_directory
from apps.projects.services import owned_project

from . import services, skill_files
from .qa import QA_INTENT, check_evidence
from .storage import history_root, load_conversation, store_conversation
from .workspace_tools import MAX_FILE_BYTES, redact

logger = logging.getLogger(__name__)
CONFIG = "playwright.eqa.config.cjs"
REPORT_CONFIG = "qa-report.config.json"
REPORT_ASSETS = "assets/qa-report/"
REPORT_DESTINATION = "qa/report/"
QA_COMMAND = "node qa/report/run-qa.cjs"
PLAYWRIGHT_VERSION = "1.66.1"
MAX_ASSET_BYTES = 256 * 1024


def conflict(message):
    raise WorkspaceProblem("qa_setup_conflict", message, 409)


def json_bytes(value):
    return (json.dumps(value, indent=2, ensure_ascii=True, allow_nan=False) + "\n").encode("ascii")


def revision(data):
    return sha256(data).hexdigest() if data is not None else None


def saved_bytes(workspace, path, *, max_bytes=None):
    try:
        actual, data = workspace.read_bytes(path, max_bytes=max_bytes)
    except FileNotFoundError:
        return None
    if actual.relative_to(workspace.root).as_posix() != path:
        conflict(f"Check the exact spelling and case of {path}.")
    return data


def report_assets():
    root = settings.BASE_DIR.resolve() / skill_files.BUNDLED.parent
    files = {}
    for name in skill_files.FILES:
        if not name.startswith(REPORT_ASSETS):
            continue
        source = root / name
        try:
            if source.resolve(strict=True) != source or not source.is_file():
                raise OSError
            with source.open("rb") as stream:
                data = stream.read(MAX_ASSET_BYTES + 1)
            if not 0 < len(data) <= MAX_ASSET_BYTES:
                raise OSError
        except OSError as error:
            raise WorkspaceProblem("qa_setup_bundle", "The installed Playwright report bundle is incomplete.", 503) from error
        files[REPORT_DESTINATION + name.removeprefix(REPORT_ASSETS)] = data
    return files


def package_with_qa(raw):
    if raw is None:
        package = {"private": True}
    else:
        try:
            text = raw.decode("utf-8-sig")
            package = json.loads(text)
            sections = ("scripts", "dependencies", "devDependencies")
            if (
                not isinstance(package, dict) or redact(text) != text
                or any(not isinstance(package.get(name, {}), dict) for name in sections)
            ):
                raise ValueError
            json_bytes(package)
        except (ValueError, RecursionError):
            conflict("Review package.json for invalid JSON, credentials or unexpected fields.")
    scripts = package.setdefault("scripts", {})
    if scripts.get("qa") != QA_COMMAND:
        if "preqa" in scripts or "postqa" in scripts:
            conflict("Review the existing preqa or postqa scripts before replacing the qa command.")
        if "qa" in scripts:
            if "qa:previous" in scripts or not isinstance(scripts["qa"], str):
                conflict("Resolve the existing qa and qa:previous commands before applying setup.")
            scripts["qa:previous"] = scripts["qa"]
        scripts["qa"] = QA_COMMAND
    scripts.setdefault("qa:report", "node qa/report/render.cjs")
    if "@playwright/test" not in package.get("dependencies", {}):
        package.setdefault("devDependencies", {}).setdefault("@playwright/test", PLAYWRIGHT_VERSION)
    return json_bytes(package)


def desired_setup(workspace, original_package, port, start_server):
    package = package_with_qa(original_package)
    origin = f"http://127.0.0.1:{port}"
    use = {
        "baseURL": origin, "browserName": "chromium", "channel": "chrome",
        "headless": False, "screenshot": "on", "trace": "retain-on-failure",
    }
    config = {
        "testDir": "./tests", "forbidOnly": True, "retries": 0, "workers": 1,
        "projects": [{"name": "chrome", "use": use}],
        "reporter": [["list"], ["./qa/report/reporter.cjs"]],
    }
    watched = {}
    if start_server:
        server = saved_bytes(workspace, "server.js")
        if server is None:
            conflict("server.js is missing. Start the project manually or choose a project with server.js.")
        watched["server.js"] = revision(server)
        config["webServer"] = {
            "command": "node server.js", "env": {"PORT": str(port)},
            "url": origin, "reuseExistingServer": False, "timeout": 30_000,
        }
    dependency_inputs = ["package.json"]
    try:
        lockfile, kind = workspace.existing("package-lock.json")
    except FileNotFoundError:
        pass
    else:
        if kind != "file" or lockfile.relative_to(workspace.root).as_posix() != "package-lock.json":
            conflict("Check the spelling and contents of package-lock.json.")
        dependency_inputs.append("package-lock.json")
    report = {
        "projectName": "Functional QA", "baseURL": origin, "allowedOrigins": [origin],
        "captureText": False, "captureScreenshots": True, "outputDir": "qa-reports",
        "testCommand": ["node", "node_modules/@playwright/test/cli.js", "test", "--config", CONFIG],
        "execution": {"setup": [{
            "name": "Local QA dependencies",
            "command": ["npm", "install", "--ignore-scripts", "--no-audit", "--no-fund"],
            "cache": {"inputs": dependency_inputs, "outputs": ["node_modules/@playwright/test/cli.js"]},
        }]},
        "reportServer": {"enabled": True, "openBrowser": True},
    }
    playwright_config = (
        b"const config = " + json_bytes(config).rstrip(b"\n") + b";\n"
        b"if (process.env.QA_RUN_DIR) {\n"
        b"  config.outputDir = require('node:path').join(process.env.QA_RUN_DIR, 'artifacts');\n"
        b"}\nmodule.exports = config;\n"
    )
    return {
        **report_assets(),
        CONFIG: playwright_config,
        REPORT_CONFIG: json_bytes(report),
        "package.json": package,
    }, watched


def preview_setup(workspace, turn, port, start_server, version):
    original_package = saved_bytes(workspace, "package.json", max_bytes=MAX_FILE_BYTES)
    files, watched = desired_setup(workspace, original_package, port, start_server)
    previous = turn.get("setup", {}).get("manifest", {})
    changes, preview = {}, []
    for path, content in files.items():
        if len(content) > workspace.max_bytes:
            conflict(f"{path} exceeds the workspace file size limit.")
        before = original_package if path == "package.json" else saved_bytes(workspace, path)
        if before == content:
            continue
        old_revision = revision(before)
        can_update = path in {CONFIG, REPORT_CONFIG} and previous.get(path) == old_revision
        if before is not None and path != "package.json" and not can_update:
            conflict(f"Existing {path} differs. Review and merge it before applying setup.")
        changes[path] = (before, content)
        entry = {"path": path, "action": "create" if before is None else "update", "revision": old_revision}
        if not path.startswith(REPORT_DESTINATION):
            entry.update(before=None if before is None else before.decode("utf-8-sig"), content=content.decode("ascii"))
        preview.append(entry)
    manifest = {path: revision(data) for path, data in files.items()}
    key = revision(json_bytes([turn["id"], version, port, start_server, manifest, watched, preview]))
    return changes, {"key": key, "changes": preview}, manifest, watched


def setup_destination(workspace, path):
    target = workspace.destination(path)
    if target.relative_to(workspace.root).as_posix() != path:
        conflict(f"Check the exact spelling and case of {path}.")
    return target


def publish_setup(workspace, changes, save_history):
    written, folders = [], []
    try:
        for path, (before, content) in changes.items():
            for parent in reversed(Path(path).parents):
                if parent == Path("."):
                    continue
                relative = parent.as_posix()
                try:
                    directory, kind = workspace.existing(relative)
                except FileNotFoundError:
                    directory = setup_destination(workspace, relative)
                    directory.mkdir()
                    folders.append(directory)
                else:
                    if kind != "folder" or directory.relative_to(workspace.root).as_posix() != relative:
                        conflict(f"Check the exact folder path at {relative}.")
            if before is None:
                target = setup_destination(workspace, path)
                stream = target.open("xb")
                try:
                    with stream:
                        stream.write(content)
                except OSError:
                    target.unlink(missing_ok=True)
                    raise
            else:
                workspace.save(path, content.decode("ascii"), revision(before))
            written.append(path)
        save_history()
    except Exception:
        # Undo files still matching this attempt. Keep unrelated changes from another writer.
        for path in reversed(written):
            before, content = changes[path]
            try:
                if saved_bytes(workspace, path) != content:
                    continue
                if before is None:
                    workspace.existing(path)[0].unlink()
                else:
                    workspace.save(path, before.decode("utf-8"), revision(content))
            except (OSError, WorkspaceProblem):
                logger.warning("Could not roll back a reviewed QA setup file")
        for directory in reversed(folders):
            try:
                require_directory(directory).rmdir()
            except (OSError, WorkspaceProblem):
                pass
        raise


@transaction.atomic
def configure_qa(user, project_id, conversation_id, turn_id, *, port, start_server, key=None):
    project = owned_project(user, project_id, lock=True)
    root = history_root(project)
    conversation = load_conversation(root, conversation_id)
    turn = next(
        (item for item in conversation["turns"] if item["id"] == str(turn_id) and item.get("intent") == QA_INTENT),
        None,
    )
    if turn is None:
        raise FileNotFoundError
    if project.revision != turn["project_revision"]:
        conflict("Project settings changed. Generate a new QA draft before applying setup.")
    workspace = services.draft_workspace(project)
    check_evidence(workspace, turn, {"path": ""})
    changes, preview, manifest, watched = preview_setup(workspace, turn, port, start_server, conversation["version"])
    if key is None:
        return preview
    if key != preview["key"]:
        conflict("The project changed. Preview the latest setup before applying.")
    turn["setup"] = {"port": port, "start_server": start_server, "manifest": manifest}
    turn["qa_script"] = "present"
    for path in turn["evidence"].keys() & manifest.keys():
        turn["evidence"][path] = manifest[path]
    conversation["version"] += 1
    conversation["updated_at"] = timezone.now().isoformat()

    def save_history():
        for path, expected in (manifest | watched).items():
            if revision(saved_bytes(workspace, path)) != expected:
                conflict(f"{path} changed while applying setup. Preview the current files and retry.")
        store_conversation(root, conversation)

    publish_setup(workspace, changes, save_history)
    return {"setup": {"port": port, "start_server": start_server}, "changed_paths": list(changes)}

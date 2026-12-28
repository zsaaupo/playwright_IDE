import codecs
import hashlib
import json
import logging
import ntpath
import os
import shutil
import stat
from collections import deque
from heapq import nsmallest
from pathlib import Path
from tempfile import NamedTemporaryFile, mkdtemp
from uuid import uuid4

from django.conf import settings

logger = logging.getLogger(__name__)

MAX_PATH = 512
MAX_DEPTH = 32
MAX_LIST_ENTRIES = 2_000
MAX_SEARCH_ENTRIES = 5_000
MAX_MATCHES = 100
MAX_EDITOR_SOURCES = 96
MAX_EDITOR_SOURCE_BYTES = 192 * 1024
MAX_EDITOR_CONTEXT_BYTES = 2 * 1024 * 1024
EDITOR_SOURCE_SUFFIXES = {".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs", ".json"}
EDITOR_OUTPUT_FOLDERS = {"node_modules", "playwright-report", "test-results"}
PRIVATE_NAMES = {".git", ".ssh", ".aws", ".agents", ".codex", ".npmrc", ".pypirc"}


class WorkspaceProblem(Exception):
    def __init__(self, code, message, status=400):
        super().__init__(message)
        self.code = code
        self.status = status


def valid_path_name(name):
    return (
        bool(name) and name not in {".", ".."} and "/" not in name and "\\" not in name
        and ":" not in name
        and not ntpath.isreserved(name) and not any(0xD800 <= ord(char) <= 0xDFFF for char in name)
    )


def valid_name(name):
    lower = name.casefold()
    dotenv = lower == ".env" or (lower.startswith(".env.") and lower != ".env.example")
    return (
        len(name) <= 255 and name == name.strip() and valid_path_name(name)
        and lower not in PRIVATE_NAMES and not lower.startswith(".eqa-")
        and not dotenv
    )


def components(value, *, allow_root=False, explorer=False) -> tuple[str, ...]:
    if value == "" and allow_root:
        return ()
    parts = tuple(value.split("/"))
    if explorer:
        valid = all(map(valid_path_name, parts))
    else:
        valid = len(value) <= MAX_PATH and len(parts) <= MAX_DEPTH and all(map(valid_name, parts))
    if not valid:
        raise WorkspaceProblem("invalid_path", "Enter a valid workspace-relative path.")
    return parts


def entry_kind(info, *, include_special=False):
    if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        return "link" if include_special else None
    if stat.S_ISDIR(info.st_mode):
        return "folder"
    if stat.S_ISREG(info.st_mode):
        if info.st_nlink == 1:
            return "file"
        return "link" if include_special else None
    return "special" if include_special else None


def require_directory(path):
    if entry_kind(path.lstat()) != "folder":
        raise WorkspaceProblem("unsafe_path", "The workspace path is unavailable.", 409)
    return path


def require_containment(path, root):
    resolved = path.resolve(strict=True)
    if resolved == root or not resolved.is_relative_to(root):
        raise WorkspaceProblem("unsafe_path", "The workspace path is unavailable.", 409)
    return resolved


def cleanup_staged(path, parent):
    try:
        require_containment(path, parent)
        kind = entry_kind(path.lstat())
        if kind == "folder":
            shutil.rmtree(path)
        elif kind == "file":
            path.unlink()
    except (OSError, WorkspaceProblem):
        logger.warning("Could not remove a staged workspace entry")


def discard_entry(path, parent):
    require_containment(path, parent)
    staged = parent / f".eqa-discard-{uuid4().hex}"
    path.rename(staged)
    cleanup_staged(staged, parent)


def workspace_path(owner_id, project_id, *, create=False):
    storage = settings.PRIVATE_STORAGE_ROOT
    if create:
        storage.mkdir(parents=True, exist_ok=True)
    require_directory(storage)
    parent = storage
    for name in ("workspaces", str(owner_id)):
        parent /= name
        if create:
            parent.mkdir(exist_ok=True)
        require_directory(parent)
    return parent / str(project_id)


def provision_workspace(owner_id, project_id):
    path = workspace_path(owner_id, project_id, create=True)
    try:
        return require_directory(path).resolve(strict=True)
    except FileNotFoundError:
        pass

    parent = path.parent.resolve(strict=True)
    staged = Path(mkdtemp(prefix=".eqa-init-", dir=parent))
    try:
        for folder in ("tests", "pages", "fixtures", "utils", "test-data"):
            (staged / folder).mkdir()
        package = {
            "name": "eqa-playwright-workspace",
            "private": True,
            "scripts": {"qa": "playwright test"},
            "devDependencies": {"@playwright/test": "1.66.1"},
        }
        (staged / "package.json").write_text(json.dumps(package, indent=2) + "\n", encoding="utf-8", newline="\n")
        (staged / "playwright.config.ts").write_text(
            "import { defineConfig } from '@playwright/test';\n\n"
            "export default defineConfig({\n"
            "  testDir: './tests',\n"
            "  reporter: [['list'], ['html', { open: 'never' }]],\n"
            "  use: { baseURL: process.env.EQA_BASE_URL },\n"
            "});\n",
            encoding="utf-8",
            newline="\n",
        )
        (staged / "README.md").write_text(
            "# Playwright workspace\n\n"
            "Keep test specs in `tests/`, page objects in `pages/`, "
            "and test data in `test-data/`.\n\n"
            "In the project terminal, run `npm.cmd install --ignore-scripts` and "
            "`npm.cmd exec -- playwright install` once. Set `$env:EQA_BASE_URL` "
            "to your target URL and run `npm.cmd run qa`.\n",
            encoding="utf-8",
            newline="\n",
        )
        require_containment(staged, parent)
        staged.rename(path)
    except BaseException:
        cleanup_staged(staged, parent)
        raise
    return require_directory(path).resolve(strict=True)


def discard_project_workspace(owner_id, project_id):
    try:
        path = workspace_path(owner_id, project_id)
        require_directory(path)
        discard_entry(path, path.parent.resolve(strict=True))
    except FileNotFoundError:
        return
    except (OSError, WorkspaceProblem):
        logger.warning("Could not remove a deleted project's private workspace")


def payload(relative, kind):
    return {"path": relative, "name": relative.rsplit("/", 1)[-1], "kind": kind}


def folder_order(entry):
    return (entry["kind"] != "folder", entry["name"].casefold(), entry["name"])


def content_digest(source, destination=None, *, binary=False):
    decoder = None if binary else codecs.getincrementaldecoder("utf-8")()
    digest = hashlib.sha256()
    try:
        while chunk := source.read(256 * 1024):
            if decoder is not None and "\0" in decoder.decode(chunk):
                raise UnicodeError
            digest.update(chunk)
            if destination is not None:
                destination.write(chunk)
        if decoder is not None:
            decoder.decode(b"", final=True)
    except UnicodeError as error:
        raise WorkspaceProblem("not_text", "This file cannot be edited as UTF-8 text.", 422) from error
    return digest.hexdigest()


class Workspace:
    def __init__(self, root, *, explorer=False):
        self.root = root
        self.max_bytes = settings.WORKSPACE_MAX_FILE_BYTES
        self.explorer = explorer

    def _components(self, relative, *, allow_root=False):
        return components(relative, allow_root=allow_root, explorer=self.explorer)

    def _valid_name(self, name):
        return valid_path_name(name) if self.explorer else valid_name(name)

    def existing(self, relative, *, allow_root=False):
        current = self.root
        kind = "folder"
        for name in self._components(relative, allow_root=allow_root):
            if kind != "folder":
                raise WorkspaceProblem("not_a_folder", "Choose a folder in this workspace.")
            current /= name
            kind = entry_kind(current.lstat())
            if kind is None:
                raise WorkspaceProblem("unsafe_path", "The workspace path is unavailable.", 409)
            current = require_containment(current, self.root)
            self._components(current.relative_to(self.root).as_posix())
        return current, kind

    def destination(self, relative):
        *parents, name = self._components(relative)
        directory, kind = self.existing("/".join(parents), allow_root=True)
        if kind != "folder":
            raise WorkspaceProblem("not_a_folder", "Choose a folder in this workspace.")
        candidate = directory / name
        self._components(candidate.relative_to(self.root).as_posix())
        return candidate

    def entries(self, folder):
        directory, kind = self.existing(folder, allow_root=True)
        if kind != "folder":
            raise WorkspaceProblem("not_a_folder", "Choose a folder in this workspace.")
        with os.scandir(directory) as children:
            for child in children:
                if not self._valid_name(child.name):
                    continue
                relative = (directory / child.name).relative_to(self.root).as_posix()
                if not self.explorer and (len(relative) > MAX_PATH or relative.count("/") >= MAX_DEPTH):
                    continue
                try:
                    # Windows DirEntry.stat() doesn't supply the file's link count.
                    kind = entry_kind(os.lstat(child.path), include_special=self.explorer)
                except FileNotFoundError:
                    continue
                if kind:
                    yield payload(relative, kind)

    def list_folder(self, folder, cursor=""):
        entries = self.entries(folder)
        if cursor:
            kind, separator, name = cursor.partition(":")
            kinds = {"folder", "file", "link", "special"} if self.explorer else {"folder", "file"}
            if not separator or kind not in kinds or not self._valid_name(name):
                raise WorkspaceProblem("invalid_cursor", "Use the next page link for this folder.")
            after = folder_order({"kind": kind, "name": name})
            entries = (entry for entry in entries if folder_order(entry) > after)
        items = nsmallest(MAX_LIST_ENTRIES + 1, entries, key=folder_order)
        more = len(items) > MAX_LIST_ENTRIES
        page = {"entries": items[:MAX_LIST_ENTRIES], "truncated": more}
        if more:
            last = page["entries"][-1]
            page["next_cursor"] = f"{last['kind']}:{last['name']}"
        return page

    def walk(self, *, exclude_folders=(), include_entry=None):
        folders = deque([""])
        while folders:
            for entry in self.entries(folders.popleft()):
                if include_entry is not None and not include_entry(entry):
                    continue
                if entry["kind"] == "folder" and entry["name"].casefold() not in exclude_folders:
                    folders.append(entry["path"])
                yield entry

    def search(self, query):
        matches = []
        query = query.casefold()
        for inspected, entry in enumerate(self.walk()):
            if inspected == MAX_SEARCH_ENTRIES:
                return {"entries": matches, "truncated": True}
            if query in entry["path"].casefold():
                if len(matches) == MAX_MATCHES:
                    return {"entries": matches, "truncated": True}
                matches.append(entry)
        return {"entries": matches, "truncated": False}

    def editor_context(self):
        files = []
        total_bytes = 0
        limited = False
        for inspected, entry in enumerate(self.walk(exclude_folders=EDITOR_OUTPUT_FOLDERS)):
            if inspected == MAX_SEARCH_ENTRIES:
                limited = True
                break
            if entry["kind"] != "file" or Path(entry["name"]).suffix.casefold() not in EDITOR_SOURCE_SUFFIXES:
                continue
            if len(files) == MAX_EDITOR_SOURCES:
                limited = True
                break
            try:
                source = self.read_text(entry["path"], max_bytes=MAX_EDITOR_SOURCE_BYTES)
            except WorkspaceProblem as error:
                if error.code not in {"file_too_large", "not_text"}:
                    raise
                limited = True
                continue
            total_bytes += len(source["content"].encode("utf-8"))
            if total_bytes > MAX_EDITOR_CONTEXT_BYTES:
                limited = True
                break
            files.append({"path": source["path"], "content": source["content"]})
        return {"files": files, "limited": limited}

    def open_file(self, relative):
        path, kind = self.existing(relative)
        if kind != "file":
            raise WorkspaceProblem("not_a_file", "Choose a file rather than a folder.")
        before = path.lstat()
        if entry_kind(before) != "file":
            raise WorkspaceProblem("unsafe_path", "The workspace path is unavailable.", 409)
        stream = path.open("rb")
        try:
            opened = os.fstat(stream.fileno())
            if entry_kind(opened) != "file" or not os.path.samestat(before, opened):
                raise WorkspaceProblem("unsafe_path", "The workspace entry changed. Refresh and try again.", 409)
        except BaseException:
            stream.close()
            raise
        return path, stream

    def read_bytes(self, relative, *, max_bytes=None):
        limit = self.max_bytes if max_bytes is None else min(self.max_bytes, max_bytes)
        path, stream = self.open_file(relative)
        with stream:
            contents = stream.read(limit + 1)
        if len(contents) > limit:
            raise WorkspaceProblem("file_too_large", "This file exceeds the workspace file size limit.", 413)
        return path, contents

    def read_text(self, relative, *, max_bytes=None):
        path, data = self.read_bytes(relative, max_bytes=max_bytes)
        try:
            contents = data.decode("utf-8")
            if "\x00" in contents:
                raise UnicodeError
        except UnicodeError as error:
            raise WorkspaceProblem("not_text", "This file cannot be edited as UTF-8 text.", 422) from error
        return {
            "path": path.relative_to(self.root).as_posix(),
            "content": contents, "revision": hashlib.sha256(data).hexdigest(),
        }

    def open_for_edit(self, relative, *, binary=False):
        path, stream = self.open_file(relative)
        try:
            revision = content_digest(stream, binary=binary)
            stream.seek(0)
        except BaseException:
            stream.close()
            raise
        return path, stream, revision

    def create(self, relative, kind):
        target = self.destination(relative)
        if kind == "folder":
            target.mkdir()
        else:
            target.touch(exist_ok=False)
        return payload(target.relative_to(self.root).as_posix(), kind)

    def create_text(self, relative, contents):
        target = self.destination(relative)
        data = self.encode_text(contents)
        stream = target.open("xb")
        try:
            with stream:
                stream.write(data)
        except OSError:
            target.unlink(missing_ok=True)
            raise
        return {"path": target.relative_to(self.root).as_posix(), "revision": hashlib.sha256(data).hexdigest()}

    def save(self, relative, contents, revision):
        path, current = self.read_bytes(relative)
        if hashlib.sha256(current).hexdigest() != revision:
            raise WorkspaceProblem("edit_conflict", "This file changed since you opened it. Reload to review the newer version.", 409)
        data = self.encode_text(contents)
        if data != current:
            staged = None
            try:
                with NamedTemporaryFile(prefix=".eqa-save-", dir=path.parent, delete=False) as stream:
                    staged = Path(stream.name)
                    stream.write(data)
                latest_path, latest = self.read_bytes(relative)
                if latest_path != path or latest != current:
                    raise WorkspaceProblem("edit_conflict", "This file changed while you were saving it.", 409)
                staged.replace(path)
            finally:
                if staged is not None:
                    staged.unlink(missing_ok=True)
        return {"path": path.relative_to(self.root).as_posix(), "revision": hashlib.sha256(data).hexdigest()}

    def save_uploaded_file(self, relative, upload, revision, *, binary=False):
        path, current = self.open_file(relative)
        with current:
            before = os.fstat(current.fileno())
            if hashlib.file_digest(current, "sha256").hexdigest() != revision:
                raise WorkspaceProblem("edit_conflict", "This file changed since you opened it. Reload to review the newer version.", 409)
        if upload.size > shutil.disk_usage(path.parent).free:
            raise WorkspaceProblem("storage_full", "There is not enough disk space to save this file.", 507)
        staged = None
        try:
            with NamedTemporaryFile(prefix=".eqa-save-", dir=path.parent, delete=False) as stream:
                staged = Path(stream.name)
                upload.file.seek(0)
                newer = content_digest(upload.file, stream, binary=binary)
            if newer != revision:
                latest = path.lstat()
                if (
                    not os.path.samestat(before, latest) or entry_kind(latest) != "file"
                    or latest.st_mtime_ns != before.st_mtime_ns or latest.st_size != before.st_size
                ):
                    raise WorkspaceProblem("edit_conflict", "This file changed while you were saving it.", 409)
                staged.replace(path)
        finally:
            if staged is not None:
                staged.unlink(missing_ok=True)
        return {"path": path.relative_to(self.root).as_posix(), "revision": newer}

    def encode_text(self, contents):
        try:
            data = contents.encode("utf-8")
        except UnicodeError as error:
            raise WorkspaceProblem("invalid_text", "Enter valid UTF-8 text.") from error
        if len(data) > self.max_bytes:
            raise WorkspaceProblem("file_too_large", "This file exceeds the workspace file size limit.", 413)
        return data

    def move(self, reference, destination):
        source, kind = self.existing(reference)
        target = self.destination(destination)
        if target.parent.is_relative_to(source):
            raise WorkspaceProblem("invalid_move", "A folder cannot be moved inside itself.")
        if source.as_posix() == target.as_posix():
            return payload(source.relative_to(self.root).as_posix(), kind)

        try:
            target.lstat()
        except FileNotFoundError:
            source.rename(target)
        else:
            if (
                os.name != "nt" or source.as_posix().casefold() != target.as_posix().casefold()
                or entry_kind(target.lstat()) != kind or not source.samefile(target)
            ):
                raise FileExistsError
            staged = source.with_name(f".eqa-rename-{uuid4().hex}")
            source.rename(staged)
            try:
                staged.rename(target)
            except OSError:
                staged.rename(source)
                raise
        return payload(target.relative_to(self.root).as_posix(), kind)

    def delete(self, relative):
        path, _ = self.existing(relative)
        discard_entry(path, path.parent)

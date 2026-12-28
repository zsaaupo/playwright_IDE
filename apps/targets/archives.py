import json
import lzma
import re
import shutil
import stat
import struct
import zlib
from compression.zstd import ZstdError
from dataclasses import dataclass
from pathlib import PurePosixPath
from zipfile import BadZipFile, LargeZipFile, ZipFile, ZipInfo

from apps.files.storage import WorkspaceProblem, valid_path_name

MAX_MANIFEST_BYTES = 128 * 1024
BLOCK_BYTES = 64 * 1024
ZIP_END = struct.Struct("<4s4H2LH")
ZIP64_LOCATOR = struct.Struct("<4sLQL")
ZIP64_END = struct.Struct("<4sQ2H2L4Q")
MARKERS = {"package.json", "manage.py", "requirements.txt", "pyproject.toml", "index.html", "playwright.config.ts"}


@dataclass(frozen=True)
class Member:
    info: ZipInfo
    parts: tuple[str, ...]
    directory: bool


def archive_end(source):
    size = source.seek(0, 2)
    end_size = min(size, ZIP_END.size + 65535)
    source.seek(size - end_size)
    tail = source.read(end_size)
    position = tail.rfind(b"PK\x05\x06")
    if position < 0 or len(tail) - position < ZIP_END.size:
        raise BadZipFile
    _, disk, directory_disk, disk_count, entry_count, directory_size, start, comment = ZIP_END.unpack_from(tail, position)
    if position + ZIP_END.size + comment != len(tail):
        raise BadZipFile
    directory_end = size - end_size + position
    if directory_end >= ZIP64_LOCATOR.size:
        source.seek(directory_end - ZIP64_LOCATOR.size)
        locator = source.read(ZIP64_LOCATOR.size)
        if locator.startswith(b"PK\x06\x07"):
            _, locator_disk, offset, disks = ZIP64_LOCATOR.unpack(locator)
            if locator_disk or disks != 1 or offset + ZIP64_END.size != directory_end - ZIP64_LOCATOR.size:
                raise BadZipFile
            source.seek(offset)
            signature, record_size, _, _, disk, directory_disk, disk_count, entry_count, directory_size, start = (
                ZIP64_END.unpack(source.read(ZIP64_END.size))
            )
            if signature != b"PK\x06\x06" or record_size != ZIP64_END.size - 12:
                raise BadZipFile
            directory_end = offset
    if disk or directory_disk or disk_count != entry_count or directory_end != start + directory_size:
        raise BadZipFile
    source.seek(0)
    return entry_count


def source_path(name, *, allow_root=False):
    parts = PurePosixPath(name).parts
    if not all(map(valid_path_name, parts)) or (not parts and not (name and allow_root)):
        raise WorkspaceProblem("invalid_path", "Use a relative path with names the workspace filesystem supports.")
    return parts


def member_path(info):
    original = info.orig_filename
    relative = original.replace("\\", "/")
    directory = relative.endswith("/")
    try:
        parts = source_path(relative, allow_root=directory)
    except WorkspaceProblem as error:
        preview = original if len(original) <= 120 else original[:117] + "..."
        raise WorkspaceProblem(
            error.code,
            f"The ZIP entry {preview!r} cannot be imported. {error}",
            error.status,
        ) from error
    kind = stat.S_IFMT(info.external_attr >> 16)
    expected = stat.S_IFDIR if directory else stat.S_IFREG
    if kind not in {0, expected} or info.external_attr & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise WorkspaceProblem("archive_link", "The archive contains links or special entries.")
    if info.flag_bits & 1:
        raise WorkspaceProblem("archive_format", "Choose an unencrypted ZIP.")
    if directory and info.file_size:
        raise BadZipFile
    return Member(info, parts, directory)


def register_path(parts, directory, explicit, paths):
    canonical = tuple(part.casefold() for part in parts)
    if canonical in explicit:
        raise WorkspaceProblem("archive_duplicate", "The project contains duplicate or case-equivalent names.")
    explicit.add(canonical)
    for index, (key, name) in enumerate(zip(canonical, parts, strict=True)):
        is_directory = directory or index < len(parts) - 1
        registered_name, children = paths.setdefault(key, (name, {} if is_directory else None))
        if registered_name != name or (children is not None) != is_directory:
            raise WorkspaceProblem("archive_conflict", "The project contains conflicting files or folders.")
        paths = children


def validated_members(archive, expected_count):
    infos = archive.infolist()
    if len(infos) != expected_count:
        raise BadZipFile
    explicit = set()
    paths = {}
    total = 0
    members = []
    for info in infos:
        member = member_path(info)
        register_path(member.parts, member.directory, explicit, paths)
        total += info.file_size
        members.append(member)
    return members, total


def node_profile(read, files):
    try:
        package = json.loads(read(files["package.json"]))
        if not isinstance(package, dict):
            raise ValueError
    except (ValueError, RecursionError):
        return "Node.js", "", "package.json could not be read as JSON."
    names = set()
    for key in ("dependencies", "devDependencies"):
        if isinstance(package.get(key), dict):
            names.update(package[key])
    framework = next((label for name, label in (
        ("next", "Next.js"), ("vite", "Vite"), ("express", "Express"),
        ("@angular/core", "Angular"), ("nuxt", "Nuxt"),
    ) if name in names), "Node.js")
    manager = next((label for path, label in (
        ("package-lock.json", "npm"), ("npm-shrinkwrap.json", "npm"),
        ("pnpm-lock.yaml", "pnpm"), ("yarn.lock", "Yarn"),
    ) if path in files), "")
    scripts = package.get("scripts")
    entry = next((name for name in ("start", "dev") if isinstance(scripts, dict) and isinstance(scripts.get(name), str)), "")
    if not manager:
        note = "A dependency lockfile was not found in the application root."
    elif not entry:
        note = "No start or dev script was found. Review package.json in your deployment environment."
    else:
        note = f"The package declares a {entry} script. Review it before deployment."
    return framework, manager, note


def application_profile(files, read):
    roots = {(): {}}
    for parts, item in files:
        if len(parts) <= 2:
            roots.setdefault(parts[:-1], {})[parts[-1].casefold()] = item
    candidates = [root for root, files in roots.items() if MARKERS.intersection(files)]
    if () in candidates:
        root = ()
    elif len(candidates) == 1:
        root = candidates[0]
    else:
        note = "Multiple application roots were detected." if candidates else "No recognized application manifest was found."
        return {"framework": "Unknown", "root": "", "package_manager": "", "diagnostic": note}
    files = roots[root]
    if "package.json" in files:
        framework, manager, note = node_profile(read, files)
    elif "manage.py" in files:
        framework, manager, note = "Django", "", "Review the dependencies and database configuration before deployment."
    elif {"requirements.txt", "pyproject.toml"}.intersection(files):
        requirements = " ".join(read(files[name]) for name in ("requirements.txt", "pyproject.toml") if name in files)
        framework = next((name for name in ("FastAPI", "Flask", "Django") if re.search(rf"\b{name}\b", requirements, re.I)), "Python")
        manager, note = "", "Review the application entry point and dependency specifications before deployment."
    elif "index.html" in files:
        framework, manager, note = "Static site", "", "The application root contains index.html."
    else:
        framework, manager, note = "Playwright", "", "The application root contains playwright.config.ts."
    return {"framework": framework, "root": "/".join(root) or ".", "package_manager": manager, "diagnostic": note}


def read_manifest(stream):
    try:
        data = stream.read(MAX_MANIFEST_BYTES + 1)
        return data.decode("utf-8-sig") if len(data) <= MAX_MANIFEST_BYTES else ""
    except UnicodeError:
        return ""


def require_free_space(destination, needed):
    if needed > shutil.disk_usage(destination).free:
        raise WorkspaceProblem("storage_full", "There is not enough disk space to import the project.", 507)


def ensure_directory(path):
    try:
        path.mkdir(parents=True, exist_ok=True)
    except (FileExistsError, NotADirectoryError) as error:
        raise WorkspaceProblem("archive_conflict", "The project contains conflicting files or folders.") from error
    if path.resolve(strict=True) != path:
        raise WorkspaceProblem("archive_conflict", "An imported directory name resolves to a different path.")


def copy_file(incoming, target, declared_size):
    expanded = 0
    ensure_directory(target.parent)
    try:
        output = target.open("xb")
    except FileExistsError as error:
        raise WorkspaceProblem("archive_conflict", "The project contains conflicting files or folders.") from error
    with output:
        while block := incoming.read(BLOCK_BYTES):
            expanded += len(block)
            if expanded > declared_size:
                raise WorkspaceProblem("source_size", "A project file did not match its declared size.")
            output.write(block)
    if expanded != declared_size:
        raise WorkspaceProblem("source_size", "A project file did not match its declared size.")
    return expanded


def extract_archive(source, destination):
    """Expand the approved entries into a newly created private workspace."""
    try:
        count = archive_end(source)
        with ZipFile(source) as archive:
            members, declared_total = validated_members(archive, count)
            require_free_space(destination, declared_total)

            def read_member(info):
                with archive.open(info) as stream:
                    return read_manifest(stream)

            profile = application_profile(
                ((member.parts, member.info) for member in members if not member.directory), read_member,
            )
            wrapper = profile["root"]
            strip_wrapper = wrapper not in {"", "."} and all(
                not member.parts or member.parts[0] == wrapper for member in members
            )
            total = 0
            for member in members:
                parts = member.parts[1:] if strip_wrapper else member.parts
                target = destination.joinpath(*parts)
                with archive.open(member.info) as incoming:
                    if member.directory:
                        if incoming.read(1):
                            raise BadZipFile
                        ensure_directory(target)
                        continue
                    total += copy_file(incoming, target, member.info.file_size)
            if total != declared_total:
                raise BadZipFile
            if strip_wrapper:
                profile["root"] = "."
    except NotImplementedError as error:
        raise WorkspaceProblem("archive_format", "The ZIP uses an unsupported compression method or feature.") from error
    except (BadZipFile, LargeZipFile, EOFError, UnicodeError, struct.error, zlib.error, lzma.LZMAError, ZstdError) as error:
        raise WorkspaceProblem("invalid_zip", "Choose a complete, single-volume ZIP archive.") from error
    return {**profile, "files": sum(not member.directory for member in members), "expanded_bytes": total}


def extract_folder(files, names, destination):
    if not files or len(files) != len(names):
        raise WorkspaceProblem("folder_entries", "Choose a project folder with a valid file list.")
    manifest = []
    explicit = set()
    paths = {}
    for name, upload in zip(names, files, strict=True):
        if not isinstance(name, str):
            raise WorkspaceProblem("invalid_path", "Enter a valid project-relative path.")
        parts = source_path(name)
        register_path(parts, False, explicit, paths)
        manifest.append((parts, upload))
    require_free_space(destination, sum(upload.size for _, upload in manifest))
    total = 0
    for parts, upload in manifest:
        upload.file.seek(0)
        total += copy_file(upload.file, destination.joinpath(*parts), upload.size)

    def read_upload(upload):
        upload.file.seek(0)
        return read_manifest(upload.file)

    profile = application_profile(manifest, read_upload)
    return {**profile, "files": len(manifest), "expanded_bytes": total}

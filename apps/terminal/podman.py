"""Local Podman terminals with a bounded, disposable copy of an owned project."""

import io
import json
import re
import shutil
import subprocess
import tarfile
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryFile
from threading import Lock
from uuid import uuid4

from django.conf import settings

from apps.files.storage import Workspace, WorkspaceProblem

from .windows import WindowsPTY, shell_environment


IMAGE = "localhost/eqa-terminal:1.66.1"
BOOT_LOCK = Lock()
MAX_PROJECT_BYTES = 64 * 1024 * 1024
MAX_ENTRIES = 4096
EXCLUDED_FOLDERS = {"node_modules", "venv", "__pycache__", "test-results", "playwright-report", "secrets", "credentials"}
RUNTIME_MOUNTS = {"/", "/dev", "/dev/pts", "/dev/mqueue", "/dev/shm", "/dev/console", "/dev/null",
                  "/etc/hosts", "/etc/hostname", "/etc/resolv.conf", "/run/.containerenv"}
PRIVATE_TMPFS = {"/workspace", "/tmp", "/run", "/var/tmp"}


class PodmanUnavailable(Exception):
    pass


@contextmanager
def workspace_archive(cwd):
    workspace = Workspace(cwd)
    scanned = 0
    remaining = MAX_PROJECT_BYTES

    def include(entry):
        nonlocal scanned
        scanned += 1
        if scanned > MAX_ENTRIES:
            raise PodmanUnavailable("This project has too many entries for an isolated terminal snapshot.")
        name = entry["name"].casefold()
        return not name.startswith(".") and (entry["kind"] != "folder" or name not in EXCLUDED_FOLDERS)

    with TemporaryFile() as copy:
        with tarfile.open(fileobj=copy, mode="w") as archive:
            for entry in workspace.walk(include_entry=include):
                path = entry["path"]
                member = tarfile.TarInfo(path)
                if entry["kind"] == "folder":
                    member.type = tarfile.DIRTYPE
                    member.mode = 0o755
                    archive.addfile(member)
                    continue
                with workspace.open_file(path)[1] as source:
                    content = source.read(remaining + 1)
                if len(content) > remaining:
                    raise PodmanUnavailable("This project exceeds the 64 MiB isolated terminal snapshot limit.")
                remaining -= len(content)
                member.size = len(content)
                member.mode = 0o644
                archive.addfile(member, io.BytesIO(content))
        copy.seek(0)
        yield copy


class PodmanMachine:
    def __init__(self):
        executable = shutil.which("podman.exe", path=shell_environment().get("PATH", ""))
        if not executable:
            raise PodmanUnavailable("Install Podman and initialize a rootless Podman machine to open this terminal.")
        self.executable = Path(executable).resolve(strict=True)
        self.name = settings.TERMINAL_PODMAN_MACHINE
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,62}", self.name):
            raise PodmanUnavailable("Configure a valid local Podman machine name.")
        self.connection = ["--connection", self.name]

    def command(self, *args, error, timeout=20, stdin=None):
        try:
            result = subprocess.run(
                [str(self.executable), *args], cwd=settings.BASE_DIR, env=shell_environment(),
                stdin=stdin if stdin is not None else subprocess.DEVNULL, stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL, timeout=timeout, check=True,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
        except (OSError, subprocess.SubprocessError) as cause:
            raise PodmanUnavailable(error) from cause
        return result.stdout.decode("utf-8", errors="replace").strip()

    def run(self, *args, **kwargs):
        return self.command(*self.connection, *args, **kwargs)

    def ensure_ready(self):
        with BOOT_LOCK:
            state = self.command(
                "machine", "inspect", "--format", "{{.State}} {{.Rootful}}", self.name,
                error="Initialize the configured Podman machine before opening a terminal.",
            ).split()
            if len(state) != 2 or state[1] != "false":
                raise PodmanUnavailable("The terminal requires a rootless Podman machine.")
            if state[0] != "running":
                self.command(
                    "machine", "start", "--update-connection=false", self.name,
                    error="The Podman machine could not start. Check Podman Desktop and retry.", timeout=100,
                )
            if self.run(
                "info", "--format", "{{.Host.Security.Rootless}}",
                error="The configured Podman connection is unavailable.",
            ) != "true":
                raise PodmanUnavailable("The terminal requires a rootless Podman connection.")
            self.run("image", "exists", IMAGE, error="Build the eQA Podman terminal image before opening a terminal.")

    def verify_mounts(self, name):
        message = "Podman could not verify that the terminal has only private temporary filesystems."
        raw = self.run("container", "inspect", "--format", "{{json .Mounts}}", name, error=message)
        try:
            mounts = json.loads(raw)
        except (ValueError, RecursionError) as cause:
            raise PodmanUnavailable(message) from cause
        if mounts is not None and (not isinstance(mounts, list) or any(
            not isinstance(mount, dict) or mount.get("Type") != "tmpfs" for mount in mounts
        )):
            raise PodmanUnavailable(message)
        # Runtime defaults can add mounts that the container's mount list omits.
        mountinfo = self.run("exec", name, "/bin/cat", "/proc/self/mountinfo", error=message)
        private_mounts = set()
        readonly_root = False
        for line in mountinfo.splitlines():
            entry, separator, filesystem = line.partition(" - ")
            fields = entry.split()
            if not separator or len(fields) < 6:
                raise PodmanUnavailable(message)
            destination = fields[4]
            kind = filesystem.split(" ", 1)[0]
            if destination == "/":
                readonly_root = "ro" in fields[5].split(",")
            if destination in PRIVATE_TMPFS and kind == "tmpfs":
                private_mounts.add(destination)
            elif destination in RUNTIME_MOUNTS:
                continue
            elif (
                (destination in {"/proc", "/sys"} or destination.startswith(("/proc/", "/sys/")))
                and kind in {"proc", "sysfs", "cgroup", "cgroup2", "tmpfs", "devtmpfs"}
            ):
                continue
            else:
                raise PodmanUnavailable(message)
        if not readonly_root or not {"/workspace", "/tmp"} <= private_mounts:
            raise PodmanUnavailable(message)

    def remove(self, name):
        self.run("rm", "--force", "--ignore", name, error="The Podman terminal cleanup command failed.", timeout=10)


class PodmanTerminal(WindowsPTY):
    def __init__(self, cwd, cols, rows):
        self.machine = PodmanMachine()
        self.name = f"eqa-terminal-{uuid4().hex}"
        self.machine.ensure_ready()
        try:
            with workspace_archive(cwd) as copy:
                self.machine.run(
                    "run", "--detach", "--rm", "--name", self.name, "--label=io.eqa.terminal=true",
                    "--pull=never", "--network=none", "--http-proxy=false", "--security-opt=no-new-privileges",
                    "--cap-drop=ALL", "--user=1000:1000", "--pid=private", "--ipc=private", "--uts=private",
                    "--read-only", "--image-volume=ignore", "--no-healthcheck", "--log-driver=none",
                    "--pids-limit=256", "--memory=1536m", "--cpus=2", "--shm-size=256m",
                    "--tmpfs=/workspace:rw,nodev,nosuid,size=512m,mode=1777",
                    "--tmpfs=/tmp:rw,nodev,nosuid,size=512m,mode=1777",
                    "--workdir=/workspace", "--env=HOME=/tmp", "--entrypoint=/bin/sleep", IMAGE, "3600",
                    error="Podman could not create the isolated terminal with the required security settings.",
                )
                self.machine.verify_mounts(self.name)
                self.machine.run(
                    "exec", "--interactive", self.name, "/bin/sh", "-c",
                    "tar --extract --file=- --directory=/workspace --no-same-owner --no-same-permissions "
                    "&& ln -s /opt/eqa/node_modules /workspace/node_modules",
                    stdin=copy, error="Podman could not load the saved project files into the terminal.",
                )
            super().__init__(
                self.machine.executable,
                [*self.machine.connection, "exec", "--interactive", "--tty", "--detach-keys=", self.name,
                 "/bin/bash", "--noprofile", "--norc"],
                settings.BASE_DIR, cols, rows,
            )
        except BaseException as error:
            try:
                self.machine.remove(self.name)
            except PodmanUnavailable:
                error.add_note("The terminal container is configured to expire automatically after one hour.")
            if isinstance(error, (OSError, WorkspaceProblem)):
                raise PodmanUnavailable("The project could not be opened in an isolated Podman terminal.") from error
            raise

    def close(self):
        try:
            super().close()
        finally:
            self.machine.remove(self.name)

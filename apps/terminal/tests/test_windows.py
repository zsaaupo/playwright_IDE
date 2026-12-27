import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from django.test import SimpleTestCase

from apps.terminal.windows import WindowsTerminal


class FakeWinptyError(Exception):
    pass


class WindowsTerminalTests(SimpleTestCase):
    def setUp(self):
        self.pty = MagicMock(pid=5432)
        self.pty.spawn.return_value = True
        self.job = MagicMock()
        self.process_handle = MagicMock()
        self.api = MagicMock()
        self.api.OpenProcess.return_value = self.process_handle
        self.jobs = MagicMock(
            JobObjectExtendedLimitInformation=9,
            JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE=0x2000,
        )
        self.jobs.CreateJobObject.return_value = self.job
        self.jobs.QueryInformationJobObject.return_value = {"BasicLimitInformation": {"LimitFlags": 4}}
        self.pty_factory = MagicMock(return_value=self.pty)
        self.enterContext(patch.dict(sys.modules, {
            "win32api": self.api,
            "win32con": SimpleNamespace(PROCESS_SET_QUOTA=0x100, PROCESS_TERMINATE=1),
            "win32job": self.jobs,
            "winpty": SimpleNamespace(
                Backend=SimpleNamespace(ConPTY=0), PTY=self.pty_factory, WinptyError=FakeWinptyError,
            ),
        }))
        self.enterContext(patch("apps.terminal.windows.os", SimpleNamespace(environ={
            "SystemRoot": r"C:\Windows", "PATH": r"C:\Windows\System32",
            "DB_PASSWORD": "database-secret", "SECRET_KEY": "django-secret",
        })))

    def test_shell_starts_in_workspace_with_sanitized_environment_and_owned_job(self):
        workspace = Path("private") / "project"
        terminal = WindowsTerminal(workspace, 100, 28)
        try:
            self.pty_factory.assert_called_once_with(100, 28, backend=0)
            args, kwargs = self.pty.spawn.call_args
            self.assertEqual(Path(args[0]).name, "powershell.exe")
            self.assertEqual(kwargs["cwd"], str(workspace))
            self.assertIn("-NoProfile", kwargs["cmdline"])
            self.assertIn("TERM=xterm-256color", kwargs["env"])
            self.assertIn("PATH=", kwargs["env"])
            self.assertNotIn("database-secret", kwargs["env"])
            self.assertNotIn("django-secret", kwargs["env"])
            self.api.OpenProcess.assert_called_once_with(0x101, False, self.pty.pid)
            self.jobs.SetInformationJobObject.assert_called_once_with(
                self.job, 9, {"BasicLimitInformation": {"LimitFlags": 0x2004}},
            )
            self.jobs.AssignProcessToJobObject.assert_called_once_with(self.job, self.process_handle)
            self.process_handle.Close.assert_called_once()
        finally:
            terminal.close()

        self.job.Close.assert_called_once()
        self.assertIsNone(terminal.pty)

    def test_assignment_failure_terminates_the_owned_process_and_releases_handles(self):
        self.jobs.AssignProcessToJobObject.side_effect = PermissionError("synthetic assignment error")

        with self.assertRaises(PermissionError):
            WindowsTerminal(Path("private"), 80, 24)

        self.api.TerminateProcess.assert_called_once_with(self.process_handle, 1)
        self.process_handle.Close.assert_called_once()
        self.job.Close.assert_called_once()

    def test_native_read_write_and_resize_handle_output_and_eof(self):
        terminal = WindowsTerminal(Path("private"), 80, 24)
        try:
            self.pty.read.return_value = "PS workspace> "
            self.assertEqual(terminal.poll(), ("PS workspace> ", False))
            terminal.write("Get-Location\r")
            terminal.resize(120, 40)
            self.pty.read.assert_called_once_with(blocking=False)
            self.pty.write.assert_called_once_with("Get-Location\r")
            self.pty.set_size.assert_called_once_with(120, 40)

            self.pty.read.side_effect = FakeWinptyError("synthetic EOF")
            self.pty.isalive.return_value = False
            self.assertEqual(terminal.poll(), ("", True))
        finally:
            terminal.close()

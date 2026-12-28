import os
from pathlib import Path
from subprocess import list2cmdline

SHELL_ENVIRONMENT = {
    "APPDATA", "COMPUTERNAME", "COMSPEC", "HOMEDRIVE", "HOMEPATH", "LOCALAPPDATA",
    "NUMBER_OF_PROCESSORS", "OS", "PATH", "PATHEXT", "PROCESSOR_ARCHITECTURE", "PROGRAMDATA",
    "PROGRAMFILES", "PROGRAMFILES(X86)", "SYSTEMDRIVE", "SYSTEMROOT", "TEMP", "TMP",
    "USERDOMAIN", "USERNAME", "USERPROFILE", "WINDIR",
}


def shell_environment():
    environment = {name: value for name, value in os.environ.items() if name.upper() in SHELL_ENVIRONMENT}
    environment["TERM"] = "xterm-256color"
    return environment


class WindowsPTY:
    def __init__(self, executable, args, cwd, cols, rows):
        import win32api
        import win32con
        import win32job
        from winpty import Backend, PTY

        environment = shell_environment()
        env = "\0".join(f"{name}={value}" for name, value in sorted(environment.items())) + "\0"
        job = win32job.CreateJobObject(None, "")
        process_handle = None
        try:
            limits = win32job.QueryInformationJobObject(job, win32job.JobObjectExtendedLimitInformation)
            limits["BasicLimitInformation"]["LimitFlags"] |= win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            win32job.SetInformationJobObject(job, win32job.JobObjectExtendedLimitInformation, limits)
            pty = PTY(cols, rows, backend=Backend.ConPTY)
            cmdline = " " + list2cmdline(args)
            if not pty.spawn(str(executable), cmdline=cmdline, cwd=str(cwd), env=env) or not pty.pid:
                raise OSError("The terminal process could not be started.")
            process_handle = win32api.OpenProcess(win32con.PROCESS_SET_QUOTA | win32con.PROCESS_TERMINATE, False, pty.pid)
            win32job.AssignProcessToJobObject(job, process_handle)
        except Exception:
            try:
                if process_handle is not None:
                    win32api.TerminateProcess(process_handle, 1)
            finally:
                job.Close()
            raise
        finally:
            if process_handle is not None:
                process_handle.Close()
        self.pty = pty
        self.job = job

    def poll(self):
        from winpty import WinptyError

        try:
            text = self.pty.read(blocking=False)
        except WinptyError:
            if self.pty.isalive() and not self.pty.iseof():
                raise
            return "", True
        return text, not text and (self.pty.iseof() or not self.pty.isalive())

    def write(self, text):
        self.pty.write(text)

    def resize(self, cols, rows):
        self.pty.set_size(cols, rows)

    def close(self):
        try:
            self.job.Close()
        finally:
            self.pty = None


class WindowsTerminal(WindowsPTY):
    def __init__(self, cwd, cols, rows):
        system_root = Path(os.environ.get("SystemRoot", r"C:\Windows"))
        powershell = system_root / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
        super().__init__(powershell, ["-NoLogo", "-NoProfile"], cwd, cols, rows)

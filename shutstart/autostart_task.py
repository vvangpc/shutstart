"""Task Scheduler-based autostart with highest privileges for silent UAC-free elevation.

Why this exists: HKCU\\Run gives a normal-user token, so ShutStart can't terminate
SYSTEM-owned processes (e.g. AweSun.exe, awesun_guard.exe, ToDesk_Service.exe).
The only Windows-sanctioned way to get an admin token at logon without prompting
for UAC every boot is a pre-authorised Task Scheduler task with "Run with highest
privileges". Creating/deleting such a task itself needs admin, so those ops go
through ShellExecuteW runas (one UAC prompt per toggle). Once created, every
subsequent logon-triggered run is silent.

The task is registered from an XML definition rather than ``schtasks /sc
onlogon`` flags, because the flag form silently picks bad defaults:
"start only on AC power" (never runs on a laptop booted on battery), priority 7
(below normal — inherited by every B-item we launch), a trigger for *any*
user's logon, and — when a standard user approves UAC with an admin account —
a task owned by that admin instead of the user.
"""
from __future__ import annotations

import logging
import os
import subprocess
import tempfile
import time
import uuid
from pathlib import Path
from xml.sax.saxutils import escape

from . import winutil

log = logging.getLogger(__name__)

TASK_NAME = r"\ShutStart\ShutStart Logon"

# Hide subprocess.run console windows on Windows.
_CREATE_NO_WINDOW = 0x08000000


def _schtasks_query() -> subprocess.CompletedProcess:
    return subprocess.run(
        ["schtasks", "/query", "/tn", TASK_NAME],
        capture_output=True,
        text=True,
        check=False,
        creationflags=_CREATE_NO_WINDOW,
    )


def is_enabled() -> bool:
    """Return True iff the logon task exists. Does not need admin."""
    try:
        rv = _schtasks_query()
    except OSError:
        return False
    return rv.returncode == 0


def _cmd_quote(s: str) -> str:
    """Make a path safe inside a double-quoted .bat argument."""
    return s.replace("%", "%%")


def _run_schtasks_elevated(schtasks_args: str, timeout: float = 30.0) -> bool:
    """Run `schtasks <args>` in an elevated shell. Returns True on exit code 0.

    We can't capture exit codes from ShellExecuteW directly, so we wrap the command
    in a temp .bat that writes a marker file on success and poll for it.
    """
    tmp_dir = Path(tempfile.gettempdir())
    suffix = uuid.uuid4().hex[:8]
    bat_path = tmp_dir / f"shutstart_schtasks_{suffix}.bat"
    marker = tmp_dir / f"shutstart_schtasks_{suffix}.ok"

    bat_path.write_text(
        "@echo off\r\n"
        f"schtasks {schtasks_args}\r\n"
        f'if %errorlevel%==0 (type nul > "{_cmd_quote(str(marker))}")\r\n',
        encoding="mbcs",
    )

    try:
        try:
            rv = winutil.shell_execute("runas", str(bat_path), None, None, winutil.SW_HIDE)
        except OSError as e:
            log.exception("ShellExecuteW failed: %s", e)
            return False

        if rv <= 32:
            if rv == winutil.SE_ERR_ACCESSDENIED:
                log.info("User denied UAC for schtasks operation")
            else:
                log.warning("ShellExecuteW returned %s", rv)
            return False

        deadline = time.time() + timeout
        while time.time() < deadline:
            if marker.exists():
                return True
            time.sleep(0.2)

        log.warning("schtasks marker not produced within %ss", timeout)
        return False
    finally:
        for p in (bat_path, marker):
            try:
                p.unlink(missing_ok=True)
            except OSError:
                pass


def task_xml(argv: list[str], user: str) -> str:
    """Task Scheduler 1.2 definition: logon of ``user``, highest privileges."""
    program = argv[0]
    arguments = " ".join(f'"{a}"' for a in argv[1:])
    workdir = os.path.dirname(program)
    args_xml = f"\n      <Arguments>{escape(arguments)}</Arguments>" if arguments else ""
    return f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo>
    <Description>ShutStart: run at logon with highest privileges</Description>
  </RegistrationInfo>
  <Triggers>
    <LogonTrigger>
      <Enabled>true</Enabled>
      <UserId>{escape(user)}</UserId>
    </LogonTrigger>
  </Triggers>
  <Principals>
    <Principal id="Author">
      <UserId>{escape(user)}</UserId>
      <LogonType>InteractiveToken</LogonType>
      <RunLevel>HighestAvailable</RunLevel>
    </Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <AllowHardTerminate>true</AllowHardTerminate>
    <StartWhenAvailable>false</StartWhenAvailable>
    <RunOnlyIfNetworkAvailable>false</RunOnlyIfNetworkAvailable>
    <IdleSettings>
      <StopOnIdleEnd>false</StopOnIdleEnd>
      <RestartOnIdle>false</RestartOnIdle>
    </IdleSettings>
    <AllowStartOnDemand>true</AllowStartOnDemand>
    <Enabled>true</Enabled>
    <Hidden>false</Hidden>
    <RunOnlyIfIdle>false</RunOnlyIfIdle>
    <WakeToRun>false</WakeToRun>
    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>
    <Priority>4</Priority>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>{escape(program)}</Command>{args_xml}
      <WorkingDirectory>{escape(workdir)}</WorkingDirectory>
    </Exec>
  </Actions>
</Task>
"""


def create(argv: list[str]) -> bool:
    """Create (or replace) the logon task. Prompts UAC. Returns True on success.

    ``argv`` is the program plus arguments (see autostart.launch_argv). The
    user is resolved here, in the non-elevated process, so the task belongs to
    whoever is logged in even if UAC was approved with another admin account.
    """
    xml_path = Path(tempfile.gettempdir()) / f"shutstart_task_{uuid.uuid4().hex[:8]}.xml"
    try:
        # schtasks /xml wants UTF-16 with a BOM, like Task Scheduler's own exports.
        xml_path.write_text(task_xml(argv, winutil.current_user_sam()), encoding="utf-16")
        args = (
            f'/create /tn "{TASK_NAME}" /xml "{_cmd_quote(str(xml_path))}" /f'
        )
        return _run_schtasks_elevated(args)
    except OSError:
        log.exception("Failed to prepare task XML")
        return False
    finally:
        try:
            xml_path.unlink(missing_ok=True)
        except OSError:
            pass


def delete() -> bool:
    """Delete the logon task. Prompts UAC. Returns True on success.

    Returns True if the task is already absent (treated as a no-op success).
    """
    if not is_enabled():
        return True
    args = f'/delete /tn "{TASK_NAME}" /f'
    return _run_schtasks_elevated(args)

# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Configuration management for EDA Agent MCP Server.

Single source of truth: ``mcp_config.json`` lives in the workspace directory
and is read by both Python and the Altium DelphiScript at startup. Python
also writes/updates the file when configuration changes so that the next
Altium script run picks up the new values.
"""

import json
import logging
import os
import subprocess
import sys
from pathlib import Path
from typing import Optional

logger = logging.getLogger("eda_agent.config")
from pydantic import BaseModel, Field
from eda_agent.atomicfile import replace_with_retry


# Pointer file that the DelphiScript reads to find the workspace dir.
# DelphiScript can't read environment variables, so Python writes the
# absolute path here and the script reads it. See scripts/altium/Main.pas:
# ResolveDefaultWorkspaceDir for the reader side.
#
# This path is MACHINE-GLOBAL and shared with any running Altium session:
# the script reads it once at startup, so whatever is written here decides
# where a live polling loop looks for work. Overriding it is what keeps a
# test run (or a second checkout) from redirecting somebody's live bridge.
WORKSPACE_POINTER_FILE = Path(r"C:\ProgramData\eda-agent\workspace-path.txt")

# Env var that redirects the pointer file itself. Set this to a scratch
# path to exercise the pointer-writing code without touching the real one.
WORKSPACE_POINTER_ENV = "EDA_AGENT_POINTER_FILE"


def workspace_pointer_file() -> Path:
    """The pointer file to write, honouring ``EDA_AGENT_POINTER_FILE``."""
    override = os.environ.get(WORKSPACE_POINTER_ENV)
    return Path(override) if override else WORKSPACE_POINTER_FILE


def _running_under_pytest() -> bool:
    return "pytest" in sys.modules or bool(
        os.environ.get("PYTEST_CURRENT_TEST")
    )

CONFIG_FILE_NAME = "mcp_config.json"


def _language_name(value: object) -> str:
    """Map an Altium or Windows language name to the supported UI language."""
    language = str(value or "").strip().casefold().replace("_", "-")
    if language.startswith(("zh-cn", "zh-sg", "zh-hans")):
        return "zh"
    if "simplified chinese" in language or "chinese (china)" in language:
        return "zh"
    return "en"


def _status_window_language_from_preferences(
    preferences: dict[str, object], system_language: str,
) -> str:
    """Return Simplified Chinese only when Altium enables a supported locale."""
    # AD 24 writes its localization master switch to this value. Turning
    # the switch off leaves Use Localized Resources and Dialogs intact.
    use_system = preferences.get("Use System Locale Language")
    if str(use_system) == "1":
        return _language_name(system_language)

    selected = preferences.get("Localized Resources Language")
    enabled = str(preferences.get("Use Localized Resources", "0")).casefold()
    if enabled not in {"1", "true", "yes", "on"} or (use_system is not None and not selected):
        return "en"
    return _language_name(selected or system_language)


def status_window_language() -> str:
    """Read Altium's Localization preference and the Windows UI locale.

    Altium stores the setting in the current user's product profile. Missing
    profiles, unreadable preferences, and unsupported language packs use English.
    """
    if sys.platform != "win32":
        return "en"
    try:
        import winreg

        from .ui.altium_locale import installed_languages
        from .web.i18n import _windows_lcid

        if "zh-CN" not in installed_languages().values():
            return "en"

        root = r"Software\Altium"
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, root) as altium:
            profiles = []
            for index in range(winreg.QueryInfoKey(altium)[0]):
                name = winreg.EnumKey(altium, index)
                if name.startswith("Altium Designer "):
                    profiles.append(name)

        choices = set()
        for profile in profiles:
            key_path = (
                root + "\\" + profile
                + r"\DesignExplorer\Preferences\Client\Client Preferences"
            )
            try:
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path) as key:
                    preferences = {name: value for name, value, _ in (
                        winreg.EnumValue(key, index)
                        for index in range(winreg.QueryInfoKey(key)[1])
                    )}
            except OSError:
                continue
            use_system = str(preferences.get("Use System Locale Language", "0")) == "1"
            lcid = _windows_lcid(use_system)
            windows_language = "zh-CN" if lcid in {0x0804, 0x1004} else "en"
            choices.add(_status_window_language_from_preferences(
                preferences, windows_language,
            ))
        return choices.pop() if len(choices) == 1 else "en"
    except Exception:
        logger.debug("Could not read Altium's Localization preference", exc_info=True)
        return "en"


def _default_workspace_dir() -> Path:
    """Resolve the default workspace directory."""
    override = os.environ.get("EDA_AGENT_WORKSPACE")
    if override:
        return Path(override)
    userprofile = os.environ.get("USERPROFILE")
    if userprofile:
        return Path(userprofile) / "EDA Agent" / "workspace"
    if _under_wsl():
        # USERPROFILE is not set under WSL, so the Path.home() line below
        # would put the IPC directory on the distro's ext4 filesystem, which
        # Windows can only reach over the 9P share. GH #32 reports Altium
        # enumerating request files there and then failing to read their
        # contents, which surfaces as REQUEST_UNREADABLE while the polling
        # loop reports itself healthy. A drvfs path is NTFS on both sides and
        # sidesteps the question. Overridable by EDA_AGENT_WORKSPACE above.
        return Path("/mnt/c/ProgramData/eda-agent/workspace")
    return Path.home() / "EDA Agent" / "workspace"


def read_workspace_pointer() -> Optional[Path]:
    """The workspace the pointer file names, or None when there is none to read.

    Under pytest the machine-global pointer is not read, for the reason it is
    not written: it names the live bridge's workspace.
    """
    target = workspace_pointer_file()
    if target == WORKSPACE_POINTER_FILE and _running_under_pytest():
        return None
    try:
        text = target.read_text(encoding=_pointer_encoding()).strip()
    except (OSError, UnicodeDecodeError, LookupError):
        return None
    text = text.rstrip("\\/")
    return Path(text) if text else None


def _bound_workspace() -> Optional[Path]:
    """The workspace a running bridge is already bound to, if the pointer
    names one that exists: a directory holding the runtime config that
    ``ensure_workspace`` writes."""
    bound = read_workspace_pointer()
    if bound is not None and (bound / CONFIG_FILE_NAME).is_file():
        return bound
    return None


def _workspace_dir() -> Path:
    """The workspace this process uses.

    ``EDA_AGENT_WORKSPACE`` when set. Otherwise the workspace the pointer
    already names, so a process started without the override (a relaunch
    from another terminal, a health check) joins the bridge that is running
    instead of repointing it: Altium reads the pointer, so writing the
    default there sent the restarted loop to one directory while the MCP
    server kept sending to another, and every call timed out as though the
    loop were dead. The per-user default only when the pointer names none.
    """
    if os.environ.get("EDA_AGENT_WORKSPACE"):
        return _default_workspace_dir()
    return _bound_workspace() or _default_workspace_dir()


def pointer_mismatch(workspace_dir: Path) -> Optional[str]:
    """A sentence for a timeout when the pointer names another workspace.

    The script reads the pointer once at startup, so a loop started while it
    named another directory is alive and answering there."""
    named = read_workspace_pointer()
    if named is None:
        return None
    try:
        if named.resolve() == Path(workspace_dir).resolve():
            return None
    except OSError:
        return None
    return (f"The workspace pointer ({workspace_pointer_file()}) names "
            f"{named}, while this server uses {workspace_dir}: a polling loop "
            f"started since then serves that directory, not this one. "
            f"Relaunch with EDA_AGENT_WORKSPACE={workspace_dir} so the loop "
            f"and this server meet in one place.")


def _pointer_encoding() -> str:
    """Codec for the pointer file, which DelphiScript reads a byte at a time.

    ``mbcs`` is the Windows ANSI codepage and is the right answer there, but
    the codec DOES NOT EXIST off Windows: under WSL it raises LookupError,
    which the caller's best-effort handler swallowed, so the pointer file was
    silently never written at all. That is the step GH #32 had to do by hand
    before anything worked, and it is invisible from the outside because
    nothing fails loudly.

    cp1252 is the stand-in from WSL. For an ASCII path, which covers the
    overwhelming majority, the bytes are identical to any Windows ANSI
    codepage, so the Pascal side reads the same string either way.
    """
    return "mbcs" if sys.platform == "win32" else "cp1252"


def _under_wsl() -> bool:
    """Is this a Linux kernel running under Windows?"""
    if sys.platform == "win32":
        return False
    try:
        release = Path("/proc/sys/kernel/osrelease").read_text(
            encoding="utf-8", errors="ignore").lower()
    except OSError:
        return False
    return "microsoft" in release or "wsl" in release


def _windows_path_str(path: Path) -> str:
    """``path`` as the Windows process on the other side of the bridge sees it.

    On Windows this is just ``str``. Under WSL it is not: the pointer file is
    read by DelphiScript, which is a Windows process and cannot resolve
    ``/mnt/c/...`` or ``/home/...``. Writing ``str(path)`` there produced
    ``/mnt/c/ProgramData/eda-agent/workspace`` with a backslash glued on
    the end, which resolves to nothing on either side. Reported in GH #32, where it had to be corrected by hand and then
    made read-only, because every server start wrote it again.

    ``wslpath -w`` is a Linux binary, so it works even where Windows interop
    is unregistered and no .exe can run at all. Falls back to the plain
    string if it is missing, which leaves the previous behaviour rather than
    raising inside a best-effort write.
    """
    if not _under_wsl():
        return str(path)
    try:
        completed = subprocess.run(
            ["wslpath", "-w", str(path)],
            capture_output=True,
            timeout=10,
        )
        if completed.returncode == 0:
            translated = completed.stdout.decode(
                "utf-8", errors="ignore").strip()
            if translated:
                return translated
    except (OSError, subprocess.SubprocessError) as e:
        logger.debug("wslpath translation failed for %s: %s", path, e)
    return str(path)


def write_workspace_pointer(workspace_dir: Path) -> None:
    """Write the workspace path to the pointer file that DelphiScript reads.

    Encoding is the Windows ANSI codepage (``mbcs`` on Windows, cp1252 as
    its stand-in under WSL) because that is what
    DelphiScript's single-byte file read decodes -- ascii raised
    UnicodeEncodeError for an accented user-profile path (and that error
    escaped the OSError guard), while utf-8 would mojibake the same path
    on the Pascal side.
    """
    target = workspace_pointer_file()

    # Never let a test run repoint a live bridge. The pointer is
    # machine-global and the Altium script reads it once at startup, so a
    # test that writes its tmp workspace here silently redirects a running
    # polling loop at a throwaway directory: the script stays healthy and
    # reports zero requests while every real call times out, which is a
    # genuinely baffling failure to debug from the outside. Tests that
    # need to exercise this function set EDA_AGENT_POINTER_FILE to their
    # own scratch path, which is honoured normally.
    if target == WORKSPACE_POINTER_FILE and _running_under_pytest():
        logger.debug(
            "skipping machine-global workspace pointer write under pytest; "
            "set %s to exercise it against a scratch path",
            WORKSPACE_POINTER_ENV,
        )
        return

    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        path_str = _windows_path_str(workspace_dir)
        if not path_str.endswith("\\"):
            path_str += "\\"
        target.write_text(path_str, encoding=_pointer_encoding())
    except (OSError, PermissionError, UnicodeEncodeError, LookupError):
        # LookupError: "mbcs" only exists on Windows; the pointer file is
        # meaningless elsewhere anyway.
        pass


class MCPRuntimeConfig(BaseModel):
    """Polling and IPC tunables shared between Python and Pascal.

    The same dict is serialised to ``mcp_config.json`` in the workspace,
    where the Pascal side reads it via LoadMCPConfig. Both sides are
    expected to honour these values; defaults match Pascal's
    InitDefaultConfig so a missing file leaves both sides in sync.
    """

    # Pascal-side polling tunables (milliseconds)
    poll_interval_active_ms: int = 10
    # Idle poll cadence when event-driven wake is unavailable (e.g. WSL or an
    # older client that does not post WM_COMMAND).
    poll_interval_idle_ms: int = 30
    # Slow watchdog cadence once Win32 event-driven wake (btn_Wake) is active.
    # Kept under 3000 ms so Client.IsQuitting is still observed within Altium's
    # shutdown window while reducing DelphiScript timer re-entries by ~70x.
    poll_interval_watchdog_ms: int = 2000
    # Empty-poll count before dropping to the idle cadence. At 10 ms active
    # this keeps the loop in fast mode for ~1.5 s after the last request,
    # so a burst of dashboard calls all get 10 ms pickup.
    idle_threshold: int = 150
    auto_shutdown_ms: int = 600_000  # 10 min
    yield_iterations: int = 5
    yield_every_n_active: int = 5

    # Python-side polling
    py_poll_interval_seconds: float = 0.01
    py_poll_timeout_seconds: float = 10.0
    py_keepalive_interval_seconds: int = 30


class AltiumConfig(BaseModel):
    """Top-level configuration."""

    workspace_dir: Path = Field(default_factory=_workspace_dir)
    altium_process_name: str = "X2.exe"
    default_units: str = "mils"
    runtime: MCPRuntimeConfig = Field(default_factory=MCPRuntimeConfig)

    @property
    def config_file_path(self) -> Path:
        return self.workspace_dir / CONFIG_FILE_NAME

    @property
    def poll_interval(self) -> float:
        return self.runtime.py_poll_interval_seconds

    @property
    def poll_timeout(self) -> float:
        return self.runtime.py_poll_timeout_seconds

    def ensure_workspace(self) -> None:
        """Create workspace dir, publish pointer file, persist runtime config,
        and emit JSON schemas for the Pascal side to validate against."""
        try:
            self.workspace_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise OSError(
                f"cannot create the IPC workspace at {self.workspace_dir} "
                f"({exc}); every Altium tool call depends on this directory. "
                f"Set EDA_AGENT_WORKSPACE to a writable location."
            ) from exc
        write_workspace_pointer(self.workspace_dir)
        self.write_runtime_config()
        self._write_schemas()

    def _write_schemas(self) -> None:
        """Export Pydantic schemas as JSON Schema files in the workspace.

        Importing eda_agent.schemas.commands populates the command registry
        as a side effect, register_command calls run at module import time.
        Failures are non-fatal: Pascal falls back to envelope-only validation
        if the schema files are missing.
        """
        try:
            from .schemas import write_schemas_to
            from .schemas import commands  # noqa: F401  (registers commands)
            write_schemas_to(self.workspace_dir)
        except Exception:  # schema export must not stop the server starting
            pass

    def write_runtime_config(self) -> None:
        """Write ``mcp_config.json`` so the Pascal side reads the same values.

        A value the user set in the file is KEPT and adopted, not reset:
        this runs on every connect, and it used to replace the file with
        defaults whenever the two differed, so a hand-set
        ``auto_shutdown_ms`` lasted until the next connect. Keys this
        version does not know are kept too. A value
        that does not validate falls back to the default for that key
        only. Missing keys are filled in, so the file always lists every
        tunable. Idempotent: no write when nothing changes. Failures are
        non-fatal; Pascal falls back to InitDefaultConfig.
        """
        try:
            target = self.config_file_path
            existing: dict = {}
            if target.exists():
                try:
                    loaded = json.loads(target.read_text(encoding="utf-8"))
                    if isinstance(loaded, dict):
                        existing = loaded
                except (json.JSONDecodeError, OSError, UnicodeDecodeError):
                    existing = {}
            merged = self.runtime.model_dump()
            for key in list(merged):
                if key not in existing:
                    continue
                trial = dict(merged, **{key: existing[key]})
                try:
                    merged = MCPRuntimeConfig(**trial).model_dump()
                except ValueError:
                    continue
            self.runtime = MCPRuntimeConfig(**merged)
            payload = dict(existing, **merged)
            payload["ui_language"] = status_window_language()
            if existing == payload:
                return
            tmp = target.with_name(f"{target.name}.{os.getpid()}.tmp")
            tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
            replace_with_retry(tmp, target)
        except (OSError, PermissionError):
            pass

    def reload_runtime_config(self) -> None:
        """Re-read ``mcp_config.json`` from disk into ``self.runtime``.

        Used when a long-running process wants to pick up edits made to the
        config file by an external tool (or by a fresh ensure_workspace).
        """
        path = self.config_file_path
        if not path.exists():
            return
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            self.runtime = MCPRuntimeConfig(**data)
        except (json.JSONDecodeError, OSError, UnicodeDecodeError, ValueError):
            pass


config = AltiumConfig()


def get_config() -> AltiumConfig:
    return config


def configure(**kwargs) -> None:
    """Update top-level configuration.

    ``runtime`` may be passed as either a MCPRuntimeConfig or a dict.
    Resets the bridge singleton so it picks up the new config.
    """
    global config
    base = config.model_dump()
    base.update(kwargs)
    config = AltiumConfig(**base)
    from .bridge.altium_bridge import reset_bridge
    reset_bridge()

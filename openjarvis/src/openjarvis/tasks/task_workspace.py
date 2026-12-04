"""Task-scoped resource identities shared by VM, browser, and native sessions.

The Supervisor task ID is the authority. This module derives resource names from
that ID; it does not accept host paths or create a second permission registry.
Development workspaces remain owned by WorkspaceRegistry and the Linux VM.
"""
from __future__ import annotations

import hashlib
import os
import re
import stat
from dataclasses import dataclass
from pathlib import Path

_TASK_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}\Z")


@dataclass(frozen=True)
class TaskWorkspace:
    """Stable per-task namespace for isolated local companion resources."""

    task_id: str

    def __post_init__(self) -> None:
        if not isinstance(self.task_id, str) or not _TASK_ID.fullmatch(self.task_id):
            raise ValueError("invalid supervisor task ID")

    @property
    def workspace_id(self) -> str:
        digest = hashlib.sha256(self.task_id.encode("utf-8")).hexdigest()[:24]
        return f"tw_{digest}"

    @property
    def browser_session_id(self) -> str:
        digest = hashlib.sha256(f"{self.workspace_id}\0browser".encode("utf-8")).hexdigest()[:24]
        return f"browser_{digest}"

    @property
    def safari_session_id(self) -> str:
        digest = hashlib.sha256(f"{self.workspace_id}\0safari-mcp".encode("utf-8")).hexdigest()[:24]
        return f"safari_{digest}"

    def native_session_id(self, bundle_id: str, window_title: str | None = None) -> str:
        window_title = window_title or "@application"
        if not bundle_id or len(bundle_id) > 255 or len(window_title) > 200:
            raise ValueError("native session needs a bounded app and optional window target")
        material = f"{self.workspace_id}\0native\0{bundle_id}\0{window_title}"
        return "mac_" + hashlib.sha256(material.encode("utf-8")).hexdigest()[:24]

    def browser_profile_path(self, base_dir: Path | None = None) -> Path:
        default_root = base_dir is None
        root = base_dir or (
            Path.home()
            / "Library"
            / "Application Support"
            / "Thozha"
            / "TaskWorkspaces"
        )
        root = Path(root).expanduser()
        if not root.is_absolute() or ".." in root.parts:
            raise ValueError("task workspace root must be an absolute scoped path")
        if default_root and not root.resolve(strict=False).is_relative_to(Path.home().resolve()):
            raise ValueError("default task workspace root must remain inside the current home")
        return root / self.workspace_id / "BrowserProfile"

    def ensure_browser_profile(self, base_dir: Path | None = None) -> Path:
        """Create the approved task's private browser directory after approval."""
        root = self.browser_profile_path(base_dir).parent.parent
        profile = self.browser_profile_path(base_dir)
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self._check_private_directory(root)
        task_root = profile.parent
        task_root.mkdir(mode=0o700, exist_ok=True)
        self._check_private_directory(task_root)
        profile.mkdir(mode=0o700, exist_ok=True)
        self._check_private_directory(profile)
        return profile

    def ensure_safari_evidence_dir(self, base_dir: Path | None = None) -> Path:
        """Create owner-only storage for browser evidence under this task workspace."""
        workspace_root = self.browser_profile_path(base_dir).parent
        root = workspace_root.parent
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self._check_private_directory(root)
        workspace_root.mkdir(mode=0o700, exist_ok=True)
        self._check_private_directory(workspace_root)
        evidence = workspace_root / "SafariEvidence"
        evidence.mkdir(mode=0o700, exist_ok=True)
        self._check_private_directory(evidence)
        return evidence

    def ensure_computer_use_dir(self, base_dir: Path | None = None) -> Path:
        """Create owner-only storage for short-lived, task-bound UI observations."""
        workspace_root = self.browser_profile_path(base_dir).parent
        workspace_root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self._check_private_directory(workspace_root)
        evidence = workspace_root / "ComputerUse"
        evidence.mkdir(mode=0o700, exist_ok=True)
        self._check_private_directory(evidence)
        return evidence

    def ensure_agent_analysis_dir(self, base_dir: Path | None = None) -> Path:
        """Create an empty private working directory for context-only child analysis."""
        root = self.ensure_computer_use_dir(base_dir) / "AgentAnalysis"
        root.mkdir(mode=0o700, exist_ok=True)
        self._check_private_directory(root)
        return root

    def browser_fixture_dir(self, base_dir: Path | None = None) -> Path:
        """Return the deterministic task-local root for disposable browser fixtures."""
        return self.browser_profile_path(base_dir).parent / "ComputerUse" / "BrowserFixtures"

    def ensure_browser_fixture_dir(self, base_dir: Path | None = None) -> Path:
        root = self.ensure_computer_use_dir(base_dir)
        fixtures = root / "BrowserFixtures"
        fixtures.mkdir(mode=0o700, exist_ok=True)
        self._check_private_directory(fixtures)
        return fixtures

    @staticmethod
    def _check_private_directory(path: Path) -> None:
        info = path.lstat()
        if not stat.S_ISDIR(info.st_mode) or stat.S_ISLNK(info.st_mode):
            raise PermissionError("task workspace path is not a real directory")
        if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & 0o077:
            raise PermissionError("task workspace directory must be owner-only")

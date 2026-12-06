"""Central risk-based authorization policy for Supervisor-owned tasks.

Automatic authority is derived only from the original owner-authored task and
is cryptographically bound to that objective. Unknown tools fail closed.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

_OWNER = re.compile(r"device:([0-9a-f]{32})\Z")
_YOUTUBE_PATTERNS = (
    re.compile(r"\bsearch\s+youtube\s+for\s+(.+)", re.IGNORECASE),
    re.compile(r"\byoutube\s+search\s+for\s+(.+)", re.IGNORECASE),
    re.compile(r"\bsearch\s+for\s+(.+?)\s+on\s+youtube\b", re.IGNORECASE),
    re.compile(r"\bsearch\s+for\s+(.+)", re.IGNORECASE),
)
_APP_ALIASES = {
    "chrome": "agent-browser",
    "safari": "com.apple.Safari",
    "finder": "com.apple.finder",
    "calculator": "com.apple.calculator",
    "notes": "com.apple.Notes",
    "textedit": "com.apple.TextEdit",
    "preview": "com.apple.Preview",
    "intellij idea": "com.jetbrains.intellij",
    "intellij": "com.jetbrains.intellij",
}
_HIGH_IMPACT_TOOLS = re.compile(
    r"\b(send|submit|delete|remove|purchase|buy|pay|payment|transfer|publish|post|"
    r"share|deploy|push|install|grant|permission|credential|password|secret)\b",
    re.IGNORECASE,
)
_DESTRUCTIVE_COMMAND = re.compile(
    r"(?:^|[;&|]\s*|\s)(?:sudo\s+)?(?:rm\s+-[A-Za-z]*(?:r|f)|rmdir|mkfs(?:\.[A-Za-z0-9]+)?|"
    r"dd\s+if=|diskutil\s+erase|git\s+push|DROP\s+TABLE|DELETE\s+FROM)\b",
    re.IGNORECASE,
)
_GITHUB_PROJECT = re.compile(
    r"https://github\.com/[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9_.-]{1,100}\Z"
)

_DESKTOP_SESSION_TOOLS = frozenset({
    "capture_screen", "get_active_app", "desktop_status", "desktop_apps",
    "desktop_observe", "desktop_action", "computer_use_observe",
    "computer_use_action", "open_app", "open_browser_workspace",
    "safari_youtube_search", "safari_public_research", "finder_open_file",
    "finder_reveal_file", "intellij_open_project",
})


def requires_interactive_session(tool: str) -> bool:
    """Reserve the desktop for the owner on a background-only installation."""
    return os.environ.get("THOZHA_BACKGROUND_ONLY") == "1" and tool in _DESKTOP_SESSION_TOOLS


@dataclass(frozen=True)
class PolicyDecision:
    outcome: str
    reason: str
    task_scope_id: str | None = None

    def __post_init__(self) -> None:
        if self.outcome not in {
            "ALLOWED_AUTOMATICALLY",
            "ALLOWED_WITH_TASK_SCOPE",
            "APPROVAL_REQUIRED",
            "DENIED",
        }:
            raise ValueError("invalid authorization decision")


def _canonical(value: Any) -> str:
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )


def _is_negated_mention(
    objective: str, mention: str, *, position: int | None = None
) -> bool:
    """Do not turn an explicitly refused target into task authority."""
    starts = (
        [position]
        if position is not None
        else [
            match.start() for match in re.finditer(re.escape(mention), objective, re.I)
        ]
    )
    for start in starts:
        if start is None:
            continue
        prefix = objective[max(0, start - 96) : start].casefold()
        suffix = objective[start + len(mention) : start + len(mention) + 64].casefold()
        prefix = re.sub(r"https?://\s*$", "", prefix)
        if re.search(
            r"\b(?:do not|don't|never|avoid|without|exclude)\b"
            r"(?:\s+[a-z]+){0,4}\s*$",
            prefix,
        ):
            return True
        if re.match(
            r"\s*(?:(?:is|are|must be|should be)\s+)?"
            r"(?:not allowed|forbidden|off[- ]limits|excluded)\b",
            suffix,
        ):
            return True
        nearby = objective[max(0, start - 80) : start + len(mention) + 80].casefold()
        if re.search(
            r"\bleave\b[^.;!?\n]{0,120}\b(?:untouched|alone|unchanged)\b",
            nearby,
        ):
            return True
    return False


def _finder_scope_directories(objective: str) -> list[str]:
    """Resolve only existing owner-named folders inside home or private temp."""
    raw_paths: list[str] = []
    patterns = (
        r"`(/[^`]+)`",
        r'"(/[^"\n]+)"',
        r"'(/[^'\n]+)'",
        # Unquoted paths must not absorb the prose after a sentence boundary.
        # Paths containing spaces remain supported when quoted/backticked above.
        r"(?<![A-Za-z0-9])(/(?:private/tmp|tmp|Users/[A-Za-z0-9._-]+)"
        r"(?:/[A-Za-z0-9._-]+)*)",
    )
    for pattern in patterns:
        raw_paths.extend(re.findall(pattern, objective))
    if re.search(r"\bdownloads\b", objective, re.IGNORECASE):
        raw_paths.append(str(Path.home() / "Downloads"))

    roots: set[str] = set()
    private_temp = Path("/private/tmp") if sys.platform == "darwin" else Path(tempfile.gettempdir()).resolve()
    allowed_bases = (Path.home(), private_temp)
    for raw in raw_paths[:8]:
        candidate = Path(raw.rstrip(".,;:!?")).expanduser()
        if sys.platform == "darwin" and str(candidate).startswith("/tmp/"):
            candidate = Path("/private") / str(candidate).lstrip("/")
        if not candidate.is_absolute() or ".." in candidate.parts:
            continue
        if any(part.startswith(".") for part in candidate.parts[1:]):
            continue
        normalized = Path(os.path.normpath(str(candidate)))
        if not any(
            normalized == base or normalized.is_relative_to(base)
            for base in allowed_bases
        ):
            continue
        try:
            current = Path(normalized.anchor)
            symlinked = False
            for part in normalized.parts[1:]:
                current /= part
                if stat.S_ISLNK(current.lstat().st_mode):
                    symlinked = True
                    break
            if symlinked or not normalized.is_dir():
                continue
            root_info = normalized.lstat()
            if not stat.S_ISDIR(root_info.st_mode) or root_info.st_uid != os.getuid():
                continue
            roots.add(str(normalized))
        except OSError:
            continue
    return sorted(roots)


def _path_is_scoped(path: Any, roots: Any) -> bool:
    if not isinstance(path, str) or not path or not isinstance(roots, list):
        return False
    try:
        candidate = Path(path)
        if not candidate.is_absolute() or ".." in candidate.parts:
            return False
        normalized = Path(os.path.normpath(path))
        return any(
            isinstance(root, str) and normalized.is_relative_to(Path(root))
            for root in roots
        )
    except (OSError, ValueError):
        return False


def _extract_youtube_query(objective: str) -> str | None:
    if not re.search(r"\byoutube\b", objective, re.IGNORECASE):
        return None
    if _is_negated_mention(objective, "youtube"):
        return None
    for pattern in _YOUTUBE_PATTERNS:
        match = pattern.search(objective)
        if not match:
            continue
        query = re.split(
            r"\s+(?:and\s+(?:show|display|return|summari[sz]e)|show\s+me|in\s+safari|on\s+safari)\b|"
            r"\s+using\s+(?:the\s+)?isolated\s+task\s+browser\b|[,;.!?\n]",
            match.group(1),
            maxsplit=1,
            flags=re.IGNORECASE,
        )[0].strip(' \t\r\n,;.!?"')
        if (
            1 <= len(query) <= 120
            and re.search(r"[A-Za-z0-9]", query)
            and not any(ord(char) < 0x20 or ord(char) == 0x7F for char in query)
        ):
            return query
    return None


def _extract_public_research_query(objective: str) -> str | None:
    if re.search(r"\b(?:do not|don't|never|avoid)\s+research\b", objective, re.I):
        return None
    patterns = (
        re.compile(r"\bresearch\s+(.+?)\s+(?:in|using|with)\s+safari\b", re.I),
        re.compile(r"\bresearch\s+(.+?)\s+and\s+compare\s+", re.I),
    )
    for pattern in patterns:
        match = pattern.search(objective)
        if not match:
            continue
        query = re.split(
            r"\s+(?:and\s+compare|compare|summari[sz]e|save|create)\b|[,;.!?\n]",
            match.group(1),
            maxsplit=1,
            flags=re.I,
        )[0].strip()
        if 4 <= len(query) <= 180 and re.search(r"[A-Za-z0-9]", query):
            return query
    return None


def normalize_public_research_query(value: Any) -> str | None:
    """Remove a trailing Safari tool hint without broadening the research topic."""
    if not isinstance(value, str):
        return None
    normalized = " ".join(value.split())
    normalized = re.sub(
        r"\s+(?:in|using|with)\s+Safari\s*$", "", normalized, flags=re.I
    )
    return normalized or None


def derive_task_authorization_scope(
    objective: str, *, owner_actor: str | None, source: str
) -> tuple[dict[str, Any], str] | None:
    """Build least-privilege intent from a paired owner's submitted objective."""
    paired_link_owner = (
        source == "jarvis_link"
        and isinstance(owner_actor, str)
        and _OWNER.fullmatch(owner_actor) is not None
    )
    local_chat_owner = source == "agent_chat" and owner_actor is None
    if (
        not (paired_link_owner or local_chat_owner)
        or not isinstance(objective, str)
        or not objective.strip()
        or len(objective) > 8000
    ):
        return None
    apps = sorted(
        bundle
        for alias, bundle in _APP_ALIASES.items()
        if re.search(rf"\b{re.escape(alias)}\b", objective, re.IGNORECASE)
        and not _is_negated_mention(objective, alias)
    )
    # Owners may name a private or test application by its exact bundle ID.
    # The runtime administrator allowlist is still required before access.
    explicit_bundles = re.findall(
        r"(?<![A-Za-z0-9.-])(?:[A-Za-z][A-Za-z0-9_-]*\.){2,}"
        r"[A-Za-z][A-Za-z0-9_-]*(?![A-Za-z0-9.-])",
        objective,
    )
    apps = sorted(
        set(apps)
        | {
            bundle
            for bundle in explicit_bundles
            if not _is_negated_mention(
                objective,
                bundle,
                position=objective.casefold().find(bundle.casefold()),
            )
        }
    )
    scope: dict[str, Any] = {
        "version": 1,
        "owner_actor": owner_actor,
        "source": source,
        "objective_digest": hashlib.sha256(objective.encode("utf-8")).hexdigest(),
        "apps": apps,
    }
    if re.search(r"\b(?:computer[ -]use|see (?:the )?screen|observe (?:the )?screen|screenshot|visual(?:ly)? inspect)\b", objective, re.I):
        scope["computer_use_visual"] = True
    if re.search(
        r"\bChrome\s+DevTools\b.{0,100}\b(?:investigat|inspect|debug|error|console)\b|"
        r"\b(?:investigat|inspect|debug)\b.{0,100}\bChrome\s+DevTools\b",
        objective,
        re.I,
    ):
        scope["chrome_devtools"] = True
    if (
        scope.get("chrome_devtools") is True
        and re.search(r"\b(?:disposable|local)\s+(?:webpage|web\s+page|page|website)\b", objective, re.I)
        and re.search(r"\bJavaScript\s+error\b", objective, re.I)
    ):
        scope["browser_fixture"] = True
    directories = _finder_scope_directories(objective)
    filesystem_operations: set[str] = set()
    if re.search(
        r"\b(list|show|browse|inspect|find|search|latest|recent)\b", objective, re.I
    ):
        filesystem_operations.add("list")
    if re.search(r"\b(find|search|latest|recent)\b", objective, re.I):
        filesystem_operations.add("find")
    if re.search(
        r"\bopen\b.{0,80}\b(file|pdf|document|readme|summary)\b", objective, re.I
    ):
        filesystem_operations.add("open")
    if re.search(r"\breveal\b.{0,80}\b(file|finder|folder)\b", objective, re.I):
        filesystem_operations.add("reveal")
    if re.search(
        r"\b(create|write|save)\b.{0,100}\b(markdown|summary)\b", objective, re.I
    ):
        filesystem_operations.add("write_summary")
    if directories and filesystem_operations:
        scope["authorized_filesystem"] = {
            "directories": directories,
            "operations": sorted(filesystem_operations),
            "max_depth": 3,
        }
        if "com.apple.finder" in apps:
            finder_operations: set[str] = set()
            if re.search(
                r"\b(show|list|browse|find|search|latest|recent|inspect)\b",
                objective,
                re.I,
            ):
                finder_operations.add("list")
            if re.search(r"\b(find|search|latest|recent)\b", objective, re.I):
                finder_operations.add("find")
            if re.search(
                r"\b(open|view)\b.{0,80}\b(file|pdf|document|readme|summary)\b",
                objective,
                re.I,
            ):
                finder_operations.add("open")
            if re.search(r"\breveal\b.{0,80}\b(file|finder|folder)\b", objective, re.I):
                finder_operations.add("reveal")
            if re.search(
                r"\b(create|write|save)\b.{0,100}\b(markdown|summary)\b",
                objective,
                re.I,
            ):
                finder_operations.add("write_summary")
            if finder_operations:
                scope["finder"] = {
                    "directories": directories,
                    "operations": sorted(finder_operations),
                    "max_depth": 3,
                }
        if "com.jetbrains.intellij" in apps:
            ide_operations: set[str] = set()
            if re.search(
                r"\b(open|attach)\b.{0,100}\b(project|intellij)\b", objective, re.I
            ):
                ide_operations.add("open_project")
            if re.search(
                r"\b(inspect|examine|structure|project files?)\b", objective, re.I
            ):
                ide_operations.add("inspect_project")
            if re.search(
                r"\b(project|code|source|compilation|compile|compiler|build)\b"
                r".{0,100}\b(errors?|issues?|fail|diagnos)\b|"
                r"\b(errors?|issues?|fail|diagnos)\b.{0,100}"
                r"\b(project|code|source|compilation|compile|compiler|build)\b",
                objective,
                re.I,
            ):
                ide_operations.add("diagnose_java")
            if ide_operations:
                scope["intellij"] = {
                    "projects": directories,
                    "operations": sorted(ide_operations),
                }
    if re.search(
        r"\b(system info|system information|disk usage|disk space|"
        r"mac version|uptime|diagnostic)\b",
        objective,
        re.IGNORECASE,
    ):
        scope["mac_diagnostics"] = True
    if re.search(
        r"\b(current|active|frontmost)\s+(app|application|window)\b",
        objective,
        re.IGNORECASE,
    ):
        scope["inspect_foreground"] = True
    query = _extract_youtube_query(objective)
    if query:
        scope["public_browser"] = {
            "domain": "www.youtube.com",
            "operations": ["navigate", "search", "read", "screenshot"],
            "query": query,
        }
        isolated_task_browser = re.search(
            r"\b(?:isolated|task-owned)\s+task\s+browser\b", objective, re.I
        )
        if isolated_task_browser:
            scope["apps"] = sorted(set(scope["apps"]) | {"agent-browser"})
        safari_requested = (
            bool(re.search(r"\bsafari\b", objective, re.I))
            and not _is_negated_mention(objective, "safari")
        )
        chrome_requested = (
            bool(re.search(r"\bchrome\b", objective, re.I))
            and not _is_negated_mention(objective, "chrome")
        )
        if not safari_requested and (
            not chrome_requested or bool(isolated_task_browser)
        ):
            scope["background_youtube"] = True
    if "agent-browser" in apps:
        search_match = re.search(
            r"\bsearch\s+(?:Google|the web|online)\s+for\s+(.+?)"
            r"(?=\s+(?:and\s+(?:show|open|inspect|read|explain)|then\b)|[,;.!?\n]|$)",
            objective,
            re.I,
        )
        if search_match:
            search_query = search_match.group(1).strip(' \t\r\n,;.!?"')
            if 1 <= len(search_query) <= 180 and re.search(r"[A-Za-z0-9]", search_query):
                scope["public_search"] = {
                    "domain": "www.google.com",
                    "query": search_query,
                    "operations": ["navigate", "search", "read", "scroll", "screenshot"],
                }
    research_query = _extract_public_research_query(objective)
    if research_query and "com.apple.Safari" in scope["apps"]:
        source_limit = 3
        source_match = re.search(r"\bcompare\s+(\d+)\s+sources\b", objective, re.I)
        if source_match:
            source_limit = max(2, min(5, int(source_match.group(1))))
        elif re.search(r"\bcompare\s+four\s+sources\b", objective, re.I):
            source_limit = 4
        elif re.search(r"\bcompare\s+five\s+sources\b", objective, re.I):
            source_limit = 5
        scope["public_research"] = {
            "query": research_query,
            "source_limit": source_limit,
            "search_engine": "www.google.com",
            "operations": ["search", "navigate", "read", "click", "back", "screenshot"],
        }
    explicit_urls = []
    for raw_url in re.findall(r"https://[^\s\]\)<>]+", objective, re.IGNORECASE)[:8]:
        try:
            parsed = urlsplit(raw_url.rstrip(".,;!?"))
            offset = objective.casefold().find(raw_url.casefold())
            if (
                parsed.hostname
                and parsed.username is None
                and parsed.password is None
                and not _is_negated_mention(objective, raw_url, position=offset)
            ):
                explicit_urls.append(raw_url.rstrip(".,;!?"))
        except ValueError:
            continue
    if explicit_urls:
        scope["explicit_https_urls"] = sorted(set(explicit_urls))
        projects = sorted({url for url in explicit_urls if _GITHUB_PROJECT.fullmatch(url) and url.rsplit("/", 1)[1] not in {".", ".."}})
        if 1 <= len(projects) <= 5 and re.search(r"\b(research|compare)\b", objective, re.I):
            scope["repository_research"] = {
                "projects": projects,
                "write_report": bool(re.search(r"\b(?:create|write|save)\b.{0,70}\breport\b", objective, re.I)),
            }
    mentioned_domains = set()
    domain_pattern = re.compile(
        r"\b(?:open|visit|browse|navigate\s+to|go\s+to|search\s+(?:on|at))\s+"
        r"(?:https://)?([A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?(?:\.[A-Za-z]{2,})+)\b",
        re.IGNORECASE,
    )
    for match in domain_pattern.finditer(objective):
        domain = match.group(1).rstrip(".").lower()
        if (
            domain not in {"localhost", "example.invalid"}
            and not domain.endswith(".local")
            and not _is_negated_mention(
                objective, match.group(1), position=match.start(1)
            )
        ):
            mentioned_domains.add(domain)
    if query:
        mentioned_domains.add("www.youtube.com")
        mentioned_domains.add("youtube.com")
    public_search = scope.get("public_search")
    if isinstance(public_search, dict) and public_search.get("domain") == "www.google.com":
        mentioned_domains.update({"www.google.com", "google.com"})
    if mentioned_domains:
        scope["public_domains"] = sorted(mentioned_domains)
    digest = hashlib.sha256(_canonical(scope).encode("utf-8")).hexdigest()
    return scope, digest


def task_authorization_scope(
    task: dict[str, Any] | None,
) -> tuple[dict[str, Any], str] | None:
    if not isinstance(task, dict):
        return None
    try:
        metadata = json.loads(task.get("recovery_json") or "{}")
        scope = metadata.get("authorization_scope")
        digest = metadata.get("authorization_scope_digest")
    except (TypeError, json.JSONDecodeError):
        return None
    if (
        not isinstance(scope, dict)
        or not isinstance(digest, str)
        or hashlib.sha256(_canonical(scope).encode("utf-8")).hexdigest() != digest
        or scope.get("objective_digest") != task.get("request_digest")
        or scope.get("source") != metadata.get("source")
        or scope.get("owner_actor") != metadata.get("owner_actor")
    ):
        return None
    return scope, digest[:24]


def classify_mac_operation(
    task: dict[str, Any] | None,
    *,
    tool: str,
    arguments: dict[str, Any],
    allowlisted_apps: frozenset[str],
) -> PolicyDecision:
    """Classify a concrete MCP operation against its immutable task scope."""
    if not isinstance(arguments, dict):
        return PolicyDecision("DENIED", "tool arguments are not a structured object")
    if not isinstance(task, dict) or task.get("state") != "RUNNING":
        return PolicyDecision("DENIED", "the owner task is not actively running")
    scoped = task_authorization_scope(task)
    scope, scope_id = scoped if scoped is not None else ({}, None)
    if requires_interactive_session(tool):
        return PolicyDecision(
            "DENIED",
            "INTERACTIVE_REQUIRED: the desktop session is reserved for the owner",
            scope_id,
        )

    app = arguments.get("app")
    if tool in {"background_research_read_repository", "background_research_save_report"}:
        research = scope.get("repository_research")
        if not isinstance(research, dict):
            return PolicyDecision("DENIED", "repository research was not requested", scope_id)
        if tool == "background_research_read_repository":
            fields = set(arguments)
            valid_path = "path" not in fields
            if "path" in fields:
                from openjarvis.tools.repository_research import validate_repository_path

                try:
                    validate_repository_path(arguments["path"])
                    valid_path = True
                except ValueError:
                    valid_path = False
            if (
                fields in ({"url"}, {"url", "path"})
                and isinstance(arguments.get("url"), str)
                and arguments["url"] in research.get("projects", [])
                and valid_path
            ):
                return PolicyDecision(
                    "ALLOWED_AUTOMATICALLY",
                    "read bounded public source from an explicitly named GitHub repository",
                    scope_id,
                )
        elif (
            research.get("write_report") is True
            and set(arguments) == {"markdown"}
            and isinstance(arguments["markdown"], str)
            and 1 <= len(arguments["markdown"].encode("utf-8")) <= 24_000
        ):
            return PolicyDecision("ALLOWED_WITH_TASK_SCOPE", "write a single Markdown report in the task workspace", scope_id)
        return PolicyDecision("DENIED", "research operation differs from the owner task scope", scope_id)

    if tool in {"background_browser_youtube_search", "background_browser_diagnose_fixture"}:
        if scoped is None or "agent-browser" not in allowlisted_apps:
            return PolicyDecision("DENIED", "the task browser is not authorized", scope_id)
        if tool == "background_browser_diagnose_fixture":
            allowed = (
                not arguments
                and "agent-browser" in scope.get("apps", [])
                and scope.get("browser_fixture") is True
                and scope.get("chrome_devtools") is True
            )
        else:
            browser = scope.get("public_browser")
            allowed = (
                scope.get("background_youtube") is True
                and isinstance(browser, dict)
                and set(arguments) == {"query"}
                and isinstance(arguments["query"], str)
                and arguments["query"] == browser.get("query")
            )
        if not allowed:
            return PolicyDecision("DENIED", "browser operation differs from the owner task scope", scope_id)
        return PolicyDecision(
            "ALLOWED_WITH_TASK_SCOPE",
            "fixed headless operation in a fresh task-owned browser session",
            scope_id,
        )

    if tool in {"desktop_status", "desktop_apps"}:
        if arguments:
            return PolicyDecision(
                "DENIED", "read-only status tools accept no arguments", scope_id
            )
        if not scope.get("apps") and scope.get("mac_diagnostics") is not True:
            return PolicyDecision(
                "APPROVAL_REQUIRED",
                "application status would expand the owner-authored task scope",
                scope_id,
            )
        return PolicyDecision(
            "ALLOWED_AUTOMATICALLY",
            "read-only status for task-scoped allowlisted apps",
            scope_id,
        )
    if tool in {"get_disk_usage", "get_system_info"}:
        if arguments:
            return PolicyDecision(
                "DENIED", "read-only diagnostic tools accept no arguments", scope_id
            )
        if scope.get("mac_diagnostics") is not True:
            return PolicyDecision(
                "APPROVAL_REQUIRED",
                "system diagnostics would expand the owner-authored task scope",
                scope_id,
            )
        return PolicyDecision(
            "ALLOWED_AUTOMATICALLY",
            "bounded read-only Mac diagnostic explicitly requested by the owner",
            scope_id,
        )
    if tool == "get_active_app":
        if arguments:
            return PolicyDecision(
                "DENIED", "foreground-app inspection accepts no arguments", scope_id
            )
        if scope.get("inspect_foreground") is not True and not scope.get("apps"):
            return PolicyDecision(
                "APPROVAL_REQUIRED",
                "foreground-app inspection would expand the owner-authored task scope",
                scope_id,
            )
        return PolicyDecision(
            "ALLOWED_AUTOMATICALLY",
            "read-only foreground identity is filtered to allowlisted owner-scoped apps",
            scope_id,
        )
    if tool == "capture_screen":
        if arguments:
            return PolicyDecision(
                "DENIED", "screen capture accepts no arguments", scope_id
            )
        return PolicyDecision(
            "APPROVAL_REQUIRED",
            "capturing the full screen may expose unrelated private content",
            scope_id,
        )
    if tool == "desktop_observe":
        if not isinstance(app, str) or app not in allowlisted_apps:
            return PolicyDecision(
                "DENIED",
                "the observed app is not in the exact administrator allowlist",
                scope_id,
            )
        if app not in scope.get("apps", []):
            return PolicyDecision(
                "APPROVAL_REQUIRED",
                "observing this app would expand the owner-authored task scope",
                scope_id,
            )
        return PolicyDecision(
            "ALLOWED_AUTOMATICALLY",
            "read-only Accessibility inspection of a task-scoped app",
            scope_id,
        )
    if tool == "computer_use_observe":
        if (
            set(arguments) - {"app", "pid", "windowTitle"}
            or not isinstance(app, str)
            or app not in allowlisted_apps
            or app not in scope.get("apps", [])
            or not isinstance(arguments.get("windowTitle"), str)
            or not arguments["windowTitle"].strip()
            or len(arguments["windowTitle"]) > 200
        ):
            return PolicyDecision("DENIED", "visual observation requires one exact scoped allowlisted app window", scope_id)
        if scope.get("computer_use_visual") is not True:
            return PolicyDecision("APPROVAL_REQUIRED", "sending this window's visual content to the task model was not explicitly requested", scope_id)
        return PolicyDecision("ALLOWED_AUTOMATICALLY", "window-only visual observation explicitly requested for this scoped app", scope_id)
    if tool == "computer_use_create_fixture":
        if (
            arguments
            or "agent-browser" not in allowlisted_apps
            or "agent-browser" not in scope.get("apps", [])
            or scope.get("browser_fixture") is not True
            or scope.get("chrome_devtools") is not True
        ):
            return PolicyDecision("DENIED", "disposable browser fixtures require the exact owner-scoped Chrome DevTools test request", scope_id)
        return PolicyDecision("ALLOWED_WITH_TASK_SCOPE", "creates only a fixed, local, task-owned JavaScript diagnostic fixture", scope_id)
    if tool == "computer_use_action":
        action = arguments.get("action")
        base = {"app", "observation_id", "action", "x", "y", "target_id", "target_role", "target_label"}
        extras = {"scroll": {"direction", "amount"}, "drag": {"end_x", "end_y", "end_target_id", "end_target_role", "end_target_label"}}
        expected = base | extras.get(action, set())
        coordinate_keys = ("x", "y") + (("end_x", "end_y") if action == "drag" else ())
        ids = ("target_id", "end_target_id") if action == "drag" else ("target_id",)
        strings = ("target_role", "target_label", "end_target_role", "end_target_label") if action == "drag" else ("target_role", "target_label")
        if (
            set(arguments) != expected
            or action not in {"move", "click", "double_click", "right_click", "scroll", "drag"}
            or not isinstance(app, str)
            or app not in allowlisted_apps
            or app not in scope.get("apps", [])
            or not re.fullmatch(r"[0-9a-f]{48}", str(arguments.get("observation_id") or ""))
            or any(not isinstance(arguments.get(key), int) or isinstance(arguments.get(key), bool) or not 0 <= arguments[key] <= 4000 for key in coordinate_keys)
            or any(not isinstance(arguments.get(key), int) or isinstance(arguments.get(key), bool) or not 0 <= arguments[key] <= 5000 for key in ids)
            or any(not isinstance(arguments.get(key), str) or len(arguments[key]) > (100 if key.endswith("role") else 200) for key in strings)
            or (action == "scroll" and (arguments.get("direction") not in {"up", "down", "left", "right"} or not isinstance(arguments.get("amount"), int) or isinstance(arguments.get("amount"), bool) or not 1 <= arguments["amount"] <= 8))
        ):
            return PolicyDecision("DENIED", "computer-use pointer action failed exact schema or app-scope validation", scope_id)
        if scope.get("computer_use_visual") is not True:
            return PolicyDecision("APPROVAL_REQUIRED", "foreground pointer interaction was not explicitly included in the owner task", scope_id)
        if action in {"move", "scroll"}:
            return PolicyDecision("ALLOWED_WITH_TASK_SCOPE", "pointer movement is bounded to a fresh task-scoped app window", scope_id)
        public_search = scope.get("public_search")
        target_label = arguments["target_label"].strip()
        safe_search_field = arguments["target_role"] in {"AXSearchField", "AXTextField"} and re.search(r"search|address|omnibox", target_label, re.I)
        safe_search_button = arguments["target_role"] == "AXButton" and target_label.casefold() in {"search", "google search", "back", "forward", "reload"}
        if (
            scope.get("computer_use_visual") is True
            and isinstance(public_search, dict)
            and app == "agent-browser"
            and action == "click"
            and (safe_search_field or safe_search_button)
        ):
            return PolicyDecision("ALLOWED_WITH_TASK_SCOPE", "click is bound to a native-verified public-search or navigation control in the isolated task browser", scope_id)
        if action == "drag":
            return PolicyDecision("APPROVAL_REQUIRED", "drag-and-drop can change application data and needs exact owner approval", scope_id)
        return PolicyDecision("APPROVAL_REQUIRED", "coordinate clicks require approval because the specific UI target may have consequential behavior", scope_id)
    if tool == "safari_youtube_search":
        if set(arguments) != {"app", "query"}:
            return PolicyDecision(
                "DENIED", "Safari search accepts only an app and exact query", scope_id
            )
        if app != "com.apple.Safari" or app not in allowlisted_apps:
            return PolicyDecision(
                "DENIED", "Safari is not in the exact administrator allowlist", scope_id
            )
        browser = scope.get("public_browser")
        if not isinstance(browser, dict) or browser.get("domain") != "www.youtube.com":
            return PolicyDecision(
                "APPROVAL_REQUIRED",
                "YouTube browsing is outside the owner-authored task scope",
                scope_id,
            )
        if app not in scope.get("apps", []):
            return PolicyDecision(
                "DENIED", "Safari is outside the owner-authored app scope", scope_id
            )
        if arguments.get("query") != browser.get("query"):
            return PolicyDecision(
                "APPROVAL_REQUIRED",
                "the query expands beyond the owner-authored task scope",
                scope_id,
            )
        return PolicyDecision(
            "ALLOWED_AUTOMATICALLY",
            "the exact public YouTube query is within owner task scope",
            scope_id,
        )
    if tool == "safari_public_research":
        if set(arguments) != {"app", "query", "source_limit"}:
            return PolicyDecision(
                "DENIED",
                "public research accepts only Safari, the exact query, "
                "and a source limit",
                scope_id,
            )
        if (
            arguments.get("app") != "com.apple.Safari"
            or "com.apple.Safari" not in allowlisted_apps
        ):
            return PolicyDecision(
                "DENIED", "Safari is not in the exact administrator allowlist", scope_id
            )
        research = scope.get("public_research")
        if not isinstance(research, dict) or "com.apple.Safari" not in scope.get(
            "apps", []
        ):
            return PolicyDecision(
                "APPROVAL_REQUIRED",
                "public research was not authorized in this owner task",
                scope_id,
            )
        if (
            normalize_public_research_query(arguments.get("query"))
            != research.get("query")
            or arguments.get("source_limit") != research.get("source_limit")
        ):
            return PolicyDecision(
                "APPROVAL_REQUIRED",
                "research query or source limit expands beyond task scope",
                scope_id,
            )
        return PolicyDecision(
            "ALLOWED_AUTOMATICALLY",
            "bounded public research matches the owner task",
            scope_id,
        )
    if tool == "open_browser_workspace":
        if set(arguments) != {"url"}:
            return PolicyDecision(
                "DENIED", "browser workspace accepts only one URL", scope_id
            )
        raw_url = arguments.get("url")
        if raw_url == "about:blank":
            return PolicyDecision(
                "APPROVAL_REQUIRED",
                "creating a task browser window requires explicit owner intent",
                scope_id,
            )
        try:
            parsed = urlsplit(raw_url) if isinstance(raw_url, str) else None
        except ValueError:
            parsed = None
        if parsed is not None and parsed.scheme == "file":
            from openjarvis.tasks.task_workspace import TaskWorkspace

            try:
                fixture_root_raw = TaskWorkspace(str(task.get("id") or "")).browser_fixture_dir()
                raw_path = Path(unquote(parsed.path))
                if any(path.is_symlink() for path in (fixture_root_raw, fixture_root_raw.parent, fixture_root_raw.parent.parent, fixture_root_raw.parent.parent.parent, raw_path, raw_path.parent, raw_path.parent.parent, raw_path.parent.parent.parent)):
                    raise ValueError("symlinked fixture path")
                fixture_root = fixture_root_raw.resolve(strict=False)
                local_path = raw_path.resolve(strict=True)
                local_info = local_path.stat()
                allowed_fixture = (
                    scope.get("browser_fixture") is True
                    and local_info.st_uid == os.getuid()
                    and stat.S_ISREG(local_info.st_mode)
                    and local_info.st_nlink == 1
                    and stat.S_IMODE(local_info.st_mode) == 0o600
                    and local_path.parent.parent == fixture_root.resolve(strict=False)
                    and local_path.name == "index.html"
                    and local_path.is_file()
                )
            except (OSError, RuntimeError, ValueError):
                allowed_fixture = False
            if not allowed_fixture:
                return PolicyDecision("DENIED", "local navigation is limited to the generated task-owned fixture", scope_id)
            return PolicyDecision("ALLOWED_WITH_TASK_SCOPE", "navigation stays on the task-owned disposable local fixture", scope_id)
        if (
            parsed is None
            or parsed.scheme != "https"
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
        ):
            return PolicyDecision(
                "DENIED", "only credential-free HTTPS navigation is eligible", scope_id
            )
        hosts = set(scope.get("public_domains", []))
        for scoped_url in scope.get("explicit_https_urls", []):
            try:
                hosts.add(urlsplit(scoped_url).hostname)
            except (TypeError, ValueError):
                continue
        if parsed.hostname not in hosts:
            return PolicyDecision(
                "APPROVAL_REQUIRED",
                "the site expands beyond the owner-authored task scope",
                scope_id,
            )
        return PolicyDecision(
            "ALLOWED_AUTOMATICALLY",
            "public HTTPS navigation in the isolated task browser profile",
            scope_id,
        )
    if tool in {"finder_list_directory", "finder_find_files"}:
        finder = scope.get("finder")
        operation = "list" if tool == "finder_list_directory" else "find"
        allowed_keys = (
            {"directory", "limit"}
            if operation == "list"
            else {"directory", "name_contains", "extension", "limit"}
        )
        if set(arguments) - allowed_keys or not isinstance(
            arguments.get("directory"), str
        ):
            return PolicyDecision(
                "DENIED", "Finder arguments are outside the bounded schema", scope_id
            )
        if not isinstance(finder, dict) or operation not in finder.get(
            "operations", []
        ):
            return PolicyDecision(
                "APPROVAL_REQUIRED",
                "Finder browsing expands beyond the owner-authorized folder scope",
                scope_id,
            )
        if not _path_is_scoped(arguments.get("directory"), finder.get("directories")):
            return PolicyDecision(
                "APPROVAL_REQUIRED",
                "The requested Finder folder is outside the owner-authorized scope",
                scope_id,
            )
        return PolicyDecision(
            "ALLOWED_AUTOMATICALLY",
            "read-only Finder listing within the owner-authorized folder",
            scope_id,
        )
    if tool in {"finder_open_file", "finder_reveal_file"}:
        finder = scope.get("finder")
        operation = "open" if tool == "finder_open_file" else "reveal"
        if set(arguments) != {"path"} or not isinstance(arguments.get("path"), str):
            return PolicyDecision(
                "DENIED", "Finder file actions accept only one file path", scope_id
            )
        if not isinstance(finder, dict) or operation not in finder.get(
            "operations", []
        ):
            return PolicyDecision(
                "APPROVAL_REQUIRED",
                "Opening or revealing files was not requested in the owner task",
                scope_id,
            )
        if not _path_is_scoped(arguments.get("path"), finder.get("directories")):
            return PolicyDecision(
                "APPROVAL_REQUIRED",
                "The requested file is outside the owner-authorized folder",
                scope_id,
            )
        if "com.apple.finder" not in allowlisted_apps:
            return PolicyDecision(
                "DENIED", "Finder is not in the exact administrator allowlist", scope_id
            )
        return PolicyDecision(
            "ALLOWED_AUTOMATICALLY",
            "single-file Finder action within the owner-authorized folder",
            scope_id,
        )
    if tool in {
        "intellij_open_project",
        "intellij_inspect_project",
        "intellij_diagnose_project",
    }:
        ide = scope.get("intellij")
        operation = (
            "open_project" if tool == "intellij_open_project" else "diagnose_java"
        )
        if tool == "intellij_inspect_project":
            operation = "inspect_project"
        allowed_keys = (
            {"project_dir", "limit"}
            if tool == "intellij_inspect_project"
            else {"project_dir"}
        )
        if (
            set(arguments) - allowed_keys
            or "project_dir" not in arguments
            or not isinstance(arguments.get("project_dir"), str)
        ):
            return PolicyDecision(
                "DENIED", "IntelliJ tools accept only one project directory", scope_id
            )
        if tool == "intellij_inspect_project":
            limit = arguments.get("limit", 120)
            if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 200:
                return PolicyDecision("DENIED", "IntelliJ inspection limit is outside bounds", scope_id)
        if "com.jetbrains.intellij" not in allowlisted_apps:
            return PolicyDecision(
                "DENIED",
                "IntelliJ IDEA is not in the exact administrator allowlist",
                scope_id,
            )
        if not isinstance(ide, dict) or operation not in ide.get("operations", []):
            return PolicyDecision(
                "APPROVAL_REQUIRED",
                "IntelliJ project access expands beyond the owner task",
                scope_id,
            )
        if not _path_is_scoped(arguments.get("project_dir"), ide.get("projects")):
            return PolicyDecision(
                "APPROVAL_REQUIRED",
                "The IntelliJ project is outside the owner-authorized directory",
                scope_id,
            )
        outcome = (
            "ALLOWED_WITH_TASK_SCOPE"
            if operation == "diagnose_java"
            else "ALLOWED_AUTOMATICALLY"
        )
        return PolicyDecision(
            outcome,
            "IntelliJ action stays within the authorized disposable project",
            scope_id,
        )
    if tool == "finder_write_task_summary":
        finder = scope.get("finder")
        if (
            set(arguments) != {"directory", "content"}
            or not isinstance(arguments.get("content"), str)
            or len(arguments["content"]) > 32_000
        ):
            return PolicyDecision(
                "DENIED",
                "Task summary write exceeds the fixed workspace operation schema",
                scope_id,
            )
        if not isinstance(finder, dict) or "write_summary" not in finder.get(
            "operations", []
        ):
            return PolicyDecision(
                "APPROVAL_REQUIRED",
                "Writing a summary was not requested by the owner",
                scope_id,
            )
        if not _path_is_scoped(arguments.get("directory"), finder.get("directories")):
            return PolicyDecision(
                "APPROVAL_REQUIRED",
                "The summary destination is outside the owner-authorized workspace",
                scope_id,
            )
        return PolicyDecision(
            "ALLOWED_WITH_TASK_SCOPE",
            "summary write is limited to the authorized temporary workspace",
            scope_id,
        )
    if tool == "desktop_action" and arguments.get("action") == "launch":
        from openjarvis.mac_desktop_mcp import _desktop_action_validation_error

        if _desktop_action_validation_error(arguments):
            return PolicyDecision(
                "DENIED", "desktop launch arguments failed strict validation", scope_id
            )
        if not isinstance(app, str) or app not in allowlisted_apps:
            return PolicyDecision(
                "DENIED",
                "the application is not in the exact administrator allowlist",
                scope_id,
            )
        if arguments.get("restartExisting") is True:
            return PolicyDecision(
                "APPROVAL_REQUIRED",
                "restarting an application is a high-impact local action",
                scope_id,
            )
        if "url" in arguments:
            try:
                parsed = urlsplit(arguments["url"])
            except (TypeError, ValueError):
                parsed = None
            if (
                parsed is None
                or parsed.scheme != "https"
                or not parsed.hostname
                or parsed.username is not None
                or parsed.password is not None
            ):
                return PolicyDecision(
                    "DENIED", "Safari launch URL is not credential-free HTTPS", scope_id
                )
            hosts = set(scope.get("public_domains", []))
            for scoped_url in scope.get("explicit_https_urls", []):
                try:
                    hosts.add(urlsplit(scoped_url).hostname)
                except (TypeError, ValueError):
                    continue
            if parsed.hostname not in hosts:
                return PolicyDecision(
                    "APPROVAL_REQUIRED",
                    "the Safari destination exceeds the owner-authored task scope",
                    scope_id,
                )
        if app not in scope.get("apps", []):
            return PolicyDecision(
                "APPROVAL_REQUIRED",
                "launching this app expands beyond the owner-authored task scope",
                scope_id,
            )
        return PolicyDecision(
            "ALLOWED_AUTOMATICALLY",
            "launch of an allowlisted app named in the owner task",
            scope_id,
        )
    if tool == "desktop_action" and arguments.get("action") in {"click", "type_text", "press_key"}:
        from openjarvis.mac_desktop_mcp import _desktop_action_validation_error

        if _desktop_action_validation_error(arguments):
            return PolicyDecision("DENIED", "desktop action arguments failed strict target validation", scope_id)
        if app not in allowlisted_apps or app not in scope.get("apps", []):
            return PolicyDecision("APPROVAL_REQUIRED", "the target app is outside the owner task scope", scope_id)
        browser = scope.get("public_search")
        selector = arguments.get("selector") if isinstance(arguments.get("selector"), dict) else {}
        precondition = arguments.get("precondition") if isinstance(arguments.get("precondition"), dict) else {}
        action = arguments.get("action")
        if isinstance(browser, dict) and app == "agent-browser" and browser.get("query"):
            search_target = (
                selector.get("field") == "role"
                and selector.get("value") in {"AXSearchField", "AXTextField"}
            ) or (
                selector.get("field") == "label"
                and bool(re.search(r"search|address", str(selector.get("value")), re.I))
            )
            if action == "type_text" and search_target and arguments.get("text") == browser.get("query"):
                return PolicyDecision("ALLOWED_WITH_TASK_SCOPE", "exact owner-requested public search text is entered only into the unique accessible search field", scope_id)
            if action == "press_key" and search_target and arguments.get("key") == "Return" and precondition.get("valueContains") == browser.get("query"):
                return PolicyDecision("ALLOWED_WITH_TASK_SCOPE", "Return submits only the exact owner-requested public search query", scope_id)
            if action == "click" and selector.get("field") == "label" and str(selector.get("value", "")).strip().lower() in {"search", "google search"}:
                return PolicyDecision("ALLOWED_WITH_TASK_SCOPE", "click is limited to the visible public-search button", scope_id)
        if (
            action == "press_key"
            and app == "agent-browser"
            and scope.get("chrome_devtools") is True
            and arguments.get("key") in {"cmd+alt+i", "F12"}
        ):
            return PolicyDecision("ALLOWED_WITH_TASK_SCOPE", "the owner explicitly requested opening Chrome DevTools for this task", scope_id)
        if (
            action == "click"
            and app == "agent-browser"
            and scope.get("chrome_devtools") is True
            and selector.get("field") == "label"
            and str(selector.get("value", "")).strip().casefold()
            in {"console", "network", "developer tools"}
        ):
            return PolicyDecision("ALLOWED_WITH_TASK_SCOPE", "the click selects only the requested DevTools Console or Network pane", scope_id)
        fixture_tab_label = str(selector.get("value", "")).strip()
        fixture_tab_precondition = (
            precondition.get("valueContains") == "Thozha Disposable DevTools Fixture"
            and precondition.get("selector") == selector
        )
        fixture_tab_click = (
            action == "click"
            and app == "agent-browser"
            and scope.get("chrome_devtools") is True
            and scope.get("browser_fixture") is True
            and selector.get("field") == "label"
            and bool(re.fullmatch(
                r"Thozha Disposable DevTools Fixture - Memory usage - "
                r"[0-9]+(?:\.[0-9]+)? MB",
                fixture_tab_label,
            ))
            and arguments.get("windowTitle") == "New Tab - Google Chrome"
            and fixture_tab_precondition
        )
        if fixture_tab_click:
            return PolicyDecision(
                "ALLOWED_WITH_TASK_SCOPE",
                "the click selects only this task's named disposable fixture tab",
                scope_id,
            )
        return PolicyDecision("APPROVAL_REQUIRED", "the app action is not a bounded public search operation", scope_id)
    if tool in {
        "click",
        "type_text",
        "press_key",
        "scroll",
        "desktop_action",
        "open_app",
    }:
        return PolicyDecision(
            "APPROVAL_REQUIRED",
            "the operation can change app state or inject input",
            scope_id,
        )
    if _HIGH_IMPACT_TOOLS.search(tool.replace("_", " ")):
        return PolicyDecision(
            "APPROVAL_REQUIRED",
            "the operation matches a high-impact action category",
            scope_id,
        )
    return PolicyDecision("DENIED", "unknown or unreviewed operation", scope_id)


def classify_development_operation(
    *, capability_bound: bool, active_task: bool, task_scope_id: str | None = None
) -> PolicyDecision:
    if capability_bound and active_task:
        return PolicyDecision(
            "ALLOWED_WITH_TASK_SCOPE",
            "the action is bounded by the approved task workspace capability",
            task_scope_id,
        )
    return PolicyDecision(
        "DENIED", "development action lacks an active task-scoped capability"
    )


def classify_non_mac_operation(
    task: dict[str, Any] | None,
    *,
    server: str,
    tool: str,
    arguments: dict[str, Any],
) -> PolicyDecision:
    """Classify unsupported MCP or shell requests without authorizing dispatch."""
    if not isinstance(task, dict) or task.get("state") != "RUNNING":
        return PolicyDecision("DENIED", "the owner task is not actively running")
    if not isinstance(arguments, dict):
        return PolicyDecision("DENIED", "tool arguments are not a structured object")
    normalized = f"{server} {tool}".replace("_", " ")
    if _HIGH_IMPACT_TOOLS.search(normalized):
        return PolicyDecision(
            "APPROVAL_REQUIRED",
            "the operation may cause external, financial, privacy, or lasting harm",
        )
    command = arguments.get("command")
    if (
        tool in {"shell_exec", "run_shell", "execute_command"}
        and isinstance(command, str)
        and _DESTRUCTIVE_COMMAND.search(command)
    ):
        return PolicyDecision(
            "APPROVAL_REQUIRED",
            "the command contains a destructive or remote mutation pattern",
        )
    return PolicyDecision("DENIED", "unknown or unreviewed operation")


def record_decision(
    store: Any,
    *,
    task_id: str,
    operation: str,
    target: str,
    decision: PolicyDecision,
    stage: str,
) -> None:
    store.record_event(
        task_id,
        "authorization.decision",
        {
            "operation": operation,
            "target": target[:500],
            "decision": decision.outcome,
            "reason": decision.reason[:300],
            "task_scope_id": decision.task_scope_id,
            "stage": stage,
        },
    )

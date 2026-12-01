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
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

_OWNER = re.compile(r"device:([0-9a-f]{32})\Z")
_YOUTUBE_PATTERNS = (
    re.compile(r"\bsearch\s+youtube\s+for\s+(.+)", re.IGNORECASE),
    re.compile(r"\byoutube\s+search\s+for\s+(.+)", re.IGNORECASE),
    re.compile(r"\bsearch\s+for\s+(.+?)\s+on\s+youtube\b", re.IGNORECASE),
    re.compile(r"\bsearch\s+for\s+(.+)", re.IGNORECASE),
)
_APP_ALIASES = {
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
    return False


def _finder_scope_directories(objective: str) -> list[str]:
    """Resolve only existing owner-named folders inside home or private temp."""
    raw_paths: list[str] = []
    patterns = (
        r"`(/[^`]+)`",
        r'"(/[^"\n]+)"',
        r"'(/[^'\n]+)'",
        r"(?<![A-Za-z0-9])(/(?:private/tmp|tmp|Users/[A-Za-z0-9._-]+)"
        r"(?:/[A-Za-z0-9._ -]+)*)",
    )
    for pattern in patterns:
        raw_paths.extend(re.findall(pattern, objective))
    if re.search(r"\bdownloads\b", objective, re.IGNORECASE):
        raw_paths.append(str(Path.home() / "Downloads"))

    roots: set[str] = set()
    allowed_bases = (Path.home(), Path("/private/tmp"))
    for raw in raw_paths[:8]:
        candidate = Path(raw.rstrip(".,;:!?")).expanduser()
        if str(candidate).startswith("/tmp/"):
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
            r"\s+(?:and\s+(?:show|display|return|summari[sz]e)|show\s+me|in\s+safari|on\s+safari)\b|[,;.!?\n]",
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

    app = arguments.get("app")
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
        if scope.get("inspect_foreground") is not True:
            return PolicyDecision(
                "APPROVAL_REQUIRED",
                "foreground-app inspection would expand the owner-authored task scope",
                scope_id,
            )
        return PolicyDecision(
            "ALLOWED_AUTOMATICALLY",
            "read-only foreground app inspection explicitly requested by the owner",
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
        if arguments.get("query") != research.get("query") or arguments.get(
            "source_limit"
        ) != research.get("source_limit"):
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
    if tool in {"intellij_open_project", "intellij_diagnose_project"}:
        ide = scope.get("intellij")
        operation = (
            "open_project" if tool == "intellij_open_project" else "diagnose_java"
        )
        if set(arguments) != {"project_dir"} or not isinstance(
            arguments.get("project_dir"), str
        ):
            return PolicyDecision(
                "DENIED", "IntelliJ tools accept only one project directory", scope_id
            )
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
            "ALLOWED_AUTOMATICALLY"
            if operation == "open_project"
            else "ALLOWED_WITH_TASK_SCOPE"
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

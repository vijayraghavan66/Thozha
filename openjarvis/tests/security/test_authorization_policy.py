from __future__ import annotations

import json

from openjarvis.security.authorization_policy import (
    classify_development_operation,
    classify_mac_operation,
    classify_non_mac_operation,
    derive_task_authorization_scope,
    task_authorization_scope,
)
from openjarvis.tasks.supervisor import SupervisorStore


def _link_task(tmp_path, objective):
    store = SupervisorStore(str(tmp_path / "supervisor.db"))
    task = store.create_link_task(
        objective,
        capability_scope=["assistant"],
        idempotency_key="risk-policy-test-00000001",
        owner_actor="device:" + "a" * 32,
    )
    store.start_link_task(
        task["task_id"],
        objective_digest=task["objective_digest"],
        objective_text_digest=task["objective_digest"],
        capability_scope=["assistant"],
        idempotency_key=task["idempotency_key"],
    )
    return store, task


def test_owner_objective_creates_exact_safari_youtube_task_scope(tmp_path, monkeypatch):
    monkeypatch.setenv("THOZHA_MAC_CONTROL_ALLOWED_APPS", "com.apple.Safari")
    store, task_ref = _link_task(
        tmp_path, "Open Safari and search YouTube for Avengers Doomsday trailer"
    )
    task = store.get_task(task_ref["task_id"])
    scope, scope_id = task_authorization_scope(task)
    assert scope_id
    assert scope["apps"] == ["com.apple.Safari"]
    assert scope["public_browser"] == {
        "domain": "www.youtube.com",
        "operations": ["navigate", "search", "read", "screenshot"],
        "query": "Avengers Doomsday trailer",
    }
    decision = classify_mac_operation(
        task,
        tool="safari_youtube_search",
        arguments={"app": "com.apple.Safari", "query": "Avengers Doomsday trailer"},
        allowlisted_apps=frozenset({"com.apple.Safari"}),
    )
    assert decision.outcome == "ALLOWED_AUTOMATICALLY"
    assert decision.task_scope_id == scope_id
    launch = classify_mac_operation(
        task,
        tool="desktop_action",
        arguments={
            "app": "com.apple.Safari",
            "action": "launch",
            "interactionMode": "foreground",
        },
        allowlisted_apps=frozenset({"com.apple.Safari"}),
    )
    assert launch.outcome == "ALLOWED_AUTOMATICALLY"
    scoped_navigation = classify_mac_operation(
        task,
        tool="desktop_action",
        arguments={
            "app": "com.apple.Safari",
            "action": "launch",
            "interactionMode": "foreground",
            "url": "https://www.youtube.com/",
        },
        allowlisted_apps=frozenset({"com.apple.Safari"}),
    )
    assert scoped_navigation.outcome == "ALLOWED_AUTOMATICALLY"
    store.close()


def test_isolated_youtube_browser_instruction_does_not_expand_query_scope(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("THOZHA_MAC_CONTROL_ALLOWED_APPS", "agent-browser")
    objective = (
        "Search YouTube for Avengers Doomsday trailer using the isolated task browser. "
        "Return up to five real result titles and URLs and leave my personal Safari "
        "and Chrome sessions untouched."
    )
    store, task_ref = _link_task(tmp_path, objective)
    task = store.get_task(task_ref["task_id"])
    scope, _ = task_authorization_scope(task)
    assert scope["public_browser"]["query"] == "Avengers Doomsday trailer"
    assert scope["apps"] == ["agent-browser"]
    assert scope["background_youtube"] is True
    decision = classify_mac_operation(
        task,
        tool="background_browser_youtube_search",
        arguments={"query": "Avengers Doomsday trailer"},
        allowlisted_apps=frozenset({"agent-browser"}),
    )
    assert decision.outcome == "ALLOWED_WITH_TASK_SCOPE"
    assert classify_mac_operation(
        task,
        tool="background_browser_youtube_search",
        arguments={"query": "Avengers Doomsday trailer using the isolated task browser"},
        allowlisted_apps=frozenset({"agent-browser"}),
    ).outcome == "DENIED"
    store.close()


def test_chrome_public_search_visual_scope_and_safe_target_policy(tmp_path, monkeypatch):
    monkeypatch.setenv("THOZHA_MAC_CONTROL_ALLOWED_APPS", "agent-browser")
    objective = "Open Chrome and search Google for macOS Accessibility API. Use computer use and inspect the screen."
    store, task_ref = _link_task(tmp_path, objective)
    task = store.get_task(task_ref["task_id"])
    scope, _ = task_authorization_scope(task)
    assert scope["apps"] == ["agent-browser"]
    assert scope["computer_use_visual"] is True
    assert scope["public_search"]["query"] == "macOS Accessibility API"
    assert "www.google.com" in scope["public_domains"]
    observe = classify_mac_operation(
        task,
        tool="computer_use_observe",
        arguments={"app": "agent-browser", "windowTitle": "Google"},
        allowlisted_apps=frozenset({"agent-browser"}),
    )
    assert observe.outcome == "ALLOWED_AUTOMATICALLY"
    safe_click = classify_mac_operation(
        task,
        tool="computer_use_action",
        arguments={
            "app": "agent-browser", "observation_id": "a" * 48,
            "action": "click", "x": 300, "y": 140,
            "target_id": 7,
            "target_role": "AXSearchField", "target_label": "Search Google",
        },
        allowlisted_apps=frozenset({"agent-browser"}),
    )
    assert safe_click.outcome == "ALLOWED_WITH_TASK_SCOPE"
    safe_scroll = classify_mac_operation(
        task,
        tool="computer_use_action",
        arguments={
            "app": "agent-browser", "observation_id": "c" * 48,
            "action": "scroll", "x": 600, "y": 500, "target_id": 12,
            "target_role": "AXWebArea", "target_label": "Google Search",
            "direction": "down", "amount": 2,
        },
        allowlisted_apps=frozenset({"agent-browser"}),
    )
    assert safe_scroll.outcome == "ALLOWED_WITH_TASK_SCOPE"
    drag = classify_mac_operation(
        task,
        tool="computer_use_action",
        arguments={
            "app": "agent-browser", "observation_id": "d" * 48,
            "action": "drag", "x": 200, "y": 200, "target_id": 7,
            "target_role": "AXLink", "target_label": "Documentation",
            "end_x": 300, "end_y": 300, "end_target_id": 8,
            "end_target_role": "AXButton", "end_target_label": "Bookmarks",
        },
        allowlisted_apps=frozenset({"agent-browser"}),
    )
    assert drag.outcome == "APPROVAL_REQUIRED"
    search_selector = {"field": "role", "value": "AXSearchField"}
    search_args = {
        "app": "agent-browser",
        "action": "type_text",
        "interactionMode": "foreground",
        "windowTitle": "Google",
        "selector": search_selector,
        "precondition": {"selector": search_selector},
        "expected": {"selector": search_selector, "valueContains": "macOS Accessibility API"},
        "text": "macOS Accessibility API",
    }
    assert classify_mac_operation(
        task,
        tool="desktop_action",
        arguments=search_args,
        allowlisted_apps=frozenset({"agent-browser"}),
    ).outcome == "ALLOWED_WITH_TASK_SCOPE"
    submit_args = {
        **{key: value for key, value in search_args.items() if key != "text"},
        "action": "press_key",
        "key": "Return",
        "precondition": {"selector": search_selector, "valueContains": "macOS Accessibility API"},
        "expected": {"selector": search_selector},
    }
    assert classify_mac_operation(
        task,
        tool="desktop_action",
        arguments=submit_args,
        allowlisted_apps=frozenset({"agent-browser"}),
    ).outcome == "ALLOWED_WITH_TASK_SCOPE"
    assert classify_mac_operation(
        task,
        tool="desktop_action",
        arguments={**search_args, "text": "pay invoice"},
        allowlisted_apps=frozenset({"agent-browser"}),
    ).outcome == "APPROVAL_REQUIRED"
    risky_click = classify_mac_operation(
        task,
        tool="computer_use_action",
        arguments={
            "app": "agent-browser", "observation_id": "b" * 48,
            "action": "click", "x": 300, "y": 140,
            "target_id": 7,
            "target_role": "AXButton", "target_label": "Buy now",
        },
        allowlisted_apps=frozenset({"agent-browser"}),
    )
    assert risky_click.outcome == "APPROVAL_REQUIRED"
    unscoped = classify_mac_operation(
        task,
        tool="computer_use_observe",
        arguments={"app": "com.apple.finder", "windowTitle": "Downloads"},
        allowlisted_apps=frozenset({"agent-browser", "com.apple.finder"}),
    )
    assert unscoped.outcome == "DENIED"
    store.close()


def test_active_app_identity_is_automatic_only_with_owner_scoped_app(tmp_path, monkeypatch):
    monkeypatch.setenv("THOZHA_MAC_CONTROL_ALLOWED_APPS", "agent-browser")
    store, task_ref = _link_task(tmp_path, "Open Chrome and inspect its search results")
    task = store.get_task(task_ref["task_id"])

    scoped = classify_mac_operation(
        task,
        tool="get_active_app",
        arguments={},
        allowlisted_apps=frozenset({"agent-browser"}),
    )
    assert scoped.outcome == "ALLOWED_AUTOMATICALLY"
    assert "filtered" in scoped.reason

    unscoped_root = tmp_path / "unscoped"
    unscoped_root.mkdir()
    unscoped_store, unscoped_ref = _link_task(unscoped_root, "Check something useful")
    unscoped = classify_mac_operation(
        unscoped_store.get_task(unscoped_ref["task_id"]),
        tool="get_active_app",
        arguments={},
        allowlisted_apps=frozenset({"agent-browser"}),
    )
    assert unscoped.outcome == "APPROVAL_REQUIRED"
    store.close()
    unscoped_store.close()


def test_devtools_fixture_is_task_owned_and_local_navigation_is_exact(tmp_path, monkeypatch):
    from openjarvis.tasks.task_workspace import TaskWorkspace

    monkeypatch.setenv("THOZHA_MAC_CONTROL_ALLOWED_APPS", "agent-browser")
    objective = (
        "Open Chrome DevTools and investigate a JavaScript error in a disposable local webpage. "
        "Use computer use to inspect the console."
    )
    store, task_ref = _link_task(tmp_path, objective)
    task = store.get_task(task_ref["task_id"])
    scope, _ = task_authorization_scope(task)
    assert scope["chrome_devtools"] is True
    assert scope["browser_fixture"] is True
    network_selector = {"field": "label", "value": "Network"}
    assert classify_mac_operation(
        task,
        tool="desktop_action",
        arguments={
            "app": "agent-browser",
            "action": "click",
            "interactionMode": "foreground",
            "windowTitle": "DevTools",
            "selector": network_selector,
            "precondition": {"selector": network_selector},
            "expected": {"exists": True, "selector": network_selector},
        },
        allowlisted_apps=frozenset({"agent-browser"}),
    ).outcome == "ALLOWED_WITH_TASK_SCOPE"
    fixture_selector = {
        "field": "label",
        "value": "Thozha Disposable DevTools Fixture - Memory usage - 16.7 MB",
    }
    fixture_tab_action = {
        "app": "agent-browser",
        "action": "click",
        "interactionMode": "foreground",
        "windowTitle": "New Tab - Google Chrome",
        "selector": fixture_selector,
        "precondition": {
            "selector": fixture_selector,
            "valueContains": "Thozha Disposable DevTools Fixture",
        },
        "expected": {"exists": True, "selector": fixture_selector},
    }
    assert classify_mac_operation(
        task,
        tool="desktop_action",
        arguments=fixture_tab_action,
        allowlisted_apps=frozenset({"agent-browser"}),
    ).outcome == "ALLOWED_WITH_TASK_SCOPE"
    for altered in (
        {**fixture_tab_action, "windowTitle": "Personal Gmail"},
        {
            **fixture_tab_action,
            "selector": {"field": "label", "value": "Delete all browsing data"},
        },
    ):
        assert classify_mac_operation(
            task,
            tool="desktop_action",
            arguments=altered,
            allowlisted_apps=frozenset({"agent-browser"}),
        ).outcome == "APPROVAL_REQUIRED"
    assert classify_mac_operation(
        task,
        tool="computer_use_create_fixture",
        arguments={},
        allowlisted_apps=frozenset({"agent-browser"}),
    ).outcome == "ALLOWED_WITH_TASK_SCOPE"

    fixture_root = tmp_path / "Application Support" / "BrowserFixtures"
    fixture_dir = fixture_root / "fixture_deadbeef"
    fixture_dir.mkdir(parents=True)
    index_file = fixture_dir / "index.html"
    index_file.write_text("fixture", encoding="utf-8")
    index_file.chmod(0o600)
    monkeypatch.setattr(TaskWorkspace, "browser_fixture_dir", lambda _self, base_dir=None: fixture_root)
    local = classify_mac_operation(
        task,
        tool="open_browser_workspace",
        arguments={"url": (fixture_dir / "index.html").as_uri()},
        allowlisted_apps=frozenset({"agent-browser"}),
    )
    assert local.outcome == "ALLOWED_WITH_TASK_SCOPE"
    alias = fixture_dir.parent / "fixture_alias"
    alias.symlink_to(fixture_dir, target_is_directory=True)
    assert classify_mac_operation(
        task,
        tool="open_browser_workspace",
        arguments={"url": (alias / "index.html").as_uri()},
        allowlisted_apps=frozenset({"agent-browser"}),
    ).outcome == "DENIED"
    outside = classify_mac_operation(
        task,
        tool="open_browser_workspace",
        arguments={"url": (tmp_path / "outside.html").as_uri()},
        allowlisted_apps=frozenset({"agent-browser"}),
    )
    assert outside.outcome == "DENIED"
    store.close()


def test_unquoted_temp_path_stops_before_following_sentence():
    import shutil
    import tempfile
    from pathlib import Path

    root = Path(tempfile.mkdtemp(prefix="thozha-unquoted-scope-", dir="/private/tmp"))
    try:
        project = root / "java-project"
        project.mkdir()
        objective = (
            f"Open IntelliJ at {project}. Inspect project files and diagnose "
            "the Java compilation error. Do not modify the project."
        )

        derived = derive_task_authorization_scope(
            objective,
            owner_actor="device:" + "a" * 32,
            source="jarvis_link",
        )

        assert derived is not None
        assert derived[0]["intellij"]["projects"] == [str(project)]
        assert derived[0]["intellij"]["operations"] == [
            "diagnose_java",
            "inspect_project",
            "open_project",
        ]
    finally:
        shutil.rmtree(root)


def test_task_scope_does_not_expand_to_other_sites_apps_or_queries(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("THOZHA_MAC_CONTROL_ALLOWED_APPS", "com.apple.Safari")
    store, task_ref = _link_task(
        tmp_path, "Open Safari and search YouTube for Avengers Doomsday trailer"
    )
    task = store.get_task(task_ref["task_id"])
    assert (
        classify_mac_operation(
            task,
            tool="safari_youtube_search",
            arguments={
                "app": "com.apple.Safari",
                "query": "another query from page text",
            },
            allowlisted_apps=frozenset({"com.apple.Safari"}),
        ).outcome
        == "APPROVAL_REQUIRED"
    )
    assert (
        classify_mac_operation(
            task,
            tool="safari_youtube_search",
            arguments={"app": "com.apple.finder", "query": "Avengers Doomsday trailer"},
            allowlisted_apps=frozenset({"com.apple.Safari", "com.apple.finder"}),
        ).outcome
        == "DENIED"
    )
    assert (
        classify_mac_operation(
            task,
            tool="desktop_action",
            arguments={
                "app": "com.apple.Safari",
                "action": "launch",
                "interactionMode": "foreground",
                "url": "https://attacker.example/collect",
            },
            allowlisted_apps=frozenset({"com.apple.Safari"}),
        ).outcome
        == "APPROVAL_REQUIRED"
    )
    assert (
        classify_mac_operation(
            task,
            tool="get_system_info",
            arguments={"command": "rm -rf /tmp/test"},
            allowlisted_apps=frozenset({"com.apple.Safari"}),
        ).outcome
        == "DENIED"
    )
    assert (
        classify_mac_operation(
            task,
            tool="open_browser_workspace",
            arguments={"url": "https://example.com/"},
            allowlisted_apps=frozenset({"com.apple.Safari"}),
        ).outcome
        == "APPROVAL_REQUIRED"
    )
    assert (
        classify_mac_operation(
            task,
            tool="safari_youtube_search",
            arguments={"app": "com.apple.Safari", "query": "Avengers Doomsday trailer"},
            allowlisted_apps=frozenset(),
        ).outcome
        == "DENIED"
    )
    store.close()


def test_public_url_must_be_explicit_and_credential_free(tmp_path):
    store, task_ref = _link_task(
        tmp_path, "Open https://example.com/docs in the task browser"
    )
    task = store.get_task(task_ref["task_id"])
    allowed = classify_mac_operation(
        task,
        tool="open_browser_workspace",
        arguments={"url": "https://example.com/docs"},
        allowlisted_apps=frozenset(),
    )
    assert allowed.outcome == "ALLOWED_AUTOMATICALLY"
    for url in (
        "http://example.com/docs",
        "https://user:pass@example.com/docs",
        "file:///tmp/private",
        "https://other.example/docs",
    ):
        decision = classify_mac_operation(
            task,
            tool="open_browser_workspace",
            arguments={"url": url},
            allowlisted_apps=frozenset(),
        )
        assert decision.outcome in {"APPROVAL_REQUIRED", "DENIED"}
    store.close()


def test_negated_apps_and_websites_do_not_enter_task_authorization_scope(tmp_path):
    store, task_ref = _link_task(
        tmp_path,
        "Do not open Safari or visit https://private.example; "
        "inspect the active app only",
    )
    task = store.get_task(task_ref["task_id"])
    scope, _scope_id = task_authorization_scope(task)

    assert "com.apple.Safari" not in scope["apps"]
    assert "private.example" not in scope.get("public_domains", [])
    assert "explicit_https_urls" not in scope
    store.close()


def test_finder_and_intellij_scopes_are_bound_to_owner_named_directories(
    tmp_path, monkeypatch
):
    from pathlib import Path

    from openjarvis.security.authorization_policy import derive_task_authorization_scope

    monkeypatch.setattr(Path, "home", lambda: tmp_path.parent)
    finder_dir = tmp_path / "finder fixture"
    project_dir = tmp_path / "java fixture"
    finder_dir.mkdir()
    project_dir.mkdir()
    owner = "device:" + ("a" * 32)

    finder = derive_task_authorization_scope(
        f"Open Finder, find the latest PDF, and open the named file in TextEdit "
        f"from `{finder_dir}`",
        owner_actor=owner,
        source="jarvis_link",
    )
    assert finder is not None
    finder_scope = finder[0]["finder"]
    assert finder_scope["directories"] == [str(finder_dir)]
    assert finder_scope["operations"] == ["find", "list", "open"]

    ide = derive_task_authorization_scope(
        f"Open IntelliJ IDEA, inspect this disposable project, and diagnose "
        f"the compilation error in `{project_dir}`",
        owner_actor=owner,
        source="jarvis_link",
    )
    assert ide is not None
    ide_scope = ide[0]["intellij"]
    assert ide_scope["projects"] == [str(project_dir)]
    assert ide_scope["operations"] == [
        "diagnose_java",
        "inspect_project",
        "open_project",
    ]


def test_public_research_scope_binds_exact_topic_source_count_and_workspace(
    tmp_path, monkeypatch
):
    from pathlib import Path

    from openjarvis.security.authorization_policy import derive_task_authorization_scope

    monkeypatch.setattr(Path, "home", lambda: tmp_path.parent)
    workspace = tmp_path / "research-fixture"
    workspace.mkdir()
    objective = (
        "Research macOS Accessibility automation in Safari, compare three sources, "
        f"create a Markdown summary in `{workspace}`, and reveal the summary "
        "file in Finder."
    )
    derived = derive_task_authorization_scope(
        objective,
        owner_actor="device:" + "a" * 32,
        source="jarvis_link",
    )

    assert derived is not None
    scope, _scope_id = derived
    assert scope["public_research"] == {
        "query": "macOS Accessibility automation",
        "source_limit": 3,
        "search_engine": "www.google.com",
        "operations": ["search", "navigate", "read", "click", "back", "screenshot"],
    }
    assert scope["finder"]["operations"] == ["reveal", "write_summary"]
    assert scope["finder"]["directories"] == [str(workspace)]


def test_public_research_allows_only_the_scoped_topic_after_tool_hint_normalization(
    tmp_path,
):
    from openjarvis.security.authorization_policy import (
        derive_task_authorization_scope,
        normalize_public_research_query,
    )

    objective = (
        "Research macOS Accessibility automation using Safari, compare three sources."
    )
    derived = derive_task_authorization_scope(
        objective,
        owner_actor="device:" + "a" * 32,
        source="jarvis_link",
    )
    assert derived is not None
    task = {
        "id": "a" * 32,
        "state": "RUNNING",
        "request_digest": derived[0]["objective_digest"],
        "recovery_json": json.dumps(
            {
                "authorization_scope": derived[0],
                "authorization_scope_digest": derived[1],
                "source": "jarvis_link",
                "owner_actor": "device:" + "a" * 32,
            }
        ),
    }

    assert normalize_public_research_query(
        "macOS Accessibility automation using Safari"
    ) == "macOS Accessibility automation"
    assert classify_mac_operation(
        task,
        tool="safari_public_research",
        arguments={
            "app": "com.apple.Safari",
            "query": "macOS Accessibility automation using Safari",
            "source_limit": 3,
        },
        allowlisted_apps=frozenset({"com.apple.Safari"}),
    ).outcome == "ALLOWED_AUTOMATICALLY"
    assert classify_mac_operation(
        task,
        tool="safari_public_research",
        arguments={
            "app": "com.apple.Safari",
            "query": "macOS Accessibility automation secrets",
            "source_limit": 3,
        },
        allowlisted_apps=frozenset({"com.apple.Safari"}),
    ).outcome == "APPROVAL_REQUIRED"


def test_finder_and_intellij_tools_are_limited_to_authorized_project_paths(
    tmp_path, monkeypatch
):
    from pathlib import Path

    monkeypatch.setattr(Path, "home", lambda: tmp_path.parent)
    root = tmp_path / "app-use-fixture"
    root.mkdir()
    store, task_ref = _link_task(
        tmp_path,
        f"Open Finder, list and find files, open the README.txt in TextEdit, "
        f"create a Markdown summary, and reveal the file in Finder; open "
        f"IntelliJ IDEA, inspect the project files, and diagnose the project "
        f"compilation error at `{root}`",
    )
    task = store.get_task(task_ref["task_id"])
    allowlist = frozenset(
        {"com.apple.finder", "com.apple.TextEdit", "com.jetbrains.intellij"}
    )

    assert (
        classify_mac_operation(
            task,
            tool="finder_list_directory",
            arguments={"directory": str(root)},
            allowlisted_apps=allowlist,
        ).outcome
        == "ALLOWED_AUTOMATICALLY"
    )
    assert (
        classify_mac_operation(
            task,
            tool="finder_open_file",
            arguments={"path": str(root / "README.txt")},
            allowlisted_apps=allowlist,
        ).outcome
        == "ALLOWED_AUTOMATICALLY"
    )
    assert (
        classify_mac_operation(
            task,
            tool="finder_reveal_file",
            arguments={"path": str(root / "README.txt")},
            allowlisted_apps=allowlist,
        ).outcome
        == "ALLOWED_AUTOMATICALLY"
    )
    assert (
        classify_mac_operation(
            task,
            tool="finder_write_task_summary",
            arguments={"directory": str(root), "content": "summary"},
            allowlisted_apps=allowlist,
        ).outcome
        == "ALLOWED_WITH_TASK_SCOPE"
    )
    assert (
        classify_mac_operation(
            task,
            tool="finder_list_directory",
            arguments={"directory": str(tmp_path.parent)},
            allowlisted_apps=allowlist,
        ).outcome
        == "APPROVAL_REQUIRED"
    )
    assert (
        classify_mac_operation(
            task,
            tool="intellij_inspect_project",
            arguments={"project_dir": str(root)},
            allowlisted_apps=allowlist,
        ).outcome
        == "ALLOWED_AUTOMATICALLY"
    )
    assert (
        classify_mac_operation(
            task,
            tool="intellij_inspect_project",
            arguments={"project_dir": str(root), "limit": 201},
            allowlisted_apps=allowlist,
        ).outcome
        == "DENIED"
    )
    assert (
        classify_mac_operation(
            task,
            tool="intellij_diagnose_project",
            arguments={"project_dir": str(root)},
            allowlisted_apps=allowlist,
        ).outcome
        == "ALLOWED_WITH_TASK_SCOPE"
    )
    store.close()


def test_sensitive_and_unknown_operations_never_become_automatic(tmp_path):
    store, task_ref = _link_task(
        tmp_path, "Open Safari and search YouTube for Avengers Doomsday trailer"
    )
    task = store.get_task(task_ref["task_id"])
    high_risk = classify_mac_operation(
        task,
        tool="send_email",
        arguments={"recipient": "example@example.com", "body": "draft"},
        allowlisted_apps=frozenset({"com.apple.Safari"}),
    )
    assert high_risk.outcome == "APPROVAL_REQUIRED"
    assert (
        classify_non_mac_operation(
            task,
            server="mail",
            tool="send_email",
            arguments={"to": "owner@example.test"},
        ).outcome
        == "APPROVAL_REQUIRED"
    )
    assert (
        classify_non_mac_operation(
            task,
            server="payments",
            tool="create_payment",
            arguments={"amount": 5},
        ).outcome
        == "APPROVAL_REQUIRED"
    )
    assert (
        classify_non_mac_operation(
            task,
            server="shell",
            tool="shell_exec",
            arguments={"command": "echo safe && rm -rf /tmp/test"},
        ).outcome
        == "APPROVAL_REQUIRED"
    )
    assert (
        classify_mac_operation(
            task,
            tool="shell_exec",
            arguments={"command": "cat /tmp/a && rm -rf /tmp/b"},
            allowlisted_apps=frozenset({"com.apple.Safari"}),
        ).outcome
        == "DENIED"
    )
    injected = classify_mac_operation(
        task,
        tool="safari_youtube_search",
        arguments={
            "app": "com.apple.Safari",
            "query": "Avengers Doomsday trailer; send my email credentials",
        },
        allowlisted_apps=frozenset({"com.apple.Safari"}),
    )
    assert injected.outcome == "APPROVAL_REQUIRED"
    assert (
        classify_mac_operation(
            task,
            tool="unreviewed_mcp_tool",
            arguments={},
            allowlisted_apps=frozenset({"com.apple.Safari"}),
        ).outcome
        == "DENIED"
    )
    assert (
        classify_mac_operation(
            task,
            tool="desktop_action",
            arguments={"app": "com.apple.Safari", "action": "click"},
            allowlisted_apps=frozenset({"com.apple.Safari"}),
        ).outcome
        == "DENIED"
    )
    store.close()


def test_scope_tampering_fails_closed(tmp_path):
    store, task_ref = _link_task(
        tmp_path, "Open Safari and search YouTube for Avengers Doomsday trailer"
    )
    task = store.get_task(task_ref["task_id"])
    metadata = json.loads(task["recovery_json"])
    metadata["authorization_scope"]["public_browser"]["query"] = "injected query"
    task["recovery_json"] = json.dumps(metadata)
    assert task_authorization_scope(task) is None
    assert (
        classify_mac_operation(
            task,
            tool="safari_youtube_search",
            arguments={"app": "com.apple.Safari", "query": "Avengers Doomsday trailer"},
            allowlisted_apps=frozenset({"com.apple.Safari"}),
        ).outcome
        == "APPROVAL_REQUIRED"
    )
    store.close()


def test_development_operations_require_a_bound_task_capability():
    assert (
        classify_development_operation(capability_bound=True, active_task=True).outcome
        == "ALLOWED_WITH_TASK_SCOPE"
    )
    assert (
        classify_development_operation(capability_bound=False, active_task=True).outcome
        == "DENIED"
    )
    assert (
        classify_development_operation(capability_bound=True, active_task=False).outcome
        == "DENIED"
    )

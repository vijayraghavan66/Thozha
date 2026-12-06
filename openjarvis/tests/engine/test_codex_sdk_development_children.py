"""Role and dispatch boundaries with real task/capability stores and fake stdio.

No model, SSH connection or project code is executed by these tests.
"""

from __future__ import annotations

import io
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from openjarvis.engine import codex_sdk
from openjarvis.tasks import supervisor
from openjarvis.tasks.dev_capability import CapabilityStore
from openjarvis.tasks.dev_capability_adapter import DevelopmentCapabilityMCPAdapter
from openjarvis.tasks.development_children import DevelopmentChildren
from openjarvis.tasks.remote_dev_worker import worker_profile_fingerprint
from openjarvis.tasks.workspace_bridge import WorkspaceRegistry
from tests.worker_profile_fixture import make_worker_profile

OWNER = "device:" + "d" * 32


def _claim(store, task_id):
    run = store.link_task_run(task_id)
    store.start_link_task(
        task_id,
        objective_digest=run["objective_digest"],
        objective_text_digest=run["objective_digest"],
        capability_scope=json.loads(run["scope"]),
        idempotency_key=run["idempotency_key"],
    )


@pytest.fixture
def development(tmp_path, monkeypatch):
    home = tmp_path / "private-home"
    home.mkdir(mode=0o700)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("OPENJARVIS_HOME", str(home / "openjarvis"))
    project = tmp_path / "selected-project"
    project.mkdir()
    (project / "tests").mkdir()
    files = {
        "calc.py": b"def add(a, b):\n    return a + b\n",
        "tests/test_calc.py": (
            b"import unittest\nfrom calc import add\n"
            b"class TestAdd(unittest.TestCase):\n"
            b"    def test_add(self): self.assertEqual(add(2, 3), 5)\n"
        ),
    }
    for name, data in files.items():
        (project / name).write_bytes(data)
    store = supervisor.SupervisorStore(
        str(tmp_path / "supervisor.db"), run_recovery=False
    )
    capabilities = CapabilityStore(tmp_path / "capabilities.db")
    monkeypatch.setattr(supervisor, "_STORE_INSTANCE", store)
    monkeypatch.setenv("JARVIS_DEV_CAPABILITY_DB", capabilities.path)
    monkeypatch.setenv("JARVIS_DEV_WORKSPACE", str(project))
    # Stale process/config values must not override server-owned task binding.
    monkeypatch.setenv("JARVIS_SUPERVISOR_DB", str(tmp_path / "wrong.db"))
    worker_path, worker_config = make_worker_profile(tmp_path / "worker-fixture")
    monkeypatch.setenv("JARVIS_DEV_WORKER_CONFIG", str(worker_path))
    codex_home = tmp_path / "codex-home"
    codex_home.mkdir()
    (codex_home / "config.toml").write_text(
        '[mcp_servers.unrelated]\ncommand="/usr/bin/false"\n'
        '[mcp_servers.jarvis_dev]\ncommand="/usr/bin/false"\n'
        '[mcp_servers.jarvis_dev.env]\nJARVIS_SUPERVISOR_TASK_SCOPE="assistant"\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(codex_sdk, "CODEX_HOME", codex_home)
    parent = store.create_link_task(
        "Review the selected addition code and verify the original tests",
        capability_scope=["development"],
        idempotency_key="engine-development-parent-0001",
        owner_actor=OWNER,
    )["task_id"]
    registry = WorkspaceRegistry(store)
    selected = registry.register_for_task(parent, OWNER, str(project), list(files))
    registry.bind_worker_profile(
        parent, OWNER, worker_profile_fingerprint(worker_config)
    )
    registry.mark_staged(parent, selected["workspace_id"])
    _claim(store, parent)
    adapter = DevelopmentCapabilityMCPAdapter(
        store,
        capabilities,
        task_id=parent,
        user_id=OWNER,
        workspace_root=str(project),
    )
    authorization = adapter.authorize_task_scoped_plan({
        "plan_id": "engine-development-plan-0001",
        "allowed_ops": ["write_file", "run_tests", "artifact_export"],
        "allowed_paths": list(files),
        "max_file_bytes": 4096,
        "max_total_bytes": 16384,
        "max_writes": 3,
        "max_test_runs": 3,
        "max_repairs": 1,
    })
    assert authorization is not None
    broker = DevelopmentChildren(store, capabilities)
    delegated = broker.delegate(parent, authorization.capability_id, "Review addition")
    roles = {
        json.loads(item["scope"])[0]: item["task_id"]
        for item in delegated["children"]
    }
    _claim(store, roles["coding_child"])
    yield SimpleNamespace(
        store=store,
        capabilities=capabilities,
        capability_id=authorization.capability_id,
        broker=broker,
        parent=parent,
        roles=roles,
        project=project,
        files=files,
    )
    capabilities.close()
    store.close()


def _activate_verifier(development):
    def read_bytes(path, *, max_bytes):
        data = development.files[path]
        assert len(data) <= max_bytes
        return data

    coder = development.roles["coding_child"]
    development.broker.seal_candidate(coder, SimpleNamespace(read_bytes=read_bytes))
    development.store.transition(coder, "VERIFYING")
    development.store.finish_link_task(coder, result_text="Sealed source fixture")
    development.store.transition(coder, "COMPLETED")
    _claim(development.store, development.roles["code_verification_child"])


def _bind(development, role):
    task_id = development.parent if role == "development" else development.roles[role]
    return supervisor.bind_task(
        task_id,
        source="jarvis_link",
        scope=role,
        allowed_capabilities=supervisor.LINK_SCOPE_CAPABILITIES[role],
    )


@pytest.mark.parametrize(
    "role", ["development", "coding_child", "code_verification_child"]
)
def test_project_model_gets_only_its_mcp_and_empty_private_cwd(
    development, monkeypatch, role
):
    if role == "code_verification_child":
        _activate_verifier(development)
    monkeypatch.setenv("JARVIS_DEV_STAGING", "/unrelated-staging")
    with _bind(development, role):
        overrides = codex_sdk._config_overrides("control")
        cwd = Path(codex_sdk._working_directory_for_current_task())
    assert cwd.is_dir() and list(cwd.iterdir()) == []
    assert cwd != development.project and not cwd.is_relative_to(development.project)
    assert cwd.stat().st_mode & 0o077 == 0
    assert {
        "mcp_servers.jarvis_dev.enabled=true",
        "mcp_servers.jarvis_mac.enabled=false",
        "mcp_servers.jarvis_supervisor.enabled=false",
        "mcp_servers.unrelated.enabled=false",
        "mcp_servers.jarvis_dev.env={}",
        "mcp_servers.jarvis_dev.env_vars=[]",
        "features.shell_tool=false",
        "features.unified_exec=false",
        "features.unified_exec_tty=false",
        'web_search="disabled"',
    } <= set(overrides)
    expected_script = (
        codex_sdk.DEV_MCP if role == "development" else codex_sdk.DEV_CHILD_MCP
    )
    assert (
        f"mcp_servers.jarvis_dev.args={json.dumps([str(expected_script)])}"
        in overrides
    )
    assert (
        "mcp_servers.jarvis_dev.env.JARVIS_SUPERVISOR_DB="
        + json.dumps(development.store.db_path)
    ) in overrides
    assert not any("JARVIS_DEV_WORKSPACE=" in item for item in overrides)
    if role != "development":
        assert not any("JARVIS_DEV_STAGING=" in item for item in overrides)
        assert not any("JARVIS_DEV_AUDIT=" in item for item in overrides)


def test_unready_verifier_never_gets_a_tool_server(development):
    with _bind(development, "code_verification_child"):
        assert not codex_sdk._development_task_context_is_valid(
            supervisor.current_task_context()
        )
        with pytest.raises(codex_sdk.EngineConnectionError, match="not active"):
            codex_sdk._config_overrides("control")


@pytest.mark.parametrize("invalid", ["caps", "role", "lease", "capability", "owner"])
def test_child_context_and_grant_changes_fail_closed(development, invalid):
    task_id = development.roles["coding_child"]
    if invalid == "lease":
        with development.store._tx() as db:
            db.execute(
                "UPDATE development_child_grants SET ready=0 WHERE task_id=?",
                (task_id,),
            )
    elif invalid == "capability":
        development.capabilities.revoke(development.capability_id, reason="test")
    elif invalid == "owner":
        with development.store._tx() as db:
            db.execute(
                "UPDATE development_child_grants SET owner_actor=? WHERE task_id=?",
                ("device:" + "f" * 32, task_id),
            )
    role = "code_verification_child" if invalid == "role" else "coding_child"
    caps = supervisor.LINK_SCOPE_CAPABILITIES[role]
    if invalid == "caps":
        caps = caps | {"tool:invoke"}
    with supervisor.bind_task(
        task_id, source="jarvis_link", scope=role, allowed_capabilities=caps
    ):
        assert not codex_sdk._development_task_context_is_valid(
            supervisor.current_task_context()
        )
        with pytest.raises(codex_sdk.EngineConnectionError, match="not active"):
            codex_sdk._config_overrides("control")


@pytest.mark.parametrize("role", ["coding_child", "code_verification_child"])
def test_child_callback_allows_exact_tools_and_refuses_parent_authority(
    development, monkeypatch, role
):
    if role == "code_verification_child":
        _activate_verifier(development)
    calls = []

    def dispatch(tool, arguments, **context):
        calls.append((tool, arguments, context))
        return {"content": [], "isError": False}

    monkeypatch.setattr(codex_sdk, "_call_local_dev_mcp", dispatch)
    with _bind(development, role):
        handler = codex_sdk._approval_handler("control")
    # The SDK can invoke this after moving to its own thread/context.
    for tool in codex_sdk._development_tools_for_scope(role):
        result = handler(
            "mcpServer/tool/call",
            {"server": "jarvis_dev", "tool": tool, "arguments": {}},
        )
        assert result["isError"] is False
        assert handler(
            "mcpServer/tool/requestApproval",
            {"server": "jarvis_dev", "tool": tool},
        ) == {"decision": "accept"}
    expected_count = len(codex_sdk._development_tools_for_scope(role))
    forbidden = {
        "approve_plan", "consume_repair", "artifact_manifest",
        "export_project_artifacts", "export_project_patch", "import_project_patch",
        "delegate_project_work", "development_children_status", "shell_exec",
    }
    if role == "code_verification_child":
        forbidden |= {"write_project_file", "finalize_candidate"}
    for tool in forbidden:
        assert handler(
            "mcpServer/tool/call", {"server": "jarvis_dev", "tool": tool}
        )["isError"] is True
        assert handler(
            "mcpServer/tool/requestApproval", {"server": "jarvis_dev", "tool": tool}
        ) == {"decision": "decline"}
    assert handler(
        "mcpServer/tool/call",
        {"server": "jarvis_dev", "tool": "read_project_file",
         "arguments": {"path": "calc.py", "capability_id": development.capability_id}},
    )["isError"] is True
    for server in ("jarvis_mac", "jarvis_supervisor", "unrelated"):
        assert handler(
            "mcpServer/tool/call", {"server": server, "tool": "get_disk_usage"}
        )["isError"] is True
        assert handler(
            "mcpServer/tool/requestApproval",
            {"server": server, "tool": "get_disk_usage"},
        ) == {"decision": "decline"}
    for method in (
        "item/commandExecution/requestApproval", "item/fileChange/requestApproval"
    ):
        assert handler(method, {}) == {"decision": "decline"}
    assert len(calls) == expected_count
    assert all(
        context == {
            "supervisor_task_id": development.roles[role],
            "supervisor_task_source": "jarvis_link",
            "supervisor_task_scope": role,
        }
        for _, _, context in calls
    )


def test_parent_cancellation_is_checked_again_after_sdk_approval(
    development, monkeypatch
):
    calls = []
    monkeypatch.setattr(
        codex_sdk, "_call_local_dev_mcp", lambda *a, **k: calls.append(a)
    )
    with _bind(development, "coding_child"):
        handler = codex_sdk._approval_handler("control")
    request = {"server": "jarvis_dev", "tool": "run_project_tests"}
    assert handler("mcpServer/tool/requestApproval", request)["decision"] == "accept"
    development.store.cancel_link_task(development.parent, actor=OWNER)
    assert handler("mcpServer/tool/call", request)["isError"] is True
    assert handler("mcpServer/tool/requestApproval", request)["decision"] == "decline"
    assert calls == []


class _RetainedInput(io.StringIO):
    def close(self):
        self.sent = self.getvalue()
        super().close()


class _FakeProcess:
    def __init__(self):
        self.stdin = _RetainedInput()
        self.stdout = io.StringIO(
            json.dumps({"result": {}}) + "\n"
            + json.dumps({"result": {"content": [], "isError": False}}) + "\n"
        )
        self.pid = 2_000_099

    def terminate(self):
        pass

    def wait(self, timeout=None):
        return 0


def test_stdio_child_dispatch_uses_bound_script_and_sanitized_environment(
    development, monkeypatch
):
    launched = []
    process = _FakeProcess()

    def launch(argv, **kwargs):
        launched.append((argv, kwargs))
        return process

    monkeypatch.setattr(codex_sdk.subprocess, "Popen", launch)
    monkeypatch.setenv("OPENAI_API_KEY", "fixture-secret-never-forwarded")
    monkeypatch.setenv("JARVIS_SUPERVISOR_APPROVED_OPERATION", "1")
    monkeypatch.setenv("JARVIS_SUPERVISOR_APPROVAL_ID", "unrelated-parent-approval")
    result = codex_sdk._call_local_dev_mcp(
        "read_project_file", {"path": "calc.py"},
        supervisor_task_id=development.roles["coding_child"],
        supervisor_task_scope="coding_child",
    )
    assert result["isError"] is False and len(launched) == 1
    argv, kwargs = launched[0]
    assert argv == [codex_sdk.sys.executable, str(codex_sdk.DEV_CHILD_MCP)]
    env = kwargs["env"]
    assert env["JARVIS_SUPERVISOR_DB"] == development.store.db_path
    assert env["JARVIS_SUPERVISOR_TASK_SCOPE"] == "coding_child"
    assert env["JARVIS_DEV_CAPABILITY_DB"] == development.capabilities.path
    assert env["JARVIS_SUPERVISOR_APPROVED_OPERATION"] == "0"
    assert not {
        "OPENAI_API_KEY", "JARVIS_SUPERVISOR_APPROVAL_ID", "JARVIS_DEV_WORKSPACE"
    } & set(env)
    sent = [json.loads(line) for line in process.stdin.sent.splitlines()]
    assert sent[-1]["params"] == {
        "name": "read_project_file", "arguments": {"path": "calc.py"}
    }
    assert development.capability_id not in process.stdin.sent


@pytest.mark.parametrize("override", [
    {"supervisor_approved": True},
    {"supervisor_approval_id": "parent-approval"},
    {"supervisor_task_source": "agent_chat"},
    {"supervisor_task_scope": "code_verification_child"},
])
def test_stdio_rejects_child_authority_injection_before_transport(
    development, monkeypatch, override
):
    monkeypatch.setattr(
        codex_sdk.subprocess, "Popen",
        lambda *a, **k: pytest.fail("denied request must not launch a bridge"),
    )
    kwargs = {
        "supervisor_task_id": development.roles["coding_child"],
        "supervisor_task_scope": "coding_child",
        **override,
    }
    assert codex_sdk._call_local_dev_mcp(
        "read_project_file", {"path": "calc.py"}, **kwargs
    )["isError"] is True


def test_child_prompts_preserve_role_and_tool_disabled_synthesis(development):
    with _bind(development, "coding_child"):
        instructions = codex_sdk._instructions_for_current_task()
        assert instructions == codex_sdk._CODING_CHILD_INSTRUCTIONS
        assert "finalize_candidate" in instructions
        assert "not independent verification" in instructions
        assert codex_sdk._instructions_for_current_task(
            disable_tools=True
        ) == codex_sdk._WEB_CHAT_INSTRUCTIONS
    with _bind(development, "code_verification_child"):
        instructions = codex_sdk._instructions_for_current_task()
        assert instructions == codex_sdk._CODE_VERIFICATION_CHILD_INSTRUCTIONS
        assert "at least one test" in instructions
        assert "immutable source mount" in instructions
    assert "Linux ARM64" not in codex_sdk._INSTRUCTIONS
    assert "jarvis_dev.delegate_project_work" in codex_sdk._INSTRUCTIONS
    assert "before the parent makes any write" in codex_sdk._INSTRUCTIONS

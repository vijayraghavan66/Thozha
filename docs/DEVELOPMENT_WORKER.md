# Isolated Linux development worker

Thozha executes project code only through an explicitly configured SSH worker.
The supervisor owns authorization, selected-file snapshots, capabilities, and
patch import. The worker receives fixed JSON-RPC operations and has no Codex
credentials. A missing or failed worker must not fall back to executing project
code on the supervisor host.

## Compatibility and configuration

The existing three-key configuration remains supported unchanged:

```json
{
  "identity_file": "/absolute/private/key",
  "known_hosts_file": "/absolute/pinned/known_hosts",
  "workspace_root": "/the/current/home/Documents/Jarvis-Lab/agent-evaluation/taskflow"
}
```

That legacy profile retains the pinned `vmadmin@127.0.0.1:2222` ARM64 guest and
its existing workspace and worker executable. It does not silently become a
generic remote connection.

To use a separately provisioned Linux x86_64 or aarch64 worker, the owner creates
a **complete version 1 profile**. Every field below is required; unknown fields
and partial profiles are rejected.

```json
{
  "profile_version": 1,
  "identity_file": "/home/operator/.ssh/thozha-worker",
  "known_hosts_file": "/home/operator/.ssh/thozha-worker-known-hosts",
  "workspace_root": "/home/operator/projects/selected-project",
  "host": "worker.example.invalid",
  "port": 22,
  "ssh_user": "thozha_admin",
  "worker_path": "/usr/local/libexec/jarvis-dev-worker.py",
  "guest_workspace_root": "/workspace/thozha",
  "architecture": "x86_64",
  "worker_user": "codex",
  "expected_marker_sha256": "REPLACE_WITH_THE_ACTUAL_64_CHARACTER_MARKER_SHA256",
  "host_only_sentinel_path": "/root/thozha-host-only-canary"
}
```

`workspace_root` is the supervisor-side source binding; it is never an arbitrary
model-supplied execution directory. The remote task directory is derived only
from the configured guest root and the supervisor task UUID:
`/workspace/thozha/.tasks/<task_id>`. The profile path is supplied to the backend
through `JARVIS_DEV_WORKER_CONFIG`.

The profile and private key must be regular, current-user-owned private files.
Keep their containing directory private as well. The known-hosts file must be
current-user-owned, nonempty, and not writable by other users. Pin the host key
using a separately verified fingerprint. The transport always sets
`StrictHostKeyChecking=yes`, `IdentitiesOnly=yes`, `IdentityAgent=none`, and
`BatchMode=yes`; it does not enroll new host keys automatically.

On Windows hosts, the profile, private key, and pinned-hosts file are read through
the shared native private-file boundary: current-user ownership, a protected
owner-only DACL, bounded reads, and rejection of reparse points and hard links.
`chmod` is not used as an NTFS permission check. POSIX pinned-hosts files may
remain publicly readable, but must be owned by the current user and not writable
by group/other users. Private keys are capped at 64 KiB and pinned-hosts files at
256 KiB. The Windows transport uses the system's `OpenSSH/ssh.exe` beneath the
directory returned by `GetSystemDirectoryW`; it does not search PATH or accept a
model-supplied client executable. Install the Windows OpenSSH client separately
if that fixed executable is unavailable. Paths with spaces remain one quoted
SSH configuration argument. The remote execution environment is still Linux.

Version 1 accepts only Linux `x86_64` or `aarch64`, named non-root SSH and worker
users, a worker executable under `/usr/local/libexec/`, and a guest root below
`/workspace/`. Endpoints, paths, users and hashes are validated configuration,
not model tool arguments.

## Provisioning the dedicated worker

Use a dedicated disposable Linux worker with Python 3, OpenSSH, and systemd
support for the properties below. The SSH administrative account must be allowed
to start/stop the constrained task units, run the root-only workspace preparation
helper, and remove the UUID task directories. Account/key provisioning is an
operator action; Thozha does not provision SSH access or weaken sudo policy.

Install the repository's `remote_dev_worker.py` as the configured root-owned
executable. The guest script uses only Python's standard library when installed
without the rest of OpenJarvis. Configure a non-root `codex` account and create:

- A root-owned `/workspace/thozha` directory, with no group/other write permission
  on it or any ancestor.
- A root-owned `.tasks` directory with mode `0711` beneath that directory.
- A root-owned `preflight-sentinel.txt` containing a unique **synthetic** marker,
  at most 128 UTF-8 bytes. Hash the exact bytes, including any newline, into the
  profile's `expected_marker_sha256`.
- A synthetic root-only canary at the configured `/root/...` path.

The fixed `--prepare-workspace` helper requires UID 0. It verifies root ownership
of the workspace ancestors, uses directory file descriptors and no-follow opens,
and prepares only the UUID-derived directory and its `.tmp` subdirectory. It does
not interpret project content or run tests. The worker itself refuses to run
project RPC as UID 0.

Each task operation is executed through `systemd-run` with the configured
non-root worker identity, a private task home, empty `CODEX_HOME`, no user Python
site packages, and no inherited `PYTHONPATH`. The fixed restrictions include:

- `ProtectSystem=strict`, `ProtectHome=true`, and inaccessible host directories.
- A private read-only tmpfs at `/workspace`, with only this task directory bound
  into it. Sibling task sources are hidden even when task units share a worker UID.
- `PrivateNetwork=true` and `RestrictAddressFamilies=AF_UNIX`.
- `NoNewPrivileges=true`, empty capability sets, and private devices.
- Private IPC, an inaccessible `/proc`, and denied debugging, mount,
  `process_vm_readv`, `process_vm_writev`, and `kcmp` system calls.
- Kernel/control-group/clock protections.
- A task/process count limit, 2 GiB memory limit, CPU quota, and execution deadline.

Model data travels over stdin as JSON-RPC, never as shell command text. Worker
preparation, execution, cancellation, and cleanup use the same validated profile.
Cancellation must confirm the unit stopped before deleting the task directory.

## Durable worker identity and configuration changes

Before the first remote operation, the Supervisor binds the selected task
snapshot to a versioned SHA-256 fingerprint of its worker profile. The
fingerprint covers the normalized SSH endpoint and users, guest workspace and
worker paths, architecture and isolation marker settings, host-side workspace
and credential paths, and the contents of the SSH identity and pinned-host file.
Only the aggregate fingerprint is stored in the snapshot and binding event.
Private key bytes, host-pin contents, and individual credential hashes are not
written into those records or exposed through model tools.

Coding and verification children inherit the parent's binding. Parent and child
clients revalidate it before remote reads, writes, tests, staging, cancellation,
and cleanup, and before accepting a transport result. Read-only verification
setup retains the same guard. A changed endpoint, guest root, credential path,
identity, or host-pin file cannot silently move an existing task to another
worker. Configuration files can be relocated without changing their effective
profile, but moving a referenced key or pin file changes the binding.

Finish or cancel and confirm cleanup for active tasks before rotating their
worker profile. If configuration changes while cleanup is pending, restore the
original owner-controlled profile and credentials to retry against the same
worker. A mismatch remains pending; successful cleanup of an empty directory
on a replacement worker is not accepted as cleanup of the original task. There
is no model-facing override that rebinds an existing task.

The additive workspace schema migration preserves existing source snapshots,
workspace identities, and task records. Migrated snapshots have binding version
zero and no fingerprint: their original worker cannot be inferred safely from
the current configuration. This includes interrupted staging, whose state may
still be `SNAPSHOTTED`. Such tasks remain blocked or pending owner review; use
independent records to inspect and clean the original worker, then create a new
task. Do not edit the database to adopt the current profile or erase uncertainty.
The migration does not add an automatic manual-review resolution route.

A snapshot created by the new implementation can be cancelled locally before
any remote operation when it has no fingerprint and no durable binding or
staging event. Cleanup records `worker_never_started` with
`remote_cleanup_performed=false`; it does not claim that SSH ran or stopped a
guest. Missing bindings with prior remote evidence remain pending. This local
case works even when no worker configuration is currently available.

Version 1 and verification clients require runtime namespace evidence. Internal
coding clients also pass `require_task_isolation=True`, including when using a
legacy profile. The worker refuses startup/test execution unless its task parent
is on a separate read-only mount containing only that task and `/proc` access is
denied. The host also rejects missing evidence. Legacy parent clients retain
their default compatibility behavior; their presence does not establish these
additional gates. These settings follow systemd's documented combination of
[TemporaryFileSystem and bind mounts](https://www.freedesktop.org/software/systemd/man/latest/systemd.exec.html#TemporaryFileSystem=).

## Independent verification profile

Trusted orchestration creates a verifier client with:

```python
from openjarvis.tasks.remote_dev_worker import (
    RemoteMcpWorkerClient,
    RemoteWorkspace,
    source_manifest_sha256,
    worker_profile_fingerprint,
)
from openjarvis.tasks.workspace_bridge import WorkspaceRegistry

registry = WorkspaceRegistry(supervisor)
registry.bind_worker_profile(
    verifier_task_id, owner_actor, worker_profile_fingerprint(config)
)
client = RemoteMcpWorkerClient(
    config,
    task_id=verifier_task_id,
    read_only=True,
    source_digest=source_manifest_sha256(sealed_manifest),
    source_paths=sorted(sealed_manifest),
    require_task_isolation=True,
    profile_guard=lambda fingerprint, cleanup: registry.validate_worker_profile(
        verifier_task_id, owner_actor, fingerprint, for_cleanup=cleanup
    ),
)
workspace = RemoteWorkspace(config.workspace_root, client)
workspace.stage_snapshot(sealed_files, sealed_manifest)
context = workspace.execution_context()
receipt = workspace.run_tests()
```

Here `sealed_manifest` is the supervisor's complete `{relative_path: sha256}`
mapping and `sealed_files` contains its verified bytes. The shared digest is
SHA-256 of that map encoded as JSON with sorted keys and separators `(',', ':')`.
Task IDs, source paths and digests come from persisted supervisor state.
The `supervisor` store and `owner_actor` likewise come from the validated task
context. A verifier snapshot already inherits its parent's fingerprint, so this
binding call validates that identity instead of selecting a different worker.

Snapshot staging is a separate trusted setup path. It validates the full path
set and every byte hash before sending any write, and only stages those sealed
bytes. It is not a model-facing write operation. Setup and verification use the
same task unit name to prevent concurrent operations in one task directory.

Verifier RPC refuses source writes and reads outside its selected manifest.
During verification, the candidate directory is mounted read-only; only its
separate `.tmp` mount is writable. The guest checks the actual filesystem
read-only flags before launching the fixed unittest command. Merely constructing
a `GuestWorkspace(read_only=True)` on a normal host cannot enable test execution.

The receipt is bound to the expected digest, a complete pre-test digest, and a
complete post-test digest. A positive result requires all of:

- Completion of the fixed unittest harness, reported through its separate pipe.
- Process exit status zero.
- No timeout.
- At least one non-skipped test and no failures, errors, or unexpected successes
  in the harness's structured result.
- The expected, pre-test and post-test source digests all matching.
- An unchanged candidate and an actual read-only source mount.
- Confirmed task mount separation and denied process-filesystem access.

A zero-test or all-skipped run, nonzero exit accompanied by an `OK` string,
missing completion receipt, missing digest, source mutation, or missing mount
evidence cannot become verified success. The
supervisor still determines which tests are appropriate and whether the verifier
is independent; a passing test suite alone does not prove all requested behavior.

The fixed harness uses isolated Python startup (`-I -B`) and imports its standard
library dependencies before making the selected source importable. It writes a
bounded `unittest-v1` completion receipt only after discovery and execution
return. Stdout and stderr are diagnostics; they never determine test counts or
success. Printing `Ran 1 test` and `OK` before an exit-zero `os._exit` therefore
cannot manufacture completion. The host also refuses older worker results that
lack this receipt; upgrade the installed guest script before relying on test
verification. The configuration format itself is unchanged.

## Acceptance and current evidence

Configuration parsing and synthetic RPC tests establish neither SSH connectivity
nor guest isolation. Live acceptance must use a fresh disposable task and record
the real architecture, task identity, non-root UID, pinned marker match, denied
host canary, read-only source mount, fixed test result, candidate hashes, and
confirmed cancellation/cleanup. A physical phone, Mac UI, or Windows deployment
is outside this worker acceptance.

Live acceptance must additionally attempt sibling-source access, `/proc` access
and same-UID process-memory access in the disposable guest. Static unit settings
and synthetic receipts are not proof that the operator's systemd/kernel supports
the required protections. This worker is intended for a dedicated development
guest; it is not a separately verified multi-tenant compute service. Test counts
come from the fixed unittest runner's structured completion, independently of
its console output. This stops output/early-exit spoofing, but it is not an
attestation that deliberately hostile Python could not introspect its process,
tamper with test objects, or deliberately target the inherited completion pipe.

In the cloud development environment used for this change, creating the local
namespace sandbox failed with `Operation not permitted`; no configured SSH worker
or model authentication was available for live acceptance. The implementation
therefore remains fail-closed there. Focused regression tests exercise the
transport construction, profile validation and receipt boundaries with fixtures;
they must not be described as a live isolated worker run.

The worker-binding migration has two real-store regression cases: an old staged
snapshot and an old snapshot interrupted before its stage marker. Both preserve
their original source/task data and refuse to adopt the current worker. Separate
cancel/restart cases cover newly created, provably uncontacted snapshots, while
binding/staging-evidence cases retain ambiguous cleanup. Transport doubles test
profile rotation and restoration; these checks do not authenticate to a worker.

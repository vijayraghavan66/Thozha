#!/usr/bin/env python3
"""Conservative CI path selection; unresolvable history runs every lane."""

import json
import os
import re
import subprocess
from pathlib import Path


def select(paths: list[str]) -> dict[str, bool]:
    flags = dict.fromkeys(("backend", "web", "windows", "macos", "android"), False)
    for path in paths:
        if path.startswith(
            (".github/workflows/", "scripts/cloud/", "scripts/platform/")
        ):
            return dict.fromkeys(flags, True)
        backend = path.startswith(
            ("openjarvis/src/", "openjarvis/tests/", "jarvis-link/host/")
        ) or path in {"openjarvis/pyproject.toml", "openjarvis/uv.lock"}
        flags["backend"] |= backend or path.startswith("openjarvis/rust/")
        flags["web"] |= backend or path.startswith(("web/", "contracts/", "openapi/"))
        flags["windows"] |= backend or path.startswith(
            ("openjarvis/deploy/windows/", "openjarvis/rust/")
        )
        flags["macos"] |= backend or path.startswith(
            (
                "native-overlay-prototype/",
                "openjarvis/installer/macos/",
                "openjarvis/src/openjarvis/mac_control_vendor/",
                "distribution/portable-macos-arm64/",
                "openjarvis/rust/",
            )
        )
        flags["android"] |= path.startswith(
            ("android-companion/", "jarvis-link/companion/", "contracts/", "openapi/")
        )
        if path == "docs/evidence/revenue-review-protocol.json":
            flags["android"] = True
            flags["web"] = True
    return flags


def main() -> None:
    event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text())
    name = os.environ.get("GITHUB_EVENT_NAME")
    base = (
        event.get("pull_request", {}).get("base", {}).get("sha")
        if name == "pull_request"
        else event.get("before")
    )
    flags = dict.fromkeys(("backend", "web", "windows", "macos", "android"), True)
    if (
        name != "workflow_dispatch"
        and isinstance(base, str)
        and re.fullmatch(r"[a-f0-9]{40}", base)
        and base != "0" * 40
    ):
        result = subprocess.run(
            ["git", "diff", "--name-only", base, "HEAD"], capture_output=True, text=True
        )
        if result.returncode == 0:
            flags = select(result.stdout.splitlines())
    with Path(os.environ["GITHUB_OUTPUT"]).open("a") as output:
        for key, value in flags.items():
            output.write(f"{key}={str(value).lower()}\n")
    print(json.dumps(flags, sort_keys=True))


if __name__ == "__main__":
    main()

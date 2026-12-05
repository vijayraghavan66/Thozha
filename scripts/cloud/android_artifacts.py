#!/usr/bin/env python3
"""Report packaging prerequisites without fabricating native Android artifacts."""

import json
import os
from pathlib import Path

root = Path(__file__).resolve().parents[2]
required = [
    "android-companion/app/src/main/jniLibs/arm64-v8a/libtdjni.so",
    "android-companion/app/libs/sherpa-onnx-2.0.1.aar",
    "android-companion/app/src/main/tdlib-java/org/drinkless/tdlib/Client.java",
    "android-companion/app/src/main/tdlib-java/org/drinkless/tdlib/TdApi.java",
]
missing = [
    path
    for path in required
    if not (root / path).is_file() or (root / path).stat().st_size == 0
]
print(
    json.dumps(
        {
            "scope": "packaging_prerequisite_inventory",
            "required_artifacts_present": not missing,
            "apk_built": False,
            "device_tests_run": False,
            "missing": missing,
        },
        indent=2,
    )
)
if missing:
    print(
        "::warning::Android APK packaging remains blocked by missing local "
        "native artifacts. JVM contract checks do not validate an APK."
    )

# This presence inventory is separate from the JNI provenance verification and
# genuine Gradle tasks. A successful inventory step is not a packaging success;
# its output remains false until the actual files exist. No credentials,
# substitute JNI library, or generated stub is provisioned by this script.
if output := os.environ.get("GITHUB_OUTPUT"):
    with open(output, "a", encoding="utf-8") as stream:
        stream.write(f"packaging_ready={str(not missing).lower()}\n")
if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
    with open(summary, "a", encoding="utf-8") as stream:
        stream.write("## Android packaging prerequisites\n\n")
        if missing:
            stream.write(
                "**Blocked: no APK, app unit-test task, or lint task was built.**\n\n"
            )
            stream.write(
                "The separate JVM contract lane still runs. Missing local inputs:\n\n"
            )
            for path in missing:
                stream.write(f"- `{path}`\n")
        else:
            stream.write(
                "Required inputs are present. Genuine debug APK, app JVM, and lint "
                "tasks are eligible; consult their step results.\n"
            )

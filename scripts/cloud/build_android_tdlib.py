#!/usr/bin/env python3
"""Build or validate the pinned ARM64 TDLib JNI dependency; never make a stub.

Requires Python 3.12+, Linux, the documented Android SDK/NDK, JDK, gperf, PHP,
Perl, make, GPG and a host C++ compiler. The ordinary Android preBuild guard
remains enabled. No credentials or model/provider services are used.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import signal
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TD_COMMIT = "03220f6b3043c6fd7785fbf0901d63f19ad19974"
SSL_COMMIT = "938b2b47eb2a7c2d12fd0f23aa14b560249883ca"
SSL_VERSION = "3.5.10"
SIGNING_KEY = "B146647E45A7B33947AB226B2A2C87D161692D40"
NDK_VERSION = "23.2.8568313"
CMAKE_VERSION = "3.22.1"
SOURCE_PINS = {
    "tdlib": {
        "commit": TD_COMMIT,
        "url": f"https://codeload.github.com/tdlib/td/tar.gz/{TD_COMMIT}",
        "sha256": "006ab80d7111a676928378d709c8e67f17b41729b28d5a7c10d13441c6703bc2",
    },
    "openssl": {
        "commit": SSL_COMMIT,
        "version": SSL_VERSION,
        "url": "https://github.com/openssl/openssl/releases/download/"
        "openssl-3.5.10/openssl-3.5.10.tar.gz",
        "sha256": "809c73022dfbda5dc7c6c6908cb838d59cbbace61c02f4e6b5cbf0b3c456ca03",
    },
}
BINDING_HASHES = {
    "Client.java": "ea37f5c3f2cb894ad14381a22e1c6ca22affbaa25346669ff117e0b489e6eabe",
    "TdApi.java": "b0992f9a0cd83ae6895314024b637963c0f455c1f98db867772b08573f0e5708",
}
TARGET = {
    "abi": "arm64-v8a",
    "api": 26,
    "stl": "c++_static",
    "interface": "Java",
    "ndk": NDK_VERSION,
    "cmake": CMAKE_VERSION,
    "openssl_api": 21,
    "openssl_shared": False,
}
NATIVE_METHODS = (
    "createNativeClient",
    "nativeClientSend",
    "nativeClientReceive",
    "nativeClientExecute",
    "nativeClientSetLogMessageHandler",
)


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def download(url: str, path: Path, expected: str, limit: int) -> Path:
    """Reuse only checksum-matching official archives; never execute a partial file."""
    if path.exists():
        if path.is_symlink() or path.stat().st_size > limit or sha256(path) != expected:
            raise RuntimeError(
                f"Invalid cached source: {path.name}; remove it before retry"
            )
        return path
    descriptor, name = tempfile.mkstemp(prefix=path.name + ".partial-", dir=path.parent)
    temporary = Path(name)
    try:
        deadline = time.monotonic() + 300
        with (
            os.fdopen(descriptor, "wb") as target,
            urllib.request.urlopen(url, timeout=45) as response,
        ):
            if not response.url.startswith("https://"):
                raise RuntimeError("Source download redirected away from HTTPS")
            size = 0
            while chunk := response.read(1024 * 1024):
                size += len(chunk)
                if size > limit or time.monotonic() > deadline:
                    raise RuntimeError("Source download exceeded its byte/time limit")
                target.write(chunk)
        if sha256(temporary) != expected:
            raise RuntimeError(f"Official source checksum mismatch: {path.name}")
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)
    return path


def extract_source(archive: Path, destination: Path, top: str) -> Path:
    """Extract into a new tree so cached or previous OpenSSL objects cannot mix."""
    with tarfile.open(archive) as source:
        for member in source.getmembers():
            parts = Path(member.name).parts
            if (
                not parts
                or parts[0] != top
                or ".." in parts
                or member.name.startswith("/")
            ):
                raise RuntimeError("Unexpected source archive path")
        source.extractall(destination, filter="data")
    return destination / top


def verify_bindings(directory: Path) -> dict[str, str]:
    actual = {name: sha256(directory / name) for name in BINDING_HASHES}
    if actual != BINDING_HASHES:
        raise RuntimeError("TDLib Java bindings differ from the reviewed pinned source")
    return actual


def manifest_path(output: Path) -> Path:
    return output.with_name(output.name + ".build.json")


def inspect_binary(output: Path, readelf: Path) -> dict:
    if output.is_symlink() or not output.is_file():
        raise RuntimeError("JNI output must be a regular file")
    size = output.stat().st_size
    if not 1_000_000 <= size <= 150_000_000:
        raise RuntimeError("JNI output size is outside the expected bound")
    data = output.read_bytes()
    if len(data) != size:
        raise RuntimeError("JNI output changed while reading")
    if (
        data[:6] != b"\x7fELF\x02\x01"
        or int.from_bytes(data[16:18], "little") != 3
        or int.from_bytes(data[18:20], "little") != 183
    ):
        raise RuntimeError("JNI output is not an AArch64 ELF64 shared library")
    symbols = subprocess.run(
        [str(readelf), "--dyn-syms", "--wide", str(output)],
        check=True,
        capture_output=True,
        text=True,
        timeout=30,
    ).stdout
    if not any(
        " JNI_OnLoad" in line and " UND " not in line for line in symbols.splitlines()
    ):
        raise RuntimeError("JNI_OnLoad is not exported by the native library")
    if not all(method.encode() + b"\x00" in data for method in NATIVE_METHODS):
        raise RuntimeError("A pinned Client native registration entry is missing")
    return {
        "sha256": hashlib.sha256(data).hexdigest(),
        "bytes": len(data),
        "machine": "AArch64",
        "exported_entry": "JNI_OnLoad",
        "registered_methods": list(NATIVE_METHODS),
    }


def verify_existing(output: Path, readelf: Path, bindings: Path) -> dict:
    verify_bindings(bindings)
    metadata_path = manifest_path(output)
    if (
        metadata_path.is_symlink()
        or not metadata_path.is_file()
        or metadata_path.stat().st_size > 32_768
    ):
        raise RuntimeError("Native cache is missing its bounded build provenance")
    metadata = json.loads(metadata_path.read_text())
    if (
        metadata.get("schema") != 1
        or metadata.get("sources") != SOURCE_PINS
        or metadata.get("target") != TARGET
        or metadata.get("bindings") != BINDING_HASHES
        or metadata.get("openssl_signature_primary") != SIGNING_KEY
        or metadata.get("native_build_completed") is not True
        or metadata.get("recipe_sha256") != sha256(Path(__file__))
    ):
        raise RuntimeError("Native cache provenance differs from the pinned recipe")
    if metadata.get("binary") != inspect_binary(output, readelf):
        raise RuntimeError("Native cache bytes differ from the completed build")
    return metadata


def build(sdk: Path, work: Path, output: Path, jobs: int) -> dict:
    started = time.monotonic()
    deadline = started + 2700
    bindings = ROOT / "android-companion/app/src/main/tdlib-java/org/drinkless/tdlib"
    verify_bindings(bindings)
    ndk = sdk / "ndk" / NDK_VERSION
    cmake = sdk / "cmake" / CMAKE_VERSION / "bin"
    llvm = ndk / "toolchains/llvm/prebuilt/linux-x86_64/bin"
    readelf = llvm / "llvm-readelf"
    if output.exists() or manifest_path(output).exists():
        return verify_existing(output, readelf, bindings)
    if sys.platform != "linux" or sys.version_info < (3, 12):
        raise RuntimeError("The native build recipe requires Linux and Python 3.12+")
    for tool in (
        "gperf",
        "php",
        "perl",
        "make",
        "gpg",
        "g++",
        "java",
        "jar",
        "javadoc",
    ):
        if not shutil.which(tool):
            raise RuntimeError(f"Required real host tool is missing: {tool}")
    for required in (
        readelf,
        cmake / "cmake",
        sdk / "platforms/android-34/android.jar",
    ):
        if not required.is_file():
            raise RuntimeError(
                f"Required official SDK component is missing: {required}"
            )
    if shutil.disk_usage(work).free < 7 * 1024**3:
        raise RuntimeError("At least 7 GiB free is required before native compilation")
    downloads = work / "downloads"
    downloads.mkdir(exist_ok=True)
    td_archive = download(
        SOURCE_PINS["tdlib"]["url"],
        downloads / "tdlib.tar.gz",
        SOURCE_PINS["tdlib"]["sha256"],
        10_000_000,
    )
    ssl_archive = download(
        SOURCE_PINS["openssl"]["url"],
        downloads / "openssl.tar.gz",
        SOURCE_PINS["openssl"]["sha256"],
        65_000_000,
    )
    signature = download(
        SOURCE_PINS["openssl"]["url"] + ".asc",
        downloads / "openssl.asc",
        "4e5d2a47208b18db1859b1c612bdb09b57a53c2941b643ace215081a0582798d",
        16_384,
    )
    keys = download(
        "https://openssl-library.org/source/pubkeys.asc",
        downloads / "openssl-keys.asc",
        "56e106cd1c44bdb117aec24795f6dfbecaa9bfa0a2901b85331f0059aad16d53",
        100_000,
    )
    staging = Path(tempfile.mkdtemp(prefix="native-", dir=work))
    env = dict(os.environ)
    env["PATH"] = str(cmake) + ":" + str(llvm) + ":" + env.get("PATH", "")
    env.update(
        {
            "ANDROID_NDK_ROOT": str(ndk),
            "ANDROID_NDK_HOME": str(ndk),
            "CMAKE_BUILD_PARALLEL_LEVEL": str(jobs),
        }
    )
    for scheme in ("http", "https"):
        if scheme.upper() + "_PROXY" in env:
            env[scheme + "_proxy"] = env[scheme.upper() + "_PROXY"]
    with (work / "native-build.log").open("w", buffering=1) as log:

        def run(args, cwd=staging, extra=None, capture=False):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise RuntimeError("Native build exceeded its overall 45-minute budget")
            log.write("\nSTEP " + json.dumps([str(arg) for arg in args]) + "\n")
            child_env = dict(env)
            child_env.update(extra or {})
            proc = subprocess.Popen(
                args,
                cwd=cwd,
                env=child_env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE if capture else log,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
            try:
                data, _ = proc.communicate(timeout=min(1200, remaining))
            except (subprocess.TimeoutExpired, KeyboardInterrupt):
                os.killpg(proc.pid, signal.SIGTERM)
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    os.killpg(proc.pid, signal.SIGKILL)
                    proc.wait()
                raise RuntimeError("Native build interrupted or timed out") from None
            if capture:
                log.write((data or b"").decode("utf-8", errors="replace"))
            if proc.returncode:
                raise RuntimeError(
                    f"Native build command failed ({proc.returncode}); see {log.name}"
                )
            return (data or b"").decode("utf-8", errors="replace")

        key_home = staging / "gpg"
        key_home.mkdir(mode=0o700)
        gpg = [
            "gpg",
            "--batch",
            "--no-options",
            "--no-autostart",
            "--no-auto-key-retrieve",
            "--homedir",
            str(key_home),
        ]
        run([*gpg, "--import", str(keys)])
        status = run(
            [*gpg, "--status-fd", "1", "--verify", str(signature), str(ssl_archive)],
            capture=True,
        )
        if not any(
            line.startswith("[GNUPG:] VALIDSIG ") and line.split()[-1] == SIGNING_KEY
            for line in status.splitlines()
        ):
            raise RuntimeError(
                "OpenSSL signature is not bound to the pinned official primary key"
            )
        td = extract_source(td_archive, staging, "td-" + TD_COMMIT)
        ssl = extract_source(ssl_archive, staging, "openssl-" + SSL_VERSION)
        ssl_out = staging / "openssl-output/arm64-v8a"
        android = td / "example/android"
        run(
            [
                "perl",
                "./Configure",
                "android-arm64",
                "no-shared",
                "-U__ANDROID_API__",
                "-D__ANDROID_API__=21",
            ],
            cwd=ssl,
            extra={"LDFLAGS": "-Wl,-z,max-page-size=16384"},
        )
        makefile = ssl / "Makefile"
        makefile.write_text(
            makefile.read_text().replace(
                "-O3", "-O3 -ffunction-sections -fdata-sections"
            )
        )
        run(["make", "depend", "-s"], cwd=ssl)
        run(["make", f"-j{jobs}", "-s", "build_libs"], cwd=ssl)
        (ssl_out / "lib").mkdir(parents=True)
        for name in ("libcrypto.a", "libssl.a"):
            shutil.copy2(ssl / name, ssl_out / "lib" / name)
        shutil.copytree(ssl / "include", ssl_out / "include")
        native = android / "build-native-Java"
        run(
            [
                "cmake",
                "-S",
                str(android),
                "-B",
                str(native),
                "-DTD_GENERATE_SOURCE_FILES=ON",
                "-DTD_GIT_COMMIT_HASH=" + TD_COMMIT,
                "-DCMAKE_CXX_COMPILER=" + str(shutil.which("g++")),
            ]
        )
        run(["cmake", "--build", str(native)])
        target = android / "build-26-arm64-v8a-Java"
        run(
            [
                "cmake",
                "-S",
                str(android),
                "-B",
                str(target),
                "-GNinja",
                "-DCMAKE_TOOLCHAIN_FILE="
                + str(ndk / "build/cmake/android.toolchain.cmake"),
                "-DOPENSSL_ROOT_DIR=" + str(ssl_out),
                "-DCMAKE_BUILD_TYPE=RelWithDebInfo",
                "-DANDROID_ABI=arm64-v8a",
                "-DANDROID_STL=c++_static",
                "-DANDROID_PLATFORM=android-26",
                "-DTD_ENABLE_PCH:BOOL=ON",
                "-DTD_GIT_COMMIT_HASH=" + TD_COMMIT,
            ]
        )
        run(
            [
                "bash",
                "./build-tdlib.sh",
                str(sdk),
                NDK_VERSION,
                str(ssl_out.parent),
                "c++_static",
                "Java",
                "26",
                "arm64-v8a",
            ],
            cwd=android,
        )
        verify_bindings(android / "tdlib/java/org/drinkless/tdlib")
        binary = android / "tdlib/libs/arm64-v8a/libtdjni.so"
        inspected = inspect_binary(binary, readelf)
        metadata = {
            "schema": 1,
            "sources": SOURCE_PINS,
            "target": TARGET,
            "bindings": BINDING_HASHES,
            "openssl_signature_primary": SIGNING_KEY,
            "native_build_completed": True,
            "device_tested": False,
            "recipe_sha256": sha256(Path(__file__)),
            "build_origin": {
                "driver": "repository_recipe",
                "driver_sha256": sha256(Path(__file__)),
                "repository_recipe_fresh_build_executed": True,
            },
            "binary": inspected,
            "jobs": jobs,
            "elapsed_seconds": round(time.monotonic() - started, 2),
        }
        output.parent.mkdir(parents=True, exist_ok=True)
        temporary = output.with_name(output.name + ".partial")
        shutil.copyfile(binary, temporary)
        if sha256(temporary) != inspected["sha256"]:
            raise RuntimeError("JNI output changed while staging")
        temporary.replace(output)
        manifest_path(output).write_text(json.dumps(metadata, indent=2) + "\n")
        return verify_existing(output, readelf, bindings)


def main() -> int:
    def interrupt(_number, _frame):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, interrupt)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sdk-root", type=Path, required=True)
    parser.add_argument("--work-dir", type=Path, required=True)
    parser.add_argument(
        "--output",
        type=Path,
        default=ROOT / "android-companion/app/src/main/jniLibs/arm64-v8a/libtdjni.so",
    )
    parser.add_argument("--jobs", type=int, choices=range(1, 5), default=2)
    parser.add_argument("--verify-existing", action="store_true")
    args = parser.parse_args()
    args.work_dir.mkdir(parents=True, exist_ok=True)
    sdk, work, output = (
        args.sdk_root.resolve(),
        args.work_dir.resolve(),
        args.output.absolute(),
    )
    if args.verify_existing:
        result = verify_existing(
            output,
            sdk
            / "ndk"
            / NDK_VERSION
            / "toolchains/llvm/prebuilt/linux-x86_64/bin/llvm-readelf",
            ROOT / "android-companion/app/src/main/tdlib-java/org/drinkless/tdlib",
        )
    else:
        result = build(sdk, work, output, args.jobs)
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

# Build the Android TDLib JNI dependency from pinned source

The app packages the Java TDLib interface for `arm64-v8a`, with a minimum Android
API level of 26. Its checked-in `TdApi.java` records TDLib commit
`03220f6b3043c6fd7785fbf0901d63f19ad19974`. Build the JNI library from that exact
revision. A library from another TDLib release can exist at the expected path
and still have an incompatible Java interface.

The ordinary Android `preBuild` dependency check remains enabled. The generated
`app/src/main/jniLibs/arm64-v8a/libtdjni.so` and its adjacent `.so.build.json`
provenance are ignored by Git. Native binaries, build trees, SDK caches, and
credentials do not belong in the source commit.

## Source and toolchain pins

The recipe follows the pinned upstream
[Android build instructions](https://github.com/tdlib/td/blob/03220f6b3043c6fd7785fbf0901d63f19ad19974/example/android/README.md),
[SDK setup](https://github.com/tdlib/td/blob/03220f6b3043c6fd7785fbf0901d63f19ad19974/example/android/fetch-sdk.sh),
[OpenSSL configuration](https://github.com/tdlib/td/blob/03220f6b3043c6fd7785fbf0901d63f19ad19974/example/android/build-openssl.sh),
and [TDLib build script](https://github.com/tdlib/td/blob/03220f6b3043c6fd7785fbf0901d63f19ad19974/example/android/build-tdlib.sh).

The upstream script's default OpenSSL 1.1.1 release is outside public support.
This recipe explicitly builds **OpenSSL 3.5.10 LTS**, the supported release
listed on the [official downloads page](https://openssl-library.org/source/)
on 5 December 2026. That page lists its release date as 1 December 2026 and the
3.5 branch support end as 8 April 2030. The upstream TDLib instructions permit
selecting a different OpenSSL version. An initial 1.1.1 diagnostic build was
stopped before JNI completion; its output is not an app dependency.

| Input | Pinned value |
| --- | --- |
| TDLib source | `03220f6b3043c6fd7785fbf0901d63f19ad19974` |
| OpenSSL release | `openssl-3.5.10` |
| OpenSSL commit | `938b2b47eb2a7c2d12fd0f23aa14b560249883ca` |
| OpenSSL annotated tag object | `777d7e2866af4d21e9b1080c696ba5422b953d4f` |
| Android NDK | `23.2.8568313` |
| CMake | `3.22.1` |
| Upstream Java documentation platform | `platforms;android-34` |
| Upstream build tools | `build-tools;34.0.0` |
| App platform | `platforms;android-37.0` |
| App Build Tools selected by AGP 9.1.1 | `build-tools;36.0.0` |
| Additional provisioned Build Tools | `37.0.0` (not selected by the normal app build) |
| Native target | `arm64-v8a`, API 26, `c++_static`, Java interface |
| Cloud host tools | Linux x86_64, Adoptium JDK `17.0.21.1+2`, gperf `3.2.1`, PHP `8.4.27` |

The SDK manager lists API 37 as `platforms;android-37.0` and installs it at
`platforms/android-37.0`. Do not rename platform directories or edit SDK metadata
to satisfy a build check.

| Official input | SHA-256 |
| --- | --- |
| [TDLib commit archive](https://codeload.github.com/tdlib/td/tar.gz/03220f6b3043c6fd7785fbf0901d63f19ad19974) | `006ab80d7111a676928378d709c8e67f17b41729b28d5a7c10d13441c6703bc2` |
| [OpenSSL 3.5.10 release archive](https://github.com/openssl/openssl/releases/download/openssl-3.5.10/openssl-3.5.10.tar.gz) | `809c73022dfbda5dc7c6c6908cb838d59cbbace61c02f4e6b5cbf0b3c456ca03` |
| [OpenSSL detached signature](https://github.com/openssl/openssl/releases/download/openssl-3.5.10/openssl-3.5.10.tar.gz.asc) | `4e5d2a47208b18db1859b1c612bdb09b57a53c2941b643ace215081a0582798d` |
| [OpenSSL public signing certificates](https://openssl-library.org/source/pubkeys.asc) | `56e106cd1c44bdb117aec24795f6dfbecaa9bfa0a2901b85331f0059aad16d53` |
| [Official SDK command-line tools 19.0](https://dl.google.com/android/repository/commandlinetools-linux-13114758_latest.zip) | `7ec965280a073311c339e571cd5de778b9975026cfcbe79f2b1cdcb1e15317ee` |
| [AndroidX annotation 1.4.0](https://maven.google.com/androidx/annotation/annotation/1.4.0/annotation-1.4.0.jar) | `96fefbad518e9f84ec34eff605adfaa07e4547ef9046b98f8100b8ce655f9eba` |

OpenSSL's detached release signature is verified against primary fingerprint
`B146647E45A7B33947AB226B2A2C87D161692D40`, as published on the official downloads
page. GPG runs with a separate keyring, no automatic agent startup, and no key
retrieval. A checksum or signature failure stops the build. A changed public
certificate bundle requires a reviewed pin update; the script does not silently
accept a new signing authority.

## Run the repository recipe

Use Linux and Python 3.12 or newer. Provide a real JDK and the host tools listed
by upstream `check-environment.sh`: a C++ compiler, gperf, PHP, Perl with its
required modules, make, tar, unzip, and curl or wget. GPG verifies the OpenSSL
release. The official SDK must already contain the pinned NDK, CMake, and API 34
platform. The subsequent app build uses API 37; the pinned AGP 9.1.1 selects
Build Tools 36.0.0. Gradle installed that official package during the observed
app build. The separately provisioned Build Tools 37.0.0 was not its selection.
SDK license acceptance is part of ordinary SDK setup.

From the repository root:

```bash
python3 scripts/cloud/build_android_tdlib.py \
  --sdk-root /absolute/path/to/android-sdk \
  --work-dir /absolute/disposable/build/tdlib \
  --jobs 2

python3 scripts/cloud/build_android_tdlib.py \
  --sdk-root /absolute/path/to/android-sdk \
  --work-dir /absolute/disposable/build/tdlib \
  --verify-existing

python3 scripts/cloud/android_artifacts.py
```

The builder downloads only the fixed official source inputs and verifies their
hashes before extraction. Each build uses a fresh source and CMake tree. Since
a source archive has no `.git` directory, the host and Android CMake caches are
seeded with the official `TD_GIT_COMMIT_HASH` option containing the actual pinned
TDLib revision. Old OpenSSL output cannot enter the new build directory.

OpenSSL uses the upstream ARM64 settings: `no-shared`, minimum API 21,
`-Wl,-z,max-page-size=16384`, and function/data sections. The recipe builds the
required static libraries with `make -j2 build_libs`. TDLib uses the unchanged
upstream script for the Java interface at API 26. The job limit defaults to two,
accepts one through four, and is recorded in provenance. Each subprocess has a
20-minute limit within an overall 45-minute command budget. Source downloads
also have byte and time limits; partial files are removed on failure.

The output is staged only after these checks succeed:

- Generated `Client.java` and `TdApi.java` must match the reviewed tracked bytes
  exactly. No differences in class, function, constructor, field, or native
  method signatures are accepted.
- The result must be an AArch64 ELF64 shared library within the bounded size
  range. `llvm-readelf` must show a defined exported `JNI_OnLoad` entry; the
  pinned client native registration names must be present.
- The staged file's SHA-256 must match the inspected build output.

The generated Java hashes are:

| Binding | SHA-256 |
| --- | --- |
| `Client.java` | `ea37f5c3f2cb894ad14381a22e1c6ca22affbaa25346669ff117e0b489e6eabe` |
| `TdApi.java` | `b0992f9a0cd83ae6895314024b637963c0f455c1f98db867772b08573f0e5708` |

## Cache and failure behavior

The adjacent `.so.build.json` records source hashes, OpenSSL signing authority,
NDK/CMake/ABI/API/STL configuration, Java hashes, recipe hash, completed-build
status, and the inspected binary's hash and size. `--verify-existing` checks
those bindings again against the current recipe, tracked Java files, and actual
ELF bytes. Missing, partial, changed, or stale cache entries fail clearly; an
unbound existing binary is never adopted automatically.

Android CI uses a cache key including the recipe and both Java files, validates
cache hits, builds on a miss, and validates again before the ordinary packaging
guard and Gradle tasks. Only the verified library and its provenance are cached;
there is no fallback cache prefix. Cache checks detect stale or changed build
inputs and artifacts. They are not a signed build attestation or device test.

For offline validator regression checks:

```bash
python3 -m unittest discover \
  -s scripts/cloud/tests -p test_build_android_tdlib.py -v
```

These tests use temporary text fixtures and mocked transport/ELF inspection to
exercise source/cache policy. They never create an app JNI substitute or claim
native execution.

## Acceptance still required

A successful native build, exact Java comparison, and ELF inspection establish
that the missing dependency was built from the recorded source with the
expected interface and architecture. They do not execute the ARM64 library on
a device.

Run the real Android Gradle assemble, app JVM tests, and lint after provisioning.
Device startup, TDLib initialization, pairing, notification permission and
delivery, cancellation, and phone lifecycle behavior still require real device
acceptance. The recipe does not add Firebase credentials, enable push, change
owner approval settings, or deploy a production app.

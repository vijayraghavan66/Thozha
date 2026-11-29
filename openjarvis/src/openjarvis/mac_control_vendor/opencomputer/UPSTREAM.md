# Vendored OpenComputer runtime

- Upstream: https://github.com/00cyre/opencomputer
- Pinned commit: `1008f179b54fd6d7ba13937d91f401624ebf9079`
- License: MIT; see `LICENSE`.
- Scope: upstream `bin/opencomputer.mjs`, `src/*.mjs`, native helper sources other than `ApprovalPolicy.swift`, and `scripts/build.sh`, plus the Thozha adapter and selector/window guards. `native/main.swift`, `ActivityOverlay.swift`, `ActivityViews.swift`, and `src/protocol.mjs` are patched to remove OpenComputer's approval flow. Upstream docs, tests, other UI assets, benchmark code, and packaging are not included.
- The upstream approval policy and approval-card UI were removed. Thozha Supervisor is the only approval authority. Runtime configuration sets an exact app allowlist, disables the activity overlay and helper action logs, and keeps the bridge local-only.
- Preserve this notice and the upstream MIT notice in any distributed source or binary package.

# Thozha 3.0 provenance and license ledger

This ledger tracks code and behavior adopted into the personal, non-commercial
Thozha 3.0 branch. A listed repository is a reviewed source, not automatically
an adopted dependency. Record every actual reuse before copying or vendoring it.

## Project boundary

- Purpose: personal assistant for the user's own devices.
- Commercial use: excluded for Mark-derived material under its current
  upstream license. Keep this branch out of Thozha Revenue Mode.
- Existing Thozha checkout: `/Users/vijay-25589/Documents/Jarvis-Lab/Thozha`.
  Do not edit it from this branch.
- Development branch: `thozha-3.0`, created as a separate local worktree at
  `/Users/vijay-25589/Projects/Thozha-3.0`, then pushed to the user's
  `vijayraghavan66/Thozha` repository as its own branch. It is not merged into
  `main` or Revenue Mode.

## Reviewed sources

| Component | Source and baseline | License / status | Adopted code |
|---|---|---|---|
| Mark LVIII | `https://github.com/FatihMakes/Mark-LVIII`, upstream `main` at `87ae1c6c50acbbee19020fe646b0f04512a70635` on 2026-12-06 | CC BY-NC 4.0; copyright FatihMakes, 2026. Preserve its LICENSE and attribution. No commercial use. | Mark is the application base. The branch carries local Mac, Codex CLI, YouTube, research-report and UI fixes from the user's verified Mark working tree; these remain distinct from upstream changes in the change record. |
| Thozha monorepo | `https://github.com/vijayraghavan66/Thozha`; existing checkout `/Users/vijay-25589/Documents/Jarvis-Lab/Thozha`, `main` at `12282858c9fb5930dffccff855cec16dad1e49e6` | Root repository has no top-level LICENSE. `openjarvis/` declares Apache-2.0; Android and Jarvis Link ownership/licensing still needs verification before redistribution. | No source copied yet. Candidate supervisor, worker, native desktop and Android code are under review. |
| Thozha Windows checkpoint | `codex/windows-revenue-integration` at `317afdefaf084b3828cd62c9073754b43d0ff458` on the remote | Commit exists remotely; not present in the inspected checkout. Must fetch and inspect exact source and licenses before reuse. | None yet. |
| Atticus macOS | `https://github.com/SaarthurR/atticus-mac` | MIT; preserve notices for any adopted code and inspect nested dependencies. Useful platform patterns only; no ghost-cursor implementation found. | None yet. |
| Atticus Windows | `https://github.com/FindlayHi/atticus-windows` | Fork of Atticus macOS; README identifies MIT. Audit source and notices before reuse. | None yet. |

## Dependency and asset rule

Before adding or vendoring a component, record its source URL, exact commit or
version, license, notices to retain, modifications, runtime role, and whether
it is used only by this personal branch. Review transitive dependencies and
model assets separately. Do not copy credentials, signing material, or private
CLI authentication files.

## Change record

| Date | Change | Provenance |
|---|---|---|
| 2026-12-06 | Created `thozha-3.0` from verified Mark upstream commit; carried forward the user's local working fixes and introduced a calmer optional appearance while preserving the original HUD toggle. | Mark LVIII upstream plus local changes in the user's Mark checkout. |
| 2026-12-06 | Pushed the isolated baseline checkpoint `edf0d94` to `vijayraghavan66/Thozha:thozha-3.0`; no pull request or merge was created. | User-authorized HTTPS Git push. |

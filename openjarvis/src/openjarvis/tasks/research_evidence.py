"""Bounded public-source provenance shared by synthesis and owner projections."""

from __future__ import annotations

import re
from typing import Any


def repository_source_evidence(
    payload: Any, *, projects: set[str] | None = None
) -> dict[str, Any] | None:
    """Validate a tool receipt without copying source contents into activity.

    Legacy README hashes remain useful but do not establish a pinned revision.
    A selected-file receipt requires all three of path, commit, and content hash.
    The caller supplies its persisted owner allowlist when using this as evidence.
    """
    if not isinstance(payload, dict):
        return None
    url = payload.get("url")
    if (
        not isinstance(url, str)
        or not re.fullmatch(
            r"https://github\.com/[A-Za-z0-9][A-Za-z0-9-]{0,38}/"
            r"[A-Za-z0-9_.-]{1,100}",
            url,
        )
        or projects is not None
        and url not in projects
    ):
        return None
    source = {"url": url}
    readme_digest = payload.get("readme_sha256")
    if isinstance(readme_digest, str) and re.fullmatch(r"[0-9a-f]{64}", readme_digest):
        source["readme_sha256"] = readme_digest

    from openjarvis.tools.repository_research import validate_repository_path

    try:
        path = validate_repository_path(payload.get("source_path"))
    except ValueError:
        path = None
    commit = payload.get("commit")
    digest = payload.get("source_sha256")
    pinned = (
        path is not None
        and isinstance(commit, str)
        and re.fullmatch(r"[0-9a-f]{40}", commit)
        and isinstance(digest, str)
        and re.fullmatch(r"[0-9a-f]{64}", digest)
    )
    kind = payload.get("source_kind")
    if kind == "file" and not pinned:
        return None
    pinned_flag = payload.get("source_pinned")
    if pinned_flag is True and not pinned or pinned_flag is False and pinned:
        return None
    if pinned:
        source.update(source_path=path, commit=commit, source_sha256=digest)
    if len(source) == 1:
        return None
    if kind in {"file", "readme"}:
        source["source_kind"] = kind
    if isinstance(pinned_flag, bool):
        source["source_pinned"] = pinned_flag
    representation = payload.get("source_representation")
    if (
        representation == "git_blob_utf8" and pinned
        or representation == "rendered_html_text" and not pinned
    ):
        source["source_representation"] = representation
    return source

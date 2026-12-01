from __future__ import annotations

import json
import stat

import pytest

from openjarvis import mac_desktop_mcp, safari_mcp

PAGE_INTERACTIONS_SCHEMA = {
    "inputSchema": {
        "properties": {
            "fullText": {"type": "boolean"},
            "interactions": {
                "items": {
                    "properties": {
                        "node": {"type": "string"},
                        "pressReturn": {"type": "boolean"},
                        "purpose": {"type": "string"},
                        "replaceAll": {"type": "boolean"},
                        "type": {"enum": ["click", "type", "keyPress"]},
                        "value": {"type": "string"},
                    },
                    "required": ["purpose", "type"],
                },
                "type": "array",
            },
        }
    }
}


class FakeSafariMCPClient:
    def __init__(self, *, response_timeout=20):
        self.calls = []
        self.closed = False
        self.page_info_calls = 0
        self.tool_descriptors = {"page_interactions": PAGE_INTERACTIONS_SCHEMA}

    def call(self, name, arguments):
        self.calls.append((name, arguments))
        if name == "navigate_to_url":
            assert arguments == {"url": safari_mcp.YOUTUBE_HOME}
            return {"content": [{"type": "text", "text": "opened"}]}
        if name == "page_info":
            self.page_info_calls += 1
            if self.page_info_calls == 1:
                data = {"url": "https://www.youtube.com/", "title": "YouTube"}
            else:
                data = {
                    "url": "https://www.youtube.com/results?search_query=Avengers+Doomsday+trailer",
                    "title": "Avengers Doomsday trailer - YouTube",
                }
            return {"content": [{"type": "text", "text": json.dumps(data)}]}
        if name == "get_page_content":
            path = arguments["savePath"]
            if "home-controls" in path:
                data = {
                    "nodes": [
                        {
                            "uid": "5",
                            "tag": "input",
                            "role": "combobox",
                            "attributes": {
                                "name": "search_query",
                                "type": "text",
                                "aria-label": "Search",
                            },
                        }
                    ]
                }
            else:
                data = {
                    "nodes": [
                        {
                            "uid": "20",
                            "tag": "a",
                            "text": "Avengers Doomsday Trailer Official",
                            "attributes": {
                                "href": "https://www.youtube.com/watch?v=abc123"
                            },
                        },
                        {
                            "uid": "21",
                            "tag": "a",
                            "text": "Avengers Doomsday Trailer Fan Edit",
                            "attributes": {
                                "href": "https://www.youtube.com/watch?v=def456"
                            },
                        },
                    ]
                }
            with open(path, "w", encoding="utf-8") as handle:
                json.dump(data, handle)
            return {"content": [{"type": "text", "text": "written"}]}
        if name == "page_interactions":
            interaction = arguments["interactions"][0]
            assert interaction["node"] == "5"
            assert interaction["value"] == "Avengers Doomsday trailer"
            assert interaction["pressReturn"] is True
            assert interaction["replaceAll"] is True
            return {"content": [{"type": "text", "text": "submitted"}]}
        if name == "wait_for_navigation":
            assert arguments == {"timeout_seconds": 30}
            return {"content": [{"type": "text", "text": "loaded"}]}
        if name == "screenshot":
            path = arguments["savePath"]
            with open(path, "wb") as handle:
                handle.write(b"\x89PNG\r\n\x1a\n" + b"fake screenshot")
            return {"content": [{"type": "text", "text": path}]}
        raise AssertionError(f"Unexpected Safari MCP tool: {name}")

    def close(self):
        self.closed = True


class FakePublicResearchMCPClient(FakeSafariMCPClient):
    sources = {
        "1": (
            "https://developer.apple.com/documentation/appkit/nsworkspace",
            "Apple NSWorkspace",
        ),
        "2": (
            "https://plugins.jetbrains.com/docs/intellij/intellij-platform.html",
            "IntelliJ Platform",
        ),
        "3": (
            "https://developer.mozilla.org/en-US/docs/Web/Accessibility",
            "Accessibility overview",
        ),
    }

    def __init__(self, *, response_timeout=20):
        super().__init__(response_timeout=response_timeout)
        self.current_url = safari_mcp.PUBLIC_SEARCH_HOME
        self.history = [self.current_url]
        self.history_index = 0

    def _push(self, url):
        del self.history[self.history_index + 1 :]
        self.history.append(url)
        self.history_index = len(self.history) - 1
        self.current_url = url

    def call(self, name, arguments):
        self.calls.append((name, arguments))
        if name == "navigate_to_url":
            self._push(arguments["url"])
            return {"content": [{"type": "text", "text": "opened"}]}
        if name == "page_info":
            if self.current_url.rstrip("/") == "https://www.google.com":
                data = {"url": self.current_url, "title": "Google"}
            elif "/search?" in self.current_url:
                data = {"url": self.current_url, "title": "Google Search"}
            else:
                data = {
                    "url": self.current_url,
                    "title": self.sources.get(self.current_url, ("Public source", ""))[
                        1
                    ],
                }
            return {"content": [{"type": "text", "text": json.dumps(data)}]}
        if name == "get_page_content":
            path = arguments["savePath"]
            if ".public-search-controls" in path:
                data = {
                    "nodes": [
                        {
                            "uid": "search",
                            "tag": "input",
                            "role": "searchbox",
                            "attributes": {"name": "q", "aria-label": "Search"},
                        }
                    ]
                }
            elif ".public-search-results" in path:
                data = {
                    "nodes": [
                        {"uid": uid, "tag": "a", "title": title, "url": url}
                        for uid, (url, title) in self.sources.items()
                    ]
                }
            else:
                data = {
                    "nodes": [
                        {
                            "role": "AXStaticText",
                            "text": (
                                "Native Accessibility APIs expose application "
                                "windows and UI elements. Read only the authorized "
                                "project and preserve focus."
                            ),
                        }
                    ]
                }
            with open(path, "w", encoding="utf-8") as handle:
                json.dump(data, handle)
            return {"content": [{"type": "text", "text": "written"}]}
        if name == "page_interactions":
            interaction = arguments["interactions"][0]
            if interaction["type"] == "type":
                assert interaction["node"] == "search"
                assert interaction["value"] == "macOS Accessibility automation"
                self._push(
                    "https://www.google.com/search?q=macOS+Accessibility+automation"
                )
            elif interaction["type"] == "click":
                self._push(self.sources[interaction["node"]][0])
            elif interaction["type"] == "scroll":
                assert interaction["scrollDelta"]["y"] == 640
            elif interaction["type"] == "keyPress":
                if interaction["value"] == "Meta+ArrowLeft" and self.history_index > 0:
                    self.history_index -= 1
                elif interaction[
                    "value"
                ] == "Meta+ArrowRight" and self.history_index + 1 < len(self.history):
                    self.history_index += 1
                self.current_url = self.history[self.history_index]
            else:
                raise AssertionError(f"Unexpected interaction: {interaction['type']}")
            return {"content": [{"type": "text", "text": "interacted"}]}
        if name == "wait_for_navigation":
            return {"content": [{"type": "text", "text": "loaded"}]}
        if name == "screenshot":
            with open(arguments["savePath"], "wb") as handle:
                handle.write(b"\x89PNG\r\n\x1a\n" + b"fake screenshot")
            return {"content": [{"type": "text", "text": arguments["savePath"]}]}
        raise AssertionError(f"Unexpected Safari MCP tool: {name}")


def test_safari_mcp_tool_allowlist_excludes_broad_tab_and_script_access():
    assert safari_mcp.ALLOWED_TOOLS == {
        "navigate_to_url",
        "page_interactions",
        "page_info",
        "wait_for_navigation",
        "get_page_content",
        "screenshot",
    }
    assert "list_tabs" not in safari_mcp.ALLOWED_TOOLS
    assert "switch_tab" not in safari_mcp.ALLOWED_TOOLS
    assert "close_tab" not in safari_mcp.ALLOWED_TOOLS
    assert "evaluate_javascript" not in safari_mcp.ALLOWED_TOOLS


def test_youtube_navigation_is_restricted_to_https_youtube_hosts():
    assert (
        safari_mcp._youtube_url("https://www.youtube.com/") == safari_mcp.YOUTUBE_HOME
    )
    for url in (
        "http://www.youtube.com/",
        "https://example.com/",
        "https://user:pass@www.youtube.com/",
        "file:///Users/test/private",
    ):
        with pytest.raises(safari_mcp.SafariMCPError):
            safari_mcp._youtube_url(url)


def test_public_research_rejects_credentials_private_hosts_and_auth_urls():
    for url in (
        "http://example.com/",
        "https://user:secret@example.com/",
        "https://127.0.0.1/",
        "https://private.example/login",
        "https://example.com/?access_token=secret",
    ):
        with pytest.raises(safari_mcp.SafariMCPError):
            safari_mcp._public_research_url(url)


def test_public_research_removes_google_navigation_tokens_not_the_search_topic():
    token = "A" * 52
    raw = f"https://www.google.com/search?q=Accessibility+automation&sei={token}&ved={token}"

    normalized = safari_mcp._public_research_url(raw)

    assert normalized == "https://www.google.com/search?q=Accessibility+automation"
    with pytest.raises(safari_mcp.SafariMCPError, match="PUBLIC_URL_QUERY_REJECTED"):
        safari_mcp._public_research_url("https://example.com/?session=" + token)


def test_search_interaction_uses_the_real_accessible_dom_node():
    actions = safari_mcp._build_search_interactions(
        PAGE_INTERACTIONS_SCHEMA,
        "Avengers Doomsday trailer",
        "5",
    )
    assert actions["interactions"] == [
        {
            "type": "type",
            "node": "5",
            "value": "Avengers Doomsday trailer",
            "purpose": "Enter and submit the approved YouTube search",
            "replaceAll": True,
            "pressReturn": True,
        }
    ]


def test_safari_page_content_mcp_wrapper_is_unwrapped_for_accessibility_nodes():
    wrapped = {
        "url": "https://www.youtube.com/",
        "format": "json",
        "content": [
            {
                "type": "text",
                "text": json.dumps(
                    {
                        "nodes": [
                            {
                                "nodeId": "search-1",
                                "tagName": "input",
                                "ariaRole": "searchbox",
                                "attributes": [
                                    {"name": "name", "value": "search_query"}
                                ],
                            }
                        ]
                    }
                ),
            }
        ],
    }
    tree = safari_mcp._unwrap_page_json(wrapped)

    assert safari_mcp._find_search_node_uid(tree) == "search-1"


def test_search_result_extraction_accepts_only_youtube_video_links():
    payload = {
        "nodes": [
            {
                "tag": "a",
                "text": "Trailer one",
                "attributes": {"href": "https://www.youtube.com/watch?v=one"},
            },
            {
                "tag": "a",
                "text": "External",
                "attributes": {"href": "https://example.com/watch?v=two"},
            },
        ]
    }
    results = safari_mcp._extract_search_results(
        payload,
        "https://www.youtube.com/results?search_query=Avengers+Doomsday+trailer",
        "Avengers Doomsday trailer",
    )
    assert results == [
        {"title": "Trailer one", "url": "https://www.youtube.com/watch?v=one"}
    ]


def test_search_result_extraction_reads_safari_mcp_attribute_arrays():
    payload = {
        "nodes": [
            {
                "tagName": "a",
                "text": "Avengers Doomsday Trailer",
                "attributes": [
                    {
                        "name": "href",
                        "value": "https://www.youtube.com/watch?v=abc123",
                    }
                ],
            }
        ]
    }

    assert safari_mcp._extract_search_results(
        payload,
        "https://www.youtube.com/results?search_query=Avengers+Doomsday+trailer",
        "Avengers Doomsday trailer",
    ) == [
        {
            "title": "Avengers Doomsday Trailer",
            "url": "https://www.youtube.com/watch?v=abc123",
        }
    ]


def test_search_result_extraction_accepts_reordered_and_relative_youtube_urls():
    payload = {
        "nodes": [
            {
                "nodeName": "a",
                "title": "Avengers Doomsday trailer",
                "url": "/watch?si=tracking&v=abc123",
            }
        ]
    }

    assert safari_mcp._extract_search_results(
        payload,
        "https://www.youtube.com/results?search_query=Avengers+Doomsday+trailer",
        "Avengers Doomsday trailer",
    ) == [
        {
            "title": "Avengers Doomsday trailer",
            "url": "https://www.youtube.com/watch?si=tracking&v=abc123",
        }
    ]


def test_search_control_diagnostics_omit_page_text_and_values(tmp_path):
    data = {
        "nodes": [
            {
                "uid": "4",
                "tag": "input",
                "role": "combobox",
                "text": "private page text must not be persisted",
                "value": "current user content",
                "attributes": {"name": "search_query", "placeholder": "Search"},
            }
        ]
    }
    name = safari_mcp._write_search_control_diagnostics(data, tmp_path)
    saved = (tmp_path / name).read_text(encoding="utf-8")
    assert '"name": "search_query"' in saved
    assert "private page text" not in saved
    assert "current user content" not in saved
    assert stat.S_IMODE((tmp_path / name).stat().st_mode) == 0o600


def test_search_result_diagnostics_omit_page_text_and_urls(tmp_path):
    name = safari_mcp._write_result_structure_diagnostics(
        {
            "nodes": [
                {
                    "tag": "a",
                    "text": "private browsing history must not be persisted",
                    "attributes": {"href": "https://www.youtube.com/watch?v=private"},
                }
            ]
        },
        tmp_path,
    )
    path = tmp_path / name
    saved = path.read_text(encoding="utf-8")
    assert "private browsing history" not in saved
    assert "youtube.com" not in saved
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_real_workflow_navigates_types_submits_verifies_and_captures(
    monkeypatch, tmp_path
):
    fake = FakeSafariMCPClient()
    monkeypatch.setattr(safari_mcp, "SafariMCPClient", lambda **_kwargs: fake)
    monkeypatch.setattr(
        mac_desktop_mcp,
        "_run_opencomputer",
        lambda *_args, **_kwargs: {"frontmostApp": "com.apple.Safari"},
    )
    progress = []

    result = safari_mcp.run_youtube_search(
        query="Avengers Doomsday trailer",
        task_id="task-safari-acceptance",
        safari_session_id="safari_test_session",
        evidence_dir=tmp_path,
        progress=progress.append,
    )

    assert result["final_url"].startswith("https://www.youtube.com/results?")
    assert result["result_count"] == 2
    assert result["result_titles"] == [
        "Avengers Doomsday Trailer Official",
        "Avengers Doomsday Trailer Fan Edit",
    ]
    assert result["foreground_changed"] is False
    assert (
        stat.S_IMODE((tmp_path / "youtube-search-results.png").stat().st_mode) == 0o600
    )
    assert [name for name, _args in fake.calls] == [
        "navigate_to_url",
        "page_info",
        "get_page_content",
        "page_interactions",
        "wait_for_navigation",
        "page_info",
        "get_page_content",
        "screenshot",
    ]
    assert "list_tabs" not in [name for name, _args in fake.calls]
    assert "evaluate_javascript" not in [name for name, _args in fake.calls]
    assert progress == [
        "open_agent_owned_safari_window",
        "verify_youtube_loaded",
        "enter_and_submit_search",
        "verify_video_results",
        "capture_results_evidence",
    ]
    safari_mcp.close_task_session("task-safari-acceptance")
    assert fake.closed is True


def test_public_research_clicks_and_reads_three_real_source_pages(
    monkeypatch, tmp_path
):
    fake = FakePublicResearchMCPClient()
    monkeypatch.setattr(safari_mcp, "SafariMCPClient", lambda **_kwargs: fake)
    monkeypatch.setattr(
        mac_desktop_mcp,
        "_run_opencomputer",
        lambda *_args, **_kwargs: {"frontmostApp": "com.apple.Safari"},
    )
    progress = []

    result = safari_mcp.run_public_research(
        query="macOS Accessibility automation",
        source_limit=3,
        task_id="task-public-research",
        safari_session_id="safari_research_test",
        evidence_dir=tmp_path,
        progress=progress.append,
    )

    assert result["source_count"] == 3
    assert [source["title"] for source in result["sources"]] == [
        "Apple NSWorkspace",
        "IntelliJ Platform",
        "Accessibility overview",
    ]
    assert all(
        "Accessibility APIs" in source["excerpt"] for source in result["sources"]
    )
    assert result["search_url"].startswith("https://www.google.com/search?")
    interactions = [
        args["interactions"][0]["type"]
        for name, args in fake.calls
        if name == "page_interactions"
    ]
    assert interactions.count("type") == 1
    assert interactions.count("click") == 3
    assert interactions.count("scroll") == 3
    assert interactions.count("keyPress") == 5
    assert len(result["history_actions"]) == 5
    assert (
        stat.S_IMODE((tmp_path / "public-research-results.png").stat().st_mode) == 0o600
    )
    assert progress[0] == "open_agent_owned_safari_window"
    assert progress[-1] == "return_to_public_results"
    safari_mcp.close_task_session("task-public-research")
    assert fake.closed is True


def test_cancelled_safari_task_stops_before_navigation(monkeypatch, tmp_path):
    fake = FakeSafariMCPClient()
    monkeypatch.setattr(safari_mcp, "SafariMCPClient", lambda **_kwargs: fake)
    with pytest.raises(safari_mcp.SafariMCPCancelled):
        safari_mcp.run_youtube_search(
            query="Avengers Doomsday trailer",
            task_id="task-safari-cancelled",
            safari_session_id="safari_cancel_session",
            evidence_dir=tmp_path,
            cancelled=lambda: True,
        )
    assert fake.calls == []
    assert fake.closed is True

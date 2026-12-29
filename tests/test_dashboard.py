"""Behavioral tests for the plain HTML/JavaScript dashboard.

The inline dashboard script is executed in Node.js's built-in ``vm`` module
against a minimal fake DOM and fake ``fetch`` implementation.  No npm package,
browser binary, network call, or real API key is used.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
HTML_PATH = ROOT / "web" / "index.html"
HARNESS_PATH = Path(__file__).with_name("dashboard_harness.js")
NODE = shutil.which("node")

pytestmark = pytest.mark.skipif(
    NODE is None,
    reason="Node.js is required to execute the dashboard's inline JavaScript tests",
)


def run_scenario(name: str) -> dict:
    completed = subprocess.run(
        [NODE, str(HARNESS_PATH), name, str(HTML_PATH)],
        capture_output=True,
        encoding="utf-8",
        text=True,
        timeout=30,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    return json.loads(completed.stdout)


def walk(node: dict):
    yield node
    for child in node.get("children", []):
        yield from walk(child)


def all_text(node: dict) -> str:
    return "\n".join(
        item["text"]
        for item in walk(node)
        if isinstance(item.get("text"), str) and item["text"]
    )


def first_by_class(node: dict, class_name: str) -> dict:
    for item in walk(node):
        classes = (item.get("className") or "").split()
        if class_name in classes:
            return item
    raise AssertionError(f"class {class_name!r} not found")


def meta_pairs(node: dict) -> dict[str, str]:
    pairs: dict[str, str] = {}
    for child in node.get("children", []):
        if child.get("tag") != "div":
            continue
        parts = child.get("children", [])
        if len(parts) >= 2 and parts[0].get("tag") == "dt" and parts[1].get("tag") == "dd":
            pairs[parts[0]["text"]] = parts[1]["text"]
    return pairs


def test_frontend_submits_expected_request_and_renders_approved_result():
    snapshot = run_scenario("approved")

    assert len(snapshot["calls"]) == 1
    call = snapshot["calls"][0]
    assert call["url"] == "/research"
    assert call["method"] == "POST"
    assert call["headers"] == {
        "Content-Type": "application/json",
        "Accept": "application/json",
    }
    assert call["credentials"] == "same-origin"
    assert call["jsonBody"] == {"topic": "rodent traps"}

    ids = snapshot["ids"]
    assert ids["request-error"]["hidden"] is True
    assert ids["loading-panel"]["hidden"] is True
    assert ids["results"]["hidden"] is False

    assert ids["outcome-title"]["text"] == "Approved"
    assert ids["outcome-topic"]["text"] == "Topic: rodent traps"
    assert "outcome--approved" in ids["outcome-panel"]["className"]
    assert meta_pairs(ids["outcome-meta"]) == {
        "Status": "Approved",
        "Revisions": "0",
    }
    assert "outcome-title" in snapshot["focused"]

    assert ids["report-section"]["hidden"] is False
    assert ids["report-kicker"]["text"] == "Report"
    assert ids["report-title"]["text"] == "Rodent trap results"
    assert ids["report-takeaway"]["text"] == "The trap was avoided in most recorded trials."

    limitations = [
        item["text"] for item in ids["report-limitations"]["children"]
    ]
    assert limitations == ["Small sample size."]

    key_points = ids["key-points"]["children"]
    assert len(key_points) == 1
    point_text = first_by_class(key_points[0], "key-point-text")
    assert point_text["text"] == "Rats avoided the trap in 8 of 10 trials."
    citation_links = [
        link for link in snapshot["links"] if link["className"] == "citation-link"
    ]
    assert citation_links == [
        {
            "id": None,
            "className": "citation-link",
            "text": "e1",
            "href": "#evidence-1",
            "target": None,
            "rel": None,
        }
    ]

    assert ids["evaluation-section"]["hidden"] is False
    assert meta_pairs(ids["evaluation-meta"]) == {
        "Status": "Approved",
        "Revisions": "0",
    }
    assert ids["evaluation-feedback"]["text"] == "Every key point is supported."

    assert ids["evidence-section"]["hidden"] is False
    assert ids["evidence-heading"]["text"] == "Evidence (1)"
    cards = ids["evidence-list"]["children"]
    assert len(cards) == 1
    card = cards[0]
    assert card["tag"] == "article"
    assert card["id"] == "evidence-1"
    card_text = all_text(card)
    assert "Trap study" in card_text
    assert "e1" in card_text
    assert "2024-01-02" in card_text
    assert "0.9" in card_text
    assert "outdated: The page says: Updated in 2023" in card_text
    assert "Rats avoided the trap in 8 of 10 trials." in card_text

    evidence_links = [
        link for link in snapshot["links"] if link["className"] == "evidence-link"
    ]
    assert evidence_links == [
        {
            "id": None,
            "className": "evidence-link",
            "text": "https://example.test/study",
            "href": "https://example.test/study",
            "target": "_blank",
            "rel": "noopener noreferrer",
        }
    ]


def test_frontend_shows_loading_and_blocks_duplicate_submissions():
    result = run_scenario("loading_and_duplicate")

    loading = result["loading"]
    assert len(loading["calls"]) == 1
    assert loading["ids"]["loading-panel"]["hidden"] is False
    assert loading["ids"]["results"]["hidden"] is True
    assert loading["ids"]["request-error"]["hidden"] is True
    assert loading["ids"]["submit-button"]["disabled"] is True
    assert loading["ids"]["submit-button"]["text"] == "Researching\u2026"

    duplicate = result["duplicate"]
    assert len(duplicate["calls"]) == 1
    assert duplicate["ids"]["loading-panel"]["hidden"] is False
    assert duplicate["ids"]["submit-button"]["disabled"] is True
    assert duplicate["ids"]["submit-button"]["text"] == "Researching\u2026"

    final = result["final"]
    assert len(final["calls"]) == 1
    assert final["ids"]["loading-panel"]["hidden"] is True
    assert final["ids"]["results"]["hidden"] is False
    assert final["ids"]["submit-button"]["disabled"] is False
    assert final["ids"]["submit-button"]["text"] == "Run research"
    assert final["ids"]["outcome-title"]["text"] == "Approved"


def test_frontend_renders_failed_state_as_unapproved():
    snapshot = run_scenario("failed")
    ids = snapshot["ids"]

    assert ids["results"]["hidden"] is False
    assert ids["outcome-title"]["text"] == "Failed"
    assert "outcome--failed" in ids["outcome-panel"]["className"]
    assert "unapproved" in ids["outcome-summary"]["text"].lower()
    assert meta_pairs(ids["outcome-meta"]) == {
        "Status": "Failed",
        "Revisions": "2",
    }
    assert ids["report-section"]["hidden"] is False
    assert ids["report-kicker"]["text"] == "Unapproved final report"
    assert ids["report-title"]["text"] == "Unapproved draft"
    assert ids["evaluation-section"]["hidden"] is False
    assert meta_pairs(ids["evaluation-meta"]) == {
        "Status": "Failed",
        "Revisions": "2",
    }
    assert "not supported" in ids["evaluation-feedback"]["text"]
    assert ids["evidence-section"]["hidden"] is False


def test_frontend_renders_failed_state_without_valid_report():
    snapshot = run_scenario("failed_null")
    ids = snapshot["ids"]

    assert ids["outcome-title"]["text"] == "Failed"
    assert "no valid report" in ids["outcome-summary"]["text"].lower()
    assert ids["report-section"]["hidden"] is True
    assert ids["evaluation-section"]["hidden"] is False
    assert meta_pairs(ids["evaluation-meta"]) == {
        "Status": "Failed",
        "Revisions": "2",
    }
    assert ids["evidence-section"]["hidden"] is False


def test_frontend_renders_no_evidence_state():
    snapshot = run_scenario("no_evidence")
    ids = snapshot["ids"]

    assert len(snapshot["calls"]) == 1
    assert snapshot["calls"][0]["jsonBody"] == {"topic": "nothing found"}
    assert ids["results"]["hidden"] is False
    assert ids["outcome-title"]["text"] == "No evidence found"
    assert "outcome--no_evidence" in ids["outcome-panel"]["className"]
    assert "no model call" in ids["outcome-summary"]["text"].lower()
    assert meta_pairs(ids["outcome-meta"]) == {"Status": "No evidence found"}
    assert ids["report-section"]["hidden"] is True
    assert ids["evaluation-section"]["hidden"] is True
    assert ids["evidence-section"]["hidden"] is True
    assert ids["request-error"]["hidden"] is True


def test_frontend_handles_network_error_and_can_recover():
    result = run_scenario("network_then_recovery")

    error = result["error"]
    assert len(error["calls"]) == 1
    assert error["ids"]["request-error"]["hidden"] is False
    assert "Could not reach the research server" in error["ids"]["request-error"]["text"]
    assert error["ids"]["loading-panel"]["hidden"] is True
    assert error["ids"]["results"]["hidden"] is True
    assert error["ids"]["submit-button"]["disabled"] is False
    assert error["ids"]["submit-button"]["text"] == "Run research"

    recovery = result["recovery"]
    assert len(recovery["calls"]) == 2
    assert recovery["calls"][1]["jsonBody"] == {"topic": "rodent traps"}
    assert recovery["ids"]["request-error"]["hidden"] is True
    assert recovery["ids"]["loading-panel"]["hidden"] is True
    assert recovery["ids"]["results"]["hidden"] is False
    assert recovery["ids"]["outcome-title"]["text"] == "Approved"
    assert recovery["ids"]["submit-button"]["disabled"] is False


def test_frontend_handles_http_error_envelope_safely():
    snapshot = run_scenario("http_error")
    ids = snapshot["ids"]

    assert ids["request-error"]["hidden"] is False
    assert (
        ids["request-error"]["text"]
        == "<img src=x onerror=alert(1)> Invalid topic."
    )
    assert "img" not in snapshot["createdTags"]
    assert ids["results"]["hidden"] is True
    assert ids["loading-panel"]["hidden"] is True
    assert ids["submit-button"]["disabled"] is False


def test_frontend_handles_non_json_http_error_safely():
    snapshot = run_scenario("http_error_non_json")
    ids = snapshot["ids"]

    assert ids["request-error"]["hidden"] is False
    assert ids["request-error"]["text"] == "Request failed (HTTP 500)."
    assert ids["results"]["hidden"] is True
    assert ids["submit-button"]["disabled"] is False


def test_frontend_handles_malformed_json_response():
    snapshot = run_scenario("malformed_json")
    ids = snapshot["ids"]

    assert ids["request-error"]["hidden"] is False
    assert (
        ids["request-error"]["text"]
        == "The server returned a response that was not valid JSON."
    )
    assert ids["results"]["hidden"] is True
    assert ids["submit-button"]["disabled"] is False


def test_frontend_rejects_inconsistent_response_shape_without_approving():
    snapshot = run_scenario("malformed_shape")
    ids = snapshot["ids"]

    assert ids["request-error"]["hidden"] is False
    assert (
        ids["request-error"]["text"]
        == "The server returned an inconsistent evaluation status."
    )
    assert ids["results"]["hidden"] is True
    assert ids["outcome-title"]["text"] == ""
    assert ids["submit-button"]["disabled"] is False


def test_frontend_renders_model_content_without_html_interpretation():
    snapshot = run_scenario("unsafe_content")
    ids = snapshot["ids"]

    assert not ({"img", "script", "iframe", "svg", "b"} & set(snapshot["createdTags"]))
    assert ids["outcome-topic"]["text"] == "Topic: <img src=x onerror=alert(3)> Untrusted topic"
    assert ids["report-title"]["text"] == "<img src=x onerror=alert(1)> Report title"
    assert (
        all_text(ids["key-points"])
        == "<script>alert('point')</script> Model point text\nCitations:\ne1"
    )
    assert (
        ids["report-takeaway"]["text"]
        == "<a href=\"javascript:alert(1)\">Takeaway link</a>"
    )
    assert ids["report-limitations"]["children"][0]["text"] == "<b>Bold limitation</b>"

    card_text = all_text(ids["evidence-list"])
    assert "<svg onload=alert(1)> Source title" in card_text
    assert "<script>alert('warning')</script> Warning detail" in card_text
    assert "<iframe src=x></iframe> Untrusted page text" in card_text
    assert (
        ids["evaluation-feedback"]["text"]
        == "<img src=x onerror=alert(2)> Evaluation feedback"
    )

    link_texts = [link["text"] for link in snapshot["links"]]
    assert "Takeaway link" not in link_texts
    assert all(
        not (link["href"] or "").lower().startswith("javascript:")
        for link in snapshot["links"]
    )


def test_frontend_does_not_make_unsafe_urls_clickable():
    snapshot = run_scenario("unsafe_urls")
    ids = snapshot["ids"]

    evidence_links = [
        link for link in snapshot["links"] if link["className"] == "evidence-link"
    ]
    assert [link["href"] for link in evidence_links] == [
        "https://safe.example/paper?x=1",
        "http://plain.example/doc",
        "https://spaced.example/ok",
    ]
    assert all(link["target"] == "_blank" for link in evidence_links)
    assert all(link["rel"] == "noopener noreferrer" for link in evidence_links)

    all_hrefs = [link["href"] or "" for link in snapshot["links"]]
    assert not any(href.lower().startswith("javascript:") for href in all_hrefs)
    assert not any(href.lower().startswith("data:") for href in all_hrefs)
    assert not any(href.lower().startswith("file:") for href in all_hrefs)
    assert not any("protocol-relative.example" in href for href in all_hrefs)
    assert not any("relative/path" in href for href in all_hrefs)
    assert not any("user:pass@example.com" in href for href in all_hrefs)

    evidence_text = all_text(ids["evidence-list"])
    for unsafe_url in (
        "javascript:alert(1)",
        "data:text/html,<script>alert(1)</script>",
        "file:///C:/secret.txt",
        "//protocol-relative.example/x",
        "relative/path",
        "https://user:pass@example.com/secret",
    ):
        assert unsafe_url in evidence_text


def test_frontend_rejects_empty_topic_without_calling_server():
    snapshot = run_scenario("empty_topic")
    ids = snapshot["ids"]

    assert snapshot["calls"] == []
    assert ids["request-error"]["hidden"] is False
    assert ids["request-error"]["text"] == "Enter a research question before submitting."
    assert ids["loading-panel"]["hidden"] is True
    assert ids["results"]["hidden"] is True
    assert ids["submit-button"]["disabled"] is False
    assert "topic" in snapshot["focused"]


def test_dashboard_script_uses_safe_dom_and_has_no_storage_or_external_assets():
    html = HTML_PATH.read_text(encoding="utf-8")
    match = re.search(
        r'<script\b[^>]*\bid="dashboard-script"[^>]*>(.*?)</script>',
        html,
        re.IGNORECASE | re.DOTALL,
    )
    assert match is not None
    script = match.group(1)

    for forbidden in (
        "innerHTML",
        "outerHTML",
        "insertAdjacentHTML",
        "document.write",
        "eval(",
        "new Function",
        "localStorage",
        "sessionStorage",
        "indexedDB",
        "document.cookie",
    ):
        assert forbidden not in script
    assert "textContent" in script
    assert "createElement" in script
    assert "OPENROUTER_API_KEY" not in html
    assert "GROQ_API_KEY" not in html
    assert "TAVILY_API_KEY" not in html
    assert "OpenRouter" in html
    assert "Groq" not in html
    assert not re.search(r'<script\b[^>]*\bsrc\s*=', html, re.IGNORECASE)
    assert not re.search(r'<link\b[^>]*\bhref\s*=\s*["\']https?://', html, re.IGNORECASE)

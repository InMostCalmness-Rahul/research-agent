"""Focused tests for research.py with fake in-process Tiffin functions."""
import asyncio
import json
import logging
import time

import pytest

import deadline
import fetch
import metrics
import research
import server


@pytest.fixture(autouse=True)
def no_network_or_real_tiffin(monkeypatch):
    """Fail loudly if a test accidentally reaches the real engine/network."""
    async def blocked_get(self, *args, **kwargs):
        raise AssertionError("test attempted a real fetch")

    async def blocked_call(body):
        raise AssertionError("test attempted a real Tiffin call")

    monkeypatch.setattr(fetch.Fetcher, "get", blocked_get)
    monkeypatch.setattr(server, "do_find", blocked_call)
    monkeypatch.setattr(server, "do_inspect", blocked_call)
    monkeypatch.setattr(server, "do_open", blocked_call)


def find_result(url, *, title="Title", date="2024-01-02", trust=0.75, why=""):
    return {"url": url, "title": title, "date": date, "trust": trust, "why": why}


def outline(*slice_ids):
    return [
        {"slice_id": slice_id, "kind": "section", "title": f"Section {slice_id}", "tokens": 10}
        for slice_id in slice_ids
    ]


def opened(slice_id, content, *, date=None, warnings=None):
    return {
        "slice_id": slice_id,
        "kind": "section",
        "content": content,
        "date": date,
        "warnings": [] if warnings is None else warnings,
    }


async def unexpected(body):
    raise AssertionError(f"unexpected call: {body!r}")


def test_successful_multi_page_research_uses_only_documented_requests():
    calls = []

    async def fake_find(body):
        calls.append(("find", body))
        return {
            "results": [
                find_result("https://a.test/one", title="Page A", date="2024-01-02", trust=0.9, why="match"),
                find_result("https://b.test/two", title="Page B", date=None, trust=0.4),
            ]
        }

    async def fake_inspect(body):
        calls.append(("inspect", body))
        if body["url"] == "https://a.test/one":
            return {"outline": outline("s1", "t1"), "warnings": []}
        return {"outline": outline("s9"), "warnings": []}

    async def fake_open(body):
        calls.append(("open", body))
        replies = {
            ("https://a.test/one", "s1"): opened("s1", "First slice text.", date="2024-02-03"),
            ("https://a.test/one", "t1"): opened("t1", "Table slice text.", date=None),
            ("https://b.test/two", "s9"): opened("s9", "Second page text.", date="2023-12-31"),
        }
        return replies[(body["url"], body["slice_id"])]

    evidence = asyncio.run(
        research.research(
            "  rodent traps  ",
            find_fn=fake_find,
            inspect_fn=fake_inspect,
            open_fn=fake_open,
        )
    )

    assert [item["id"] for item in evidence] == ["e1", "e2", "e3"]
    assert evidence == [
        {
            "id": "e1",
            "url": "https://a.test/one",
            "title": "Page A",
            "date": "2024-02-03",
            "trust": 0.9,
            "warnings": [],
            "text": "First slice text.",
        },
        {
            "id": "e2",
            "url": "https://a.test/one",
            "title": "Page A",
            "date": "2024-01-02",
            "trust": 0.9,
            "warnings": [],
            "text": "Table slice text.",
        },
        {
            "id": "e3",
            "url": "https://b.test/two",
            "title": "Page B",
            "date": "2023-12-31",
            "trust": 0.4,
            "warnings": [],
            "text": "Second page text.",
        },
    ]
    assert calls == [
        ("find", {"query": "rodent traps"}),
        ("inspect", {"url": "https://a.test/one", "query": "rodent traps"}),
        ("open", {"url": "https://a.test/one", "slice_id": "s1"}),
        ("open", {"url": "https://a.test/one", "slice_id": "t1"}),
        ("inspect", {"url": "https://b.test/two", "query": "rodent traps"}),
        ("open", {"url": "https://b.test/two", "slice_id": "s9"}),
    ]


def test_date_prefers_open_then_falls_back_to_find_or_null():
    async def fake_find(body):
        return {
            "results": [
                find_result("https://a.test", date="2020-01-01"),
                find_result("https://b.test", date=None),
            ]
        }

    async def fake_inspect(body):
        if body["url"] == "https://a.test":
            return {"outline": outline("s1", "s2", "s3", "s4"), "warnings": []}
        return {"outline": outline("s1"), "warnings": []}

    async def fake_open(body):
        dates = {
            ("https://a.test", "s1"): "2021-02-03",
            ("https://a.test", "s2"): None,
            ("https://a.test", "s3"): "",
            ("https://a.test", "s4"): 123,
            ("https://b.test", "s1"): None,
        }
        return opened(body["slice_id"], f"text {body['url']} {body['slice_id']}", date=dates[(body["url"], body["slice_id"])])

    evidence = asyncio.run(
        research.research("topic", find_fn=fake_find, inspect_fn=fake_inspect, open_fn=fake_open)
    )

    assert [item["date"] for item in evidence] == [
        "2021-02-03",
        "2020-01-01",
        "2020-01-01",
        "2020-01-01",
        None,
    ]


def test_login_required_and_other_warnings_are_union_deduplicated():
    login = {
        "code": "login_required",
        "detail": "This page needs a login. Its content was not returned.",
    }
    outdated = {"code": "outdated", "detail": "The page says: 2019"}

    async def fake_find(body):
        return {"results": [find_result("https://forum.test/thread")]}

    async def fake_inspect(body):
        return {
            "outline": outline("s1", "s2"),
            "warnings": [login, outdated, dict(login), {"code": "broken"}, "not-a-warning"],
        }

    async def fake_open(body):
        if body["slice_id"] == "s1":
            return opened(
                "s1",
                "opened content",
                warnings=[
                    dict(login),
                    {"code": "injection", "detail": "Removed 2 passages."},
                    {"detail": "missing code"},
                ],
            )
        return opened("s2", "other content", warnings=[])

    evidence = asyncio.run(
        research.research("topic", find_fn=fake_find, inspect_fn=fake_inspect, open_fn=fake_open)
    )

    assert evidence[0]["warnings"] == [
        login,
        outdated,
        {"code": "injection", "detail": "Removed 2 passages."},
    ]
    assert evidence[1]["warnings"] == [login, outdated]
    assert evidence[0]["warnings"] is not evidence[1]["warnings"]


def test_empty_find_results_make_no_further_calls():
    calls = []

    async def fake_find(body):
        calls.append(("find", body))
        return {"results": []}

    evidence = asyncio.run(
        research.research(
            "topic",
            find_fn=fake_find,
            inspect_fn=unexpected,
            open_fn=unexpected,
        )
    )

    assert evidence == []
    assert calls == [("find", {"query": "topic"})]


@pytest.mark.parametrize(
    "find_reply",
    [
        None,
        [],
        "not a dict",
        {"error": {"code": "internal", "message": "Timed out."}},
        {"results": None},
        {"results": {}},
        {"results": "not a list"},
        {},
    ],
)
def test_malformed_or_error_find_reply_returns_empty(find_reply):
    async def fake_find(body):
        return find_reply

    evidence = asyncio.run(
        research.research(
            "topic",
            find_fn=fake_find,
            inspect_fn=unexpected,
            open_fn=unexpected,
        )
    )

    assert evidence == []


@pytest.mark.parametrize(
    "error_factory",
    [
        lambda: server.Fail("unsupported", "Bad query."),
        lambda: fetch.Blocked("Private network addresses are not allowed."),
        lambda: asyncio.TimeoutError(),
        lambda: TimeoutError("timed out"),
        lambda: RuntimeError("unexpected failure"),
    ],
)
def test_find_raised_errors_return_empty(error_factory):
    async def fake_find(body):
        raise error_factory()

    evidence = asyncio.run(
        research.research(
            "topic",
            find_fn=fake_find,
            inspect_fn=unexpected,
            open_fn=unexpected,
        )
    )

    assert evidence == []


def test_malformed_find_entries_are_skipped_but_valid_entry_is_used():
    seen = []

    async def fake_find(body):
        return {
            "results": [
                None,
                "not a dict",
                {},
                {"url": "", "title": "Empty URL", "trust": 1.0},
                {"url": "https://no-title.test", "trust": 1.0},
                {"url": "https://string-trust.test", "title": "Bad trust", "trust": "high"},
                {"url": "https://bool-trust.test", "title": "Bad trust", "trust": True},
                {"url": "https://nan-trust.test", "title": "Bad trust", "trust": float("nan")},
                find_result("https://valid.test/path", title="Valid", date=123, trust=0.25),
            ]
        }

    async def fake_inspect(body):
        seen.append(body)
        return {"outline": outline("s1"), "warnings": []}

    async def fake_open(body):
        return opened("s1", "valid text", date=None)

    evidence = asyncio.run(
        research.research("topic", find_fn=fake_find, inspect_fn=fake_inspect, open_fn=fake_open)
    )

    assert seen == [{"url": "https://valid.test/path", "query": "topic"}]
    assert evidence == [
        {
            "id": "e1",
            "url": "https://valid.test/path",
            "title": "Valid",
            "date": None,
            "trust": 0.25,
            "warnings": [],
            "text": "valid text",
        }
    ]


@pytest.mark.parametrize(
    "failure",
    ["fail", "blocked", "timeout", "error", "none", "empty", "bad_outline", "bad_entries"],
)
def test_inspect_failures_skip_only_that_page(failure):
    calls = []

    async def fake_find(body):
        return {
            "results": [
                find_result("https://bad.test/page"),
                find_result("https://good.test/page"),
            ]
        }

    async def fake_inspect(body):
        calls.append(("inspect", body["url"]))
        if body["url"] == "https://bad.test/page":
            if failure == "fail":
                raise server.Fail("internal", "The site answered 500.")
            if failure == "blocked":
                raise fetch.Blocked("Blocked host.")
            if failure == "timeout":
                raise asyncio.TimeoutError()
            if failure == "error":
                return {"error": {"code": "blocked", "message": "Blocked."}}
            if failure == "none":
                return None
            if failure == "empty":
                return {"outline": [], "warnings": []}
            if failure == "bad_outline":
                return {"outline": "not a list", "warnings": []}
            return {"outline": [None, {}, {"slice_id": "   "}], "warnings": []}
        return {"outline": outline("s1"), "warnings": []}

    async def fake_open(body):
        calls.append(("open", body["url"], body["slice_id"]))
        assert body["url"] == "https://good.test/page"
        return opened("s1", "good page text", date="2024-06-07")

    evidence = asyncio.run(
        research.research("topic", find_fn=fake_find, inspect_fn=fake_inspect, open_fn=fake_open)
    )

    assert evidence == [
        {
            "id": "e1",
            "url": "https://good.test/page",
            "title": "Title",
            "date": "2024-06-07",
            "trust": 0.75,
            "warnings": [],
            "text": "good page text",
        }
    ]
    assert calls == [
        ("inspect", "https://bad.test/page"),
        ("inspect", "https://good.test/page"),
        ("open", "https://good.test/page", "s1"),
    ]


@pytest.mark.parametrize(
    "failure",
    [
        "fail",
        "blocked",
        "timeout",
        "error",
        "none",
        "list",
        "missing_content",
        "blank_content",
        "nonstring_content",
    ],
)
def test_open_failures_skip_slice_and_continue(failure):
    calls = []

    async def fake_find(body):
        return {"results": [find_result("https://page.test")]}

    async def fake_inspect(body):
        return {"outline": outline("bad", "good"), "warnings": []}

    async def fake_open(body):
        calls.append(body["slice_id"])
        if body["slice_id"] == "bad":
            if failure == "fail":
                raise server.Fail("not_found", "No such slice.")
            if failure == "blocked":
                raise fetch.Blocked("Blocked page.")
            if failure == "timeout":
                raise asyncio.TimeoutError()
            if failure == "error":
                return {"error": {"code": "not_found", "message": "No such slice."}}
            if failure == "none":
                return None
            if failure == "list":
                return []
            if failure == "missing_content":
                return {"slice_id": "bad", "date": None, "warnings": []}
            if failure == "blank_content":
                return opened("bad", "   \n\t ")
            return opened("bad", 123)
        return opened("good", "kept text", date="2024-06-07")

    evidence = asyncio.run(
        research.research("topic", find_fn=fake_find, inspect_fn=fake_inspect, open_fn=fake_open)
    )

    assert calls == ["bad", "good"]
    assert len(evidence) == 1
    assert evidence[0]["id"] == "e1"
    assert evidence[0]["text"] == "kept text"


def test_find_uses_its_own_timeout_and_returns_empty():
    async def hanging_find(body):
        await asyncio.Event().wait()

    evidence = asyncio.run(
        research.research(
            "topic",
            find_fn=hanging_find,
            inspect_fn=unexpected,
            open_fn=unexpected,
            find_timeout=0.01,
        )
    )

    assert evidence == []


def test_inspect_uses_its_own_timeout_and_skips_page():
    async def fake_find(body):
        return {"results": [find_result("https://slow.test")]}

    async def hanging_inspect(body):
        await asyncio.Event().wait()

    evidence = asyncio.run(
        research.research(
            "topic",
            find_fn=fake_find,
            inspect_fn=hanging_inspect,
            open_fn=unexpected,
            inspect_timeout=0.01,
        )
    )

    assert evidence == []


def test_open_uses_its_own_timeout_and_skips_slice():
    async def fake_find(body):
        return {"results": [find_result("https://slow.test")]}

    async def fake_inspect(body):
        return {"outline": outline("s1"), "warnings": []}

    async def hanging_open(body):
        await asyncio.Event().wait()

    evidence = asyncio.run(
        research.research(
            "topic",
            find_fn=fake_find,
            inspect_fn=fake_inspect,
            open_fn=hanging_open,
            open_timeout=0.01,
        )
    )

    assert evidence == []


def test_default_timeouts_respect_endpoint_limits():
    assert 0 < research.FIND_TIMEOUT <= 19
    assert 0 < research.INSPECT_TIMEOUT <= 58
    assert 0 < research.OPEN_TIMEOUT <= 58


def test_missing_slices_and_duplicate_slice_ids_are_skipped():
    opened_calls = []

    async def fake_find(body):
        return {
            "results": [
                find_result("https://a.test"),
                find_result("https://b.test"),
            ]
        }

    async def fake_inspect(body):
        if body["url"] == "https://a.test":
            return {
                "outline": [
                    {"slice_id": "s1"},
                    {"slice_id": "s1"},
                    None,
                    {},
                    {"slice_id": "  "},
                    {"slice_id": "missing"},
                    {"slice_id": "s2"},
                ],
                "warnings": [],
            }
        return {"outline": [{"slice_id": "s1"}], "warnings": []}

    async def fake_open(body):
        opened_calls.append((body["url"], body["slice_id"]))
        if body["url"] == "https://a.test" and body["slice_id"] == "missing":
            raise server.Fail("not_found", "No such slice.")
        return opened(body["slice_id"], f"{body['url']} {body['slice_id']}", date=None)

    evidence = asyncio.run(
        research.research("topic", find_fn=fake_find, inspect_fn=fake_inspect, open_fn=fake_open)
    )

    assert opened_calls == [
        ("https://a.test", "s1"),
        ("https://a.test", "missing"),
        ("https://a.test", "s2"),
        ("https://b.test", "s1"),
    ]
    assert [item["id"] for item in evidence] == ["e1", "e2", "e3"]
    assert [item["text"] for item in evidence] == [
        "https://a.test s1",
        "https://a.test s2",
        "https://b.test s1",
    ]


def test_slice_budget_guarantees_first_slice_per_page_and_keeps_find_then_outline_order():
    opened_calls = []

    async def fake_find(body):
        return {
            "results": [
                find_result("https://a.test"),
                find_result("https://b.test"),
            ]
        }

    async def fake_inspect(body):
        if body["url"] == "https://a.test":
            return {"outline": outline("a1", "a2", "a3", "a4"), "warnings": []}
        return {"outline": outline("b1", "b2", "b3"), "warnings": []}

    async def fake_open(body):
        opened_calls.append((body["url"], body["slice_id"]))
        return opened(body["slice_id"], f"{body['url']} {body['slice_id']}", date=None)

    evidence = asyncio.run(
        research.research(
            "topic",
            find_fn=fake_find,
            inspect_fn=fake_inspect,
            open_fn=fake_open,
            max_open_slices=2,
        )
    )

    assert opened_calls == [
        ("https://a.test", "a1"),
        ("https://a.test", "a2"),
        ("https://a.test", "a3"),
        ("https://b.test", "b1"),
    ]
    assert [item["id"] for item in evidence] == ["e1", "e2", "e3", "e4"]
    assert [item["text"] for item in evidence] == [
        "https://a.test a1",
        "https://a.test a2",
        "https://a.test a3",
        "https://b.test b1",
    ]


def test_default_extra_slice_budget_caps_open_attempts_from_one_page():
    opened_calls = []

    async def fake_find(body):
        return {"results": [find_result("https://many.test")]}

    async def fake_inspect(body):
        return {"outline": outline(*(f"s{i}" for i in range(1, 11))), "warnings": []}

    async def fake_open(body):
        opened_calls.append(body["slice_id"])
        return opened(body["slice_id"], f"text {body['slice_id']}", date=None)

    evidence = asyncio.run(
        research.research("topic", find_fn=fake_find, inspect_fn=fake_inspect, open_fn=fake_open)
    )

    expected_count = research.MAX_OPEN_SLICES + 1
    expected = [f"s{i}" for i in range(1, expected_count + 1)]
    assert opened_calls == expected
    assert len(evidence) == expected_count
    assert [item["id"] for item in evidence] == [f"e{i}" for i in range(1, expected_count + 1)]


@pytest.mark.parametrize(
    "failure",
    [
        "fail",
        "blocked",
        "raised_timeout",
        "error",
        "none",
        "list",
        "missing_content",
        "empty_content",
        "blank_content",
        "nonstring_content",
    ],
)
def test_repeated_open_failures_count_toward_extra_slice_budget(failure):
    attempted = []

    async def fake_find(body):
        return {"results": [find_result("https://bad.test")]}

    async def fake_inspect(body):
        return {"outline": outline(*(f"s{i}" for i in range(1, 21))), "warnings": []}

    async def fake_open(body):
        slice_id = body["slice_id"]
        attempted.append(slice_id)
        if failure == "fail":
            raise server.Fail("not_found", "No such slice.")
        if failure == "blocked":
            raise fetch.Blocked("Blocked page.")
        if failure == "raised_timeout":
            raise asyncio.TimeoutError()
        if failure == "error":
            return {"error": {"code": "not_found", "message": "No such slice."}}
        if failure == "none":
            return None
        if failure == "list":
            return []
        if failure == "missing_content":
            return {"slice_id": slice_id, "date": None, "warnings": []}
        if failure == "empty_content":
            return opened(slice_id, "")
        if failure == "blank_content":
            return opened(slice_id, "   \n\t ")
        return opened(slice_id, 123)

    evidence = asyncio.run(
        research.research(
            "topic",
            find_fn=fake_find,
            inspect_fn=fake_inspect,
            open_fn=fake_open,
            max_open_slices=3,
        )
    )

    assert attempted == ["s1", "s2", "s3", "s4"]
    assert evidence == []


def test_repeated_open_timeouts_count_toward_extra_slice_budget():
    attempted = []

    async def fake_find(body):
        return {"results": [find_result("https://slow.test")]}

    async def fake_inspect(body):
        return {"outline": outline(*(f"s{i}" for i in range(1, 11))), "warnings": []}

    async def hanging_open(body):
        attempted.append(body["slice_id"])
        await asyncio.Event().wait()

    evidence = asyncio.run(
        research.research(
            "topic",
            find_fn=fake_find,
            inspect_fn=fake_inspect,
            open_fn=hanging_open,
            open_timeout=0.005,
            max_open_slices=2,
        )
    )

    assert attempted == ["s1", "s2", "s3"]
    assert evidence == []


def test_first_slice_of_every_valid_page_is_attempted_after_failures_exhaust_budget():
    attempted = []

    async def fake_find(body):
        return {
            "results": [
                find_result("https://a.test"),
                find_result("https://b.test"),
                find_result("https://c.test"),
            ]
        }

    async def fake_inspect(body):
        name = body["url"].split("//", 1)[1].split(".", 1)[0]
        return {"outline": outline(f"{name}1", f"{name}2", f"{name}3"), "warnings": []}

    async def fake_open(body):
        attempted.append((body["url"], body["slice_id"]))
        if body["url"] == "https://c.test" and body["slice_id"] == "c1":
            return opened("c1", "page three first slice", date="2024-08-09")
        raise server.Fail("not_found", "No such slice.")

    evidence = asyncio.run(
        research.research(
            "topic",
            find_fn=fake_find,
            inspect_fn=fake_inspect,
            open_fn=fake_open,
            max_open_slices=2,
        )
    )

    assert attempted == [
        ("https://a.test", "a1"),
        ("https://a.test", "a2"),
        ("https://a.test", "a3"),
        ("https://b.test", "b1"),
        ("https://c.test", "c1"),
    ]
    assert evidence == [
        {
            "id": "e1",
            "url": "https://c.test",
            "title": "Title",
            "date": "2024-08-09",
            "trust": 0.75,
            "warnings": [],
            "text": "page three first slice",
        }
    ]


def test_all_pages_failing_returns_empty():
    calls = []

    async def fake_find(body):
        return {
            "results": [
                find_result("https://inspect-fails.test"),
                find_result("https://open-fails.test"),
            ]
        }

    async def fake_inspect(body):
        calls.append(("inspect", body["url"]))
        if body["url"] == "https://inspect-fails.test":
            raise server.Fail("internal", "Failed.")
        return {"outline": outline("s1"), "warnings": []}

    async def fake_open(body):
        calls.append(("open", body["url"], body["slice_id"]))
        return {"error": {"code": "not_found", "message": "No such slice."}}

    evidence = asyncio.run(
        research.research("topic", find_fn=fake_find, inspect_fn=fake_inspect, open_fn=fake_open)
    )

    assert evidence == []
    assert calls == [
        ("inspect", "https://inspect-fails.test"),
        ("inspect", "https://open-fails.test"),
        ("open", "https://open-fails.test", "s1"),
    ]


def test_injected_fakes_work_without_real_server_functions():
    # The autouse fixture makes the real server.do_* entry points raise, so
    # this verifies dependency injection never touches them or the network.
    async def fake_find(body):
        return {"results": [find_result("https://injected.test")]}

    async def fake_inspect(body):
        return {"outline": outline("s1"), "warnings": []}

    async def fake_open(body):
        return opened("s1", "injected text", date="2024-08-09")

    evidence = asyncio.run(
        research.research("topic", find_fn=fake_find, inspect_fn=fake_inspect, open_fn=fake_open)
    )

    assert len(evidence) == 1
    assert evidence[0]["url"] == "https://injected.test"
    assert evidence[0]["text"] == "injected text"


def test_default_functions_are_resolved_from_server_at_call_time(monkeypatch):
    calls = []

    async def fake_find(body):
        calls.append(("find", body))
        return {"results": [find_result("https://default.test")]}

    async def fake_inspect(body):
        calls.append(("inspect", body))
        return {"outline": outline("s1"), "warnings": []}

    async def fake_open(body):
        calls.append(("open", body))
        return opened("s1", "default text", date="2024-08-09")

    monkeypatch.setattr(server, "do_find", fake_find)
    monkeypatch.setattr(server, "do_inspect", fake_inspect)
    monkeypatch.setattr(server, "do_open", fake_open)

    evidence = asyncio.run(research.research("topic"))

    assert len(evidence) == 1
    assert evidence[0]["text"] == "default text"
    assert calls == [
        ("find", {"query": "topic"}),
        ("inspect", {"url": "https://default.test", "query": "topic"}),
        ("open", {"url": "https://default.test", "slice_id": "s1"}),
    ]


def test_research_runs_inside_application_lifespan_with_injected_fakes(monkeypatch):
    class DummyFetcher:
        def __init__(self):
            self.closed = False

        async def close(self):
            self.closed = True

    async def no_warm_up():
        return None

    monkeypatch.setattr(server, "Fetcher", DummyFetcher)
    monkeypatch.setattr(server, "warm_up", no_warm_up)
    seen = {}

    async def fake_find(body):
        seen["fetcher"] = server.app.state.fetcher
        return {"results": [find_result("https://lifespan.test")]}

    async def fake_inspect(body):
        return {"outline": outline("s1"), "warnings": []}

    async def fake_open(body):
        return opened("s1", "lifespan text", date="2024-08-09")

    async def scenario():
        async with server.app.router.lifespan_context(server.app):
            assert isinstance(server.app.state.fetcher, DummyFetcher)
            evidence = await research.research(
                "topic",
                find_fn=fake_find,
                inspect_fn=fake_inspect,
                open_fn=fake_open,
            )
            assert not server.app.state.fetcher.closed
            return evidence

    evidence = asyncio.run(scenario())

    assert len(evidence) == 1
    assert evidence[0]["text"] == "lifespan text"
    assert isinstance(seen["fetcher"], DummyFetcher)
    assert seen["fetcher"].closed


@pytest.mark.parametrize("topic", ["", "   ", None, 123])
def test_blank_or_invalid_topic_returns_empty_without_calling_find(topic):
    evidence = asyncio.run(
        research.research(
            topic,
            find_fn=unexpected,
            inspect_fn=unexpected,
            open_fn=unexpected,
        )
    )

    assert evidence == []


# ---------------------------------------------------------------------------
# Stage metrics
# ---------------------------------------------------------------------------


def _metric_records(caplog):
    return [
        json.loads(record.getMessage())
        for record in caplog.records
        if record.name == metrics.LOGGER_NAME
    ]


def test_stage_metrics_record_tiffin_calls_without_content(caplog):
    caplog.set_level(logging.INFO, logger=metrics.LOGGER_NAME)

    async def fake_find(body):
        return {"results": [find_result("https://a.test/one")]}

    async def fake_inspect(body):
        return {"outline": outline("s1"), "warnings": []}

    async def fake_open(body):
        return opened("s1", "First slice text.")

    evidence = asyncio.run(
        research.research(
            "rodent traps",
            find_fn=fake_find,
            inspect_fn=fake_inspect,
            open_fn=fake_open,
        )
    )
    assert evidence

    records = _metric_records(caplog)
    # One record per stage, in call order, then the whole research stage.
    assert [record["stage"] for record in records] == [
        "find",
        "inspect",
        "open",
        "research",
    ]
    for record in records:
        assert record["status"] == "ok"
        assert isinstance(record["duration_ms"], int)
        assert record["duration_ms"] >= 0
        assert set(record) <= set(metrics._ALLOWED_FIELDS) | {"ts"}
    assert records[-1]["count"] == 1

    serialized = json.dumps(records)
    assert "rodent traps" not in serialized
    assert "https://a.test" not in serialized
    assert "First slice text" not in serialized


def test_stage_metrics_record_timeout_status_for_failed_calls(caplog):
    caplog.set_level(logging.INFO, logger=metrics.LOGGER_NAME)

    async def timing_out_find(body):
        raise asyncio.TimeoutError()

    evidence = asyncio.run(
        research.research(
            "rodent traps",
            find_fn=timing_out_find,
            inspect_fn=unexpected,
            open_fn=unexpected,
        )
    )

    assert evidence == []
    records = _metric_records(caplog)
    assert [record["stage"] for record in records] == ["find", "research"]
    assert records[0]["status"] == "timeout"
    assert records[1]["status"] == "no_evidence"
    assert records[1]["count"] == 0
    assert "rodent traps" not in json.dumps(records)


# ---------------------------------------------------------------------------
# Phase 2B: total deadline propagation and partial evidence preservation
# ---------------------------------------------------------------------------


class _FakeClock:
    def __init__(self, start=1000.0):
        self.now = start

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


def _install_clock(monkeypatch):
    clock = _FakeClock()
    monkeypatch.setattr(time, "perf_counter", clock)
    return clock


def test_deadline_before_find_raises_without_calling_any_operation(
    monkeypatch, caplog
):
    caplog.set_level(logging.INFO, logger=metrics.LOGGER_NAME)
    clock = _install_clock(monkeypatch)

    def any_call(body):
        raise AssertionError("no operation should start after the deadline")

    with pytest.raises(deadline.PipelineDeadlineExhausted) as excinfo:
        asyncio.run(
            research.research(
                "topic",
                find_fn=any_call,
                inspect_fn=any_call,
                open_fn=any_call,
                deadline_at=clock.now - 1.0,
            )
        )

    assert excinfo.value.stage == "find"
    assert excinfo.value.evidence == []
    records = _metric_records(caplog)
    assert [r["stage"] for r in records] == ["find", "research"]
    assert [r["status"] for r in records] == [
        "deadline_exhausted",
        "deadline_exhausted",
    ]
    assert "topic" not in json.dumps(records)


def test_deadline_during_find_raises_instead_of_returning_empty(monkeypatch):
    clock = _install_clock(monkeypatch)

    async def slow_find(body):
        clock.advance(6.0)
        return {"results": []}

    async def must_not_run(body):
        raise AssertionError("inspect/open must not run after deadline exhaustion")

    with pytest.raises(deadline.PipelineDeadlineExhausted) as excinfo:
        asyncio.run(
            research.research(
                "topic",
                find_fn=slow_find,
                inspect_fn=must_not_run,
                open_fn=must_not_run,
                deadline_at=clock.now + 5.0,
            )
        )

    assert excinfo.value.stage == "find"
    assert excinfo.value.evidence == []


def test_deadline_during_inspect_preserves_opened_evidence(monkeypatch):
    clock = _install_clock(monkeypatch)
    open_calls = []

    async def fake_find(body):
        return {
            "results": [
                find_result("https://a.test/one", title="Page A"),
                find_result("https://b.test/two", title="Page B"),
            ]
        }

    async def fake_inspect(body):
        if body["url"] == "https://a.test/one":
            return {"outline": outline("s1"), "warnings": []}
        clock.advance(6.0)
        return {"outline": outline("s1"), "warnings": []}

    async def fake_open(body):
        open_calls.append((body["url"], body["slice_id"]))
        return opened(body["slice_id"], f"{body['url']} text")

    with pytest.raises(deadline.PipelineDeadlineExhausted) as excinfo:
        asyncio.run(
            research.research(
                "topic",
                find_fn=fake_find,
                inspect_fn=fake_inspect,
                open_fn=fake_open,
                deadline_at=clock.now + 5.0,
            )
        )

    assert excinfo.value.stage == "inspect"
    assert [item["id"] for item in excinfo.value.evidence] == ["e1"]
    assert excinfo.value.evidence[0]["url"] == "https://a.test/one"
    assert excinfo.value.evidence[0]["text"] == "https://a.test/one text"
    assert open_calls == [("https://a.test/one", "s1")]


def test_deadline_during_open_preserves_prior_evidence(monkeypatch):
    clock = _install_clock(monkeypatch)
    open_calls = []

    async def fake_find(body):
        return {"results": [find_result("https://a.test/one")]}

    async def fake_inspect(body):
        return {"outline": outline("s1", "s2", "s3"), "warnings": []}

    async def fake_open(body):
        open_calls.append(body["slice_id"])
        if body["slice_id"] == "s1":
            return opened("s1", "First slice text.")
        clock.advance(6.0)
        return opened(body["slice_id"], "Late slice text.")

    with pytest.raises(deadline.PipelineDeadlineExhausted) as excinfo:
        asyncio.run(
            research.research(
                "topic",
                find_fn=fake_find,
                inspect_fn=fake_inspect,
                open_fn=fake_open,
                deadline_at=clock.now + 5.0,
            )
        )

    assert excinfo.value.stage == "open"
    assert [item["id"] for item in excinfo.value.evidence] == ["e1"]
    assert [item["text"] for item in excinfo.value.evidence] == [
        "First slice text."
    ]
    assert open_calls == ["s1", "s2"]


def test_timeout_error_inside_operation_is_not_deadline_exhaustion(
    monkeypatch, caplog
):
    caplog.set_level(logging.INFO, logger=metrics.LOGGER_NAME)
    clock = _install_clock(monkeypatch)

    async def raising_timeout(body):
        raise TimeoutError("raised inside the operation")

    evidence = asyncio.run(
        research.research(
            "topic",
            find_fn=raising_timeout,
            inspect_fn=unexpected,
            open_fn=unexpected,
            find_timeout=10.0,
            deadline_at=clock.now + 0.05,
        )
    )

    assert evidence == []
    records = _metric_records(caplog)
    assert [r["stage"] for r in records] == ["find", "research"]
    assert records[0]["status"] == "timeout"
    assert records[1]["status"] == "no_evidence"


def test_ordinary_find_timeout_remains_timeout_with_deadline_active(
    monkeypatch, caplog
):
    caplog.set_level(logging.INFO, logger=metrics.LOGGER_NAME)
    clock = _install_clock(monkeypatch)

    async def hanging_find(body):
        await asyncio.Event().wait()

    evidence = asyncio.run(
        research.research(
            "topic",
            find_fn=hanging_find,
            inspect_fn=unexpected,
            open_fn=unexpected,
            find_timeout=0.01,
            deadline_at=clock.now + 10.0,
        )
    )

    assert evidence == []
    records = _metric_records(caplog)
    assert records[0]["status"] == "timeout"
    assert records[1]["status"] == "no_evidence"


def test_deadline_caps_find_timeout_to_remaining_budget(monkeypatch):
    clock = _install_clock(monkeypatch)
    started = {}

    async def hanging_find(body):
        started["elapsed_at_timeout"] = time.perf_counter()
        await asyncio.Event().wait()

    with pytest.raises(deadline.PipelineDeadlineExhausted) as excinfo:
        asyncio.run(
            research.research(
                "topic",
                find_fn=hanging_find,
                inspect_fn=unexpected,
                open_fn=unexpected,
                find_timeout=10.0,
                deadline_at=clock.now + 0.02,
            )
        )

    assert excinfo.value.stage == "find"
    assert excinfo.value.evidence == []


def test_research_without_deadline_keeps_existing_behaviour():
    async def fake_find(body):
        return {"results": [find_result("https://a.test/one")]}

    async def fake_inspect(body):
        return {"outline": outline("s1"), "warnings": []}

    async def fake_open(body):
        return opened("s1", "First slice text.")

    evidence = asyncio.run(
        research.research(
            "topic",
            find_fn=fake_find,
            inspect_fn=fake_inspect,
            open_fn=fake_open,
        )
    )

    assert [item["id"] for item in evidence] == ["e1"]


def test_deadline_between_inspect_and_open_skips_open_without_evidence(
    monkeypatch, caplog
):
    caplog.set_level(logging.INFO, logger=metrics.LOGGER_NAME)
    clock = _install_clock(monkeypatch)
    original_slice_ids = research._slice_ids
    advanced = {"done": False}
    open_calls = []

    def advancing_slice_ids(outline_value):
        if not advanced["done"]:
            advanced["done"] = True
            clock.advance(6.0)
        return original_slice_ids(outline_value)

    monkeypatch.setattr(research, "_slice_ids", advancing_slice_ids)

    async def fake_find(body):
        return {"results": [find_result("https://a.test/one")]}

    async def fake_inspect(body):
        return {"outline": outline("s1"), "warnings": []}

    async def spy_open(body):
        open_calls.append(body)
        return opened("s1", "Late slice text.")

    with pytest.raises(deadline.PipelineDeadlineExhausted) as excinfo:
        asyncio.run(
            research.research(
                "topic",
                find_fn=fake_find,
                inspect_fn=fake_inspect,
                open_fn=spy_open,
                deadline_at=clock.now + 5.0,
            )
        )

    assert excinfo.value.stage == "open"
    assert excinfo.value.evidence == []
    assert open_calls == []
    records = _metric_records(caplog)
    assert [(r["stage"], r["status"]) for r in records] == [
        ("find", "ok"),
        ("inspect", "ok"),
        ("open", "deadline_exhausted"),
        ("research", "deadline_exhausted"),
    ]


def test_external_cancellation_propagates_without_deadline_metrics(caplog):
    caplog.set_level(logging.INFO, logger=metrics.LOGGER_NAME)

    async def run():
        entered = asyncio.Event()

        async def hanging_find(body):
            entered.set()
            await asyncio.Event().wait()

        task = asyncio.create_task(
            research.research(
                "topic",
                find_fn=hanging_find,
                inspect_fn=unexpected,
                open_fn=unexpected,
                deadline_at=time.perf_counter() + 60.0,
            )
        )
        await entered.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(run())
    records = _metric_records(caplog)
    assert records == [] or all(
        r["status"] != "deadline_exhausted" for r in records
    )


def test_deadline_cancels_hanging_find_as_deadline_exhaustion(caplog):
    caplog.set_level(logging.INFO, logger=metrics.LOGGER_NAME)

    async def hanging_find(body):
        await asyncio.Event().wait()

    with pytest.raises(deadline.PipelineDeadlineExhausted) as excinfo:
        asyncio.run(
            research.research(
                "topic",
                find_fn=hanging_find,
                inspect_fn=unexpected,
                open_fn=unexpected,
                find_timeout=10.0,
                deadline_at=time.perf_counter() + 0.03,
            )
        )

    assert excinfo.value.stage == "find"
    records = _metric_records(caplog)
    assert [(r["stage"], r["status"]) for r in records] == [
        ("find", "deadline_exhausted"),
        ("research", "deadline_exhausted"),
    ]
    assert "topic" not in json.dumps(records)


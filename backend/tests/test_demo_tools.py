"""Demo launcher and reviewer helper: loopback-only, human-in-the-loop for approvals, least-privilege roles, dev auth confined
to the isolated demo container. The HTTP layer is faked; nothing here touches a database or a network."""
import importlib.util
import io
import json
import os
import subprocess
import urllib.error
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location("review", ROOT / "scripts" / "demo" / "review.py")
review = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(review)


class Tty(io.StringIO):
    def isatty(self):
        return True


class FakeResponse:
    def __init__(self, payload):
        self._p = json.dumps(payload).encode()

    def read(self):
        return self._p

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


@pytest.fixture
def calls(monkeypatch):
    seen = []
    routes = {}

    def fake_urlopen(req, timeout=0):
        seen.append({"method": req.get_method(), "path": req.full_url.split("/api/v1", 1)[1],
                     "headers": {k.lower(): v for k, v in req.header_items()}, "body": json.loads(req.data) if req.data else None})
        key = (req.get_method(), seen[-1]["path"])
        if key not in routes:
            raise urllib.error.HTTPError(req.full_url, 404, "nf", {}, io.BytesIO(b'{"code":"NOT_FOUND","error":"no route"}'))
        return FakeResponse(routes[key])

    monkeypatch.setattr(review.urllib.request, "urlopen", fake_urlopen)
    seen_routes = routes
    return seen, seen_routes


# ---------------------------------------------------------------------------------------- guards
@pytest.mark.parametrize("api", ["http://127.0.0.1:8099", "http://localhost:8100/", "http://[::1]:9000"])
def test_loopback_apis_are_accepted(api):
    assert review.require_loopback(api)


@pytest.mark.parametrize("api", ["https://127.0.0.1:8099", "http://evil.example:8099", "http://10.0.0.5:8099", "http://127.0.0.1.evil.example:8099",
                                 "http://127.0.0.1", "http://user@127.0.0.1:8099"])
def test_remote_or_odd_hosts_are_refused(api):
    with pytest.raises(review.ReviewError):
        review.require_loopback(api)


def test_confirmation_needs_a_terminal_and_the_exact_word(monkeypatch):
    with pytest.raises(review.ReviewError, match="person at a terminal"):
        review.confirm("APPROVE", "x", stdin=io.StringIO(""))                       # not a tty: scripts and agents are refused
    monkeypatch.setattr("builtins.input", lambda prompt="": "approve")
    with pytest.raises(review.ReviewError, match="cancelled"):
        review.confirm("APPROVE", "x", stdin=Tty())                                    # case-sensitive, exact
    monkeypatch.setattr("builtins.input", lambda prompt="": "APPROVE")
    review.confirm("APPROVE", "x", stdin=Tty())


def test_marker_and_claim_scanners():
    assert review.find_markers({"a": "[TO CONFIRM] x", "b": ["[TO CONFIRM] y", {"c": "ok"}], "d": 3}) == 2
    assert review.strip_markers({"a": "[TO CONFIRM] x", "b": ["[TO CONFIRM] y"]}) == {"a": "x", "b": ["y"]}
    flags = review.flag_claims('Domino\'s grew 40% to $1.2M across 43 markets. "Evolutyz cut our testing time from weeks to days with automation." '
                               "Award Winning partner. 38 AI systems in production.")
    assert {"client name", "percentage", "money figure", "scale figure", "testimonial / quote", "superlative / award", "company statistic"} <= set(flags)
    assert review.flag_claims("We build software with care.") == {}


# ---------------------------------------------------------------------------------------- least privilege + identity
def test_each_action_sends_only_the_role_it_needs(calls, monkeypatch):
    seen, routes = calls
    routes[("POST", "/brand/constitutions")] = {"id": "c1", "scope": "corporate", "status": "DRAFT", "version_number": 1}
    f = Path(os.environ.get("TMPDIR", "/tmp")) / "demo_tools_c.json"
    f.write_text(json.dumps({"scope": "corporate", "rules": {"x": "[TO CONFIRM] a"}}))
    review.main(["constitution", "load", str(f), "--as", "alice"])
    assert seen[0]["headers"]["x-dev-roles"] == "brand_editor" and seen[0]["headers"]["x-dev-user-id"] == "alice"
    f.unlink()


def test_an_identity_is_mandatory_for_writes(calls, capsys):
    assert review.main(["docs", "approve", "d1", "--comment", "ok"]) == 1
    assert "--as" in capsys.readouterr().err and calls[0] == []


def test_submit_is_blocked_while_markers_remain_and_goes_through_when_clean(calls):
    seen, routes = calls
    routes[("GET", "/brand/constitutions/c1")] = {"id": "c1", "title": "T", "scope": "corporate", "status": "DRAFT", "rules": {"a": "[TO CONFIRM] x"}}
    assert review.main(["constitution", "submit", "c1", "--as", "alice"]) == 1
    assert not [c for c in seen if c["method"] == "POST"]                              # nothing was submitted
    routes[("GET", "/brand/constitutions/c1")]["rules"] = {"a": "confirmed"}
    routes[("POST", "/brand/constitutions/c1/submit")] = {"status": "IN_REVIEW"}
    assert review.main(["constitution", "submit", "c1", "--as", "alice"]) == 0


def test_approvals_and_permissions_never_run_without_a_person_at_a_terminal(calls, capsys):
    seen, routes = calls
    routes[("GET", "/brand/constitutions/c1")] = {"id": "c1", "title": "T", "scope": "corporate", "status": "IN_REVIEW", "rules": {}}
    routes[("GET", "/knowledge/documents/d1")] = {"id": "d1", "title": "Doc", "source_url": "https://x", "approval_status": "PENDING", "usage_permission": "UNDETERMINED"}
    routes[("GET", "/knowledge/documents/d1/chunks")] = [{"content": "text"}]
    for argv in (["constitution", "approve", "c1", "--as", "rita", "--comment", "ok"],
                 ["docs", "approve", "d1", "--as", "rhea", "--comment", "ok"],
                 ["docs", "permit", "d1", "EXTERNAL_MARKETING_OK", "--as", "rhea", "--note", "n"]):
        assert review.main(argv) == 1                                                   # pytest stdin is not a tty
    assert "person at a terminal" in capsys.readouterr().err
    assert not [c for c in seen if c["method"] == "POST"]                              # no write ever reached the API


def test_with_a_person_and_the_right_word_the_write_is_sent_with_the_right_role(calls, monkeypatch):
    seen, routes = calls
    routes[("GET", "/knowledge/documents/d1")] = {"id": "d1", "title": "Doc", "source_url": "https://x", "approval_status": "PENDING", "usage_permission": "UNDETERMINED"}
    routes[("GET", "/knowledge/documents/d1/chunks")] = [{"content": "plain text"}]
    routes[("POST", "/knowledge/documents/d1/usage-permission")] = {"usage_permission": "EXTERNAL_MARKETING_OK", "approval_status": "APPROVED"}
    monkeypatch.setattr(review.sys, "stdin", Tty())
    monkeypatch.setattr("builtins.input", lambda prompt="": "EXTERNAL_MARKETING_OK")
    assert review.main(["docs", "permit", "d1", "EXTERNAL_MARKETING_OK", "--as", "rhea", "--note", "reviewed"]) == 0
    post = [c for c in seen if c["method"] == "POST"][0]
    assert post["headers"]["x-dev-roles"] == "knowledge_reviewer" and post["headers"]["x-dev-user-id"] == "rhea"
    assert post["body"] == {"usage_permission": "EXTERNAL_MARKETING_OK", "note": "reviewed"}


def test_server_refusals_are_shown_not_hidden(calls, monkeypatch, capsys):
    seen, routes = calls
    routes[("GET", "/knowledge/documents/d1")] = {"id": "d1", "title": "Doc", "source_url": "u", "approval_status": "PENDING"}
    monkeypatch.setattr(review.sys, "stdin", Tty())
    monkeypatch.setattr("builtins.input", lambda prompt="": "APPROVE")
    assert review.main(["docs", "approve", "d1", "--as", "rhea", "--comment", "x"]) == 1      # POST has no route -> 404
    assert "NOT_FOUND" in capsys.readouterr().err


def test_strip_markers_never_overwrites_the_draft_and_needs_a_person(tmp_path, monkeypatch, capsys):
    f = tmp_path / "draft.json"; f.write_text(json.dumps({"a": "[TO CONFIRM] x"}))
    assert review.main(["constitution", "strip-markers", str(f), "--out", str(f), "--as", "d"]) == 1
    assert review.main(["constitution", "strip-markers", str(f), "--out", str(tmp_path / "o.json"), "--as", "d"]) == 1    # not a tty
    monkeypatch.setattr(review.sys, "stdin", Tty()); monkeypatch.setattr("builtins.input", lambda prompt="": "CONFIRMED")
    assert review.main(["constitution", "strip-markers", str(f), "--out", str(tmp_path / "o.json"), "--as", "d"]) == 0
    assert json.loads((tmp_path / "o.json").read_text()) == {"a": "x"} and "[TO CONFIRM]" in f.read_text()


def test_candidate_detection_matches_only_the_five_pages():
    urls = {"https://www.evolutyz.com/": True, "https://www.evolutyz.com/our-story/": True, "https://www.evolutyz.com/services/quality-engineering": True,
            "https://www.evolutyz.com/case-studies/dominos-platform": False, "https://www.evolutyz.com/careers": False}
    for url, expected in urls.items():
        assert review.is_candidate({"source_url": url}) is expected


# ---------------------------------------------------------------------------------------- launcher
def test_launcher_is_valid_shell_and_confines_dev_auth_to_the_isolated_loopback_container():
    script = (ROOT / "scripts" / "demo" / "demo.sh").read_text()
    assert subprocess.run(["bash", "-n", str(ROOT / "scripts" / "demo" / "demo.sh")]).returncode == 0
    assert script.count("DEV_AUTH_ENABLED=true") == 1 and '--name "${API_NAME}"' in script and "--no-deps" in script
    assert '127.0.0.1:${API_PORT}:8000' in script and "-H 127.0.0.1" in script                  # API and web bind to loopback only
    assert "live_backend_rejects_dev_headers" in script and "refusing to continue" in script   # proves the normal backend is untouched
    for forbidden in ("compose.sh\" up", "compose.sh up", "restart evolutyz-backend", "docker rm", "docker compose down", "prune"):
        assert forbidden not in script


def test_dev_auth_is_off_by_default_in_the_compose_file_and_in_settings():
    compose = yaml.safe_load((ROOT / "docker-compose.yml").read_text())["services"]
    env = dict(i.split("=", 1) for i in compose["backend"]["environment"])
    assert env["DEV_AUTH_ENABLED"] == "${DEV_AUTH_ENABLED:-false}"
    from app.core.config import Settings
    assert Settings.model_fields["DEV_AUTH_ENABLED"].default is False

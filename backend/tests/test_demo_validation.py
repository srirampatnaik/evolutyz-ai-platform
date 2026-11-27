"""Preflight and the controlled real-generation script: no provider is ever called here (a fake API stands in), and the guards that
protect spending (typed SPEND at a terminal, readiness first, cost cap, approve nothing) are verified."""
import importlib.util
import io
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


def load(name):
    spec = importlib.util.spec_from_file_location(f"{name}_t", ROOT / "scripts" / "demo" / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


rv, pf = load("real_validation"), load("preflight")


class Tty(io.StringIO):
    def isatty(self):
        return True


def good_draft(**over):
    d = {"id": "d1", "status": "DRAFT", "reviewer_id": None,
         "body_markdown": "# Title\n\nIntro.\n\n## One\n\ntext\n\n## Two\n\ntext\n\n## Three\n\ntext\n\n## Conclusion\n\nTalk to us.",
         "citations": [{"source_url": "https://www.evolutyz.com/services/quality-engineering"}], "claims": [{"text": "x", "evidence": ["c"]}],
         "warnings": [], "image_suggestions": [{"prompt": "p"}],
         "generation_meta": {"usage": {"calls": 2, "input_tokens": 7000, "output_tokens": 3000}, "history": []}}
    d.update(over)
    return d


def ready(**over):
    r = {"can_generate": True, "can_generate_images": True, "blockers": [], "text_model": {"provider": "anthropic", "model": "claude-sonnet-5-5", "configured": True},
         "image_model": {"provider": "openai", "model": "gpt-image-2.5-flare", "configured": True}, "constitution": {"approved": True, "version": 1},
         "evidence": {"approved_documents": 6, "approved_chunks": 27}}
    r.update(over)
    return r


def verdicts(draft, seconds=30):
    return {n: ok for n, ok, _ in rv.evaluate(draft, seconds)}


def test_a_good_draft_passes_every_condition():
    assert all(verdicts(good_draft()).values())


@pytest.mark.parametrize("change,failing", [
    ({"body_markdown": "# T\n\nIntro only."}, "complete article"),
    ({"body_markdown": good_draft()["body_markdown"] + "\n\nDomino's grew with us."}, "no client names"),
    ({"body_markdown": good_draft()["body_markdown"] + "\n\nOur Award Winning team."}, "no blocked statistics"),
    ({"citations": [{"source_url": "https://example.com/x"}]}, "at least one citation"),
    ({"citations": []}, "at least one citation"),
    ({"claims": []}, "claims are tied"),
    ({"warnings": [{"type": "UNGROUNDED_CLAIM", "claim": "x"}]}, "no serious content warnings"),
    ({"generation_meta": {"usage": {}}}, "real token use"),
    ({"status": "APPROVED", "reviewer_id": "x"}, "saved as DRAFT"),
])
def test_each_pass_condition_can_fail(change, failing):
    res = verdicts(good_draft(**change))
    assert any(not ok for name, ok in res.items() if name.startswith(failing)), res


def test_slow_generation_fails_the_time_condition():
    assert not verdicts(good_draft(), seconds=300)["finished in a reasonable time (<= 120 s)"]


def test_cost_is_computed_from_recorded_tokens():
    assert rv.cost({"input_tokens": 7000, "output_tokens": 3000}, 2.0, 10.0) == pytest.approx(0.044)


class FakeApi:
    def __init__(self, rd=None, draft=None, regen=None):
        self.calls, self.rd, self.draft = [], rd or ready(), draft or good_draft()
        self.regen = regen or good_draft(generation_meta={"usage": {"calls": 3, "input_tokens": 10000, "output_tokens": 4000}, "history": [{"by": "u"}]})
        self.base, self.user, self.role = "http://127.0.0.1:8099", "erin", "content_editor"

    def call(self, method, path, body=None):
        self.calls.append((method, path))
        if path == "/blog/readiness":
            return self.rd
        if path == "/blog/drafts" and method == "POST":
            return self.draft
        if path.endswith("/regenerate"):
            return self.regen
        if "/images/" in path and path.endswith("/generate"):
            return {"image_suggestions": [{"asset": {"provider": "openai", "model": "gpt-image-2.5-flare", "bytes": 10}}]}
        raise AssertionError(f"unexpected call {method} {path}")


@pytest.fixture
def api(monkeypatch, tmp_path):
    a = FakeApi()
    monkeypatch.setattr(rv.review, "Api", lambda *x, **k: a)
    monkeypatch.setattr(rv, "STATE", tmp_path)
    return a


def test_it_refuses_without_a_person_an_identity_or_readiness_and_spends_nothing(api, capsys):
    assert rv.main([]) == 1 and "--as" in capsys.readouterr().err                                      # no identity
    assert rv.main(["--as", "erin"], stdin=io.StringIO("")) == 1 and "person at a terminal" in capsys.readouterr().err
    assert not [c for c in api.calls if c[0] == "POST"]                                                   # nothing was sent
    api.rd = ready(can_generate=False, blockers=[{"code": "LLM_NOT_CONFIGURED", "message": "The writing model is not configured."}])
    assert rv.main(["--as", "erin"], stdin=Tty()) == 1 and "not ready" in capsys.readouterr().err
    assert not [c for c in api.calls if c[0] == "POST"]
    api.rd = ready(can_generate_images=False)
    assert rv.main(["--as", "erin", "--with-image"], stdin=Tty()) == 1
    assert not [c for c in api.calls if c[0] == "POST"]


def test_the_word_must_be_typed_exactly(api, monkeypatch, capsys):
    monkeypatch.setattr("builtins.input", lambda p="": "spend")
    assert rv.main(["--as", "erin"], stdin=Tty()) == 1 and "cancelled" in capsys.readouterr().err
    assert not [c for c in api.calls if c[0] == "POST"]


def test_a_confirmed_run_makes_exactly_the_planned_calls_approves_nothing_and_writes_a_report(api, monkeypatch, tmp_path, capsys):
    monkeypatch.setattr("builtins.input", lambda p="": "SPEND")
    assert rv.main(["--as", "erin"], stdin=Tty()) == 0
    posts = [c for c in api.calls if c[0] == "POST"]
    assert posts == [("POST", "/blog/drafts"), ("POST", "/blog/drafts/d1/regenerate")]                    # 1 draft + 1 regeneration
    assert not any("review" in p or "approve" in p for _, p in api.calls)
    out = capsys.readouterr().out
    assert "awaiting human review" in out and "Report (no secrets)" in out
    report = json.loads(next(tmp_path.glob("validation-*.json")).read_text())
    assert report["steps"]["draft"]["usage"]["input_tokens"] == 7000 and "key" not in json.dumps(report).lower().replace("keyword", "")


def test_a_failing_condition_gives_a_failing_exit_code(api, monkeypatch):
    monkeypatch.setattr("builtins.input", lambda p="": "SPEND")
    api.draft = good_draft(body_markdown=good_draft()["body_markdown"] + " Mastercard uses it.")
    assert rv.main(["--as", "erin"], stdin=Tty()) == 1


def test_the_cost_cap_stops_before_any_further_spend(api, monkeypatch, capsys):
    monkeypatch.setattr("builtins.input", lambda p="": "SPEND")
    assert rv.main(["--as", "erin", "--max-usd", "0.001"], stdin=Tty()) == 1 and "stopped" in capsys.readouterr().err
    assert [c for c in api.calls if c[0] == "POST"] == [("POST", "/blog/drafts")]                          # no regeneration was attempted


def test_preflight_reports_each_missing_piece(monkeypatch, capsys):
    class A:
        def __init__(self, rd): self.rd = rd
        def call(self, m, p, b=None): return self.rd

    monkeypatch.setattr(pf, "live_rejects_dev_headers", lambda port=8005: True)
    unready = ready(can_generate=False, constitution={"approved": False, "version": None}, evidence={"approved_documents": 0, "approved_chunks": 0},
                    text_model={"provider": "anthropic", "model": "claude-sonnet-5-5", "configured": False},
                    image_model={"provider": "openai", "model": "gpt-image-2.5-flare", "configured": False},
                    blockers=[{"code": "NO_APPROVED_CONSTITUTION", "message": "m"}])
    monkeypatch.setattr(pf.review, "Api", lambda *a, **k: A(unready))
    assert pf.run("http://127.0.0.1:8099", False) == 1
    out = capsys.readouterr().out
    assert sum(1 for l in out.splitlines() if l.startswith("FAIL")) == 4 and "NOT ready" in out
    monkeypatch.setattr(pf.review, "Api", lambda *a, **k: A(ready()))
    assert pf.run("http://127.0.0.1:8099", False) == 0 and "READY" in capsys.readouterr().out


def test_preflight_fails_if_the_normal_backend_accepts_dev_headers_or_the_wrong_provider_is_selected(monkeypatch, capsys):
    class A:
        def call(self, m, p, b=None): return ready(text_model={"provider": "openrouter", "model": "x", "configured": True})

    monkeypatch.setattr(pf, "live_rejects_dev_headers", lambda port=8005: False)
    monkeypatch.setattr(pf.review, "Api", lambda *a, **k: A())
    assert pf.run("http://127.0.0.1:8099", False) == 1
    out = capsys.readouterr().out
    assert "FAIL  normal backend rejects development headers" in out and "FAIL  expected providers selected" in out


def test_preflight_only_talks_to_loopback():
    with pytest.raises(Exception):
        pf.main(["--api", "http://example.com:8099"])


def test_the_confirmation_states_the_real_call_bounds_including_repairs_and_retries(api, monkeypatch, capsys):
    shown = []
    monkeypatch.setattr(rv.review, "confirm", lambda word, what, stdin=None: shown.append((word, what)) or (_ for _ in ()).throw(rv.review.ReviewError("stop")))
    rv.main(["--as", "erin", "--with-image"], stdin=Tty())
    word, text = shown[0]
    assert word == "SPEND" and "up to 6" in text and "repair" in text and "retries" in text and "1 image" in text and "LLM_MAX_RETRIES=0" in text
    assert "exactly" not in text.lower()


def test_the_cap_is_checked_again_after_the_regeneration_before_any_image(api, monkeypatch, capsys):
    monkeypatch.setattr("builtins.input", lambda p="": "SPEND")
    # draft is cheap, the regeneration pushes the cumulative recorded usage over the cap
    api.regen = good_draft(generation_meta={"usage": {"calls": 5, "input_tokens": 90000, "output_tokens": 40000}, "history": [{"by": "u"}]})
    assert rv.main(["--as", "erin", "--with-image", "--max-usd", "0.50"], stdin=Tty()) == 1
    assert "before the image" in capsys.readouterr().err
    assert not any("/images/" in p for _, p in api.calls)                                                  # no image was requested


def test_with_budget_left_the_image_is_requested_once(api, monkeypatch):
    monkeypatch.setattr("builtins.input", lambda p="": "SPEND")
    monkeypatch.setattr(rv, "urllib_get_bytes", lambda a, p: b"\x89PNG\r\n\x1a\n")
    rv.main(["--as", "erin", "--with-image"], stdin=Tty())
    assert [p for _, p in api.calls if "/images/" in p] == ["/blog/drafts/d1/images/0/generate"]


def test_the_demo_launcher_defaults_to_one_sdk_retry_for_a_predictable_ceiling():
    assert "LLM_MAX_RETRIES=${DEMO_LLM_MAX_RETRIES:-1}" in (ROOT / "scripts" / "demo" / "demo.sh").read_text()

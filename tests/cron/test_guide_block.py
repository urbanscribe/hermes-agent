"""Mend 10 (2026-12-28): the guide a scheduled job needs is read live by code and put at the top of its first message."""
import json

from cron import guide_block, scheduler_prompt


def _home(tmp_path, mapping):
    (tmp_path / "cron").mkdir(parents=True, exist_ok=True)
    (tmp_path / "cron" / "guides.json").write_text(json.dumps(mapping))
    return tmp_path


def test_unlisted_job_gets_nothing(tmp_path):
    home = _home(tmp_path, {"research-block": ["core"]})
    assert guide_block.job_docs({"name": "mcp-health-watchdog"}, home) == []


def test_listed_job_gets_its_docs_in_order(tmp_path):
    home = _home(tmp_path, {"research-block": ["core", "reports", "bogus"]})
    assert guide_block.job_docs({"name": "research-block"}, home) == ["core", "reports"]


def test_render_ok_and_failed(monkeypatch, tmp_path):
    monkeypatch.setattr(guide_block, "_anf_server", lambda home: ("finance", "http://x", {}))
    monkeypatch.setattr(guide_block, "fetch", lambda d, home=None: (True, "PAGE " + d) if d == "core" else (False, "URLError: refused"))
    out = guide_block.render(["core", "reports"], tmp_path)
    assert out.startswith("=== THE INVESTMENT RESEARCH NORTH STAR (core): read live")
    assert "PAGE core" in out
    assert 'GUIDE NOT READ: mcp__finance__research_process_get with arguments {"doc": "reports"} could not be read' in out
    assert "URLError: refused" in out


def test_block_is_at_the_very_top_of_the_prompt(monkeypatch):
    monkeypatch.setattr(guide_block, "block_for_job", lambda job: "=== GUIDE ===\nx\n=== END ===\n\n")
    p = scheduler_prompt._build_job_prompt({"id": "j1", "name": "thesis-watch", "prompt": "Do the watch."})
    assert p.startswith("=== GUIDE ===")
    assert "Do the watch." in p


def test_no_guide_leaves_prompt_unchanged(monkeypatch):
    monkeypatch.setattr(guide_block, "block_for_job", lambda job: "")
    p = scheduler_prompt._build_job_prompt({"id": "j1", "name": "x", "prompt": "Do it."})
    assert not p.startswith("===") and "Do it." in p


def test_block_for_job_never_raises(monkeypatch):
    def boom(job):
        raise RuntimeError("x")
    monkeypatch.setattr(guide_block, "job_docs", boom)
    assert guide_block.block_for_job({"name": "a"}) == ""

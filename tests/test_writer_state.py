import json
import subprocess

from akhbar import writer
from akhbar.news.select import Story
from akhbar.state import apply_update, empty_state, load_state, save_state
from test_news import item

CFG = {"writer": {"model": "sonnet", "timeout_seconds": 10}}


def story():
    return Story(items=[item("Arsenal sign new striker", "BBC", pl_only=True,
                             summary="Arsenal have signed a striker. The fee is undisclosed. He joins on a long-term contract today.")])


def test_fallback_when_ai_disabled(monkeypatch):
    monkeypatch.setenv("AKHBAR_NO_AI", "1")
    text, used_ai = writer.write_news(story(), CFG)
    assert not used_ai
    assert text["headline"] == "Arsenal sign new striker"
    assert len(text["points"]) == 3


def test_uses_claude_structured_output(monkeypatch):
    monkeypatch.delenv("AKHBAR_NO_AI", raising=False)
    monkeypatch.setattr(writer, "_claude_path", lambda: "claude")
    seen = {}

    def fake_run(cmd, **kw):
        seen["cmd"], seen["input"] = cmd, kw["input"]
        out = {"is_error": False, "structured_output": {"headline": "H", "points": ["a", "b"], "caption": "C"}}
        return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(out), stderr="")

    monkeypatch.setattr(writer.subprocess, "run", fake_run)
    text, used_ai = writer.write_news(story(), CFG)
    assert used_ai and text == {"headline": "H", "points": ["a", "b"], "caption": "C"}
    assert "--tools" in seen["cmd"] and seen["cmd"][seen["cmd"].index("--tools") + 1] == ""
    assert "Arsenal have signed a striker" in seen["input"]


def test_falls_back_when_claude_fails(monkeypatch):
    monkeypatch.delenv("AKHBAR_NO_AI", raising=False)
    monkeypatch.setattr(writer, "_claude_path", lambda: "claude")
    monkeypatch.setattr(writer.subprocess, "run", lambda cmd, **kw: subprocess.CompletedProcess(
        cmd, 1, stdout=json.dumps({"is_error": True, "result": "usage limit"}), stderr=""))
    text, used_ai = writer.write_news(story(), CFG)
    assert not used_ai and text["headline"] == "Arsenal sign new striker"


def test_finish_caption_limit():
    cap = writer.finish_caption("x" * 3000, ["#FPL"], "Source: BBC")
    assert len(cap) <= 2200


def test_state_round_trip(tmp_path):
    path = tmp_path / "s.json"
    state = empty_state()
    apply_update(state, {"news": [{"url": "u", "title": "t"}]}, {"slot": "news", "media_id": "1"})
    save_state(state, path)
    loaded = load_state(path)
    assert loaded["news"][0]["url"] == "u"
    assert loaded["posts"][0]["media_id"] == "1"

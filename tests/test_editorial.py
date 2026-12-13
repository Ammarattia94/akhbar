import json
from contextlib import nullcontext
from datetime import datetime,timedelta,timezone
from unittest.mock import Mock
import pytest
import agency_gate as gate
import agency_strategy as strategy


def mock_engine(monkeypatch,verdict):
    monkeypatch.setattr(gate,"reviewer",lambda:nullcontext(("local","test")))
    monkeypatch.setattr(gate,"frames",lambda asset: ["jpeg"])
    reply={"choices":[{"finish_reason":"stop","message":{"content":json.dumps(verdict)}}]}
    monkeypatch.setattr(gate,"http",Mock(return_value=reply))

def test_repair_then_approval(monkeypatch):
    mock_engine(monkeypatch,{"decision":"APPROVE","reason":"consistent"})
    assert gate.approve("news","  Match  \n\n\n#tag\n#tag",["x"])=="Match\n\n#tag"
    assert gate.http.call_count==1

@pytest.mark.parametrize("value",[{},{"decision":"HOLD","reason":"inconsistent"},{"decision":"APPROVE"},None])
def test_uncertain_never_publishes(monkeypatch,value):
    mock_engine(monkeypatch,value)
    with pytest.raises(gate.Hold): gate.approve("news","Final",["x"])

def test_block_spoilers(monkeypatch):
    mock_engine(monkeypatch,{"decision":"APPROVE","reason":"ok"})
    for text in ("Answer: Messi","الإجابة: ميسي","[TODO]"):
        with pytest.raises(gate.Hold): gate.approve("hakam",text,["x"])
    gate.http.assert_not_called()

def test_outage(monkeypatch):
    mock_engine(monkeypatch,{})
    gate.http.side_effect=TimeoutError()
    monkeypatch.setattr(gate.time,"sleep",lambda t:None)
    with pytest.raises(gate.Hold): gate.approve("story","",["x"])
    assert gate.http.call_count==2

def test_same_age_only():
    now=datetime.now(timezone.utc)
    posts={str(n):dict(kind="news",likes=3,comments=2,at=(now-timedelta(hours=n)).isoformat(),
                       read=now.isoformat()) for n in (12,24,35,36,49)}
    saved=strategy.remember({},posts,now)
    assert set(saved)=={"24","35"}
    posts["24"]["likes"]=500
    assert strategy.remember(saved,posts,now)["24"]["likes"]==3

def test_strategy_backoff(monkeypatch):
    rows={str(i):dict(at=str(100+i),kind="a" if i<7 else "b",likes=10 if i<7 else 25,comments=0) for i in range(14)}
    monkeypatch.setattr(strategy,"learned",lambda:rows)
    options=["a","b"]
    assert strategy.winner({},options,"key") is None
    seed=next(str(i) for i in range(100) if strategy.winner(rows,options,str(i)))
    assert strategy.prioritize(options,options,seed)==["b","a"]
    for i in range(11,14):rows[str(i)]["likes"]=1
    assert strategy.prioritize(options,options,seed)==options

def test_contradiction_blocks_even_if_marked_approved():
    with pytest.raises(gate.Hold):
        gate.check_decision({"decision":"APPROVE","reason":"The graphic says 2-1"},"Final 8-4")
    with pytest.raises(gate.Hold):
        gate.check_decision({"decision":"APPROVE","reason":"The text is inconsistent with the image"},"Final")

def test_no_fallback_after_rejection(monkeypatch):
    monkeypatch.setattr(gate,"frames",lambda asset:["jpeg"])
    monkeypatch.setattr(gate,"claude_review",Mock(side_effect=gate.Hold("reject")))
    fallback=Mock()
    monkeypatch.setattr(gate,"reviewer",fallback)
    with pytest.raises(gate.Hold): gate.approve("news","Final",["asset"])
    fallback.assert_not_called()

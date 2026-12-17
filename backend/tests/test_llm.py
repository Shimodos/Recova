"""M6: LLM-предложения поверх правил — на фейковом клиенте Anthropic (настоящий API тесты не вызывают)."""

import json
from dataclasses import dataclass, field
from datetime import timedelta
from types import SimpleNamespace

import anthropic
import pytest
from sqlmodel import Session, select

from app.config import get_settings
from app.db import get_engine
from app.models import Adjustment, Wellness
from app.planner import llm, review
from tests.test_plan_service import _today, client  # noqa: F401  (фикстура client)
from tests.test_review import MON, WED, WEEK, FakeReadiness, make_plan, ready  # noqa: F401  (фикстура ready)


@dataclass
class FakeClient:
    answers: list = field(default_factory=list)  # dict — ответ; Exception — бросить; ("refusal",) — отказ
    calls: list = field(default_factory=list)

    @property
    def beta(self):  # noqa: ANN201
        return SimpleNamespace(messages=SimpleNamespace(create=self.create))

    def create(self, **kw):  # noqa: ANN003, ANN201
        self.calls.append(kw)
        a = self.answers.pop(0)
        if isinstance(a, Exception):
            raise a
        refusal = a == ("refusal",)
        return SimpleNamespace(
            model=kw["model"], stop_reason="refusal" if refusal else "end_turn", _request_id="req_test",
            usage=SimpleNamespace(input_tokens=9000, output_tokens=700),
            content=[] if refusal else [SimpleNamespace(type="text", text=json.dumps(a, ensure_ascii=False))],
        )


@pytest.fixture
def fake(monkeypatch, data_dir):
    monkeypatch.setenv("GC_ANTHROPIC_API_KEY", "sk-ant-test")
    get_settings.cache_clear()
    f = FakeClient()
    monkeypatch.setattr(llm, "_client", lambda: f)
    return f


def _llm(s: Session) -> list[Adjustment]:
    return s.exec(select(Adjustment).where(Adjustment.source == "llm").order_by(Adjustment.id)).all()


def test_no_key_no_call(data_dir, ready):
    with Session(get_engine()) as s:
        make_plan(s, MON, WEEK)
        out = review.daily_review(s, WED)
        assert out["llm"] is None and _llm(s) == []


def test_no_change_is_logged_and_not_asked_twice(fake, ready):
    fake.answers = [{"needed": False, "reason": "Всё в норме: сон и HRV в пределах базы.", "changes": []}]
    with Session(get_engine()) as s:
        make_plan(s, MON, WEEK, coach="gentle")
        assert review.daily_review(s, WED)["llm"] == "no_change"
        assert review.daily_review(s, WED)["llm"] == "уже разобрано"
        assert len(fake.calls) == 1
        a = _llm(s)[0]
        assert a.status == "no_change" and "Всё в норме" in a.reason and a.readiness_snapshot["llm"]["input_tokens"] == 9000
    kw = fake.calls[0]
    assert kw["model"] == "claude-opus-5-5" and kw["output_config"]["format"]["type"] == "json_schema"
    assert kw["fallbacks"] == "default" and "Бережный" in kw["system"]
    snap = json.loads(kw["messages"][0]["content"].split("\n", 1)[1])
    assert snap["today"] == WED.isoformat() and len(snap["last_days"]) == 15 and snap["plan_next_7_days"]


def test_new_state_asks_again(fake, ready):
    fake.answers = [{"needed": False, "reason": "ок", "changes": []}, {"needed": False, "reason": "ок", "changes": []}]
    with Session(get_engine()) as s:
        make_plan(s, MON, WEEK)
        review.daily_review(s, WED)
        s.add(Wellness(date=WED, pain=2))  # ответ на опрос меняет вход — спрашиваем снова
        s.commit()
        review.daily_review(s, WED)
    assert len(fake.calls) == 2


def test_valid_proposal_applies_like_rules(fake, ready):
    with Session(get_engine()) as s:
        ws = make_plan(s, MON, WEEK)
        fake.answers = [{"needed": True, "reason": "HRV третий день ниже базы — темповый лучше заменить.",
                         "changes": [{"workout_id": ws[2].id, "action": "replace", "new_type": "easy", "new_km": 6, "to_date": None}]}]
        out = review.daily_review(s, WED)
        assert out["llm"] == "proposed" and out["proposed"] == 1
        a = _llm(s)[0]
        assert a.status == "proposed" and a.changes[0]["new"]["type"] == "easy" and a.changes[0]["new"]["target_distance_m"] == 6000
        review.apply_adjustment(s, a)
        s.refresh(ws[2])
        assert ws[2].type == "easy" and not ws[2].hard


@pytest.mark.parametrize("change,msg", [
    ({"action": "replace", "new_type": "easy", "new_km": 12}, "больше исходной"),  # тяжелее нельзя
    ({"action": "replace", "new_type": "long", "new_km": 8}, "в длинную"),
    ({"action": "move", "new_type": None, "new_km": None, "to_date": (MON + timedelta(days=5)).isoformat()}, "перенос"),  # рядом с длинной
    ({"action": "move", "new_type": None, "new_km": None, "to_date": (MON + timedelta(days=9)).isoformat()}, "вне текущей недели"),
])
def test_unsafe_answers_are_discarded(fake, ready, change, msg):
    with Session(get_engine()) as s:
        ws = make_plan(s, MON, WEEK)
        fake.answers = [{"needed": True, "reason": "x", "changes": [{"workout_id": ws[2].id, "new_type": None, "new_km": None, "to_date": None, **change}]}]
        assert review.daily_review(s, WED)["llm"] == "discarded"
        a = _llm(s)[0]
        assert a.status == "discarded" and msg in a.reason
        s.refresh(ws[2])
        assert ws[2].type == "tempo" and ws[2].version == 1  # план не тронут


def test_workout_already_in_rule_proposal_is_off_limits(fake, ready):
    with Session(get_engine()) as s:
        ws = make_plan(s, MON, WEEK)
        ready["r"] = FakeReadiness(index=25)  # правило уже предложит замену темпового
        fake.answers = [{"needed": True, "reason": "x", "changes": [{"workout_id": ws[2].id, "action": "replace", "new_type": "rest", "new_km": None, "to_date": None}]}]
        out = review.daily_review(s, WED)
        assert out["rules"] == ["readiness"] and out["llm"] == "discarded"
        snap = json.loads(fake.calls[0]["messages"][0]["content"].split("\n", 1)[1])
        assert snap["rule_proposals_today"][0]["changes"][0]["workout_id"] == ws[2].id


def test_refusal_and_api_error(fake, ready):
    err = anthropic.APIConnectionError.__new__(anthropic.APIConnectionError)
    fake.answers = [("refusal",), err, {"needed": False, "reason": "ок", "changes": []}]
    with Session(get_engine()) as s:
        make_plan(s, MON, WEEK)
        assert review.daily_review(s, WED)["llm"] == "discarded"
        assert "отказалась" in _llm(s)[0].reason
        s.add(Wellness(date=WED, pain=1))
        s.commit()
        assert review.daily_review(s, WED)["llm"].startswith("ошибка API")  # ключ не записан —
        assert review.daily_review(s, WED)["llm"] == "no_change"  # — следующий разбор спрашивает снова
    assert len(fake.calls) == 3


def test_today_shows_llm_note(fake, ready, client):  # noqa: F811
    t = _today()
    monday = t - timedelta(days=t.weekday())
    with Session(get_engine()) as s:
        make_plan(s, monday, [(t.weekday(), "easy", 6, "planned")])
    fake.answers = [{"needed": False, "reason": "Восстановление в норме.", "changes": []}]
    with Session(get_engine()) as s:
        review.daily_review(s, t)
    llm_state = client.get("/api/today").json()["llm"]
    assert llm_state["enabled"] and not llm_state["running"]
    assert llm_state["note"]["status"] == "no_change" and llm_state["note"]["reason"] == "Восстановление в норме."

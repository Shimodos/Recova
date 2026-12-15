"""Тренер в Telegram — на фейковом Bot API: привязка кодом, утренняя сводка, предложения с кнопками."""

from datetime import datetime, timedelta

import pytest
from sqlmodel import Session, select

from app.config import get_settings
from app.db import get_engine
from app.models import Adjustment, PlannedWorkout, SyncRun, Wellness, utcnow
from app.notify import telegram
from tests.test_plan_service import _today, client  # noqa: F401  (фикстура client)
from tests.test_review import FakeReadiness, make_plan, ready  # noqa: F401  (фикстура ready)

ME, STRANGER = 111, 999


class FakeTG:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []
        self.next_id = 100

    def __call__(self, method: str, payload: dict | None = None, timeout: float = 15):  # noqa: ANN204
        self.calls.append((method, payload or {}))
        if method == "getMe":
            return {"username": "coach_test_bot"}
        if method == "sendMessage":
            self.next_id += 1
            return {"message_id": self.next_id}
        return True

    def sent(self, chat: int | None = None) -> list[dict]:
        return [p for m, p in self.calls if m == "sendMessage" and (chat is None or p["chat_id"] == chat)]


@pytest.fixture
def tg(monkeypatch, data_dir):
    monkeypatch.setenv("GC_TELEGRAM_BOT_TOKEN", "123:test")
    get_settings.cache_clear()
    f = FakeTG()
    monkeypatch.setattr(telegram, "call", f)
    return f


def msg(chat: int, text: str, kind: str = "private") -> dict:
    return {"update_id": 1, "message": {"message_id": 5, "chat": {"id": chat, "type": kind, "first_name": "A"}, "text": text}}


def button(chat: int, data: str, message_id: int = 101) -> dict:
    return {"update_id": 2, "callback_query": {"id": "cb1", "data": data, "message": {"message_id": message_id, "chat": {"id": chat}}}}


def _link(s: Session) -> None:
    code = telegram.new_pair_code(s)["pair_code"]
    telegram.handle_update(s, msg(ME, f"/start {code}"))


def test_pairing_needs_fresh_code_and_private_chat(tg):
    with Session(get_engine()) as s:
        st = telegram.new_pair_code(s)
        assert st["bot_username"] == "coach_test_bot" and len(st["pair_code"]) == 6 and not st["linked"]
        telegram.handle_update(s, msg(STRANGER, "/start 000000"))  # чужой, неверный код
        assert not telegram.status(s)["linked"] and "личный" in tg.sent(STRANGER)[-1]["text"]
        telegram.handle_update(s, msg(ME, f"/start {st['pair_code']}", kind="group"))  # группа — нельзя
        assert not telegram.status(s)["linked"]
        telegram.handle_update(s, msg(ME, f"/start {st['pair_code']}"))
        st = telegram.status(s)
        assert st["linked"] and st["pair_code"] is None and st["chat_name"] == "A"
        telegram.handle_update(s, msg(STRANGER, "/today"))  # после привязки чужим — только отказ
        assert "личный" in tg.sent(STRANGER)[-1]["text"]


def test_expired_code_is_rejected(tg):
    with Session(get_engine()) as s:
        code = telegram.new_pair_code(s)["pair_code"]
        st = telegram._state(s)
        st["pair_until"] = (utcnow() - timedelta(minutes=1)).isoformat()
        telegram._save(s, st)
        telegram.handle_update(s, msg(ME, f"/start {code}"))
        assert not telegram.status(s)["linked"]


def test_settings_do_not_leak_bot_state(tg, client):  # noqa: F811
    with Session(get_engine()) as s:
        _link(s)
    assert "telegram" not in client.get("/api/settings").json()["settings"]
    assert client.get("/api/telegram").json()["linked"] is True


def test_morning_summary_once_after_morning_sync(tg, ready, monkeypatch):
    monkeypatch.setenv("GC_TELEGRAM_SUMMARY_AFTER_HOUR", "0")
    get_settings.cache_clear()
    day = _today()
    monday = day - timedelta(days=day.weekday())
    with Session(get_engine()) as s:
        _link(s)
        make_plan(s, monday, [(day.weekday(), "tempo", 8, "planned")])
        assert telegram.push_pending(s, day)["summary"] == 0  # синка сегодня ещё не было
        s.add(SyncRun(kind="api", status="ok", finished_at=utcnow()))
        s.commit()
        assert telegram.push_pending(s, day)["summary"] == 1
        assert telegram.push_pending(s, day)["summary"] == 0  # раз в день
    text = tg.sent(ME)[-1]
    assert telegram.greeting(datetime.now(get_settings().tz).hour) in text["text"]
    assert "tempo 8" in text["text"] and "боль" in text["text"]
    assert text["reply_markup"]["inline_keyboard"][0][0]["callback_data"] == "p:0"


def test_proposal_sent_once_and_accepted_by_button(tg, ready):
    from app.planner import review

    day = _today()
    monday = day - timedelta(days=day.weekday())
    with Session(get_engine()) as s:
        _link(s)
        ws = make_plan(s, monday, [(day.weekday(), "tempo", 8, "planned")])
        ready["r"] = FakeReadiness(index=35)
        review.daily_review(s, day, llm=False)
        assert telegram.push_pending(s, day)["proposals"] == 1
        assert telegram.push_pending(s, day)["proposals"] == 0
        sent = tg.sent(ME)[-1]
        assert "Правило тренера" in sent["text"] and "→" in sent["text"]
        adj = s.exec(select(Adjustment)).first()
        assert sent["reply_markup"]["inline_keyboard"][0][0]["callback_data"] == f"a:{adj.id}"
        telegram.handle_update(s, button(STRANGER, f"a:{adj.id}"))  # чужой не может принять
        s.refresh(adj)
        assert adj.status == "proposed"
        telegram.handle_update(s, button(ME, f"a:{adj.id}"))
        s.refresh(adj)
        s.refresh(ws[day.weekday()])
        assert adj.status == "applied" and ws[day.weekday()].type == "easy"
        edits = [p for m, p in tg.calls if m == "editMessageText"]
        assert "Принято" in edits[-1]["text"] and edits[-1]["reply_markup"] == {"inline_keyboard": []}
        telegram.handle_update(s, button(ME, f"a:{adj.id}"))  # повторное нажатие
        answers = [p for m, p in tg.calls if m == "answerCallbackQuery"]
        assert "Уже решено" in answers[-1]["text"]


def test_reject_by_button(tg, ready):
    from app.planner import review

    day = _today()
    monday = day - timedelta(days=day.weekday())
    with Session(get_engine()) as s:
        _link(s)
        ws = make_plan(s, monday, [(day.weekday(), "tempo", 8, "planned")])
        ready["r"] = FakeReadiness(index=35)
        review.daily_review(s, day, llm=False)
        adj = s.exec(select(Adjustment)).first()
        telegram.handle_update(s, button(ME, f"r:{adj.id}"))
        s.refresh(adj)
        assert adj.status == "rejected" and s.get(PlannedWorkout, ws[day.weekday()].id).type == "tempo"


def test_pain_button_saves_check_in_and_triggers_rules(tg, ready):
    day = _today()
    monday = day - timedelta(days=day.weekday())
    with Session(get_engine()) as s:
        _link(s)
        make_plan(s, monday, [(day.weekday(), "tempo", 8, "planned")])
        telegram.handle_update(s, button(ME, "p:6"))
        assert s.get(Wellness, day).pain == 6
        assert s.exec(select(Adjustment).where(Adjustment.source == "rule")).first() is not None  # боль ≥ 5 → велосипед
        answers = [p for m, p in tg.calls if m == "answerCallbackQuery"]
        assert answers[-1]["text"].startswith("Записал")


@pytest.mark.parametrize("hour,word", [(5, "утро"), (11, "утро"), (12, "день"), (17, "день"), (18, "вечер"), (22, "вечер"), (23, "ночи"), (2, "ночи")])
def test_greeting_by_time_of_day(hour, word):
    assert word in telegram.greeting(hour)


def test_disabled_without_token(data_dir):
    assert not telegram.enabled() and not telegram.start()
    with Session(get_engine()) as s:
        with pytest.raises(telegram.TelegramError, match="GC_TELEGRAM_BOT_TOKEN"):
            telegram.new_pair_code(s)


def test_loop_touches_the_database_only_with_a_reason(tg, monkeypatch):
    """Цикл бота: в базу — на первом проходе, по сообщению и по сигналу nudge(); пустые опросы её не трогают."""
    pushes: list[int] = []  # номера опросов, после которых бот проверял «что пора отправить»
    handled: list[dict] = []
    polls = {"n": 0}

    def fake_call(method: str, payload: dict | None = None, timeout: float = 15):  # noqa: ANN202
        if method != "getUpdates":
            return True
        polls["n"] += 1
        if polls["n"] == 4:
            telegram.nudge()  # как после синка: сигнал приходит, пока бот ждёт ответа Telegram
        if polls["n"] == 7:
            telegram.stop()
        return [msg(ME, "/today")] if polls["n"] == 6 else []

    monkeypatch.setattr(telegram, "call", fake_call)
    monkeypatch.setattr(telegram, "push_pending", lambda s, day: pushes.append(polls["n"]))
    monkeypatch.setattr(telegram, "handle_update", lambda s, u: handled.append(u))
    telegram._stop.clear()
    telegram._nudge.clear()
    telegram._loop()
    assert pushes == [1, 4, 6]  # 2, 3, 5 и 7 — пустые опросы без повода
    assert len(handled) == 1


def test_unchanged_state_is_not_written(tg, ready):
    from sqlalchemy import event

    with Session(get_engine()) as s:
        _link(s)
        telegram.push_pending(s, _today())  # первый раз состояние дополняется — запись есть
        writes: list[str] = []

        @event.listens_for(get_engine(), "before_cursor_execute")
        def _count(conn, cursor, statement, *_):  # noqa: ANN001
            if statement.lstrip().upper().startswith(("UPDATE", "INSERT", "DELETE")):
                writes.append(statement)

        try:
            telegram.push_pending(s, _today())
        finally:
            event.remove(get_engine(), "before_cursor_execute", _count)
    assert writes == []

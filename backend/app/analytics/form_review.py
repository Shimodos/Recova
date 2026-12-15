"""Разбор формы человеческим языком (docs/13-form-analysis.md).

Модель получает сводку фактов (app.analytics.form_digest) и правила толкования, отвечает по JSON-схеме.
Каждый вывод ссылается на факты по id; вывод без существующих фактов отбрасывается. Числа под выводом
страница берёт из сводки, а не из ответа модели.

Разбор хранится в файле data/form_review.json: один на сервер. Сам пересчитывается не чаще раза
в AUTO_DAYS дней (показатели — средние за недели, за сутки почти не меняются), вручную — когда угодно.
Клиент и ключ — те же, что у разбора дня (app.planner.llm).
"""

from __future__ import annotations

import hashlib
import json
import logging
from datetime import date
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field, ValidationError
from sqlmodel import Session

from app.analytics import form_digest
from app.config import get_settings
from app.models import utcnow
from app.planner import llm

log = logging.getLogger(__name__)

EFFORT = "medium"
AUTO_DAYS = 7  # как часто разбор пересчитывается сам; кнопка «Обновить» — в любой момент
MAX_TOKENS = 16000
SECTIONS = ("base", "load", "recovery", "marathon")


class Finding(BaseModel):
    text: str
    facts: list[str]
    confidence: Literal["high", "medium", "low"]


class Section(BaseModel):
    key: Literal["base", "load", "recovery", "marathon"]
    findings: list[Finding]


class Review(BaseModel):
    summary: str
    sections: list[Section]
    watch: list[str] = Field(default_factory=list)


SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "summary": {"type": "string", "description": "2–3 предложения: общая картина формы простыми словами"},
        "sections": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "key": {"type": "string", "enum": list(SECTIONS)},
                    "findings": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "text": {"type": "string", "description": "один вывод, 1–2 предложения"},
                                "facts": {"type": "array", "items": {"type": "string"}, "description": "id фактов из сводки, на которые опирается вывод"},
                                "confidence": {"type": "string", "enum": ["high", "medium", "low"]},
                            },
                            "required": ["text", "facts", "confidence"],
                            "additionalProperties": False,
                        },
                    },
                },
                "required": ["key", "findings"],
                "additionalProperties": False,
            },
        },
        "watch": {"type": "array", "items": {"type": "string"}, "description": "на что посмотреть в ближайшие недели, до 3 пунктов"},
    },
    "required": ["summary", "sections", "watch"],
    "additionalProperties": False,
}

# Правила толкования — сжатая таблица из docs/13-form-analysis.md.
SYSTEM = """Ты — спортивный физиолог в личном приложении бегуна-любителя, который готовится к забегу \
(дата и дистанция — в факте race; если забега в сводке нет — считай, что цель марафон). \
По сводке фактов опиши его физическую форму простым человеческим языком, по-русски, без жаргона и без \
сокращений вроде CTL и TSB в тексте (пиши «накопленная нагрузка», «свежесть»). Обращайся на «ты».

Факты уже посчитаны программой — сам ничего не пересчитывай и не придумывай чисел, которых нет в сводке. \
Каждый вывод опирай на факты: в facts перечисли их id. Вывод без фактов не пиши. Если данных мало \
(см. missing) — так и скажи, не додумывай.

Как толковать показатели и насколько им верить:
- Недельный объём бега, число пробежек и самая длинная пробежка — самый надёжный признак подготовки \
к марафону: больше объём — быстрее марафон (мета-анализ 85 исследований). Уверенность высокая.
- Накопленная нагрузка (CTL), острая (ATL) и свежесть (TSB) хорошо описывают, растёт нагрузка или \
падает и накоплена ли усталость, но результат не предсказывают. Уверенность средняя. Не обещай время по ним.
- ACWR — только фон «нагрузка резко выросла или упала». Связь с травмами не подтверждена: \
не называй его риском травмы или перегрузки. Уверенность низкая.
- Скачок длины пробежки (на 10%+ длиннее максимума за 30 дней до неё) в большой когорте бегунов связан \
с ростом числа травм. Это сигнал осторожности, а не прогноз. Уверенность средняя.
- HRV: значим сдвиг среднего за 7 дней от личной нормы примерно на 1 SD и больше и долгий тренд; \
отдельная ночь ничего не значит. Сам по себе HRV перегрузку не доказывает. Уверенность средняя.
- Пульс покоя: сдвиги на 1–3 удара — обычный шум; вывод только вместе с HRV и сном. \
Снижение за год — признак роста аэробной базы. Уверенность низкая–средняя.
- Сон: меньше 6 часов несколько ночей подряд мешает восстановлению. Уверенность средняя.
- Темп при пульсе 130–140: быстрее при том же пульсе — лучше аэробная база, но показатель зависит \
от жары, рельефа и усталости. Сравнение с тем же сезоном год назад честнее, чем с другим сезоном. \
Уверенность низкая–средняя.
- Дрейф пульса на длинных пробежках: меньше дрейф — лучше выносливость на длинной дистанции \
(данные 82 тысяч марафонцев). Зависит от жары и питья. Жёсткого порога нет — говори о тренде. Уверенность средняя.
- VO2max по Garmin: ошибка 5–8%, смысл имеет только направление за месяцы. Уверенность средняя для тренда.
- Прогноз Garmin на марафон обычно оптимистичен и на марафоне не проверен. Уверенность низкая. \
Сверяй его с объёмом и длинными пробежками.

Правила:
- Вывод делай, когда сходятся несколько показателей; если они расходятся — скажи об этом прямо.
- confidence у вывода не выше, чем у самого слабого показателя, на который он опирается.
- Никаких диагнозов и разговоров о болезнях; ты описываешь тренированность, а не здоровье.
- Не давай план тренировок — только что стоит отслеживать (watch, до 3 пунктов).
- Разделы: base — аэробная база, load — нагрузка, recovery — восстановление, marathon — готовность \
к забегу. В каждом 1–3 вывода. Раздел без данных пропусти.
- Готовность к забегу оценивай для дистанции из факта race: сравнивай с ней недельный объём и самую \
длинную пробежку. Бегал ли человек такую дистанцию раньше — смотри только по фактам longest_year и \
longest_ever; без них не пиши «впервые» или «никогда». Прогноз Garmin на марафон на другую дистанцию не переноси. Если забега в сводке нет — \
оцени готовность к марафону в целом.
- Если до забега меньше двух недель, сниженный объём и растущая свежесть — это подводка, а не спад формы: \
так и называй, и говори о том, с какой базой человек выходит на старт, а не о том, что ещё нарастить.
- Если идёт план Garmin Coach (факт garmin_plan), нагрузку сейчас задаёт он: не оценивай её так, будто \
человек тренируется без плана, и сошлись на этот факт, когда говоришь о ближайших днях.
- summary — 2–3 предложения, которые понятны без остального текста."""


class Rejected(ValueError):
    pass


def _path() -> Path:
    return get_settings().data_dir / "form_review.json"


def digest_key(digest: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(digest, ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:16]


def clean(review: Review, fact_ids: set[str]) -> Review:
    """Убрать ссылки на несуществующие факты; вывод без фактов и пустой раздел отбрасываются."""
    sections = []
    for s in review.sections:
        findings = []
        for f in s.findings:
            facts = [i for i in dict.fromkeys(f.facts) if i in fact_ids]
            if facts and f.text.strip():
                findings.append(Finding(text=f.text.strip(), facts=facts, confidence=f.confidence))
        if findings:
            sections.append(Section(key=s.key, findings=findings))
    if not sections or not review.summary.strip():
        raise Rejected("в ответе нет ни одного вывода, опирающегося на факты сводки")
    return Review(summary=review.summary.strip(), sections=sections, watch=[w.strip() for w in review.watch if w.strip()][:3])


def ask(digest: dict[str, Any]) -> tuple[Review, dict[str, Any]]:
    """Один запрос к модели. Вызов — как в app.planner.llm.ask (тот же клиент, схема и запасная модель)."""
    s = get_settings()
    resp = llm._client().beta.messages.create(  # noqa: SLF001 — общий клиент: тесты блокируют его в одном месте
        model=s.llm_model,
        max_tokens=MAX_TOKENS,
        system=SYSTEM,
        messages=[{"role": "user", "content": "Сводка формы (JSON):\n" + json.dumps(digest, ensure_ascii=False)}],
        output_config={"effort": EFFORT, "format": {"type": "json_schema", "schema": SCHEMA}},
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
    )
    meta = {"model": resp.model, "input_tokens": resp.usage.input_tokens, "output_tokens": resp.usage.output_tokens}
    if resp.stop_reason == "refusal":
        raise Rejected("модель отказалась отвечать")
    if resp.stop_reason == "max_tokens":
        raise Rejected("ответ обрезан по max_tokens")
    text = next((b.text for b in resp.content if b.type == "text"), "")
    try:
        review = Review.model_validate(json.loads(text))
    except (json.JSONDecodeError, ValidationError) as e:
        raise Rejected(f"ответ не по схеме: {e}") from e
    return clean(review, {f["id"] for f in digest["facts"]}), meta


def load() -> dict[str, Any] | None:
    try:
        return json.loads(_path().read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def due(saved: dict[str, Any] | None, today: date | None = None) -> bool:
    """Пора ли пересчитать самим: разбора нет или ему AUTO_DAYS дней и больше."""
    if not saved:
        return True
    try:
        made = date.fromisoformat(saved["digest"]["today"])
    except (KeyError, TypeError, ValueError):
        return True
    return ((today or date.today()) - made).days >= AUTO_DAYS


def refresh(session: Session, today: date | None = None, force: bool = False) -> dict[str, Any]:
    """Пересчитать разбор, если ему пора (см. due) или force. Возвращает сохранённую запись."""
    saved = load()
    if saved and not force and not due(saved, today):
        return saved
    digest = form_digest.build(session, today)
    key = digest_key(digest)
    if not digest["facts"]:
        raise Rejected("нет данных для разбора")
    review, meta = ask(digest)
    saved = {"key": key, "created_at": utcnow().isoformat(), "digest": digest, "review": review.model_dump(), "meta": meta}
    path = _path()
    tmp = path.with_suffix(".part")
    tmp.write_text(json.dumps(saved, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)
    return saved


def view(session: Session, running: bool, error: str | None) -> dict[str, Any]:
    """Что показать на странице: сохранённый разбор, устарел ли он и можно ли пересчитать."""
    saved = load()
    out: dict[str, Any] = {"enabled": llm.enabled(), "running": running, "error": error, "stale": due(saved), "review": None}
    if saved:
        out.update(
            review=saved["review"],
            created_at=saved["created_at"],
            as_of=saved["digest"]["today"],
            facts={f["id"]: f["text"] for f in saved["digest"]["facts"]},
            missing=saved["digest"].get("missing", []),
        )
    return out

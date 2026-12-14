# Что лежит в архиве Garmin

Архив данных Garmin («Экспорт ваших данных» в аккаунте Garmin) — zip на сотни мегабайт: несколько сотен файлов, в распакованном виде около 400 МБ при 10 годах данных.
Нужные данные лежат в `DI_CONNECT/`. Остальные папки (INREACH, NAVIONICS, IT_*, AVIATIONCLOUD и т.п.) — служебные выгрузки Garmin, импортёр их пропускает.

## Что где

| Данные | Файлы | Заметки |
|---|---|---|
| Сводки тренировок | `DI-Connect-Fitness/<login>_{1,301,601,…}_summarizedActivities.json` (части по 300) | вся история |
| Оригинальные FIT | `DI-Connect-Uploaded-Files/UploadedFiles_0-_Part{1..N}.zip` (zip внутри zip) | сотни МБ, вся история |
| Сон | `DI-Connect-Wellness/<даты>_<userId>_sleepData.json` | по ночам |
| Дневные сводки (UDS): пульс покоя, шаги, стресс, Body Battery, SpO2 | `DI-Connect-Aggregator/UDSFile_<даты>.json` (не в Wellness) | по дням |
| HRV ночной | `DI-Connect-Wellness/*_healthStatusData.json` → `metrics[type=HRV]` | только для часов с HRV |
| HRV недельный + Training Readiness | `DI-Connect-Metrics/TrainingReadinessDTO_*.json` (`hrvWeeklyAverage`, `score`, факторы) | для часов с Training Readiness |
| VO2max | `DI-Connect-Metrics/MetricsMaxMetData_*.json` | |
| Прогнозы 5K/10K/HM/M | `DI-Connect-Metrics/RunRacePredictions_*.json` | |
| Статус тренировки | `DI-Connect-Metrics/TrainingHistory_*.json` | |
| Острая/хроническая нагрузка Garmin, ACWR | `DI-Connect-Metrics/MetricsAcuteTrainingLoad_*.json` | |
| Пульсовые зоны | `DI-Connect-Wellness/*_heartRateZones.json` | LTHR, макс, покой, границы зон |
| Личные рекорды, снаряжение, сохранённые workout | `DI-Connect-Fitness/<login>_personalRecord.json`, `_gear.json`, `_workout.json` | не импортируются |

Модель часов по архиву не определить (в сводках только `deviceId`).

## Единицы и подводные камни (проверено на данных)

- `distance` — в **сантиметрах** (503010 → 5,03 км).
- `duration`, `elapsedDuration`, `movingDuration` — в **миллисекундах**.
- `avgSpeed` — в единицах «м/с ÷ 10»: 0,2387 → 2,387 м/с → 6:59/км. Сходится с 5,03 км за 35:07.
- `beginTimestamp` — epoch в мс (UTC); `startTimeLocal` — локальное время.
- В `MetricsAcuteTrainingLoad` поле `calendarDate` — epoch в мс, а не строка, как в других файлах.
- В именах файлов есть логин аккаунта (`<login>_…`): парсер ищет по маске `*_summarizedActivities.json`, логин в код и в git не попадает.
- FIT лежат во вложенных zip, имя `<login>_<число>.fit`. Число — это **не** `activityId` (на проверочном архиве — 0 совпадений из тысяч), поэтому FIT связываются со сводкой по времени старта сессии (допуск ±120 с). Тренировочных FIT привязываются практически все; остальное в архиве — мониторинг, сон и т.п., они не копируются.
- В сводках есть GPS-координаты старта и финиша: `data/` целиком в `.gitignore`.
- HRV есть только с часов, которые его считают, поэтому базовые линии HRV строятся с этого времени. Пульс покоя и сон обычно есть за всю историю.

## Что Garmin уже посчитал сам

Training Readiness, ACWR, острая и хроническая нагрузка, статус тренировки, прогнозы. Их импортируем как есть: это готовая «вторая оценка», с которой сверяем собственные CTL/ATL/TSB и индекс готовности (если наши расходятся с Garmin сильно — ищем ошибку у себя).

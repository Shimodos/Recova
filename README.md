# Recova

Тренер на данных часов: забирает тренировки, сон и HRV из Garmin Connect, считает нагрузку и готовность, строит план к забегу, каждый день проверяет его по свежим данным и отправляет тренировки обратно на часы. Claude видит данные через MCP-сервер, тренер пишет в Telegram.

Сейчас источник данных — Garmin; дальше — другие часы, кольца и весы. Проект начинался как личный тренер к марафону (до декабря 2026 назывался GarminCoach) и развивается так, чтобы им можно было поделиться.

## Что умеет

- **Данные:** импорт полного архива Garmin (тренировки с FIT и кругами, сон, пульс покоя, HRV, Body Battery, прогнозы, VO2max) и ежедневный синк Garmin Connect; календарь Garmin (чужие планы Garmin Coach и забеги) учитывается везде.
- **Аналитика:** TRIMP, CTL/ATL/TSB, ACWR, индекс готовности 0–100 с разбором по компонентам и флагами, тренды, карта маршрута (Leaflet + OpenStreetMap), ночи «похоже на алкоголь» по первым 3 ч сна.
- **План к забегу:** 5 км – марафон, периодизация (база, развитие, спецподготовка, подводка), пять тренеров с разными методами (Классик, По темпу, 80/20, Бережный, Бег/ходьба), общие правила безопасности, план и факт, перенос с проверкой правил, смена тренера посреди плана.
- **Корректировки:** утренний опрос о боли и разбор дня по правилам с порогами тренера (боль, готовность, ACWR, пропуски); поверх — предложение модели Claude, проверенное теми же правилами. «Принять» меняет план и перезаливает часы.
- **Часы:** тренировки ближайших 7 дней — в календарь Garmin Connect (шаги по дистанции и времени, бег/ходьба), запасной путь — .fit по USB.
- **Тренер в Telegram:** утренняя сводка с вопросом о боли, предложения с кнопками, отчёт после тренировки, итоги недели.
- **Claude:** MCP-сервер с доступом к данным только на чтение плюс предложение корректировки.

## Запуск

Нужны [uv](https://docs.astral.sh/uv/) (он сам поставит Python 3.12) и Node.js с pnpm.

```powershell
cd backend
uv sync
```

1. **Импорт архива** (один раз, несколько минут из-за разбора FIT):
   ```powershell
   uv run python -m app.importers.garmin_export path\to\export.zip
   ```
   Повторный запуск безопасен. `--no-fit` — быстро, без кругов.
2. **Вход в Garmin** (один раз; email, пароль и код MFA вводятся в терминале, сохраняются только токены в `data/tokens/`):
   ```powershell
   uv run python -m app.garmin.login
   ```
3. **API** (синк сам запускается в 07:30 и 21:00, а при старте догоняет пропущенное, если последний синк был больше 12 часов назад):
   ```powershell
   uv run uvicorn app.main:app --port 8000
   ```
4. **Интерфейс** — в другом терминале, затем открыть http://localhost:3000:
   ```powershell
   cd frontend; pnpm install; pnpm dev
   ```

Синк вручную, без интерфейса: `uv run python -m app.garmin.sync --days 7`. История ночей для страницы «Алкоголь»: `uv run python -m app.garmin.nights`. Тесты: `uv run pytest`.

Настройки — в `.env` (образец `.env.example`): расписание синка, часовой пояс, доступ из локальной сети (`GC_API_HOST=0.0.0.0` + `GC_API_TOKEN`), база в облаке (`GC_DATABASE_URL`, без неё — SQLite в `data/`), папка копий (`GC_BACKUP_DIR`), ключ Anthropic для ИИ-разбора (`GC_ANTHROPIC_API_KEY`) и токен бота Telegram (`GC_TELEGRAM_BOT_TOKEN`). Всё необязательное выключено, пока не задано.

## Claude: MCP-сервер

Claude видит базу через MCP-сервер (stdio). Инструменты только читают данные; единственный пишущий — `propose_adjustment`, он лишь записывает предложение, применяет атлет.

| Инструмент | Что отдаёт |
|---|---|
| `get_overview` | диапазоны данных, виды спорта, пульсовые зоны, последний синк |
| `get_recent_activities(days, sport)` | тренировки за N дней (`sport="running_all"` — весь бег) |
| `get_activity(activity_id)` | тренировка подробно: зоны, круги |
| `get_daily_health(start, end)` | пульс покоя, HRV, сон, Body Battery, стресс, шаги |
| `get_load(start, end)` | TRIMP, CTL, ATL, TSB, ACWR, км по дням; для сравнения — нагрузка и ACWR от Garmin |
| `get_weekly_summary(weeks)` | недели: км, пробежки, самая длинная, темп |
| `get_readiness(date)` | индекс готовности 0–100: компоненты с объяснениями, флаги, совет; Training Readiness Garmin |
| `get_trends(weeks)` | аэробная эффективность, дрейф пульса, VO2max и прогноз марафона, км по неделям, сверка с Garmin |
| `get_metrics(start, end)` | VO2max, прогнозы забегов, статус тренировки |
| `get_plan(start, end)` | активный план на период: недели, тренировки со статусами и фактом |
| `get_week_report(week_start)` | отчёт тренера за неделю |
| `get_schema`, `query_sql(sql)` | схема и произвольный SELECT (только чтение) |
| `propose_adjustment(reason, changes, date)` | записать предложение корректировки |

**Claude Code** — в корне репозитория лежит `.mcp.json`: при запуске Claude Code в папке проекта он предложит включить сервер `recova`.

**Claude Desktop** — Settings → Developer → Edit Config ([документация MCP](https://modelcontextprotocol.io/docs/develop/connect-local-servers)), добавить в `mcpServers` (путь — ваш) и полностью перезапустить Claude:

```json
"recova": {
  "command": "C:\\path\\to\\Recova\\backend\\.venv\\Scripts\\python.exe",
  "args": ["C:\\path\\to\\Recova\\backend\\mcp_stdio.py"]
}
```

### Что важно знать

- Garmin не даёт официального API частным лицам. Используется неофициальная `garminconnect==0.3.22`. Если вход или синк сломаются после обновления Garmin, в интерфейсе появится баннер, а чинить нужно только `backend/app/garmin/client.py`.
- Единицы API проверяются автоматически: тренировки, которые уже есть из архива, сверяются по дистанции и длительности, расхождения попадают в журнал синка.
- На часы уходят только беговые тренировки активного плана на 7 дней вперёд. В Garmin удаляется только то, что приложение само туда загрузило.
- Личные данные (`data/`, `.env`, токены) в git не попадают.

## Документы

- [docs/01-data-archive.md](docs/01-data-archive.md) — что лежит в архиве Garmin, единицы и подводные камни.
- [docs/02-stack-and-feasibility.md](docs/02-stack-and-feasibility.md) — стек, что реально автоматизировать, риски.
- [docs/03-roadmap.md](docs/03-roadmap.md) — этапы M0–M9 с критериями готовности.
- [docs/04-analytics.md](docs/04-analytics.md) — формулы нагрузки и готовности с источниками.
- [docs/05-plan.md](docs/05-plan.md) — мастер плана, дистанции, правила безопасности, план/факт, перенос.
- [docs/06-watch.md](docs/06-watch.md) — тренировки на часах: workout JSON, окно 7 дней, перезаливка, запасной .fit.
- [docs/07-garmin-calendar.md](docs/07-garmin-calendar.md) — календарь Garmin: чужие планы и забеги, наложения.
- [docs/08-alcohol.md](docs/08-alcohol.md) — ночи, похожие на алкоголь, по пульсу и HRV первых 3 ч сна.
- [docs/09-database.md](docs/09-database.md) — база отдельно от программы: облачный Postgres (Neon), копии, восстановление.
- [docs/10-competitor-athletedata.md](docs/10-competitor-athletedata.md) — разбор конкурента и что усиливать.
- [docs/11-deploy-fly.md](docs/11-deploy-fly.md) — API на Fly.io и сайт на GitHub Pages: выкладка, секреты, вход.
- [docs/12-public-version.md](docs/12-public-version.md) — план многопользовательской версии: OAuth Garmin, загрузка архива, GDPR (отложено).

## Как это работает

```
Часы ──BT/Wi-Fi──► Garmin Connect ◄──── синк 07:30 / 21:00 / по кнопке ────┐
   ▲                    │                                                   │
   │ тренировки         │ workout + календарь                      Python (FastAPI)
   └────────────────────┘ ◄─────────────────────────────── анализ, план, правила, тренеры
                                                             Claude API (ИИ-разбор)
                                                                    │
                                                     Postgres (Neon) или SQLite data/
                                                       │            │             │
                                              Next.js UI      MCP → Claude     Telegram-бот
```

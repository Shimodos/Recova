# База: облачный Postgres (Neon) и копии в Dropbox

Программа (этот репозиторий) и данные живут отдельно. В git — только код. Данные — в базе, адрес которой задан в `.env` (сам `.env` в git не попадает):

| Где | Что |
|---|---|
| **Neon** (облачный Postgres) | все таблицы: тренировки, круги, здоровье, план, отметки… Переживает переустановку системы, доступна с любого компьютера |
| **Dropbox** (`GC_BACKUP_DIR`) | копии базы — готовые файлы SQLite `db/coach-ГГГГММДД-ЧЧММ.db` — и FIT-файлы `fit/` |
| `data/` на этом компьютере | токены Garmin (`tokens/`), FIT-файлы, временные файлы; без `GC_DATABASE_URL` — и сама база `coach.db` (SQLite) |

Не задан `GC_DATABASE_URL` — программа работает как раньше, на SQLite в `data/coach.db`.

## Почему так, а не база прямо в Dropbox

Живой файл SQLite в синхронизируемой папке портится: режим WAL «не работает на сетевых файловых системах» ([sqlite.org/wal.html](https://www.sqlite.org/wal.html), Overview), копия файла посреди записи получается битой, а база и её `-wal` должны копироваться вместе ([howtocorrupt.html](https://www.sqlite.org/howtocorrupt.html), 1.2 и 1.4) — клиент Dropbox синхронизирует их независимо. Поэтому в Dropbox попадают только готовые копии, собранные во временной папке и перенесённые целиком.

## Neon

Бесплатный тариф (на декабрь 2026): 1 ГБ на проект, 100 CU-часов в месяц, 5 ГБ исходящего трафика; база засыпает после 5 минут простоя ([neon.com/docs/introduction/free-plan](https://neon.com/docs/introduction/free-plan)). Данных у атлета около 100 МБ.

Два адреса из консоли Neon (Connect → Connection string):
- `GC_DATABASE_URL` — **с пулом** (в адресе хоста `-pooler`): для работы программы;
- `GC_DATABASE_URL_DIRECT` — **прямой** (без `-pooler`): для миграций и переноса данных.

Так советует документация Neon: через пул PgBouncer (режим transaction) нельзя сессионный `SET`, DDL-сессии и т. п. — миграции идут по прямому адресу ([connection-pooling](https://neon.com/docs/connect/connection-pooling)). Движок с `pool_pre_ping=True`: после сна базы закрытые соединения пула не выдаются ([guides/sqlalchemy](https://neon.com/docs/guides/sqlalchemy)). Драйвер — psycopg 3 (`psycopg[binary]`); в SQLAlchemy 2.1 адрес `postgresql://…` сразу использует его.

SQL-инструмент Claude (`query_sql` в MCP) в Postgres выполняет запрос в транзакции `READ ONLY` с `SET LOCAL statement_timeout` — оба действуют только внутри транзакции и не «утекают» через пул к другим клиентам.

### Отличия Postgres, которые пришлось учесть

- **Идентификаторы Garmin — BIGINT** (миграция 0008): activityId (~2,5·10¹⁰), deviceId (~3,4·10⁹) не помещаются в INTEGER Postgres (до 2,1·10⁹), workoutId (~1,8·10⁹) близок к пределу. У `activities.id` и `garmin_calendar.id` убран счётчик-автоинкремент: id приходят от Garmin. В SQLite INTEGER и так 64-битный, там миграция ничего не меняет.
- Время `UTCDateTime` хранится как `timestamp with time zone`.
- Проверка: все тесты гоняются и на Postgres — `GC_TEST_DATABASE_URL=postgresql://…/coach_test uv run pytest` (перед каждым тестом схема `public` этой базы пересоздаётся — только отдельная тестовая база). Перенос настоящих данных SQLite → Postgres сверен по числу строк во всех таблицах и по результатам «Сегодня», «Алкоголь», настроек — расхождений ноль.

## Копии в Dropbox (`app/backup.py`)

- После каждого синка: если последней копии больше `GC_BACKUP_EVERY_DAYS` дней (по умолчанию 3), снимается новая. Чаще не стоит: копия из Neon читает ~100 МБ, а трафик бесплатного тарифа — 5 ГБ в месяц.
- Хранится `GC_BACKUP_KEEP` последних копий (по умолчанию 10, то есть ~30 дней).
- Новые FIT-файлы докладываются в `fit/` после каждой копии.
- Токены Garmin не копируются: после переустановки нужно заново войти (`uv run python -m app.garmin.login`).
- Снять копию вручную: `uv run python -m app.backup now`.
- Состояние видно в панели синка на «Сегодня»: где база и когда снята последняя копия.

## Переход на Neon (один раз)

1. Создать проект в [console.neon.tech](https://console.neon.tech) (регион — ближайший, например Frankfurt), скопировать два адреса (с пулом и прямой).
2. Дописать в `.env` в корне репозитория:
   ```
   GC_DATABASE_URL=postgresql://…@…-pooler.….neon.tech/neondb?sslmode=require&channel_binding=require
   GC_DATABASE_URL_DIRECT=postgresql://…@….neon.tech/neondb?sslmode=require&channel_binding=require
   GC_BACKUP_DIR=C:/Users/<вы>/Dropbox/Recova
   ```
3. Остановить API (Ctrl+C), перенести данные: `uv run python -m app.dbcopy local main` (миграции в Neon применятся сами; при повторе — `--replace`).
4. Запустить API. В панели синка должно быть «База: облако (Postgres)». Первая копия в Dropbox — после ближайшего синка (или `uv run python -m app.backup now`).

Локальный `data/coach.db` после переноса не удаляется и не обновляется — это запасная копия на момент перехода.

## После переустановки системы

1. Клонировать репозиторий, поставить зависимости (README), положить `.env` с теми же адресами Neon (адреса — в консоли Neon).
2. `uv run python -m app.garmin.login` — вход в Garmin.
3. Запустить API: база уже в Neon. FIT-файлы вернуть из Dropbox: `uv run python -m app.backup restore --replace` заливает последнюю копию в Neon **и** возвращает FIT — делать это нужно, только если с базой в Neon что-то случилось; если база цела, достаточно скопировать папку `fit` из папки копий в Dropbox (`GC_BACKUP_DIR`) в `data/fit`.

## Перенос между любыми базами

`uv run python -m app.dbcopy <откуда> <куда> [--replace]` — `local` (data/coach.db), `main` (база из `.env`), `sqlite:///путь` или `postgresql://…`. Схема в базе назначения создаётся миграциями, база-источник должна быть на последней миграции. Без `--replace` база назначения должна быть пустой. Пароли из адресов не печатаются.

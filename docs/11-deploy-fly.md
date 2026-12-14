# Выкладка API на Fly.io (M9, шаг 2)

API, расписание синка Garmin, разбор дня с ИИ-шагом и бот Telegram работают одним процессом на машине Fly. База — Postgres (Neon); на томе Fly (`/data`) — только токены Garmin и FIT-файлы.

Файлы: `backend/Dockerfile`, `backend/fly.toml`, `backend/.dockerignore`, `backend/deploy/fly-secrets.ps1`.

## Стоимость

Машина `shared-cpu-1x`, 512 МБ, работает постоянно (`auto_stop_machines = "off"`: расписание и бот должны жить круглосуточно) — порядка $3–4 в месяц; том 1 ГБ — около $0,15 в месяц ([цены Fly](https://fly.io/docs/about/pricing/), на декабрь 2026 источники расходятся — смотрите счёт). Сборка — на удалённом сборщике Fly, Docker локально не нужен.

## Один раз

Из папки `backend`:

```powershell
fly apps create recova-api
fly volumes create recova_data --size 1 --region fra -a recova-api
.\deploy\fly-secrets.ps1
fly deploy
fly ssh console -a recova-api --pty --user app -C "python -m app.garmin.login"
```

- `fly-secrets.ps1` переносит из `.env` адреса базы, ключ Anthropic, модель и токен бота — значения идут во flyctl через стандартный ввод и не печатаются — и создаёт новый `GC_API_TOKEN`. Его скрипт покажет один раз: это ключ к API и сайту из интернета, сохраните в менеджере паролей. Секреты сразу применяются: машина перезапускается на несколько секунд, старый токен перестаёт работать. `-Stage` — только сохранить, применить позже `fly secrets deploy`.
- Вход в Garmin делается в облаке: email, пароль и код MFA вводятся в вашем терминале, на томе сохраняются только токены. Если Garmin не пустит из облака (неофициальный вход, IP дата-центра) — синк остаётся на ПК, см. ниже.

## ПК и облако одновременно

Расписание синка и бот Telegram должны работать **только в одном месте**: два бота с одним токеном перехватывают сообщения друг у друга (Telegram отдаёт обновления одному опросу), а синк шёл бы дважды. В облаке `GC_SCHEDULER_ENABLED=true` (в `fly.toml`), на ПК в `.env`:

```
GC_SCHEDULER_ENABLED=false
```

Локальный API при этом работает как раньше (интерфейс, ручной синк кнопкой), только без расписания и бота.

## Проверка

```powershell
curl https://recova-api.fly.dev/api/health
fly logs -a recova-api
```

`/api/health` отвечает без токена (проверка Fly); всё остальное в `/api` — только с заголовком `Authorization: Bearer <GC_API_TOKEN>`. CORS разрешён адресам из `GC_CORS_ORIGINS` (сайт на GitHub Pages) и `localhost:3000`.

## Сайт на GitHub Pages (M9, шаг 3)

Сайт (`frontend/`) собирается статикой и выкладывается workflow `.github/workflows/pages.yml` при каждом пуше в `main`, который меняет `frontend/`. Адрес: `https://<user>.github.io/<repo>/`.

- **Один раз:** в репозитории Settings → Pages → Source: **GitHub Actions**. Адрес API по умолчанию `https://recova-api.fly.dev`; другой — переменная репозитория `GC_API_URL` (Settings → Secrets and variables → Actions → Variables).
- **Вход:** при первом открытии сайт просит токен доступа (`GC_API_TOKEN` из `fly-secrets.ps1`). Он проверяется запросом к API и хранится только в этом браузере (`localStorage`); в сборку и репозиторий не попадает. Если токен сменили на сервере, сайт сам попросит новый.
- **CORS:** адрес сайта должен быть в `GC_CORS_ORIGINS` в `fly.toml` (только origin, без пути: `https://<user>.github.io`).
- **Локально как раньше:** `pnpm dev` без переменных — прокси `/api/*` на `127.0.0.1:8000`, без формы входа. Статическую сборку можно собрать и у себя: `GC_STATIC_EXPORT=1`, `GC_BASE_PATH=/Recova`, `NEXT_PUBLIC_GC_API_URL=...`, затем `pnpm exec next build` → папка `out/`. На Windows Next 16.5 кладёт файлы предзагрузки страниц в подпапки (`__next.today\__PAGE__.txt` вместо `__next.today.__PAGE__.txt`), отсюда 404 в консоли при локальной проверке; переходы работают, а сборка на Linux (Actions) этих ошибок не даёт.
- Страница тренировки — `/activities/view?id=…` (статике нужен заранее известный список страниц).

## История FIT на томе

Старые FIT (карты и круги тренировок из архива) заливаются на том один раз — архивом, а не по файлу:

```powershell
tar -czf fit.tar.gz -C ..\data fit
fly ssh sftp put fit.tar.gz /data/fit.tar.gz -a recova-api
fly ssh console -a recova-api -C "sh -c 'cd /data && tar -xzf fit.tar.gz && rm fit.tar.gz && chown -R app:app fit && chmod 755 fit && find fit -type f -exec chmod 644 {} +'"
```

Права выставляются явно: tar из Windows ставит папке 777. Сделано 2026-12-14: 2570 файлов, ~250 МБ на томе 1 ГБ.

## Копии базы и FIT

- **Neon** на бесплатном тарифе хранит историю для восстановления только [6 часов](https://neon.com/docs/postgres/backup-restore/history-window) — этого мало.
- **Том Fly** снимается Fly раз в день, хранятся 5 снимков (FIT и токены Garmin). FIT к тому же можно заново скачать из Garmin.
- **Копия на ПК** — главная: `python -m app.backup auto` раз в день из Планировщика Windows.
  - докачивает из облака FIT, которых нет в локальной `data/fit` (их скачал синк в облаке), по `GET /api/activities/{id}/fit` с токеном доступа;
  - снимает копию базы из Neon в `GC_BACKUP_DIR`, если прошло `GC_BACKUP_EVERY_DAYS` дней (трафик Neon), и докладывает новые FIT туда же;
  - нужно в `.env` на ПК: `GC_BACKUP_DIR`, `GC_CLOUD_API_URL=https://recova-api.fly.dev` и `GC_CLOUD_API_TOKEN=<токен доступа>`.

Сначала один раз вручную (из папки `backend`): `.venv\Scripts\python.exe -m app.backup auto`. Затем задача в Планировщике (в своём терминале, из папки `backend`):

```powershell
$a = New-ScheduledTaskAction -Execute "cmd.exe" -Argument "/c .venv\Scripts\python.exe -m app.backup auto >> ..\data\backup.log 2>&1" -WorkingDirectory (Get-Location).Path
$t = New-ScheduledTaskTrigger -Daily -At 10:00
$s = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
Register-ScheduledTask -TaskName "Recova backup" -Action $a -Trigger $t -Settings $s -Description "Recova: FIT from the cloud and a DB copy to Dropbox"
```

`-StartWhenAvailable` — если ПК в 10:00 был выключен, задача запустится при включении. Журнал — `data/backup.log`. Проверить: `Start-ScheduledTask "Recova backup"`, удалить: `Unregister-ScheduledTask "Recova backup"`.

## Что ещё учесть

- **Если Garmin не пускает из облака:** на ПК оставить `GC_SCHEDULER_ENABLED=true`, но без токена бота, а в облаке — бот и разбор (`fly secrets unset` не нужен: синк в облаке просто не найдёт токенов Garmin и пропустит расписание).

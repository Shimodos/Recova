from functools import lru_cache
from pathlib import Path
from zoneinfo import ZoneInfo

from pydantic import SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

REPO_ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="GC_", env_file=REPO_ROOT / ".env", extra="ignore"
    )

    data_dir: Path = REPO_ROOT / "data"
    # База. Не задано — SQLite в data_dir/coach.db. Postgres (Neon): адрес с пулом (-pooler) для работы
    # программы и прямой — для миграций (через пул нельзя SET и DDL-сессии, см. docs/09-database.md).
    database_url: str | None = None
    database_url_direct: str | None = None
    # Копии базы и FIT-файлов (например, папка в Dropbox): снимок SQLite раз в backup_every_days дней
    backup_dir: Path | None = None
    backup_every_days: int = 3
    backup_keep: int = 10
    # Облачный API (Fly) для копии на ПК: новые FIT лежат на томе облака, копия докачивает их отсюда.
    # Не задано — FIT берутся только из локальной data/fit.
    cloud_api_url: str | None = None
    cloud_api_token: SecretStr | None = None
    timezone: str = "Europe/Madrid"
    api_host: str = "127.0.0.1"
    api_port: int = 8000
    api_token: str | None = None
    # Сайт на другом адресе (GitHub Pages и т.п.), через запятую: https://user.github.io — ему CORS разрешён
    cors_origins: str = ""
    # Расписание синка и бот Telegram. В облаке — true; на ПК, когда работает облако, — false:
    # два бота с одним токеном перехватывают сообщения друг у друга, а синк шёл бы дважды.
    scheduler_enabled: bool = True
    sync_times: str = "07:30,21:00"
    # пауза между запросами к Garmin, секунды (спека: не чаще 1 запроса в секунду)
    garmin_request_interval: float = 1.0
    # сохранять сырые ответы Garmin в raw_payloads (GC_STORE_RAW_PAYLOADS=true): нужно только для отладки,
    # когда Garmin меняет формат; в обычной работе это чтение и запись в базу на каждый запрос к Garmin
    store_raw_payloads: bool = False
    # сколько последних дней здоровья и месяцев календаря вперёд берёт обычный синк; первый синк за сутки —
    # полный (sync_full_days дней, календарь на год): данные старше пары дней почти не меняются
    sync_days: int = 3
    sync_full_days: int = 7
    sync_calendar_months_ahead: int = 2
    # LLM-предложения корректировок (M6, спека 9.2 п. 4): ключ API Anthropic и модель. Ключ не задан —
    # корректировки только по правилам. SecretStr — чтобы ключ не попал в логи и repr настроек.
    anthropic_api_key: SecretStr | None = None
    llm_model: str = "claude-opus-5-5"
    # Тренер в Telegram: токен бота от @BotFather. Не задан — бот выключен.
    telegram_bot_token: SecretStr | None = None
    # утренняя сводка — после первого успешного синка не раньше этого часа
    telegram_summary_after_hour: int = 6

    @property
    def db_path(self) -> Path:
        return self.data_dir / "coach.db"

    @property
    def db_url(self) -> str:
        """Адрес базы для программы: Postgres из .env или локальный SQLite."""
        return self.database_url or f"sqlite:///{self.db_path.as_posix()}"

    @property
    def db_url_direct(self) -> str:
        """Адрес для миграций и переноса данных: прямой, без пула PgBouncer."""
        return self.database_url_direct or self.db_url

    @property
    def fit_dir(self) -> Path:
        return self.data_dir / "fit"

    @property
    def tokens_dir(self) -> Path:
        return self.data_dir / "tokens"

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip().rstrip("/") for o in self.cors_origins.split(",") if o.strip()]

    @property
    def llm_enabled(self) -> bool:
        return self.anthropic_api_key is not None

    @field_validator(
        "database_url", "database_url_direct", "backup_dir", "anthropic_api_key", "telegram_bot_token",
        "cloud_api_url", "cloud_api_token", mode="before",
    )
    @classmethod
    def _empty_is_none(cls, v: object) -> object:
        """Пустая строка в .env или окружении — «не задано» (иначе Path("") стал бы текущей папкой)."""
        return None if isinstance(v, str) and not v.strip() else v

    def sync_schedule(self) -> list[tuple[int, int]]:
        out = []
        for part in self.sync_times.split(","):
            hh, mm = part.strip().split(":")
            out.append((int(hh), int(mm)))
        return out


@lru_cache
def get_settings() -> Settings:
    return Settings()

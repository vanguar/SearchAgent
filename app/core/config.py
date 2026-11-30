from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass


def _env_bool(name: str, default: bool) -> bool:
    raw_value = os.getenv(name)
    if raw_value is None:
        return default
    return raw_value.strip().lower() in {"1", "true", "yes", "on"}


def _env_float(name: str, default: float) -> float:
    raw_value = os.getenv(name)
    if raw_value is None:
        return default
    try:
        return float(raw_value)
    except ValueError:
        return default


def _env_int(name: str, default: int) -> int:
    raw_value = os.getenv(name)
    if raw_value is None:
        return default
    try:
        return int(raw_value)
    except ValueError:
        return default


@dataclass(frozen=True, slots=True)
class Settings:
    """Runtime settings for local app bootstrap."""

    app_name: str = field(default_factory=lambda: os.getenv("APP_NAME", "SmartJob SearchAgent"))
    app_version: str = field(default_factory=lambda: os.getenv("APP_VERSION", "0.1.0"))
    debug: bool = field(default_factory=lambda: _env_bool("DEBUG", False))
    source_adapter_timeout_seconds: float = field(
        default_factory=lambda: _env_float("SOURCE_ADAPTER_TIMEOUT_SECONDS", 10.0)
    )

    # --- Глубина выдачи источника ---
    # Сколько вакансий просить у источника за одну страницу и сколько страниц
    # забирать. Раньше было жёстко 8 вакансий и одна страница: у BA по запросу
    # "lagermitarbeiter" тысячи вакансий, а видели восемь, и расширение шло только
    # числом ключевых слов, но не глубиной по каждому.
    #
    # Вторая страница берётся лишь тогда, когда первая пришла полной, поэтому для
    # узких запросов лишних обращений нет.
    search_page_size: int = field(default_factory=lambda: _env_int("SEARCH_PAGE_SIZE", 25))
    search_max_pages: int = field(default_factory=lambda: _env_int("SEARCH_MAX_PAGES", 4))

    # --- BA ---
    source_ba_enabled: bool = field(default_factory=lambda: _env_bool("SOURCE_BA_ENABLED", True))
    source_ba_base_url: str = field(
        default_factory=lambda: os.getenv(
            "SOURCE_BA_BASE_URL",
            "https://rest.arbeitsagentur.de/jobboerse/jobsuche-service",
        )
    )
    source_ba_api_key: str = field(default_factory=lambda: os.getenv("SOURCE_BA_API_KEY", "jobboerse-jobsuche"))

    # --- Careerjet ---
    # Используется публичный partner-эндпоинт (affid + Referer), а НЕ v4 Publisher API:
    # v4 авторизует по исходящему IP publisher-аккаунта и отвечает 403 с локальной машины.
    source_careerjet_enabled: bool = field(
        default_factory=lambda: _env_bool("SOURCE_CAREERJET_ENABLED", False)
    )
    source_careerjet_base_url: str = field(
        default_factory=lambda: os.getenv(
            "SOURCE_CAREERJET_BASE_URL",
            "http://public.api.careerjet.net/search",
        )
    )
    # Affiliate ID Careerjet (параметр affid) — регистрация: https://www.careerjet.de/partners/
    source_careerjet_api_key: str | None = field(
        default_factory=lambda: os.getenv("SOURCE_CAREERJET_API_KEY")
    )
    # Careerjet отклоняет запросы без Referer ("Undeclared referrer").
    source_careerjet_referer: str = field(
        default_factory=lambda: os.getenv("SOURCE_CAREERJET_REFERER", "http://localhost:8000/")
    )
    # Размер фрагмента описания вакансии (символов).
    # Больше символов → нормализатор получает больше контекста для сигналов.
    source_careerjet_fragment_size: int = field(
        default_factory=lambda: _env_int("SOURCE_CAREERJET_FRAGMENT_SIZE", 500)
    )
    # Языковые индексы Careerjet для всемирно-удалённого поиска (по одному запросу на
    # локаль, результаты объединяются). uk_UA даёт украиноязычный индекс — он нужен
    # профилю без английского и без немецкого. Поиск по Германии всегда идёт в de_DE.
    source_careerjet_remote_locales: str = field(
        default_factory=lambda: os.getenv(
            "SOURCE_CAREERJET_REMOTE_LOCALES", "en_GB:Remote,uk_UA:Ukraine"
        )
    )

    # --- EURES ---
    source_eures_enabled: bool = field(default_factory=lambda: _env_bool("SOURCE_EURES_ENABLED", False))
    source_eures_base_url: str = field(
        default_factory=lambda: os.getenv(
            "SOURCE_EURES_BASE_URL",
            "https://jobsearch.api.eures.europa.eu/datamodel/v2/JobSearch",
        )
    )
    # API-ключ EURES — регистрация бесплатна: https://eures.europa.eu/en/find-a-job/eures-job-search-api
    source_eures_api_key: str | None = field(
        default_factory=lambda: os.getenv("SOURCE_EURES_API_KEY")
    )

    # --- Remotive ---
    source_remotive_enabled: bool = field(
        default_factory=lambda: _env_bool("SOURCE_REMOTIVE_ENABLED", False)
    )
    source_remotive_base_url: str = field(
        default_factory=lambda: os.getenv(
            "SOURCE_REMOTIVE_BASE_URL",
            "https://remotive.com/api/remote-jobs",
        )
    )

    # --- Adzuna ---
    # Ключи берём без префикса SOURCE_, как задал пользователь в .env
    source_adzuna_enabled: bool = field(
        default_factory=lambda: _env_bool("SOURCE_ADZUNA_ENABLED", True)
    )
    source_adzuna_base_url: str = field(
        default_factory=lambda: os.getenv(
            "SOURCE_ADZUNA_BASE_URL",
            "https://api.adzuna.com/v1/api/jobs/de/search",
        )
    )
    adzuna_app_id: str | None = field(default_factory=lambda: os.getenv("ADZUNA_APP_ID"))
    adzuna_app_key: str | None = field(default_factory=lambda: os.getenv("ADZUNA_APP_KEY"))

    # --- Jooble ---
    source_jooble_enabled: bool = field(default_factory=lambda: _env_bool("SOURCE_JOOBLE_ENABLED", True))
    source_jooble_base_url: str = field(
        default_factory=lambda: os.getenv("SOURCE_JOOBLE_BASE_URL", "https://de.jooble.org/api")
    )
    jooble_api_key: str | None = field(default_factory=lambda: os.getenv("JOOBLE_API_KEY"))
    # Бесплатный ключ Jooble — 100 запросов в сутки на страну (сброс в полночь UTC).
    # План профиля по двенадцати городам — больше сотни запросов, и без этого
    # потолка один поиск сжигал бы суточный лимит целиком.
    source_jooble_max_requests_per_run: int = field(
        default_factory=lambda: max(0, _env_int("SOURCE_JOOBLE_MAX_REQUESTS_PER_RUN", 30))
    )
    # Сколько вакансий просить за один запрос. Квота считает запросы, а не
    # вакансии: одна страница на 100 дешевле четырёх страниц по 25.
    source_jooble_results_per_page: int = field(
        default_factory=lambda: max(1, _env_int("SOURCE_JOOBLE_RESULTS_PER_PAGE", 100))
    )

    # --- RemoteJobs.org ---
    source_remotejobs_enabled: bool = field(default_factory=lambda: _env_bool("SOURCE_REMOTEJOBS_ENABLED", True))
    source_remotejobs_base_url: str = field(
        default_factory=lambda: os.getenv("SOURCE_REMOTEJOBS_BASE_URL", "https://remotejobs.org/api/v1/jobs")
    )

    # --- Arbeitnow ---
    source_arbeitnow_enabled: bool = field(default_factory=lambda: _env_bool("SOURCE_ARBEITNOW_ENABLED", True))
    source_arbeitnow_base_url: str = field(
        default_factory=lambda: os.getenv("SOURCE_ARBEITNOW_BASE_URL", "https://www.arbeitnow.com/api/job-board-api")
    )

    # --- Greenhouse / Lever company job boards ---
    source_greenhouse_enabled: bool = field(default_factory=lambda: _env_bool("SOURCE_GREENHOUSE_ENABLED", True))
    source_greenhouse_base_url: str = field(
        default_factory=lambda: os.getenv("SOURCE_GREENHOUSE_BASE_URL", "https://boards-api.greenhouse.io/v1/boards")
    )
    source_greenhouse_board_tokens: str = field(default_factory=lambda: os.getenv("SOURCE_GREENHOUSE_BOARD_TOKENS", ""))
    source_lever_enabled: bool = field(default_factory=lambda: _env_bool("SOURCE_LEVER_ENABLED", True))
    source_lever_base_url: str = field(
        default_factory=lambda: os.getenv("SOURCE_LEVER_BASE_URL", "https://api.lever.co/v0/postings")
    )
    source_lever_company_slugs: str = field(default_factory=lambda: os.getenv("SOURCE_LEVER_COMPANY_SLUGS", ""))

    # --- HeadHunter ---
    source_hh_enabled: bool = field(default_factory=lambda: _env_bool("SOURCE_HH_ENABLED", True))
    source_hh_base_url: str = field(
        default_factory=lambda: os.getenv("SOURCE_HH_BASE_URL", "https://api.hh.ru")
    )
    source_hh_country_names: str = field(
        default_factory=lambda: os.getenv(
            "SOURCE_HH_COUNTRY_NAMES",
            "Kazakhstan,Kyrgyzstan,Uzbekistan,Georgia,Moldova",
        )
    )

    # --- DOU / Djinni RSS ---
    source_dou_enabled: bool = field(default_factory=lambda: _env_bool("SOURCE_DOU_ENABLED", True))
    source_dou_feed_url: str = field(
        default_factory=lambda: os.getenv("SOURCE_DOU_FEED_URL", "https://jobs.dou.ua/vacancies/feeds/")
    )
    source_djinni_enabled: bool = field(default_factory=lambda: _env_bool("SOURCE_DJINNI_ENABLED", True))
    source_djinni_feed_url: str = field(
        default_factory=lambda: os.getenv("SOURCE_DJINNI_FEED_URL", "https://djinni.co/jobs/rss/")
    )

    # --- Gmail ---
    gmail_account_email: str | None = field(default_factory=lambda: os.getenv("GMAIL_ACCOUNT_EMAIL"))
    gmail_client_id: str | None = field(default_factory=lambda: os.getenv("GMAIL_CLIENT_ID"))
    gmail_client_secret: str | None = field(default_factory=lambda: os.getenv("GMAIL_CLIENT_SECRET"))
    gmail_refresh_token: str | None = field(default_factory=lambda: os.getenv("GMAIL_REFRESH_TOKEN"))

    # --- Telegram ---
    telegram_bot_token: str | None = field(default_factory=lambda: os.getenv("TELEGRAM_BOT_TOKEN"))
    telegram_chat_id: str | None = field(default_factory=lambda: os.getenv("TELEGRAM_CHAT_ID"))

    # --- SMTP notifications ---
    notification_smtp_host: str | None = field(default_factory=lambda: os.getenv("NOTIFICATION_SMTP_HOST"))
    notification_smtp_port: int = field(
        default_factory=lambda: _env_int("NOTIFICATION_SMTP_PORT", 587)
    )
    notification_smtp_user: str | None = field(default_factory=lambda: os.getenv("NOTIFICATION_SMTP_USER"))
    notification_smtp_password: str | None = field(default_factory=lambda: os.getenv("NOTIFICATION_SMTP_PASSWORD"))
    notification_email_from: str | None = field(default_factory=lambda: os.getenv("NOTIFICATION_EMAIL_FROM"))
    notification_email_to: str | None = field(default_factory=lambda: os.getenv("NOTIFICATION_EMAIL_TO"))

    # --- LLM ---
    openai_api_key: str | None = field(default_factory=lambda: os.getenv("OPENAI_API_KEY"))
    openai_model: str = field(
        default_factory=lambda: os.getenv("OPENAI_MODEL", "gpt-4o-mini")
    )
    llm_timeout_seconds: float = field(
        default_factory=lambda: _env_float("OPENAI_TIMEOUT_SECONDS", _env_float("LLM_TIMEOUT_SECONDS", 45.0))
    )

    @property
    def package_root(self) -> Path:
        return Path(__file__).resolve().parent.parent

    @property
    def templates_dir(self) -> Path:
        return self.package_root / "templates"

    @property
    def static_dir(self) -> Path:
        return self.package_root / "static"

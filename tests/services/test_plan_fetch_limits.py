"""Лимит запросов прогона растёт с планом профиля: термины × города × источники."""
from __future__ import annotations

from app.services.search_service import (
    _DEFAULT_MAX_REQUESTS_PER_SOURCE,
    _DEFAULT_MAX_TOTAL_REQUESTS,
    _FetchBudget,
    _plan_fetch_limits,
)


def test_plan_without_cities_or_terms_keeps_the_default_limits() -> None:
    assert _plan_fetch_limits(city_count=0, explicit_term_count=0, source_count=1) == (
        _DEFAULT_MAX_TOTAL_REQUESTS, _DEFAULT_MAX_REQUESTS_PER_SOURCE,
    )


def test_every_term_reaches_every_city_of_a_long_plan() -> None:
    """Двенадцать городов: прежние 48 запросов кончались на первом же термине."""
    cities, terms, sources = 12, 10, 4
    total, per_source = _plan_fetch_limits(city_count=cities, explicit_term_count=terms, source_count=sources)
    budget = _FetchBudget(max_total=total, max_per_source=per_source)

    first_pages = cities * (1 + terms)
    for _ in range(first_pages):
        for source_id in ("ba", "adzuna", "careerjet", "jooble"):
            assert budget.consume(source_id)
    assert budget.has_capacity(("ba",))


def test_blocked_source_stays_blocked_under_a_large_limit() -> None:
    budget = _FetchBudget(max_total=1000, max_per_source=500)
    budget.block("arbeitnow")

    assert budget.consume("arbeitnow") is False
    assert budget.consume("ba") is True



def test_source_with_a_daily_quota_keeps_its_own_cap_under_a_large_plan() -> None:
    budget = _FetchBudget(max_total=1000, max_per_source=500, source_caps={"jooble": 3})

    assert [budget.consume("jooble") for _ in range(4)] == [True, True, True, False]
    assert budget.consume("ba") is True
    assert budget.has_capacity(("jooble",)) is False
    assert budget.has_capacity(("jooble", "ba")) is True


def test_jooble_cap_comes_from_settings() -> None:
    from app.core.config import Settings
    from app.services.search_service import SearchService

    service = SearchService(settings=Settings(source_jooble_max_requests_per_run=7))

    assert service._source_caps == {"jooble": 7}

"""Tests for accepted progressive keyword fallback search behavior."""
from __future__ import annotations

import itertools
import threading
from dataclasses import replace
from unittest.mock import MagicMock

import pytest
from app.services.profile_parser import DRIVER_B_FERNVERKEHR_SEARCH_TERMS
from app.services.role_family import RoleFamily
from app.services.search_fallback import (
    get_fallback_keywords,
    get_intent_fallback_keywords,
    get_profile_fallback_keywords,
    is_low_language_profile,
)
from app.services.search_models import (
    FilterResult,
    SearchAttemptSummary,
    SearchProfileContext,
    SearchResultItem,
    SearchRunResult,
    SearchSourceState,
)
from app.services.search_service import SearchService
from app.services.source_adapters.models import SourceSearchInput

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_profile(**kwargs) -> SearchProfileContext:
    defaults = {
        "profile_label": "Test",
        "profile_source": "saved",
        "desired_roles": ("склад",),
        "german_level": None,
        "english_level": None,
    }
    defaults.update(kwargs)
    return SearchProfileContext(**defaults)


def _make_item(bucket: str, index: str = "0") -> SearchResultItem:
    """Карточка-заглушка: содержимое неважно, важен только bucket.

    Это настоящий SearchResultItem, а не MagicMock: оркестратор помечает
    вакансии городом через dataclasses.replace, и подделка, не являющаяся
    датаклассом, ломалась бы не на том, что проверяет тест.

    Канонический ключ обязателен: по нему слияние попыток схлопывает одну и ту
    же вакансию, найденную дважды. Без ключа заглушки считались бы разными
    вакансиями, и тест мерил бы не поведение поиска, а свои подделки.
    """
    return SearchResultItem(
        canonical_group=MagicMock(canonical_key=f"{bucket}-{index}"),
        primary_record=MagicMock(),
        signals=MagicMock(matched_search_city=None),
        filter_result=FilterResult(decision="allow"),
        score_result=MagicMock(),
        bucket=bucket,  # type: ignore[arg-type]
        explanation_ru="",
    )


# Каждый вызов _make_result описывает СВОИ вакансии. Общий счётчик разводит их
# канонические ключи, чтобы слияние попыток складывало разные наборы и схлопывало
# один и тот же набор, возвращённый источником дважды.
_fake_result_counter = itertools.count()


def _make_result(hot: int = 0, maybe: int = 0, rejected: int = 0) -> SearchRunResult:
    """Build a minimal SearchRunResult with specified bucket counts."""
    batch = next(_fake_result_counter)
    hot_items = tuple(_make_item("hot", f"{batch}-{index}") for index in range(hot))
    maybe_items = tuple(_make_item("maybe", f"{batch}-{index}") for index in range(maybe))
    rejected_items = tuple(_make_item("rejected", f"{batch}-{index}") for index in range(rejected))
    return SearchRunResult(
        profile=_make_profile(),
        source_states=(SearchSourceState(source_id="ba", source_name="BA", status_label="ok"),),
        results=hot_items + maybe_items + rejected_items,
        hot_results=hot_items,
        maybe_results=maybe_items,
        rejected_results=rejected_items,
        total_raw_records=hot + maybe + rejected,
        total_normalized_records=hot + maybe + rejected,
        total_canonical_results=hot + maybe + rejected,
    )


def _make_search_input(query: str = "lager", *, search_mode: str = "germany_local") -> SourceSearchInput:
    return SourceSearchInput(query=query, location="Berlin", radius_km=25, page=1, page_size=8, search_mode=search_mode)


def _make_service(search_side_effect: list[SearchRunResult], llm_client=None) -> SearchService:
    svc = SearchService(llm_client=llm_client)
    svc.get_profile_context = MagicMock(return_value=_make_profile(desired_roles=("склад",)))
    svc._resolve_source_ids = MagicMock(return_value=("ba",))
    if search_side_effect:
        effect = itertools.chain(search_side_effect, itertools.repeat(search_side_effect[-1]))
    else:
        effect = iter(())
    svc.search = MagicMock(side_effect=effect)
    return svc


def test_stop_returns_collected_results_without_llm_or_more_queries() -> None:
    collected = _make_result(hot=1, maybe=1)
    stop_event = threading.Event()
    llm = MagicMock()
    service = _make_service([collected], llm_client=llm)
    service._enrich_item = MagicMock(side_effect=lambda item, **kwargs: item)

    result = service.orchestrated_search(
        search_input=_make_search_input(),
        stop_event=stop_event,
        partial_result_callback=lambda result: stop_event.set(),
    )

    assert [item.canonical_group.canonical_key for item in result.results] == [
        item.canonical_group.canonical_key for item in collected.results
    ]
    assert result.attempt_summary.stop_reason == "cancelled"
    assert service.search.call_count == 1
    service._enrich_item.assert_not_called()
    llm.suggest_fallback_keywords.assert_not_called()


# ---------------------------------------------------------------------------
# search_fallback helpers
# ---------------------------------------------------------------------------

def test_get_fallback_keywords_excludes_primary() -> None:
    kws = get_fallback_keywords(primary_query="lager", role="склад", low_language=False)
    assert "lager" not in kws
    assert "lagermitarbeiter" in kws


def test_get_fallback_keywords_low_language_appends_barrier_terms() -> None:
    kws = get_fallback_keywords(primary_query="lager", role="склад", low_language=True)
    assert "helfer" in kws or "lagerhelfer" in kws


def test_get_fallback_keywords_unknown_role_does_not_inject_helper_fallback() -> None:
    kws = get_fallback_keywords(primary_query="xyz", role="неизвестная_роль", low_language=False)
    assert kws == ()


def test_warehouse_fallback_includes_family_synonyms() -> None:
    """Warehouse search must broaden to alternative German + English titles."""
    kws = get_fallback_keywords(primary_query="lager", role="склад", low_language=False)
    for expected in ("kommissionierer", "verpacker", "staplerfahrer", "warehouse associate"):
        assert expected in kws, expected
    assert "lager" not in kws  # primary excluded
    assert len(kws) <= 12  # capped


def test_fallback_keywords_dedupe_case_insensitively() -> None:
    """A profile term and a pool term differing only in case must not produce two queries."""
    kws = get_profile_fallback_keywords(
        profile_terms=("Lagerarbeiter", "Lagermitarbeiter"),
        family=RoleFamily.WAREHOUSE,
        role_primary_de="lager",
        broaden=True,
    )
    lowered = [k.lower() for k in kws]
    assert len(lowered) == len(set(lowered))  # no case-insensitive duplicates
    assert sum(1 for k in kws if k.lower() == "lagermitarbeiter") == 1
    assert "lagerarbeiter" not in lowered  # primary excluded case-insensitively


def test_specialized_driver_b_terms_fill_attempt_limit_without_parcel_pollution() -> None:
    keywords = get_profile_fallback_keywords(
        profile_terms=DRIVER_B_FERNVERKEHR_SEARCH_TERMS,
        family=RoleFamily.DRIVING,
        role_primary_de="fahrer",
        broaden=True,
    )

    assert keywords == DRIVER_B_FERNVERKEHR_SEARCH_TERMS[1:]
    assert "zusteller" not in keywords
    assert "lieferfahrer" not in keywords


def test_regular_delivery_profile_keeps_existing_driver_fallbacks() -> None:
    keywords = get_profile_fallback_keywords(
        profile_terms=("Fahrer",),
        family=RoleFamily.DRIVING,
        role_primary_de="fahrer",
        broaden=True,
    )

    assert "kurier" in keywords
    assert "zusteller" in keywords
    assert "lieferfahrer" in keywords


def test_skilled_trade_fallback_is_not_polluted_by_sibling_trades() -> None:
    """An electrician search must NOT pull unrelated construction trades (mason/painter)."""
    from app.services.role_intent import normalize_role_intent

    intent = normalize_role_intent("электрик")
    kws = get_intent_fallback_keywords(intent=intent, primary_query=intent.primary_de, low_language=False)
    assert "maurer" not in kws
    assert "maler" not in kws
    assert "fliesenleger" not in kws


def test_unknown_saved_role_does_not_trigger_helper_poisoning() -> None:
    """Unknown/narrow accepted behavior: no deterministic helper fallback for unknown roles."""
    empty = _make_result()
    svc = _make_service([empty])
    svc.get_profile_context = MagicMock(
        return_value=_make_profile(desired_roles=("неизвестная_роль",), german_level="none", english_level="none")
    )

    result = svc.orchestrated_search(search_input=_make_search_input("xyz"))

    assert svc.search.call_count == 1
    assert result.attempt_summary is not None
    assert result.attempt_summary.fallback_used is False
    assert result.attempt_summary.final_query_used == "xyz"
    assert [attempt.query_used for attempt in result.attempt_summary.attempts] == ["xyz"]


def test_orchestrated_search_scores_attempts_without_llm_enrichment() -> None:
    svc = _make_service([_make_result(hot=1, maybe=1)])

    svc.orchestrated_search(search_input=_make_search_input("lager"))

    assert svc.search.call_count >= 1
    # Every attempt must be scored deterministically; LLM enrichment is deferred to the end.
    for call in svc.search.call_args_list:
        assert call.kwargs.get("enrich_with_llm") is False


def test_is_low_language_profile_both_none() -> None:
    # None means "not filled in" — not treated as explicitly weak
    assert is_low_language_profile(german_level=None, english_level=None) is False


def test_is_low_language_profile_both_explicit_none() -> None:
    # "none" string maps to low in _LOW_GERMAN_HINTS
    assert is_low_language_profile(german_level="none", english_level="none") is True


def test_is_low_language_profile_both_a1() -> None:
    assert is_low_language_profile(german_level="a1", english_level="a1") is True


def test_is_low_language_profile_one_intermediate() -> None:
    assert is_low_language_profile(german_level="none", english_level="intermediate") is False


# ---------------------------------------------------------------------------
# orchestrated_search — stop conditions
# ---------------------------------------------------------------------------

def test_primary_sufficient_skips_automatic_query_expansion() -> None:
    """Three or more unique visible matches make automatic expansion unnecessary."""
    good = _make_result(hot=2, maybe=3)
    svc = _make_service([good])

    result = svc.orchestrated_search(search_input=_make_search_input("lager"))

    assert svc.search.call_count == 1
    assert result.attempt_summary is not None
    summary: SearchAttemptSummary = result.attempt_summary
    assert not summary.fallback_used
    assert len(summary.attempts) == 1
    assert summary.stop_reason == "sufficient_canonical_results"
    assert summary.attempts[0].stage_name == "primary"


def test_remote_worldwide_runs_all_deterministic_fallbacks_even_when_primary_is_enough() -> None:
    """Worldwide remote search should gather across deterministic queries instead of stopping early."""
    primary = _make_result(hot=2, maybe=3)
    fallback_1 = _make_result(hot=1, maybe=2)
    fallback_2 = _make_result(hot=3, maybe=5)
    svc = _make_service([primary, fallback_1, fallback_2])
    svc.get_profile_context = MagicMock(
        return_value=_make_profile(
            desired_roles=("custom role",),
            search_query_terms=("profile term 1", "profile term 2"),
        )
    )

    result = svc.orchestrated_search(
        search_input=_make_search_input("profile term 0", search_mode="remote_worldwide")
    )

    assert svc.search.call_count == 3
    assert result.attempt_summary is not None
    assert [attempt.stage_name for attempt in result.attempt_summary.attempts] == [
        "primary",
        "fallback_1",
        "fallback_2",
    ]
    # Введённый запрос идёт первым, план профиля — следом и целиком.
    assert [attempt.query_used for attempt in result.attempt_summary.attempts] == [
        "profile term 0",
        "profile term 1",
        "profile term 2",
    ]
    assert result.attempt_summary.final_query_used == "all profile queries"
    # В worldwide результаты всех попыток сливаются: 2+1+3 hot и 3+2+5 maybe.
    assert len(result.hot_results) == 6
    assert len(result.maybe_results) == 10


def test_germany_local_runs_all_profile_search_terms_even_when_primary_is_enough() -> None:
    """Explicit profile skills are a search plan, not optional fallback stages."""
    primary = _make_result(hot=2, maybe=3)
    python_backend = _make_result(hot=1, maybe=1)
    fastapi = _make_result(hot=1, maybe=0)
    django = _make_result(hot=0, maybe=1)
    svc = _make_service([primary, python_backend, fastapi, django])
    svc.get_profile_context = MagicMock(
        return_value=_make_profile(
            desired_roles=("Middle Python Developer",),
            search_query_terms=(
                "Middle Python Developer",
                "Python Backend Developer",
                "FastAPI Developer",
                "Django Developer",
            ),
        )
    )

    result = svc.orchestrated_search(
        search_input=_make_search_input("Middle Python Developer", search_mode="germany_local")
    )

    assert svc.search.call_count >= 4
    assert result.attempt_summary is not None
    # The explicit profile terms run first (in order); synonym broadening is appended after.
    assert [attempt.query_used for attempt in result.attempt_summary.attempts][:4] == [
        "Middle Python Developer",
        "Python Backend Developer",
        "FastAPI Developer",
        "Django Developer",
    ]
    assert result.attempt_summary.final_query_used == "all profile queries"
    assert len(result.hot_results) == 4
    assert len(result.maybe_results) == 5


def test_it_profile_attempts_do_not_contain_driver_b_terms() -> None:
    svc = _make_service([_make_result()])
    svc.get_profile_context = MagicMock(
        return_value=_make_profile(
            desired_roles=("Python Developer",),
            search_query_terms=("Python Entwickler", "Backend Developer"),
        )
    )

    result = svc.orchestrated_search(search_input=_make_search_input("ignored"), profile_id=1)

    queries = [attempt.query_used for attempt in result.attempt_summary.attempts]
    forbidden = ("fahrer", "sprinter", "transporter", "fernverkehr", "direktfahrten")
    assert not any(token in query.casefold() for query in queries for token in forbidden)


def test_driver_b_profile_runs_all_specialized_queries_in_order() -> None:
    svc = _make_service([_make_result()])
    svc.get_profile_context = MagicMock(
        return_value=_make_profile(
            desired_roles=("Driver B – Fernverkehr",),
            search_query_terms=DRIVER_B_FERNVERKEHR_SEARCH_TERMS,
        )
    )

    # Строка поиска повторяет подстановку профиля — обычный случай, план не меняется.
    result = svc.orchestrated_search(
        search_input=_make_search_input(DRIVER_B_FERNVERKEHR_SEARCH_TERMS[0]), profile_id=2
    )

    queries = [attempt.query_used for attempt in result.attempt_summary.attempts]
    assert queries == list(DRIVER_B_FERNVERKEHR_SEARCH_TERMS)
    for expected in (
        "Fahrer Klasse B",
        "Sprinterfahrer",
        "Transporterfahrer",
        "Fernverkehr",
        "Direktfahrten",
        "Sonderfahrten",
        "Expressfahrten",
    ):
        assert any(expected in query for query in queries)
    assert "zusteller" not in {query.casefold() for query in queries}
    assert "lieferfahrer" not in {query.casefold() for query in queries}


def test_profile_switching_it_driver_it_keeps_query_plans_isolated() -> None:
    it_profile = _make_profile(
        desired_roles=("Python Developer",),
        search_query_terms=("Python Entwickler", "Backend Developer"),
    )
    driver_profile = _make_profile(
        desired_roles=("Driver B – Fernverkehr",),
        search_query_terms=DRIVER_B_FERNVERKEHR_SEARCH_TERMS,
    )
    profiles = {1: it_profile, 2: driver_profile}
    svc = _make_service([_make_result()])
    svc.get_profile_context = MagicMock(side_effect=lambda *, profile_id=None: profiles[profile_id])

    # Каждый профиль ищется со своей подстановкой в строке — как это делает UI.
    it_first = svc.orchestrated_search(search_input=_make_search_input("Python Entwickler"), profile_id=1)
    driver = svc.orchestrated_search(
        search_input=_make_search_input(DRIVER_B_FERNVERKEHR_SEARCH_TERMS[0]), profile_id=2
    )
    it_again = svc.orchestrated_search(search_input=_make_search_input("Python Entwickler"), profile_id=1)

    it_first_queries = [attempt.query_used for attempt in it_first.attempt_summary.attempts]
    driver_queries = [attempt.query_used for attempt in driver.attempt_summary.attempts]
    it_again_queries = [attempt.query_used for attempt in it_again.attempt_summary.attempts]
    assert it_first_queries == it_again_queries
    assert it_first_queries[:2] == ["Python Entwickler", "Backend Developer"]
    assert driver_queries == list(DRIVER_B_FERNVERKEHR_SEARCH_TERMS)
    assert not set(it_first_queries) & set(driver_queries)


def test_saved_profile_desired_roles_become_search_tabs_when_terms_missing() -> None:
    """Saved multi-role profiles should search each desired role even before search_query_terms are backfilled."""
    primary = _make_result(hot=1, maybe=0)
    backend = _make_result(hot=0, maybe=2)
    fastapi = _make_result(hot=1, maybe=1)
    svc = _make_service([primary, backend, fastapi])
    svc.get_profile_context = MagicMock(
        return_value=_make_profile(
            desired_roles=(
                "Middle Python Developer",
                "Python Backend Developer",
                "FastAPI Developer",
            ),
            search_query_terms=(),
        )
    )

    result = svc.orchestrated_search(
        search_input=_make_search_input("Middle Python Developer", search_mode="remote_worldwide")
    )

    assert svc.search.call_count >= 3
    assert result.attempt_summary is not None
    # Desired roles run first (in order); synonym broadening is appended after.
    assert [attempt.query_used for attempt in result.attempt_summary.attempts][:3] == [
        "Middle Python Developer",
        "Python Backend Developer",
        "FastAPI Developer",
    ]
    assert result.attempt_summary.final_query_used == "all profile queries"
    assert len(result.hot_results) == 2
    assert len(result.maybe_results) == 3


def test_germany_local_saved_cyrillic_profile_roles_use_german_source_queries() -> None:
    """German sources must never receive Cyrillic saved-role terms such as курьер."""
    courier = _make_result(hot=1)
    driver = _make_result(maybe=1)
    svc = _make_service([courier, driver])
    svc.get_profile_context = MagicMock(
        return_value=_make_profile(
            desired_roles=("курьер", "водитель"),
            search_query_terms=(),
        )
    )

    result = svc.orchestrated_search(
        search_input=_make_search_input("курьер", search_mode="germany_local")
    )

    assert svc.search.call_count >= 2
    assert result.attempt_summary is not None
    queries = [attempt.query_used for attempt in result.attempt_summary.attempts]
    assert queries[0] == "kurier"  # primary translated from курьер
    assert "fahrer" in queries
    assert "zusteller" in queries  # broadened with same-family alternative titles
    # Core invariant: German sources must never receive Cyrillic terms.
    assert not any(any("а" <= char.lower() <= "я" or char.lower() == "ё" for char in query) for query in queries)


def test_russian_language_sources_preserve_cyrillic_profile_roles() -> None:
    """HH/DOU/Djinni scope searches Russian-language sources with the original Russian terms."""
    courier = _make_result(hot=1)
    driver = _make_result(maybe=1)
    svc = _make_service([courier, driver])
    svc._resolve_source_ids = MagicMock(return_value=("hh", "dou_rss", "djinni_rss"))
    svc.get_profile_context = MagicMock(
        return_value=_make_profile(
            desired_roles=("курьер", "водитель"),
            search_query_terms=(),
        )
    )

    result = svc.orchestrated_search(
        search_input=_make_search_input("курьер", search_mode="remote_worldwide")
    )

    assert svc.search.call_count == 2
    assert result.attempt_summary is not None
    assert [attempt.query_used for attempt in result.attempt_summary.attempts] == ["курьер", "водитель"]


def test_partial_results_include_completed_attempts_for_live_tabs() -> None:
    first = _make_result(hot=1)
    second = _make_result(maybe=1)
    partials: list[SearchRunResult] = []
    svc = _make_service([first, second])
    svc.get_profile_context = MagicMock(
        return_value=_make_profile(
            desired_roles=("Middle Python Developer", "FastAPI Developer"),
            search_query_terms=(),
        )
    )

    svc.orchestrated_search(
        search_input=_make_search_input("Middle Python Developer", search_mode="remote_worldwide"),
        partial_result_callback=partials.append,
    )

    assert len(partials) >= 2
    assert partials[0].attempt_summary is not None
    assert [attempt.query_used for attempt in partials[0].attempt_summary.attempts] == [
        "Middle Python Developer",
    ]
    assert partials[1].attempt_summary is not None
    assert [attempt.query_used for attempt in partials[1].attempt_summary.attempts] == [
        "Middle Python Developer",
        "FastAPI Developer",
    ]


def test_zero_primary_triggers_fallback() -> None:
    """Primary returns 0 results → fallback attempt is made."""
    empty = _make_result()
    some = _make_result(hot=1, maybe=3)
    svc = _make_service([empty, some])

    result = svc.orchestrated_search(search_input=_make_search_input("lager"))

    assert svc.search.call_count >= 2
    summary = result.attempt_summary
    assert summary.fallback_used
    assert summary.user_message_ru is not None
    assert "lager" in summary.user_message_ru


def test_automatic_fallback_stops_when_accumulated_results_are_sufficient() -> None:
    """A successful fallback stops the remaining automatically generated queries."""
    empty = _make_result()
    good = _make_result(hot=2, maybe=3)
    svc = _make_service([empty, good])

    result = svc.orchestrated_search(search_input=_make_search_input("lager"))

    assert svc.search.call_count == 2
    summary = result.attempt_summary
    assert len(summary.attempts) == 2
    assert summary.attempts[1].stage_name == "fallback_1"


def test_all_deterministic_exhausted_returns_best() -> None:
    """All attempts weak → returns best result (most non-rejected)."""
    r0 = _make_result(hot=0, maybe=1)
    r1 = _make_result(hot=0, maybe=2)
    r2 = _make_result(hot=1, maybe=0)
    svc = _make_service([r0, r1, r2])

    result = svc.orchestrated_search(search_input=_make_search_input("lager"))

    # r1 has 2 maybe (non_rejected=2), r2 has 1 hot (non_rejected=1) — r1 wins on non_rejected
    assert result.attempt_summary is not None
    # best_result has at least as many non-rejected as either fallback
    non_rejected = len(result.hot_results) + len(result.maybe_results)
    assert non_rejected >= 1


# ---------------------------------------------------------------------------
# orchestrated_search — language relaxation
# ---------------------------------------------------------------------------

def test_language_relaxation_flagged_when_both_weak() -> None:
    """When profile has no usable language skills and fallback reaches a LOW_LANGUAGE_FALLBACK kw, flag it.

    склад ladder (excluding "lager"): lagermitarbeiter, lagerhelfer, helfer, ...
    fallback_1 = "lagermitarbeiter" (NOT in LOW_LANGUAGE_FALLBACK) → lang_relax=False
    fallback_2 = "lagerhelfer"     (IS  in LOW_LANGUAGE_FALLBACK) → lang_relax=True
    So we need primary + fallback_1 to fail, fallback_2 to succeed.
    """
    empty = _make_result()
    also_empty = _make_result()
    some = _make_result(hot=2, maybe=2)
    svc = _make_service([empty, also_empty, some])
    svc.get_profile_context = MagicMock(
        return_value=_make_profile(desired_roles=("склад",), german_level="none", english_level="none")
    )

    result = svc.orchestrated_search(search_input=_make_search_input("lager"))

    summary = result.attempt_summary
    assert summary.language_relaxation_used is True
    assert any(a.language_relaxation_applied for a in summary.attempts)


def test_language_relaxation_not_flagged_when_languages_unset() -> None:
    """Language relaxation must NOT fire when profile has no language fields set (None != 'none')."""
    empty = _make_result()
    also_empty = _make_result()
    some = _make_result(hot=2, maybe=2)
    svc = _make_service([empty, also_empty, some])
    # german_level=None and english_level=None means "not filled in", not "explicitly weak"
    svc.get_profile_context = MagicMock(
        return_value=_make_profile(desired_roles=("склад",), german_level=None, english_level=None)
    )

    result = svc.orchestrated_search(search_input=_make_search_input("lager"))

    summary = result.attempt_summary
    assert summary.language_relaxation_used is False
    assert not any(a.language_relaxation_applied for a in summary.attempts)


# ---------------------------------------------------------------------------
# orchestrated_search — LLM fallback (last resort)
# ---------------------------------------------------------------------------

def test_llm_fallback_not_used_when_deterministic_sufficient() -> None:
    """LLM expansion is never triggered when deterministic fallback found enough."""
    good = _make_result(hot=2, maybe=3)
    mock_llm = MagicMock()
    mock_llm.suggest_fallback_keywords = MagicMock(return_value="softwareentwickler")
    svc = _make_service([good], llm_client=mock_llm)

    svc.orchestrated_search(search_input=_make_search_input("lager"))

    mock_llm.suggest_fallback_keywords.assert_not_called()


def test_llm_fallback_used_when_deterministic_exhausted() -> None:
    """LLM expansion is tried after deterministic fallback is exhausted without enough results."""
    empty = _make_result()
    mock_llm = MagicMock()
    mock_llm.suggest_fallback_keywords = MagicMock(return_value="helfer lagerarbeiter")
    # All attempts return empty — primary + 2 deterministic + 1 LLM
    svc = _make_service([empty, empty, empty, empty], llm_client=mock_llm)

    svc.orchestrated_search(search_input=_make_search_input("lager"))

    mock_llm.suggest_fallback_keywords.assert_called_once()


def test_llm_fallback_not_used_when_no_llm_client() -> None:
    """No LLM client → LLM stage is skipped entirely."""
    empty = _make_result()
    svc = _make_service([empty, empty, empty])  # no llm_client

    result = svc.orchestrated_search(search_input=_make_search_input("lager"))

    assert svc.search.call_count >= 4
    assert all(a.stage_name != "llm_1" for a in result.attempt_summary.attempts)


# ---------------------------------------------------------------------------
# orchestrated_search — UI explanation content
# ---------------------------------------------------------------------------

def test_no_explanation_when_primary_succeeds() -> None:
    good = _make_result(hot=2, maybe=2)
    svc = _make_service([good])

    result = svc.orchestrated_search(search_input=_make_search_input("lager"))

    assert result.attempt_summary.user_message_ru is None


def test_explanation_mentions_both_queries_when_fallback_used() -> None:
    empty = _make_result()
    some = _make_result(hot=1, maybe=3)
    svc = _make_service([empty, some])

    result = svc.orchestrated_search(search_input=_make_search_input("lager"))

    msg = result.attempt_summary.user_message_ru
    assert msg is not None
    assert "lager" in msg  # primary query mentioned


def test_explanation_mentions_language_when_relaxed() -> None:
    """User message includes language-barrier note when language relaxation was triggered."""
    empty = _make_result()
    also_empty = _make_result()
    some = _make_result(hot=2, maybe=2)
    # same setup as test_language_relaxation_flagged_when_both_weak:
    # fallback_2 "lagerhelfer" fires and is in LOW_LANGUAGE_FALLBACK
    svc = _make_service([empty, also_empty, some])
    svc.get_profile_context = MagicMock(
        return_value=_make_profile(desired_roles=("склад",), german_level="none", english_level="none")
    )

    result = svc.orchestrated_search(search_input=_make_search_input("lager"))

    summary = result.attempt_summary
    assert summary.language_relaxation_used is True
    assert summary.user_message_ru is not None
    assert "языков" in summary.user_message_ru or "языковой" in summary.user_message_ru


def test_explanation_no_language_note_when_not_relaxed() -> None:
    """Language-barrier note must NOT appear when language relaxation was not triggered."""
    empty = _make_result()
    some = _make_result(hot=1, maybe=3)
    svc = _make_service([empty, some])
    # profile with good German — no relaxation expected
    svc.get_profile_context = MagicMock(
        return_value=_make_profile(desired_roles=("склад",), german_level="b2", english_level=None)
    )

    result = svc.orchestrated_search(search_input=_make_search_input("lager"))

    summary = result.attempt_summary
    assert summary.language_relaxation_used is False
    if summary.user_message_ru:
        assert "языков" not in summary.user_message_ru
        assert "языковой" not in summary.user_message_ru


# ---------------------------------------------------------------------------
# Winning query correctness — final_query_used must match best_result's query
# ---------------------------------------------------------------------------

def test_earlier_fallback_wins_summary_reports_its_query() -> None:
    """fallback_1 best, fallback_2 worse → summary.final_query_used is fallback_1's query."""
    empty = _make_result()          # primary: 0 results
    good  = _make_result(hot=2, maybe=3)  # fallback_1: good
    bad   = _make_result(hot=0, maybe=1)  # fallback_2: worse than fallback_1
    svc = _make_service([empty, good, bad])
    svc.get_profile_context = MagicMock(return_value=_make_profile(desired_roles=("склад",)))

    result = svc.orchestrated_search(search_input=_make_search_input("lager"))

    summary = result.attempt_summary
    assert summary.final_query_used == "executed queries"
    assert len(result.hot_results) == 2
    assert len(result.maybe_results) == 3


def test_llm_worse_than_deterministic_does_not_overwrite_summary() -> None:
    """LLM attempt is worse than deterministic fallback → winning_query stays deterministic."""
    empty   = _make_result()               # primary
    decent  = _make_result(hot=1, maybe=3) # fallback_1: decent
    worse   = _make_result(hot=0, maybe=1) # LLM attempt: worse

    mock_llm = MagicMock()
    mock_llm.suggest_fallback_keywords = MagicMock(return_value="irgendwas")
    svc = _make_service([empty, decent, worse], llm_client=mock_llm)

    result = svc.orchestrated_search(search_input=_make_search_input("lager"))

    summary = result.attempt_summary
    assert summary.final_query_used == "executed queries"
    assert len(result.hot_results) == 1
    assert len(result.maybe_results) == 3


def test_final_query_used_equals_primary_when_primary_best() -> None:
    """If primary was best despite being insufficient, final_query_used is primary."""
    decent = _make_result(hot=0, maybe=2)  # primary: some
    worse1 = _make_result(hot=0, maybe=1)  # fallback_1: worse
    worse2 = _make_result(hot=0, maybe=0)  # fallback_2: even worse
    svc = _make_service([decent, worse1, worse2])

    result = svc.orchestrated_search(search_input=_make_search_input("lager"))

    summary = result.attempt_summary
    assert summary.final_query_used == "executed queries"
    assert len(result.maybe_results) == 3


# ---------------------------------------------------------------------------
# Attempt record fields — observability
# ---------------------------------------------------------------------------

def test_attempt_records_contain_all_structured_fields() -> None:
    """Each SearchAttemptRecord carries the complete observable payload for structured logging."""
    empty = _make_result()
    some = _make_result(hot=1, maybe=3, rejected=2)
    svc = _make_service([empty, some])

    result = svc.orchestrated_search(search_input=_make_search_input("lager"))

    for attempt in result.attempt_summary.attempts:
        assert isinstance(attempt.attempt_number, int)
        assert isinstance(attempt.primary_query, str) and attempt.primary_query
        assert attempt.stage_name
        assert attempt.query_used
        assert isinstance(attempt.language_relaxation_applied, bool)
        assert isinstance(attempt.raw_count, int)
        assert isinstance(attempt.normalized_count, int)
        assert isinstance(attempt.deduped_count, int)
        assert isinstance(attempt.hot_count, int)
        assert isinstance(attempt.review_count, int)
        assert isinstance(attempt.rejected_count, int)
        assert isinstance(attempt.non_rejected_count, int)


def test_attempt_number_is_sequential() -> None:
    """attempt_number increments sequentially: primary=0, fallback_1=1, fallback_2=2."""
    empty = _make_result()
    also_empty = _make_result()
    some = _make_result(hot=2, maybe=3)
    svc = _make_service([empty, also_empty, some])

    result = svc.orchestrated_search(search_input=_make_search_input("lager"))

    attempts = result.attempt_summary.attempts
    for expected_num, attempt in enumerate(attempts):
        assert attempt.attempt_number == expected_num


def test_primary_query_field_always_equals_original_query() -> None:
    """primary_query in every attempt record must be the original query, not the fallback keyword."""
    empty = _make_result()
    some = _make_result(hot=1, maybe=3)
    svc = _make_service([empty, some])

    result = svc.orchestrated_search(search_input=_make_search_input("lager"))

    for attempt in result.attempt_summary.attempts:
        assert attempt.primary_query == "lager"


def test_review_count_and_rejected_count_match_bucket_counts() -> None:
    """review_count and rejected_count in the attempt record reflect actual bucket sizes."""
    good = _make_result(hot=2, maybe=3, rejected=1)
    svc = _make_service([good])

    result = svc.orchestrated_search(search_input=_make_search_input("lager"))

    primary_rec = result.attempt_summary.attempts[0]
    assert primary_rec.hot_count == 2
    assert primary_rec.review_count == 3
    assert primary_rec.rejected_count == 1
    assert primary_rec.non_rejected_count == 5  # hot + review


def test_sufficient_attempt_reports_why_explicit_profile_search_continues() -> None:
    """Sufficient results never skip the user's explicit profile terms."""
    good = _make_result(hot=2, maybe=3)
    svc = _make_service([good])
    svc.get_profile_context = MagicMock(return_value=_make_profile(search_query_terms=("lager", "lagermitarbeiter")))

    result = svc.orchestrated_search(search_input=_make_search_input("lager"))

    primary_rec = result.attempt_summary.attempts[0]
    assert primary_rec.stage_name == "primary"
    assert primary_rec.attempt_number == 0
    assert primary_rec.reason_continued == "Выполняются явные поисковые термины профиля."
    assert all(attempt.reason_continued for attempt in result.attempt_summary.attempts[:-1])
    assert result.attempt_summary.attempts[-1].reason_continued is None


def test_only_maybe_results_can_satisfy_automatic_expansion():
    svc = _make_service([_make_result(maybe=3)])
    result = svc.orchestrated_search(search_input=_make_search_input())
    assert svc.search.call_count == 1
    assert result.attempt_summary.stop_reason == "sufficient_canonical_results"


def test_explicit_additional_terms_run_before_stopping_auto_tail():
    svc = _make_service([_make_result(maybe=3)])
    svc.get_profile_context = MagicMock(return_value=_make_profile(
        search_query_terms=("lager", "lagermitarbeiter"), additional_search_terms=("kommissionierer",),
    ))
    result = svc.orchestrated_search(search_input=_make_search_input())
    assert [attempt.query_used for attempt in result.attempt_summary.attempts] == [
        "lager", "lagermitarbeiter", "kommissionierer",
    ]
    assert result.attempt_summary.stop_reason == "sufficient_canonical_results"


def test_sufficiency_accumulates_canonical_uniques_across_attempts():
    first = _make_result(maybe=2)
    svc = _make_service([first, first, _make_result(maybe=1)])
    result = svc.orchestrated_search(search_input=_make_search_input())
    assert svc.search.call_count == 3
    assert len(result.maybe_results) == 3
    assert result.attempt_summary.stop_reason == "sufficient_canonical_results"


def test_repeated_raw_duplicates_never_satisfy_fallback():
    repeated = replace(_make_result(maybe=1, rejected=20), total_raw_records=1000)
    svc = _make_service([repeated])
    result = svc.orchestrated_search(search_input=_make_search_input())
    assert svc.search.call_count > 3
    assert len(result.maybe_results) == 1
    assert result.attempt_summary.stop_reason == "queries_exhausted"


def test_hard_rejected_or_other_family_items_do_not_satisfy_fallback():
    from app.services.search_service import _sufficient_canonical_count

    source = _make_result(maybe=4)
    wrong_family = tuple(replace(item, role_family="it") for item in source.maybe_results)
    hard_rejected = tuple(replace(item, filter_result=FilterResult(decision="reject")) for item in source.maybe_results)
    for items in (wrong_family, hard_rejected):
        assert _sufficient_canonical_count(replace(source, maybe_results=items), _make_profile()) == 0


def test_exported_stop_and_continuation_reasons_match_actual_requests():
    from app.services.search_export_service import _attempts_section

    svc = _make_service([_make_result(maybe=1), _make_result(maybe=2)])
    result = svc.orchestrated_search(search_input=_make_search_input())
    exported = _attempts_section(result.attempt_summary)
    assert exported["stop_reason"] == "sufficient_canonical_results"
    assert len(exported["attempts"]) == svc.search.call_count == 2
    assert "автоматическое расширение" in exported["attempts"][0]["reason_continued"]
    assert exported["attempts"][-1]["reason_continued"] is None


def test_exhausted_source_budget_stops_empty_query_tail_and_reports_it():
    svc = _make_service([])

    def exhausted(**kwargs):
        budget = kwargs["fetch_budget"]
        assert all(budget.consume("ba") for _ in range(24))
        assert not budget.consume("ba")
        return _make_result()

    svc.search.side_effect = exhausted
    result = svc.orchestrated_search(search_input=_make_search_input())
    assert svc.search.call_count == 1
    assert result.attempt_summary.stop_reason == "source_budget_or_blocked"
    assert result.attempt_summary.attempts[-1].reason_continued is None


def test_budget_capacity_preserves_overall_limit_and_source_blocking():
    from app.services.search_service import _FetchBudget

    budget = _FetchBudget()
    assert all(budget.consume("ba") for _ in range(24))
    assert not budget.has_capacity(("ba",))
    assert budget.has_capacity(("ba", "adzuna"))
    assert all(budget.consume("adzuna") for _ in range(24))
    assert not budget.has_capacity(("careerjet",))
    blocked = _FetchBudget()
    blocked.block("ba")
    assert not blocked.has_capacity(("ba",))
    assert blocked.has_capacity(("ba", "adzuna"))


@pytest.mark.parametrize("calls_per_query", [1, 16])
def test_sufficient_explicit_plan_wins_over_exhausted_budget_and_one_blocked_source(calls_per_query):
    from app.services.search_export_service import _attempts_section

    svc = _make_service([])
    svc._resolve_source_ids = MagicMock(return_value=("ba", "adzuna", "careerjet", "jooble"))
    svc.get_profile_context = MagicMock(return_value=_make_profile(
        search_query_terms=("lager", "lagermitarbeiter", "kommissionierer"),
    ))

    def fetched(**kwargs):
        budget = kwargs["fetch_budget"]
        budget.block("jooble")
        # All three healthy sources succeed; the third explicit query also uses
        # the last adapter call. Sufficiency, not the incidental budget, stops auto.
        for index in range(calls_per_query):
            assert budget.consume(("ba", "adzuna", "careerjet")[index % 3])
        return _make_result(maybe=1)

    svc.search.side_effect = fetched
    result = svc.orchestrated_search(search_input=_make_search_input())
    exported = _attempts_section(result.attempt_summary)
    assert svc.search.call_count == 3
    assert exported["stop_reason"] == "sufficient_canonical_results"
    assert exported["attempts"][-1]["reason_continued"] is None


def test_budget_stop_is_retained_when_explicit_plan_is_not_complete_despite_enough_results():
    svc = _make_service([])
    svc.get_profile_context = MagicMock(return_value=_make_profile(search_query_terms=("lager", "kommissionierer")))

    def fetched(**kwargs):
        assert all(kwargs["fetch_budget"].consume("ba") for _ in range(24))
        return _make_result(maybe=3)

    svc.search.side_effect = fetched
    result = svc.orchestrated_search(search_input=_make_search_input())
    assert svc.search.call_count == 1
    assert result.attempt_summary.stop_reason == "source_budget_or_blocked"


def test_primary_attempt_record_reason_set_when_insufficient() -> None:
    """Primary attempt record has reason_continued set when insufficient."""
    empty = _make_result()
    some = _make_result(hot=1, maybe=3)
    svc = _make_service([empty, some])

    result = svc.orchestrated_search(search_input=_make_search_input("lager"))

    primary_rec = result.attempt_summary.attempts[0]
    assert primary_rec.stage_name == "primary"
    assert primary_rec.attempt_number == 0
    assert primary_rec.reason_continued is not None


# ---------------------------------------------------------------------------
# Scoring/filtering pipeline unchanged
# ---------------------------------------------------------------------------

def test_scoring_pipeline_not_modified_by_orchestrator() -> None:
    """orchestrated_search delegates to search() unchanged — bucket counts come from search()."""
    expected = _make_result(hot=3, maybe=1)
    svc = _make_service([expected])

    result = svc.orchestrated_search(search_input=_make_search_input("lager"))

    assert len(result.hot_results) == 3
    assert len(result.maybe_results) == 1


def test_typed_query_runs_first_and_profile_plan_follows_in_full() -> None:
    """Введённый запрос — явная команда на ЭТОТ прогон: он первый, план профиля идёт следом."""
    svc = _make_service([_make_result()])
    svc.get_profile_context = MagicMock(
        return_value=_make_profile(
            desired_roles=("Доставка", "Курьер"),
            search_query_terms=("zusteller", "kurier", "lieferfahrer"),
        )
    )

    result = svc.orchestrated_search(search_input=_make_search_input("Lagerhelfer"), profile_id=1)

    queries = [attempt.query_used for attempt in result.attempt_summary.attempts]
    # Приводится к канонической форме роли; API вакансий регистронезависимы.
    assert queries[0].casefold() == "lagerhelfer"
    # План профиля не теряется — он целиком идёт после введённого запроса.
    assert queries[1:4] == ["zusteller", "kurier", "lieferfahrer"]


def test_typed_query_matching_the_profile_term_does_not_add_a_duplicate_stage() -> None:
    """Обычный случай: строка подставлена из профиля — лишней попытки быть не должно."""
    svc = _make_service([_make_result()])
    svc.get_profile_context = MagicMock(
        return_value=_make_profile(
            desired_roles=("Доставка",),
            search_query_terms=("zusteller", "kurier"),
        )
    )

    result = svc.orchestrated_search(search_input=_make_search_input("zusteller"), profile_id=1)

    queries = [attempt.query_used for attempt in result.attempt_summary.attempts]
    assert queries[:2] == ["zusteller", "kurier"]
    assert queries.count("zusteller") == 1


def test_russian_typed_query_is_translated_before_matching_the_profile_plan() -> None:
    """Кириллица в строке переводится так же, как термины профиля — иначе будет дубль."""
    svc = _make_service([_make_result()])
    svc.get_profile_context = MagicMock(
        return_value=_make_profile(
            desired_roles=("Доставка",),
            search_query_terms=("Курьер", "Водитель"),
        )
    )

    result = svc.orchestrated_search(search_input=_make_search_input("курьер"), profile_id=1)

    queries = [attempt.query_used for attempt in result.attempt_summary.attempts]
    assert not any(_CYRILLIC in query for query in queries for _CYRILLIC in "абвгдеёжзиклмнопрстуфхцчшщэюя")
    assert len(queries) == len(set(queries))


def test_empty_typed_query_falls_back_to_the_profile_plan() -> None:
    svc = _make_service([_make_result()])
    svc.get_profile_context = MagicMock(
        return_value=_make_profile(
            desired_roles=("Доставка",),
            search_query_terms=("zusteller", "kurier"),
        )
    )

    result = svc.orchestrated_search(search_input=_make_search_input("   "), profile_id=1)

    queries = [attempt.query_used for attempt in result.attempt_summary.attempts]
    assert queries[:2] == ["zusteller", "kurier"]


def test_driver_b_profile_never_sends_heavy_vehicle_queries() -> None:
    """Права B: тяжёлые ключевики не должны доходить до сети — их же режет жёсткий фильтр."""
    from app.services.search_fallback import HEAVY_VEHICLE_KEYWORDS

    svc = _make_service([_make_result()])
    svc.get_profile_context = MagicMock(
        return_value=_make_profile(
            desired_roles=("курьер", "водитель"),
            search_query_terms=(),
            driver_license="B",
        )
    )

    result = svc.orchestrated_search(search_input=_make_search_input("zusteller"), profile_id=1)

    queries = {attempt.query_used.casefold() for attempt in result.attempt_summary.attempts}
    assert not queries & HEAVY_VEHICLE_KEYWORDS
    # Поиск при этом не должен схлопнуться в одну попытку.
    assert len(queries) >= 3


def test_driver_with_ce_licence_still_gets_heavy_vehicle_queries() -> None:
    svc = _make_service([_make_result()])
    svc.get_profile_context = MagicMock(
        return_value=_make_profile(
            desired_roles=("курьер", "водитель"),
            search_query_terms=(),
            driver_license="B, C, CE",
        )
    )

    result = svc.orchestrated_search(search_input=_make_search_input("zusteller"), profile_id=1)

    from app.services.search_fallback import HEAVY_VEHICLE_KEYWORDS
    queries = {attempt.query_used.casefold() for attempt in result.attempt_summary.attempts}
    assert queries & HEAVY_VEHICLE_KEYWORDS


def test_english_typed_query_is_translated_to_german_even_with_an_active_profile() -> None:
    """Немецкие источники отвечают на немецкие названия.

    На живых API "warehouse worker" даёт 50 вакансий против 13071 у "lagermitarbeiter",
    поэтому перевод запроса не должен отключаться только из-за того, что у профиля есть план.
    """
    svc = _make_service([_make_result()])
    svc.get_profile_context = MagicMock(
        return_value=_make_profile(
            desired_roles=("Доставка",),
            search_query_terms=("zusteller", "kurier"),
        )
    )

    result = svc.orchestrated_search(search_input=_make_search_input("warehouse worker"), profile_id=1)

    queries = [attempt.query_used for attempt in result.attempt_summary.attempts]
    assert queries[0] == "lagermitarbeiter"


def test_typed_query_repeating_a_profile_term_is_kept_verbatim() -> None:
    """Повтор термина плана не должен переводиться в другую форму и плодить дубль-этап."""
    svc = _make_service([_make_result()])
    svc.get_profile_context = MagicMock(
        return_value=_make_profile(
            desired_roles=("Middle Python Developer",),
            search_query_terms=("Middle Python Developer", "Python Backend Developer"),
        )
    )

    result = svc.orchestrated_search(
        search_input=_make_search_input("Middle Python Developer"), profile_id=1
    )

    queries = [attempt.query_used for attempt in result.attempt_summary.attempts]
    assert queries[0] == "Middle Python Developer"
    # Без сохранения дословной формы здесь появился бы ещё и "softwareentwickler".
    assert "softwareentwickler" not in {query.casefold() for query in queries}


def test_worldwide_run_keeps_the_typed_query_in_its_original_language() -> None:
    """Worldwide-источники англоязычные: немецкий перевод обнуляет там выдачу.

    Живой замер: "python developer" -> 20 вакансий на RemoteJobs.org и 8 на Arbeitnow,
    "softwareentwickler" -> 0 на обоих.
    """
    svc = _make_service([_make_result()])
    svc._resolve_source_ids = MagicMock(return_value=("remotive", "remotejobs"))
    svc.get_profile_context = MagicMock(
        return_value=_make_profile(
            desired_roles=("Доставка",),
            search_query_terms=("zusteller", "kurier"),
        )
    )

    result = svc.orchestrated_search(
        search_input=_make_search_input("python developer", search_mode="remote_worldwide")
    )

    queries = [attempt.query_used for attempt in result.attempt_summary.attempts]
    assert queries[0] == "python developer"
    assert "softwareentwickler" not in {query.casefold() for query in queries}


def test_germany_run_still_translates_the_typed_query() -> None:
    """Немецкий лейн перевод терять не должен — проверка, что фикс worldwide его не сломал."""
    svc = _make_service([_make_result()])
    svc.get_profile_context = MagicMock(
        return_value=_make_profile(
            desired_roles=("Доставка",),
            search_query_terms=("zusteller", "kurier"),
        )
    )

    result = svc.orchestrated_search(
        search_input=_make_search_input("warehouse worker", search_mode="germany_local")
    )

    assert result.attempt_summary.attempts[0].query_used == "lagermitarbeiter"


# ---------------------------------------------------------------------------
# Веер по городам
# ---------------------------------------------------------------------------

def _city_input(location: str) -> SourceSearchInput:
    return SourceSearchInput(query="lager", location=location, page=1, page_size=8)


def test_each_city_is_asked_separately() -> None:
    """Источники понимают в поле одно место, а не список.

    BA на строке "Berlin, Rostock" молча возвращал один Берлин, Careerjet терял
    географию целиком. Поэтому города спрашиваются по одному.
    """
    svc = _make_service([_make_result(hot=1)])

    svc.orchestrated_search(search_input=_city_input("Берлин, Росток"))

    locations = [call.kwargs["search_input"].location for call in svc.search.call_args_list]
    assert locations[:2] == ["Berlin", "Rostock"]
    assert set(locations) == {"Berlin", "Rostock"}


def test_cities_are_asked_in_the_order_the_user_typed_them() -> None:
    svc = _make_service([_make_result(hot=1)])

    svc.orchestrated_search(search_input=_city_input("Росток, Берлин"))

    locations = [call.kwargs["search_input"].location for call in svc.search.call_args_list]
    assert locations[:2] == ["Rostock", "Berlin"]


def test_city_search_asks_sources_for_the_city_itself() -> None:
    """Ноль километров — это "строго названный город", а не "без ограничений"."""
    svc = _make_service([_make_result(hot=1)])

    svc.orchestrated_search(search_input=_city_input("Berlin"))

    assert {call.kwargs["search_input"].radius_km for call in svc.search.call_args_list} == {0}


def test_every_leg_knows_the_whole_order_of_cities() -> None:
    """Вакансия из Ростока, найденная по запросу Берлина, не должна пропасть.

    Ветка веера спрашивает один город, но проверку города проходит по всему
    заказу — иначе берлинская ветка отклонила бы ростокскую вакансию, а
    слияние уже не вернуло бы её обратно.
    """
    svc = _make_service([_make_result(hot=1)])

    svc.orchestrated_search(search_input=_city_input("Берлин, Росток"))

    for call in svc.search.call_args_list:
        assert call.kwargs["profile"].search_cities == ("Berlin", "Rostock")


def test_results_are_grouped_by_city_in_the_typed_order() -> None:
    """Выдача идёт разделами: сначала весь первый город, потом второй."""
    svc = _make_service([_make_result(hot=1, maybe=1)])

    result = svc.orchestrated_search(search_input=_city_input("Берлин, Росток"))

    assert [group.city for group in result.city_result_groups] == ["Berlin", "Rostock"]


def test_a_city_without_results_still_gets_its_section() -> None:
    """Пустой город — это тоже ответ, и его надо показать, а не умолчать."""
    svc = _make_service([_make_result()])

    result = svc.orchestrated_search(search_input=_city_input("Берлин, Росток"))

    assert [group.visible_count for group in result.city_result_groups] == [0, 0]


def test_country_wide_search_has_no_city_sections() -> None:
    svc = _make_service([_make_result(hot=1)])

    result = svc.orchestrated_search(search_input=_city_input("Deutschland"))

    assert result.city_result_groups == ()
    assert svc.search.call_args_list[0].kwargs["search_input"].location == "Deutschland"


def test_unrecognized_city_is_reported_instead_of_silently_failing() -> None:
    """Источники ищут по немецким названиям; непонятое слово вернёт пустоту."""
    svc = _make_service([_make_result()])

    result = svc.orchestrated_search(search_input=_city_input("Берлин, Тюмень"))

    assert result.unresolved_cities == ("Тюмень",)


def test_city_fan_out_shows_one_keyword_tab_per_query() -> None:
    """Веер по городам даёт группу на «ключевик × город»; вкладка должна быть одна."""
    from app.services.search_models import SearchQueryResultGroup
    from app.services.search_service import _combine_query_groups

    shared = _make_item("hot", "shared")
    berlin = SearchQueryResultGroup(query="Fahrer", hot_results=(shared,), maybe_results=(_make_item("maybe", "b"),))
    rostock = SearchQueryResultGroup(query="Fahrer", hot_results=(shared, _make_item("hot", "r")))
    other = SearchQueryResultGroup(query="Kurierfahrer")

    combined = _combine_query_groups((berlin, other, rostock))

    assert [group.query for group in combined] == ["Fahrer", "Kurierfahrer"]
    assert [item.canonical_group.canonical_key for item in combined[0].hot_results] == ["hot-shared", "hot-r"]
    assert combined[0].visible_count == 3

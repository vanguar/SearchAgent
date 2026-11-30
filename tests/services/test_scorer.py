from datetime import date

from app.services.filter_engine import FilterEngine
from app.services.normalization_models import CanonicalVacancyGroup
from app.services.normalizer import VacancyNormalizer
from app.services.profile_parser import (
    DRIVER_B_FERNVERKEHR_ROLE,
    DRIVER_B_FERNVERKEHR_SEARCH_TERMS,
)
from app.services.scorer import VacancyScorer
from app.services.search_models import SearchProfileContext
from app.services.search_service import _assign_bucket
from app.services.source_adapters.models import SourceRecordPreview


def _build_profile(**overrides: object) -> SearchProfileContext:
    payload = {
        "profile_label": "Основной поиск",
        "profile_source": "saved",
        "note_ru": "Используется сохраненный профиль поиска.",
        "legal_status": "Section 24",
        "work_authorized": True,
        "german_level": "basic",
        "desired_roles": ("склад", "логистика", "упаковка", "производство"),
        "excluded_roles": (),
        "preferred_locations": (),
        "relocation_ready": True,
        "shift_ok": True,
        "physical_work_ok": True,
    }
    payload.update(overrides)
    return SearchProfileContext(**payload)


# Фикстуры опубликованы 2026-04-16. Дата прогона выбрана так, чтобы возраст объявления
# попал в НЕЙТРАЛЬНУЮ полосу свежести (4-14 дней) и вносил в балл ровно ноль: эти тесты
# сравнивают роли и стек технологий, а не возраст вакансии.
FIXTURE_TODAY = date(2026, 4, 24)


def _build_canonical(*, title: str, body: str, location: str = "Berlin, Deutschland") -> CanonicalVacancyGroup:
    record = VacancyNormalizer().normalize_source_record(
        SourceRecordPreview(
            description_complete=True,
            source_id="ba",
            source_name="BA",
            external_id="fixture-1",
            source_reference="fixture-1",
            title=title,
            company="Nord Team GmbH",
            location=location,
            posted_at="2026-04-16",
            detail_url="https://example.org/jobs/fixture-1",
            raw_payload={"description": body},
        )
    )
    return CanonicalVacancyGroup(
        canonical_key="canonical-fixture",
        normalized_title=record.normalized_title,
        company_name=record.normalized_company,
        location_text=record.normalized_location.normalized_text,
        country_code=record.normalized_location.country_code,
        city=record.normalized_location.city,
        posted_date=record.posted_date,
        language_signals=record.language_signals,
        source_records=(record,),
        provenance=(record.source_record_key,),
    )


def test_video_montage_does_not_false_match_production_family() -> None:
    """"montage" (video editing) must NOT count as a production role for a warehouse profile."""
    from app.services.rule_catalog import inspect_vacancy

    profile = _build_profile(desired_roles=("Lagerarbeiter", "Lagermitarbeiter"))
    canonical = _build_canonical(
        title="Mid/Senior AI Cinematic Video Editor",
        body="Video editor for cinematic montage and post-production of AI video.",
    )

    signals = inspect_vacancy(canonical, profile)

    assert not any(hit.code == "production_family" for hit in signals.positive_role_hits)


def test_data_warehouse_does_not_false_match_warehouse_family() -> None:
    """"data warehouse" is a database — it must NOT make an AI job a warehouse role."""
    from app.services.rule_catalog import inspect_vacancy

    profile = _build_profile(desired_roles=("Lagerarbeiter", "Lagermitarbeiter"))
    canonical = _build_canonical(
        title="AI Engineer",
        body="Connect approved AI workflows to databases, data warehouses and file stores.",
    )

    signals = inspect_vacancy(canonical, profile)

    assert not any(hit.code == "warehouse_family" for hit in signals.positive_role_hits)


def test_go_to_market_distribution_does_not_false_match_logistics_family() -> None:
    """Startup "distribution" (go-to-market) is not a logistics signal."""
    from app.services.rule_catalog import inspect_vacancy

    profile = _build_profile(desired_roles=("Lagerarbeiter",))
    canonical = _build_canonical(
        title="Founding Engineer, AI Router Product",
        body="Strong distribution and real credibility behind the company from day one.",
    )

    signals = inspect_vacancy(canonical, profile)

    assert not any(hit.code == "logistics_family" for hit in signals.positive_role_hits)


def test_blue_collar_role_hits_are_dropped_for_an_it_profile() -> None:
    """An IT profile must never be told a vacancy fits because it is warehouse work."""
    from app.services.rule_catalog import inspect_vacancy

    it_profile = _build_profile(desired_roles=("AI Automation Specialist", "Python Developer"))
    canonical = _build_canonical(
        title="Lagermitarbeiter (m/w/d)",
        body="Kommissionierung und Versand im Lager, Schichtarbeit.",
    )

    signals = inspect_vacancy(canonical, it_profile)

    assert not signals.positive_role_hits


def test_blue_collar_role_hits_survive_for_a_warehouse_profile() -> None:
    from app.services.rule_catalog import inspect_vacancy

    signals = inspect_vacancy(
        _build_canonical(
            title="Lagermitarbeiter (m/w/d)",
            body="Kommissionierung und Versand im Lager, Schichtarbeit.",
        ),
        _build_profile(),
    )

    assert any(hit.code == "warehouse_family" for hit in signals.positive_role_hits)


def test_german_assembly_still_matches_production_family() -> None:
    """Genuine German assembly/production keywords must still score as production work."""
    from app.services.rule_catalog import inspect_vacancy

    profile = _build_profile()
    for title, body in (
        ("Montagemitarbeiter (m/w/d)", "Montage von Bauteilen in der Fertigung."),
        ("Produktionshelfer (m/w/d)", "Mitarbeit in der Produktion, Schichtarbeit."),
    ):
        signals = inspect_vacancy(_build_canonical(title=title, body=body), profile)
        assert any(hit.code == "production_family" for hit in signals.positive_role_hits), title


def test_compound_fahrer_titles_receive_existing_positive_driver_signal() -> None:
    from app.services.rule_catalog import inspect_vacancy

    profile = _build_profile(
        desired_roles=("Водитель категории B",),
        search_query_terms=("Fahrer Klasse B", "Sprinterfahrer", "Transporterfahrer"),
    )
    for title in ("Sprinterfahrer", "Transporterfahrer", "Auslieferungsfahrer"):
        signals = inspect_vacancy(
            _build_canonical(title=title, body="Fahrten mit einem Transporter."),
            profile,
        )
        assert any(
            hit.code == "delivery_driving_family" for hit in signals.positive_role_hits
        ), title


def test_scorer_skips_location_penalty_in_remote_worldwide_mode() -> None:
    """Worldwide-remote must not penalize a geographic 'mismatch' — mirrors FilterEngine."""
    filter_engine = FilterEngine()
    scorer = VacancyScorer(filter_engine=filter_engine)
    profile = _build_profile(
        desired_roles=("Python Developer",),
        preferred_locations=("München",),
        relocation_ready=False,
    )
    canonical = _build_canonical(title="Python Developer", body="Build Python backend services.")

    filter_result = filter_engine.evaluate(canonical, profile, search_mode="remote_worldwide")
    result = scorer.score(canonical, profile, filter_result=filter_result, search_mode="remote_worldwide")

    assert not filter_result.hard_reject
    assert not any(hit.code == "location_mismatch" for hit in result.negative_hits)


def test_scorer_rewards_low_barrier_shift_and_relocation_signals() -> None:
    filter_engine = FilterEngine()
    scorer = VacancyScorer(filter_engine=filter_engine)
    profile = _build_profile()
    canonical = _build_canonical(
        title="Lagermitarbeiter/in",
        body="Ohne Deutsch. 3 Schicht. Unterkunft vorhanden. Ab sofort. Keine Erfahrung notwendig.",
    )
    filter_result = filter_engine.evaluate(canonical, profile)

    result = scorer.score(canonical, profile, filter_result=filter_result)

    assert result.score >= 90
    positive_codes = {hit.code for hit in result.positive_hits}
    assert {"priority_role", "low_language_signal", "shift_signal", "relocation_signal", "immediate_start_signal"} <= positive_codes


def test_scorer_makes_no_german_basic_german_and_ukrainian_welcome_top_priorities() -> None:
    from app.services.rule_catalog import inspect_vacancy

    profile = _build_profile(
        desired_roles=(),
        search_query_terms=(),
        physical_work_ok=None,
        shift_ok=None,
    )
    filter_engine = FilterEngine()
    scorer = VacancyScorer(filter_engine=filter_engine)

    def score(body: str) -> tuple[int, set[str]]:
        canonical = _build_canonical(title="Aushilfe", body=body)
        signals = inspect_vacancy(canonical, profile)
        filter_result = filter_engine.evaluate(canonical, profile, signals=signals)
        result = scorer.score(canonical, profile, signals=signals, filter_result=filter_result)
        return result.score, {hit.code for hit in result.positive_hits}

    # Описание должно быть достаточно длинным: утверждать «немецкий не указан» можно
    # только по реальному тексту, а не по его отсутствию.
    unspecified_score, unspecified_codes = score(
        "Allgemeine Hilfstätigkeiten in der Halle. Wir bieten geregelte Arbeitszeiten, "
        "puenktliche Bezahlung und eine bezahlte Einarbeitung durch erfahrene Kollegen. "
        "Der Einstieg ist kurzfristig moeglich."
    )
    basic_score, basic_codes = score(
        "Deutschkenntnisse A1 ausreichend. Wir bieten geregelte Arbeitszeiten, puenktliche "
        "Bezahlung und eine bezahlte Einarbeitung. Der Einstieg ist kurzfristig moeglich."
    )
    no_german_score, no_german_codes = score(
        "Deutschkenntnisse nicht erforderlich. Wir bieten geregelte Arbeitszeiten, puenktliche "
        "Bezahlung und eine bezahlte Einarbeitung. Der Einstieg ist kurzfristig moeglich."
    )
    ukrainian_score, ukrainian_codes = score(
        "Deutschkenntnisse nicht erforderlich. Ukrainische Bewerber sind ausdrücklich willkommen. "
        "Wir bieten geregelte Arbeitszeiten, puenktliche Bezahlung und eine bezahlte Einarbeitung."
    )

    assert "no_mandatory_german_mentioned" in unspecified_codes
    assert "basic_german_signal" in basic_codes
    assert "german_not_required_signal" in no_german_codes
    assert {"german_not_required_signal", "ukrainian_welcome_signal"} <= ukrainian_codes
    assert unspecified_score < basic_score
    assert unspecified_score < no_german_score < ukrainian_score


def test_ukraine_text_without_recruiting_invitation_is_not_a_priority_signal() -> None:
    from app.services.rule_catalog import inspect_vacancy

    profile = _build_profile(desired_roles=(), search_query_terms=())
    canonical = _build_canonical(
        title="Sachbearbeiter",
        body="Kenntnisse des ukrainischen Marktes und Reisen in die Ukraine sind erforderlich.",
    )

    signals = inspect_vacancy(canonical, profile)

    assert signals.ukrainian_welcome_signal is False


def test_scorer_penalizes_strong_german_and_requirement_mismatch() -> None:
    filter_engine = FilterEngine()
    scorer = VacancyScorer(filter_engine=filter_engine)
    profile = _build_profile(german_level="A1")
    canonical = _build_canonical(
        title="Lagermitarbeiter/in",
        body="Gute Deutschkenntnisse erforderlich. Abgeschlossene Ausbildung erforderlich. Mehrjahrige Erfahrung erforderlich.",
    )
    filter_result = filter_engine.evaluate(canonical, profile)

    result = scorer.score(canonical, profile, filter_result=filter_result)

    assert filter_result.decision == "reject"
    assert result.score <= 35
    negative_codes = {hit.code for hit in result.negative_hits}
    assert {"strong_german_mismatch", "vocational_requirement", "experience_requirement"} <= negative_codes


def _build_it_profile(**overrides: object) -> SearchProfileContext:
    payload = {
        "profile_label": "Python/AI Backend",
        "profile_source": "saved",
        "note_ru": "Используется сохраненный профиль поиска.",
        "legal_status": "section_24",
        "work_authorized": True,
        "german_level": "A1",
        "english_level": "intermediate",
        "desired_roles": (
            "Python Developer",
            "Backend Developer",
            "FastAPI Developer",
            "Django Developer",
            "AI Agent Developer",
            "Automation Developer",
        ),
        "excluded_roles": ("Warehouse", "Production", "manual physical work"),
        "preferred_locations": ("Berlin", "Deutschland"),
        "relocation_ready": True,
        "shift_ok": None,
        "physical_work_ok": False,
        "search_query_terms": (
            "Python Entwickler",
            "Backend Entwickler",
            "FastAPI Entwickler",
            "Django Entwickler",
            "KI Entwickler",
            "Python Developer",
            "Backend Developer",
            "AI Agent Developer",
            "Automation Developer",
            "API Developer",
        ),
    }
    payload.update(overrides)
    return SearchProfileContext(**payload)


def _score_it(title: str, body: str) -> tuple[int, str, set[str], set[str]]:
    filter_engine = FilterEngine()
    scorer = VacancyScorer(filter_engine=filter_engine)
    profile = _build_it_profile()
    canonical = _build_canonical(title=title, body=body)
    filter_result = filter_engine.evaluate(canonical, profile)
    # Явная дата прогона: иначе тест зависит от реальных часов и со временем
    # начинает измерять возраст фикстуры вместо стека технологий.
    score_result = scorer.score(canonical, profile, filter_result=filter_result, today=FIXTURE_TODAY)
    bucket = _assign_bucket(filter_result=filter_result, score=score_result.score)
    return (
        score_result.score,
        bucket,
        {hit.code for hit in score_result.positive_hits},
        {hit.code for hit in score_result.negative_hits},
    )


def test_python_java_backend_scores_above_dotnet_csharp_backend() -> None:
    python_score, _, python_hits, _ = _score_it(
        "Backend Entwickler Java/Python remote",
        "Backend APIs mit Python, Java und REST. Remote aus Berlin oder Deutschland.",
    )
    dotnet_score, dotnet_bucket, _, dotnet_negatives = _score_it(
        ".NET Backend Entwickler C#",
        ".NET C# backend services for accounting software in Berlin.",
    )

    assert python_score > dotnet_score
    assert dotnet_bucket == "maybe"
    assert "stack_python" in python_hits
    assert "stack_dotnet_csharp_only" in dotnet_negatives


def test_ki_backend_scores_above_php_backend() -> None:
    ki_score, _, ki_hits, _ = _score_it(
        "Backend Developer im KI Bereich",
        "Backend APIs fur KI, LLM und OpenAI Integrationen in Berlin.",
    )
    php_score, php_bucket, _, php_negatives = _score_it(
        "PHP Backend Developer",
        "PHP Symfony backend development for an internal platform in Berlin.",
    )

    assert ki_score > php_score
    assert php_bucket == "maybe"
    assert "stack_ai_llm" in ki_hits
    assert "stack_php_only" in php_negatives


def test_python_fastapi_backend_developer_berlin_is_hot() -> None:
    score, bucket, hits, _ = _score_it(
        "Python FastAPI Backend Developer Berlin",
        "Build REST APIs with Python, FastAPI, PostgreSQL and automation tools.",
    )

    assert bucket == "hot"
    assert score >= 70
    assert {"stack_python", "stack_fastapi", "stack_api_rest", "core_stack_hot_combo"} <= hits


def test_django_python_backend_developer_remote_germany_is_hot() -> None:
    score, bucket, hits, _ = _score_it(
        "Django Python Backend Developer Remote Germany",
        "Remote backend role in Germany using Django, Python and REST APIs.",
    )

    assert bucket == "hot"
    assert score >= 70
    assert {"stack_python", "stack_django", "stack_api_rest", "core_stack_hot_combo"} <= hits


def test_devops_only_stays_lower_maybe_not_hot() -> None:
    score, bucket, _hits, negatives = _score_it(
        "Senior DevOps Engineer Azure DevOps",
        "Azure DevOps, Kubernetes, Terraform and CI/CD operations.",
    )

    assert bucket in {"maybe", "rejected"}
    assert bucket != "hot"
    assert score < 70
    assert "title_devops_only" in negatives


def test_ai_engineer_scores_above_devops_only_even_when_devops_body_mentions_stack() -> None:
    ai_score, ai_bucket, ai_hits, _ = _score_it(
        "Senior Independent AI Engineer / Architect",
        "AI, LLM, OpenAI, REST APIs, startup MVP and internal tools.",
    )
    devops_score, devops_bucket, _hits, devops_negatives = _score_it(
        "Senior DevOps Engineer",
        "Marketplace text mentions Python, AI, REST APIs, automation and MVP projects, but this role is DevOps.",
    )

    assert ai_score > devops_score
    assert ai_bucket == "hot"
    assert devops_bucket != "hot"
    assert "stack_ai_llm" in ai_hits
    assert "title_devops_only" in devops_negatives


def test_head_of_engineering_is_lower_than_hands_on_ai_engineer() -> None:
    ai_score, _, _hits, _ = _score_it(
        "Senior Independent AI Engineer / Architect",
        "Hands-on AI, LLM, OpenAI and REST API development for MVP products.",
    )
    head_score, head_bucket, _head_hits, head_negatives = _score_it(
        "Head of Engineering",
        "Engineering leadership for startup MVP teams with AI and API products.",
    )

    assert ai_score > head_score
    assert head_bucket != "hot"
    assert "title_head_manager" in head_negatives


def _build_driver_b_profile() -> SearchProfileContext:
    return _build_profile(
        profile_label=DRIVER_B_FERNVERKEHR_ROLE,
        desired_roles=(DRIVER_B_FERNVERKEHR_ROLE,),
        search_query_terms=DRIVER_B_FERNVERKEHR_SEARCH_TERMS,
        excluded_roles=("Paketzustellung", "Paketbote", "Postzustellung", "Briefzustellung"),
        preferred_locations=("Deutschland",),
        german_level="basic",
        driver_license="B",
    )


def _score_driver_b(
    title: str,
    body: str,
) -> tuple[int, str, set[str], set[str], bool]:
    filter_engine = FilterEngine()
    scorer = VacancyScorer(filter_engine=filter_engine)
    profile = _build_driver_b_profile()
    canonical = _build_canonical(title=title, body=body)
    filter_result = filter_engine.evaluate(canonical, profile)
    # Явная дата прогона: иначе тест зависит от реальных часов и со временем
    # начинает измерять возраст фикстуры вместо стека технологий.
    score_result = scorer.score(canonical, profile, filter_result=filter_result, today=FIXTURE_TODAY)
    return (
        score_result.score,
        _assign_bucket(filter_result=filter_result, score=score_result.score),
        {hit.code for hit in score_result.positive_hits},
        {hit.code for hit in score_result.negative_hits},
        filter_result.hard_reject,
    )


def test_driver_b_fernverkehr_direct_few_stops_ranks_above_local_delivery() -> None:
    priority_score, priority_bucket, priority_hits, _, _ = _score_driver_b(
        "Sprinterfahrer im Fernverkehr",
        "Deutschlandweite Direktfahrten mit 2–4 Abladestellen.",
    )
    local_score, local_bucket, _, local_negatives, local_rejected = _score_driver_b(
        "Fahrer Klasse B",
        "Lokale Warenlieferung.",
    )

    assert priority_score > local_score
    assert priority_bucket == "hot"
    # Местная развозка профилю дальних рейсов не подходит: в «нерелевантные»,
    # но без жёсткого скрытия — человек видит её в своём разделе.
    assert local_bucket == "rejected"
    assert local_rejected is False
    assert "long_haul_route_missing" in local_negatives
    assert {
        "driver_long_distance",
        "driver_direct_runs",
        "driver_nationwide_routes",
        "driver_few_stops",
        "driver_vehicle_fit",
        "driver_long_route_few_stops_combo",
    } <= priority_hits
    assert "driver_local_delivery" in local_negatives


def test_driver_b_long_distance_few_stops_ranks_above_local_class_b() -> None:
    long_score, _, long_hits, _, _ = _score_driver_b(
        "Transporterfahrer",
        "Lange Strecken mit 3 Stopps pro Tour.",
    )
    local_score, _, _, _, _ = _score_driver_b(
        "Fahrer Klasse B",
        "Lokale Touren im Stadtgebiet.",
    )

    assert long_score > local_score
    assert {
        "driver_long_distance",
        "driver_few_stops",
        "driver_vehicle_fit",
        "driver_long_route_few_stops_combo",
    } <= long_hits


def test_driver_b_mass_parcel_stops_receive_substantial_soft_penalty() -> None:
    regular_score, _, _, _, _ = _score_driver_b(
        "Fahrer Klasse B",
        "Deutschlandweite Touren mit Warenbeförderung.",
    )
    mass_score, mass_bucket, _, mass_negatives, hard_reject = _score_driver_b(
        "Fahrer Klasse B",
        "120 Stopps täglich, Pakete an Privatkunden.",
    )

    assert regular_score - mass_score >= 30
    assert mass_bucket == "rejected"
    assert hard_reject is False
    assert {"driver_mass_stop_count", "driver_door_to_door_delivery"} <= mass_negatives


def test_driver_b_medical_delivery_title_is_not_automatically_negative() -> None:
    _, _, _, negatives, hard_reject = _score_driver_b(
        "Auslieferungsfahrer Medizinprodukte",
        "3 Kliniken, 250 km täglich.",
    )

    assert hard_reject is False
    assert not any(code.startswith("driver_") for code in negatives)


def test_driver_b_kurier_direct_runs_are_high_relevance() -> None:
    score, bucket, positives, _, hard_reject = _score_driver_b(
        "Kurierfahrer für Direktfahrten deutschlandweit",
        "Direkte Touren innerhalb Deutschlands.",
    )

    assert hard_reject is False
    assert bucket == "hot"
    assert score >= 70
    assert {"driver_direct_runs", "driver_nationwide_routes"} <= positives


def test_driver_b_nahverkehr_is_lower_than_fernverkehr_without_hard_reject() -> None:
    fern_score, _, _, _, _ = _score_driver_b(
        "Fahrer Klasse B im Fernverkehr",
        "Lange Strecken.",
    )
    local_score, _, _, local_negatives, local_rejected = _score_driver_b(
        "Fahrer Klasse B im Nahverkehr",
        "Lokale Touren.",
    )

    assert fern_score > local_score
    assert local_rejected is False
    assert "driver_local_delivery" in local_negatives


def test_driver_b_heavy_vehicle_is_hard_rejected_before_scoring_bucket() -> None:
    score, bucket, _, _, hard_reject = _score_driver_b(
        "Berufskraftfahrer im Fernverkehr",
        "Deutschlandweite Touren mit einem Sattelzug.",
    )

    assert hard_reject is True
    assert bucket == "rejected"
    assert score < 70


def test_driver_b_route_signals_do_not_affect_other_profiles() -> None:
    canonical = _build_canonical(
        title="Sprinterfahrer im Fernverkehr",
        body="Deutschlandweite Direktfahrten mit 2–4 Abladestellen und 120 Stopps täglich.",
    )

    for profile in (_build_profile(), _build_it_profile()):
        filter_engine = FilterEngine()
        filter_result = filter_engine.evaluate(canonical, profile)
        score_result = VacancyScorer(filter_engine=filter_engine).score(
            canonical,
            profile,
            filter_result=filter_result,
        )
        codes = {
            hit.code
            for hit in (*score_result.positive_hits, *score_result.negative_hits)
        }
        assert not any(code.startswith("driver_") for code in codes)


def test_driver_b_positive_route_vocabulary_is_recognized() -> None:
    cases = (
        ("Langstrecke.", "driver_long_distance"),
        ("Langstrecken.", "driver_long_distance"),
        ("Längere Fahrstrecken.", "driver_long_distance"),
        ("Weite Strecken.", "driver_long_distance"),
        ("Sonderfahrten.", "driver_special_express_runs"),
        ("Expressfahrten.", "driver_special_express_runs"),
        ("Bundesweite Touren.", "driver_nationwide_routes"),
        ("Überregionale Touren.", "driver_nationwide_routes"),
        ("Mehrtagestouren.", "driver_multiday_routes"),
        ("Wenige Stopps.", "driver_few_stops"),
        ("Wenige Abladestellen.", "driver_few_stops"),
        ("Wenige Entladestellen.", "driver_few_stops"),
        ("Wenige Kunden pro Tour.", "driver_few_stops"),
        ("1–5 Stopps.", "driver_few_stops"),
        ("2–4 Abladestellen.", "driver_few_stops"),
        ("Planensprinter.", "driver_vehicle_fit"),
        ("Koffersprinter.", "driver_vehicle_fit"),
        ("Kleintransporter bis 3,5 t.", "driver_vehicle_fit"),
    )

    for text, expected_code in cases:
        _, _, positives, _, _ = _score_driver_b("Fahrer Klasse B", text)
        assert expected_code in positives, text


def test_driver_b_local_mass_delivery_vocabulary_is_recognized() -> None:
    cases = (
        ("Regionale Auslieferung.", "driver_local_delivery"),
        ("Einsatz im Stadtgebiet.", "driver_local_delivery"),
        ("Feste Zustelltour.", "driver_local_delivery"),
        ("Viele Stopps.", "driver_many_stops"),
        ("Täglich viele Stopps.", "driver_many_stops"),
        ("Viele Kunden.", "driver_many_stops"),
        ("50 Stopps.", "driver_mass_stop_count"),
        ("100–150 Stopps täglich.", "driver_mass_stop_count"),
        ("Tür-zu-Tür Zustellung.", "driver_door_to_door_delivery"),
        ("Pakete an Privatkunden.", "driver_door_to_door_delivery"),
    )

    for text, expected_code in cases:
        _, _, _, negatives, hard_reject = _score_driver_b("Fahrer Klasse B", text)
        assert hard_reject is False, text
        assert expected_code in negatives, text


def test_role_bonus_requires_the_title_not_an_incidental_body_mention() -> None:
    """Реальный случай: 98 баллов за чужую работу.

    "Fuhrparkdisponent" упоминает склад лишь как соседний отдел
    ("Schnittstelle zwischen Vertrieb, Disposition und Lager") — и обгонял
    настоящие складские вакансии.
    """
    profile = _build_profile(desired_roles=("Lagerarbeiter", "Lagermitarbeiter"))
    in_title = _build_canonical(
        title="Lagerarbeiter (m/w/d)",
        body="Wareneingang und Kommissionierung in einem strukturierten Umfeld.",
    )
    in_body_only = _build_canonical(
        title="Fuhrparkdisponent (m/w/d)",
        body="Schnittstelle zwischen Vertrieb, Disposition und Lager. Belieferung unserer Kunden.",
    )

    scorer = VacancyScorer()
    title_score = scorer.score(in_title, profile).score
    body_score = scorer.score(in_body_only, profile).score

    assert title_score > body_score
    title_codes = {hit.code for hit in scorer.score(in_title, profile).positive_hits}
    body_codes = {hit.code for hit in scorer.score(in_body_only, profile).positive_hits}
    assert "priority_role" in title_codes
    assert "priority_role" not in body_codes
    assert "related_role_mention" in body_codes


def test_role_hit_label_names_the_actual_family() -> None:
    """Раньше любое попадание подписывалось как складская роль — даже у IT-вакансии."""
    profile = _build_profile(desired_roles=("Курьер", "Водитель"), driver_license="B")
    canonical = _build_canonical(
        title="Auslieferungsfahrer (m/w/d)",
        body="Belieferung von Kunden mit dem Sprinter, Führerschein Klasse B.",
    )

    hits = {hit.code: hit.label_ru for hit in VacancyScorer().score(canonical, profile).positive_hits}

    assert "складская" not in hits.get("priority_role", "")
    assert hits.get("priority_role") == "роль в доставке или вождении"


def _score_with_home(home: str, location: str) -> int:
    profile = _build_profile(desired_roles=("Lagerarbeiter",), home_city=home, relocation_ready=False)
    canonical = _build_canonical(
        title="Lagerarbeiter (m/w/d)",
        body="Kommissionierung und Wareneingang.",
        location=location,
    )
    return VacancyScorer().score(canonical, profile).score


def test_commute_distance_is_measured_from_the_home_city_in_the_profile() -> None:
    """Одна и та же вакансия стоит разного в зависимости от места жительства.

    Ничего не зашито: переезд пользователя меняет ранжирование сам собой.
    """
    near = _score_with_home("Rostock", "Rostock, Deutschland")
    mid = _score_with_home("Tribsees", "Rostock, Deutschland")
    far = _score_with_home("München", "Rostock, Deutschland")

    assert near > mid > far


def test_nearest_town_outranks_the_bigger_city_for_the_same_job() -> None:
    profile = _build_profile(desired_roles=("Lagerarbeiter",), home_city="Tribsees")
    scorer = VacancyScorer()
    close = scorer.score(
        _build_canonical(title="Lagerarbeiter (m/w/d)", body="Kommissionierung.", location="Bad Sülze, Deutschland"),
        profile,
    ).score
    farther = scorer.score(
        _build_canonical(title="Lagerarbeiter (m/w/d)", body="Kommissionierung.", location="Rostock, Deutschland"),
        profile,
    ).score

    assert close > farther


def test_unknown_distance_neither_rewards_nor_penalises() -> None:
    profile = _build_profile(desired_roles=("Lagerarbeiter",), home_city="Tribsees")
    canonical = _build_canonical(
        title="Lagerarbeiter (m/w/d)", body="Kommissionierung.", location="Zzz Unbekannt"
    )

    codes = {hit.code for hit in VacancyScorer().score(canonical, profile).positive_hits}
    negative_codes = {hit.code for hit in VacancyScorer().score(canonical, profile).negative_hits}

    assert "commute_distance" not in codes
    assert "commute_distance" not in negative_codes


def test_relocation_readiness_softens_but_does_not_erase_the_distance_penalty() -> None:
    ready = _build_profile(desired_roles=("Lagerarbeiter",), home_city="München", relocation_ready=True)
    not_ready = _build_profile(desired_roles=("Lagerarbeiter",), home_city="München", relocation_ready=False)
    canonical = _build_canonical(
        title="Lagerarbeiter (m/w/d)", body="Kommissionierung.", location="Rostock, Deutschland"
    )

    scorer = VacancyScorer()
    assert scorer.score(canonical, ready).score > scorer.score(canonical, not_ready).score


def _driver_b_profile() -> SearchProfileContext:
    return _build_profile(
        desired_roles=("Driver B – Fernverkehr",),
        search_query_terms=("Fahrer Klasse B", "Sprinterfahrer"),
        driver_license="B",
    )


def test_press_distribution_is_penalised_for_a_long_haul_driver() -> None:
    """Разноска газет — та же массовая развозка, что и посылки.

    В списке исключений профиля её не было, и "Transporterfahrer für
    Zeitungszustellung" держался в горячих.
    """
    profile = _driver_b_profile()
    scorer = VacancyScorer()
    press = scorer.score(
        _build_canonical(
            title="Transporterfahrer (m/w/d) für Zeitungszustellung",
            body="Zustellung von Zeitungen im Minijob.",
        ),
        profile,
    )
    plain = scorer.score(
        _build_canonical(
            title="Transporterfahrer (m/w/d)",
            body="Auslieferung von Waren mit dem Sprinter.",
        ),
        profile,
    )

    assert press.score < plain.score
    assert any(hit.code == "driver_press_distribution" for hit in press.negative_hits)


def test_bicycle_courier_is_penalised_for_a_car_driver_profile() -> None:
    profile = _driver_b_profile()
    scorer = VacancyScorer()
    bike = scorer.score(
        _build_canonical(
            title="Kurierfahrer mit E-Bike / Fahrrad (m/w/d)",
            body="Lieferungen im Stadtgebiet mit dem Lastenrad.",
        ),
        profile,
    )

    assert any(hit.code == "driver_muscle_powered_vehicle" for hit in bike.negative_hits)


def test_servicing_e_scooters_by_car_is_not_a_bicycle_job() -> None:
    """Обслуживание чужих e-scooter на автомобиле — обычная водительская работа."""
    profile = _driver_b_profile()
    result = VacancyScorer().score(
        _build_canonical(
            title="Fahrer / Fahrzeugpfleger (m/w/d)",
            body="Pflege und Verteilung von E-Scootern und Autos, Führerschein Klasse B erforderlich.",
        ),
        profile,
    )

    assert not any(hit.code == "driver_muscle_powered_vehicle" for hit in result.negative_hits)


def test_commute_distance_is_reported_even_when_it_costs_nothing() -> None:
    """Ноль баллов не значит «молчать»: километраж пользователь хочет видеть.

    В нейтральной полосе строка исчезала, и на реальном прогоне расстояние не
    показалось ни разу из двадцати девяти вакансий.
    """
    profile = _build_profile(desired_roles=("Lagerarbeiter",), home_city="Tribsees")
    canonical = _build_canonical(
        title="Lagerarbeiter (m/w/d)", body="Kommissionierung.", location="Rostock, Deutschland"
    )

    result = VacancyScorer().score(canonical, profile)
    hit = next(h for h in result.positive_hits if h.code == "commute_distance")

    assert hit.weight == 0
    assert "км от дома" in hit.label_ru


def test_missing_location_is_not_cheaper_than_a_known_one() -> None:
    """Иначе вакансия без локации обходит вакансию с локацией.

    В прогоне по всей Германии верхнюю строку заняла именно такая.
    """
    profile = _build_profile(desired_roles=("Lagerarbeiter",), home_city="Tribsees")
    scorer = VacancyScorer()
    unknown = scorer.score(
        _build_canonical(title="Lagerarbeiter (m/w/d)", body="Kommissionierung.", location="Zzz Unbekannt"),
        profile,
    )

    assert any(h.code == "commute_distance_unknown" for h in unknown.negative_hits)


def test_no_home_city_means_no_distance_scoring_at_all() -> None:
    profile = _build_profile(desired_roles=("Lagerarbeiter",), home_city=None)
    result = VacancyScorer().score(
        _build_canonical(title="Lagerarbeiter (m/w/d)", body="Kommissionierung.", location="Zzz Unbekannt"),
        profile,
    )

    codes = {h.code for h in result.positive_hits} | {h.code for h in result.negative_hits}
    assert "commute_distance_unknown" not in codes
    assert "commute_distance" not in codes


def test_route_bonuses_do_not_apply_to_a_non_driving_vacancy() -> None:
    """Правила про устройство маршрута описывают работу водителя.

    «Specialist HSE & Product Quality» получал бонус за слово «deutschlandweit»
    в тексте и дотягивал до раздела «на проверку» у водительского профиля.
    """
    profile = _driver_b_profile()
    result = VacancyScorer().score(
        _build_canonical(
            title="Specialist HSE & Product Quality (m/w/d)",
            body="Wir betreuen deutschlandweit unsere Standorte und Lieferketten.",
        ),
        profile,
    )

    codes = {hit.code for hit in result.positive_hits}
    assert not any(code.startswith("driver_") for code in codes)


def test_route_bonuses_still_apply_to_a_real_driving_vacancy() -> None:
    profile = _driver_b_profile()
    result = VacancyScorer().score(
        _build_canonical(
            title="Sprinterfahrer (m/w/d)",
            body="Direktfahrten und Sonderfahrten deutschlandweit mit dem Sprinter.",
        ),
        profile,
    )

    assert any(hit.code.startswith("driver_") for hit in result.positive_hits)


def test_long_haul_profile_sends_local_delivery_titles_to_irrelevant() -> None:
    for title in (
        "Lieferfahrer:in & Restaurant-Mitarbeiter:in in Neubrandenburg",
        "Beifahrer (m/w/d) für die Getränkeauslieferung",
        "Kurierfahrer für Pakete auf Minijob-Basis",
        "Transporterfahrer im Nahverkehr (m/w/d)",
        "Pizzafahrer PKW - Domino's Neubrandenburg",
    ):
        _, bucket, _, negatives, hard_reject = _score_driver_b(title, "")

        assert bucket == "rejected", title
        assert hard_reject is False
        assert "long_haul_route_missing" in negatives


def test_long_haul_profile_keeps_overnight_and_vehicle_transfer_jobs() -> None:
    _, overnight_bucket, overnight_hits, _, _ = _score_driver_b(
        "Fahrer (m/w/d) Klasse B",
        "Touren durch ganz Deutschland mit Übernachtung im Hotel, Spesen werden gezahlt.",
    )
    _, transfer_bucket, _, transfer_negatives, _ = _score_driver_b("Fahrer Fahrzeugüberführung (m/w/d)", "")

    assert overnight_bucket == "hot"
    assert "driver_overnight_trips" in overnight_hits
    assert "long_haul_route_missing" not in transfer_negatives
    assert "long_haul_route_unconfirmed" not in transfer_negatives


def test_long_haul_profile_reviews_a_bare_title_without_description() -> None:
    _, bucket, _, negatives, _ = _score_driver_b("Fahrer (m/w/d)", "")

    assert bucket == "maybe"
    assert "long_haul_route_unconfirmed" in negatives

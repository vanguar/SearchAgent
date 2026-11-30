from __future__ import annotations

import re
from datetime import date

from app.core.relevance_config import get_relevance_config
from app.core.time import utc_now
from app.services.ai_tools_profile import (
    build_ai_tools_match_text,
    build_ai_tools_title_text,
    has_classic_engineering_title,
    is_ai_tools_profile,
    match_ai_tools_signals,
)
from app.services.employment_signal_extractor import EMPLOYMENT_TYPE_LABELS_RU
from app.services.filter_engine import FilterEngine, is_b_only_driving_profile, work_authorization_label
from app.services.hashers import normalize_text_for_fingerprint
from app.services.it_candidate_eligibility import inspect_it_eligibility, is_it_candidate_profile
from app.services.license_requirement_signals import missing_truck_classes
from app.services.normalization_models import CanonicalVacancyGroup
from app.services.profile_parser import is_long_haul_driver_profile
from app.services.role_family import DRIVING_LIKE_FAMILIES, RoleFamily, classify_vacancy_de
from app.services.rule_catalog import BASE_SCORE, HOT_BUCKET_MIN_SCORE, MAYBE_BUCKET_MIN_SCORE, inspect_vacancy
from app.services.search_models import (
    DAILY_COMMUTE_LIMIT_KM,
    FilterResult,
    RuleHit,
    ScoreResult,
    SearchProfileContext,
    VacancySignalSnapshot,
    normalize_profile_text,
)
from app.services.search_normalizer import is_remote_worldwide_location
from app.services.vacancy_quality_signals import quality_differentiator_hits

_CORE_STACK_RULES: tuple[tuple[str, str, int, tuple[str, ...]], ...] = (
    ("stack_python", "Python в стеке", 14, ("python",)),
    ("stack_fastapi", "FastAPI в стеке", 10, ("fastapi", "fast api")),
    ("stack_django", "Django в стеке", 9, ("django",)),
    ("stack_ai_llm", "AI/LLM в стеке", 14, (" ai ", " ki ", " llm", "openai", "machine learning", " ml ", "kunstliche intelligenz")),
    ("stack_api_rest", "API/REST backend", 6, (" api ", "apis", "rest", "schnittstellen")),
    ("stack_websocket", "WebSocket в стеке", 5, ("websocket", "web socket", "websockets")),
    ("stack_scraping_data", "scraping/data pipeline", 8, ("scraping", "data pipeline", "datenpipeline", "data extraction")),
    ("stack_automation", "automation", 7, ("automation", "automatisierung")),
    ("stack_mvp_tools", "MVP/internal tools", 6, (" mvp ", "startup", "internal tools", "interne tools")),
)
_NON_CORE_STACK_RULES: tuple[tuple[str, str, int, tuple[str, ...]], ...] = (
    ("stack_java_only", "стек скорее Java без Python", -4, (" java ",)),
    ("stack_dotnet_csharp_only", "стек скорее .NET/C# без Python", -5, (" net ", " dotnet", "csharp")),
    ("stack_php_only", "стек скорее PHP без Python", -5, (" php ", "symfony", "laravel")),
    ("stack_devops_only", "DevOps без Python/backend stack", -6, ("devops", "azure devops", "kubernetes", "terraform")),
    ("stack_head_manager", "руководящая роль вместо hands-on Python", -8, ("head of", "engineering manager", "team lead", "leiter")),
)
_CORE_STACK_BONUS_CAP = 34
_CORE_STACK_HOT_COMBO_BONUS = 8
_TITLE_SHAPE_PENALTIES: tuple[tuple[str, str, int, tuple[str, ...]], ...] = (
    ("title_devops_only", "title выглядит как DevOps-only", -24, ("devops", "site reliability", "sre")),
    ("title_head_manager", "title выглядит как руководящая роль", -24, ("head of", "engineering manager", "manager", "leiter")),
)

# Охват «по всей стране» и слово о самих поездках, рядом с которым охват говорит
# о маршруте. Слово должно ЗАКАНЧИВАТЬСЯ поездкой: «Getränkeauslieferung»
# подходит, «Transportunternehmen» — нет.
_WIDE_SCOPE = r"bundesweit|deutschlandweit|uberregional|europaweit"
_ROUTE_WORD = (
    r"\w*(?:touren|tour|fahrten|fahrt|transporte|einsatze|einsatz|strecken|lieferungen|auslieferung|verkehr)\b"
    r"|unterwegs\b"
)

_DRIVER_B_POSITIVE_RULES: tuple[tuple[str, str, int, tuple[str, ...]], ...] = (
    (
        "driver_long_distance",
        "дальние маршруты",
        10,
        (
            r"\bfernverkehr\w*",
            r"\blangstreck\w*",
            r"\blange\s+strecken\b",
            r"\blangere\s+fahrstrecken\b",
            r"\bweite\s+strecken\b",
        ),
    ),
    (
        "driver_direct_runs",
        "прямые рейсы",
        10,
        (r"\bdirektfahrt\w*",),
    ),
    (
        "driver_special_express_runs",
        "специальные или срочные рейсы",
        8,
        (
            r"\bsonderfahrt\w*",
            r"\bexpressfahrt\w*",
            r"\bsonder\s+und\s+expressfahrt\w*",
        ),
    ),
    (
        "driver_nationwide_routes",
        "маршруты по всей Германии",
        5,
        # Только рядом со словом о поездках: «bundesweit tätiges Unternehmen» и
        # «600 Millionen Pakete europaweit» говорят о фирме, а не о маршруте.
        (
            rf"\b(?:{_WIDE_SCOPE})\w*\s+(?:\w+\s+){{0,3}}?(?:{_ROUTE_WORD})",
            rf"(?:{_ROUTE_WORD})\s+(?:\w+\s+){{0,3}}?(?:{_WIDE_SCOPE})\w*",
        ),
    ),
    (
        "driver_multiday_routes",
        "многодневные рейсы",
        6,
        (r"\bmehrtagestour\w*", r"\bmehrtagig\w*\s+(?:tour|fahrt|einsatz|reise)\w*", r"\bwochenendheimfahr\w*"),
    ),
    (
        "driver_overnight_trips",
        "рейсы с ночёвкой или командировочными",
        6,
        (
            r"\bubernachtung\w*",
            r"\bspesen\b",
            r"\bauslose\b",
            r"\binternational\w*\s+(?:fernverkehr|touren|fahrten|transporte)\b",
        ),
    ),
    (
        "driver_few_stops",
        "небольшое количество остановок",
        8,
        (
            r"\bwenige\s+(?:stopps?|abladestellen|entladestellen)\b",
            r"\bwenige\s+kunden\s+pro\s+tour\b",
            r"\b[1-5]\s+(?:stopps?|abladestellen|entladestellen)\b",
            r"\b[1-5]\s+[1-5]\s+(?:stopps?|abladestellen|entladestellen)\b",
        ),
    ),
    (
        "driver_vehicle_fit",
        "подходящий Sprinter или Transporter до 3,5 т",
        4,
        (
            r"\b(?:planensprinter|koffersprinter|kleintransporter|sprinter|transporter)\w*",
            r"\b(?:bis\s+)?3\s+5\s*t\b",
        ),
    ),
    (
        "driver_class_b",
        "права категории B",
        1,
        (r"\bklasse\s+b\b",),
    ),
)
_DRIVER_B_NEGATIVE_RULES: tuple[tuple[str, str, int, tuple[str, ...]], ...] = (
    (
        "driver_local_delivery",
        "локальная или региональная развозка",
        -10,
        (
            r"\bnahverkehr\w*",
            r"\b(?:lokal|regional)\w*\s+(?:ausliefer|warenliefer|liefer|tour|transport|warenbeforder)\w*",
            r"\bstadtgebiet\w*",
            r"\bfeste\s+zustelltour\w*",
        ),
    ),
    (
        "driver_many_stops",
        "много остановок или клиентов",
        -18,
        (
            r"\b(?:taglich\s+)?viele\s+(?:zustell)?stopps?\b",
            r"\b(?:taglich\s+)?viele\s+kunden\b",
        ),
    ),
    (
        "driver_mass_stop_count",
        "массовая развозка с 50 и более остановками",
        -24,
        (r"\b(?:[5-9]\d|[1-9]\d{2,})\s+(?:zustell)?stopps?\b",),
    ),
    (
        "driver_door_to_door_delivery",
        "массовая доставка от двери к двери",
        -12,
        (r"\btur\s+zu\s+tur\b", r"\bpakete?\s+an\s+privatkunden\b"),
    ),
    (
        "driver_parcel_delivery",
        "развозка посылок",
        -12,
        (
            r"\bpaket(?:sendung|zustell|bote|boten|dienstfahrer)\w*",
            r"\b(?:auslieferung|zustellung)\s+von\s+(?:paket|sendung)\w*",
            r"\bzustellen\s+von\s+sendungen\b",
        ),
    ),
    (
        "driver_press_distribution",
        "разноска прессы и рекламы",
        -24,
        # Разноска газет — та же массовая развозка с десятками точек, которую
        # профиль исключает для посылок. В списке исключений профиля её не было,
        # и "Transporterfahrer für Zeitungszustellung" держался в горячих.
        (
            r"\bzeitungs(?:zustell|bot|austrag|verteil)\w*",
            r"\b(?:prospekt|werbe|anzeigenblatt)\w*(?:verteil|zustell)\w*",
            r"\bwochenblatt\w*\s+(?:zustell|verteil)\w*",
        ),
    ),
    (
        "driver_muscle_powered_vehicle",
        "доставка на велосипеде, а не на автомобиле",
        -26,
        # Профиль — Sprinter и длинные рейсы; велокурьер это другая работа.
        # Указывается именно транспорт доставки: обслуживание чужих e-scooter
        # на автомобиле (Fahrer/Fahrzeugpfleger) под эти формы не попадает.
        (
            r"\b(?:fahrrad|rad|velo|e\s*bike|ebike|lastenrad|cargobike)kurier\w*",
            r"\bkurier\w*\s+(?:mit|per|auf)\s+(?:dem\s+)?(?:fahrrad|e\s*bike|lastenrad)\b",
            r"\bzustell\w*\s+(?:mit|per)\s+(?:dem\s+)?(?:fahrrad|e\s*bike|lastenrad)\b",
            r"\blieferung\s+(?:mit|per)\s+(?:dem\s+)?(?:fahrrad|e\s*bike)\b",
            r"\bfahrradfahrer\w*",
        ),
    ),
)
_DRIVER_B_LONG_ROUTE_CODES = frozenset({
    "driver_long_distance",
    "driver_direct_runs",
    "driver_nationwide_routes",
    "driver_multiday_routes",
})
# Признаки того, что работа — дальние рейсы, а не развозка по городу. Шире, чем
# _DRIVER_B_LONG_ROUTE_CODES: сюда входят срочные рейсы и ночёвки в дороге.
_LONG_HAUL_EVIDENCE_CODES = _DRIVER_B_LONG_ROUTE_CODES | {
    "driver_special_express_runs",
    "driver_overnight_trips",
}
# Перегон автомобиля — сам по себе поездка между городами. Только по заголовку:
# «Verstorbenenüberführung» в тексте похоронного бюро — местная работа.
_VEHICLE_TRANSFER_TITLE_RE = re.compile(
    r"\b(?:fahrzeug|pkw|kfz|auto|mietwagen)\s*uberfuhr\w*|\buberfuhrungsfahr\w*|\bfahrzeugtransfer\w*"
)
# Заголовок сам называет местную работу: развозку, доставку еды, работу
# напарником или подготовку машин на площадке. Описание для этого не нужно.
_LOCAL_DRIVING_TITLE_RE = re.compile(
    r"\b(?:beifahrer|zusteller|paket\w*|lieferfahrer\w*|lieferdienst\w*|botenfahrer\w*|"
    r"auslieferung\w*|catering\w*|restaurant\w*|fahrzeugaufbereit\w*|fahrzeugpfleg\w*|nahverkehr\w*|"
    r"last\s+mile|abschlepp\w*|kommissionier\w*|lagermitarbeit\w*|lagerhelfer\w*|hausmeister\w*|"
    r"tagespflege\w*|behindert\w*|servicefahrer\w*|automatenbefull\w*|entrumpel\w*|fahrdienst\w*|"
    r"hoffahrer\w*|warenausgang\w*|verlader\w*|werttransport\w*|fahrlehrer\w*|revierfahrer\w*|"
    r"sicherheits\w*|bestatt\w*|verstorbenen\w*|baustellen\w*|burgerauto\w*|inklusion\w*|carsharing\w*|"
    r"begleit\w*|hausnotruf\w*|vor\s+ort|pizza\w*|lieferando|essenslieferung\w*|essen\s+auf\s+radern)\b"
)
# Правила маршрута, которые сами по себе говорят о местной развозке.
_LOCAL_ROUTE_CODES = frozenset({
    "driver_local_delivery",
    "driver_many_stops",
    "driver_mass_stop_count",
    "driver_door_to_door_delivery",
    "driver_parcel_delivery",
    "driver_press_distribution",
    "driver_muscle_powered_vehicle",
})
# Дорога на работу от места жительства.
#
# Пороги подобраны под сельскую Германию, а не под большой город: если человек
# живёт в Трибзесе, ближайший рынок труда — Росток в 42 км, и штрафовать за него
# весь регион бессмысленно (на калибровке "40 км = штраф" из hot вылетели 22 из
# 47 нормальных складских вакансий). Поэтому до ~50 км — нейтральная зона,
# ближние города получают небольшой плюс, а штраф начинается там, где ежедневная
# поездка кончается и начинается переезд.
_COMMUTE_BANDS: tuple[tuple[float, int], ...] = (
    (15.0, 5),
    (30.0, 3),
    (DAILY_COMMUTE_LIMIT_KM, 0),
    (80.0, -5),
    (120.0, -10),
)
_COMMUTE_FAR_PENALTY = -18
_COMMUTE_UNKNOWN_PENALTY = -3
# Готовность к переезду не делает дорогу короче, но меняет её смысл: далёкая
# вакансия перестаёт быть ошибкой и становится вариантом с переездом.
_COMMUTE_RELOCATION_FLOOR = -8


def _commute_distance_hit(
    signals: VacancySignalSnapshot,
    profile: SearchProfileContext,
) -> RuleHit | None:
    """Балл за реальное расстояние от места жительства до работы.

    Считается от дома, а не от города поиска: искать можно по Ростоку, живя в
    другом месте, и ездить придётся именно из дома.
    """
    distance = signals.distance_from_home_km
    if distance is None:
        # Молчание здесь означало бы, что вакансия без локации выгоднее вакансии
        # с локацией: соперники получают штраф за дорогу, а она — ноль, и всплывает
        # наверх. В прогоне по всей Германии верхнюю строку заняла именно такая.
        # Штраф маленький: виноват источник, а не вакансия.
        if not profile.home_city:
            return None
        return RuleHit(
            code="commute_distance_unknown",
            label_ru="источник не указал место работы",
            weight=_COMMUTE_UNKNOWN_PENALTY,
        )

    weight = _COMMUTE_FAR_PENALTY
    for limit, band_weight in _COMMUTE_BANDS:
        if distance <= limit:
            weight = band_weight
            break

    if weight < 0 and profile.relocation_ready:
        # Город, который человек сам вписал в поиск, при готовности к переезду —
        # это выбор, а не дальняя дорога. Штраф −8 здесь ставил каждую обычную
        # ростокскую вакансию ровно на 69, на балл ниже горячих, и категорию
        # решало расстояние, а не сама вакансия.
        if signals.matched_search_city and not signals.outside_requested_cities:
            return RuleHit(
                code="commute_distance",
                label_ru=f"{distance:.0f} км от дома — в выбранном городе, с переездом",
                weight=0,
            )
        weight = max(weight, _COMMUTE_RELOCATION_FLOOR)

    # Ноль баллов не значит «молчать». Расстояние — это то, что человек хочет
    # видеть на карточке, и в нейтральной полосе оно так же важно: без этой
    # строки километраж считался, но пользователю не показывался ни разу из
    # двадцати девяти вакансий.
    if weight > 0:
        label = f"рядом с домом, {distance:.0f} км"
    elif weight == 0:
        label = f"{distance:.0f} км от дома"
    elif profile.relocation_ready:
        label = f"{distance:.0f} км от дома — реально только с переездом"
    else:
        label = f"{distance:.0f} км от дома — далеко ездить"
    return RuleHit(code="commute_distance", label_ru=label, weight=weight)


def _press_distribution_hit(
    signals: VacancySignalSnapshot,
    profile: SearchProfileContext,
    existing_negative_hits: list[RuleHit],
) -> RuleHit | None:
    """Разноска газет — пешая работа рано утром, а профиль работает на машине.

    Не скрывается: на машине газеты тоже развозят. Но для такого профиля это
    нецелевая роль, и выше настоящей доставки она стоять не должна.
    """
    if not signals.press_distribution_signal:
        return None
    if not profile.transport_modes or "foot" in profile.transport_modes:
        return None
    if any(hit.code == "driver_press_distribution" for hit in existing_negative_hits):
        return None
    return RuleHit(
        code="press_distribution_non_target",
        label_ru="разноска газет (обычно пешком, рано утром) — нецелевая роль для работы на машине",
        weight=get_relevance_config().press_distribution_penalty,
    )


# --- Оплата и форма занятости относительно ориентиров профиля ---
#
# Веса небольшие намеренно. Главный вопрос скоринга — «подходит ли работа», и
# оплата его не переопределяет: вакансия ниже ориентира остаётся в выдаче, просто
# ниже в списке. Неизвестная оплата НЕ штрафуется — в Германии её чаще не пишут,
# и наказывать за молчание работодателя значит терять живые вакансии.
_SALARY_ABOVE_TARGET_BONUS = 6
_SALARY_NEAR_TARGET_BONUS = 2
_SALARY_BELOW_TARGET_PENALTY = -8
# Насколько ниже ориентира ставка ещё считается «около него», а не «ниже».
_SALARY_NEAR_TARGET_TOLERANCE = 0.95
_EMPLOYMENT_TYPE_MATCH_BONUS = 4
_EMPLOYMENT_TYPE_MISMATCH_PENALTY = -10
# Самозанятость, когда в профиле про неё не сказано: это риск, а не запрет.
_SELF_EMPLOYMENT_UNKNOWN_PENALTY = -6
# Тяжёлая нагрузка, когда в профиле про неё не сказано.
_HEAVY_PHYSICAL_UNKNOWN_PENALTY = -4


def _salary_hit(
    signals: VacancySignalSnapshot,
    profile: SearchProfileContext,
) -> RuleHit | None:
    """Балл за ставку относительно ориентира профиля.

    Молчит в трёх случаях, и каждый по своей причине:

    * ориентира в профиле нет — сравнивать не с чем;
    * ставку из текста вычислить не удалось — это «неизвестно», а не «мало»;
    * ставка указана в нетто — пересчёт в брутто по объявлению невосстановим, и
      сравнивать нетто с брутто-ориентиром значит занижать вакансию на треть
      без оснований (см. SalarySignals.is_comparable).
    """
    target = profile.min_salary_eur_per_hour
    if target is None or target <= 0:
        return None
    if not signals.salary_is_comparable or signals.salary_hourly_eur is None:
        return None

    hourly = signals.salary_hourly_eur
    # Ставка из месячной суммы при неполной неделе: часы видны в метке.
    basis = f" (при {signals.salary_weekly_hours:g} ч/нед)" if signals.salary_weekly_hours is not None else ""
    if hourly >= target:
        return RuleHit(
            code="salary_above_target",
            label_ru=f"оплата {hourly:.2f} €/час{basis} — не ниже ориентира {target:.2f} €/час",
            weight=_SALARY_ABOVE_TARGET_BONUS,
        )
    if hourly >= target * _SALARY_NEAR_TARGET_TOLERANCE:
        return RuleHit(
            code="salary_near_target",
            label_ru=f"оплата {hourly:.2f} €/час{basis} — почти ориентир {target:.2f} €/час",
            weight=_SALARY_NEAR_TARGET_BONUS,
        )
    return RuleHit(
        code="salary_below_target",
        label_ru=f"оплата {hourly:.2f} €/час{basis} ниже ориентира {target:.2f} €/час",
        weight=_SALARY_BELOW_TARGET_PENALTY,
    )


def _employment_type_hit(
    signals: VacancySignalSnapshot,
    profile: SearchProfileContext,
) -> RuleHit | None:
    """Балл за совпадение формы занятости. Молчит, когда сравнивать нечего."""
    if not profile.employment_types or not signals.employment_types:
        return None
    matched = set(profile.employment_types) & set(signals.employment_types)
    if matched:
        labels = ", ".join(sorted(EMPLOYMENT_TYPE_LABELS_RU.get(code, code) for code in matched))
        return RuleHit(
            code="employment_type_match",
            label_ru=f"форма занятости подходит: {labels}",
            weight=_EMPLOYMENT_TYPE_MATCH_BONUS,
        )
    labels = ", ".join(EMPLOYMENT_TYPE_LABELS_RU.get(code, code) for code in signals.employment_types)
    return RuleHit(
        code="employment_type_mismatch",
        label_ru=f"форма занятости не та, что нужна профилю: {labels}",
        weight=_EMPLOYMENT_TYPE_MISMATCH_PENALTY,
    )


# Упоминание профильной темы только в теле объявления — слабый сигнал: он
# подтверждает, что вакансия из смежного мира, но не то, что это нужная работа.
_BODY_ONLY_ROLE_BONUS = 8
_BODY_ONLY_DESIRED_BONUS = 4
# Слова доставки в теле не говорят о работе ничего: "Berliner Kurier" — газета
# в подписи издательства, "Fahrer" — строка в списке профессий для
# Quereinsteiger, "Kurierfahrten" — побочная обязанность зуботехника. Careerjet
# к тому же режет описание вокруг поискового слова, и такое упоминание попадает
# в вырезку гарантированно. Поэтому бонус за тело это семейство не получает.
_NO_BODY_ONLY_BONUS_CODES = frozenset({"delivery_driving_family"})


def _has_body_only_bonus_hit(hits: tuple[RuleHit, ...]) -> bool:
    return any(hit.code not in _NO_BODY_ONLY_BONUS_CODES for hit in hits)

# Подписи семейств для карточки. Раньше на любое попадание выводилось
# "целевая складская или производственная роль", и IT-вакансия объясняла себя
# пользователю как складская.
_ROLE_FAMILY_LABELS: dict[str, str] = {
    "warehouse_family": "складская роль",
    "logistics_family": "логистическая роль",
    "packaging_family": "роль в упаковке",
    "production_family": "производственная роль",
    "helper_family": "простая вспомогательная роль",
    "delivery_driving_family": "роль в доставке или вождении",
    "vehicle_logistics_family": "роль в автомобильной логистике",
    "light_goods_transport_family": "перевозка грузов на лёгком автомобиле",
}


def _role_family_label(hits: tuple[RuleHit, ...]) -> str:
    """Подпись по фактически сработавшим семьям, а не общая складская формулировка."""
    labels = [
        label
        for hit in hits
        if (label := _ROLE_FAMILY_LABELS.get(hit.code)) is not None
    ]
    if not labels:
        return "целевая роль по профилю"
    unique = list(dict.fromkeys(labels))
    return unique[0] if len(unique) == 1 else ", ".join(unique[:2])


_DRIVER_B_POSITIVE_BONUS_CAP = 28
_DRIVER_B_NEGATIVE_PENALTY_FLOOR = -36
_DRIVER_B_LONG_ROUTE_FEW_STOPS_BONUS = 5


def _search_terms_match_vacancy(combined_text: str, search_query_terms: tuple[str, ...]) -> bool:
    """Return True if any distinctive token from search_query_terms has a bidirectional
    substring match with any token in the vacancy text.

    Bidirectional: term_token ⊆ vacancy_token  OR  vacancy_token ⊆ term_token.
    Only tokens of length >= 5 are considered to avoid noise from short common words.
    """
    vacancy_tokens = frozenset(t for t in combined_text.split() if len(t) >= 5)
    if not vacancy_tokens:
        return False
    for term in search_query_terms:
        term_norm = normalize_profile_text(term)
        for tok in term_norm.split():
            if len(tok) < 5:
                continue
            if any(tok in vt or vt in tok for vt in vacancy_tokens):
                return True
    return False

_LOW_LANGUAGE_BONUS = 12
_LOW_LANGUAGE_UNCONFIRMED_BONUS = 6

_UKRAINIAN_WELCOME_BONUS = 8
_AI_TOOLS_SIGNAL_BONUS_CAP = 40
_AI_TOOLS_LANGUAGE_FIT_BONUS = 12
_AI_TOOLS_ENGLISH_PREFERRED_PENALTY = -6
_AI_TOOLS_CLASSIC_TITLE_PENALTY = -24


class VacancyScorer:
    """Transparent deterministic scorer for PHASE 7 results."""

    def __init__(self, *, filter_engine: FilterEngine | None = None) -> None:
        self.filter_engine = filter_engine or FilterEngine()

    def score(
        self,
        canonical: CanonicalVacancyGroup,
        profile: SearchProfileContext,
        *,
        signals: VacancySignalSnapshot | None = None,
        filter_result: FilterResult | None = None,
        feedback_adjustment: int | None = None,
        feedback_source_adjustment: int | None = None,
        search_mode: str | None = None,
        today: date | None = None,
    ) -> ScoreResult:
        resolved_signals = signals or inspect_vacancy(canonical, profile)
        resolved_filter = filter_result or self.filter_engine.evaluate(
            canonical, profile, signals=resolved_signals, search_mode=search_mode
        )

        score = BASE_SCORE
        positive_hits: list[RuleHit] = []
        negative_hits: list[RuleHit] = []

        ai_tools_profile = is_ai_tools_profile(profile)
        eligibility = inspect_it_eligibility(
            canonical, profile,
            remote_search=search_mode == "remote_worldwide" or is_remote_worldwide_location(profile.preferred_locations),
        ) if is_it_candidate_profile(profile) else None

        if resolved_signals.ukrainian_welcome_signal:
            score += _UKRAINIAN_WELCOME_BONUS
            positive_hits.append(
                RuleHit(
                    code="ukrainian_welcome_signal",
                    label_ru="украинцев явно приглашают откликаться",
                    weight=_UKRAINIAN_WELCOME_BONUS,
                )
            )

        if (
            ai_tools_profile and resolved_signals.ai_tools_language_fit_signal
            and not (eligibility and any(h.code == "it_english_review" for h in eligibility.review_hits))
        ):
            score += _AI_TOOLS_LANGUAGE_FIT_BONUS
            positive_hits.append(
                RuleHit(
                    code="ai_tools_language_fit_signal",
                    label_ru="английский и немецкий не указаны как обязательные",
                    weight=_AI_TOOLS_LANGUAGE_FIT_BONUS,
                )
            )

        if ai_tools_profile and resolved_signals.english_preferred_signal:
            score += _AI_TOOLS_ENGLISH_PREFERRED_PENALTY
            negative_hits.append(
                RuleHit(
                    code="english_preferred_signal",
                    label_ru="английский указан как пожелание",
                    weight=_AI_TOOLS_ENGLISH_PREFERRED_PENALTY,
                )
            )

        if ai_tools_profile:
            ai_tools_hits = match_ai_tools_signals(build_ai_tools_match_text(canonical))
            ai_tools_bonus = min(
                _AI_TOOLS_SIGNAL_BONUS_CAP,
                sum(hit.weight for hit in ai_tools_hits),
            )
            if ai_tools_bonus:
                score += ai_tools_bonus
                positive_hits.extend(ai_tools_hits)

            if has_classic_engineering_title(build_ai_tools_title_text(canonical)):
                score += _AI_TOOLS_CLASSIC_TITLE_PENALTY
                negative_hits.append(
                    RuleHit(
                        code="classic_engineering_title",
                        label_ru="заголовок ориентирован на классическую разработку",
                        weight=_AI_TOOLS_CLASSIC_TITLE_PENALTY,
                    )
                )

        if resolved_signals.german_not_required_signal:
            positive_hits.append(
                RuleHit(
                    code="german_not_required_signal",
                    label_ru="немецкий не требуется",
                    weight=0,
                )
            )
        elif resolved_signals.basic_german_signal:
            positive_hits.append(
                RuleHit(
                    code="basic_german_signal",
                    label_ru="достаточно базового немецкого",
                    weight=0,
                )
            )
        elif resolved_signals.no_mandatory_german_mentioned:
            positive_hits.append(
                RuleHit(
                    code="no_mandatory_german_mentioned",
                    label_ru="обязательный немецкий не указан",
                    weight=0,
                )
            )

        # Вес роли задаёт заголовок. Тело объявления сплошь и рядом упоминает склад
        # или логистику мимоходом — как соседний отдел ("Schnittstelle zwischen
        # Vertrieb und Lager") или как отрасль работодателя ("spezialisiert auf
        # Lager- und Logistiksysteme"). Раньше такое упоминание давало +26…+32, и
        # автомастерская с подработкой «шиномонтаж» обгоняла настоящий склад.
        if resolved_signals.positive_role_hits_in_title:
            role_bonus = 26 + min(6, (len(resolved_signals.positive_role_hits_in_title) - 1) * 3)
            score += role_bonus
            positive_hits.append(
                RuleHit(
                    code="priority_role",
                    label_ru=_role_family_label(resolved_signals.positive_role_hits_in_title),
                    weight=role_bonus,
                )
            )
        elif _has_body_only_bonus_hit(resolved_signals.positive_role_hits):
            score += _BODY_ONLY_ROLE_BONUS
            positive_hits.append(
                RuleHit(
                    code="related_role_mention",
                    label_ru="профильная тематика упоминается только в описании",
                    weight=_BODY_ONLY_ROLE_BONUS,
                )
            )

        if resolved_signals.desired_role_hits:
            # Полный вес — когда профиль узнаётся в самом заголовке вакансии.
            # Совпадение, найденное только в теле, слабее: там профильные слова
            # часто описывают соседний отдел или отрасль работодателя.
            if resolved_signals.desired_role_hits_in_title or resolved_signals.positive_role_hits_in_title:
                desired_bonus = 10
            elif _has_body_only_bonus_hit(resolved_signals.desired_role_hits):
                desired_bonus = _BODY_ONLY_DESIRED_BONUS
            else:
                desired_bonus = 0
            if desired_bonus:
                score += desired_bonus
                positive_hits.append(
                    RuleHit(code="desired_role_match", label_ru="совпадает с профилем поиска", weight=desired_bonus)
                )
        elif (
            profile.search_query_terms
            and not resolved_signals.positive_role_hits
            and _search_terms_match_vacancy(resolved_signals.combined_text, profile.search_query_terms)
        ):
            score += 10
            positive_hits.append(RuleHit(code="search_term_match", label_ru="соответствует поисковому термину профиля", weight=10))

        vacancy_is_driving = _vacancy_looks_like_driving(canonical, resolved_signals)
        driver_positive_hits, driver_negative_hits = _score_driver_b_route_fit(
            resolved_signals.combined_text,
            profile,
            vacancy_is_driving=vacancy_is_driving,
        )
        if driver_positive_hits:
            score += min(
                _DRIVER_B_POSITIVE_BONUS_CAP,
                sum(hit.weight for hit in driver_positive_hits),
            )
            positive_hits.extend(driver_positive_hits)
        if driver_negative_hits:
            score += max(
                _DRIVER_B_NEGATIVE_PENALTY_FLOOR,
                sum(hit.weight for hit in driver_negative_hits),
            )
            negative_hits.extend(driver_negative_hits)

        # The dedicated AI-tools profile has its own signal model above. Reusing
        # Python/backend stack bonuses here would double-count AI terms and would
        # incorrectly reward classic engineering depth.
        core_stack_hits = (
            []
            if ai_tools_profile
            else _score_core_stack(resolved_signals.combined_text, profile)
        )
        core_stack_bonus = min(_CORE_STACK_BONUS_CAP, sum(hit.weight for hit in core_stack_hits))
        if core_stack_bonus:
            score += core_stack_bonus
            positive_hits.extend(core_stack_hits)
            if (
                resolved_signals.desired_role_hits
                and resolved_signals.location_match is not False
                and not (resolved_signals.strong_german_required and profile.low_german)
            ):
                score += _CORE_STACK_HOT_COMBO_BONUS
                positive_hits.append(
                    RuleHit(
                        code="core_stack_hot_combo",
                        label_ru="целевой backend плюс профильный стек",
                        weight=_CORE_STACK_HOT_COMBO_BONUS,
                    )
                )
        else:
            non_core_hits = _score_non_core_stack(resolved_signals.combined_text)
            if non_core_hits:
                score += sum(hit.weight for hit in non_core_hits)
                negative_hits.extend(non_core_hits)

        press_hit = _press_distribution_hit(resolved_signals, profile, negative_hits)
        if press_hit is not None:
            score += press_hit.weight
            negative_hits.append(press_hit)

        commute_hit = _commute_distance_hit(resolved_signals, profile)
        if commute_hit is not None:
            score += commute_hit.weight
            (positive_hits if commute_hit.weight >= 0 else negative_hits).append(commute_hit)

        # Оплата и форма занятости — предпочтения профиля, а не жёсткие условия:
        # они меняют место в списке, но не скрывают вакансию.
        for preference_hit in (
            _salary_hit(resolved_signals, profile),
            _employment_type_hit(resolved_signals, profile),
        ):
            if preference_hit is None:
                continue
            score += preference_hit.weight
            (positive_hits if preference_hit.weight >= 0 else negative_hits).append(preference_hit)

        # Самозанятость и тяжёлая нагрузка при НЕЗАПОЛНЕННОМ поле профиля: жёсткого
        # отказа тут нет (его делает FilterEngine, когда человек сказал "нет"), но и
        # молчать нельзя — иначе такая вакансия стоит наравне с трудовым договором.
        if profile.self_employment_ok is None and resolved_signals.requires_self_employment:
            score += _SELF_EMPLOYMENT_UNKNOWN_PENALTY
            negative_hits.append(
                RuleHit(
                    code="self_employment_unknown",
                    label_ru="оформление не трудовым договором; в профиле это не задано",
                    weight=_SELF_EMPLOYMENT_UNKNOWN_PENALTY,
                )
            )
        if profile.physical_work_ok is None and resolved_signals.heavy_physical_signals:
            score += _HEAVY_PHYSICAL_UNKNOWN_PENALTY
            negative_hits.append(
                RuleHit(
                    code="heavy_physical_unknown",
                    label_ru=(
                        "тяжёлая физическая нагрузка: "
                        + resolved_signals.heavy_physical_signals[0]
                    ),
                    weight=_HEAVY_PHYSICAL_UNKNOWN_PENALTY,
                )
            )


        if resolved_signals.low_language_signal and resolved_signals.language_relief_confirmed:
            score += _LOW_LANGUAGE_BONUS
            positive_hits.append(
                RuleHit(code="low_language_signal", label_ru="низкий языковой барьер", weight=_LOW_LANGUAGE_BONUS)
            )
        elif resolved_signals.low_language_signal:
            # Вырезка описания: облегчение правдоподобно, но не проверено, и
            # такая вакансия не должна обгонять ту, чьё описание подтверждено.
            score += _LOW_LANGUAGE_UNCONFIRMED_BONUS
            positive_hits.append(
                RuleHit(
                    code="low_language_signal",
                    label_ru="низкий языковой барьер (по фрагменту описания, проверить)",
                    weight=_LOW_LANGUAGE_UNCONFIRMED_BONUS,
                )
            )

        if resolved_signals.shift_signal and profile.accepts_shifts:
            score += 8
            positive_hits.append(RuleHit(code="shift_signal", label_ru="есть смены", weight=8))
        elif resolved_signals.shift_signal and profile.shift_ok is False:
            score -= 10
            negative_hits.append(RuleHit(code="shift_mismatch", label_ru="роль завязана на смены", weight=-10))

        if resolved_signals.relocation_signal and profile.allows_relocation:
            score += 8
            positive_hits.append(RuleHit(code="relocation_signal", label_ru="есть помощь с переездом или жильем", weight=8))

        if resolved_signals.immediate_start_signal:
            score += 8
            positive_hits.append(RuleHit(code="immediate_start_signal", label_ru="можно быстро выйти", weight=8))

        if resolved_signals.entry_level_signal:
            score += 8
            positive_hits.append(RuleHit(code="entry_level_signal", label_ru="без жесткого упора на опыт", weight=8))

        # A worldwide-remote run deliberately ignores geography (mirrors FilterEngine):
        # never penalize a location "mismatch" the user explicitly opted out of.
        worldwide_search = (
            search_mode == "remote_worldwide"
            or is_remote_worldwide_location(profile.preferred_locations)
        )
        if resolved_signals.location_match:
            score += 6
            positive_hits.append(RuleHit(code="location_match", label_ru="локация совпадает с профилем", weight=6))
        elif (
            resolved_signals.location_match is False
            and profile.relocation_ready is False
            and not worldwide_search
        ):
            score -= 15
            negative_hits.append(RuleHit(code="location_mismatch", label_ru="локация не совпадает с профилем", weight=-15))

        if resolved_signals.strong_german_required and profile.low_german:
            score -= 35
            negative_hits.append(RuleHit(code="strong_german_mismatch", label_ru="явно требуют хороший немецкий", weight=-35))

        if resolved_signals.degree_required:
            penalty = -25 if profile.low_barrier_focus else -12
            score += penalty
            negative_hits.append(RuleHit(code="degree_requirement", label_ru="нужен обязательный профильный диплом", weight=penalty))

        if resolved_signals.vocational_training_required:
            penalty = -22 if profile.low_barrier_focus else -10
            score += penalty
            negative_hits.append(RuleHit(code="vocational_requirement", label_ru="нужен обязательный Ausbildung", weight=penalty))

        if not is_it_candidate_profile(profile) and resolved_signals.strong_experience_required and not resolved_signals.entry_level_signal:
            penalty = -18 if profile.low_barrier_focus else -10
            score += penalty
            negative_hits.append(RuleHit(code="experience_requirement", label_ru="просят заметный профильный опыт", weight=penalty))

        if (
            resolved_signals.negative_role_hits
            and not resolved_signals.positive_role_hits
            and not resolved_signals.desired_role_hits
        ):
            score -= 24
            negative_hits.append(RuleHit(code="negative_role_family", label_ru="роль вне целевого профиля", weight=-24))

        if resolved_signals.excluded_role_hits:
            score -= 32
            negative_hits.append(RuleHit(code="excluded_role", label_ru="роль исключена профилем", weight=-32))

        if resolved_signals.sponsorship_ambiguity:
            score -= 6
            negative_hits.append(
                RuleHit(code="sponsorship_review", label_ru=work_authorization_label(resolved_signals), weight=-6)
            )

        title_penalties = _score_title_shape_penalties(canonical.normalized_title)
        if title_penalties:
            score += sum(hit.weight for hit in title_penalties)
            negative_hits.extend(title_penalties)

        # Различение ВНУТРИ категории. Всё выше отвечает на вопрос «подходит ли роль»,
        # и для профиля, чья категория совпадает с вакансией, даёт всем одинаковый балл.
        # Эти признаки меняются от вакансии к вакансии: свежесть, оплата, тип договора.
        differentiator_hits = quality_differentiator_hits(
            posted_date=canonical.posted_date,
            vacancy_text=resolved_signals.combined_text,
            today=today or utc_now().date(),
        )
        for hit in differentiator_hits:
            score += hit.weight
            if hit.weight >= 0:
                positive_hits.append(hit)
            else:
                negative_hits.append(hit)

        # Bounded feedback adjustment — applied before hard reject cap.
        # Cannot override hard reject: cap below still enforces the deterministic ceiling.
        config = get_relevance_config()
        if feedback_adjustment is not None:
            adj = max(-abs(config.feedback_max_penalty), min(config.feedback_max_bonus, feedback_adjustment))
            if adj > 0:
                score += adj
                positive_hits.append(
                    RuleHit(
                        code="feedback_boost",
                        label_ru="похожие вакансии вы отмечали как подходящие",
                        weight=adj,
                    )
                )
            elif adj < 0:
                score += adj
                negative_hits.append(
                    RuleHit(
                        code="feedback_penalty",
                        label_ru="вакансии с похожим заголовком вы отмечали как нерелевантные",
                        weight=adj,
                    )
                )
        if feedback_source_adjustment:
            source_adj = max(-abs(config.feedback_source_penalty), min(0, feedback_source_adjustment))
            if source_adj < 0:
                score += source_adj
                negative_hits.append(
                    RuleHit(
                        code="feedback_source_penalty",
                        label_ru="этот источник часто показывал вам нерелевантные вакансии",
                        weight=source_adj,
                    )
                )

        # A promising driving snippet is not proof that its critical requirements fit.
        unknown_license = not (
            resolved_signals.required_driver_license_categories
            or resolved_signals.allowed_driver_license_categories
        )
        unknown_german = profile.low_german and not (
            resolved_signals.german_any_required or resolved_signals.strong_german_required
            or resolved_signals.basic_german_signal or resolved_signals.german_not_required_signal
            or re.search(r"\bdeutsch\w*(?:\s+\w+){0,3}\s+(?:von vorteil|wunschenswert|optional)\b", resolved_signals.combined_text)
        )
        cap_reasons: list[tuple[str, str]] = []
        unknown_contract = profile.self_employment_ok is False and not (
            resolved_signals.employed_contract_signal or resolved_signals.employment_types
            or resolved_signals.requires_self_employment
        )
        if (
            resolved_signals.description_insufficient and is_b_only_driving_profile(profile)
            and classify_vacancy_de(canonical.normalized_title) is RoleFamily.VEHICLE_LOGISTICS
            and (unknown_license or unknown_german or unknown_contract)
        ):
            cap_reasons.append(("incomplete_requirements_review", "неполное описание: ключевые требования не подтверждены"))
        if canonical.posted_date and ((today or utc_now().date()) - canonical.posted_date).days > 180:
            cap_reasons.append(("stale_posting_review", "объявлению больше полугода: актуальность требует проверки"))
        # Похожие вакансии человек отметил нерелевантными: понижение не должно
        # растворяться в других плюсах — горячей такая вакансия не бывает.
        if any(hit.code == "feedback_penalty" for hit in negative_hits):
            cap_reasons.append(("feedback_penalty_review", "похожие вакансии вы отмечали нерелевантными — только на проверку"))
        missing_truck = missing_truck_classes(resolved_signals, profile)
        if missing_truck:
            cap_reasons.append((
                "truck_license_review",
                f"нужны права категории {'/'.join(missing_truck)}, а в профиле их нет — только на проверку",
            ))
        route_gate = _long_haul_route_gate(
            canonical,
            resolved_signals,
            profile,
            driver_positive_hits,
            driver_negative_hits,
            vacancy_is_driving=vacancy_is_driving,
        )
        if route_gate == "unknown":
            cap_reasons.append((
                "long_haul_route_unconfirmed",
                "дальние рейсы не подтверждены — проверьте маршрут в оригинале",
            ))
        for code, label in cap_reasons:
            capped = min(score, HOT_BUCKET_MIN_SCORE - 1)
            negative_hits.append(RuleHit(code=code, label_ru=label, weight=capped - score))
            score = capped

        # Не та работа: в «нерелевантные», какие бы бонусы за смены и город ни набрались.
        irrelevant_reasons: list[tuple[str, str]] = []
        if resolved_signals.role_confirmed is False:
            irrelevant_reasons.append((
                "role_not_confirmed",
                "роль не подтверждена: ни заголовок, ни описание не называют искомую работу",
            ))
        if resolved_signals.apprenticeship_signal and not _profile_wants_apprenticeship(profile):
            irrelevant_reasons.append(("apprenticeship", "Ausbildung: это обучение, а не работа"))
        if route_gate == "local":
            irrelevant_reasons.append((
                "long_haul_route_missing",
                "местная развозка или в описании нет дальних рейсов, а профиль ищет дальние",
            ))
        if route_gate == "not_driving":
            irrelevant_reasons.append((
                "long_haul_not_driving",
                "это не работа водителем, а профиль ищет дальние рейсы",
            ))
        for code, label in irrelevant_reasons:
            capped = min(score, MAYBE_BUCKET_MIN_SCORE - 1)
            negative_hits.append(RuleHit(code=code, label_ru=label, weight=capped - score))
            score = capped

        if eligibility is not None:
            positive_hits.extend(eligibility.positive_hits)
            negative_hits.extend(eligibility.negative_hits)
            score += sum(hit.weight for hit in (*eligibility.positive_hits, *eligibility.negative_hits))
            if score > eligibility.score_ceiling:
                negative_hits.append(RuleHit(
                    code="it_eligibility_cap", label_ru="совпадение технологий не отменяет обязательные требования",
                    weight=eligibility.score_ceiling - score,
                ))
                score = eligibility.score_ceiling

        # Defensive hard-reject cap for internal/test callers that invoke score() directly
        # without pre-filtering. In the live search path, hard-rejected items are excluded
        # by _build_result_item before scoring — so this cap does not affect visible results.
        if resolved_filter.hard_reject:
            score = min(score, 35)

        return ScoreResult(
            score=max(0, min(100, score)),
            positive_hits=_dedupe_hits(positive_hits),
            negative_hits=_dedupe_hits(negative_hits),
        )


# Коды, после которых вакансия идёт в «нерелевантные» даже при спорных требованиях.
IRRELEVANT_SCORE_CODES = frozenset({
    "role_not_confirmed", "apprenticeship", "long_haul_route_missing", "long_haul_not_driving",
})
_APPRENTICESHIP_PROFILE_RE = re.compile(r"ausbildung|azubi|обучен|учеб|стаж")


def _profile_wants_apprenticeship(profile: SearchProfileContext) -> bool:
    return any(
        _APPRENTICESHIP_PROFILE_RE.search(normalize_profile_text(text))
        for text in (*profile.desired_roles, *profile.search_query_terms, *profile.run_query_terms)
    )


def has_strong_positive_signals(signals: VacancySignalSnapshot) -> bool:
    """Подтверждённая ставка, полный день, категория B — хотя бы два из трёх.

    Такой вакансии штраф обратной связи не применяется: она из лучших для
    профиля, даже если похожие по названию человек отмечал нерелевантными.
    """
    config = get_relevance_config()
    confirmed_rate = (
        signals.salary_is_comparable
        and signals.salary_hourly_eur is not None
        and signals.salary_hourly_eur >= config.feedback_strong_hourly_eur
    )
    full_time = "full_time" in signals.employment_types
    class_b = "B" in (*signals.required_driver_license_categories, *signals.allowed_driver_license_categories)
    return sum((confirmed_rate, full_time, class_b)) >= 2


def _dedupe_hits(hits: list[RuleHit]) -> tuple[RuleHit, ...]:
    seen: set[str] = set()
    ordered: list[RuleHit] = []
    for hit in hits:
        if hit.code in seen:
            continue
        seen.add(hit.code)
        ordered.append(hit)
    return tuple(ordered)


def _score_core_stack(text: str, profile: SearchProfileContext) -> list[RuleHit]:
    if not _profile_is_it_stack_search(profile):
        return []
    return [
        RuleHit(code=code, label_ru=label, weight=weight)
        for code, label, weight, tokens in _CORE_STACK_RULES
        if any(token in f" {text} " for token in tokens)
    ]


def _score_non_core_stack(text: str) -> list[RuleHit]:
    padded = f" {text} "
    if "python" in padded:
        return []
    return [
        RuleHit(code=code, label_ru=label, weight=weight)
        for code, label, weight, tokens in _NON_CORE_STACK_RULES
        if any(_contains_rule_token(padded, token) for token in tokens)
    ]


def _vacancy_looks_like_driving(
    canonical: CanonicalVacancyGroup,
    signals: VacancySignalSnapshot,
) -> bool:
    """Это вообще водительская вакансия?

    Правила про устройство маршрута описывают, КАК устроена работа водителя.
    К неводительской работе они неприменимы, а срабатывали: «Specialist HSE &
    Product Quality» получал бонус за «deutschlandweit» в тексте и дотягивал до
    раздела «на проверку» у водительского профиля.
    """
    driving_codes = {"delivery_driving_family", "vehicle_logistics_family"}
    if any(hit.code in driving_codes for hit in signals.positive_role_hits_in_title):
        return True
    normalized_title = normalize_text_for_fingerprint(canonical.normalized_title or "")
    return bool(normalized_title) and classify_vacancy_de(normalized_title) in DRIVING_LIKE_FAMILIES


def _score_driver_b_route_fit(
    text: str,
    profile: SearchProfileContext,
    *,
    vacancy_is_driving: bool = True,
) -> tuple[list[RuleHit], list[RuleHit]]:
    if not _profile_is_driver_b_fernverkehr(profile) or not vacancy_is_driving:
        return [], []

    positive_hits = _match_weighted_rules(text, _DRIVER_B_POSITIVE_RULES)
    positive_codes = {hit.code for hit in positive_hits}
    if (
        positive_codes.intersection(_DRIVER_B_LONG_ROUTE_CODES)
        and "driver_few_stops" in positive_codes
    ):
        positive_hits.append(
            RuleHit(
                code="driver_long_route_few_stops_combo",
                label_ru="длинный маршрут с небольшим количеством точек",
                weight=_DRIVER_B_LONG_ROUTE_FEW_STOPS_BONUS,
            )
        )

    return positive_hits, _match_weighted_rules(text, _DRIVER_B_NEGATIVE_RULES)


def _long_haul_route_gate(
    canonical: CanonicalVacancyGroup,
    signals: VacancySignalSnapshot,
    profile: SearchProfileContext,
    route_hits: list[RuleHit],
    local_route_hits: list[RuleHit],
    *,
    vacancy_is_driving: bool,
) -> str | None:
    """Подтверждает ли вакансия дальние рейсы, которые ищет профиль.

    None — правило неприменимо или рейсы подтверждены; "local" — работа названа
    местной (заголовком или правилами маршрута) либо полное описание о дальних
    рейсах молчит — нерелевантно; "unknown" — описания нет, судить не по чему,
    на проверку. Без этого водительская вакансия любого рода — доставка еды,
    развозка по городу — набирала баллы «горячей» за одно совпадение роли
    «Fahrer», и дальние рейсы в выдаче терялись.
    """
    if not _profile_is_driver_b_fernverkehr(profile):
        return None
    if not vacancy_is_driving:
        # Заголовок не о вождении. Дальние рейсы в тексте — повод проверить
        # (бывает «Mitarbeiter Logistik» на Sprinter), иначе это другая работа.
        text_hits = _match_weighted_rules(signals.combined_text, _DRIVER_B_POSITIVE_RULES)
        return "unknown" if any(hit.code in _LONG_HAUL_EVIDENCE_CODES for hit in text_hits) else "not_driving"
    if any(hit.code in _LONG_HAUL_EVIDENCE_CODES for hit in route_hits):
        return None
    title = normalize_text_for_fingerprint(canonical.normalized_title or "")
    if _VEHICLE_TRANSFER_TITLE_RE.search(title):
        return None
    if _LOCAL_DRIVING_TITLE_RE.search(title) or any(hit.code in _LOCAL_ROUTE_CODES for hit in local_route_hits):
        return "local"
    return "unknown" if signals.description_insufficient else "local"


def _profile_is_driver_b_fernverkehr(profile: SearchProfileContext) -> bool:
    return is_long_haul_driver_profile(profile.desired_roles, profile.search_query_terms)


def _match_weighted_rules(
    text: str,
    rules: tuple[tuple[str, str, int, tuple[str, ...]], ...],
) -> list[RuleHit]:
    return [
        RuleHit(code=code, label_ru=label, weight=weight)
        for code, label, weight, patterns in rules
        if any(re.search(pattern, text) for pattern in patterns)
    ]


def _profile_is_it_stack_search(profile: SearchProfileContext) -> bool:
    profile_text = normalize_profile_text(" ".join((*profile.desired_roles, *profile.search_query_terms)))
    return any(
        token in profile_text
        for token in (
            "python",
            "fastapi",
            "django",
            "backend",
            "developer",
            "entwickler",
            "openai",
            "llm",
            "automation",
            "api",
            "scraping",
            "mvp",
        )
    )


def _score_title_shape_penalties(normalized_title: str | None) -> list[RuleHit]:
    text = f" {normalize_profile_text(normalized_title)} "
    if not text.strip():
        return []
    return [
        RuleHit(code=code, label_ru=label, weight=weight)
        for code, label, weight, tokens in _TITLE_SHAPE_PENALTIES
        if any(_contains_rule_token(text, token) for token in tokens)
    ]


# «Leiter» — руководитель (Teamleiter, Lagerleiter), но «Begleiter» — сопровождающий:
# простое вхождение подстроки штрафовало «Fahrer und Begleiter» как руководящую роль.
_LEITER_RE = re.compile(r"(?<!beg)leiter")


def _contains_rule_token(text: str, token: str) -> bool:
    if token == "leiter":
        return bool(_LEITER_RE.search(text))
    return token in text

"""Тесты офлайн-геодистанции: координаты, районы, неизвестные места."""
from __future__ import annotations

import pytest
from app.services.geo_distance import (
    canonical_city,
    distance_km,
    location_matches_city,
    resolve_point,
)


def _km(origin: str, destination: str) -> float | None:
    return distance_km(resolve_point(city=origin), resolve_point(city=destination))


def test_resolves_towns_from_the_bundled_postal_dataset() -> None:
    # Маленький город, которого не было бы в таблице, набранной вручную.
    point = resolve_point(city="Tribsees")

    assert point is not None
    assert 54.0 < point.latitude < 54.2
    assert 12.6 < point.longitude < 12.9


def test_distances_are_symmetric_and_plausible() -> None:
    assert _km("Tribsees", "Tribsees") == 0
    assert 35 < _km("Tribsees", "Rostock") < 50
    assert 25 < _km("Tribsees", "Stralsund") < 40
    assert 600 < _km("Tribsees", "München") < 750
    assert _km("Rostock", "Berlin") == _km("Berlin", "Rostock")


def test_city_districts_resolve_to_their_parent_city() -> None:
    """Источники подставляют название района вместо города."""
    for district in ("Evershagen", "Biestow", "Brinckmansdorf", "Kassebohm", "Seebad Warnemünde"):
        assert canonical_city(district) == "rostock", district
        assert _km("Rostock", district) == 0, district


def test_curated_district_wins_over_a_same_named_municipality() -> None:
    """Diedrichshagen — и район Ростока, и община под Грайфсвальдом в 89 км.

    Почтовый датасет знает вторую; источники, подставляющие название района,
    имеют в виду первую, из-за чего вакансия DRK Rostock уезжала за радиус.
    """
    assert canonical_city("Diedrichshagen") == "rostock"
    assert _km("Rostock", "Diedrichshagen") == 0


def test_english_city_names_resolve() -> None:
    assert canonical_city("Munich") == "munchen"
    assert _km("München", "Munich") == 0


def test_postal_code_resolves_when_the_city_name_is_unknown() -> None:
    point = resolve_point(city="Irgendwo", location_text="18209 Irgendwo, Mecklenburg")

    assert point is not None
    assert 53.9 < point.latitude < 54.3


def test_unknown_place_yields_no_distance_rather_than_zero() -> None:
    assert resolve_point(city="Zzz Unbekannt") is None
    assert distance_km(resolve_point(city="Rostock"), None) is None
    assert distance_km(None, resolve_point(city="Rostock")) is None


def test_qualified_names_fall_back_to_the_head_town() -> None:
    assert _km("Rostock", "Roggentin bei Rostock") is not None
    assert _km("Freiburg", "Freiburg im Breisgau") == 0


def test_office_qualifier_in_brackets_is_not_part_of_the_city() -> None:
    """«Berlin (Zentrale)» — это Берлин; иначе он не опознавался и обходил радиус."""
    assert canonical_city("Berlin (Zentrale)") == "berlin"
    assert _km("Berlin", "Berlin (Zentrale)") == 0
    assert _km("München", "München (Homeoffice)") == 0


def test_parent_city_is_taken_from_the_composite_location() -> None:
    """Adzuna присылает «Billstedt, Hamburg», а нормализатор оставляет район.

    Родительский город при этом известен, и терять его нельзя.
    """
    hamburg = resolve_point(city="Hamburg")
    for district, composite in (
        ("Billstedt", "Billstedt, Hamburg"),
        ("Wolfsanger", "Wolfsanger, Kassel"),
        ("Innenstadt", "Innenstadt, Frankfurt am Main"),
    ):
        point = resolve_point(city=district, location_text=composite)
        assert point is not None, district
    assert distance_km(hamburg, resolve_point(city="Billstedt", location_text="Billstedt, Hamburg")) == 0


def test_leading_city_of_a_compound_name_resolves() -> None:
    assert _km("Berlin", "Berlin-Bezirk Mitte") == 0
    assert _km("Hamburg", "Hamburg-Bezirk Harburg") == 0


def test_leading_word_must_be_a_real_place() -> None:
    """«Bad Homburg» не должен схлопнуться в «Bad»."""
    assert resolve_point(city="Bad Irgendwas") is None


def test_federal_state_gives_a_rough_point_rather_than_nothing() -> None:
    """Земля — не город, но и не «неизвестно»: сто километров лучше пропуска."""
    point = resolve_point(city="Sachsen-Anhalt")

    assert point is not None
    assert 400 < _km("Tribsees", "Sachsen-Anhalt") < 700


def test_country_name_is_not_a_place() -> None:
    """Поиск «по Германии» не должен получить точку и включить радиус."""
    assert resolve_point(city="Deutschland") is None


# ---------------------------------------------------------------------------
# Город вакансии против заказанного города
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    ("location", "city", "expected"),
    [
        # Каждый источник пишет место по-своему — узнаём все написания.
        ("18055 Rostock, Mecklenburg Vorpommern, Deutschland", "Rostock", True),
        ("Gehlsdorf, Rostock", "Rostock", True),
        ("Brinckmansdorf", "Rostock", True),          # район города — это город
        ("Charlottenburg", "Berlin", True),
        ("Potsdam", "Berlin", False),                 # сосед — не Берлин
        ("Roggentin bei Rostock", "Rostock", False),  # отдельная община
        ("10178 Berlin, Berlin, Deutschland", "Rostock", False),
    ],
)
def test_location_matches_city(location: str, city: str, expected: bool) -> None:
    assert location_matches_city(location, city) is expected


@pytest.mark.parametrize("location", ["", "Deutschland", "Remote", "Mecklenburg-Vorpommern"])
def test_unrecognized_location_answers_unknown_not_no(location: str) -> None:
    """«Не знаю» — не то же самое, что «не тот город».

    Вакансию без распознанного адреса нельзя объявить чужой: источник вернул её
    по запросу конкретного города, и молчание работодателя о месте — не повод
    её выбрасывать.
    """
    assert location_matches_city(location, "Berlin") is None


def test_parenthetical_official_name_is_its_own_city_not_a_namesake() -> None:
    """«Frankfurt (Oder)» — не Франкфурт-на-Майне, «Fürstenberg (Havel)» — не Везер."""
    assert canonical_city("Frankfurt (Oder)") == "frankfurt oder"
    assert canonical_city("15230 Frankfurt (Oder)") == "frankfurt oder"
    assert _km("Neustrelitz", "Frankfurt (Oder)") == pytest.approx(150, abs=15)
    assert _km("Neustrelitz", "Fürstenberg (Havel)") == pytest.approx(21, abs=5)
    assert location_matches_city("Frankfurt (Oder)", "Frankfurt am Main") is False
    assert location_matches_city("Fürstenberg (Havel), Brandenburg", "Fürstenberg/Havel") is True
    assert location_matches_city("Fürstenberg", "Fürstenberg/Havel") is False


def test_office_note_in_parentheses_still_belongs_to_the_city() -> None:
    assert canonical_city("Berlin (Zentrale)") == "berlin"
    assert canonical_city("Halle (Saale)") == "halle"

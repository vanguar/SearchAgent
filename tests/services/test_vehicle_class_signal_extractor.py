import pytest
from app.services.vehicle_class_signal_extractor import extract_vehicle_class_signals


def test_extracts_heavy_vehicle_signals() -> None:
    cases = (
        ("LKW Fahrer im Fernverkehr", "LKW"),
        ("Fahrmischerfahrer", "Fahrmischer"),
        ("Fahrer Betonmischer", "Betonmischer"),
        ("Betonpumpenfahrer (m/w/d)", "Betonpumpe"),
        ("Kipperfahrer", "Kipper"),
        ("Fahrer für Kippsattel", "Kipper"),
        ("Kraftfahrer Silofahrzeug", "Silofahrzeug"),
        ("Tankwagenfahrer", "Tankwagen"),
        ("Sattelzugfahrer", "Sattelzug"),
        ("Fahrer 40-Tonner", "40 t"),
        ("Fahrer 7,5 t", "7,5 t"),
        ("Busfahrer Klasse D", "Bus"),
    )

    for text, expected in cases:
        result = extract_vehicle_class_signals(text)

        assert expected in result.heavy_vehicle, text


def test_extracts_professional_heavy_driver_qualifications() -> None:
    cases = (
        ("Fahrer mit Fahrerkarte", "Fahrerkarte"),
        ("Berufskraftfahrerqualifikation Code 95 erforderlich", "Berufskraftfahrerqualifikation"),
        ("Schlüsselzahl 95 erforderlich", "Code 95"),
        ("BKrFQG Grundqualifikation", "Berufskraftfahrerqualifikation"),
        ("digitale Fahrerkarte", "Fahrerkarte"),
        ("Tachographenkarte", "Fahrerkarte"),
        ("ADR Fahrer Fernverkehr", "ADR-Schein"),
        ("ADR-Bescheinigung", "ADR-Schein"),
        ("Gefahrgutführerschein", "ADR-Schein"),
    )

    for text, expected in cases:
        result = extract_vehicle_class_signals(text)

        assert expected in result.heavy_qualification, text


def test_extracts_light_commercial_vehicle_signals() -> None:
    cases = (
        ("Sprinterfahrer Fernverkehr Klasse B", "Sprinter"),
        ("Transporterfahrer deutschlandweit", "Transporter"),
        ("Fahrer bis 3,5 t", "bis 3,5 t"),
        ("Kleintransporter Direktfahrten", "Kleintransporter"),
        ("Planensprinter Fahrer", "Planensprinter"),
        ("Koffersprinter Fahrer", "Koffersprinter"),
        ("Servicefahrer mit Kastenwagen", "Kastenwagen"),
        ("Fahrer mit PKW", "PKW"),
    )

    for text, expected in cases:
        result = extract_vehicle_class_signals(text)

        assert expected in result.light_commercial, text


def test_generic_driver_words_are_not_heavy_signals() -> None:
    for text in (
        "Fahrer",
        "Auslieferungsfahrer",
        "Kurierfahrer",
        "Servicefahrer",
        "Kraftfahrer mit Sprinter bis 3,5 t",
    ):
        result = extract_vehicle_class_signals(text)

        assert not result.heavy_vehicle, text
        assert not result.heavy_qualification, text


def test_vehicle_mass_requires_driver_or_vehicle_context() -> None:
    result = extract_vehicle_class_signals("Wir bewegen täglich bis zu 12 t Waren im Lager.")

    assert "12 t" not in result.heavy_vehicle


def test_ignores_negated_heavy_vehicle_and_qualification_mentions() -> None:
    cases = (
        "Auslieferungsfahrer - kein LKW, nur Sprinter bis 3,5 t",
        "Kurierfahrer mit Transporter - auch ohne LKW-Führerschein möglich",
        "Kleintransporter Fahrer - Sie fahren keinen LKW, sondern unseren Kleintransporter",
        "Sprinterfahrer, nicht als Berufskraftfahrer eingesetzt",
        "Fahrer Klasse B, keine Fahrerkarte erforderlich",
    )

    for text in cases:
        result = extract_vehicle_class_signals(text)

        assert not result.heavy_vehicle, text
        assert not result.heavy_qualification, text


def test_light_signal_does_not_override_non_negated_heavy_conflict() -> None:
    result = extract_vehicle_class_signals("Einsatz mit Sprinter oder Sattelzug")

    assert "Sprinter" in result.light_commercial
    assert "Sattelzug" in result.heavy_vehicle


def test_truck_only_brands_count_as_heavy_when_a_driving_context_is_present() -> None:
    # Объявление RW Transporte не содержит слова "LKW" вообще: грузовик выдают
    # только марки и груз. Раньше оно набирало 93/100 и вставало первым.
    text = (
        "Kraftfahrer (m/w/d) Fernverkehr Montag-Freitag. Du fährst Betonfertigteile "
        "und Stahl auf offener Platte. Personenbezogenes Fahrzeug der Marken DAF, "
        "Volvo und Mercedes."
    )

    result = extract_vehicle_class_signals(text)

    assert "DAF" in result.heavy_vehicle


def test_truck_brand_without_driving_context_is_not_a_heavy_signal() -> None:
    # "DaF" — Deutsch als Fremdsprache. Вне водительского контекста это не грузовик.
    result = extract_vehicle_class_signals("Lehrkraft für DaF und Alphabetisierung")

    assert result.heavy_vehicle == ()


def test_kraftfahrer_alone_is_only_a_weak_heavy_signal() -> None:
    result = extract_vehicle_class_signals("Kraftfahrer (m/w/d) Fernverkehr")

    assert result.heavy_vehicle == ()
    assert "Kraftfahrer" in result.heavy_vehicle_context


def test_light_commercial_evidence_coexists_with_the_weak_signal() -> None:
    # Слабый сигнал остаётся, но рядом есть явный лёгкий транспорт — решает фильтр.
    result = extract_vehicle_class_signals("Kraftfahrer für Sprinter bis 3,5 t, Direktfahrten")

    assert result.heavy_vehicle == ()
    assert "Kraftfahrer" in result.heavy_vehicle_context
    assert "Sprinter" in result.light_commercial


def test_berufskraftfahrer_is_context_without_proof_of_heavy_transport() -> None:
    result = extract_vehicle_class_signals("Berufskraftfahrer im Fernverkehr")

    assert "Berufskraftfahrer" in result.heavy_vehicle_context
    assert not result.heavy_vehicle


def test_colleague_enumeration_with_lkw_drivers_is_not_a_heavy_requirement() -> None:
    text = (
        "Pakete, Briefe und Waren jeden Tag möglich machen: die Zusteller:innen, "
        "die Beschäftigten im Lager, die Lkw-Fahrer:innen und viele mehr."
    )
    assert extract_vehicle_class_signals(text).heavy_vehicle == ()


@pytest.mark.parametrize("text", [
    "Wir suchen LKW-Fahrer:innen (m/w/d) für den Nahverkehr",
    "Wir suchen Fahrer:innen und LKW-Fahrer:innen (m/w/d)",
])
def test_sought_lkw_driver_group_stays_heavy(text: str) -> None:
    assert extract_vehicle_class_signals(text).heavy_vehicle == ("LKW",)


@pytest.mark.parametrize("text", ["Fahrer m/w/d für Silotransporte", "Fahrer für Siloverkehr im Nahverkehr"])
def test_silo_transport_is_heavy(text: str) -> None:
    assert extract_vehicle_class_signals(text).heavy_vehicle == ("Silofahrzeug",)

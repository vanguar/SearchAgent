from __future__ import annotations

import re
from dataclasses import dataclass

from app.services.signal_negation import is_negated_signal, normalize_signal_text


@dataclass(frozen=True, slots=True)
class VehicleClassSignals:
    light_commercial: tuple[str, ...] = ()
    heavy_vehicle: tuple[str, ...] = ()
    heavy_qualification: tuple[str, ...] = ()
    # Признаки тяжёлого транспорта, которые НЕ являются доказательством сами по себе:
    # объявление на Sprinter вполне может называть водителя "Kraftfahrer". Сохраняем
    # контекст, но он не доказывает ограничения C/CE даже при отсутствии слов PKW/B.
    heavy_vehicle_context: tuple[str, ...] = ()


_LIGHT_COMMERCIAL_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("Planensprinter", re.compile(r"\bplanensprinter\b")),
    ("Koffersprinter", re.compile(r"\bkoffersprinter\b")),
    ("Kleintransporter", re.compile(r"\bkleintransporter\b")),
    ("Kastenwagen", re.compile(r"\bkastenwagen\b")),
    ("Sprinter", re.compile(r"\bsprinter\w*\b")),
    ("Transporter", re.compile(r"\btransporter\w*\b")),
    ("PKW", re.compile(r"\bpkw\b")),
    ("bis 3,5 t", re.compile(r"\bbis\s+3\s+5\s*(?:t|tonnen?)\b")),
    ("3,5-Tonner", re.compile(r"\b3\s+5\s+tonner\b")),
    ("3,5 t", re.compile(r"\b3\s+5\s*(?:t|tonnen?)\b")),
    ("Klasse B", re.compile(r"\b(?:fuhrerschein\s+)?klasse\s+b\b")),
)

_HEAVY_VEHICLE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("LKW", re.compile(r"\b(?:lkw|lastkraftwagen|truck(?:\s+driver)?|trucker)\b")),
    ("Sattelzug", re.compile(r"\bsattel(?:zug(?:maschine)?|auflieger)\w*\b")),
    ("Zugmaschine", re.compile(r"\bzugmaschine\w*\b")),
    ("Gliederzug", re.compile(r"\bgliederzug\w*\b")),
    ("Lastzug", re.compile(r"\blastzug\w*\b")),
    ("Schwerlastverkehr", re.compile(r"\bschwerlastverkehr\w*\b")),
    ("Schwertransport", re.compile(r"\bschwertransport\w*\b")),
    ("Fahrmischer", re.compile(r"\b(?:fahrmischer|betonfahrmischer)\w*\b")),
    ("Betonmischer", re.compile(r"\bbetonmisch(?:er|fahrzeug)\w*\b")),
    # Автобетононасос стоит на шасси грузовика: категория B к нему не подходит.
    ("Betonpumpe", re.compile(r"\bbetonpump\w*\b")),
    ("Kipper", re.compile(r"\b(?:kipper(?:fahrer)?|kippsattel|kippsilo|muldenkipper)\w*\b")),
    (
        "Silofahrzeug",
        re.compile(
            r"\b(?:silofahrzeug|silowagen|silofahrer|silotransport|siloverkehr|silozug)\w*\b|"
            r"\bsilo\s+lkw\b|\b(?:kraftfahrer|fahrer)\w*\s+(?:fur\s+)?silo\b|"
            r"\bsilo\s+(?:fahrzeug|wagen|fahrer|verkehr|transport)\w*\b"
        ),
    ),
    ("Tankwagen", re.compile(r"\b(?:tankwagen|tankfahrzeug|tanklastwagen|tankzug)\w*\b")),
    ("Abrollkipper", re.compile(r"\babrollkipper\w*\b")),
    ("Absetzkipper", re.compile(r"\babsetzkipper\w*\b")),
    ("Container-LKW", re.compile(r"\bcontainer\s+(?:lkw|lastwagen|fahrzeug)\w*\b")),
    ("Müllfahrzeug", re.compile(r"\b(?:mullfahrzeug|mullwagen)\w*\b")),
    ("Baustellen-LKW", re.compile(r"\bbaustellen\s+(?:lkw|lastwagen|fahrzeug)\w*\b")),
    ("Wechselbrücke", re.compile(r"\bwechselbruck(?:e|enverkehr|en)\w*\b")),
    # «Ladekran» сам по себе не доказывает грузовик: это риск, а не отказ
    # (см. license_requirement_signals).
    ("Kran-LKW", re.compile(r"\bkran\s+(?:lkw|lastwagen)\b")),
    ("Bus", re.compile(r"\b(?:busfahrer|omnibus|linienbus|reisebus)\w*\b")),
)

# Марки и модели, которые выпускаются только как грузовики: объявление, называющее их,
# не про Sprinter. Требуют транспортного контекста (как и тоннаж), потому что короткие
# токены совпадают с аббревиатурами из других областей ("daf" — Deutsch als Fremdsprache).
_HEAVY_TRUCK_BRAND_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("DAF", re.compile(r"\bdaf\b")),
    ("Scania", re.compile(r"\bscania\b")),
    ("Mercedes Actros", re.compile(r"\b(?:actros|arocs|atego|axor)\b")),
    ("MAN TG", re.compile(r"\btg[lmsx]\b")),
    ("Iveco", re.compile(r"\b(?:stralis|eurocargo)\b")),
    ("Volvo FH/FM", re.compile(r"\bvolvo\s+f[hm]\b")),
    ("Renault Trucks", re.compile(r"\brenault\s+trucks?\b")),
)

# Общие названия водителя, включая рубрики агентств и BA, не доказывают класс транспорта.
_HEAVY_CONTEXT_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("Berufskraftfahrer", re.compile(r"\bberufskraftfahrer(?:in)?\b")),
    ("Kraftfahrer", re.compile(r"\bkraftfahrer(?:in)?\b")),
)

_HEAVY_QUALIFICATION_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "Berufskraftfahrerqualifikation",
        re.compile(r"\bberufskraftfahrerqualifikation\w*\b|\bbkrfqg\b|\bgrundqualifikation\w*\b"),
    ),
    ("Code 95", re.compile(r"\b(?:schlusselzahl|kennziffer|ziffer|code)\s+95\b")),
    ("Fahrerkarte", re.compile(r"\b(?:digitale\s+)?fahrerkarte\w*\b|\btachographenkarte\w*\b")),
    (
        "ADR-Schein",
        re.compile(
            r"\badr\s+(?:schein|bescheinigung|fahrer)\w*\b|"
            r"\bfahrer\w*\s+(?:mit\s+)?adr\b|\bgefahrgutfuhrerschein\w*\b"
        ),
    ),
)

# Масса выше 3,5 т — это уже категория C1/C. "7,49 t" — та же граница, что
# "7,5 t". Точка в "7.5" после нормализации превращается в "; ".
_HEAVY_MASS_RE = re.compile(r"\b(?P<mass>7;?\s+(?:49|5)|12|18|40)\s*(?:t|tonnen?|tonner)\b")
# Контекст водителя — и составные названия доставки: "Paketzusteller bis 7,5t"
# говорит о машине так же ясно, как "Fahrer bis 7,5t".
_DRIVER_OR_VEHICLE_CONTEXT_RE = re.compile(
    r"\b(?:fahrer|fahrerin|kraftfahrer|berufskraftfahrer|fahrzeug|fahrzeuge|fahrzeugen|"
    r"lkw|lastwagen|transporter|tonner|zugmaschine)\w*\b"
    r"|\b\w+(?:fahrer|zusteller)\w*\b"
)


# «die Zusteller:innen, die Beschäftigten im Lager, die Lkw-Fahrer:innen und viele
# mehr» — шаблон работодателя перечисляет коллег, а не требования к кандидату.
# Групповое «LKW-Fahrer:innen» маскируется, только когда рядом названа ещё одна
# группа во множественном числе: «Wir suchen LKW-Fahrer:innen (m/w/d)» остаётся.
_COLLEAGUE_HEAVY_RE = re.compile(r"\blkw\s+fahrer\s+innen\b")
_OTHER_GROUP_RE = re.compile(r"\b(?!\w*fahrer\b)\w{4,}\s+innen\b|\bbeschaftigten\b|\bkolleg\w*\b")
_COLLEAGUE_WINDOW = 100


def _mask_colleague_mentions(normalized: str) -> str:
    def mask(match: re.Match[str]) -> str:
        before = _COLLEAGUE_HEAVY_RE.sub(" ", normalized[max(0, match.start() - _COLLEAGUE_WINDOW):match.start()])
        after = _COLLEAGUE_HEAVY_RE.sub(" ", normalized[match.end():match.end() + _COLLEAGUE_WINDOW])
        if _OTHER_GROUP_RE.search(before) or _OTHER_GROUP_RE.search(after):
            return "kollegen"
        return match.group()

    return _COLLEAGUE_HEAVY_RE.sub(mask, normalized)


def extract_vehicle_class_signals(text: str | None) -> VehicleClassSignals:
    normalized = normalize_signal_text(text)
    if not normalized:
        return VehicleClassSignals()
    normalized = _mask_colleague_mentions(normalized)

    light_commercial = _matching_labels(normalized, _LIGHT_COMMERCIAL_PATTERNS)
    heavy_vehicle = list(_matching_labels(normalized, _HEAVY_VEHICLE_PATTERNS, ignore_negated=True))
    heavy_qualification = _matching_labels(normalized, _HEAVY_QUALIFICATION_PATTERNS, ignore_negated=True)
    heavy_context = _matching_labels(normalized, _HEAVY_CONTEXT_PATTERNS, ignore_negated=True)

    if _DRIVER_OR_VEHICLE_CONTEXT_RE.search(normalized):
        for label in _matching_labels(normalized, _HEAVY_TRUCK_BRAND_PATTERNS, ignore_negated=True):
            if label not in heavy_vehicle:
                heavy_vehicle.append(label)
        for match in _HEAVY_MASS_RE.finditer(normalized):
            if _is_negated_heavy_match(normalized, match):
                continue
            raw_mass = match.group("mass")
            mass = re.sub(r";?\s+", ",", raw_mass)
            label = f"{mass} t"
            if label not in heavy_vehicle:
                heavy_vehicle.append(label)

    return VehicleClassSignals(
        light_commercial=light_commercial,
        heavy_vehicle=tuple(heavy_vehicle),
        heavy_qualification=heavy_qualification,
        heavy_vehicle_context=heavy_context,
    )


def _matching_labels(
    normalized_text: str,
    patterns: tuple[tuple[str, re.Pattern[str]], ...],
    *,
    ignore_negated: bool = False,
) -> tuple[str, ...]:
    labels: list[str] = []
    for label, pattern in patterns:
        matches = pattern.finditer(normalized_text)
        if any(not ignore_negated or not _is_negated_heavy_match(normalized_text, match) for match in matches):
            labels.append(label)
    return tuple(labels)


def _is_negated_heavy_match(normalized_text: str, match: re.Match[str]) -> bool:
    return is_negated_signal(normalized_text, match)

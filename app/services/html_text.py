"""Shared text cleaning for source descriptions and vacancy normalization."""
from __future__ import annotations

import html
import re

_HTML_BLOCK_TAG_RE = re.compile(
    r"</?(?:p|div|br|li|ul|ol|tr|h[1-6]|table|section|article|blockquote)\b[^>]*>",
    re.IGNORECASE,
)
_HTML_TAG_RE = re.compile(r"<[^>]+>")
_WHITESPACE_RUN_RE = re.compile(r"[ \t\u00a0]+")
_BLANK_LINES_RE = re.compile(r"\n{3,}")


def strip_html(text: str) -> str:
    """Convert vacancy HTML to text while preserving block boundaries."""
    without_blocks = _HTML_BLOCK_TAG_RE.sub("\n", text)
    without_tags = _HTML_TAG_RE.sub(" ", without_blocks)
    unescaped = html.unescape(without_tags).replace("\u00a0", " ")
    collapsed = _WHITESPACE_RUN_RE.sub(" ", unescaped)
    lines = [line.strip() for line in collapsed.split("\n")]
    return _BLANK_LINES_RE.sub("\n\n", "\n".join(lines)).strip()


# Байты UTF-8, прочитанные как Latin-1: «Ã¼» вместо «ü», «Ã\x9c» вместо «Ü». Так
# приходит часть объявлений Jooble. Ведущий байт многобайтного символа
# (U+00C2–U+00F4) и за ним 1–3 байта продолжения (U+0080–U+00BF).
_MOJIBAKE_RE = re.compile(r"[Â-ô][\u0080-¿]{1,3}")


def repair_mojibake(text: str | None) -> str | None:
    """Вернуть буквы, испорченные двойной кодировкой, не трогая нормальный текст.

    Чинится каждый подозрительный участок отдельно и только если он целиком
    читается как UTF-8: «Übergaben» с настоящим «Ü» под шаблон не попадает, а
    случайное сочетание вроде «Ä§» не собирается в символ и остаётся как было.
    Без починки «FÃ¼hrerschein» не совпадал ни с одним правилом про права.
    """
    if not text or not _MOJIBAKE_RE.search(text):
        return text

    def fix(match: re.Match[str]) -> str:
        fragment = match.group()
        try:
            repaired = fragment.encode("latin-1").decode("utf-8")
        except UnicodeError:
            return fragment
        # Принимаются только символы, которые реально встречаются в объявлениях:
        # западноевропейские буквы и знаки (ü, ß, é, «, °) и типографская
        # пунктуация (–, „, “). Иначе редкое «Ä§» превращалось бы в «ħ».
        return repaired if all(_is_expected_repair(char) for char in repaired) else fragment

    return _MOJIBAKE_RE.sub(fix, text)


def _is_expected_repair(char: str) -> bool:
    code = ord(char)
    return 0x00A0 <= code <= 0x00FF or 0x2010 <= code <= 0x205F or code == 0x20AC


def looks_like_html(text: str) -> bool:
    return "<" in text and ">" in text and bool(_HTML_TAG_RE.search(text))

from __future__ import annotations

import pytest
from app.core.config import Settings
from app.services.source_adapters.errors import AdapterConfigurationError
from app.services.source_adapters.http import HttpJsonResponse
from app.services.source_adapters.jooble_adapter import JoobleAdapter
from app.services.source_adapters.models import SourceSearchInput


class FixtureTransport:
    def __init__(self, payload: object) -> None:
        self.payload = payload
        self.calls: list[dict[str, object]] = []

    def get_json(self, url: str, **kwargs: object) -> HttpJsonResponse:
        raise AssertionError("Jooble должен использовать POST")

    def post_json(self, url: str, *, body=None, params=None, headers=None, timeout_seconds=10.0) -> HttpJsonResponse:
        self.calls.append({"url": url, "body": body or {}})
        return HttpJsonResponse(url=url, status_code=200, payload=self.payload)


def _settings() -> Settings:
    return Settings(source_jooble_enabled=True, jooble_api_key="test-key")


def test_jooble_adapter_posts_search_body_and_maps_jobs() -> None:
    payload = {
        "totalCount": 2,
        "jobs": [
            {
                "id": "j1",
                "title": "Fahrer",
                "company": "Logistik GmbH",
                "location": "Rostock",
                "updated": "2026-05-20",
                "link": "https://jooble.org/job/j1",
                "salary": "2500 EUR",
            }
        ],
    }
    transport = FixtureTransport(payload)
    adapter = JoobleAdapter(settings=_settings(), http_transport=transport)  # type: ignore[arg-type]

    response = adapter.search(SourceSearchInput(query="fahrer", location="Rostock", radius_km=50, page=2, page_size=10))

    assert transport.calls[0]["url"].endswith("/test-key")
    body = transport.calls[0]["body"]
    assert body["keywords"] == "fahrer"
    assert body["location"] == "Rostock"
    assert body["page"] == "2"
    # Крупная страница вместо page_size: квота Jooble считает запросы, а не вакансии.
    assert body["ResultOnPage"] == 100
    assert body["radius"] == "40"
    assert response.total_count == 2
    assert response.records[0].external_id == "j1"
    assert response.records[0].raw_payload["salary"] == "2500 EUR"


def test_jooble_adapter_requires_api_key() -> None:
    adapter = JoobleAdapter(
        settings=Settings(source_jooble_enabled=True, jooble_api_key=None),
        http_transport=FixtureTransport({}),
    )

    with pytest.raises(AdapterConfigurationError):
        adapter.search(SourceSearchInput(query="fahrer"))


def test_jooble_descriptor_is_error_without_api_key() -> None:
    adapter = JoobleAdapter(settings=Settings(source_jooble_enabled=True, jooble_api_key=None))

    descriptor = adapter.describe()

    assert descriptor.source_id == "jooble"
    assert descriptor.status_kind == "error"
    assert descriptor.enabled is True


def test_jooble_empty_answer_is_reported_instead_of_looking_like_no_results() -> None:
    """Ключ, выданный под другую страну, даёт 200 и пустое тело на ЛЮБОЙ запрос.

    В реальных прогонах (Росток, 2026-09-13) Jooble во всех трёх поисках показывал
    «Нет результатов» — неотличимо от честного пустого поиска.
    """
    transport = FixtureTransport({"totalCount": 0, "jobs": []})
    adapter = JoobleAdapter(settings=_settings(), http_transport=transport)  # type: ignore[arg-type]

    response = adapter.search(SourceSearchInput(query="Lagerarbeiter", location="Rostock"))

    assert response.records == ()
    assert response.warnings
    assert "не вернул ни одной вакансии" in response.warnings[0]
    assert "SOURCE_JOOBLE_BASE_URL" in response.warnings[0]


def test_jooble_does_not_warn_when_it_actually_returns_vacancies() -> None:
    transport = FixtureTransport(
        {
            "totalCount": 1,
            "jobs": [
                {
                    "id": "j1",
                    "title": "Lagerarbeiter",
                    "company": "Acme",
                    "location": "Rostock",
                    "link": "https://jooble.org/job/j1",
                    "snippet": "Kommissionierung",
                    "updated": "2026-09-10T00:00:00",
                }
            ],
        }
    )
    adapter = JoobleAdapter(settings=_settings(), http_transport=transport)  # type: ignore[arg-type]

    response = adapter.search(SourceSearchInput(query="Lagerarbeiter", location="Rostock"))

    assert len(response.records) == 1
    assert response.warnings == ()


class _FailingTransport(FixtureTransport):
    def __init__(self, status_code: int) -> None:
        super().__init__({})
        self.status_code = status_code

    def post_json(self, url: str, *, body=None, params=None, headers=None, timeout_seconds=10.0) -> HttpJsonResponse:
        from app.services.source_adapters.errors import HttpTransportError

        raise HttpTransportError(url=url, message="<!DOCTYPE html><title>Fehler 403</title>", status_code=self.status_code)


@pytest.mark.parametrize(
    ("status_code", "expected"),
    [(403, "de.jooble.org/api/about"), (429, "суточный лимит")],
)
def test_jooble_explains_rejected_key_and_exhausted_quota(status_code: int, expected: str) -> None:
    from app.services.source_adapters.errors import AdapterRequestError

    adapter = JoobleAdapter(settings=_settings(), http_transport=_FailingTransport(status_code))

    with pytest.raises(AdapterRequestError) as caught:
        adapter.search(SourceSearchInput(query="Fahrer", location="Berlin"))

    assert expected in caught.value.message
    assert "DOCTYPE" not in caught.value.message
    assert caught.value.status_code == status_code


def test_jooble_asks_for_a_large_page_to_save_the_daily_quota() -> None:
    transport = FixtureTransport({"totalCount": 0, "jobs": []})
    adapter = JoobleAdapter(settings=_settings(), http_transport=transport)

    adapter.search(SourceSearchInput(query="Fahrer", location="Berlin", page_size=25))

    assert transport.calls[0]["body"]["ResultOnPage"] == 100

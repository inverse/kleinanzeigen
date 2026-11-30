"""Tests for the Kleinanzeigen client wrapper — session lifecycle and delegation."""

import asyncio
from datetime import UTC, datetime

import httpx
import pytest_socket

from kleinanzeigen import mobile
from kleinanzeigen.client import Kleinanzeigen, _apply_published_after
from kleinanzeigen.mobile import PageProgress
from kleinanzeigen.models import Listing, SearchParams


def _run(awaitable):
    pytest_socket.enable_socket()  # asyncio needs socketpair; fixture re-disables
    try:
        return asyncio.run(awaitable)
    finally:
        pytest_socket.disable_socket()


def _listing(ad_id: str, published_at: datetime | None = None) -> Listing:
    return Listing(
        ad_id=ad_id,
        url=f"https://www.kleinanzeigen.de/s-anzeige/x/{ad_id}",
        title="x",
        price=1,
        location="Berlin",
        distance_km=None,
        description="",
        published_at=published_at,
        is_top_ad=False,
    )


def test_context_manager_closes_owned_session():
    async def main():
        async with Kleinanzeigen() as ka:
            assert not ka._session.is_closed
        assert ka._session.is_closed

    _run(main())


def test_context_manager_keeps_borrowed_session():
    session = httpx.AsyncClient()

    async def main():
        async with Kleinanzeigen(session=session):
            pass
        assert not session.is_closed

    _run(main())
    _run(session.aclose())


def test_iter_search_delegates_to_mobile(monkeypatch):
    calls = []

    def fake(session, params, *, page_delay, max_retries):
        calls.append((session, params, page_delay, max_retries))
        return iter(())

    monkeypatch.setattr(mobile, "iter_search", fake)
    session = httpx.AsyncClient()
    try:
        ka = Kleinanzeigen(session=session, page_delay=0.5, max_retries=7)
        ka.iter_search(SearchParams(query="x"))
    finally:
        _run(session.aclose())

    assert calls == [(session, SearchParams(query="x"), 0.5, 7)]


def test_list_categories_delegates_to_mobile(monkeypatch):
    calls = []

    async def fake(session, query, *, max_retries):
        calls.append((query, max_retries))
        return ["category"]

    monkeypatch.setattr(mobile, "list_categories", fake)
    session = httpx.AsyncClient()
    try:
        result = _run(Kleinanzeigen(session=session).list_categories("auto"))
    finally:
        _run(session.aclose())

    assert result == ["category"]
    assert calls == [("auto", 2)]


def test_search_collects_pages_from_mobile(monkeypatch):
    async def fake_iter(session, params, *, page_delay, max_retries):
        yield PageProgress(1, 2, 1), [_listing("a")]
        yield PageProgress(2, 2, 1), [_listing("b")]

    monkeypatch.setattr(mobile, "iter_search", fake_iter)
    session = httpx.AsyncClient()
    try:
        result = _run(Kleinanzeigen(session=session).search(SearchParams(query="x")))
    finally:
        _run(session.aclose())

    assert [listing.ad_id for listing in result.listings] == ["a", "b"]
    assert result.pages_fetched == 2


def test_get_listing_extracts_ad_id(monkeypatch):
    seen = {}

    async def fake(session, ad_id, *, max_retries):
        seen["ad_id"] = ad_id

    monkeypatch.setattr(mobile, "get_listing", fake)
    session = httpx.AsyncClient()
    try:
        result = _run(
            Kleinanzeigen(session=session).get_listing(
                "https://www.kleinanzeigen.de/s-anzeige/x/12345-230-8729?source=test"
            )
        )
    finally:
        _run(session.aclose())

    assert result is None
    assert seen["ad_id"] == "12345"


def test_apply_published_after_aware_datetime():
    # 22:00 UTC on Jun 1 == 00:00 Jun 2 in Europe/Berlin (CEST, UTC+2).
    listings = [
        _listing("before", datetime(2026, 6, 1, 23, 30)),
        _listing("after", datetime(2026, 6, 2, 0, 30)),
    ]
    kept, stop = _apply_published_after(
        listings, datetime(2026, 6, 1, 22, 0, tzinfo=UTC)
    )
    assert [listing.ad_id for listing in kept] == ["after"]
    assert stop is True

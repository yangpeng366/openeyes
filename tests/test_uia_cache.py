"""Tests for the P0-B UIA tree cache prototype.

Every test uses fake ElementSnapshot objects and an injected reader, so no
real window / UIA tree is needed. The contract under test: TTL and cache
state are advisory for clicks; revalidate always returns fresh coordinates
and fails closed only when identity or a live read is genuinely bad.
"""
from __future__ import annotations

from openeyes.backends.uia_cache import (
    DEFAULT_TTL_SECONDS,
    STALE_ELEMENT_REMOVED,
    STALE_ELEMENT_REPLACED,
    STALE_ELEMENT_STALE,
    STALE_FOCUS_LOST,
    STALE_HWND_CHANGED,
    STALE_NONE,
    ElementSnapshot,
    Locator,
    UIATreeCache,
    revalidate,
)

LOC = Locator(hwnd=42, automation_id="SaveButton", control_type="Button")
T0 = 1000.0


def _snap(bbox=(10, 20, 100, 50), *, at=T0, automation_id="SaveButton",
          control_type="Button", name="Save"):
    return ElementSnapshot(
        bbox=bbox,
        control_type=control_type,
        automation_id=automation_id,
        captured_at=at,
        name=name,
    )


def _reader(bbox=(10, 20, 100, 50), **overrides):
    """A live reader that finds the element at ``bbox``."""

    def read(locator):
        return _snap(bbox, **overrides)

    return read


def _cached(cache, *, bbox=(10, 20, 100, 50), scale_product=None, at=T0):
    cache.put(
        LOC,
        _snap(bbox),
        scale_product=scale_product,
        now=at,
    )


def test_hit_matches_fresh_reread():
    cache = UIATreeCache()
    _cached(cache)
    result = revalidate(cache, LOC, _reader(), now=T0)

    assert result.ok is True
    assert result.stale_reason == STALE_NONE
    assert result.cache_hit is True
    assert result.ttl_seconds == DEFAULT_TTL_SECONDS
    assert result.center == (60, 45)
    assert result.bbox == (10, 20, 100, 50)
    assert result.detail == "cache-hit"


def test_fresh_coordinates_win_over_cached_ones():
    cache = UIATreeCache()
    _cached(cache, bbox=(10, 20, 100, 50))
    result = revalidate(cache, LOC, _reader((12, 22, 100, 50)), now=T0)

    assert result.ok is True
    assert result.bbox == (12, 22, 100, 50)
    assert result.center == (62, 47)


def test_ttl_expiry_still_allows_fresh_click_coordinates():
    cache = UIATreeCache(ttl_seconds=0.4)
    _cached(cache, at=T0)
    result = revalidate(cache, LOC, _reader(), now=T0 + 0.5)

    assert result.ok is True
    assert result.cache_hit is False
    assert result.center == (60, 45)
    assert result.detail == "cache-miss"


def test_empty_cache_still_allows_fresh_click_coordinates():
    cache = UIATreeCache()
    result = revalidate(cache, LOC, _reader(), now=T0)

    assert result.ok is True
    assert result.cache_hit is False
    assert result.bbox == (10, 20, 100, 50)


def test_invalidation_still_allows_fresh_click_coordinates():
    cache = UIATreeCache()
    _cached(cache)
    cache.invalidate(42)
    result = revalidate(cache, LOC, _reader(), now=T0)

    assert result.ok is True
    assert result.cache_hit is False
    assert result.center == (60, 45)


def test_version_bump_still_allows_fresh_click_coordinates():
    cache = UIATreeCache()
    _cached(cache)
    cache.bump_version(42)
    result = revalidate(cache, LOC, _reader(), now=T0)

    assert result.ok is True
    assert result.cache_hit is False
    assert result.center == (60, 45)


def test_large_rect_drift_uses_fresh_rectangle_and_reports_movement():
    cache = UIATreeCache()
    _cached(cache)
    result = revalidate(cache, LOC, _reader((400, 400, 100, 50)), now=T0)

    assert result.ok is True
    assert result.center == (450, 425)
    assert result.bbox == (400, 400, 100, 50)
    assert "rect-moved" in result.detail
    assert "fresh used" in result.detail


def test_dpi_change_uses_fresh_rectangle_and_reports_change():
    cache = UIATreeCache()
    _cached(cache, scale_product=1.0)
    result = revalidate(
        cache, LOC, _reader((20, 30, 100, 50)), now=T0,
        scale_product=1.5,
    )

    assert result.ok is True
    assert result.center == (70, 55)
    assert "scale-changed 1.0->1.5; fresh used" in result.detail


def test_fresh_automation_id_mismatch_fails_closed():
    cache = UIATreeCache()
    _cached(cache)
    result = revalidate(
        cache, LOC,
        _reader(automation_id="DeleteButton"),
        now=T0,
    )

    assert result.ok is False
    assert result.center is None
    assert result.bbox is None
    assert result.stale_reason == STALE_ELEMENT_REPLACED


def test_fresh_control_type_mismatch_fails_closed():
    cache = UIATreeCache()
    _cached(cache)
    result = revalidate(
        cache, LOC,
        _reader(control_type="Edit"),
        now=T0,
    )

    assert result.ok is False
    assert result.center is None
    assert result.stale_reason == STALE_ELEMENT_REPLACED


def test_fresh_name_contains_mismatch_fails_closed():
    locator = Locator(hwnd=42, name_contains="save")
    cache = UIATreeCache()
    result = revalidate(
        cache, locator,
        _reader(automation_id="", name="Delete"),
        now=T0,
    )

    assert result.ok is False
    assert result.stale_reason == STALE_ELEMENT_REPLACED


def test_fresh_name_regex_mismatch_fails_closed():
    locator = Locator(hwnd=42, name_regex=r"^save$")
    cache = UIATreeCache()
    result = revalidate(
        cache, locator,
        _reader(automation_id="", name="Save as"),
        now=T0,
    )

    assert result.ok is False
    assert result.stale_reason == STALE_ELEMENT_REPLACED


def test_hwnd_change_returns_miss_without_live_read():
    cache = UIATreeCache()
    calls = []

    def read(locator):
        calls.append(locator)
        return _snap()

    result = revalidate(cache, LOC, read, now=T0, current_hwnd=99)

    assert result.ok is False
    assert result.center is None
    assert result.stale_reason == STALE_HWND_CHANGED
    assert calls == []


def test_focus_lost_returns_miss_without_live_read():
    cache = UIATreeCache()
    calls = []

    def read(locator):
        calls.append(locator)
        return _snap()

    result = revalidate(cache, LOC, read, now=T0, foreground=7)

    assert result.ok is False
    assert result.center is None
    assert result.stale_reason == STALE_FOCUS_LOST
    assert calls == []


def test_element_removed_returns_miss():
    cache = UIATreeCache()
    _cached(cache)
    result = revalidate(cache, LOC, lambda locator: None, now=T0)

    assert result.ok is False
    assert result.center is None
    assert result.stale_reason == STALE_ELEMENT_REMOVED


def test_unreadable_rect_returns_miss():
    cache = UIATreeCache()
    _cached(cache)

    def boom(locator):
        raise RuntimeError("rectangle unavailable")

    result = revalidate(cache, LOC, boom, now=T0)

    assert result.ok is False
    assert result.center is None
    assert result.stale_reason == STALE_ELEMENT_STALE
    assert "rect-unreadable" in result.detail


def test_configurable_ttl_is_reported_but_does_not_gate_click_reads():
    cache = UIATreeCache(ttl_seconds=2.0)
    _cached(cache, at=T0)

    hit = revalidate(cache, LOC, _reader((10, 20, 100, 50)), now=T0 + 1.0)
    assert hit.ok is True
    assert hit.cache_hit is True
    assert hit.ttl_seconds == 2.0

    expired = revalidate(
        cache, LOC, _reader((20, 30, 100, 50)), now=T0 + 2.5)
    assert expired.ok is True
    assert expired.cache_hit is False
    assert expired.center == (70, 55)
    assert expired.ttl_seconds == 2.0


def test_lookup_reports_hit_and_age_and_ttl_still_gates_scan_path():
    cache = UIATreeCache()
    _cached(cache, at=T0)
    hit = cache.lookup(LOC, now=T0 + 0.1)
    miss = cache.lookup(LOC, now=T0 + 1.0)

    assert hit.cache_hit is True
    assert hit.cache_age_ms == 100
    assert hit.snapshot.bbox == (10, 20, 100, 50)
    assert miss.cache_hit is False
    assert miss.snapshot is None
    assert miss.ttl_seconds == DEFAULT_TTL_SECONDS

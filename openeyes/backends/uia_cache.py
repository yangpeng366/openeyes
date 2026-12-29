"""UIA element-lookup cache prototype (P0-B).

This module is deliberately free of pywinauto / GUI imports: it is a pure
data structure plus a revalidation gate, so it can be unit-tested on a
headless CI machine with fake snapshots.

Hard constraint (non-negotiable): the cache only accelerates tree lookup.
It never supplies coordinates for a click. :func:`revalidate` always uses a
live reader for coordinates; the cache only annotates freshness and movement.
"""
from __future__ import annotations

import re
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass

# Receipt vocabulary. Kept as module constants so CLI / MCP can import the
# names without this module ever touching the GUI stack.
STALE_NONE = "none"
STALE_HWND_CHANGED = "HWND_CHANGED"
STALE_ELEMENT_STALE = "ELEMENT_STALE"
STALE_FOCUS_LOST = "FOCUS_LOST"
STALE_DPI_CHANGED = "DPI_CHANGED"
STALE_ELEMENT_REMOVED = "ELEMENT_REMOVED"
STALE_ELEMENT_REPLACED = "ELEMENT_REPLACED"

#: Default tree-cache TTL in seconds. TTL governs scan/list freshness only.
DEFAULT_TTL_SECONDS = 0.4
DEFAULT_RECT_TOLERANCE_PX = 10
DEFAULT_RECT_TOLERANCE_RATIO = 0.05
DEFAULT_DPI_TOLERANCE_RATIO = 0.10


@dataclass(frozen=True)
class Locator:
    """Cache key: a window handle plus element location conditions."""

    hwnd: int
    automation_id: str = ""
    name_regex: str = ""
    name_contains: str = ""
    control_type: str = ""


@dataclass(frozen=True)
class ElementSnapshot:
    """Cached element value: rectangle, stable identity, capture time."""

    bbox: tuple[int, int, int, int]  # x, y, w, h (window-relative pixels)
    control_type: str
    automation_id: str
    captured_at: float
    name: str = ""
    class_name: str = ""

    @property
    def center(self) -> tuple[int, int]:
        x, y, w, h = self.bbox
        return (x + w // 2, y + h // 2)


@dataclass(frozen=True)
class CacheEntry:
    """A snapshot plus the stamp used to decide whether it is still valid."""

    snapshot: ElementSnapshot
    tree_version: int = 0
    fingerprint: str = ""
    foreground: int = 0
    scale_product: float | None = None


@dataclass(frozen=True)
class LookupResult:
    """Non-clicking lookup result for scan / find (tree-traversal speedup)."""

    snapshot: ElementSnapshot | None
    cache_hit: bool
    cache_age_ms: int
    ttl_seconds: float
    tree_version: int


@dataclass(frozen=True)
class RevalidationResult:
    """The click gate's verdict.

    ``center`` / ``bbox`` are populated only on success and come from the
    fresh re-read, never from the cache. On a miss they are ``None``.
    """

    ok: bool
    center: tuple[int, int] | None
    bbox: tuple[int, int, int, int] | None
    stale_reason: str
    cache_hit: bool
    ttl_seconds: float
    detail: str = ""


Reader = Callable[[Locator], ElementSnapshot | None]


def _rect_within(fresh: tuple[int, int, int, int],
                 cached: tuple[int, int, int, int],
                 tolerance_px: int, tolerance_ratio: float) -> bool:
    fx, fy, fw, fh = fresh
    cx, cy, cw, ch = cached
    allowed_x = max(tolerance_px, tolerance_ratio * max(cw, 1))
    allowed_y = max(tolerance_px, tolerance_ratio * max(ch, 1))
    return (abs(fx - cx) <= allowed_x
            and abs(fy - cy) <= allowed_y
            and abs(fw - cw) <= allowed_x
            and abs(fh - ch) <= allowed_y)


def _identity_matches(locator: Locator, fresh: ElementSnapshot) -> bool:
    """Whether a fresh read still satisfies every requested locator field."""
    if locator.automation_id and fresh.automation_id != locator.automation_id:
        return False
    if locator.control_type and fresh.control_type != locator.control_type:
        return False
    if (locator.name_contains
            and locator.name_contains.casefold()
            not in (fresh.name or "").casefold()):
        return False
    return not locator.name_regex or bool(re.search(
        locator.name_regex, fresh.name or "", re.IGNORECASE))


class UIATreeCache:
    """TTL + invalidation cache keyed by ``(hwnd, locator conditions)``.

    The cache stores element snapshots for the *lookup* path only. Clicking
    must go through :func:`revalidate`, which re-reads coordinates live.
    """

    def __init__(self, *, ttl_seconds: float = DEFAULT_TTL_SECONDS,
                 rect_tolerance_px: int = DEFAULT_RECT_TOLERANCE_PX,
                 rect_tolerance_ratio: float = DEFAULT_RECT_TOLERANCE_RATIO,
                 dpi_tolerance_ratio: float = DEFAULT_DPI_TOLERANCE_RATIO) -> None:
        self.ttl_seconds = ttl_seconds
        self.rect_tolerance_px = rect_tolerance_px
        self.rect_tolerance_ratio = rect_tolerance_ratio
        self.dpi_tolerance_ratio = dpi_tolerance_ratio
        self._entries: dict[Locator, CacheEntry] = {}
        self._version: dict[int, int] = {}
        self._lock = threading.Lock()

    def put(self, locator: Locator, snapshot: ElementSnapshot, *,
            tree_version: int = 0, fingerprint: str = "", foreground: int = 0,
            scale_product: float | None = None,
            now: float | None = None) -> None:
        """Store (or refresh) a snapshot. ``now`` defaults to a monotonic clock."""
        if now is not None:
            snapshot = ElementSnapshot(
                bbox=snapshot.bbox, control_type=snapshot.control_type,
                automation_id=snapshot.automation_id, captured_at=now,
                name=snapshot.name, class_name=snapshot.class_name,
            )
        entry = CacheEntry(
            snapshot=snapshot, tree_version=tree_version,
            fingerprint=fingerprint, foreground=foreground,
            scale_product=scale_product,
        )
        with self._lock:
            self._entries[locator] = entry

    def _fresh_entry(self, locator: Locator, now: float) -> CacheEntry | None:
        entry = self._entries.get(locator)
        if entry is None:
            return None
        if now - entry.snapshot.captured_at > self.ttl_seconds:
            return None
        if entry.tree_version != self._version.get(locator.hwnd, 0):
            return None
        return entry

    def get(self, locator: Locator, *,
            now: float | None = None) -> CacheEntry | None:
        """Return a fresh entry, or ``None`` on miss / TTL / version change."""
        now = time.monotonic() if now is None else now
        with self._lock:
            return self._fresh_entry(locator, now)

    def lookup(self, locator: Locator, *,
               now: float | None = None) -> LookupResult:
        """Lookup for scan / find: returns cached data plus receipt metadata."""
        now = time.monotonic() if now is None else now
        with self._lock:
            entry = self._fresh_entry(locator, now)
            version = self._version.get(locator.hwnd, 0)
            if entry is None:
                return LookupResult(None, False, 0, self.ttl_seconds, version)
            age_ms = max(0, int((now - entry.snapshot.captured_at) * 1000))
            return LookupResult(
                entry.snapshot, True, age_ms, self.ttl_seconds, version)

    def invalidate(self, hwnd: int | None = None) -> None:
        """Drop entries for ``hwnd`` (or all entries when ``hwnd`` is None)."""
        with self._lock:
            if hwnd is None:
                self._entries.clear()
                return
            self._version[hwnd] = self._version.get(hwnd, 0) + 1
            for key in [k for k in self._entries if k.hwnd == hwnd]:
                del self._entries[key]

    def bump_version(self, hwnd: int) -> None:
        """Explicitly mark a window's tree as changed (increments version)."""
        with self._lock:
            self._version[hwnd] = self._version.get(hwnd, 0) + 1


def revalidate(cache: UIATreeCache, locator: Locator, read_fresh: Reader, *,
               now: float | None = None, current_hwnd: int | None = None,
               foreground: int | None = None,
               scale_product: float | None = None) -> RevalidationResult:
    """Return fresh coordinates while treating the cache as advisory only.

    A cache miss, expiry, invalidation or rectangle drift never blocks a live
    read. The returned ``bbox`` and ``center`` always come from ``read_fresh``.
    The result fails closed when the hwnd/focus identity is known to differ,
    the live read fails, or the fresh element no longer satisfies the locator.
    TTL and rectangle metadata are reported in ``detail``; they are not click
    safety gates.
    """
    ttl = cache.ttl_seconds

    if current_hwnd is not None and current_hwnd != locator.hwnd:
        return RevalidationResult(
            False, None, None, STALE_HWND_CHANGED, False, ttl,
            f"hwnd {current_hwnd} != {locator.hwnd}",
        )

    if foreground is not None and foreground != locator.hwnd:
        return RevalidationResult(
            False, None, None, STALE_FOCUS_LOST, False, ttl,
            f"foreground {foreground} != {locator.hwnd}",
        )

    entry = cache.get(locator, now=now)
    cache_hit = entry is not None

    def miss(reason: str, detail: str) -> RevalidationResult:
        return RevalidationResult(
            False, None, None, reason, cache_hit, ttl, detail)

    try:
        fresh = read_fresh(locator)
    except Exception as exc:  # noqa: BLE001 - any read failure is a miss
        return miss(STALE_ELEMENT_STALE, f"rect-unreadable: {exc}")
    if fresh is None:
        return miss(STALE_ELEMENT_REMOVED, "element not found on re-read")
    if not _identity_matches(locator, fresh):
        return miss(
            STALE_ELEMENT_REPLACED,
            "fresh element does not satisfy the original locator",
        )

    details = ["cache-hit" if cache_hit else "cache-miss"]
    if entry is not None:
        if not _rect_within(
                fresh.bbox, entry.snapshot.bbox,
                cache.rect_tolerance_px, cache.rect_tolerance_ratio):
            details.append(
                f"rect-moved {entry.snapshot.bbox}->{fresh.bbox}; fresh used")
        cached_scale = entry.scale_product
        if scale_product is not None and cached_scale is not None:
            scale_changed = (cached_scale == 0
                             or abs(scale_product - cached_scale)
                             / abs(cached_scale)
                             > cache.dpi_tolerance_ratio)
            if scale_changed:
                details.append(
                    f"scale-changed {cached_scale}->{scale_product}; "
                    "fresh used")

    return RevalidationResult(
        True, fresh.center, fresh.bbox, STALE_NONE, cache_hit, ttl,
        "; ".join(details),
    )

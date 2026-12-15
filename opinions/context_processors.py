"""Template context processors for DocketDrift.

Anything every page needs in its template context lands here so we don't
have to thread it through every view. Registered in
``docketdrift_site.settings.TEMPLATES.OPTIONS.context_processors``.
"""
from __future__ import annotations

import logging
import time

from django.conf import settings
from django.core.cache import cache

logger = logging.getLogger(__name__)


# Sidebar tag-cloud taxonomy. Plain-language but *legally specific* phrases
# that actually appear in MN appellate opinions -- not generic words like
# "Murder" that don't help narrow a search. Click on a chip and the search
# box runs ``?q=<phrase>`` against ``raw_text``. The cloud sizes each chip
# by how often it actually occurs in the current state's corpus (see
# ``_get_sized_tags`` below), so big chips = high signal in real data and
# tags with zero hits drop out so the cloud is always honest.
EXPLORE_TAGS: tuple[str, ...] = (
    "unsigned orders",
    "civil contempt",
    "ineffective assistance",
    "search and seizure",
    "summary judgment",
    "post-conviction relief",
    "termination of parental rights",
    "harassment restraining order",
    "evidentiary hearing",
    "implied consent",
    "sentencing departure",
    "controlled substance",
    "Fourth Amendment",
    "Fifth Amendment",
    "due process",
    "Miranda",
    "spoliation",
    "habeas corpus",
    "abuse of discretion",
    "preponderance of the evidence",
)


# Disposition color taxonomy displayed as a legend in the sidebar so users
# always have the key for the colored pills visible. ``slug`` matches the
# ``disposition-<slug>`` CSS class and ``Opinion.disposition_bucket`` field
# (so clicking a legend chip filters the list to that bucket); ``label`` is
# the human-facing legend text.
DISPOSITION_BUCKETS: tuple[tuple[str, str], ...] = (
    ("affirmed", "Affirmed"),
    ("reversed", "Reversed"),
    ("vacated", "Vacated"),
    ("remanded", "Remanded"),
    ("mixed", "Mixed"),
    ("modified", "Modified"),
    ("dismissed", "Dismissed"),
    ("granted", "Granted"),
    ("denied", "Denied"),
)


# Font-size buckets for the tag cloud, ordered from rarest (xs) to most
# frequent (xl). The CSS rule for each is in docketdrift.css.
_SIZE_BUCKETS = ("xs", "sm", "md", "lg", "xl")
_CACHE_TTL_SECONDS = 60 * 60 * 2  # 2 hr. The counts behind the cloud are
# stored totals (ExploreTagCount), so a cache miss costs one ~20-row query;
# the TTL just keeps that off most requests.


def size_tag_counts(counts: dict[str, int]) -> list[tuple[str, int, str]]:
    """``(tag, count, size_bucket)``, largest first, zero-count tags dropped.

    Pure, so the bucketing can be tested without a database. Only tags in
    ``EXPLORE_TAGS`` appear, so a stale row for a retired tag never shows.
    """
    raw = [(t, counts[t]) for t in EXPLORE_TAGS if counts.get(t, 0) > 0]
    if not raw:
        return []
    lo = min(n for _, n in raw)
    hi = max(n for _, n in raw)
    span = max(hi - lo, 1)
    sized = []
    for tag, n in raw:
        # Map count into 0..1 then bucket into one of the 5 size slots.
        ratio = (n - lo) / span
        idx = min(int(ratio * len(_SIZE_BUCKETS)), len(_SIZE_BUCKETS) - 1)
        sized.append((tag, n, _SIZE_BUCKETS[idx]))
    # Largest first, so the cloud reads "most common at the top".
    sized.sort(key=lambda x: (-x[1], x[0].lower()))
    return sized


def _get_sized_tags(state, compute: bool = False) -> list[tuple[str, int, str]]:
    """Return ``(tag, count, size_bucket)`` for the current state's corpus.

    Reads the stored per-state totals in ``ExploreTagCount`` (maintained by
    ``count_explore_tags``): one ~20-row query, cached for 2 hours. That is
    cheap enough for the request path, so ``compute`` no longer gates
    anything; it is kept so existing callers still read the same.

    History worth keeping: this used to run 20 exact-phrase FULLTEXT COUNTs
    per state. On a 341K-row state each blew the 25s web cap, so a cold
    cache hung the whole subdomain (2026-08-18), and the fix made the
    request path read-only with an hourly warmer. By 2026-12-15 even the
    warmer's bounded counts were timing out and the cloud showed 0-3 of 20
    tags. Counting once from the text and storing the totals removes the
    expensive query entirely.

    The cloud stays hidden until the first full sweep has finished
    (``ExploreTagSweep.first_completed_at``): a half-swept corpus would size
    the chips by whichever years happened to be read first.
    """
    cache_key = f"explore_tags_sized:{state.code}"
    cached = cache.get(cache_key)
    if cached is not None:
        return cached

    from opinions.models import ExploreTagCount, ExploreTagSweep

    sweep = ExploreTagSweep.objects.filter(pk=1).first()
    if sweep is None or sweep.first_completed_at is None:
        # Not swept yet: no cloud, and a short cache so it appears soon
        # after the sweep completes (the sweep also clears this key).
        cache.set(cache_key, [], 15 * 60)
        return []

    counts = dict(
        ExploreTagCount.objects.filter(state=state).values_list("tag", "count")
    )
    sized = size_tag_counts(counts)
    cache.set(cache_key, sized, _CACHE_TTL_SECONDS)
    return sized


def site_extras(request):
    """Inject site-wide constants + per-state tag cloud sizing.

    Wrapped in try/except so a failure inside the tag computation NEVER
    propagates to the template render. If it crashes, the sidebar tag
    cloud silently hides; everything else (search, opinion list, etc.)
    keeps working.
    """
    state = getattr(request, "state", None)
    try:
        tags = _get_sized_tags(state) if state is not None else []
    except Exception:
        logger.warning("site_extras: explore-tags computation failed; rendering empty", exc_info=True)
        tags = []
    return {
        "EXPLORE_TAGS": tags,
        "DISPOSITION_BUCKETS": DISPOSITION_BUCKETS,
        "LIVE_STATES": _live_states(),
    }


def _live_states():
    """[(slug, name)] for every live state, for the footer's cross-state links.

    Why the footer links every state: Google allots crawl per HOST, and over
    three months it crawled mn. 87,525 times, az. 187 and nh. 654 -- because
    nothing on the pages it crawls constantly pointed anywhere else (the
    template linked only the apex). A link from every page is how crawl
    demand flows from the trusted host to the neglected ones.

    Cached an hour; a failure renders no links, never a broken page.
    """
    try:
        states = cache.get("live_states_footer")
        if states is None:
            from opinions.models import State
            states = list(State.objects.filter(is_live=True)
                          .order_by("name").values_list("slug", "name"))
            cache.set("live_states_footer", states, 3600)
        return states
    except Exception:
        logger.warning("site_extras: live-states lookup failed", exc_info=True)
        return []

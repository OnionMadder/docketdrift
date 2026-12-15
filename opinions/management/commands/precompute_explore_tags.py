"""Pre-warm the explore_tags template-context cache for every live state.

The explore-tags sidebar runs ~20 FULLTEXT MATCH-AGAINST COUNTs per
state to size the tag cloud. With the per-state cache cold (no entry
in the persistent FileBasedCache), the first request after expiry
pays the whole cost -- ~2-6 seconds depending on contention. Crawlers
hitting state landings concurrently can multiply this across workers.

This command rebuilds each live state's explore_tags cache entry AND
its state-landing-stats bundle (opinion/judge counts, date range,
distinct tags used) proactively, BEFORE the TTL expires. Schedule it
via NFSN's Scheduled Tasks UI (Manage Site -> Scheduled Tasks) at a
cadence shorter than the cache TTL -- recommended: hourly. Real-user
requests then always hit a warm cache for both.

Idempotent: if the cache is already warm, the build re-uses the same
queries and writes the same value. No DB writes.

Cost: 20 MATCH-COUNTs * N live states once per run. On the current
3-state corpus that's ~60 cheap-when-warm-but-each-2s-when-cold
queries. The command lifts its per-statement timeout (it's background
warming, not a web request) so a contended run -- e.g. one overlapping
the overnight embed window -- completes instead of tripping 1969 and
crashing. ~10-30 seconds wall-clock per run.

Usage::

    python manage.py precompute_explore_tags          # all live states
    python manage.py precompute_explore_tags --state MN  # one state
"""
from __future__ import annotations

import time

from django.core.cache import cache
from django.core.management.base import BaseCommand

from opinions.context_processors import _get_sized_tags
from opinions.models import State


class Command(BaseCommand):
    help = "Pre-warm the explore_tags cache for every live state."

    def add_arguments(self, parser):
        parser.add_argument(
            "--state", default=None,
            help="USPS 2-letter state code (e.g. MN). Restrict pre-warming "
                 "to one state. Default: every state with is_live=True.",
        )

    def handle(self, *args, state, **options):
        if state:
            states = list(State.objects.filter(code=state.upper()))
            if not states:
                self.stderr.write(f"State {state.upper()!r} not found.")
                return
        else:
            states = list(State.objects.filter(is_live=True).order_by("code"))

        if not states:
            self.stdout.write("No live states to warm.")
            return

        # Local import: pulls in opinions.views only when the command
        # actually runs, avoiding any import-time cycle at startup.
        from opinions.views import (_apex_corpus_stack, _state_court_ids,
                                    _state_landing_stats,
                                    _state_year_histogram)

        # Lift this connection's per-statement timeout. settings' 25s
        # init_command cap protects gunicorn workers, but the FULLTEXT
        # MATCH-COUNTs and stats-bundle aggregates below are background
        # warming work that can legitimately run longer under DB contention
        # (e.g. an hourly run overlapping the overnight embed window).
        # Without this, a contended query trips 1969 (max_statement_time
        # exceeded) and the whole warmer crashes -- leaving the cache cold,
        # the opposite of the goal. Skipped on non-MariaDB (local SQLite).
        from django.db import connection
        if connection.vendor == "mysql":
            with connection.cursor() as cursor:
                cursor.execute("SET SESSION max_statement_time = 0")

        # PHASE 1: the caches a landing/apex REQUEST reads. Refreshed in
        # place (refresh=True computes, then overwrites) -- NEVER delete
        # first. Until 2026-12-15 this loop deleted every key up front and
        # then spent ~2 min per state on tag counts before rebuilding the
        # stats bundle, so each hourly run left the landings cold for most
        # of its ~9 minutes and readers paid a 3-10s rebuild. Done first
        # and fast (~10s per state) so a run culled later still leaves
        # these warm.
        for s in states:
            t0 = time.time()
            court_ids = _state_court_ids(s)
            _state_landing_stats(s, court_ids, refresh=True)
            # Landing hero band: compute=True here is the ONLY place the
            # ~1s GROUP BY runs; the request path is read-only.
            _state_year_histogram(s, court_ids, compute=True, refresh=True)
            self.stdout.write(
                f"  {s.code}: landing stats + histogram refreshed in "
                f"{time.time() - t0:.1f}s"
            )

        # Apex hero band, from the histograms just refreshed, stored as
        # one entry so it can never render a partially-populated corpus.
        # Skipped when scoped to a single state, since the stack needs
        # every live state to be honest.
        if not state:
            t0 = time.time()
            stack = _apex_corpus_stack(compute=True, refresh=True)
            if stack:
                self.stdout.write(
                    f"  apex band: {len(stack['bands'])} states, "
                    f"{stack['grand_total']:,} opinions ({time.time() - t0:.1f}s)"
                )
            else:
                self.stdout.write(self.style.WARNING(
                    "  apex band: SKIPPED (a live state has no histogram)"
                ))

        # PHASE 2: the explore-tags cloud -- the slow part (a 120s budget
        # per state). Its cache is read-only on the request path, so this
        # phase can never slow a page; at worst the cloud is thin.
        for s in states:
            cache.delete(f"explore_tags_sized:{s.code}")
            t0 = time.time()
            # compute=True is what makes this the ONLY place the expensive
            # FULLTEXT sizing runs. The context processor is cache-read-only
            # (see _get_sized_tags' docstring) precisely so a cold cache can
            # never turn a page request into 20 corpus-scale COUNTs.
            sized = _get_sized_tags(s, compute=True)
            self.stdout.write(
                f"  {s.code}: {len(sized)} tags warmed in {time.time() - t0:.1f}s"
            )

        self.stdout.write(self.style.SUCCESS("Done."))

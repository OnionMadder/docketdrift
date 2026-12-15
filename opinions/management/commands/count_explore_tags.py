"""Count, per state, how many opinions contain each explore-tags phrase.

Feeds ``ExploreTagCount``, which sizes the sidebar tag cloud. Replaces the
per-tag FULLTEXT phrase COUNTs that timed out (see that model's docstring).

Reads opinions in primary-key order from the stored cursor
(``ExploreTagSweep.through_pk``), adds each window's hits to the totals and
advances the cursor in ONE transaction, so a run killed at any point
neither double-counts nor skips. The first run sweeps the whole corpus
(~25 min of reading at ~320 opinions/s, in as many bounded runs as it
takes); after that each run reads only the opinions added since.

Matching: case-insensitive, word-bounded, with spaces and hyphens
interchangeable between words -- the same tokenization FULLTEXT used, so
"post-conviction relief" matches "post conviction relief". Searches the
title and the opinion text. A plain substring check gates each regex,
which is what keeps this CPU-cheap.

Usage::

    python manage.py count_explore_tags                    # 120s budget
    python manage.py count_explore_tags --max-runtime 0    # run to the end
    python manage.py count_explore_tags --rebuild          # zero + restart
"""
from __future__ import annotations

import re
import time

from django.core.cache import cache
from django.core.management.base import BaseCommand
from django.db import connection, transaction
from django.db.models import F
from django.utils import timezone

from opinions.context_processors import EXPLORE_TAGS
from opinions.models import Court, ExploreTagCount, ExploreTagSweep

BATCH = 500
DB_MAX_RETRIES = 3
DB_RETRY_SLEEP = 10


def compile_tag(tag: str):
    """(substring gate, regex) for one phrase, both on lowercased text."""
    words = [w.lower() for w in re.split(r"[\s\-]+", tag.strip()) if w]
    pattern = r"\b" + r"[\s\-]+".join(re.escape(w) for w in words) + r"\b"
    return words[-1], re.compile(pattern)


def tags_in(text: str, compiled) -> list[str]:
    """Which phrases occur in ``text`` (already lowercased)."""
    return [tag for tag, gate, rx in compiled if gate in text and rx.search(text)]


class Command(BaseCommand):
    help = "Count explore-tags phrases per state into ExploreTagCount (resumable)."

    def add_arguments(self, parser):
        parser.add_argument(
            "--max-runtime", type=int, default=120,
            help="Stop after this many seconds (0 = run to the end). Each "
                 "window commits with its cursor, so stopping is always safe.",
        )
        parser.add_argument(
            "--rebuild", action="store_true",
            help="Zero every count and restart the sweep from the first "
                 "opinion (after changing EXPLORE_TAGS).",
        )

    def handle(self, *args, max_runtime, rebuild, **options):
        if connection.vendor == "mysql":
            with connection.cursor() as cur:
                cur.execute("SET SESSION max_statement_time = 0")

        sweep, _ = ExploreTagSweep.objects.get_or_create(pk=1)
        if rebuild:
            with transaction.atomic():
                ExploreTagCount.objects.all().delete()
                ExploreTagSweep.objects.filter(pk=1).update(
                    through_pk=0, first_completed_at=None)
            self._clear_cloud_cache()
            self.stdout.write("Rebuild: counts zeroed, sweep restarts at pk 0.")

        compiled = [(t,) + compile_tag(t) for t in EXPLORE_TAGS]
        court_state = dict(Court.objects.values_list("id", "state_id"))

        started = time.monotonic()
        scanned = 0
        caught_up = False
        while True:
            if max_runtime and time.monotonic() - started > max_runtime:
                break
            n = self._one_window(compiled, court_state)
            if n is None:
                caught_up = True
                break
            scanned += n

        sweep.refresh_from_db()
        if caught_up and sweep.first_completed_at is None:
            ExploreTagSweep.objects.filter(pk=1).update(
                first_completed_at=timezone.now())
            # The cloud is hidden until the first full sweep; drop any cached
            # empty cloud so it appears now rather than in up to 2 hours.
            self._clear_cloud_cache()
            self.stdout.write("First full sweep complete; tag cloud enabled.")
        self.stdout.write(
            "scanned %d opinions in %.0fs; through pk %d; %s"
            % (scanned, time.monotonic() - started, sweep.through_pk,
               "caught up" if caught_up else "more to do")
        )

    def _one_window(self, compiled, court_state):
        """Count one window and advance the cursor atomically.

        Returns the number of opinions read, or None when there is nothing
        past the cursor.
        """
        for attempt in range(1, DB_MAX_RETRIES + 1):
            try:
                with transaction.atomic():
                    sweep = ExploreTagSweep.objects.select_for_update().get(pk=1)
                    start = sweep.through_pk
                    with connection.cursor() as cur:
                        cur.execute(
                            "SELECT id, court_id, title, raw_text FROM opinions_opinion "
                            "WHERE id > %s ORDER BY id LIMIT %s",
                            [start, BATCH],
                        )
                        rows = cur.fetchall()
                    if not rows:
                        return None
                    hits: dict[tuple[str, str], int] = {}
                    for _pk, court_id, title, text in rows:
                        state = court_state.get(court_id)
                        if not state:
                            continue
                        blob = ((title or "") + "\n" + (text or "")).lower()
                        for tag in tags_in(blob, compiled):
                            hits[(state, tag)] = hits.get((state, tag), 0) + 1
                    for (state, tag), n in hits.items():
                        updated = ExploreTagCount.objects.filter(
                            state_id=state, tag=tag).update(count=F("count") + n)
                        if not updated:
                            ExploreTagCount.objects.create(
                                state_id=state, tag=tag, count=n)
                    sweep.through_pk = rows[-1][0]
                    sweep.save(update_fields=["through_pk", "updated_at"])
                    return len(rows)
            except BaseException as exc:
                if attempt >= DB_MAX_RETRIES or isinstance(exc, SystemExit):
                    raise
                self.stderr.write("  window failed (%s); reconnect %d/%d"
                                  % (type(exc).__name__, attempt, DB_MAX_RETRIES))
                try:
                    connection.close()
                except BaseException:
                    pass
                time.sleep(DB_RETRY_SLEEP)
        return None

    @staticmethod
    def _clear_cloud_cache():
        from opinions.models import State
        for code in State.objects.values_list("code", flat=True):
            cache.delete(f"explore_tags_sized:{code}")

"""Public-facing views for DocketDrift.

``opinions.middleware.StateRouterMiddleware`` attaches ``request.state`` based
on the incoming subdomain; the views below switch between:

- the apex view (state picker) when the subdomain doesn't resolve to a State,
- the per-state landing (recent opinions + search) when it does,
- a single-opinion detail page rendered under the state context,
- an about page describing methodology + data sources.

All rendering goes through the ``opinions/*.html`` templates in
``opinions/templates/opinions/``; the look is the maddervramsey-derived
dark/neon design system loaded via the base template.
"""
import logging
import re
from collections import Counter
from datetime import date, timedelta

from django.conf import settings
from django.core.cache import cache
from django.core.paginator import Paginator
from django.db import connection, models
from django.db.models import Q
from django.http import Http404, HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import cache_control, cache_page
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.vary import vary_on_headers

from opinions.case_numbers import canonical_case_number
from opinions.models import (Court, Judge, Opinion, OpinionCitation,
                             RuleCitation, State, StatuteCitation, Tag)
# MODULE SCOPE, deliberately. A function-local import makes the name
# local to the WHOLE function, and any sibling branch that uses it
# without running that branch raises UnboundLocalError at runtime --
# not at import, not at manage.py check. That trap 500'd every
# citation search for four minutes on 2026-09-17.
from opinions.parsing.rules import rule_set_label
from opinions.parsing.rules import SLUG_PREFIXES as RULE_SLUG_PREFIXES

logger = logging.getLogger(__name__)


# Cache-Control max-age budgets, in seconds. Set on views below via the
# ``@cache_control`` decorator. Cloudflare (when sitting in front of the
# origin) reads these and serves cached responses from the edge,
# absorbing repeat-traffic without touching NFSN. Budgets are deliberately
# conservative -- a new opinion ingest only changes detail pages it
# creates (fresh URLs cache-miss naturally), and the existing pages stay
# valid until evicted.
CACHE_SEC_DETAIL = 3600          # opinion + judge detail (1 hour)
CACHE_SEC_DOSSIER_LIST = 3600    # current-judges (1 hour)
CACHE_SEC_HOME = 900             # state home (15 min -- new opinions land via cron)
CACHE_SEC_STATIC = 86400         # about / privacy / support (24 hours)
CACHE_SEC_ROBOTS = 86400         # /robots.txt (24 hours)
CACHE_SEC_STATE_STATS = 86400    # state-landing stats bundle + year
# histograms + apex band (24 hr). The hourly precompute_explore_tags run
# REFRESHES these in place (refresh=True: compute, then overwrite), so this
# TTL is only the fallback for a warmer that has stopped running. It used
# to be 2 hr, and the warmer used to DELETE the keys before rebuilding --
# so every hourly run left each landing cold for the ~2 min it spent on
# tag counts, and readers paid a 3-10s rebuild (2026-12-15: 11% of landing
# loads over 3s, clustered at :30-:32). Counts change only on ingest, so a
# day of staleness at worst is fine.


# MariaDB's default ft_min_word_len is 4. Shorter queries can't match via
# FULLTEXT so we fall back to LIKE for them.
FULLTEXT_MIN_QUERY_LEN = 4

# Hard cap on FULLTEXT candidate rows. InnoDB FULLTEXT scores EVERY matching
# document, so an ultra-common term ("negligence" -> 15K matches) makes an
# unbounded COUNT(*) + ORDER BY release_date run 20-25s, blow the 25s
# max_statement_time, get KILLed, and POISON the pooled connection (errno
# 1969/188) -> site-wide 500 cascade (see CLAUDE.md "cosine scan POISONS the
# connection pool"). A plain LIMIT lets InnoDB stop pulling from the fulltext
# index early (~2s at 500 vs 24s unbounded). We fetch up to CAP+1 candidate
# ids straight from the index, then count/date-filter/sort/paginate over that
# bounded id set. NOTE: only court_id may sit beside MATCH in the candidate
# query -- a release_date range there makes the optimizer drop the fulltext
# index and defeats the early-stop, so the date window is applied AFTER, on
# the bounded PK set.
FULLTEXT_CANDIDATE_CAP = 200

# InnoDB FULLTEXT min token size (verified on prod: innodb_ft_min_token_size=3).
# Distinct from FULLTEXT_MIN_QUERY_LEN above, which gates the whole query; this
# gates individual tokens inside a multi-word query.
FULLTEXT_MIN_TOKEN_LEN = 3

# InnoDB's built-in FULLTEXT stopword list (no custom stopword table is set, so
# this compiled-in set is what's filtered). These MUST NOT get a required `+`:
# InnoDB strips a stopword/too-short token from the query, and a `+` left with
# nothing to bind to drops the whole BOOLEAN-MODE match to ~0 rows (verified:
# `+hro +of` -> 0, `+hro +zz` -> 0, vs `+hro` -> 82). So we drop them before
# building the AND expression rather than requiring them.
_INNODB_FT_STOPWORDS = frozenset({
    "a", "about", "an", "are", "as", "at", "be", "by", "com", "de", "en",
    "for", "from", "how", "i", "in", "is", "it", "la", "of", "on", "or",
    "that", "the", "this", "to", "was", "what", "when", "where", "who",
    "will", "with", "und", "www",
})

# Strip BOOLEAN-MODE operator characters so user punctuation can't be parsed as
# an operator (or trigger a syntax error) inside a token.
_FT_OPERATOR_CHARS = re.compile(r'[+\-><()~*@"]')


def _boolean_and_expr(search_q):
    """Build a safe BOOLEAN-MODE expression that REQUIRES every usable term.

    Multi-word queries become an AND of `+term` tokens (e.g. "default hro" ->
    "+default +hro"), NOT a phrase match -- the previous code wrapped the whole
    query in quotes, so "default hro" only matched the verbatim adjacent phrase
    and every multi-word search returned 0. We strip boolean operator chars,
    then drop stopwords and sub-min-length tokens (a required `+` on those zeroes
    the match -- see _INNODB_FT_STOPWORDS). Returns "" if nothing usable remains.
    """
    terms = []
    for raw in search_q.split():
        for piece in _FT_OPERATOR_CHARS.sub(" ", raw).split():
            if len(piece) >= FULLTEXT_MIN_TOKEN_LEN and piece.lower() not in _INNODB_FT_STOPWORDS:
                terms.append("+" + piece)
    return " ".join(terms)


def _unindexable_cite_terms(search_q):
    """Terms the FULLTEXT index physically cannot match, e.g. "109.02".

    InnoDB's tokenizer splits at the period and then DISCARDS any
    fragment shorter than ``innodb_ft_min_token_size`` (3 on this
    server), so a citation with a one- or two-digit fractional part
    indexes as its chapter alone:

        109.02  -> "109" + "02"(dropped)  -> matches every "109"
        563.01  -> "563" + "01"(dropped)
        609.185 -> "609" + "185"          -> both kept, matches fine

    That variable is server config: changing it needs a restart AND a
    rebuild of the FULLTEXT index on the 2.75GB opinions table. We have
    neither SUPER nor a survivable rebuild on NFSN's shared DB (same
    wall as the VECTOR INDEX), so this is permanent and the honest move
    is to SAY so rather than present false matches as a broad result.

    Returns the offending terms so the page can name them. Terms whose
    fragments are all >= 3 chars are NOT reported -- those really do
    match, and warning about them would be its own falsehood.
    """
    flagged = []
    for raw in (search_q or "").split():
        token = raw.strip(",;:()[]“”\"'")
        if "." not in token:
            continue
        parts = [p for p in token.split(".") if p]
        if len(parts) < 2 or not any(ch.isdigit() for ch in token):
            continue
        if not all(p.isalnum() for p in parts):
            continue
        if any(len(p) < FULLTEXT_MIN_TOKEN_LEN for p in parts):
            flagged.append(token)
    return flagged


def _cite_scope(model, slug):
    """Q for one citation page's rows: a section/rule rolls its
    subdivisions up, a subdivision page is exact. The trailing "." is
    load-bearing -- without it 563.01 would swallow 563.011."""
    if ".subd." in slug:
        return Q(reference_slug=slug)
    return Q(reference_slug=slug) | Q(reference_slug__startswith=slug + ".")


def _cite_destinations(state, query, with_counts=False):
    """Every page a bare citation NUMBER could mean, verified in the corpus.

    ``52.01`` is Minn. R. Civ. P. 52.01 in 1,358 opinions and Minn. Stat.
    52.01 in 2. Picking the bigger number would usually be right and
    would hand the other reader the wrong body of law -- which is the
    bug report that started the rule layer, restated. So this returns
    ALL verified destinations and the caller redirects only when there
    is exactly one; otherwise the reader chooses. 83 of 1,782 MN rule
    numbers collide with a statute section, so the choice is rare.

    Each item: ``{"kind": "statute"|"rule", "slug", "display",
    "url_name"}``, plus ``"opinions"`` (distinct substantive citing
    opinions) when ``with_counts``. Only candidates that actually exist
    are returned, so a number-shaped query that is not a real cite
    falls through to ordinary search instead of a 404.
    """
    from opinions.parsing.rules import (SLUG_PREFIXES as RULE_PREFIXES,
                                        bare_rule_number, bare_rule_slugs)
    from opinions.parsing.statutes import bare_cite_slugs

    if state is None or not query:
        return []
    found = []

    # Statutes: most specific verified candidate wins (a subdivision
    # nobody cited falls back to its section page).
    for cand in bare_cite_slugs(state.code, query):
        if StatuteCitation.objects.filter(_cite_scope(StatuteCitation, cand)).exists():
            found.append({"kind": "statute", "slug": cand,
                          "url_name": "opinions:statute_detail"})
            break

    # Rules: the number alone does not name a rule SET, so ask the
    # corpus which sets actually cite it -- substantively. A set seen
    # only in the nonprecedential notice is not somewhere to send anyone.
    parsed = bare_rule_number(state.code, query)
    prefix = RULE_PREFIXES.get(state.code.upper())
    if parsed and prefix:
        number, body = parsed
        rule_sets = sorted(set(
            RuleCitation.objects
            .filter(rule_number=number, reference_slug__startswith=prefix,
                    is_boilerplate=False)
            .order_by().values_list("rule_set", flat=True).distinct()
        ))
        for rule_set in rule_sets:
            for cand in bare_rule_slugs(state.code, rule_set, body):
                if RuleCitation.objects.filter(
                        _cite_scope(RuleCitation, cand),
                        is_boilerplate=False).exists():
                    found.append({"kind": "rule", "slug": cand,
                                  "is_admin": rule_set == "admin",
                                  "url_name": "opinions:rule_detail"})
                    break

    for dest in found:
        model = StatuteCitation if dest["kind"] == "statute" else RuleCitation
        scope = _cite_scope(model, dest["slug"])
        # Cleanest stored display form first: "" sorts before "(c)".
        order = (("subdivision",) if model is StatuteCitation
                 else ("subsection", "subdivision"))
        display = (model.objects.filter(reference_slug=dest["slug"])
                   .order_by(*order)
                   .values_list("reference_display", flat=True).first())
        if display is None:
            # Cited only through its subdivisions: take a stored child's
            # display and cut it at the subdivision, which yields the
            # court's own text for the section rather than a rebuilt one.
            child = (model.objects.filter(scope).order_by()
                     .values_list("reference_display", flat=True).first())
            display = (child or "").split(", sub")[0]
        dest["display"] = display
    if with_counts:
        _add_cite_counts(found)
    return found


def _add_cite_counts(dests):
    """Attach distinct substantive citing-opinion counts, most-cited first.

    Kept separate from ``_cite_destinations`` so the search box pays for
    counts only when it has to show a choice (measured ~1.5s for the
    1,178-opinion side of 52.01), never on a single-destination redirect.
    """
    for dest in dests:
        model = StatuteCitation if dest["kind"] == "statute" else RuleCitation
        dest["opinions"] = (
            model.objects.filter(_cite_scope(model, dest["slug"]),
                                 is_boilerplate=False)
            .order_by().values_list("opinion_id", flat=True)
            .distinct().count()
        )
    dests.sort(key=lambda d: -d["opinions"])


# Page size when the user has filtered or searched (power-user mode).
# 60K MN opinions / 50 per page = ~1,200 pages -- comfortable to navigate
# once filtered down to a topic.
HOME_PAGE_SIZE = 50

# Page size on the default landing (no filter/search) -- casual visitor.
# Recent activity surface; search box is the way to go deeper.
HOME_LANDING_SIZE = 10

# Default date window for searches. ?years=all overrides to the full
# corpus (back to 1930); ?years=N overrides to a specific window. 10
# years is what 95% of casual users actually want -- the deep archive
# is one click away.
DEFAULT_SEARCH_YEARS = 10


# Per-state explanation of why coverage might lag real-time. Shown on
# the state-landing page when the most recent opinion is > the
# STALE_DAYS_THRESHOLD. Keeps disclosure honest + specific.
COVERAGE_LAG_NOTES = {
    "NH": (
        "We depend on CourtListener's ingestion of New Hampshire Supreme Court "
        "opinions, which typically lags real-time by several weeks to several "
        "months. Direct ingestion from <code>courts.nh.gov</code> is blocked by "
        "the court site's CDN, so we don't have a faster channel yet. "
        "Updated coverage lands automatically as CourtListener catches up."
    ),
    "AZ": (
        "Coverage depends on CourtListener's ingestion of Arizona appellate "
        "opinions, which can lag real-time by several weeks. Direct ingestion "
        "from the Arizona court system would require additional integration; "
        "until then, updated coverage lands automatically as CourtListener catches up."
    ),
    "MN": (
        "Our weekly scheduled job is the primary source for new Minnesota "
        "appellate opinions. If you're seeing a gap longer than the normal "
        "Monday/Wednesday release schedule, the ingest job may have failed; "
        "please email <a href=\"mailto:hello@docketdrift.com\">hello@docketdrift.com</a>."
    ),
}
DEFAULT_COVERAGE_LAG_NOTE = (
    "We depend on CourtListener's ingestion cadence for this state's opinions, "
    "which can lag real-time by weeks to months. Updated coverage lands "
    "automatically as CourtListener catches up."
)
STALE_DAYS_THRESHOLD = 30


def _state_court_ids(state):
    """Court PKs for a state, resolved in Python.

    Lets queries filter on the indexed ``court_id`` instead of JOINing
    opinions -> courts -> states (the court table is a handful of rows per
    state). Centralizes the idiom that was copy-pasted across home,
    opinion_list, and the sitemaps.
    """
    return list(state.courts.values_list("id", flat=True))


def _state_landing_stats(state, court_ids, refresh=False):
    """Cached bundle of the slow per-state scalar aggregates.

    Opinion count, judge counts, release-date range, and distinct tags
    used -- each a full-index scan that competes with the embed pipeline
    on the same MariaDB instance. Built in ONE shot and cached as a single
    entry so neither a real request nor the precompute warmer recomputes
    them per call. ``precompute_explore_tags`` calls this with
    ``refresh=True``, which recomputes and OVERWRITES the entry -- never
    delete-then-rebuild, which leaves the key empty for readers meanwhile.
    """
    key = f"state_landing_stats:{state.code}"
    bundle = None if refresh else cache.get(key)
    if bundle is None:
        state_opinions = Opinion.objects.filter(court_id__in=court_ids)
        judges_qs = Judge.objects.filter(state=state)
        bundle = {
            "total_opinions": state_opinions.values("pk").count(),
            "total_judges": judges_qs.count(),
            "currently_seated": judges_qs.filter(is_currently_seated=True).count(),
            # Release-date range via the indexed ORDER BY ... LIMIT 1, NOT
            # aggregate(Min/Max): MariaDB won't use the release_date index for
            # MIN/MAX under the court_id__in filter -- it scans the whole
            # corpus (25s+ -> 1969 when the cache is cold under load, which
            #500s the apex + every landing). ORDER BY release_date LIMIT 1
            # walks the index and returns in ~20ms. Keys stay first/last.
            "date_range": {
                "first": state_opinions.order_by("release_date")
                .values_list("release_date", flat=True).first(),
                "last": state_opinions.order_by("-release_date")
                .values_list("release_date", flat=True).first(),
            },
            "total_tags_used": (
                Tag.objects.filter(opinions__court_id__in=court_ids)
                .distinct().count()
            ),
        }
        cache.set(key, bundle, CACHE_SEC_STATE_STATS)
    return bundle


_COUNT_WORDS = {2: "two", 3: "three", 4: "four", 5: "five", 6: "six",
                7: "seven", 8: "eight", 9: "nine", 10: "ten"}
_DIVISION_NOUNS = {"division", "circuit", "district", "department"}


def _state_courts_phrase(court_ids):
    """Human phrase naming the courts we actually hold for a state.

    The landing lede hardcoded "Supreme Court and Court of Appeals" for
    every state, which is simply FALSE on New Hampshire -- it has no
    intermediate appellate court, and NH is our most-crawled subdomain.
    Derived from the Court rows instead, so it can't drift:

      NH -> "the Supreme Court of New Hampshire"
      MN -> "the Minnesota Supreme Court and the Minnesota Court of Appeals"
      AZ -> "... and the Arizona Court of Appeals (both divisions)"
      LA -> "... and the Louisiana Court of Appeal (all five circuits)"

    Multi-panel systems are ONE court with divisions, not N courts, so
    they render as a parenthetical rather than a plural -- which is also
    what makes this generalize to CA's six districts and TX's fourteen.
    """
    courts = list(Court.objects.filter(id__in=court_ids))
    supreme = [c for c in courts if c.level == "SUPREME"]
    appeals = [c for c in courts if c.level == "APPEALS"]

    parts = [f"the {c.name}" for c in sorted(supreme, key=lambda c: c.name)]
    if len(appeals) == 1:
        parts.append(f"the {appeals[0].name}")
    elif len(appeals) > 1:
        first = sorted(appeals, key=lambda c: c.division or "")[0]
        base, _, tail = first.name.partition(",")
        # Pull the division noun out of "Division One" / "First Circuit"
        # so the parenthetical uses the court system's own word.
        noun = "division"
        for token in tail.replace(".", " ").split():
            if token.lower() in _DIVISION_NOUNS:
                noun = token.lower()
                break
        n = len(appeals)
        qualifier = (
            f"both {noun}s" if n == 2
            else f"all {_COUNT_WORDS.get(n, n)} {noun}s"
        )
        parts.append(f"the {base.strip()} ({qualifier})")

    if not parts:
        return ""
    if len(parts) == 1:
        return parts[0]
    return " and ".join([", ".join(parts[:-1]), parts[-1]])


def _state_year_histogram(state, court_ids, compute=True, refresh=False):
    """Cached opinions-per-year rows for the landing hero band.

    A GROUP BY over the corpus: index-only (the (court_id, case_number,
    release_date) unique index covers it) but still ~1s on Louisiana's
    341K rows -- too slow to sit on an uncached request path, which is
    exactly the mistake the explore-tags context processor made. So this
    mirrors that fix: ``compute=False`` is READ-ONLY, and a cold cache
    costs a missing graphic, never a slow page. Only
    ``precompute_explore_tags`` (which already warms the stats bundle)
    passes ``compute=True``.

    Missing years are filled with zero rather than skipped, so the
    silhouette shows a coverage hole as a hole. See ``build_corpus_band``.
    """
    key = f"state_year_hist:{state.code}"
    rows = None if (refresh and compute) else cache.get(key)
    if rows is not None or not compute:
        return rows

    if not court_ids:
        return None
    placeholders = ",".join(["%s"] * len(court_ids))
    with connection.cursor() as cursor:
        cursor.execute(
            "SET STATEMENT max_statement_time=20 FOR "
            "SELECT YEAR(release_date) AS y, COUNT(*) AS n "
            "FROM opinions_opinion "
            f"WHERE court_id IN ({placeholders}) "
            "GROUP BY y ORDER BY y",
            court_ids,
        )
        raw = {
            int(y): int(n) for y, n in cursor.fetchall() if y
        }
    if not raw:
        return None

    # End the series at the last COMPLETE year. The current year is only
    # partially filed, so plotting it beside full years draws a cliff at
    # the right edge that looks like collapsing coverage and is really
    # just "it's August" -- the classic partial-period charting lie. The
    # lede still says "<first>-present", and the stats tiles carry the
    # live totals, so nothing is hidden by ending the SHAPE a year early.
    # (This also drops the stray future-dated rows CL has served before,
    # which would otherwise stretch the axis to a year that hasn't
    # happened.)
    last_complete = timezone.localdate().year - 1
    raw = {y: n for y, n in raw.items() if y <= last_complete}
    if not raw:
        return None

    rows = [
        {"year": y, "n": raw.get(y, 0)}
        for y in range(min(raw), max(raw) + 1)
    ]
    cache.set(key, rows, CACHE_SEC_STATE_STATS)
    return rows


def _apex_corpus_stack(compute=False, refresh=False):
    """Cached, pre-BUILT stacked band for the apex hero.

    Cached as ONE entry holding the finished payload, not assembled per
    request from the four per-state histograms. That assembly needed all
    four keys alive at once, so any single eviction silently dropped the
    graphic -- it would flicker in and out as entries came and went.
    One key is atomic: either the whole band is there or it isn't, and
    it can never render a partial corpus (which would read as a real
    coverage dip).

    ``compute=False`` is READ-ONLY, so a cold cache costs the graphic and
    never a slow apex -- the explore-tags rule. Only
    ``precompute_explore_tags`` computes.
    """
    key = "apex_corpus_stack"
    payload = None if (refresh and compute) else cache.get(key)
    if payload is not None or not compute:
        return payload

    from opinions import charts

    live = list(State.objects.filter(is_live=True).order_by("name"))
    series = []
    for s in live:
        rows = _state_year_histogram(s, _state_court_ids(s), compute=True)
        if not rows:
            # Refuse to build a stack missing a live state.
            return None
        series.append({"code": s.code, "name": s.name, "rows": rows})

    payload = charts.build_stacked_corpus_band(series)
    if payload:
        cache.set(key, payload, CACHE_SEC_STATE_STATS)
    return payload


@csrf_exempt  # search is POSTed (keeps the query out of the URL); read-only, no state to forge
@cache_control(public=True, max_age=CACHE_SEC_HOME)
def home(request):
    """Apex state-picker OR per-state landing page.

    Three branches:

    - ``request.state is None`` (no subdomain match): render the apex
      state picker.
    - State subdomain root with NO search/filter params: render the
      state landing page (hero + stats + recent activity + browse cards).
      This is what visitors hitting ``mn.docketdrift.com`` see -- a
      brand-forward landing, not a raw opinion list.
    - State subdomain root WITH search/filter params: redirect to
      ``/opinions/?...`` so the landing URL stays the landing URL even
      as the search box submits from any page.
    """
    state = getattr(request, "state", None)

    if state is None:
        live = list(State.objects.filter(is_live=True).order_by("name"))
        for s in live:
            # Cached bundle (court_id-resolved) instead of an uncached
            # opinions -> courts -> states JOIN-COUNT per state on the
            # busiest page. Shared with the per-state landing and warmed
            # by precompute_explore_tags.
            s.opinion_count = _state_landing_stats(
                s, _state_court_ids(s)
            )["total_opinions"]

        # Whole-corpus hero band, stacked by state. Read-only single
        # cache entry (see _apex_corpus_stack): warm costs nothing, cold
        # costs the graphic, and it can never render a partial corpus.
        corpus_stack = _apex_corpus_stack()

        return render(request, "opinions/apex.html", {
            "states": live,
            "corpus_stack": corpus_stack,
            "active_nav": "opinions",
            "search_q": (request.GET.get("q") or "").strip(),
        })

    # Search/filter params bypass the landing -- redirect to the
    # opinion-list view with the same querystring.
    if any(p in request.GET for p in ("q", "disposition", "page", "years")):
        return redirect(f"{reverse('opinions:opinion_list')}?{request.GET.urlencode()}")

    # State landing.
    court_ids = _state_court_ids(state)
    state_opinions = Opinion.objects.filter(court_id__in=court_ids)

    # Slow scalar aggregates come from one cached bundle (also pre-warmed
    # by precompute_explore_tags) rather than being recomputed per request.
    stats = _state_landing_stats(state, court_ids)
    total_opinions = stats["total_opinions"]
    total_judges = stats["total_judges"]
    currently_seated = stats["currently_seated"]
    date_range = stats["date_range"]
    total_tags_used = stats["total_tags_used"]
    total_tags_available = Tag.objects.count()

    # Recent-opinions card. Anchor the window to the corpus's NEWEST
    # opinion, not to today: a fixed today-180d window rendered an EMPTY
    # card for any state whose latest opinion is >180d old (exactly the
    # case the staleness banner exists for) while the page still claimed N
    # opinions indexed. Anchoring to date_range["last"] keeps the window
    # bounded -- so MariaDB walks the indexed release_date DESC instead of
    # full-scan-then-sort -- AND guarantees it contains the newest rows.
    # Defer the 50-100KB TEXT columns; the card renders only docket /
    # court / disposition / title.
    last_filed = date_range.get("last") if date_range else None
    if last_filed:
        latest_window = last_filed - timedelta(days=180)
        latest_opinions = list(
            state_opinions.defer("raw_text", "html_content")
            .filter(release_date__gte=latest_window)
            .select_related("court")
            .order_by("-release_date")[:5]
        )
    else:
        latest_opinions = []

    # Coverage staleness: surface an honest disclosure when the most recent
    # opinion in our corpus is more than STALE_DAYS_THRESHOLD old. Reason
    # text differs per state because the cause differs (NH/AZ: CL lag
    # because we can't scrape the court site directly; MN: should rarely
    # fire because we ingest weekly via direct CL).
    coverage_note = None
    if last_filed:
        from django.utils.safestring import mark_safe
        days_stale = (date.today() - last_filed).days
        if days_stale > STALE_DAYS_THRESHOLD:
            reason_html = COVERAGE_LAG_NOTES.get(state.code, DEFAULT_COVERAGE_LAG_NOTE)
            coverage_note = {
                "days_stale": days_stale,
                "last_filed": last_filed,
                "reason_html": mark_safe(reason_html),
            }

    # Hero band. Cache-READ-ONLY on the request path (the GROUP BY is ~1s
    # on the biggest state); a cold cache simply drops the graphic.
    from opinions import charts
    hist = _state_year_histogram(state, court_ids, compute=False)
    corpus_band = charts.build_corpus_band(hist) if hist else None

    return render(request, "opinions/state_landing.html", {
        "state": state,
        "total_opinions": total_opinions,
        "total_judges": total_judges,
        "currently_seated": currently_seated,
        "latest_opinions": latest_opinions,
        "date_range": date_range,
        "total_tags_used": total_tags_used,
        "total_tags_available": total_tags_available,
        "coverage_note": coverage_note,
        "corpus_band": corpus_band,
        "courts_phrase": _state_courts_phrase(court_ids),
        "active_nav": "home",
    })


_SNIPPET_WINDOW = 240   # total characters per snippet
_SNIPPET_PAD = 80       # characters of context on each side of the match


def _attach_match_snippets(opinions, query):
    """Attach an HTML-highlighted ``snippet_html`` to each opinion.

    For each opinion in the list, find the first case-insensitive
    occurrence of ``query`` in raw_text via MariaDB's ``INSTR`` and
    return a SUBSTRING window around it -- all done DB-side so we don't
    pump 100KB of raw_text across the wire per result row just to
    extract a 240-char snippet.

    The returned snippet is HTML-escaped, then every (case-insensitive)
    occurrence of the query inside that window is wrapped in ``<mark>``
    tags. Marked safe so the template can render it inline. Opinions
    where the query isn't present in raw_text (e.g. semantic-search-
    only matches) get an empty string -- the template treats that as
    "no snippet to show".

    Skips silently on local SQLite dev (no MariaDB SUBSTRING/INSTR
    in the test setup). The template guards on ``op.snippet_html``
    truthiness, so an empty annotation just hides the snippet row.

    DEFENSIVE: the whole body runs inside a try/except. Snippets are a
    UX nice-to-have; a query timeout or transient DB error here should
    NOT 500 the entire search page. On failure we log + return,
    leaving each opinion's ``snippet_html`` unset (template hides the
    row).
    """
    if connection.vendor != "mysql" or not query or not opinions:
        return

    ids = [op.pk for op in opinions]
    placeholders = ",".join(["%s"] * len(ids))
    # We deliberately do NOT call LOWER(raw_text) here. The table's
    # collation (utf8mb4_unicode_ci) makes INSTR case-insensitive
    # already, and pre-LOWERing a 50-100KB raw_text per row was
    # costing 5-10s under embed contention. Native INSTR against the
    # collation is one operation per row instead of three.
    sql = f"""
        SELECT id,
               SUBSTRING(
                   raw_text,
                   GREATEST(1, INSTR(raw_text, %s) - %s),
                   %s
               ) AS snippet
        FROM opinions_opinion
        WHERE id IN ({placeholders})
          AND INSTR(raw_text, %s) > 0
    """
    params = [query, _SNIPPET_PAD, _SNIPPET_WINDOW, *ids, query]
    try:
        with connection.cursor() as cursor:
            cursor.execute(sql, params)
            snippets = {row[0]: row[1] or "" for row in cursor.fetchall()}
    except BaseException:
        # Catch BaseException, not Exception. NFSN's SSL socket raises
        # KeyboardInterrupt on EINTR (a BaseException), which would
        # otherwise escape this handler and 500 the whole search page --
        # the exact footgun documented in CLAUDE.md. Snippets are a UX
        # nice-to-have; a failure here (also: MAX_STATEMENT_TIME tripped,
        # transient connection drop) must never take down search results.
        import logging
        logging.getLogger(__name__).warning(
            "_attach_match_snippets failed; returning without snippets",
            exc_info=True,
        )
        return

    if not snippets:
        return

    import html as _html
    import re as _re
    from django.utils.safestring import mark_safe

    # Build a case-insensitive regex that matches the literal query
    # text. We re.escape so phrase queries with regex metacharacters
    # (parens, dots, brackets) match literally.
    query_re = _re.compile(_re.escape(query), _re.IGNORECASE)

    for op in opinions:
        raw_snippet = snippets.get(op.pk, "")
        if not raw_snippet:
            op.snippet_html = ""
            continue
        # Collapse internal whitespace + strip edges so the snippet
        # reads as a single tight line rather than column-broken
        # PDF-extracted raw_text.
        cleaned = _re.sub(r"\s+", " ", raw_snippet).strip()
        # Add ellipses to signal mid-text truncation when applicable
        # (always true unless the snippet starts at offset 1).
        ellipsis = "&hellip; "
        escaped = _html.escape(cleaned, quote=False)
        highlighted = query_re.sub(
            lambda m: f"<mark>{_html.escape(m.group(0), quote=False)}</mark>",
            escaped,
        )
        op.snippet_html = mark_safe(ellipsis + highlighted + " &hellip;")


def _fulltext_candidate_ids(search_q, court_ids):
    """Bounded FULLTEXT candidate fetch for a keyword search.

    Returns ``(ids, capped)`` where ``ids`` is up to ``FULLTEXT_CANDIDATE_CAP``
    matching opinion ids pulled straight from the fulltext index, and
    ``capped`` is True when there were MORE matches than the cap (the term is
    over-broad). Returns ``(None, False)`` if the query is killed / errors --
    the caller degrades to "no results" instead of 500ing.

    Why this shape (see FULLTEXT_CANDIDATE_CAP): the LIMIT is what keeps an
    ultra-common term from scoring the whole corpus and blowing the statement
    timeout. Only ``court_id`` may join MATCH here -- a ``release_date`` range
    defeats the fulltext index, so the date window is applied by the caller on
    the returned (bounded) id set. Self-bound to 12s and, on any failure,
    closes the connection so a KILLed query can't poison the pool for the next
    request (same defense as semantic._run_vector_query).
    """
    # Require every usable term (AND), not a verbatim phrase. If nothing usable
    # survives stopword/length filtering, there's no fulltext match to make --
    # report "no candidates" (the caller degrades to no results / LIKE).
    ft_expr = _boolean_and_expr(search_q)
    if not ft_expr:
        return [], False
    placeholders = ",".join(["%s"] * len(court_ids))
    sql = (
        "SET STATEMENT max_statement_time=12 FOR "
        "SELECT id FROM opinions_opinion "
        "WHERE court_id IN (" + placeholders + ") "
        "AND MATCH(raw_text, title) AGAINST (%s IN BOOLEAN MODE) "
        "LIMIT %s"
    )
    params = list(court_ids) + [ft_expr, FULLTEXT_CANDIDATE_CAP + 1]
    try:
        with connection.cursor() as c:
            c.execute(sql, params)
            ids = [row[0] for row in c.fetchall()]
    except BaseException:
        # The KILL on a timeout can leave the pooled connection interrupted
        # (errno 1969/188); discard it so the NEXT request gets a clean one.
        # BaseException (not Exception) because NFSN's SSL socket can raise
        # KeyboardInterrupt on EINTR. Degrade, never cascade.
        try:
            connection.close()
        except BaseException:
            pass
        return None, False
    return ids[:FULLTEXT_CANDIDATE_CAP], len(ids) > FULLTEXT_CANDIDATE_CAP


@csrf_exempt  # search is POSTed (keeps the query out of the URL); read-only, no state to forge
@cache_control(public=True, max_age=CACHE_SEC_HOME)
def opinion_list(request):
    """The full opinion browse/search view. State-scoped.

    What was previously the state landing -- the keyword + semantic
    search results, the dig-deeper prompt, the pagination. Moved here
    so the bare state URL can be a proper landing page and ``/opinions/``
    is the explicit "show me the actual list" URL the search box
    submits to.
    """
    state = getattr(request, "state", None)
    if state is None:
        return redirect("/")

    # Search term arrives via POST (in the request body) so it never lands in
    # a URL -> never in an access log, proxy log, CDN cache key, browser
    # history, or a shareable link. ("Data is sacred" -- see CLAUDE.md.) GET
    # is honored only as a fallback for legacy ?q= links already in the wild;
    # nothing on the site emits one anymore. disposition/years/page are not
    # query-sensitive, so they ride in GET (set via the JS-keepq form action).
    search_q = (request.POST.get("q") or request.GET.get("q") or "").strip()
    disp_filter = (request.GET.get("disposition") or "").strip().lower()

    years_param = (request.GET.get("years") or "").strip().lower()
    if years_param == "all":
        years_back: int | None = None
    elif years_param.isdigit() and 1 <= int(years_param) <= 100:
        years_back = int(years_param)
    else:
        years_back = DEFAULT_SEARCH_YEARS

    # Pre-resolve court IDs for this state -- avoids an INNER JOIN
    # on every queryset evaluation (especially the paginator's COUNT(*)).
    # Was running 30s+ live against the now-tripled corpus; goes to
    # ~100ms with the FK-index-only count via court_id__in.
    court_ids = _state_court_ids(state)

    qs = (
        Opinion.objects.filter(court_id__in=court_ids)
        .select_related("court")
        .order_by("-release_date")
    )

    # Date window applies ONLY to active searches/filters. The default
    # landing always reflects the whole corpus so the "60K opinions
    # indexed, going back to the 1930s" message stays honest. Computed
    # once and reused for both the keyword qs and the semantic-search
    # SQL filter so the two surfaces always match. We use timedelta
    # rather than .replace(year=...) to dodge the Feb-29-in-non-leap-
    # year edge case.
    date_cutoff = None
    if years_back is not None and (search_q or disp_filter):
        from datetime import date, timedelta
        date_cutoff = date.today() - timedelta(days=365 * years_back)
        qs = qs.filter(release_date__gte=date_cutoff)
    # search_degraded: the FULLTEXT query was killed (degrade, don't 500).
    # fulltext_capped: the term matched more than FULLTEXT_CANDIDATE_CAP rows,
    # so results are a bounded subset and the template should say "narrow it."
    search_degraded = False
    fulltext_capped = False
    # Terms InnoDB's tokenizer cannot represent (see
    # _unindexable_cite_terms). Computed ONCE, and initialized out here
    # rather than inside the `if search_q` branch: a name first bound
    # inside a branch is local to the WHOLE function and unbound on
    # every other path, which is exactly how the `reverse` redirects
    # 500'd earlier today. The no-search path reads these too.
    unindexable_cites = _unindexable_cite_terms(search_q)
    cites_only = (
        bool(unindexable_cites)
        and len(unindexable_cites) == len(search_q.split())
    )
    if search_q:
        # Reporter-cite shortcut. A pasted reporter cite ("2026 N.H. 7")
        # lands directly on that opinion -- same one-click routing as
        # statutes + dockets. Match the stored reporter_cite (whitespace-
        # normalized) within this state's courts.
        _cite_q = " ".join(search_q.split())
        _cited = (
            Opinion.objects.filter(court_id__in=court_ids, reporter_cite__iexact=_cite_q)
            .only("case_number").first()
        )
        if _cited:
            return redirect(reverse("opinions:detail", kwargs={"case_number": _cited.case_number}))
        # Statute-cite shortcut. If the query parses as a statute citation
        # under the current state's grammar, redirect straight to the
        # statute page. Saves the user a hop through the search results
        # for the most-common "I have a citation, where's the source"
        # path. Patterns recognized:
        #   MN:  "Minn. Stat. § 609.185"
        #   NH:  "RSA 159-B:1"
        #   AZ:  "A.R.S. § 13-1103"
        # The statute parser itself decides what counts -- same code that
        # populated the statute pages now also routes the search box.
        from opinions.parsing.statutes import extract_statutes as _parse_statutes
        cites = _parse_statutes(state.code, search_q) if state else []
        if cites:
            return redirect(reverse(
                "opinions:statute_detail",
                kwargs={"reference": cites[0].reference_slug},
            ))

        # BARE section-number shortcut: "563.01", "§ 563.01",
        # "563.01, subd. 3", "section 609.185".
        #
        # This is the query the text index physically CANNOT answer.
        # InnoDB tokenizes "563.01" into "563" + "01" and discards any
        # fragment shorter than innodb_ft_min_token_size (= 3 on this
        # server), so the cite degenerates to a bare "563". Measured on
        # prod 2026-09-16: "109.02" matched 501+ MN opinions and ZERO of
        # the first 25 contained the string; the true answer is 5.
        #
        # Phrase-quoting fixes precision (5/5, 25/25) but costs 33-58s
        # against the 12s self-bound in _fulltext_candidate_ids -- it
        # would be KILLed every time, turning wrong answers into no
        # answers plus a poisoned connection. The structured route is
        # the only correct fix, and it is also just what a legal search
        # engine should do with a citation.
        #
        # Each candidate is VERIFIED against the corpus before we
        # redirect, so a number-shaped query that isn't a real cite
        # falls through to ordinary search instead of hitting a 404.
        #
        # A bare number can also be a COURT RULE (109.02 is Minn. R. Civ.
        # App. P. 109.02, with zero statute cites), and 83 MN numbers are
        # both. One verified destination -> go there. Several -> the
        # reader picks; we never resolve a collision by volume.
        #
        # A FULL rule cite ("Minn. R. Civ. App. P. 109.02") is routed
        # first, exactly like a full statute cite above -- but only when
        # the rule is actually cited, since the rule page 404s otherwise.
        if state is not None:
            from opinions.parsing.rules import extract_rules as _parse_rules
            for _rule in _parse_rules(state.code, search_q)[:1]:
                for _cand in ([_rule.reference_slug]
                              + ([_rule.reference_slug.split(".subd.")[0]]
                                 if ".subd." in _rule.reference_slug else [])):
                    if RuleCitation.objects.filter(
                            _cite_scope(RuleCitation, _cand),
                            is_boilerplate=False).exists():
                        return redirect(reverse(
                            "opinions:rule_detail", kwargs={"reference": _cand}))

            _dests = _cite_destinations(state, search_q)
            if len(_dests) == 1:
                return redirect(reverse(
                    _dests[0]["url_name"],
                    kwargs={"reference": _dests[0]["slug"]}))
            if len(_dests) > 1:
                _add_cite_counts(_dests)
                for _d in _dests:
                    _d["url"] = reverse(_d["url_name"],
                                        kwargs={"reference": _d["slug"]})
                return render(request, "opinions/cite_choices.html", {
                    "search_q": search_q,
                    "destinations": _dests,
                })

        use_fulltext = (
            connection.vendor == "mysql"
            and len(search_q) >= FULLTEXT_MIN_QUERY_LEN
        )
        # Route the query down the FAST path that matches its shape.
        # Mixing case_number LIKE (leading-%, defeats the index, full
        # scan) with FULLTEXT MATCH AGAINST via OR forced the planner
        # into a full-table-scan plan on the 60K-row corpus -- a single
        # "Fourth Amendment" COUNT took 75 seconds and saturated
        # gunicorn's worker threads. Splitting by shape gives each
        # query the index it actually needs.
        #
        # Docket-like queries (case-number-style: starts with a letter
        # or digit, contains a hyphen, no spaces, short) get a pure
        # case_number scan. Everything else gets FULLTEXT-only.
        is_docket_like = (
            len(search_q) <= 24
            and " " not in search_q
            and ("-" in search_q or re.match(r"^[A-Za-z]\d", search_q))
        )
        if cites_only:
            # The query is NOTHING BUT citations the index cannot
            # represent, so every row FULLTEXT could return is a false
            # match -- measured: "109.02" returns 501+ candidates of
            # which 0 of the first 25 contain the string at all. Showing
            # 200 known-wrong opinions under a warning is still showing
            # 200 known-wrong opinions; a lawyer skimming the list has no
            # way to tell. The notice IS the result.
            #
            # Only when EVERY term is unindexable. A mixed query
            # ("negligence 109.02") still has a real term doing real
            # work, so those results are kept and merely annotated.
            qs = qs.none()
        elif is_docket_like:
            # case_number is indexed; .icontains uses %...% but the
            # column is small so the scan is still fast.
            qs = qs.filter(case_number__icontains=search_q)
        elif use_fulltext:
            # FULLTEXT, but BOUNDED. An unbounded MATCH + COUNT + ORDER BY
            # release_date runs 20-25s on a common term and poisons the
            # connection pool (see FULLTEXT_CANDIDATE_CAP). Instead pull a
            # capped set of candidate ids from the fulltext index, then
            # count/sort/paginate over that bounded id set.
            ft_ids, fulltext_capped = _fulltext_candidate_ids(search_q, court_ids)
            if ft_ids is None:
                # Query killed/errored -> degrade to no results, never cascade.
                search_degraded = True
                qs = qs.none()
            elif fulltext_capped:
                # Over-broad term. The candidate set is a bounded sample (in
                # fulltext-index order, NOT newest-first), so applying the
                # date window on top would just hide most of an already-
                # arbitrary sample (the misleading "15 of thousands" effect).
                # Show the sample date-sorted and tell the user to narrow --
                # and skip the semantic + snippet passes below (they'd stack
                # seconds onto an already-broad query). Rebuild from id set so
                # the earlier date_cutoff filter on qs doesn't apply here.
                qs = (
                    Opinion.objects.filter(id__in=ft_ids, court_id__in=court_ids)
                    .select_related("court")
                    .order_by("-release_date")
                )
            else:
                # Complete match set (<= cap): keep the date window already on
                # qs for an exact, correct, newest-first result.
                qs = qs.filter(id__in=ft_ids)
        else:
            qs = qs.filter(
                Q(case_number__icontains=search_q)
                | Q(title__icontains=search_q)
                | Q(raw_text__icontains=search_q)
            )
    if disp_filter:
        qs = qs.filter(disposition_bucket=disp_filter)

    is_filtered = bool(search_q or disp_filter)

    if is_filtered:
        # NoJoinCountPaginator: the paginator's ``.count`` SQL drops the
        # ``.select_related("court")`` JOIN that the rendering pass needs
        # so the COUNT(*) stays a single-table indexed PK scan. The
        # FULLTEXT MATCH() filter survives (``.extra()`` WHERE clauses
        # are preserved by ``.values("pk")``). Public search hit the same
        # 30s-COUNT trap that admin opinion changelist did; this is the
        # same fix on the public surface.
        #
        # Defer the giant TEXT columns on the rendering pass too -- the
        # search-results table only displays docket / court / disposition /
        # title. The match-context snippet comes from a separate
        # SUBSTRING query (see _attach_match_snippets below) that pulls
        # ~240 bytes per opinion instead of the full 50-100KB raw_text.
        from opinions.paginators import NoJoinCountPaginator
        qs_render = qs.defer("raw_text", "html_content")
        paginator = NoJoinCountPaginator(qs_render, HOME_PAGE_SIZE)
        page_obj = paginator.get_page(request.GET.get("page", 1))
        opinions = page_obj.object_list
        total_count = paginator.count
        # The paginator bounds its own COUNT and falls back to a capped
        # figure when the exact one is unaffordable (see paginators.py --
        # a disposition filter beside court_id has no composite index and
        # measured 66s on LA). "fulltext_capped" already means exactly
        # "this total is a floor, render it as N+", so reuse it rather
        # than teach the template a second flag for the same idea.
        if getattr(paginator, "count_is_capped", False):
            fulltext_capped = True
    else:
        # Default landing: just the most recent N. No paginator object so
        # the template knows we're in landing mode. Even here we count
        # via ``.values("pk")`` to keep the join out of the COUNT. Defer
        # the body columns -- list views don't render them.
        #
        # Anchor the recency window to the corpus's NEWEST opinion rather
        # than to today. A fixed today-365d window rendered an EMPTY list
        # under a non-zero "N opinions indexed" header for any state whose
        # latest opinion is >365d old. Anchoring to the corpus max keeps
        # the window bounded (so MariaDB walks the indexed release_date
        # DESC instead of full-scan-then-sort) but can't outrun a stale
        # corpus. One cheap indexed MAX drives it.
        page_obj = None
        # `timedelta` is imported locally inside the search branch above,
        # which makes it a function-local name everywhere in opinion_list --
        # so on this no-search path it is otherwise unbound. Import it here
        # too. (See module TODO: hoist datetime imports to module scope.)
        from datetime import timedelta
        # Reuse the cached state-stats bundle for BOTH the whole-corpus
        # count and the recency anchor -- they're the same values home()
        # already caches. Computing them here as two uncached aggregates
        # (a full-corpus COUNT and a MAX) on every default-landing request
        # was tripping max_statement_time under crawler load. The count is
        # still the WHOLE corpus, so the "X opinions indexed" header stays
        # honest even though the list is windowed.
        stats = _state_landing_stats(state, court_ids)
        total_count = stats["total_opinions"]
        landing_anchor = (stats.get("date_range") or {}).get("last")
        if landing_anchor:
            landing_window = landing_anchor - timedelta(days=365)
            opinions = list(
                qs.defer("raw_text", "html_content")
                .filter(release_date__gte=landing_window)[:HOME_LANDING_SIZE]
            )
        else:
            opinions = []

    # Snippet generation. For keyword searches, pull a ~240-char window
    # around the FIRST occurrence of the query in each opinion's
    # raw_text and highlight the match with <mark> tags. The SUBSTRING
    # runs DB-side so we don't ship 100KB of raw_text per row across
    # the wire just to extract 240 bytes. Renders as the "match context"
    # row below each result so a paste-the-quote search shows WHERE in
    # which opinion the phrase appears.
    if search_q and opinions and not fulltext_capped:
        # Skip snippets for an over-broad (capped) term: the per-row INSTR over
        # raw_text adds seconds, and the sample isn't precise enough to be
        # worth annotating -- the "narrow your search" notice is the message.
        _attach_match_snippets(opinions, search_q)

    # Semantic search: when the user has typed a query, also run a
    # vector-similarity search alongside the keyword/FULLTEXT one and
    # surface a separate "semantically similar" block in the template.
    # Cached per-query, so repeat searches cost nothing. Skips silently
    # on local SQLite (no VECTOR column) and when Voyage isn't configured.
    semantic_opinions = []
    # Same crawler guard as opinion_detail: a bot crawling search-result
    # URLs shouldn't trigger the Voyage embed + VEC scan.
    from opinions.middleware import request_is_crawler
    if (search_q and not disp_filter and not search_degraded
            and not fulltext_capped and not request_is_crawler(request)):
        # Skip semantic search for an over-broad (capped) term too -- the
        # cosine scan would stack its own multi-second bound onto a query the
        # user already needs to narrow. Normal searches still get it.
        from opinions.semantic import get_query_embedding, search_similar_opinions
        embedding = get_query_embedding(search_q)
        if embedding:
            similar_ids = search_similar_opinions(
                embedding, state, limit=10, date_cutoff=date_cutoff,
            )
            if similar_ids:
                # Preserve the cosine-distance ordering returned by the
                # similarity query (it's not the same as release_date desc).
                ordering = {pk: i for i, pk in enumerate(similar_ids)}
                fetched = list(
                    Opinion.objects.filter(pk__in=similar_ids)
                    .select_related("court")
                )
                fetched.sort(key=lambda op: ordering.get(op.pk, 999))
                # Hide opinions that already appeared in the keyword
                # results so we don't show the same row twice.
                keyword_ids = {op.pk for op in opinions}
                semantic_opinions = [op for op in fetched if op.pk not in keyword_ids]

    # Find the human-readable label of the active disposition filter for the banner.
    disp_label = ""
    if disp_filter:
        from opinions.context_processors import DISPOSITION_BUCKETS
        for slug, label in DISPOSITION_BUCKETS:
            if slug == disp_filter:
                disp_label = label
                break

    return render(request, "opinions/state_home.html", {
        "state": state,
        "opinions": opinions,
        "semantic_opinions": semantic_opinions,
        "page_obj": page_obj,
        "total_count": total_count,
        "is_filtered": is_filtered,
        "years_back": years_back,
        "years_cutoff_year": date_cutoff.year if date_cutoff else None,
        "active_nav": "opinions",
        "search_q": search_q,
        "disp_filter": disp_filter,
        "disp_label": disp_label,
        "from_opinion_list": True,
        # Over-broad term: results are a bounded subset of the matches.
        "fulltext_capped": fulltext_capped,
        "unindexable_cites": unindexable_cites,
        "cites_only": cites_only,
        # Which copy the citation notices may truthfully show: rules are
        # indexed only where a rule extractor is registered (MN so far).
        "rules_indexed": state.code.upper() in RULE_SLUG_PREFIXES,
        # FULLTEXT query was killed; we degraded instead of 500ing.
        "search_degraded": search_degraded,
    })


# A docket number is NOT unique: a case keeps it through intermediate review,
# so ~1,292 MN cases have BOTH a Court of Appeals opinion and the later Supreme
# Court opinion under one case_number. They are distinct opinions, not
# duplicates -- deleting either would lose real law -- so /opinion/<case>/ has
# to choose. It serves the HIGHEST court (the Supreme decision supersedes) and
# links to the sibling; ``?court=appeals|supreme`` selects one explicitly, which
# is what makes the other decision reachable at all. (Before this, .get() raised
# MultipleObjectsReturned and 500'd all ~1,300 of those pages.)
#
# Migration 0036 relaxed uniqueness from (court, case_number) to
# (court, case_number, release_date), so the SAME court can now carry
# opinion + amended-opinion on one docket. Same disambiguation shape:
# newest date supersedes, ``?on=YYYY-MM-DD`` selects one explicitly.
_COURT_RANK = {Court.Level.SUPREME: 0, Court.Level.APPEALS: 1}


def _match_opinions(qs, case_number):
    """Resolve a docket number to rows, tolerating pre-normalization spellings.

    `normalize_case_numbers` rewrote stored values to canonical form
    ('a230380' -> 'A23-0380', 'No. A15-1566' -> 'A15-1566'). Any link minted
    before that -- an indexed page, a bookmark, an AI-grounded citation --
    still carries the old spelling, so an exact match alone would 404 pages
    that used to work. Canonicalize the REQUEST the same way and retry.

    Cheap: the fallback is one extra indexed equality lookup, and only when
    the first miss happens. Do not replace this with a normalizing scan over
    case_number -- that can't use the index.
    """
    # Search ALL known-spelling variants at once (indexed IN lookup).
    # Rationale: some CL bulk-loaded opinions carry the un-normalized
    # 'No. <docket>' prefix and never got rewritten because a canonical
    # sibling already existed (see normalize_case_numbers' "canonical
    # exists" skip bucket). We want ``/opinion/2008-945/`` to find BOTH
    # 'No. 2008-945' and '2008-945' rows as siblings -- they're often
    # two REAL decisions on one docket (original opinion + amended /
    # sentencing review / opinion on remand), and _pick_opinion +
    # the "Also decided on this docket" panel already handle N-way
    # siblings correctly.
    # Build the ordered variant list. We used to run this as one
    # ``case_number__in=[...]`` query, but that flips the optimizer off
    # the ``(court_id, case_number)`` composite index and 25s-times-out
    # under ``court__state=state`` -- the same "one non-covered column
    # beside a court_id filter" pathology documented in CLAUDE.md's
    # gotcha section. Sequential single-value equality lookups each stay
    # on the index (~1-2ms per key); at most 4 keys, so ~5-10ms total in
    # the worst case, vs 25s KILL on the IN.
    variants = [case_number]
    seen = {case_number}
    canonical = canonical_case_number(case_number)
    if canonical and canonical not in seen:
        variants.append(canonical); seen.add(canonical)
    if not case_number.lstrip().lower().startswith("no."):
        for v in (f"No. {case_number}", f"No. {canonical}" if canonical else None):
            if v and v not in seen:
                variants.append(v); seen.add(v)

    matches: list = []
    match_ids: set = set()
    for v in variants:
        for o in qs.filter(case_number=v):
            if o.id not in match_ids:
                matches.append(o); match_ids.add(o.id)
    return matches


def _pick_opinion(matches, want_court="", want_on=""):
    """Choose which opinion a shared case_number resolves to.

    Precedence:
      1. ?on=YYYY-MM-DD  -- exact release_date match (narrowed within
         ?court= if BOTH are set).
      2. ?court=appeals|supreme  -- level match; NEWEST date within
         that level wins when multiple exist.
      3. Default: highest court (Supreme supersedes COA), then NEWEST
         release_date (amended/remanded decision supersedes), then id
         as a stable tiebreak.
    """
    want_c = (want_court or "").strip().lower()
    want_d = (want_on or "").strip()

    if want_d:
        for o in matches:
            if str(o.release_date) == want_d and (
                not want_c or o.court.level_slug == want_c
            ):
                return o
        # Fall through: unknown date, treat as if not supplied.

    if want_c:
        by_level = [o for o in matches if o.court.level_slug == want_c]
        if by_level:
            return sorted(by_level, key=lambda o: (o.release_date, o.id), reverse=True)[0]

    return sorted(
        matches,
        key=lambda o: (_COURT_RANK.get(o.court.level, 9), _neg_date(o.release_date), o.id),
    )[0]


def _neg_date(d):
    """Sort helper: newer dates first inside a stable ascending sort."""
    return (0, -d.toordinal()) if d is not None else (1, 0)


@cache_control(public=True, max_age=86400)
def opinion_pdf(request, case_number):
    """Stream an opinion's stored PDF.

    Media files aren't web-served on NFSN (no Apache/WhiteNoise media route),
    so we serve the file through gunicorn. This is a click-to-download, not a
    hot path, so the per-request thread cost is fine. State-scoped exactly
    like opinion_detail.
    """
    import os
    from django.http import FileResponse

    state = getattr(request, "state", None)
    qs = Opinion.objects.defer("raw_text", "html_content").select_related("court")
    if state is not None:
        qs = qs.filter(court__state=state)
    matches = _match_opinions(qs, case_number)
    if not matches:
        raise Http404("Opinion not found")
    opinion = _pick_opinion(matches, request.GET.get("court"), request.GET.get("on"))
    if not opinion.pdf_file:
        raise Http404("No PDF available for this opinion.")
    filename = os.path.basename(opinion.pdf_file.name) or ("%s.pdf" % case_number)
    return FileResponse(
        opinion.pdf_file.open("rb"), as_attachment=True, filename=filename
    )


INCOMING_EDGES_TIMEOUT_S = 12
INCOMING_EDGES_CACHE_S = 86400


def _incoming_edges(opinion, received):
    """Every incoming citation edge as small tuples, bounded and cached.

    (id, citing_opinion_id, treatment, cluster_label, source,
    citing_release_date). The citing date is a join into the 2.75GB opinions
    table, so cost scales with the incoming count: 8-10s on Thiele v. Stich
    (2,724 incoming). Landmark LA cases can exceed that once their graph
    resolves, and a statement the 25s session cap KILLs poisons the pooled
    connection. So: cache per OPINION (every URL spelling and ?q= variant
    shares one scan per day), self-bound to 12s, and on failure drop the
    connection and return [] -- the page renders without the citing panels
    rather than 500ing. Same three defenses as semantic._run_vector_query.
    """
    key = "incoming_edges:v1:%s" % opinion.pk
    rows = cache.get(key)
    if rows is not None:
        return rows
    qs = received.order_by().values_list(
        "id", "citing_opinion_id", "treatment", "cluster_label", "source",
        "citing_opinion__release_date")
    if connection.vendor != "mysql":
        rows = list(qs)
    else:
        sql, params = qs.query.sql_with_params()
        try:
            with connection.cursor() as cur:
                cur.execute("SET STATEMENT max_statement_time=%d FOR %s"
                            % (INCOMING_EDGES_TIMEOUT_S, sql), params)
                rows = list(cur.fetchall())
        except Exception as exc:
            logger.warning("incoming edges for opinion %s failed (%s); "
                           "dropping connection", opinion.pk, exc)
            try:
                connection.close()
            except Exception:
                pass
            return []
    cache.set(key, rows, INCOMING_EDGES_CACHE_S)
    return rows


@cache_control(public=True, max_age=CACHE_SEC_DETAIL)
def opinion_detail(request, case_number):
    """Single-opinion detail. Scoped to the current state subdomain when set."""
    state = getattr(request, "state", None)
    qs = (
        Opinion.objects.select_related("court", "court__state")
        .prefetch_related("tags")
    )
    if state is not None:
        qs = qs.filter(court__state=state)
    matches = _match_opinions(qs, case_number)
    if not matches:
        raise Http404("Opinion not found")
    opinion = _pick_opinion(matches, request.GET.get("court"), request.GET.get("on"))
    siblings = [o for o in matches if o.pk != opinion.pk]

    # Canonical URL = the opinion's OWN stored docket, never the request
    # path. _match_opinions deliberately serves every spelling of a docket
    # ("/opinion/No. C8-86-714/" and "/opinion/C8-86-714/"), and while the
    # canonical echoed request.path each spelling declared ITSELF canonical:
    # 6,060 pages in Search Console's "Duplicate, Google chose different
    # canonical than user" (2026-10-05). A sibling that is not the default
    # pick keeps its ?court=&on= selector, or its canonical would name a
    # different decision and Google would never index it.
    canonical_path = reverse("opinions:detail", kwargs={"case_number": opinion.case_number})
    if siblings and opinion.pk != _pick_opinion(matches).pk:
        canonical_path += "?court=%s" % opinion.court.level_slug
        if opinion.release_date:
            canonical_path += "&on=%s" % opinion.release_date.isoformat()

    # Similar-opinions panel: NOT computed here. The cosine scan costs up to
    # 12s, and on 2026-10-05 a residential-proxy scraper (3,921 networks,
    # browser UAs, no CSS) ran it on ~1 opinion/s and starved the site --
    # every request over 5s was its. The page now ships an empty slot that
    # fetches opinion_similar after a real reader interacts. Crawlers and
    # unembedded opinions get no slot at all.
    from opinions.middleware import request_is_crawler
    similar_src = ""
    if not request_is_crawler(request) and not opinion.embedding_pending:
        similar_src = reverse("opinions:opinion_similar", kwargs={"pk": opinion.pk})

    # Citation graph (Phase 14 + 16b): how this opinion has been cited, and
    # what it cites. FK-indexed lookups; opinion_detail is CDN-cached.
    #   - cited_how: the clustered citing PASSAGES (Google-Scholar-style "How
    #     this document has been cited") -- one representative quote per
    #     cluster of near-identical passages, with a "+N similar" count.
    #     NH-only in practice (only NH carries a reporter-cite graph).
    #   - cited_by: the distinct citing OPINIONS (right-column "Cited by"),
    #     capped with a total for the "all N citing documents" link.
    from django.db.models import Count
    CITED_HOW_CAP = 10   # representative passages shown on the left
    CITED_BY_CAP = 12    # citing documents shown before the "all N" link
    received = opinion.citations_received

    # ONE pass over the incoming edges feeds every count on the page (cluster
    # sizes, distinct citing total, treatment mix) and picks the newest
    # citing documents. It used to be three separate aggregates plus a
    # select_related sort that dragged each citing opinion's full raw_text
    # through a filesort: 24.7s on Thiele v. Stich (2,724 incoming), 15s of
    # it that one sort -- against a 25s cap whose KILL poisons the pool.
    # Louisiana's graph resolving (2026-10-05) gives landmark LA cases
    # counts like that. Small columns only; the 2*CAP edges actually shown
    # are fetched afterwards by id. .order_by() strips Meta.ordering.
    _incoming = _incoming_edges(opinion, received)
    cluster_sizes = Counter(r[3] for r in _incoming)
    cited_how = list(
        received.filter(is_cluster_lead=True)
        .exclude(context_quote="")
        .select_related("citing_opinion", "citing_opinion__court",
                     "citing_opinion__court__state")
        .defer("citing_opinion__raw_text", "citing_opinion__html_content")
    )
    for e in cited_how:
        e.similar_count = max(0, cluster_sizes.get(e.cluster_label, 1) - 1)
    cited_how.sort(key=lambda e: (
        -cluster_sizes.get(e.cluster_label, 1),
        -(e.citing_opinion.release_date.toordinal()
          if e.citing_opinion and e.citing_opinion.release_date else 0),
    ))
    cited_how = cited_how[:CITED_HOW_CAP]

    # An edge can exist from BOTH sources -- CourtListener's bulk map and our
    # own text extraction independently resolve some of the same pairs. Show
    # each relationship once, preferring the extracted row (it carries the
    # quote and the real treatment). Counting raw rows would overstate
    # "cited by" wherever the two sources agree.
    def _prefer_extracted(edges, key):
        best = {}
        for e in edges:
            k = key(e)
            if k is None:
                best[id(e)] = e            # unresolved external cite: keep all
            elif (k not in best
                  or (e.source == OpinionCitation.Source.EXTRACTED
                      and best[k].source != OpinionCitation.Source.EXTRACTED)):
                best[k] = e
        return list(best.values())

    cited_by_total = len({r[1] for r in _incoming})
    _newest = sorted(
        _incoming,
        key=lambda r: r[5].toordinal() if r[5] else 0,
        reverse=True,
    )[:CITED_BY_CAP * 2]
    _by_id = {
        e.id: e for e in received.filter(id__in=[r[0] for r in _newest])
        .select_related("citing_opinion", "citing_opinion__court",
                        "citing_opinion__court__state")
        .defer("citing_opinion__raw_text", "citing_opinion__html_content")
    }
    cited_by = _prefer_extracted(
        [_by_id[r[0]] for r in _newest if r[0] in _by_id],
        lambda e: e.citing_opinion_id,
    )[:CITED_BY_CAP]
    cites = _prefer_extracted(
        list(opinion.citations_made
             .select_related("cited_opinion", "cited_opinion__court",
                     "cited_opinion__court__state")
             .order_by("text_offset")),
        lambda e: e.cited_opinion_id or e.cited_reference,
    )
    cites.sort(key=lambda e: e.text_offset or 0)
    _counts = Counter(r[2] for r in _incoming)
    _labels = [("OVERRULED", "Overruled"), ("DISTINGUISHED", "Distinguished"),
               ("CRITICIZED", "Criticized"), ("FOLLOWED", "Followed"),
               ("EXPLAINED", "Explained")]
    treatment_summary = [(lbl, _counts[k]) for k, lbl in _labels if _counts.get(k)]

    return render(request, "opinions/opinion_detail.html", {
        "opinion": opinion,
        "similar_src": similar_src,
        # Other decisions filed under this same docket number (e.g. the Court
        # of Appeals opinion when we're showing the Supreme Court's).
        "siblings": siblings,
        "cited_how": cited_how,
        "cited_by": cited_by,
        "cited_by_total": cited_by_total,
        "cites": cites,
        "treatment_summary": treatment_summary,
        # Pass the search query explicitly. Templates resolving
        # ``request.GET.q`` raise MultiValueDictKeyError when ``q``
        # isn't in the URL -- Django 5's template engine no longer
        # silently swallows that on dict-style lookups against
        # QueryDict, so every "open an opinion without ?q=" 500'd.
        # Using ``.get("q", "")`` from the view side gives templates
        # a plain string they can default + truthiness-test cleanly.
        "search_q": request.GET.get("q", ""),
        "canonical_path": canonical_path,
        "active_nav": "opinions",
    })


def _similar_opinions_for(opinion):
    """Up to 5 nearest opinions by embedding, each with .similarity_pct.

    Cached on the OPINION (not the URL), 24h: one scan per opinion per day
    however many ?q= variants or readers ask. On a dense state a cold scan
    can exceed max_statement_time; semantic._run_vector_query degrades to []
    rather than 500ing or poisoning the pooled connection.
    """
    cache_key = "sim_pairs:v1:%s" % opinion.pk
    similar_pairs = cache.get(cache_key)
    if similar_pairs is None:
        from opinions.semantic import similar_to_opinion
        similar_pairs = similar_to_opinion(opinion, limit=5, with_scores=True)
        cache.set(cache_key, similar_pairs, 60 * 60 * 24)
    if not similar_pairs:
        return []
    ordering = {pk: i for i, (pk, _dist) in enumerate(similar_pairs)}
    dist_by_id = {pk: dist for pk, dist in similar_pairs}
    similar = list(
        Opinion.objects.filter(pk__in=ordering)
        .select_related("court")
        .defer("raw_text", "html_content")  # 50-100KB TEXT cols, unused here
    )
    for op in similar:
        # Cosine distance lives in [0, 2]; similarity% = (1 - dist) * 100,
        # clamped and rounded -- a quality cue, not a precision claim.
        d = dist_by_id.get(op.pk)
        op.similarity_pct = max(0, min(100, round((1 - d) * 100))) if d is not None else 0
    similar.sort(key=lambda op: ordering.get(op.pk, 999))
    return similar


@cache_control(public=True, max_age=CACHE_SEC_DETAIL)
def opinion_similar(request, pk):
    """The similar-opinions panel for one opinion, as an HTML fragment.

    Fetched by opinion_detail's lazy loader only. Scoped to the subdomain's
    state so an id cannot reach another state's opinion. Empty 200 for
    crawlers and for opinions with nothing to show; the loader removes the
    slot on an empty body.
    """
    from opinions.middleware import request_is_crawler
    state = getattr(request, "state", None)
    if state is None:
        raise Http404
    court_ids = list(state.courts.values_list("id", flat=True))
    opinion = (Opinion.objects.select_related("court__state")
               .defer("raw_text", "html_content")
               .filter(pk=pk, court_id__in=court_ids).first())
    if opinion is None:
        raise Http404("Opinion not found")
    if request_is_crawler(request) or opinion.embedding_pending:
        resp = HttpResponse("")
    else:
        resp = render(request, "opinions/_similar_opinions.html", {
            "opinion": opinion,
            "similar_opinions": _similar_opinions_for(opinion),
        })
    resp["X-Robots-Tag"] = "noindex"
    return resp


@cache_control(public=True, max_age=CACHE_SEC_DETAIL)
def opinion_cited_by(request, case_number):
    """Full, paginated list of every opinion in our corpus that cites this one
    -- the target of the "all N citing documents" link on opinion_detail.

    State-scoped like opinion_detail. Most useful on NH (the only state with a
    reporter-cite graph today); renders an empty list elsewhere.
    """
    state = getattr(request, "state", None)
    oqs = Opinion.objects.select_related("court", "court__state")
    if state is not None:
        oqs = oqs.filter(court__state=state)
    # Resolve exactly like opinion_detail. A bare .get(case_number=...) was
    # wrong twice over: a docket follows a case from the Court of Appeals to
    # the Supreme Court, so case_number is NOT unique (1,844 shared dockets
    # corpus-wide) and .get() raised MultipleObjectsReturned -> a hard 500 on
    # every one of those pages; and an exact match alone 404s the
    # pre-normalization spellings ('a230380') that older indexed links still
    # carry. _match_opinions + _pick_opinion fix both, and give this view the
    # same ?court=appeals|supreme disambiguation the detail page has.
    matches = _match_opinions(oqs, case_number)
    if not matches:
        raise Http404("Opinion not found")
    opinion = _pick_opinion(matches, request.GET.get("court"), request.GET.get("on"))

    citing = (
        opinion.citations_received
        .select_related("citing_opinion", "citing_opinion__court",
                     "citing_opinion__court__state")
        # raw_text + html_content are 50-100KB TEXT columns and this is a
        # list-style query: undeferred, one page of 50 dragged a measured
        # 1.4MB of text the template never renders (it uses only title,
        # case_number, court, release_date, reporter_cite). That is what made
        # this page intermittently lose the connection mid-query (errno 2013)
        # on the shared DB. Deferring: 1.4MB -> 0, 0.23s -> 0.09s.
        .defer("citing_opinion__raw_text", "citing_opinion__html_content")
        .order_by("-citing_opinion__release_date")
    )
    # Local import, matching this module's existing convention for it.
    from opinions.paginators import NoJoinCountPaginator
    paginator = NoJoinCountPaginator(citing, HOME_PAGE_SIZE)
    page_obj = paginator.get_page(request.GET.get("page", 1))
    return render(request, "opinions/opinion_cited_by.html", {
        "opinion": opinion,
        "page_obj": page_obj,
        "edges": page_obj.object_list,
        "total_count": paginator.count,
        "active_nav": "opinions",
    })


@cache_control(public=True, max_age=CACHE_SEC_STATIC)
def about(request):
    return render(request, "opinions/about.html", {
        "active_nav": "about",
    })


@cache_control(public=True, max_age=CACHE_SEC_STATIC)
def how_we_differ(request):
    """Detailed breakdown of how DocketDrift differs architecturally from
    the generative-AI legal-tools market. Spun off from the About page so
    /about/ stays a high-level overview while a reader who wants the
    specifics (where ML actually appears in the stack; the do/don't
    matrix; the consequences) has a dedicated, linkable destination
    they can share with skeptical attorneys."""
    return render(request, "opinions/how_we_differ.html", {
        "active_nav": "about",
    })


@cache_control(public=True, max_age=CACHE_SEC_STATIC)
def connect(request):
    """How to attach the /mcp server to Claude or any MCP client.

    Static by design: it documents a URL and a posture, not state. This
    page is also the prerequisite for every distribution path -- the
    connector directory and the plugin directory both require a public
    documentation URL, and until one of those lands it is the only way a
    reader learns the endpoint exists at all."""
    return render(request, "opinions/connect.html", {
        "active_nav": "connect",
    })


@cache_control(public=True, max_age=CACHE_SEC_STATIC)
def takedown(request):
    """Removal / de-indexing policy. Static page.

    Exists so the answer to "please take my name off this opinion" is the
    same for everyone and can be given as one link. Written after the first
    such request (2026-09), which was a template letter -- there will be
    more, and deciding each one fresh is how a project ends up with an
    inconsistent, unwritten policy it cannot defend.
    """
    return render(request, "opinions/takedown.html", {
        "active_nav": "takedown",
    })


def privacy(request):
    """Privacy policy. Static page; copy is intentionally short and stark
    because the privacy posture itself is short and stark: we don't log,
    don't track, don't share."""
    return render(request, "opinions/privacy.html", {
        "active_nav": "privacy",
    })


@cache_control(public=True, max_age=CACHE_SEC_STATIC)
def support(request):
    """Donate / why-this-costs-money explainer.

    The donate URL itself is configured in settings (``DONATE_URL``) so
    the maintainer can update it without a code change. Empty string ->
    we hide the button and show the "tell a friend" fallback only.
    """
    return render(request, "opinions/support.html", {
        "donate_url": getattr(settings, "DONATE_URL", ""),
        "active_nav": "about",
    })


def request_state(request):
    """Public CTA: request that a state's appellate corpus be added.

    Honeypot field on the form rejects bot submissions silently.
    Successful POST redirects to a thanks page (POST-redirect-GET so a
    reload doesn't double-submit).
    """
    from opinions.forms import StateRequestForm

    if request.method == "POST":
        form = StateRequestForm(request.POST)
        # Honeypot: if `website` was filled, treat as a bot and silently
        # redirect to thanks (don't tip the bot off).
        if form.is_valid() and not form.cleaned_data.get("website"):
            obj = form.save(commit=False)
            # Best-effort IP capture for admin-side anti-spam triage.
            xff = request.META.get("HTTP_X_FORWARDED_FOR", "")
            ip = xff.split(",")[0].strip() if xff else request.META.get("REMOTE_ADDR")
            obj.ip_address = ip or None
            obj.save()
        # Either valid+saved or honeypot-trapped: same thanks page so
        # bots get no signal.
        return redirect(reverse("opinions:request_state_thanks"))

    form = StateRequestForm()
    return render(request, "opinions/request_state.html", {
        "form": form,
        "active_nav": "about",
    })


def report_error(request):
    """Public error-report form: emailed to the maintainer, persisted NOWHERE.

    The nav's "Report an error" link lands here with ?page=<path> prefilled.
    Mirrors request_state's conventions (honeypot, POST-redirect-GET) but the
    report becomes an EMAIL via the host's sendmail rather than a DB row --
    transit-only is the privacy-respecting shape for "what a reader was
    looking at." A sendmail failure is shown to the reporter with a direct
    mailto fallback, never swallowed: a lost error report is itself the class
    of silent failure this site keeps relearning to surface.
    """
    from opinions.forms import ErrorReportForm

    send_failed = False
    if request.method == "POST":
        form = ErrorReportForm(request.POST)
        if form.is_valid():
            if form.cleaned_data.get("website"):
                # Honeypot tripped: silent thanks, no signal to the bot.
                return redirect(reverse("opinions:report_error_thanks"))
            import subprocess
            page = form.cleaned_data["page"]
            reply_to = form.cleaned_data.get("reply_to") or ""
            # From: hello@docketdrift.com ON PURPOSE -- measured 2026-08-06
            # with probe emails: this sender lands in Gmail's PRIMARY inbox,
            # while NFSN's default sender lands in SPAM. First-contact mail on
            # this path is GREYLISTED (~20-40 min deferred delivery), which
            # briefly looked like an SPF drop -- don't re-diagnose
            # deliverability from the first ten minutes.
            #
            # Built with email.message.EmailMessage, NOT hand-joined header
            # strings, for two measured reasons: (1) a raw UTF-8 em-dash in a
            # hand-built Subject made the relay eat the message with no
            # bounce (both early form tests vanished; every ASCII-header
            # probe delivered) -- EmailMessage RFC-2047-encodes non-ASCII
            # headers; (2) user text was flowing into the Subject line, and
            # EmailMessage raises on embedded CR/LF, closing the
            # header-injection hole the hand-built version had.
            from email.message import EmailMessage
            msg = EmailMessage()
            try:
                msg["To"] = "hello@docketdrift.com"
                msg["From"] = "hello@docketdrift.com"
                msg["Subject"] = ("DocketDrift error report: %s"
                                  % " ".join(page.split())[:120])
                if reply_to:
                    msg["Reply-To"] = reply_to
            except Exception:
                # Header rejected (injection attempt or pathological input):
                # treat like the honeypot -- silent thanks, no signal.
                return redirect(reverse("opinions:report_error_thanks"))
            msg.set_content(
                "Page: %s\n\n%s\n\n"
                "-- submitted via /report-error/; nothing stored server-side"
                % (page, form.cleaned_data["message"]))
            try:
                subprocess.run(
                    ["sendmail", "-t"],
                    input=msg.as_bytes(),
                    timeout=15, check=True,
                )
                return redirect(reverse("opinions:report_error_thanks"))
            except BaseException:
                import logging
                logging.getLogger(__name__).warning(
                    "error-report sendmail failed", exc_info=True)
                send_failed = True
    else:
        form = ErrorReportForm(initial={
            "page": request.GET.get("page", "")[:300],
        })

    return render(request, "opinions/report_error.html", {
        "form": form,
        "send_failed": send_failed,
        "active_nav": "about",
    })


def report_error_thanks(request):
    return render(request, "opinions/report_error_thanks.html", {
        "active_nav": "about",
    })


def request_state_thanks(request):
    return render(request, "opinions/request_state_thanks.html", {
        "active_nav": "about",
    })


@cache_control(public=True, max_age=CACHE_SEC_DOSSIER_LIST)
def current_judges(request):
    """Judge roster, filterable by era.

    Defaults to the currently-seated bench (``?era=current``). ``?era=all``
    shows every judge on record; ``?era=<decade>`` (e.g. ``2010``) shows judges
    active that decade. A judge's active span is derived from the opinions they
    sat on (``panel_votes``), so byline-learned historical judges place into
    eras even without an appointment date. State-scoped; redirects to apex
    without a state subdomain."""
    state = getattr(request, "state", None)
    if state is None:
        return redirect("/")

    era = (request.GET.get("era") or "current").strip().lower()

    # Active span = first/last release_date over the opinions each judge
    # participated in -- READ from the denormalized columns, never computed
    # here. The live aggregate joined panel votes to the 2.75GB opinions
    # table for a column no index covers, so each vote cost a clustered-row
    # fetch: 27.4s on MN (past the 25s cap -> this page hard-500'd), 23.9s
    # AZ, 14.7s LA. `backfill_judge_spans` maintains the columns after each
    # ingest; the span only changes when new opinions land. NULL means the
    # judge has no votes on record, which is a real answer.
    judges = list(Judge.objects.filter(state=state).select_related("court"))

    def span(j):
        return (j.first_vote_date.year if j.first_vote_date else None,
                j.last_vote_date.year if j.last_vote_date else None)

    # Decades present in the data (newest first) -> filter chips.
    yrs = [y for j in judges for y in span(j) if y]
    decades = []
    if yrs:
        decades = list(range((max(yrs) // 10) * 10, (min(yrs) // 10) * 10 - 10, -10))

    if era == "all":
        selected, heading = list(judges), "All judges on record"
    elif era.isdigit() and int(era) in decades:
        d = int(era)
        selected = [j for j in judges
                    if all(span(j)) and span(j)[0] <= d + 9 and span(j)[1] >= d]
        heading = "Judges active in the %ds" % d
    else:
        era = "current"
        selected = [j for j in judges if j.is_currently_seated]
        heading = "Current bench"

    # Tenure label per tile.
    for j in selected:
        f, l = span(j)
        if j.is_currently_seated:
            if j.appointment_date:
                j.tenure_label = "%s %d" % (
                    j.get_appointment_date_event_display(), j.appointment_date.year)
            elif f:
                # Our earliest opinion is a fact about our CORPUS, not the
                # judge's tenure: coverage gaps and pre-appointment service
                # on another court both move it (AZ: Vasquez read "since
                # 2013", seated 2006). Say what it is.
                j.tenure_label = "Opinions on record since %d" % f
            else:
                j.tenure_label = "Currently seated"
        elif f and l:
            j.tenure_label = "Active %d" % f if f == l else "Active %d–%d" % (f, l)
        else:
            j.tenure_label = "Former judge"

    # Group by court; order groups Supreme-first (by court level).
    grouped = {}
    for j in selected:
        grouped.setdefault(j.court.name if j.court else "Other / unassigned", []).append(j)
    # Supreme Court first, then intermediate courts by division (AZ's
    # Division One before Two, LA's First Circuit before Fifth), unassigned
    # last. Sorting on the raw level string put "APPEALS" before "SUPREME".
    def _group_key(kv):
        c = next((jj.court for jj in kv[1] if jj.court), None)
        if c is None:
            return (2, "")
        return (0 if c.level == "SUPREME" else 1, c.division or "")

    # Bench order, the way courts list themselves: chief, vice chief, then
    # members alphabetically. Role declaration order IS rank order;
    # sorting on the code string put Vice Chief Judge last and the Chief
    # Justice after the associate justices.
    role_rank = {code: i for i, code in enumerate(Judge.Role.values)}

    groups = []
    for label, members in sorted(grouped.items(), key=_group_key):
        if era == "current":
            members.sort(key=lambda j: (role_rank.get(j.role or "UNKNOWN", 99), j.full_name))
        else:  # most-recently-active first
            members.sort(key=lambda j: (-(j.last_vote_date.year if j.last_vote_date else 0), j.full_name))
        c = next((jj.court for jj in members if jj.court), None)
        noun = "JUSTICE" if c is not None and c.level == "SUPREME" else "JUDGE"
        groups.append((label, members, noun))

    # Judges who are NOT on the seated bench but sat on a panel recently:
    # retired judges serving by appointment (MN's Court of Appeals uses
    # several every month) and retired justices designated to sit when a
    # member is recused (AZ). Leaving them off made the roster an incomplete
    # answer to "who decides cases here", and AI answers cite this page.
    # Derived from votes, so it needs no upkeep. Surname-only rows are
    # excluded: they are byline fragments, not identified people. A judge
    # who RETIRED inside the window is excluded too: their recent votes are
    # opinions decided before they left and filed after, not service by
    # appointment (the court asked us to take Gass and Thumma off).
    serving = []
    if era == "current":
        cutoff = timezone.localdate() - timedelta(days=183)
        serving = sorted(
            (j for j in judges
             if not j.is_currently_seated and j.last_vote_date
             and j.last_vote_date >= cutoff and len(j.full_name.split()) >= 2
             and not (j.retirement_date and j.retirement_date >= cutoff)),
            key=lambda j: (-j.last_vote_date.toordinal(), j.full_name))
        for j in serving:
            j.tenure_label = "Last sat on a panel %s" % j.last_vote_date.strftime("%B %Y")

    return render(request, "opinions/current_judges.html", {
        "state": state,
        "judge_groups": groups,
        "serving": serving,
        "courts_phrase": _state_courts_phrase(
            list(state.courts.values_list("id", flat=True))),
        "total_count": len(selected),
        "era": era,
        "decades": decades,
        "heading": heading,
        "active_nav": "judges",
    })


@cache_control(public=True, max_age=CACHE_SEC_DOSSIER_LIST)
def tag_index(request):
    """Browse all tags, grouped by category.

    Public tag-cloud-style index of the editorial taxonomy. Tags with
    zero opinions in the current state are filtered out so the index
    is always honest about what's actually tagged.
    """
    state = getattr(request, "state", None)

    tags_qs = Tag.objects.all().order_by("category", "label")
    if state is not None:
        # Annotate with count of opinions in THIS state's corpus that
        # carry this tag, then keep only the tags with nonzero counts.
        # Pre-resolve court_ids so the per-tag COUNT subquery doesn't
        # join opinions -> courts -> states. With 32 tags and 60K MN
        # opinions, the original opinions__court__state lookup fired 32
        # JOIN-COUNTs and was the single biggest source of the worker
        # starvation we kept hitting -- crawlers / bots hammering
        # /tag/ multiplied it across concurrent requests.
        from django.db.models import Count, Q
        court_ids = _state_court_ids(state)
        tags_qs = tags_qs.annotate(
            state_opinion_count=Count(
                "opinions",
                filter=Q(opinions__court_id__in=court_ids),
            )
        )
        tags_with_counts = [t for t in tags_qs if t.state_opinion_count > 0]
    else:
        tags_with_counts = list(tags_qs)

    # Group by category for the template.
    by_category: dict[str, list] = {}
    for tag in tags_with_counts:
        by_category.setdefault(tag.get_category_display(), []).append(tag)

    return render(request, "opinions/tag_index.html", {
        "tag_groups": list(by_category.items()),
        "active_nav": "tags",
    })


@cache_control(public=True, max_age=CACHE_SEC_DOSSIER_LIST)
def statute_detail(request, reference):
    """All opinions citing a given statute reference, state-scoped, paginated.

    URL grammar: ``/statute/<reference>/`` where ``<reference>`` is the
    normalized slug produced by ``opinions.parsing.statutes.extract_statutes``
    (e.g. ``minn.stat.609.185``, ``minn.stat.ch.169``,
    ``minn.stat.609.185.subd.1``). The slug uses dots, which is why the URL
    pattern is ``<str:reference>`` not ``<slug:reference>``.

    Perf strategy (learned the hard way against the production 60K corpus):
    - Read citation metadata (display form, chapter, section, mention
      count) via a single index-only scan on (reference_slug). NO joins.
      Joining cite_qs through ``opinion__court__state`` added a 700ms
      pre-filter that was redundant for a single-state corpus.
    - Materialize distinct opinion_ids in Python so the Opinion query
      becomes a literal ``WHERE id IN (...)``, which MariaDB optimizes
      cleanly. (The correlated-SELECT form lost the connection
      mid-query against the chapter-only references like
      ``minn.stat.65`` with 3.5K mentions across 737 opinions.)
    - Skip Paginator's default ``COUNT(*)`` pass by hard-coding the
      total to ``len(opinion_ids)``. The COUNT(*) over a join was
      doubling the page-render budget; the list length is already known.

    Boilerplate occurrences are split out of every count here and the
    excluded total is DISCLOSED on the page. See
    ``StatuteCitation.is_boilerplate``; the same split, with the same
    disclosure, lives in ``rule_detail`` and the MCP ``get_statute``
    tool, because two surfaces disagreeing about one statute is worse
    than either number alone.
    """
    state = getattr(request, "state", None)

    # (1) Citation metadata -- single row, no joins, ~5ms.
    cite_meta = (
        StatuteCitation.objects
        .filter(reference_slug=reference)
        .values("reference_display", "chapter", "section", "subdivision")
        .first()
    )
    if cite_meta is None:
        # The section itself may never have been cited BARE while its
        # subdivisions were ("Minn. Stat. § 563.01, subd. 3" with no
        # plain "§ 563.01" anywhere). That statute IS in the corpus, so
        # 404 would be a lie. Send them to the most-cited subdivision
        # rather than synthesizing a display string we never parsed --
        # we don't invent citation text, even a heading.
        child = (
            StatuteCitation.objects
            .filter(reference_slug__startswith=reference + ".")
            .order_by()
            .values("reference_slug")
            .annotate(n=models.Count("id"))
            .order_by("-n")
            .first()
        )
        if child is None:
            raise Http404("Statute not cited in corpus")
        return redirect(
            reverse("opinions:statute_detail",
                    kwargs={"reference": child["reference_slug"]})
        )

    # (1b) Roll subdivisions up onto the section page.
    #
    # A lawyer looking up "§ 563.01" wants the whole section, not only
    # the opinions that happened to omit a subdivision. Measured on the
    # IFP statute: exact-slug = 17 citing opinions, rolled up = 35. The
    # page was showing under half the law and giving no sign of it.
    # (On a statute usually cited bare the difference is noise --
    # § 609.185 is 606 vs 615 -- so this costs nothing where it doesn't
    # help.)
    #
    # The trailing "." is load-bearing: a bare ``startswith(reference)``
    # would pull "minn.stat.563.011" -- a DIFFERENT statute -- into
    # § 563.01's page. With the dot, only true descendants match.
    #
    # Gated on a section-level cite so this never over-reaches: chapter
    # -only slugs (``minn.stat.ch.169``) and LA article slugs
    # (``la.const.art-1``) have an empty ``section`` and keep exact
    # scoping, because rolling every section up under its chapter is a
    # different feature with a different meaning.
    rolls_up = bool(cite_meta["section"]) and not cite_meta["subdivision"]
    if rolls_up:
        scope = Q(reference_slug=reference) | Q(
            reference_slug__startswith=reference + ".")
    else:
        scope = Q(reference_slug=reference)

    # (2+3) ONE range scan over the slug index yields all three things
    # this page needs: the mention tally, the distinct opinion ids, and
    # the subdivision list. Measured on prod (2026-09-16) against the
    # heaviest section, minn.stat.590.01 (1,897 descendant rows): as
    # three separate queries this cost 1.07s + 1.26s + 0.97s = ~3.3s,
    # every one of them re-walking the SAME index range and two of them
    # paying "Using temporary" for a DISTINCT. Folded into a single
    # fetch it is one scan and the de-duplication happens in Python over
    # a few thousand tuples.
    #
    # The explicit ``.order_by()`` is load-bearing: StatuteCitation.Meta
    # .ordering = ["opinion", "text_offset"] otherwise joins back to
    # Opinion, turning a single-table index scan into a 2-table scan +
    # filesort.
    ROW_CAP = 50_000
    rows = list(
        StatuteCitation.objects
        .filter(scope)
        .order_by()  # <-- clear default Meta.ordering, keep this query simple
        .values_list("opinion_id", "reference_display", "reference_slug",
                     "is_boilerplate")
        [:ROW_CAP]
    )

    # BOILERPLATE IS SPLIT OUT, NOT DROPPED.
    #
    # Every unpublished Minnesota opinion opens by reciting Minn. Stat.
    # Sec. 480A.08, subd. 3 -- the statute restricting citation of it.
    # Counted as citations those 7,436 occurrences made a
    # publication-status footer the most-cited statute in Minnesota,
    # 3.2x the statutory-construction canons.
    #
    # An opinion whose ONLY appearance of this statute is the notice is
    # not an opinion citing it, so it must not enter opinion_ids either
    # -- otherwise the page lists thousands of opinions that never
    # discuss the statute. An opinion carrying both still counts, which
    # is why the flag is read per row rather than per opinion.
    opinion_ids, _seen = [], set()
    subdivision_slugs, _seen_sub = [], set()
    mention_count = 0
    boilerplate_count = 0
    for _oid, _display, _slug, _boiler in rows:
        if _boiler:
            boilerplate_count += 1
            continue
        mention_count += 1
        if _oid not in _seen:
            _seen.add(_oid)
            opinion_ids.append(_oid)
        if rolls_up and _slug != reference and _display not in _seen_sub:
            _seen_sub.add(_display)
            subdivision_slugs.append(_display)
    subdivision_slugs.sort()
    subdivision_slugs = subdivision_slugs[:60]

    # The tallies above ARE exact unless we hit the cap, in which case
    # fall back to real COUNTs rather than render a number that is
    # quietly a floor. (No statute is anywhere near this today -- the
    # largest is 7,436 rows -- but a count shown as exact must be exact,
    # same rule as the capped /opinions/ paginator.)
    if len(rows) >= ROW_CAP:
        mention_count = StatuteCitation.objects.filter(
            scope, is_boilerplate=False).count()
        boilerplate_count = StatuteCitation.objects.filter(
            scope, is_boilerplate=True).count()

    # (4) Opinion list -- literal IN-list, MariaDB picks the PK index.
    # ``.defer("raw_text", "html_content")`` keeps the two giant TEXT
    # columns out of the list payload: pulling raw_text on a 50-row
    # page is ~5MB of bytes for no reason (the list view doesn't render
    # body text). Page-1 went from ~800ms to ~30ms after this.
    opinions_qs = (
        Opinion.objects.filter(pk__in=opinion_ids)
        .defer("raw_text", "html_content")
        .select_related("court")
        .order_by("-release_date")
    )
    if state is not None:
        opinions_qs = opinions_qs.filter(court__state=state)

    # (5) Paginate, but pre-fill the count from the id-list length so
    # Paginator never runs its own SELECT COUNT(*). Django's Paginator
    # caches .count via cached_property, which stores its value in
    # __dict__ -- we pre-populate that slot to short-circuit the property.
    paginator = Paginator(opinions_qs, HOME_PAGE_SIZE)
    paginator.__dict__["count"] = len(opinion_ids)
    page_obj = paginator.get_page(request.GET.get("page", 1))

    return render(request, "opinions/statute_detail.html", {
        "reference_slug": reference,
        "reference_display": cite_meta["reference_display"],
        "chapter": cite_meta["chapter"],
        "section": cite_meta["section"],
        "subdivision": cite_meta["subdivision"],
        "rolls_up": rolls_up,
        "subdivision_slugs": subdivision_slugs,
        "opinions": page_obj.object_list,
        "page_obj": page_obj,
        "total_count": paginator.count,
        "mention_count": mention_count,
        "boilerplate_count": boilerplate_count,
        "active_nav": "statutes",
    })


@cache_control(public=True, max_age=CACHE_SEC_DOSSIER_LIST)
def rule_detail(request, reference):
    """All opinions citing a given COURT RULE, state-scoped, paginated.

    ``/rule/<reference>/`` where ``<reference>`` is the slug produced by
    ``opinions.parsing.rules.extract_rules`` (``minn.r.civ.p.60.02``,
    ``minn.r.crim.p.27.03.subd.9``, ``minn.r.admin.3310.2921``). Dots in
    the slug are why the pattern is ``<str:>`` and not ``<slug:>``.

    This mirrors ``statute_detail`` on purpose -- same single-index
    strategy, same folded fetch, same pre-filled paginator count -- so
    there is one shape to maintain rather than two. What it does NOT
    share is the statute page's vocabulary: a rule is not a statute and
    this page never says "statute", never prints a chapter, and never
    reconstructs a citation out of another body of law's grammar.

    THE BOILERPLATE SPLIT IS THE POINT OF THIS VIEW.
    Every unpublished Minnesota opinion opens by citing Minn. R. Civ.
    App. P. 136.01, subd. 1(c) -- the notice that says it is
    nonprecedential. Measured corpus-wide that single string is 6,211
    rows, 4.5x the most-cited rule that anyone actually argued. Counting
    it would make a publication-status footer the most-cited rule in
    Minnesota. So the counts here are SUBSTANTIVE cites only, and the
    disclaimer total is disclosed separately rather than hidden -- the
    same posture as "we didn't search for it" on the empty search page.
    A number quietly excluded is as misleading as one quietly inflated.
    """
    state = getattr(request, "state", None)

    # (1) Metadata, one index-only row, no joins.
    #
    # ``order_by("subsection", "subdivision")`` picks the CLEANEST stored
    # display form: the empty string sorts first, so a rule cited both as
    # "60.02" and "60.02(d)" titles its page "Minn. R. Civ. P. 60.02".
    # Taking whatever row came back first would title the whole rule's
    # page with one subsection and understate its scope. The explicit
    # order_by also clears RuleCitation.Meta.ordering, which would
    # otherwise join back to Opinion and turn this into a 2-table scan.
    meta = (
        RuleCitation.objects
        .filter(reference_slug=reference)
        .order_by("subsection", "subdivision")
        .values("reference_display", "rule_set", "rule_number", "subdivision")
        .first()
    )
    if meta is None:
        # Cited only through its subdivisions -- the rule IS in the
        # corpus, so 404 would be a lie. Same redirect the statute page
        # makes, and for the same reason: we do not synthesize a heading
        # for a citation we never parsed.
        child = (
            RuleCitation.objects
            .filter(reference_slug__startswith=reference + ".")
            .order_by()
            .values("reference_slug")
            .annotate(n=models.Count("id"))
            .order_by("-n")
            .first()
        )
        if child is None:
            raise Http404("Rule not cited in corpus")
        return redirect(reverse("opinions:rule_detail",
                                kwargs={"reference": child["reference_slug"]}))

    # (1b) Roll subdivisions up onto the rule page, gated so it cannot
    # over-reach. The trailing "." is load-bearing exactly as it is for
    # statutes: a bare startswith on "minn.r.civ.p.60.02" would swallow
    # "minn.r.civ.p.60.021", a different rule.
    rolls_up = not meta["subdivision"]
    if rolls_up:
        scope = Q(reference_slug=reference) | Q(
            reference_slug__startswith=reference + ".")
    else:
        scope = Q(reference_slug=reference)

    # (2+3) ONE range scan over the slug index yields everything the page
    # needs: substantive opinion ids, the mention tally, the subdivision
    # list, and the boilerplate total. Three separate queries over the
    # same index cost ~3.3s on the heaviest statute; this is one scan and
    # the de-duplication happens in Python.
    ROW_CAP = 50_000
    rows = list(
        RuleCitation.objects
        .filter(scope)
        .order_by()
        .values_list("opinion_id", "reference_display", "reference_slug",
                     "is_boilerplate")
        [:ROW_CAP]
    )

    opinion_ids, _seen = [], set()
    subdivisions, _seen_sub = [], set()
    mention_count = 0
    boilerplate_count = 0
    for _oid, _display, _slug, _boiler in rows:
        if _boiler:
            boilerplate_count += 1
            continue  # never counts as citing the rule
        mention_count += 1
        if _oid not in _seen:
            _seen.add(_oid)
            opinion_ids.append(_oid)
        if rolls_up and _slug != reference and _display not in _seen_sub:
            _seen_sub.add(_display)
            subdivisions.append(_display)
    subdivisions.sort()
    subdivisions = subdivisions[:60]

    if len(rows) >= ROW_CAP:
        # A count shown as exact must BE exact -- same rule as the capped
        # /opinions/ paginator, which renders a floor as "N+".
        mention_count = RuleCitation.objects.filter(
            scope, is_boilerplate=False).count()
        boilerplate_count = RuleCitation.objects.filter(
            scope, is_boilerplate=True).count()

    opinions_qs = (
        Opinion.objects.filter(pk__in=opinion_ids)
        .defer("raw_text", "html_content")
        .select_related("court")
        .order_by("-release_date")
    )
    if state is not None:
        opinions_qs = opinions_qs.filter(court__state=state)

    paginator = Paginator(opinions_qs, HOME_PAGE_SIZE)
    paginator.__dict__["count"] = len(opinion_ids)
    page_obj = paginator.get_page(request.GET.get("page", 1))

    state_code = state.code if state is not None else ""
    return render(request, "opinions/rule_detail.html", {
        "reference_slug": reference,
        "reference_display": meta["reference_display"],
        "rule_set": meta["rule_set"],
        "rule_set_label": rule_set_label(state_code, meta["rule_set"]),
        "rule_set_long": rule_set_label(state_code, meta["rule_set"],
                                        long_form=True),
        "rule_number": meta["rule_number"],
        "subdivision": meta["subdivision"],
        "is_admin_rule": meta["rule_set"] == "admin",
        "rolls_up": rolls_up,
        "subdivisions": subdivisions,
        "opinions": page_obj.object_list,
        "page_obj": page_obj,
        "total_count": paginator.count,
        "mention_count": mention_count,
        "boilerplate_count": boilerplate_count,
        "active_nav": "rules",
    })


@cache_control(public=True, max_age=CACHE_SEC_DOSSIER_LIST)
def tag_detail(request, slug):
    """Opinions carrying a specific tag, state-scoped, paginated."""
    state = getattr(request, "state", None)
    try:
        tag = Tag.objects.get(slug=slug)
    except Tag.DoesNotExist:
        raise Http404("Tag not found")

    qs = (
        Opinion.objects.filter(tags=tag)
        .select_related("court")
        .order_by("-release_date")
    )
    if state is not None:
        qs = qs.filter(court__state=state)

    # NoJoinCountPaginator: ``.select_related("court")`` is needed for
    # rendering but useless for the COUNT(*); strip it so pagination on
    # a popular tag (thousands of opinions) doesn't drag a 3-table join
    # into the count query.
    from opinions.paginators import NoJoinCountPaginator
    paginator = NoJoinCountPaginator(qs, HOME_PAGE_SIZE)
    page_obj = paginator.get_page(request.GET.get("page", 1))

    return render(request, "opinions/tag_detail.html", {
        "tag": tag,
        "opinions": page_obj.object_list,
        "page_obj": page_obj,
        "total_count": paginator.count,
        "active_nav": "tags",
    })


def _yearly_panel_votes(judge_id):
    """Return [{year: int, n: int}, ...] of panel-vote counts per release-year.

    All vote types are counted (author / join / dissent / concurrence /
    recusal). V1 of the votes-over-time chart shows total throughput;
    later passes can split by role or filter by disposition / tag.
    Years with zero votes are simply absent from the list (the chart's
    polyline connects whichever years are present).
    """
    from django.db.models import Count
    from django.db.models.functions import ExtractYear
    from opinions.models import PanelVote
    rows = (
        PanelVote.objects.filter(
            judge_id=judge_id,
            opinion__release_date__isnull=False,
        )
        .annotate(year=ExtractYear("opinion__release_date"))
        .values("year")
        .annotate(n=models.Count("id"))
        .order_by("year")
    )
    return [{"year": r["year"], "n": r["n"]} for r in rows]


def _cohort_with_heat(judge, top_n=10):
    """Top co-panelists ranked by shared opinions, enriched with a
    per-relationship heat breakdown: aligned / partial / split.

    Semantics mirror _concordance() for consistency:
      aligned = both were in the same bucket (both majority, both dissent,
                or both concurrence)
      partial = one was majority, other was concurrence (agreed on outcome,
                disagreed on reasoning)
      split   = the meaningful disagreement -- one majority vs the other
                dissent, or dissent vs concurrence

    Recusal/non-participation on either side excludes the opinion from
    the denominator (same as _concordance).

    Three-query design (had to back off a two-query version that blew
    the 25s web max_statement_time cap on high-vote judges like NH Hicks
    at 2,622 votes -- opinion_id__in with 2K+ ids plus a JOIN was 2013):

      1. Top-N co-panelist judges by shared-opinion count (indexed
         subquery; the SQL the original cohort logic used).
      2. Primary judge's PanelVote rows once (indexed by judge).
      3. Those top-N judges' PanelVote rows scoped to shared opinions
         only (bounded by top_n; small).

    Total rows fetched grows with top_n * primary votes, NOT full
    corpus. Fast even for the biggest dossiers.
    """
    from opinions.models import PanelVote
    from django.db.models import Count

    BUCKETS = {
        PanelVote.Vote.MAJORITY_AUTHOR: "majority",
        PanelVote.Vote.MAJORITY_JOIN: "majority",
        PanelVote.Vote.CONCURRENCE_AUTHOR: "concurrence",
        PanelVote.Vote.CONCURRENCE_JOIN: "concurrence",
        PanelVote.Vote.DISSENT_AUTHOR: "dissent",
        PanelVote.Vote.DISSENT_JOIN: "dissent",
        PanelVote.Vote.RECUSED: "recused",
        PanelVote.Vote.NOT_PARTICIPATING: "recused",
    }

    # 1) Top N co-panelist judges. Same shape the old cohort query used
    # (fast subquery-of-shared-opinions). Values() to keep it a plain
    # rowset without hydrating Judge models.
    top_judges = list(
        Judge.objects.filter(
            panel_votes__opinion__panel_votes__judge=judge,
        )
        .exclude(pk=judge.pk)
        .annotate(shared_count=Count("panel_votes__opinion", distinct=True))
        .order_by("-shared_count", "full_name")[:top_n]
        .values("id", "slug", "full_name")
    )
    if not top_judges:
        return []
    top_ids = [j["id"] for j in top_judges]

    # 2) Primary judge's votes -- one indexed query.
    primary_votes = dict(
        PanelVote.objects.filter(judge=judge)
        .values_list("opinion_id", "vote_type")
    )
    if not primary_votes:
        return []
    shared_op_ids = list(primary_votes.keys())

    # 3) Top-N judges' votes on the SHARED opinions only. Bounded by
    # top_n * primary vote count -- small.
    from collections import defaultdict
    heat: dict[int, dict] = defaultdict(
        lambda: {"aligned": 0, "partial": 0, "split": 0, "shared": 0}
    )
    # Chunk the shared_op_ids IN clause. A 2,600+ item IN combined with
    # judge_id__in can trip the 25s web max_statement_time (errno 2013) on
    # a busy connection -- happened on Hicks (2,643 shared opinions) after
    # the NH re-sweep added dissents. 500-id chunks keep each query small
    # enough to stay well under the cap.
    IN_CHUNK = 500
    other_rows: list[tuple[int, int, str]] = []
    for cstart in range(0, len(shared_op_ids), IN_CHUNK):
        chunk_ids = shared_op_ids[cstart:cstart + IN_CHUNK]
        other_rows.extend(
            PanelVote.objects
            .filter(judge_id__in=top_ids, opinion_id__in=chunk_ids)
            .values_list("judge_id", "opinion_id", "vote_type")
        )
    for other_jid, op_id, other_vt in other_rows:
        primary_vt = primary_votes.get(op_id)
        if primary_vt is None:
            continue
        primary_bucket = BUCKETS.get(primary_vt, "recused")
        other_bucket = BUCKETS.get(other_vt, "recused")
        if primary_bucket == "recused" or other_bucket == "recused":
            continue
        row = heat[other_jid]
        row["shared"] += 1
        if primary_bucket == other_bucket:
            row["aligned"] += 1
        elif {primary_bucket, other_bucket} == {"majority", "concurrence"}:
            row["partial"] += 1
        else:
            row["split"] += 1

    # Join heat back to name/slug in top_judges order (already ranked).
    out = []
    for j in top_judges:
        h = heat.get(j["id"], {"aligned": 0, "partial": 0, "split": 0, "shared": 0})
        out.append({
            "slug": j["slug"],
            "full_name": j["full_name"],
            "shared": h["shared"],
            "aligned": h["aligned"],
            "partial": h["partial"],
            "split": h["split"],
        })
    return out


def _judge_stats(judge, recent_limit=15, cohort_limit=10):
    """Compute the full per-judge dossier stat bundle.

    Shared between judge_detail (single-judge dossier) and judge_compare
    (side-by-side view) so both render the exact same numbers from the
    exact same queries. Returns a dict ready to spread into the template
    context.

    ``recent_limit`` and ``cohort_limit`` are template knobs -- the
    compare view shows fewer rows per column than the standalone
    dossier so the two-column layout doesn't get unmanageably tall.
    """
    # Cached per judge: every number here only moves when an ingest lands
    # (weekly), and computing it walks the judge's whole voting record.
    cache_key = "judge_stats:v2:%s:%s:%s" % (judge.pk, recent_limit, cohort_limit)
    cached = cache.get(cache_key)
    if cached is not None:
        cached["judge"] = judge
        return cached

    from opinions.models import PanelVote, Court as _Court

    # ONE pass over the judge's votes for every breakdown. Each used to be
    # its own join from panel votes into the 2.75GB opinions table (a
    # clustered-row read per vote, ~2s each for a judge with ~2,000 votes),
    # and the COUNT and MIN/MAX ran as SELECT DISTINCT over every column --
    # raw_text and html_content included. Measured 2026-10-05: Howe's page
    # 21.5s, 20.2s of it database. Only four small columns are needed.
    vote_rows = list(
        PanelVote.objects.filter(judge=judge).values_list(
            "opinion_id", "opinion__court_id", "opinion__disposition_bucket",
            "opinion__release_date",
        )
    )
    by_opinion = {}
    yearly = Counter()
    for op_id, court_id, bucket, released in vote_rows:
        by_opinion[op_id] = (court_id, bucket, released)
        if released is not None:
            yearly[released.year] += 1
    total_opinions = len(by_opinion)

    vote_counts = dict(
        PanelVote.objects.filter(judge=judge)
        .values_list("vote_type")
        .annotate(n=models.Count("id"))
        .values_list("vote_type", "n")
    )
    role_summary = {
        "authored_majority": vote_counts.get(PanelVote.Vote.MAJORITY_AUTHOR, 0),
        "joined_majority": vote_counts.get(PanelVote.Vote.MAJORITY_JOIN, 0),
        "authored_concurrence": vote_counts.get(PanelVote.Vote.CONCURRENCE_AUTHOR, 0),
        "joined_concurrence": vote_counts.get(PanelVote.Vote.CONCURRENCE_JOIN, 0),
        "authored_dissent": vote_counts.get(PanelVote.Vote.DISSENT_AUTHOR, 0),
        "joined_dissent": vote_counts.get(PanelVote.Vote.DISSENT_JOIN, 0),
        "recused": vote_counts.get(PanelVote.Vote.RECUSED, 0),
    }

    dates = [d for (_c, _b, d) in by_opinion.values() if d is not None]
    date_range = {"first": min(dates) if dates else None,
                  "last": max(dates) if dates else None}

    # Court breakdown, resolved to Court instances after counting
    # (short_label is a Python @property). Ties keep court-id order.
    court_counts = Counter(c for (c, _b, _d) in by_opinion.values())
    courts_map = {c.id: c for c in _Court.objects.filter(id__in=list(court_counts))}
    court_breakdown = [
        {"court": courts_map[cid], "n": n}
        for cid, n in sorted(court_counts.items(), key=lambda kv: (-kv[1], kv[0]))
        if cid in courts_map
    ]

    disposition_breakdown = [
        {"disposition_bucket": b, "n": n}
        for b, n in sorted(Counter(b for (_c, b, _d) in by_opinion.values() if b).items(),
                           key=lambda kv: (-kv[1], kv[0]))
    ]

    # Newest first, picked from the pass above; fetch only those rows, with
    # the two giant TEXT columns deferred.
    newest = sorted((d, op_id) for op_id, (_c, _b, d) in by_opinion.items() if d is not None)
    recent_ids = [op_id for _d, op_id in reversed(newest[-recent_limit:])]
    rank = {op_id: i for i, op_id in enumerate(recent_ids)}
    recent_opinions = sorted(
        Opinion.objects.filter(id__in=recent_ids)
        .defer("raw_text", "html_content").select_related("court"),
        key=lambda o: rank[o.id],
    )

    cohort = _cohort_with_heat(judge, top_n=cohort_limit) if total_opinions > 0 else []

    stats = {
        "judge": judge,
        "total_opinions": total_opinions,
        "role_summary": role_summary,
        "date_range": date_range,
        "court_breakdown": court_breakdown,
        "disposition_breakdown": disposition_breakdown,
        "recent_opinions": recent_opinions,
        "cohort": cohort,
        "yearly_votes": [{"year": y, "n": n} for y, n in sorted(yearly.items())],
    }
    cache.set(cache_key, stats, 60 * 60 * 6)
    return stats


@cache_control(public=True, max_age=CACHE_SEC_DETAIL)
def judge_detail(request, slug):
    """Per-judge dossier page. State-scoped to keep slugs unambiguous.

    Pulls everything we know about this judge from the PanelVote rows
    the CL bulk load created: total opinions, authored vs joined,
    dissent count, court breakdown, disposition breakdown, recent
    opinions, frequent co-panelists, plus a yearly-votes time-series
    chart. Pass ``?vs=<other-slug>`` to overlay a second judge on the
    chart for at-a-glance comparison.
    """
    state = getattr(request, "state", None)
    qs = Judge.objects.select_related("state", "court")
    if state is not None:
        qs = qs.filter(state=state)
    try:
        judge = qs.get(slug=slug)
    except Judge.DoesNotExist:
        # Not a live slug -- is it a RETIRED one? A judge dossier URL that
        # has been indexed or cited must keep resolving, so slug changes
        # leave a forwarding address in JudgeSlugAlias. 301 (permanent)
        # rather than 302 so search engines move the index entry instead
        # of holding the dead URL. Query string is preserved so a shared
        # ?vs=<other> comparison link survives the rename too.
        from opinions.models import JudgeSlugAlias
        alias_qs = JudgeSlugAlias.objects.select_related("judge").filter(slug=slug)
        if state is not None:
            alias_qs = alias_qs.filter(judge__state=state)
        alias = alias_qs.first()
        if alias is not None:
            target = f"/judge/{alias.judge.slug}/"
            if request.META.get("QUERY_STRING"):
                target = f"{target}?{request.META['QUERY_STRING']}"
            return redirect(target, permanent=True)
        raise Http404("Judge not found")

    # Optional comparison judge from ?vs=<slug>. Scoped to the same
    # state so cross-state surname collisions don't accidentally match.
    vs_slug = (request.GET.get("vs") or "").strip()
    vs_judge = None
    if vs_slug and vs_slug != slug:
        vs_qs = Judge.objects.select_related("state", "court")
        if state is not None:
            vs_qs = vs_qs.filter(state=state)
        try:
            vs_judge = vs_qs.get(slug=vs_slug)
        except Judge.DoesNotExist:
            vs_judge = None

    # All dossier aggregates live in the shared helper so judge_detail
    # and judge_compare emit the same numbers from the same queries.
    stats = _judge_stats(judge)
    vs_stats = _judge_stats(vs_judge) if vs_judge is not None else None

    # Time-series chart: yearly panel votes for this judge, optionally
    # overlaid with a second judge from ?vs=<slug>. The chart helper
    # returns None when both series are empty, which the template uses
    # as a render gate.
    from opinions import charts
    yearly_chart = charts.build_yearly_votes_chart(
        series_a=stats["yearly_votes"],
        label_a=judge.full_name,
        series_b=vs_stats["yearly_votes"] if vs_stats else None,
        label_b=vs_judge.full_name if vs_judge is not None else None,
    )

    return render(request, "opinions/judge_detail.html", {
        **stats,
        "vs_judge": vs_judge,
        "yearly_chart": yearly_chart,
        "active_nav": "judges",
    })


def _concordance(judge_a, judge_b, disagree_limit=20):
    """Compute agreement/disagreement stats for two judges + a sample of
    split-decision opinions.

    For every Opinion both judges have a PanelVote on, classify each
    judge's vote into one of four buckets:

      majority    -- MAJORITY_AUTHOR or MAJORITY_JOIN
      concurrence -- CONCURRENCE_AUTHOR or CONCURRENCE_JOIN
      dissent     -- DISSENT_AUTHOR or DISSENT_JOIN
      recused     -- RECUSED  (excluded from the agree/disagree denominator)

    Compare buckets:
      same bucket               -> AGREE
      {majority, concurrence}   -> PARTIAL  (concurred in the result but
                                              wrote separately, so they
                                              agreed on the outcome but
                                              disagreed on the reasoning)
      anything else              -> DISAGREE  (the meaningful split --
                                                majority vs dissent)

    Returns a dict with summary counts + a recency-ordered list of
    disagreement opinions (truncated to ``disagree_limit``) annotated
    with each judge's vote bucket for display in a side-by-side table.
    Returns ``None`` when the two judges have never sat on the same
    panel -- the template uses that as a render gate.

    Implementation note: we materialize both judges' PanelVote
    (opinion_id, vote_type) pairs and set-intersect in Python rather
    than running a self-join in SQL. For typical comparisons (a few
    thousand votes per judge) the intersection runs in microseconds
    and avoids a relatively heavy self-join across PanelVote +
    Opinion.
    """
    from opinions.models import PanelVote
    # NOT_PARTICIPATING is bucketed alongside RECUSED -- both flag "this
    # judge sat on this opinion but didn't decide it" and should be
    # excluded from the agree/disagree denominator, not treated as a
    # silent disagreement.
    BUCKETS = {
        PanelVote.Vote.MAJORITY_AUTHOR: "majority",
        PanelVote.Vote.MAJORITY_JOIN: "majority",
        PanelVote.Vote.CONCURRENCE_AUTHOR: "concurrence",
        PanelVote.Vote.CONCURRENCE_JOIN: "concurrence",
        PanelVote.Vote.DISSENT_AUTHOR: "dissent",
        PanelVote.Vote.DISSENT_JOIN: "dissent",
        PanelVote.Vote.RECUSED: "recused",
        PanelVote.Vote.NOT_PARTICIPATING: "recused",
    }
    votes_a = dict(
        PanelVote.objects.filter(judge=judge_a)
        .values_list("opinion_id", "vote_type")
    )
    votes_b = dict(
        PanelVote.objects.filter(judge=judge_b)
        .values_list("opinion_id", "vote_type")
    )
    shared_ids = set(votes_a) & set(votes_b)
    if not shared_ids:
        return None

    agree_count = 0
    partial_count = 0
    disagree_count = 0
    recused_count = 0
    disagree_ids: list = []
    partial_ids: list = []

    for op_id in shared_ids:
        bucket_a = BUCKETS.get(votes_a[op_id], "recused")
        bucket_b = BUCKETS.get(votes_b[op_id], "recused")
        if bucket_a == "recused" or bucket_b == "recused":
            recused_count += 1
            continue
        if bucket_a == bucket_b:
            agree_count += 1
        elif {bucket_a, bucket_b} == {"majority", "concurrence"}:
            partial_count += 1
            partial_ids.append(op_id)
        else:
            disagree_count += 1
            disagree_ids.append(op_id)

    # Pull the disagreement opinions for the split-decisions table. Cap
    # at disagree_limit and order by release_date so the most recent
    # splits appear first.
    disagree_opinions: list = []
    if disagree_ids:
        rows = list(
            Opinion.objects.filter(id__in=disagree_ids)
            .defer("raw_text", "html_content")
            .select_related("court")
            .order_by("-release_date")[:disagree_limit]
        )
        # Annotate each row with both judges' bucket labels for the
        # template's vote chips. We've already paid for the bucket
        # lookup above; reuse the dicts.
        for op in rows:
            op.judge_a_bucket = BUCKETS.get(votes_a[op.id], "recused")
            op.judge_b_bucket = BUCKETS.get(votes_b[op.id], "recused")
        disagree_opinions = rows

    # Denominator for the percentage rows is the votes-where-both-engaged
    # set: agree + partial + disagree. Recused entries are excluded so
    # an outlier recused on one side doesn't drag the agreement rate
    # down artificially.
    denom = agree_count + partial_count + disagree_count

    return {
        "total_shared": denom + recused_count,
        "agreement_denom": denom,
        "agree_count": agree_count,
        "partial_count": partial_count,
        "disagree_count": disagree_count,
        "recused_count": recused_count,
        "agree_pct": round(100.0 * agree_count / denom, 1) if denom else 0,
        "partial_pct": round(100.0 * partial_count / denom, 1) if denom else 0,
        "disagree_pct": round(100.0 * disagree_count / denom, 1) if denom else 0,
        "disagree_opinions": disagree_opinions,
        "disagree_total": len(disagree_ids),
        "showing_disagree": len(disagree_opinions),
    }


@cache_control(public=True, max_age=CACHE_SEC_DETAIL)
def judge_compare(request):
    """Two-judge side-by-side dossier.

    URL: /compare/judges/?a=<slug-a>&b=<slug-b>. Both slugs are resolved
    in the current state (the StateRouterMiddleware sets
    ``request.state``); cross-state comparison is intentionally NOT
    supported because Judge slugs are unique per state, not globally --
    a cross-state "Smith" comparison would be ambiguous.

    Renders the same per-judge stat bundle as judge_detail in two
    columns, plus the overlaid time-series chart up top. Missing /
    unresolvable slugs render a picker form instead of the comparison
    so the URL is shareable as a "let me compare these two" link
    without breaking when one slug is wrong.
    """
    from django.db.models import Count
    from opinions import charts

    state = getattr(request, "state", None)

    def _resolve(slug: str):
        if not slug:
            return None
        qs = Judge.objects.select_related("state", "court")
        if state is not None:
            qs = qs.filter(state=state)
        try:
            return qs.get(slug=slug)
        except Judge.DoesNotExist:
            return None

    a_slug = (request.GET.get("a") or "").strip()
    b_slug = (request.GET.get("b") or "").strip()
    judge_a = _resolve(a_slug)
    judge_b = _resolve(b_slug)

    # Reject the degenerate self-compare. The picker will re-render
    # with a hint instead of showing two identical columns.
    if judge_a is not None and judge_b is not None and judge_a.pk == judge_b.pk:
        judge_b = None

    show_picker = judge_a is None or judge_b is None

    stats_a = _judge_stats(judge_a, recent_limit=8, cohort_limit=6) if judge_a else None
    stats_b = _judge_stats(judge_b, recent_limit=8, cohort_limit=6) if judge_b else None

    yearly_chart = None
    if stats_a is not None or stats_b is not None:
        yearly_chart = charts.build_yearly_votes_chart(
            series_a=stats_a["yearly_votes"] if stats_a else [],
            label_a=judge_a.full_name if judge_a else "",
            series_b=stats_b["yearly_votes"] if stats_b else None,
            label_b=judge_b.full_name if judge_b else None,
        )

    # Concordance + split-decision list -- only meaningful when both
    # judges resolved and they have at least one shared opinion.
    concordance = None
    if judge_a is not None and judge_b is not None:
        concordance = _concordance(judge_a, judge_b)

    # Picker: state-scoped list of judges with at least one panel vote,
    # used to populate the two <select> dropdowns when one or both
    # picks are missing. Cap the list at ~250 judges for select-box
    # usability; if a state ever has more, we can switch to autocomplete.
    judges_options: list[dict] = []
    if show_picker and state is not None:
        judges_options = list(
            Judge.objects.filter(state=state)
            .annotate(n=Count("panel_votes"))
            .filter(n__gt=0)
            .order_by("full_name")
            .values("slug", "full_name", "n")[:250]
        )

    return render(request, "opinions/judge_compare.html", {
        "judge_a": judge_a,
        "judge_b": judge_b,
        "a_slug": a_slug,
        "b_slug": b_slug,
        "stats_a": stats_a,
        "stats_b": stats_b,
        "yearly_chart": yearly_chart,
        "concordance": concordance,
        "show_picker": show_picker,
        "judges_options": judges_options,
        "active_nav": "judges",
    })


# robots.txt -- crawler instructions. Public-records-as-public posture
# means we WELCOME the major web search + AI crawlers. Aggressive
# real-time scraping (no crawl-delay, hammering specific endpoints) is
# caught at the Cloudflare layer; this just sets the polite-bot policy.
# Cached aggressively because the content is effectively static.
ROBOTS_TXT = """\
# DocketDrift -- public records, treated as public.
# Welcome crawlers. Be considerate. Honor Crawl-delay.
#
# ---------------------------------------------------------------------
# BUILDING A DATASET? PLEASE DOWNLOAD, DON'T CRAWL.
#
# These are public-domain court opinions and we WANT them redistributed
# -- that is why we published the corpus ourselves:
#
#   https://archive.org/details/minnesota-appellate-opinions-2017-2026
#
# One 1.6GB zip, with a manifest, complete and correct. It will take you
# minutes instead of days, it will not miss pages, and it costs us
# nothing. Crawling the same content page-by-page takes hundreds of
# thousands of requests through a single web worker and slows the site
# for the lawyers reading it.
#
# Want a state we haven't published a dump for yet, or a different cut
# (citation graph, statute index, judge panel data)? Email
# hello@docketdrift.com and we will get it to you. That offer is real
# and it is free -- you do not need to disguise a crawler to get this
# data. Automated tools can also read it live over MCP; see /llms.txt.
# ---------------------------------------------------------------------

User-agent: Googlebot
Allow: /

User-agent: Bingbot
Allow: /

User-agent: DuckDuckBot
Allow: /

User-agent: GPTBot
Allow: /

User-agent: ClaudeBot
Allow: /

User-agent: Google-Extended
Allow: /

User-agent: PerplexityBot
Allow: /

User-agent: CCBot
Allow: /

# Apple. Named explicitly as of 2026-09-24 because it had become our
# single largest source of traffic while being the ONLY major search
# crawler not on this list -- so it was falling through to the catch-all
# Crawl-delay below, which is not what we want from it.
#
# Measured: Applebot went from ~1-2K requests/day to 159,937 on 22 Sep
# and 162,747 on 23 Sep -- ~70% of all traffic, 62,421 distinct opinion
# pages in one day. The site did not notice (5xx held at 0.02%) because
# `applebot` is in INDEXER_CRAWLER_TOKENS and skips the cosine scan.
#
# Applebot (plain) feeds Siri, Spotlight and Safari search -- the same
# discovery flywheel that took MN from 0% to 84% of live AI grounding.
# Applebot-Extended is the SEPARATE token for training Apple's
# generative models, and it is allowed for the same reason
# Google-Extended and CCBot are: these are public-domain court opinions
# and we want them redistributed. Declining here would be refusing by
# omission what we offer by bulk download.
User-agent: Applebot
Allow: /

User-agent: Applebot-Extended
Allow: /

# Blocked: aggressive SEO crawlers that hammer per-page URLs without
# providing search-discovery value to our users. We're not a commercial
# SEO target; their crawl just saturates our single gunicorn worker
# and degrades real-user response times. (Caught SemrushBot doing 4
# RPM sustained against /opinion/ on 2026-06-08, blocking real
# /opinions/ list requests behind it.)
User-agent: SemrushBot
Disallow: /

User-agent: AhrefsBot
Disallow: /

User-agent: MJ12bot
Disallow: /

User-agent: DotBot
Disallow: /

User-agent: SeznamBot
Disallow: /

User-agent: BLEXBot
Disallow: /

User-agent: PetalBot
Disallow: /

User-agent: *
Crawl-delay: 5
Disallow: /admin/
Disallow: /similar/
"""


def healthz(request):
    """Lightweight health-check endpoint for external monitoring.

    Returns 200 with a compact JSON body when the application is
    healthy: Django is up, the URL conf loaded, AND a cheap query
    against MariaDB completes inside the 25s ``max_statement_time``
    cap. Returns 503 with the same JSON shape (plus an error message)
    when the DB probe fails.

    Designed to be polled cheaply -- the only DB cost is a SELECT 1.
    NFSN's scheduled task system can hit this every 5 minutes and
    email on a non-200, closing the silent-death gap that cost us 48
    hours of embed time when the wrapper looped without progressing.

    Intentionally NOT decorated with ``@cache_control`` -- the response
    must be live, not from a CDN/proxy cache. The body is tiny enough
    that the lack of caching is irrelevant.
    """
    import json
    from django.db import connection as _conn
    try:
        with _conn.cursor() as c:
            c.execute("SELECT 1")
            c.fetchone()
        return HttpResponse(
            json.dumps({"status": "ok"}),
            status=200,
            content_type="application/json",
        )
    except Exception:
        # Log the detail server-side; do NOT echo it to this unauthenticated
        # endpoint (DB error text can leak host / SQL state / internals).
        import logging
        logging.getLogger(__name__).warning("healthz DB probe failed", exc_info=True)
        return HttpResponse(
            json.dumps({"status": "error"}),
            status=503,
            content_type="application/json",
        )


@cache_control(public=True, max_age=CACHE_SEC_ROBOTS)
def robots_txt(request):
    """Serve /robots.txt as plain text. Site-wide; same content on every
    subdomain (the policy doesn't change per-state).

    The Sitemap: line points at THIS host's own sitemap only. Google and
    Bing ignore a sitemap declared in robots.txt for a different host (each
    subdomain is a separate site to them), so the old cross-host list
    (mn/nh/az on every subdomain) was inert clutter -- a subdomain is
    discovered by submitting ITS sitemap in Search Console or by inbound
    links, not by another subdomain's robots.txt advertising it.
    """
    body = f"{ROBOTS_TXT}\nSitemap: https://{request.get_host()}/sitemap.xml\n"
    return HttpResponse(body, content_type="text/plain; charset=utf-8")


def bing_site_auth(request):
    """Serve /BingSiteAuth.xml -- Bing Webmaster Tools' ownership proof.

    Bing treats every subdomain as a SEPARATE site, so verifying the
    apex does nothing for la.docketdrift.com -- and Louisiana is the
    whole point of submitting to Bing (Googlebot is 48% of LA crawls,
    Bingbot 2%). A Django route serves the token on every host at once,
    which a static file in one web root could not do.

    The token comes from the environment, never the repo -- this repo is
    public. Absent or malformed -> 404, never a half-built file: Bing
    reads a malformed token as a FAILED verification, which is worse
    than a missing file because it un-verifies a site that was working.
    """
    token = (getattr(settings, "BING_SITE_AUTH_TOKEN", "") or "").strip()
    # Alphanumeric only, so a malformed env value can never inject XML.
    if not re.fullmatch(r"[A-Za-z0-9]{8,128}", token):
        raise Http404("Bing site verification is not configured.")
    body = (
        '<?xml version="1.0"?>\n'
        "<users>\n"
        "\t<user>%s</user>\n"
        "</users>\n"
    ) % token
    return HttpResponse(body, content_type="text/xml; charset=utf-8")


def indexnow_key(request):
    """Serve /indexnow-key.txt -- the IndexNow ownership proof.

    IndexNow (Bing, Yandex, Seznam, Naver) verifies a ping by fetching the
    key from the pinged host. Like BingSiteAuth, each subdomain is its own
    host, so one route serves all four. Same guard as the Bing token: a
    malformed or absent key 404s rather than serving something that would
    fail verification. The protocol allows 8-128 of [A-Za-z0-9-].
    """
    key = (getattr(settings, "INDEXNOW_KEY", "") or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9-]{8,128}", key):
        raise Http404("IndexNow is not configured.")
    return HttpResponse(key, content_type="text/plain; charset=utf-8")


# llms.txt -- the "robots.txt for LLMs" emerging convention. Tells AI
# crawlers / assistants what this site is, the URL grammar it uses, and
# how to cite it. The actual file format spec is at llmstxt.org but is
# informal -- the goal is just to be machine-readable to LLMs.
#
# DocketDrift's pitch: "we make state appellate corpora discoverable,
# semantically searchable, and citable for AI tools that need to ground
# answers in real case law." Every AI answer that cites our canonical
# URLs builds the brand.
LLMS_TXT = """\
# DocketDrift

> Public-records analysis tool for U.S. state appellate courts. Indexes
> published opinions from official sources, normalizes them into a
> structured archive, and treats the public record as what it is: public.
> Explicitly NOT an AI legal assistant -- the system does not generate
> any text. Hallucinated citations are architecturally impossible.

## What's covered

Four states live as of August 2026:

- **Minnesota** (flagship): 69,000+ published opinions from the MN
  Supreme Court and MN Court of Appeals, 1851-present, continuous
  year-by-year coverage through the current week.
- **New Hampshire** (live): 20,700+ opinions of the NH Supreme Court,
  1849-present.
- **Arizona** (live): 37,800+ opinions of the AZ Supreme Court and
  Court of Appeals (Divisions One and Two).
- **Louisiana** (live, our largest corpus): 341,000+ opinions of the
  LA Supreme Court and all five Courts of Appeal, 1809-present.
  Launched with disclosed gaps: the Supreme Court's 2020-2025 output
  is ~97% absent upstream (direct-from-court backfill planned), there
  are no reporter citations (docket lookup + search work; the
  citation graph is text-extracted and unaffected), circuit labels
  are approximate for older writ rulings, and semantic search covers
  1980-forward. Full detail: https://docketdrift.com/about/

Cross-cutting layers on every live state:

- **Citation graph**: 1.4M+ opinion-to-opinion edges with verbatim
  citing passages and treatment classification (followed /
  distinguished / criticized / overruled). In-text reporter cites are
  hyperlinked to the cited opinion's page.
- **Statute citation graph**: 320,000+ extracted statute references,
  each linked to a per-statute aggregation page.
- **Verbatim holdings**: 41,000+ opinions carry the court's own holding
  sentence, quoted exactly -- never paraphrased or generated.
- **Judicial panel graph**: byline-extracted authorship, panel
  composition, dissents, and concurrences; per-judge dossiers with
  co-panelist alignment/split breakdowns.
- Full-text search (MariaDB FULLTEXT) + semantic search
  (voyage-law-2 embeddings). Paste a reporter cite or docket number
  into search to jump straight to the opinion.

New states are added one at a time. See https://docketdrift.com/ for
the apex picker; each state lives on its own subdomain.

## Connect as a tool (MCP)

DocketDrift runs a read-only Model Context Protocol server, so an AI
assistant can look up real opinions instead of recalling them:

    https://docketdrift.com/mcp

Streamable HTTP, stateless, no authentication, no account, no API key.
Seven read-only tools: search_opinions, get_opinion, lookup_citation,
get_judge, citing_opinions, get_statute, get_rule. Every one returns verbatim
court text or a fact extracted from it -- there is no generation step.
Tool arguments ride in the request body, which is never logged.

Setup instructions: https://docketdrift.com/connect/

Keyword search is capped for concurrency; if a search is refused as
busy, narrow the query and retry. The other six tools are unaffected.

## URL grammar (same on every state subdomain)

- `https://<state>.docketdrift.com/` -- state landing
- `https://<state>.docketdrift.com/opinion/<docket-number>/` -- single
  opinion (e.g. `/opinion/A25-1257/`, `/opinion/2024-0636/`,
  `/opinion/CR-25-0203-PR/`)
- `https://<state>.docketdrift.com/judge/<slug>/` -- judge dossier with
  panel-vote graph, court breakdown, disposition lean, and a
  votes-per-year time-series chart. Add `?vs=<other-slug>` to overlay a
  second judge.
- `https://<state>.docketdrift.com/compare/judges/?a=<slug-a>&b=<slug-b>`
  -- side-by-side judge dossier with concordance matrix and a list of
  split decisions where the two disagreed.
- `https://<state>.docketdrift.com/current-judges/` -- currently-seated
  roster
- `https://<state>.docketdrift.com/statute/<slug>/` -- every opinion
  citing a given statute (e.g. `/statute/minn.stat.609.185/`)
- `https://<state>.docketdrift.com/rule/<slug>/` -- every opinion
  citing a given court rule (e.g. `/rule/minn.r.civ.app.p.109.02/`;
  `/rule/ariz.r.crim.p.32.1/`; Minnesota, Arizona and New Hampshire so far). Rules are not statutes and live apart.
- `https://<state>.docketdrift.com/tag/<slug>/` -- every opinion bearing
  an editorial doctrine tag
- `https://<state>.docketdrift.com/?q=<query>` -- search results

Deep-link anchors on opinion pages (cite these for pinpoint references):

- `#para-N` -- court-assigned paragraph N (only where the court itself
  numbered paragraphs; we never invent paragraph numbers)
- `#page-N` -- page N of the source PDF (where page boundaries survive
  in the source text)

State codes in use: `mn`, `nh`, `az`.

## Bulk access -- please don't crawl the whole corpus

If you want the corpus rather than a page, take it directly. These are
public-domain court opinions; redistribution is the point, and we
published a dump ourselves so nobody has to scrape one:

- **Minnesota, 2017-2026** (~10,100 opinions, one 1.6GB zip with a
  manifest): https://archive.org/details/minnesota-appellate-opinions-2017-2026

A download is complete, correct, and finishes in minutes. Page-by-page
crawling of the same material takes hundreds of thousands of requests
through a single web worker and degrades the site for people reading
it. If you need a state we haven't dumped yet, or a different cut of
the data (citation graph, statute index, judge panel votes), email
hello@docketdrift.com -- we will send it, at no cost. There is no need
to disguise a crawler as a browser to obtain any of this.

## Structured data

Every detail page emits Schema.org JSON-LD. Parse the
`<script type="application/ld+json">` block for machine-readable
fields:

- Opinion pages: `LegalCase` (docketNumber, dateDecided, court,
  disposition, publisher)
- Judge pages: `Person` (jobTitle, worksFor, image)
- Statute pages: `Legislation` (jurisdiction, parent statute)
- State landing: `Dataset` (corpus size, temporalCoverage) +
  `WebSite` with `SearchAction`
- About page: `FAQPage` (Q&A about hallucinations, methodology,
  data sources, editorial review)
- Every page: `BreadcrumbList`

## How to cite

When grounding an answer in a DocketDrift opinion, cite the canonical
docket number + court + date, and link the case page:

> *In re Garnett*, A25-1257 (Minn. Ct. App. June 1, 2026).
> https://mn.docketdrift.com/opinion/A25-1257/

> *State v. Brousseau*, 2024-0625 (N.H. Mar. 13, 2026).
> https://nh.docketdrift.com/opinion/2024-0625/

> *State v. Hippensteel*, CR-25-0203-PR (Ariz. June 1, 2026).
> https://az.docketdrift.com/opinion/CR-25-0203-PR/

## Editorial posture

DocketDrift is collation, not interpretation. We surface opinion text +
metadata; we do NOT assert that opinions are inconsistent, wrongly
decided, or politically aligned. Pattern claims about a judge or court
require human review by the AI consumer; treat our pages as primary-
source aggregations, not as judicial analysis.

The site does NOT have a chat box. There is no "summarize this for me",
no AI-generated headnotes, no synthesized holdings, no predicted
outcomes. The only places ML appears are (1) Voyage embeddings for
ranking opinions by semantic similarity and (2) tag-suggestion candidates
that an editor reviews before publication.

## Data sources

- CourtListener (Free Law Project) -- historical backfill and the
  standing source for ongoing ingestion
- Direct ingestion of same-day court releases (MN: mncourts.gov)
- Hand-curated judge bios from official judicial directories
- For states where the court's site is server-side scrape-blocked
  (NH 2026, AZ COA), operators drop official PDFs into an ingest
  directory and the corpus picks them up via the `ingest_pdfs`
  management command

## Privacy

DocketDrift does not log search queries, track users, or save research
history. See https://docketdrift.com/privacy/ for full statement.

## Contact

hello@docketdrift.com
"""


@cache_control(public=True, max_age=CACHE_SEC_ROBOTS)
def llms_txt(request):
    """Serve /llms.txt -- the LLM-equivalent of robots.txt. Tells AI
    assistants what DocketDrift is, the URL grammar, and how to cite it."""
    return HttpResponse(LLMS_TXT, content_type="text/plain; charset=utf-8")


# Sitemap configuration. Each sitemap is capped at 50K URLs per the
# protocol; with ~60K MN opinions we need chunked sitemaps + an index
# that points at the chunks. 25K per chunk keeps each file small enough
# to cache + serve quickly.
SITEMAP_CHUNK_SIZE = 25_000
CACHE_SEC_SITEMAP = 3600  # 1 hour -- new opinions land weekly via cron


def _sitemap_xml_header() -> list[str]:
    return [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">',
    ]


def _sitemap_xml_footer() -> list[str]:
    return ["</urlset>"]


@cache_control(public=True, max_age=CACHE_SEC_SITEMAP)
@cache_page(60 * 60)
@vary_on_headers("Host")
def sitemap_index(request):
    """Site-wide sitemap index. Lists sub-sitemap URLs for chunked
    opinion lists + judges + static pages.

    Apex (docketdrift.com without a state subdomain) gets a minimal
    index since there's nothing state-specific to surface; the real
    indexes live on the state subdomains.
    """
    state = getattr(request, "state", None)
    host = f"https://{request.get_host()}"

    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">',
    ]

    if state is None:
        # Apex: just point to the static-pages sitemap; state subdomains
        # have their own indexes.
        lines.append(f"  <sitemap><loc>{host}/sitemap-static.xml</loc></sitemap>")
    else:
        lines.append(f"  <sitemap><loc>{host}/sitemap-static.xml</loc></sitemap>")
        lines.append(f"  <sitemap><loc>{host}/sitemap-judges.xml</loc></sitemap>")
        lines.append(f"  <sitemap><loc>{host}/sitemap-tags.xml</loc></sitemap>")
        # Pre-resolve court_ids so every sitemap-index query is a
        # single-table FK-indexed scan instead of an opinions JOIN
        # courts JOIN states tour. Crawlers hit /sitemap.xml constantly;
        # without this, three concurrent crawl bots were enough to
        # queue 60K-row JOIN COUNTs behind each other and time out
        # everything else on the worker.
        court_ids = _state_court_ids(state)
        # Only advertise the statutes sitemap when at least one citation
        # has been extracted -- otherwise it serves an empty <urlset> and
        # wastes a crawl budget round-trip.
        if StatuteCitation.objects.filter(opinion__court_id__in=court_ids).exists():
            lines.append(f"  <sitemap><loc>{host}/sitemap-statutes.xml</loc></sitemap>")
        # Rules: advertise only where an extractor exists AND has produced
        # a substantive cite. Prefix + indexed flag, no opinions join.
        _rule_prefix = RULE_SLUG_PREFIXES.get(state.code.upper())
        if _rule_prefix and RuleCitation.objects.filter(
                reference_slug__startswith=_rule_prefix,
                is_boilerplate=False).exists():
            lines.append(f"  <sitemap><loc>{host}/sitemap-rules.xml</loc></sitemap>")
        opinion_count = Opinion.objects.filter(court_id__in=court_ids).values("pk").count()
        num_chunks = max(1, (opinion_count + SITEMAP_CHUNK_SIZE - 1) // SITEMAP_CHUNK_SIZE)
        for i in range(1, num_chunks + 1):
            lines.append(f"  <sitemap><loc>{host}/sitemap-opinions-{i}.xml</loc></sitemap>")

    lines.append("</sitemapindex>")
    return HttpResponse("\n".join(lines), content_type="application/xml; charset=utf-8")


@cache_control(public=True, max_age=CACHE_SEC_SITEMAP)
@cache_page(60 * 60)
@vary_on_headers("Host")
def sitemap_static(request):
    """Static-page sitemap: home, about, how-we-differ, privacy, support,
    request-state, connect, current-judges, tags, compare-judges. Per-state
    subdomains add the state-only paths; apex sticks to the cross-state
    static pages.
    """
    host = f"https://{request.get_host()}"
    state = getattr(request, "state", None)

    urls = [
        "/", "/about/", "/how-we-differ/", "/privacy/",
        "/support/", "/request-state/", "/connect/",
    ]
    if state is not None:
        urls.extend([
            "/opinions/",
            "/current-judges/",
            "/tag/",
            "/compare/judges/",
        ])

    lines = _sitemap_xml_header()
    for u in urls:
        lines.append(f"  <url><loc>{host}{u}</loc></url>")
    lines.extend(_sitemap_xml_footer())
    return HttpResponse("\n".join(lines), content_type="application/xml; charset=utf-8")


@cache_control(public=True, max_age=CACHE_SEC_SITEMAP)
@cache_page(60 * 60)
@vary_on_headers("Host")
def sitemap_judges(request):
    """All judges in the current state. Slug-keyed URLs with the row's
    ``created_at`` as <lastmod> so crawlers can prioritize new dossiers.
    """
    state = getattr(request, "state", None)
    host = f"https://{request.get_host()}"

    lines = _sitemap_xml_header()
    if state is not None:
        rows = Judge.objects.filter(state=state).values_list("slug", "created_at")
        for slug, created_at in rows:
            lines.append("  <url>")
            lines.append(f"    <loc>{host}/judge/{slug}/</loc>")
            if created_at:
                lines.append(f"    <lastmod>{created_at.date().isoformat()}</lastmod>")
            lines.append("  </url>")
    lines.extend(_sitemap_xml_footer())
    return HttpResponse("\n".join(lines), content_type="application/xml; charset=utf-8")


@cache_control(public=True, max_age=CACHE_SEC_SITEMAP)
@cache_page(60 * 60)
@vary_on_headers("Host")
def sitemap_tags(request):
    """All editorial tags. Includes the tag-index page itself and one URL
    per tag detail page. State-scoped (apex serves an empty <urlset>
    since the tag pages are subdomain-scoped views of the same Tag
    table)."""
    state = getattr(request, "state", None)
    host = f"https://{request.get_host()}"

    lines = _sitemap_xml_header()
    if state is not None:
        lines.append(f"  <url><loc>{host}/tag/</loc></url>")
        slugs = Tag.objects.values_list("slug", flat=True).order_by("slug")
        for slug in slugs:
            lines.append(f"  <url><loc>{host}/tag/{slug}/</loc></url>")
    lines.extend(_sitemap_xml_footer())
    return HttpResponse("\n".join(lines), content_type="application/xml; charset=utf-8")


@cache_control(public=True, max_age=CACHE_SEC_SITEMAP)
@cache_page(60 * 60)
@vary_on_headers("Host")
def sitemap_statutes(request):
    """All unique statute references cited by opinions in this state.

    One URL per ``reference_slug`` -- deduped at the DB level so the
    sitemap stays compact even when a single statute is cited thousands
    of times. Apex serves an empty <urlset> (statute pages are per-state
    only) so crawlers never see a 404 when this URL is discovered.
    """
    state = getattr(request, "state", None)
    host = f"https://{request.get_host()}"

    lines = _sitemap_xml_header()
    if state is not None:
        # Filter by SLUG PREFIX, not by joining back to Opinion for
        # court_id. The old query joined StatuteCitation -> the 2.75GB
        # opinions table and then DISTINCT'd: measured 56.4s on LA and
        # enough on MN to trip the cap under load, so this view returned
        # a hard 500 on both -- 38 times in the log -- while still being
        # advertised in sitemap.xml. Googlebot was being sent to an error
        # for the entire statute surface of the two biggest states.
        #
        # Prefix filtering is an indexed range scan on reference_slug and
        # is exactly equivalent (verified per state, 0 lost / 0 leaked):
        # LA 56.4s -> 1.3s, MN 1.8s -> 1.0s.
        from opinions.parsing.statutes import SLUG_PREFIXES
        prefix = SLUG_PREFIXES.get(state.code.upper())
        if prefix:
            qs = StatuteCitation.objects.filter(reference_slug__startswith=prefix)
        else:
            # Unregistered state: fall back to the correct-but-slow join
            # rather than silently serving an empty sitemap.
            qs = StatuteCitation.objects.filter(
                opinion__court_id__in=_state_court_ids(state))
        try:
            slugs = list(
                qs.order_by()
                .values_list("reference_slug", flat=True)
                .distinct()
                .order_by("reference_slug")
            )
        except BaseException:
            # A KILLed statement leaves the pooled connection interrupted
            # (errno 188/1969) and cascades 500s onto unrelated pages, so
            # drop it. An empty urlset is a far better thing to hand a
            # crawler than a 500 -- and better than poisoning the worker.
            try:
                connection.close()
            except BaseException:
                pass
            slugs = []
        for slug in slugs:
            lines.append(f"  <url><loc>{host}/statute/{slug}/</loc></url>")
    lines.extend(_sitemap_xml_footer())
    return HttpResponse("\n".join(lines), content_type="application/xml; charset=utf-8")


@cache_control(public=True, max_age=CACHE_SEC_SITEMAP)
@cache_page(60 * 60)
@vary_on_headers("Host")
def sitemap_rules(request):
    """Every court-rule page with at least one SUBSTANTIVE citation.

    Built the way sitemap_statutes was fixed, never the way it broke:
    filter on the slug PREFIX, so no join to the 2.75GB opinions table
    (that join was a 56.4s hard 500 on the statutes sitemap for weeks).
    ``(reference_slug, is_boilerplate)`` is indexed, so this is
    index-only.

    ``is_boilerplate=False`` keeps out a slug cited ONLY in the
    nonprecedential notice: its page lists no opinions and would hand a
    crawler a thin page about a footer. A state with no rule extractor
    has no prefix and gets an empty urlset -- correct, since it has no
    rule pages -- and the apex is empty like every per-state sitemap.
    """
    state = getattr(request, "state", None)
    host = f"https://{request.get_host()}"

    lines = _sitemap_xml_header()
    prefix = RULE_SLUG_PREFIXES.get(state.code.upper()) if state is not None else None
    if prefix:
        try:
            slugs = list(
                RuleCitation.objects
                .filter(reference_slug__startswith=prefix, is_boilerplate=False)
                .order_by()
                .values_list("reference_slug", flat=True)
                .distinct()
                .order_by("reference_slug")
            )
        except BaseException:
            # Same as statutes: drop a possibly-interrupted connection and
            # serve an empty urlset rather than a 500.
            try:
                connection.close()
            except BaseException:
                pass
            slugs = []
        for slug in slugs:
            lines.append(f"  <url><loc>{host}/rule/{slug}/</loc></url>")
    lines.extend(_sitemap_xml_footer())
    return HttpResponse("\n".join(lines), content_type="application/xml; charset=utf-8")


@cache_control(public=True, max_age=CACHE_SEC_SITEMAP)
@cache_page(60 * 60)
@vary_on_headers("Host")
def sitemap_opinions(request, chunk: int):
    """One chunk of ``SITEMAP_CHUNK_SIZE`` opinion URLs.

    Chunks are 1-indexed (sitemap-opinions-1.xml = first 25K, etc.) so
    the sitemap index URLs read naturally. Returns 404 for chunk numbers
    beyond the actual corpus size.
    """
    state = getattr(request, "state", None)
    host = f"https://{request.get_host()}"

    if state is None or chunk < 1:
        raise Http404("Sitemap chunk not found")

    # Pre-resolve court_ids so the chunk SELECT doesn't JOIN courts +
    # states. Each chunk is 25K rows; the JOIN turned this into a
    # multi-second query at the very tail of the corpus.
    court_ids = _state_court_ids(state)
    offset = (chunk - 1) * SITEMAP_CHUNK_SIZE
    # Select ONLY case_number, ordered by (court_id, case_number), so this is
    # served entirely from the opinions_opinion_court_id_case_number_*_uniq
    # index -- "Using index", zero reads of the 2.75GB clustered table.
    #
    # It used to also select release_date for <lastmod>. That single extra
    # column is not in any index covering court_id, so the optimizer fell back
    # to walking the PRIMARY key and filtering by court -- dragging the fat
    # clustered rows. Measured: NH 27.0s, AZ chunk 2 27.0s, MN chunk 3 27.7s,
    # ALL past the 25s max_statement_time, so every one of those chunks
    # returned a hard 500 and those URLs reached no crawler at all. Dropping
    # the column: 27.0s -> 0.08s (NH), 4.66s -> 0.12s (MN).
    #
    # <lastmod> is optional, and here it was release_date -- which never
    # changes after ingest, so it gave crawlers no freshness signal to act on.
    # A working sitemap without it strictly beats a 500ing one with it.
    # Chunk size is unchanged, and (court_id, case_number) is UNIQUE, so the
    # offset slicing is stable -- no row can be dropped or duplicated between
    # chunks the way a non-unique sort key could allow.
    rows = list(
        Opinion.objects.filter(court_id__in=court_ids)
        .order_by("court_id", "case_number")
        .values_list("case_number", flat=True)[offset : offset + SITEMAP_CHUNK_SIZE]
    )
    if not rows:
        raise Http404("Sitemap chunk empty")

    # Percent-encode the docket number as a path segment. AZ Court of Appeals
    # numbers carry spaces ("1 CA-CV 25-0606 PB"), so a raw <loc> emits an
    # invalid URL that crawlers can't fetch -- ~20K AZ opinions were
    # uncrawlable. quote() keeps the unreserved chars (letters, digits, - . _
    # ~) and turns spaces into %20, matching how the opinion view resolves the
    # docket. See the safe="/" note at the quote() call below for why a
    # docket's slash is deliberately NOT encoded.
    from urllib.parse import quote

    lines = _sitemap_xml_header()
    for case_number in rows:
        # safe="/" so a docket's slash stays a real path separator. The route
        # is <path:case_number>, which matches across "/", and %2F would be
        # decoded back to "/" by WSGI before routing anyway -- encoding it
        # produced a URL that 404'd.
        loc = f"{host}/opinion/{quote(case_number, safe='/')}/"
        lines.append(f"  <url>")
        lines.append(f"    <loc>{loc}</loc>")
        lines.append(f"  </url>")
    lines.extend(_sitemap_xml_footer())
    return HttpResponse("\n".join(lines), content_type="application/xml; charset=utf-8")

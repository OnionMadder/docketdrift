"""
CourtListener REST API v4 client.

Free Law Project's API for US court opinions -- DocketDrift's primary source
of opinion text + judge metadata. Free token; authenticated rate limit is
~125 requests/day, so deep historical backfill should use CourtListener's
bulk data dumps, not this client. This client is for incremental weekly
ingestion.

Docs: https://www.courtlistener.com/api/rest/v4/
"""
from __future__ import annotations

import datetime
import logging
import re
import time
from typing import Iterator, Optional
from urllib.parse import urljoin

import requests

logger = logging.getLogger(__name__)

BASE_URL = "https://www.courtlistener.com/api/rest/v4/"
DEFAULT_TIMEOUT = 60  # seconds (CL can be slow on FK-traversal filters)
USER_AGENT = "DocketDrift/0.1 (+https://docketdrift.com)"
DEFAULT_PAGE_SIZE = 50
MAX_RETRIES_ON_429 = 3
RETRY_AFTER_FALLBACK = 60  # seconds when Retry-After header is missing
# Longest Retry-After we will sleep through. CL answers volume with waits of
# 40 min to 20 h (measured 2026-09-26: 2,559s / 5,150s / 72,714s), and NFSN's
# ~10-minute wallclock cull kills a process mid-sleep with no log line -- so
# a long sleep never recovers, it just dies silently. Past this cap, raise at
# once: a loud failure the caller can report, and one a re-run can resume.
MAX_RETRY_AFTER_SECONDS = 600

# Network-level retry config (separate from 429): ReadTimeout /
# ConnectionError / SSL drops mid-request. CL occasionally stalls past
# the 60s socket read budget, especially during throttle. We retry the
# whole request a bounded number of times with a short cooldown.
MAX_RETRIES_ON_NETERR = 5
NETERR_BACKOFF_SECONDS = 30


class CourtListenerError(RuntimeError):
    """Raised when the API returns an error we can't recover from."""


class CourtListenerTransientError(CourtListenerError):
    """A failure that says nothing about the data: a rate limit or a network
    failure. Retrying later will succeed, so callers must never substitute a
    fallback value for it (2026-12-15: a rate-limited docket lookup stored an
    LA opinion under a synthetic ``CL-<id>`` docket number, which a
    ``--skip-existing`` catch-up would then never revisit).
    """


# /search/?type=o returns camelCase keys that differ from the /clusters/
# endpoint's snake_case. Normalize so the ingest layer sees one shape
# regardless of which endpoint we pull from. (Only the keys we actually
# read are mapped; the rest pass through unchanged.)
_SEARCH_KEY_MAP = {
    "caseName": "case_name",
    "caseNameFull": "case_name_full",
    "caseNameShort": "case_name_short",
    "dateFiled": "date_filed",
    "dateArgued": "date_argued",
    "docketNumber": "docket_number",
    "cluster_id": "id",
    "status": "precedential_status",
}


def _normalize_search_result(result: dict) -> dict:
    """Translate /search/?type=o camelCase keys to /clusters/ snake_case."""
    out = dict(result)
    for camel, snake in _SEARCH_KEY_MAP.items():
        if camel in out and snake not in out:
            out[snake] = out[camel]
    return out


# /clusters/ returns sub-opinions as hyperlinks
# ("https://.../api/rest/v4/opinions/12345/"), while the ingest layer reads
# ids out of cluster["opinions"] (the shape /search/ produced). Adapt rather
# than touch the consumer, so both endpoints stay interchangeable.
_OPINION_URL_ID_RE = re.compile(r"/opinions/(\d+)/?$")


def _normalize_cluster_result(result: dict) -> dict:
    """Give a /clusters/ record the ``opinions: [{"id": N}]`` shape."""
    out = dict(result)
    if "opinions" not in out:
        ids = []
        for ref in out.get("sub_opinions") or []:
            if isinstance(ref, dict) and ref.get("id") is not None:
                ids.append({"id": ref["id"]})
                continue
            if isinstance(ref, int):
                ids.append({"id": ref})
                continue
            m = _OPINION_URL_ID_RE.search(str(ref))
            if m:
                ids.append({"id": int(m.group(1))})
        out["opinions"] = ids
    return out


def _has_sane_date_filed(cluster: dict) -> bool:
    """Reject records dated in the future.

    CL carries genuinely bad filing dates -- arizctapp's newest cluster on
    2026-07-20 was stamped 2026-10-20, three months out. Ingesting one
    poisons every "newest opinion" display and silently defeats
    check_freshness, which asks how stale the newest opinion is: a
    future-dated row makes a dead pipeline look perfectly current. Drop
    them at the client boundary so no caller has to remember.

    A missing/unparseable date is allowed through -- that is the ingest
    layer's business, and dropping records for it would lose real opinions.
    """
    raw = cluster.get("date_filed")
    if not raw:
        return True
    try:
        filed = datetime.date.fromisoformat(str(raw)[:10])
    except ValueError:
        return True
    return filed <= datetime.date.today() + datetime.timedelta(days=1)


def resilient_sleep(seconds: float) -> None:
    """``time.sleep`` that survives NFSN's EINTR-driven KeyboardInterrupt.

    A long sleep in a background process on NFSN gets interrupted by a
    signal, which Python surfaces as ``KeyboardInterrupt`` -- the same
    trap CLAUDE.md documents for embed_opinions and extract_statutes
    ("use bare BaseException, NFSN's SSL socket raises KeyboardInterrupt
    on EINTR during long sleeps"). The CL client had never applied it to
    its OWN retry sleeps, so on 2026-08-19 a 2,075-second 429 backoff was
    interrupted and killed the entire LA catch-up run mid-cooldown.

    That mattered more than one run: CL hands out multi-minute (and, when
    annoyed, 40+ minute) Retry-After values, so the longer the throttle,
    the likelier the ingest dies -- exactly backwards from what you want.
    Every weekly cron-ingest task shares this path.

    Sleeps in short slices so an interrupt costs at most one slice, and
    tracks the deadline on the monotonic clock so absorbed interrupts
    can't extend or shorten the total wait. Only KeyboardInterrupt is
    absorbed; SIGTERM still terminates normally, so `kill` works.
    """
    deadline = time.monotonic() + max(0.0, seconds)
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return
        try:
            time.sleep(min(remaining, 30.0))
        except KeyboardInterrupt:
            logger.debug(
                "courtlistener: sleep interrupted (EINTR), %.0fs remaining",
                max(0.0, deadline - time.monotonic()),
            )
            continue


class CourtListenerClient:
    """Thin REST client. Token is passed in -- callers pull it from env."""

    def __init__(
        self,
        token: str,
        base_url: str = BASE_URL,
        session: Optional[requests.Session] = None,
        sleep_fn=resilient_sleep,
        max_retry_after: Optional[int] = MAX_RETRY_AFTER_SECONDS,
    ):
        if not token:
            raise ValueError(
                "CourtListener API token is required. "
                "Set COURTLISTENER_TOKEN in the environment."
            )
        self._token = token
        self._base_url = base_url
        self._sleep = sleep_fn
        # None = sleep through any Retry-After; only for a caller that is NOT
        # subject to the NFSN cull (e.g. a local run).
        self._max_retry_after = max_retry_after
        self._session = session or requests.Session()
        self._session.headers.update({
            "Authorization": f"Token {token}",
            "User-Agent": USER_AGENT,
            "Accept": "application/json",
        })

    # --- HTTP -----------------------------------------------------------------
    def _get(self, url_or_path: str, params: Optional[dict] = None) -> dict:
        """GET that handles absolute URLs (CL pagination ``next`` is a full URL)
        and honors 429 Retry-After with bounded retries."""
        if url_or_path.startswith("http://") or url_or_path.startswith("https://"):
            url = url_or_path
        else:
            url = urljoin(self._base_url, url_or_path.lstrip("/"))

        # Outer loop handles transport-level failures (ReadTimeout,
        # ConnectionError, SSL drops). CL occasionally stalls mid-response
        # past the 60s socket read budget, and the inner 429 retry can't
        # see those because they raise before the response object exists.
        # Without this outer retry, the management command sees an
        # unhandled requests.exceptions.ReadTimeout and aborts the whole
        # ingest -- which is exactly what killed three NH+AZ runs today.
        for net_attempt in range(MAX_RETRIES_ON_NETERR + 1):
            try:
                for attempt in range(MAX_RETRIES_ON_429 + 1):
                    response = self._session.get(
                        url, params=params or {}, timeout=DEFAULT_TIMEOUT
                    )
                    if response.status_code != 429:
                        response.raise_for_status()
                        return response.json()
                    if attempt >= MAX_RETRIES_ON_429:
                        raise CourtListenerTransientError(
                            f"Rate limited after {attempt} retries on {url}"
                        )
                    retry_after = response.headers.get("Retry-After")
                    try:
                        wait = int(retry_after) if retry_after else RETRY_AFTER_FALLBACK
                    except ValueError:
                        wait = RETRY_AFTER_FALLBACK
                    if (self._max_retry_after is not None
                            and wait > self._max_retry_after):
                        raise CourtListenerTransientError(
                            f"Rate limited on {url}: Retry-After {wait}s exceeds "
                            f"the {self._max_retry_after}s cap; not sleeping into "
                            f"the NFSN cull. Resume in ~{wait // 3600}h"
                            f"{(wait % 3600) // 60:02d}m."
                        )
                    logger.warning(
                        "courtlistener: 429 on %s, sleeping %ss (attempt %s/%s)",
                        url, wait, attempt + 1, MAX_RETRIES_ON_429,
                    )
                    self._sleep(wait)
                # Inner loop fell through without return -- shouldn't
                # happen given the explicit raise on exhausted retries.
                raise CourtListenerError("Unreachable inner retry loop exit")
            except requests.exceptions.RequestException as exc:
                # A 4xx (other than 429, handled above) is CL's answer about
                # the data -- e.g. a docket that does not exist. Retrying it
                # five times cannot change it, so fail at once, as a
                # PERMANENT error that callers may fall back on.
                status = getattr(getattr(exc, "response", None), "status_code", None)
                if status is not None and 400 <= status < 500:
                    raise CourtListenerError(
                        f"HTTP {status} on {url}: {exc}"
                    ) from exc
                # ReadTimeout / ConnectionError / SSL hiccup. Backoff
                # and retry. Final attempt raises through so the caller
                # sees a CourtListenerError, not an arbitrary
                # requests.* exception type.
                if net_attempt >= MAX_RETRIES_ON_NETERR:
                    raise CourtListenerTransientError(
                        f"Transport failure after {net_attempt} retries on {url}: "
                        f"{type(exc).__name__}: {exc}"
                    ) from exc
                logger.warning(
                    "courtlistener: %s on %s, backing off %ss (net attempt %s/%s)",
                    type(exc).__name__, url, NETERR_BACKOFF_SECONDS,
                    net_attempt + 1, MAX_RETRIES_ON_NETERR,
                )
                self._sleep(NETERR_BACKOFF_SECONDS)
                continue

        raise CourtListenerError("Unreachable retry loop exit")

    def _paginate(self, path: str, params: dict) -> Iterator[dict]:
        """Walk a paginated CL endpoint, yielding each ``results`` item.

        CL responses look like ``{count, next, previous, results}``. We follow
        ``next`` until null; the first request carries ``params``, follow-up
        requests use the full ``next`` URL (which already encodes them).
        """
        params = dict(params)
        params.setdefault("page_size", DEFAULT_PAGE_SIZE)
        url: Optional[str] = path
        first = True
        while url:
            page = self._get(url, params=params if first else None)
            first = False
            for item in page.get("results") or []:
                yield item
            url = page.get("next")

    # --- Endpoints ------------------------------------------------------------
    def fetch_court(self, court_id: str) -> dict:
        """Return raw metadata for ``court_id`` (e.g. 'minn', 'minnctapp')."""
        return self._get(f"courts/{court_id}/")

    def iter_clusters_for_court(
        self,
        court_id: str,
        since: Optional[str] = None,
        max_clusters: Optional[int] = None,
        until: Optional[str] = None,
    ) -> Iterator[dict]:
        """Yield opinion clusters for ``court_id``, newest first.

        A "cluster" groups all opinions for one decision (majority +
        concurrences + dissents). If ``since`` is provided (ISO 'YYYY-MM-DD')
        the result is filtered to ``date_filed__gte=since``. ``max_clusters``
        stops iteration early so a caller can bound an ingest run.

        Uses /clusters/, NOT /search/ -- this was the source of a ~90%
        silent under-ingestion across every state (found 2026-07-20).

        The previous implementation listed via ``/search/?type=o`` on the
        stated grounds that "/clusters/ doesn't whitelist `court` OR
        `docket__court` (both return 400 unknown_params)". That is no longer
        true on v4: ``docket__court`` filters fine. Meanwhile /search/ is
        Elasticsearch-backed and returns only a fraction of what exists --
        measured the same day, same court, same window:

            arizctapp since 2026-06-01:  /search/ 13   vs  /clusters/ 137
            minnctapp since 2026-06-01:  /search/  4   vs  /clusters/  37

        We had been ingesting roughly a tenth of published opinions. MN made
        it visible first only because its volume is high enough that the loss
        showed up as a stale newest-opinion date.

        If you ever consider reverting to /search/ for speed: re-run that
        count comparison first. The endpoint is not authoritative.
        """
        params = {
            "docket__court": court_id,
            "order_by": "-date_filed",
        }
        if since:
            params["date_filed__gte"] = since
        if until:
            params["date_filed__lte"] = until
        seen = 0
        for item in self._paginate("clusters/", params):
            item = _normalize_cluster_result(item)
            if not _has_sane_date_filed(item):
                continue
            yield item
            seen += 1
            if max_clusters is not None and seen >= max_clusters:
                return

    def fetch_docket(self, docket_id: str | int) -> dict:
        """Return a single docket record by ID.

        /clusters/ carries only ``docket_id`` and a ``docket`` hyperlink -- it
        does NOT denormalize ``docket_number``, which /search/ did. Without
        this lookup every cluster falls back to a synthetic "cl-<id>" case
        number, and that number is the site's URL key AND what docket search
        matches on, so the opinion becomes unreachable by its real docket.
        Callers should cache per run: one extra request per cluster is a real
        cost against CL's rate limiter.
        """
        return self._get(f"dockets/{docket_id}/")

    def fetch_cluster(self, cluster_id: str | int) -> dict:
        """Return a single opinion CLUSTER by ID.

        Distinct from ``fetch_opinion``: CL numbers clusters and opinions
        in separate id spaces. Our ``Opinion.courtlistener_id`` holds the
        CLUSTER id (matches the URL at ``/opinion/<id>/`` on the website),
        so any code that needs sub_opinions / download URLs must fetch
        the cluster first and then walk its ``sub_opinions`` list.
        """
        return self._get(f"clusters/{cluster_id}/")

    def fetch_opinion(self, opinion_id: str | int) -> dict:
        """Return a single opinion record by ID.

        Used to pull ``plain_text`` for opinions whose IDs come embedded in
        the ``opinions`` field of a ``/search/?type=o`` result. We prefer
        direct ID fetches over the cluster-scoped filter
        ``/opinions/?cluster=<id>`` because the latter is unreliably slow in
        v4 (multi-minute reads even with bounded result sets).
        """
        return self._get(f"opinions/{opinion_id}/")

    def fetch_person(self, person_id: str | int) -> dict:
        """Return raw CourtListener person (judge) metadata."""
        return self._get(f"people/{person_id}/")

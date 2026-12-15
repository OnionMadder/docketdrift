# DocketDrift — working backlog

Snapshot 2026-08-16. Prioritized. Each item says what it is, why it matters,
and roughly how big. "Onion" items need the member panel or are editorial.

**✅ FIXED 2026-12-15 — 11% of state landing loads took over 3s.** The
hourly `precompute_explore_tags` deleted each state's landing caches, then
spent ~2 min per state on tag counts before rebuilding them, so readers paid
a 3-10s rebuild (clustered at :30-:32); the 2h TTL had also let the AZ/MN
hero bands and the apex band expire. Now landing caches refresh in place in
the first ~25s of the run, TTL 24h (`c0f1d99`). During a full warm run, 1
of 80 landing probes went over 3s (NH 3.3s). **Confirm in a day or two:**
landing p95 from the access log should sit near the rest of the site.

**✅ FIXED 2026-12-15 — the explore-tags cloud was nearly empty** (0-3 of
20 tags per state; its FULLTEXT phrase counts timed out). Now sized from
stored `ExploreTagCount` totals (migration 0048, `count_explore_tags`,
extended every derive tick): AZ/LA/MN 19 tags, NH 18. Warm-up 602s -> 32s.
Counts are whole-word ("despoliation" is not "spoliation"); after editing
`EXPLORE_TAGS`, run `count_explore_tags --rebuild`.

**✅ FIXED 2026-12-15 — the derive tick was dead 2026-11-28 → 12-15.** A
hung run held its lockf lock in a process we can't see or kill; every tick
failed "Permission denied". Single-flight is now a 20-minute lease
(`.derive.lease`). The 141-opinion backlog was derived the same day. The
orphaned `.derive.lock` file is harmless and unused.

**✅ FIXED 2026-11-16 — the weekly cron died silently every run from
2026-10-17.** The derive phase added on 10-16 pushed `cron-ingest.sh` past
NFSN's ~10-min cull, so `.derive_cursor` sat at 489842 for a month (203
opinions with no statute/citation/holding/rule layers) and judge spans +
IndexNow never ran (all 80 judges with new votes stale). Derive now lives in
`scripts/derive_tick.sh`, called from `heartbeat.sh` every tick (3s no-op,
53s warm pass, + ~4.4 min weekly for LA's cold map); heartbeat alerts if no
pass succeeds for 48h. Also fixed: `extract_statutes`' banner count scanned
the whole state (255s on LA). Caught up: 222 rows derived, spans refreshed,
IndexNow pinged 750h. **Still unverified:** that the next weekly cron now
completes -- check that judge spans move after it, since its log is only in
the NFSN panel.

**★ OPEN 2026-10-01 — Internet Archive loose-PDF cleanup (third attempt, throttled).**
Item `minnesota-appellate-opinions-2017-2026` is FINE for users: the 1.63GB zip
verifies (HTTP 200, Content-Length 1,630,920,906) + manifest.csv + README.md.
The mess: **1,162 leftover loose PDFs** (mostly 2017-18 unpublished) whose OCR
derivatives are **12.5GB of the 14.7GB item**, plus 2,403 `history/` copies
(0.37GB, from the Aug 7-8 re-uploads; harmless). Delete passes on Aug 8-9 and
Sep 26 each stalled partway — every cascade delete queues ~2+ IA tasks and IA
refuses past `bucket_tasks_queued`. One stale red `derive.php` (Aug 11, rerun by
IA staff Aug 19, still red) is the OCR of these PDFs; expect it moot after.
**Now:** a local script (`scripts/ia_cleanup.py`, run from the Windows venv: `.venv/Scripts/python.exe -u scripts/ia_cleanup.py --apply`) deletes with
`cascade_delete` and BLOCKS while the item's queued+running tasks ≥ 60 instead
of retrying into the limit. Resumable — it re-reads the item each run. **Measured 2026-10-02: 440 of
1,162 actually gone, 722 still serve, 0 failures; ~19 PDFs/hour** (IA runs
~1 task at a time against the 60-task cap), so ~1.5-2 more days. The 5
`paused` tasks seen 10-01 cleared on their own.

**★ IA's FILE LISTING LAGS THE DELETES BY A DAY OR MORE — do not measure
progress from it.** `/metadata/<item>` still listed all 1,162 PDFs while 440
of them returned 404 on download (a Sep 26 delete only just left the
listing). That lag is likely why the Aug/Sep passes LOOKED like they failed.
Ground truth is a HEAD on `archive.org/download/<item>/<path>` for each
listed PDF (8 threads, ~5 min for all 1,162): 404 = gone. And since the
script builds its target list from the stale listing, a rerun re-sends
deletes for files already gone — harmless, but it inflates its "ok" count.
**Then:** run the script with `--sweep` for orphaned derivatives, confirm the
item is down to zip + manifest + README + IA system files, and delete this
entry. Do not re-upload anything to this item meanwhile.

**★ OPEN 2026-09-26b — finish the AZ/LA 2026 COA catch-up (CL penalty-boxed us).**
Done so far: +70 AZ Div One (Jun partial, Jul-Sep now match CL), derived
passes run (ids 489208-489277). STILL MISSING vs CL: AZ Apr ~63, May ~72,
Jun ~46; LA COA Jan ~11, Feb ~7, Mar ~13, Apr-Jul ~536, Aug ~86, Sep ~43.
Resume after CL's 72,714s Retry-After (issued 2026-09-26 ~23:05Z) clears:
`ingest_court arizctapp|lactapp --since 2026-01-01 --until 2026-09-26
--skip-existing` in `timeout 540` chunks, then assign_la_circuits --since
2026-01-01, extract_statutes/citations/holdings_text + resolve_judges from
the new top-of-PK id, backfill_judge_spans. **Resume STARTED 2026-09-28
~01:40Z** (penalty had cleared); new rows will have id > 489278.
**Cron fix APPLIED 2026-09-27 (`f8516af`):** no `set -e` (every step runs,
exit 1 at the end naming failures), CL client raises on Retry-After > 600s,
AZ/LA re-homing now runs in auto mode too. See CLAUDE.md 2026-09-26b.

**2026-09-26 session (full detail in CLAUDE.md's session block):** the
"why do complaints come from MN" question is answered — EXPOSURE (MN is
75% of real reads / 77% of live-AI fetches at 15% of the corpus), and
Google crawls the hosts wildly unequally (mn. 87,525 vs az. 187 in 3
months) because no page linked across subdomains. Shipped: cross-state
footer, IndexNow (chained into cron), **LA parallel cites 367,468 (TODO
#3 closed)**, MCP URL encoding fix. Then the judge layer: **weekly cron
never ran `resolve_judges` or the LA/AZ re-homing** (both chained now);
LA's seated benches had zero votes (no `appointment_date` on seeded
rows + surname twins + Third Circuit panel line never parsed → 0→100%);
~7,000 LA votes reattributed with sourced dates (`reassign_judge_votes`),
4 name-variant merges (merge now leaves a 301), AZ O'Neil/Morse byline
bugs fixed (0→43, 10→890 votes). Re-sweep DONE: 38,695 votes recovered, LA seated bench 39/60 → 59/60
rows with votes. Court-aware surname tiebreak shipped (Rachael D. Johnson 0→177, Marc E.
Johnson 254→660). Marcel is a REAL 1970s–80s judge (leak verdict retracted). Guidry row split
(Greg 19→113, John Michael →1,993; row named Edmond L. Guidry Jr., 967 votes;
34 stray votes on a surname-only row). Henry N. Brown Jr. row fixed — which
exposed 4,710 Second Circuit opinions misfiled on other circuits (re-homed by
docket shape; 2d Cir 10,548→15,258) and 91 LA judges homed on the wrong court
(set by vote majority; never for seated judges). **Open:** AZ Div One roster waits on the court; IA loose-PDF
delete (see the 2026-10-01 block above); `docs/CONTEXT_PRUNING_PLAN.md` in flight.

**2026-08-10→16 session (full detail in CLAUDE.md's session block):**
**PDF page anchors live** (`#page-N` from pypdf `\f`; AZ 50% modern coverage,
NH 2020s 98%; the rest is CL's upstream gap, not ours — pypdf paths fixed to
emit `\f` going forward). **LA Phase 8a–d DONE**: statutes 252K rows /
citations 1.54M edges (56%) / judges 1,437 rows + 74K votes / holdings 34.6K;
**8e embed IN FLIGHT** (overnight window, ~$100 measured, days not weeks after
the embed ORDER-BY fix — 100× fetch speedup); 8f tags blocked on 8e. **Judge
co-panelist heat chips shipped** (aligned/partial/split on every dossier) —
and the chips exposed that panel votes were ~100% MAJORITY_JOIN, so dissent/
concurrence extraction was built per-state (NH footer re-sweep, MN caption
lines, AZ byline prose + new CONCURRENCE_AUTHOR pass): NH 299 / MN 294+150 /
AZ 131+43, plus +14K recovered MN votes. Two regressions caught + fixed:
`_match_opinions` IN-list (25s KILL on every AZ/MN opinion page) and
`_cohort_with_heat` v1 (2013 on high-vote judges). New ops gotchas in
CLAUDE.md: rc=152/rc=137 wrapper deaths, `qs.iterator()` = client-side
buffering, `daemon(8)` vs `nohup`, cold-cache stampede after restart
(`precompute_explore_tags`), CL cluster-vs-opinion id spaces.

**2026-08-07→08 session (full detail in CLAUDE.md's session block):** search
concurrency cliff CLOSED (re-measured: 8 concurrent = 5.8s, was 183s);
cited-by 500 fixed (1,844 pages, was 49% of all 5xx); `merge_duplicate_opinions`
merged 605 dup pairs (−605 corpus, 4,465 inbound edges rescued); cl-`<id>`
resolved (CL empty upstream — 24 AZ from captions, MN/NH covered by
reporter_cite); tag-review hardened + a 20.6s FORCE-INDEX regression fixed;
MN early-2026 backfilled (519); **AZ judges rebuilt 247→194 + root extractor
fix + Court split into COA Div One/Two + 35-judge current bench seated across
3 courts** (from the courts' own rosters via the in-app browser); NH landing
re-pitched (free/private/verbatim) for the NH Legal Aid presentation; **MN
2017–2026 corpus PUBLISHED to archive.org** as a zip. New open items surfaced:
5xx-rate alerting (nothing watches it — cited-by 500'd for 12 days unseen),
same-court-second-decision drop at ingest (Tier 4), IA loose-PDF cleanup
finishing in a background pass.

**SEARCH IS FIXED (2026-08-05b).** The concurrency cliff was dead cosine scans
(MN/AZ needed 16-29s vs the 12s bound; every search burned 12 thread-seconds
for nothing). Slim embedding table + 10-yr windowed scans: MN search 13.3s →
1.7s live; 3 concurrent searches 1.3/1.3/2.3s (was 183s for two). Also closed:
QueryEmbedding stored every search query verbatim, contradicting the privacy
promise — dropped, replaced with a process-local cache. Detail in CLAUDE.md.

**What changed 2026-08-06** (detail in CLAUDE.md's session block): MN weekly
scraper rebuilt in manifest mode + success BEACONS wired into freshness_check
(a dead weekly now alerts in ~1 week, not 45 days; weekly forward-fills MN
Supreme too); `/report-error/` live + verified end-to-end (emailed, stored
nowhere; nav link on every page); every-state CL coverage audit committed
(`docs/cl_coverage_audit/` — 17 courts MN-shaped, LA Supreme the worst hole
in the country); Ko-fi "Launch Louisiana" $250 goal live, support page
matches; FLP replied — bridged to #1115, bundle staged at
`/home/private/handover/`, **WAITING, no nudge before ~2 weeks**; onioncore
design sweep — 30 rules, one accent grammar site-wide.

**FOUR BROKEN PAGE TYPES FOUND + FIXED 2026-08-06b — none of them by a
monitor.** A search-concurrency re-measurement (which came back clean) tripped
one crawler 500, and pulling that thread found: `cited-by` hard-500ing on
**1,844 pages for 12 days** (bare `.get()` on a docket, which isn't unique
after appeal — `_pick_opinion` existed since July but this view shipped later
and never got it); the same view dragging **1.4MB of `raw_text` per page** it
never rendered (intermittent errno 2013); **every state's sitemap having a
500ing chunk** — NH's ONLY chunk, AZ's chunk 2, MN's chunk 3, all ~27s past the
25s cap, because one `release_date` column for `<lastmod>` knocked the query off
the covering index (27.0s → 0.08s once dropped; `<lastmod>` was `release_date`,
which never changes, so it signalled nothing); and **117 AZ dockets containing a
slash** (`CV-24-0222-AP/EL`) that `<str:>` could not reverse, 500ing whole judge
pages. All fixed, verified, and now watched by the new 5xx monitor (Tier 4).
**The lesson worth keeping: all four were invisible to every existing check,
survived a full site audit, and were found only by reading the access log.
Data-freshness monitoring cannot see a page that doesn't render.**

Status baseline (pulled live 2026-08-06, post-AZ-sweep): **128,150 opinions**
(MN 69,292 / AZ 38,135 / NH 20,723). Citation graph **1,462,119 edges** —
605,353 from CourtListener's bulk map plus **856,766 text-extracted**
(MN 468,595 / AZ 313,120 / NH 75,051), of which 638,791 carry a context
quote and 5,188 a non-default treatment (was 0 in every state a week ago).
ALL THREE STATES now have the full citation story: bulk breadth + extracted
quotes/treatment. Parallel cites 180,652. Zero duplicated extracted pairs.

**MN 2017–2025 IS DONE.** Continuous coverage 2015–2025, every year ~970–1,435:
2015 1,435 · 2016 1,415 · 2017 1,350 · 2018 1,327 · 2019 1,431 · 2020 1,040 ·
2021 1,092 · 2022 971 · 2023 1,014 · 2024 1,161 · 2025 1,133; 2026 forward-
filled weekly. ~9,800 opinions rebuilt from the State Law Library archive.
(The 2026-08-05 finish: 2019 H2 + 2023 + 2024–2025 swept clean, 0 CAPTCHAs on
the final runs; two interleaved citation sweeps briefly DOUBLED 345,900
extracted pairs — deduped and verified to 0; a court typo had dated one
opinion 2101, fixed — future dates silently defeat check_freshness.)

**What changed on 2026-08-04** (full detail in CLAUDE.md):
- **MN 2017–2022 backfilled: ~5,900 opinions.** 2020/21/22 went 0 → ~1,000
  each; 2017 438 → 1,350; 2018 208 → 1,327; 2019 176 → 856.
- **41,318 case numbers normalized** — filename stems now 0 remaining, which
  is what made `ingest_pdfs` dedup correctly instead of duplicating years.
- **MN + AZ citation extractors built; NH widened.** NH went 71 → 75,051 edges.
- **ParallelCite loaded** — the single data gap that had been capping the
  citation graph in all three states.
- **eyecite settled with numbers**: installs fine on FreeBSD, measurably not
  worth deploying for graph coverage. See CLAUDE.md before reopening.

---

## ★ Discoverability — MN/AZ AI-grounding fix (SHIPPED 2026-07-25, now monitoring)

**Root cause of the MN=0% AI-grounding puzzle: MN wasn't in the search index.**
Live AI agents ground by web-search-then-fetch, so they can only reach pages
Google/Bing have indexed. Access-log cross-tab (opinion fetches):

| | MN | NH | AZ |
|---|---|---|---|
| Live AI | **0** | 102 | 0 |
| AI training crawlers | 56,674 | 5,787 | 13,795 |
| **Search engines** | **1** | **1,421** | 65 |
| Humans | 24,307 | 430 | 4,630 |

MN is crawled the most by training bots + humans, but Google had crawled it
**once**. The site is technically perfect (200s to Googlebot, robots allows,
sitemap advertised + well-formed) — a **discovery gap, not a bug**. NB: it
turned out **NONE** of the docketdrift domains were in Search Console — NH's
1,421 crawls were purely ORGANIC discovery; MN/AZ just never got that luck.

**Both halves of the fix are now DONE:**

- [x] **Server side — AZ sitemap was uncrawlable. FIXED.** ~20K AZ COA docket
  numbers carry spaces ("1 CA-CV 25-0606 PB"); the sitemap emitted them raw
  (invalid URLs). Now percent-encoded; canonical + og:url match; robots.txt
  advertises only the host's own sitemap. Verified: every sitemap URL (incl.
  the %20-encoded COA ones) resolves 200.
- [x] **Owner side — Search Console. DONE 2026-07-25.** Added `docketdrift.com`
  as a **Domain property** (one DNS TXT record at NFSN covers apex + all
  subdomains + future states), verified, and submitted the mn/nh/az sitemaps.

**First-crawl checkpoint (2026-07-27, ~2 days after submission) — SUBMISSION WORKED:**

Googlebot went 1 → **10,659 hits**. It fetched every sitemap incl. MN's deep
`sitemap-opinions-3.xml` (MN is the only state with a chunk 3), so MN's URLs
ARE discovered. Search Console Sitemaps confirms: **mn = Success, 44,383 pages
discovered; nh = Success, 112**. Googlebot opinion-page hits by state (resolved
via DB, not just format): **NH 7,654 / AZ 256 / MN 8.**

- NH dominates (Google already had organic authority there).
- **AZ is now crawled** (256, was ~65 total) — the %20 sitemap fix paid off.
- **MN = "Discovered, crawl-queued," not missed** — Google has the 44,383 URLs
  but hasn't allocated crawl budget to the cold 60K subdomain yet. Normal
  cold-start ramp; expect MN hits to climb over days–weeks.

**AZ sitemap showed "Couldn't fetch" in Search Console — STALE, not a real
bug.** External HTTPS fetch of `az.docketdrift.com/sitemap.xml` returns 200 +
valid sitemapindex; AZ opinion pages crawl fine (cert/DNS/content all good).
The tell: az's "Last read" was blank (Google's one fetch attempt on submission
day failed and it hadn't retried). **Cause: submitting during a heavy deploy
day** — 6–8 gunicorn restarts on 2026-07-25, and NFSN's front proxy serves a
stale 503 for a few minutes after each `signal-daemon gunicorn TERM`. Google's
az fetch landed in one of those windows; mn/nh got read at good moments. Fix:
re-submit the az sitemap (remove + re-add) to force a fresh fetch.

  **LESSON: never submit / re-submit sitemaps (or ping Google) right after a
  deploy.** Give gunicorn + the NFSN proxy several minutes to settle first, or
  the fetch can hit a stale-503 window and log a false "Couldn't fetch."

**Still monitoring (nothing to build — this is a wait):**

- [ ] Owner: **re-submit the az sitemap** in Search Console (it fetches clean
  now) so it flips to Success + ~38K discovered.
- [ ] **~1 week:** re-check the access log — MN Googlebot hits should climb
  from 8 as crawl budget ramps. Baseline: NH 7,654 / AZ 256 / MN 8.
- [ ] **~weeks:** re-run `ai_citation_profile` and compare to the baseline
  below. MN/AZ climbing = the whole thread (reporter cites + sitemap fix +
  Search Console) paid off.

  **BASELINE — `ai_citation_profile --days 30` on 2026-07-27** (2 days after
  submission, so essentially pre-fix; MN not yet indexed):
  - 123 live-AI fetches (chatgpt-user / claude-user / claude-web /
    perplexity-user), all 123 resolved to a real opinion (0 unmatched — URL
    scheme is clean).
  - By state: **NH 118 (96%) / AZ 5 (4%) / MN 0 (0%)**. MN still zero because
    it's discovered-but-crawl-queued, not indexed — can't surface here yet.
  - Substantive finding worth keeping: **AI reaches for foundational/historic
    law, not just recent** — 17% of fetches were 1930s NH, and the single
    most-fetched opinion is *Nashua Hospital Ass'n v. Gage* (1932) at 12×.
    Argument that the pre-1980 corpus + its historic-tier dispositions are
    disproportionately what AI grounds on, not a completeness nicety.
  - Disposition mix of what AI fetched: affirmed 41% / other 24% / mixed 16%.
    66% precedential.
- [ ] **ONION — verify + submit in Bing Webmaster Tools.** The ownership
  file is DONE and live: `/BingSiteAuth.xml` serves the token on all five
  hosts (2026-09-20), token in prod `.env` as `BING_SITE_AUTH_TOKEN`, never
  committed. **Bing treats every subdomain as a SEPARATE site**, so add
  `la.docketdrift.com` in its own right — verifying the apex does nothing
  for it, and LA is the entire reason for going to Bing. Each one is a
  one-click XML verification now. Faster alternative worth trying first:
  Bing's **Import from Google Search Console**, since GSC is already set up
  as a Domain property and the import carries verification across.
  Remaining after that: submit each sitemap.

  Original note:

  
  Upgraded from "optional" on 2026-09-19 because the crawl mix is now
  measured, and it is lopsided: on Louisiana, **Googlebot is 48% of crawls
  while Bingbot is 2%, OAI-SearchBot 5% and PerplexityBot 1%.** Google found
  LA on its own; nothing else did. One Bing submission reaches Bing,
  DuckDuckGo AND ChatGPT's search index. This is the single highest-ratio
  action left on LA discoverability — see the 2026-09-19 CLAUDE.md block,
  where two more elaborate theories about LA both turned out to be wrong.

---

## Tier 0 — clean up the working tree ✅ DONE 2026-07-24

The working tree is now clean and main is in sync with origin. What happened:

- [x] **Landmine neutralized.** Reverted `about.html`, `how_we_differ.html`,
  `apex.html` to HEAD. The parked rewrites asserted an LLM "summarized
  holdings" surface (naming Claude Haiku) in indexed schema.org JSON-LD —
  false for *extractive* holdings. The original "we do not generate text"
  posture is accurate and stronger, so revert was the fix, not a rewrite.
- [x] **Both parked features moved to a branch:**
  `parked/holdings-admin-and-citation-clustering` (pushed). Two commits:
  citation clustering ("How this document has been cited") and the LLM
  holdings admin + `extract_holdings` command. Recoverable per-file via
  cherry-pick. Nothing was deleted.
- [x] **Stale file deleted:** `session-brief.md`.
- [x] **Holdings panel link checked — NOT broken.** It targets the
  `how_we_differ` page generically (no fragment), by design. See below.

### Follow-ups this surfaced (not Tier 0)

- [x] **Citation clustering — SHIPPED NH-first 2026-07-25** ("How this document
  has been cited", verbatim citing passages, Scholar-style collapse). Verified
  rendering on State v. Rouleau. **Caveat / real bottleneck:** it has data on
  only ~41 NH opinions, because the OpinionCitation graph resolves only the
  neutral-cite era (2024+) — older cross-cites use "141 N.H. 271" / A.2d
  formats that don't match a reporter_cite. So the panel is correct but rare.
  The high-value follow-up isn't the panel, it's **improving citation
  resolution** (match N.H.-Reports + A.2d cite formats), which would light up
  BOTH this panel and the already-live cited-by graph.
- [~] **Holdings review admin — salvaged + de-LLM'd, then REVERTED 2026-07-25.**
  Brought the review surface onto main (dropped the LLM `extract_holdings`
  command; reframed all copy from "summarized/Haiku" to verbatim extraction).
  But validation caught two latent bugs (the parked code had never run): a bad
  `.only("court__state__id")` (State's PK is `code`) and — the blocker — the
  `exclude(holding_summary="")` + `order_by(-holding_extracted_at)` queries
  scan the whole 119K corpus (39K holdings, no supporting index) past the 25s
  cap, risking a pooled-connection poison. **To ship it needs an index
  migration on the 2.75GB opinions_opinion table** (e.g. index
  `holding_extracted_at`, filter on `isnull=False`) — a deliberate big-table
  migration, so it's reverted to safe for now. The de-LLM'd salvage is
  recoverable from the reverted commits (7498db0 + 324f9c5). Low urgency:
  verbatim holdings barely need review (no hallucination to catch).
- **`extract_holdings` LLM command: dropped** — not on main (lives only on the
  parked branch as history). The product stays extractive, ML in two places.
- [x] **`/how-we-differ/` extractive-holdings section — SHIPPED 2026-08-02**
  (`#holdings`, "The one panel that looks generated, and isn't"); the holdings
  panel link on opinion pages was repointed at `{% url ... %}#holdings` in the
  same session. Cleaned up a stale contradictory template comment 2026-08-08
  (opinion_detail.html:165 still said "NOT yet documented" months after the
  fact — CLAUDE.md was right, this item was a stale TODO).

## Court-level modeling — AZ divisions split (2026-08-07)

- [x] **`Court.division` added; AZ COA split into Division One / Two.** Decided
  while at 3 states so the model doesn't need repainting after growth. Court
  identity is now `(state, level, division)` — empty for single-court levels
  (any Supreme Court, MN's unified COA), populated for multi-panel systems
  (AZ Div 1/2; ready for CA's 6 districts, TX's 14 COA). `assign_az_divisions`
  (idempotent, dry-run default) made the combined `arizctapp` row Division One,
  created Division Two (`arizctapp-2`), and reassigned by docket prefix:
  **Div One 18,593 opinions / Div Two 5,717**, 37 genuinely-malformed dockets
  (0.15%) left on Div 1 and reported, never guessed. Judges re-homed to their
  majority division (10 → Div 2), with current Supreme justices who once sat on
  the COA (Cruz/Beene/Timmer/Montgomery) correctly EXCLUDED. The slim embedding
  table's `court_id` (part of its clustered key) was updated in lockstep — Div1
  18,575=18,575, Div2 5,717=5,717 in sync. Opinions stay ONE unified searchable
  corpus (court is a facet, not a fork); AZ state search still spans both.
  **Run `assign_az_divisions` after any AZ COA ingest** — the CL feed keyed on
  `arizctapp` lands new opinions on Div 1, and this re-homes the Div 2 ones.
- [x] **AZ sitting justices corrected (8→7).** Lopez seated as Vice Chief (new
  `Role.VICE_CHIEF_JUSTICE`); the 2 misflagged COA judges unseated; all 7 carry
  self-hosted photos + `bio_url` (now rendered as an "Official bio ↗" link on
  every judge card — it was in the DB but the template never output it).
  Sourced from azcourts.gov/MeettheJustices (Akamai-walled to server fetches;
  the in-app browser got through). Landing cache needed clearing to show 7.
- [x] **AZ judge roster 247 → 194** across two cleanup tiers + the root
  extractor fix (parenthetical-citation + non-name guards in `resolve_judges`,
  so leaks/junk don't recur). See below + CLAUDE.md.

## Tier 1 — editorial polish (the honest asterisks on the dashboard)

- [x] **AZ roster cleanup Tier 1 — DONE 2026-08-07 (247 -> 202).** Root of the
  "AZ has 2x the judges of MN/NH" mystery: three extraction defects, not real
  judges. `cleanup_az_judges` (one-shot, dry-run default, verified verdicts as
  explicit pk lists, name-checked + curated-metadata-guarded) actioned the
  high-confidence tier: **11 junk-token deletes** (And/Appel/Opinion/State/M
  /Silent/One/Hon/Ini/Judge/Trade), **24 cross-court citation-leak culls**
  (each a parenthetical `(Name, J., concurring)` cite to another court —
  Kozinski/9th, Dietzen/MN, Titone/NY, Sealia=Scalia, Ginsberg=Ginsburg…),
  **10 dist-1 OCR merges** into real rows (Údall/Udaljl→Udall,
  Donoprio/Donofrlo→Donofrio, Eockwood/Lockwoód→Lockwood, Bindes→Windes…).
  0 orphan votes after; survivors render. **The dry-run caught its own two
  false-positive directions before apply:** a naive "SURNAME, J., concurred"
  rule nearly culled the real 19th-c. Territorial justices (Tweed/Sloan/
  Stilwell/Pinney — bare panel signoffs, KEPT), and dist-2 "OCR" matching is
  noisy (Prade→LaPrade right, but Fink→King / Olson→Nelson / Arabian→Fabian
  wrong — Arabian's a *California* justice). The clean discriminator turned
  out to be **is-the-name-parenthetical** (citation) vs bare (panel signoff).
  **Left for the human roster pass (Tier 2/3):** the ~24 dist-2 candidates
  (per-row confirm), the Territorial justices' OCR clusters (Pinney/Pinnei/
  Pxnney/Pokteb → one Pinney), the Flórez/Florez/Floréz accent cluster, and
  byline-real surname-only rows that just need a full name (Vásquez 139,
  Staring 74, Sklar/Eppich 40, Brearcliffe 39).
  **ROOT CODE FIX — DONE 2026-08-07.** `_extract_generic_byline` now carries
  two name-agnostic guards: `_inside_open_paren` skips any footer/dissent match
  sitting inside an unclosed `(` (a `(Name, J., concurring)` citation, not a
  panel signoff — catches EVERY cross-court leak, not just the SCOTUS names the
  stoplist covered), and `_valid_surname`/`_NON_NAME_TOKENS` reject
  connective/role/party tokens + single letters (And/Appel/Opinion/State/M) at
  every capture point. Integration-tested on prod: the Tjoflat + Dietzen
  citation opinions now extract nothing; a real Vásquez byline and a bare
  Territorial Tweed signoff still extract. So leaks/junk no longer recur — a
  future `resolve_judges --state AZ` is safe. (Does NOT fix OCR-variant
  re-minting — inherent to bad scans; that stays a human-pass concern.)
- [x] **AZ phantom-author cull + DeConcini merge — DONE 2026-08-07.** The
  survey found the July cull left THREE stale citation-author leaks behind:
  **Connor / Souter / Burger** were recorded as the *author* of ~12 AZ
  opinions where the name only appears deep in the body as a SCOTUS citation
  (`(Souter, J., concurring)`, `Justice O'Connor observed…`). Root cause was
  narrow and confirmed: `oconnor` is stoplisted but the apostrophe-stripped
  `connor` isn't, `souter` is deliberately unstoplisted (to protect NH's real
  Souter), and the byline path never consulted the stoplist anyway. Verified
  all 18 votes are deep-body citations (offset 8k–80k, never a top byline),
  and — the key check — the CURRENT byline regex (post-July "of the Court"
  anchor) re-mints **zero** of them, so these were purely stale pre-fix rows
  and **culling needs no code guard**. Also merged **"Concini" (42 votes,
  1949–50 = Evo DeConcini's AZ Supreme tenure)** into the existing
  **"Evo Anton DeConcini"** row (a "De Concini" surname-split, distinct from
  the hyphenation dupes the July pass caught) → 46 votes, 0 collisions.
  AZ judges 251 → 247. DB-only, verified: 0 orphan votes, culled rows gone,
  DeConcini page 200.
- [~] **AZ judge roster cleanup — PREP PASS DONE 2026-07-25; ~30 admin rows
  left for Onion.** `resolve_judges --create-missing` minted 280 UNKNOWN AZ
  judges from bylines. It was NOT "forged garbage" — 162 were real judges named
  by surname only ("Mcmurdie"), 125 had full names, 38 were zero-vote roster
  orphans, plus a class of PDF hyphenation dupes ("Struck-meyer"). The
  automated prep (data-only, no code; all high-confidence, status left UNKNOWN
  so the human confirm still counts):
  - **30 names completed** to full form — each verified against a byline in an
    opinion that judge AUTHORED, or a single unambiguous zero-vote-roster
    surname match. Covers all the heavily-voted judges (McMurdie 1229, Williams
    711, Lopez 280, Gordon 136, ...). Technique: scan a judge's own opinions'
    bylines for "Judge <First ... Surname> delivered/authored"; also match
    surname-only rows to the roster's full-name rows (suffix-stripped for
    "... Jr").
  - **6 orphan roster rows deleted** (zero-vote dupes consumed by a completion);
    **8 hyphenation artifacts fixed** (Struck-meyer merged into Struckmeyer with
    votes reassigned; 7 de-hyphenated in place). 287 → 280 rows.
  - **LEFT for the admin sit-down** (`/admin/opinions/judge/`, AZ + UNKNOWN):
    confirm the 30 completed (names are right, just flip to reviewed); complete
    the ~3-4 mid-vote surname-only still missing a name (Struckmeyer 168, Prade
    126, Staring 74) + a long low-vote/historical tail; cull the ~32 zero-vote
    orphans.
- [~] **CL crack RAN 2026-07-27 (CL recovered) — and found a bigger bug.** A
  bounded dry-run (17 highest-vote surname-only judges, CL `/people/?name_last=`)
  completed 2 more real AZ Justices (`Struckmeyer` → **Fred C. Struckmeyer
  Jr.**, `Holohan` → **William A. Holohan**) — but the low-vote tail is
  **citation false-positives, not incomplete names**: CL matched `Scalia` →
  *Antonin Scalia*, and the ambiguous hits were `Brennan / Kennedy / Harlan /
  White / Thomas` — all **US Supreme Court** justices. `resolve_judges` minted
  them as AZ "judges" with panel votes because it grabbed cited-justice
  surnames out of the opinion TEXT, not just the panel byline. So the tail
  cleanup is **CULL, not complete**.
- [x] **Phantom-judge CULL DONE 2026-07-27.** Removed **29 citation
  false-positive judges** + their bogus panel votes — every one a SCOTUS
  justice surname (Scalia, Brennan, Rehnquist, Ginsburg, Sotomayor, Gorsuch,
  Kennedy, White, Thomas, Harlan, Marshall, Powell, ...). AZ 280→256, NH 69→64.
  **MN was clean (0)** — its roster was built with full names, so the extractor
  never orphaned cited surnames there. Cull signal used: surname matches a
  SCOTUS justice AND (distinctive name OR no full-name "Judge <First> Surname"
  author byline in any of the judge's opinions). NB the extractor had even
  given some (Scalia, Brennan) bogus MAJORITY_AUTHOR votes — mis-attributed
  authorship — so "never authored" alone was NOT a safe filter; the surname +
  byline test was.
- [x] **ROOT BUG FIXED 2026-07-27 — phantoms will no longer recur.** Two
  extractor sources, both closed in `resolve_judges.py`:
  (1) the AZ top-of-opinion byline block matched body descriptions of OTHER
  courts' opinions ("Justice Scalia authored a dissent, in which Justice Thomas
  joined") — now anchored to THIS court's own attribution ("...of the Court" /
  "the Court's opinion"; both real AZ phrasings, incl. McMurdie/Williams'
  possessive form). Verified: recovers all 9,158 real bylines, author unchanged
  on every shared match, drops only citation-shaped blocks.
  (2) the NH-style footer path ("SURNAME, JJ., concurred") is structurally
  IDENTICAL to a parenthetical SCOTUS-lineup citation — measured across the
  corpus, NOTHING structural separates them (verb form, position, last-match all
  fail; real AZ signoffs use the participle "concurring" too). Added
  `_CROSS_COURT_JUSTICES`, a 55-surname stoplist built by subtracting any SCOTUS
  surname that collides with a real MN/NH/AZ judge (protects genuine locals: NH's
  Souter — an actual NH justice before SCOTUS — plus AZ Miller/Stevens, MN
  Murphy). Applied ONLY to the weak footer path, never the corroborated byline
  block. Also culled one straggler (AZ "Alito", 2 votes) + added alito.
  **Residual (accepted):** surnames shared with a REAL local judge (stevens,
  souter) can't be stoplisted, so a cited Justice Stevens/Souter still inflates
  Henry S. Stevens / David Hackett Souter — inherent surname ambiguity, small +
  bounded. `resolve_judges --state AZ` is now safe to re-run once deployed.
  **VERIFIED at scale 2026-07-27:** re-ran `resolve_judges --state AZ
  --create-missing` over the full corpus (7 cull-safe chunks, `--max-runtime 35
  --id-batch 6000`) → **zero judges with a stoplisted surname minted**; AZ now
  271 judges / 29,742 panel votes, top surname-only rows all real (Lopez,
  Struckmeyer, Vásquez, Gordon, Prade, ...). Driver needed a retry-on-2013
  wrapper (shared DB drops the raw_text fetch connection intermittently, even
  off-window).
- [x] **PDF-hyphenation judge dupes MERGED 2026-07-27.** New idempotent command
  `merge_hyphenated_judges` (dry-run by default, `--apply` to commit): a
  hyphenated row is merged into its clean twin ONLY when de-hyphenating the
  surname matches another judge in the same state, so a genuine hyphenated name
  (`Muriel Jeannette Smith-Florez` — correctly left alone) is never touched.
  Votes reassigned with (opinion, judge)-collision dedup keeping the stronger
  vote type. Merged **8 AZ rows** (Struck-meyer, Holo-han, Decon-cini,
  Dono-frio, Eu-bank, Ge-sell, Mc-farland, Win-des) → AZ 271→263 judges, 59
  votes moved. Reusable for MN/NH.
- [x] **Residual same-judge dupes MERGED 2026-07-27.** New command
  `merge_duplicate_judges` (dry-run default, `--apply`) handles two classes per
  surname group, ONLY when the surname has a single unambiguous full name in the
  state: exact-name twins and bare-surname shadows both fold into the canonical
  full-name row. Cleaned **9 rows** — AZ 6 (Deconcini/Donofrio/Eubank/Mcfarland/
  Windes shadows + a duplicate William A. Holohan), MN 2 (duplicate Natalie
  Hudson + Renee Worke roster-vs-vote rows), NH 1 (a `Hantz\nmarconi` newline
  artifact). AZ 263→257, MN 124→122, NH 64→63. **Key safety fix:** merges carry
  editorial metadata FORWARD (bio/portrait/roster status/appointment/CL-id) and
  pick the metadata-rich row as survivor, so a seated bio row is never deleted
  in favor of a bare vote stub — Hudson's 2808-char bio + seated status kept,
  the 32 votes moved onto it. Shared merge machinery lives in
  `opinions/judge_merge.py` (used by both merge commands). Conflicting-first-name
  surname groups (genuinely different judges) are reported + skipped, never
  guessed.
- [x] **NH roster deep-clean 2026-07-27 (63→37 judges).** Fixing Hantz Marconi
  turned into a full NH roster audit that found four artifact classes, all now
  resolved: (1) **name/casing** — `Hantz marconi`→`Hantz Marconi`, role set
  ASSOCIATE_JUSTICE (she's a FORMER justice, correctly not on the 5-seat current
  roster: MacDonald/Gould/Will/Countway/Donovan); (2) **OCR corruptions** of
  prolific justices merged back by byline confirmation — `Hlcks/Iiicks/Iilcks`→
  Hicks, `Üalianis/Dallanis/Balianis/Daliants/Daljanis/Dallajntis/Dauianis`→
  Dalianis, `Dtjggan`→Duggan, `Brook`→Brock (recovered ~65 votes); (3)
  **citation/non-judge false-positives** deleted — `Tjoflat`(11th Cir),
  `Ripple`(7th Cir), `Geske`(WI), `Connor`(=O'Connor SCOTUS), `Gudas`(=NH clerk
  Timothy Gudas), `Affirmed`(disposition word), plus the `Clerk\n…`/`And …`
  footer-block artifacts; (4) **suffix-split dupes** — `Broderick`(1021v)→
  `John T. Broderick jr`, Horton/Thayer likewise. The suffix split exposed a
  `surname()` bug (it took the trailing "jr"/"3" as the surname) — FIXED in
  `opinions/judge_merge.py` to skip generational suffixes, and `_norm` now
  drops periods/commas so "Jr" == "Jr.". Re-running merge_duplicate_judges with
  the fix also recovered **432 AZ votes** from suffix-splits the first pass
  missed (Lopez→John R. Lopez IV, Gordon→Frank X. Gordon jr, Struckmeyer's three
  rows, Brammer, Patterson). **Remaining NH enrichment (optional, needs a
  source):** Hantz Marconi's first name — **CL verification FAILED 2026-07-27:
  she is NOT in CourtListener's people DB** (search `q=Hantz`/`q=Marconi` and
  filter `name_last=Hantz`/`Marconi` all returned 0; CL's people index is
  FJC/federal-heavy and doesn't carry this NH *state* justice — Souter is in it
  only because he reached SCOTUS). Left as the verified `Hantz Marconi`; a first
  name would need an authoritative non-CL source (NH Judicial Branch roster) and
  must NOT be fabricated. The mid-1900s 0-vote historical roster rows
  (Blandin/Lampron/Kenison/…) are real justices with no in-corpus opinions,
  left as-is.
- [x] **Holdings page-number artifacts.** ✅ DONE 2026-07-24. `holdings.py`
  now strips stray PDF page numbers verbatim-safely — the data showed ~half
  the flagged cases were *legitimate* numbers ("subdivision 6", "51 years"),
  so the fix defaults to KEEP and only drops a bare mid-sentence integer with
  no "real number" signal around it (proper noun / enum noun / month before;
  unit / plural / range after). Verified 10/10 stray removed, 21/21 legit
  preserved, re-extracted all 3 states. **Known limitation (deliberate):** a
  small tail of spurious numbers before a plural noun ("substantial 10
  rights") is left alone — indistinguishable from a real count ("5 factors"),
  and a wrong strip is worse than the noise.

## Tier 2 — automation (turn finished work autonomous)

All member-panel / logged-on — Onion registers, not scriptable by me. Both
scripts verified present + working on prod 2026-07-25 (freshness_check ran
clean, exit 0). NFSN emails a scheduled task's stdout/stderr to the account.

### NFSN scheduled tasks — Manage Site → Scheduled Tasks → Add

Copy-paste fields (Tag / Command / Schedule):

- [x] **`aicitations`** + **`freshnesscheck`** — Onion fixed both in the member
  panel 2026-08-04. Script verified working the same day:
  `freshness_check.sh` exits 0 and prints all three states fresh.

Registered + running: `embedtick`, `heartbeat`, `precomptags`, the five
`ingest*` CL jobs, plus the two above.

**The real 2026-08-04 finding — the alarm had NEVER fired.** The panel showed
`freshnesscheck` running `me/private/docketdrift/scripts/freshness_check.sh`,
still missing the leading `/ho`, months after that fix was recorded as done in
CLAUDE.md. "Last Run" was populated the whole time, because **a task that fails
instantly still records a Last Run** — so the panel looked healthy while the
staleness safety net for every per-state scraper was dead. Do not read
Last Run as evidence a task works; run its script by hand.

**Both scripts are mode `-rw-rw-r--`, NOT executable**, so any task command
must start with `/bin/sh`. Path alone is not enough.

**Two CLI gotchas worth keeping** (`nfsn` on prod, not just the member panel):
1. `nfsn set-cron` / `add-cron` **do NOT validate argument count** — a call
   with a missing command silently succeeds and creates a task. There is **no
   `delete-cron` verb**, so a mistake can only be undone in the member panel.
   Never probe these verbs to discover their signature.
2. `test-cron` rejects any tag containing a hyphen ("Tag must be alphanumeric"),
   so it **cannot see** the real tasks — `embed-tick`, `cron-ingest`,
   `ai-citations`, `freshness-check` all fail the existence check while running
   fine. A failed `test-cron` is NOT evidence a task is missing.

### Windows Task Scheduler (residential box, NOT NFSN)

- [x] **`run_mn_weekly.ps1`** — DONE. Verified registered 2026-08-03:
  `\DocketDrift MN COA weekly scraper` (Interactive only), alongside
  `\DocketDrift NH weekly scraper`. MN COA forward-fill is autonomous.

## ★ NEW 2026-08-25 — the hero band surfaced an undisclosed MN/AZ coverage trough

Building the landing hero band (opinions per year) made a pattern
visible that no existing check reports, on the flagship state's
homepage. **MN Court of Appeals by year, measured:**

| 1986 | 1989 | 1995 | 2001 | 2007 | 2013 | 2014 | 2015 | 2016 |
|---|---|---|---|---|---|---|---|---|
| 1,274 | 479 | 350 | 280 | 174 | **114** | 750 | 1,257 | 1,221 |

MN COA is a high-volume intermediate court; it did not decide 114 cases
in 2013 and 1,257 in 2015. That is **CourtListener coverage, not
caseload** — the same degradation already documented for 2017–2025
(which we rebuilt from the State Law Library archive), extending back
roughly 1989–2014 with a GOOD window at 2015–2016 in between. **AZ shows
the same shape** (rise from 1965 when its COA was created, trough
through the 2000s, step up ~2015), so this is a cross-state
characteristic of CL's historical unpublished-opinion coverage, not an
MN-specific bug.

- [ ] **Decide the disclosure.** `/about/` is not currently false — its
  MN section is scoped to "2015 through 2025" — but the band now invites
  the question, and "silence reads as completeness" is this project's
  own standard. Onion's call on wording; do NOT invent a percentage
  we haven't measured against a control.
- [ ] **Size the real gap** before any backfill: pick 2–3 control years,
  compare our count against the court's own published totals (the MN
  archive lists by year), and only then decide whether an archive sweep
  of 1989–2014 is worth ~25 years of attended browser time.
- [ ] **Worth adding to the FLP thread (#1115)** — it materially widens
  the report from "2020–2023 hole" to "MN COA coverage is degraded
  across ~1989–2014 AND 2017–present, with a good 2015–2016 window."

## ★ OPENED 2026-09-17 → 19 — small, specific, each with its evidence

- [x] **Check whether CL carries PARALLEL cites for Louisiana.** ✅ DONE
  2026-09-26 (367,468 loaded; this box was never ticked). **Re-measured
  2026-12-15** on a 6,000-opinion LA sample: extracted edges resolve at
  **official `La.` 93.8% / So. 96.4% / `La. Ann.` 67.3%**. CL's
  **2026-09-30** citations export exists (07/08/10/11 still 404) and was
  loaded: only **158 reporter cites + 3 parallel cites** were new.
  Recent years stay empty upstream, not on our side: every 2023-25 MN/AZ/LA
  opinion carries a CL id, yet reporter-cite coverage reads MN 2024 4% /
  2025 0%, AZ 2024 10%, LA 2024-26 0%. They fill on their own when CL
  gets West's cites; re-check the next export (filter recipe:
  `/home/tmp/filter_cites.sh`, ~2 min on NFSN). Original note follows. LA had
  **zero** `ParallelCite` rows (MN 89,731 / AZ 56,790 / NH 33,522 / LA 0).
  CLAUDE.md blamed that on "CL has none for LA, permanent upstream gap" and
  **that reason is false** — 317,223 LA reporter cites came out of CL's own
  export on 2026-09-19. The real cause is that `load_parallel_cites` has
  never been run for LA. Whether the export holds *multiple* cites per LA
  cluster is unverified, and it is one cheap pass to find out. Payoff is
  known: when parallel cites landed for AZ, official `Ariz.` citation
  resolution went **0% → 93%**, and NH's citation graph went 71 → 75,051
  edges. Same shape both times — a number that reads as missing data
  pointing at a loader two layers away.
- [ ] **AZ Division One roster — confirm the bench with the court.**
  Found 2026-09-21 while writing the thank-you note for the portraits.
  **Andrew W. Gould was seated as ACTIVE though he left the bench
  2021-04-01** — fixed, Division One now seats 18 — but **David B.
  Gass, Paul J. McMurdie and Henry S. Stevens sit at `UNKNOWN` while
  voting in 2026**, and McMurdie has no portrait. Deliberately NOT
  inferred from press releases: Tracy Randall (HR Manager, Division
  One) offered to review how the judges are presented, so the email
  asks her to confirm the list. Detector worth reusing: **a seated
  judge should have voted recently** — exactly one ACTIVE row was
  stale against ~2 months for everyone else. `audit_judges` has no
  such check; add it.
- [ ] **AZ Division Two judge portraits — two short.** Christopher J. O'Neil
  and Michael F. Kelly, at `appeals2.az.gov` (a different office from Div
  One). **Use the method that actually worked**: Division One's HR office
  compiled and sent seven official headshots when Onion emailed and asked.
  Three months of Akamai-blocked scraping closed by one email — ask like a
  correspondent, not a scraper. Court-supplied images get a
  `Judge.photo_credit`; scraped ones deliberately do not.
- [ ] **Official statute-source URLs for NH / AZ / LA.** The "Read the
  statute on revisor.mn.gov" link is MN-gated, because it used to render on
  all four states with a citation rebuilt in MN's grammar (`A.R.S. 13-1103`
  → "section 13.1103"). **No link is the honest state until each state's
  official source is actually mapped** — a guessed URL is the same bug in a
  new costume.
- [ ] **Composite `(court_id, disposition_bucket)` index.** Still the real
  fix for the filtered `/opinions/` count; the paginator's self-bound
  fallback stops the 500 but a cold filtered page still pays ~5s. This is a
  deliberate 2.75GB migration wanting a quiet window and an explicit
  decision — `ALGORITHM=INPLACE, LOCK=NONE` builds by sort and IS killable,
  unlike the `ADD VECTOR INDEX` disaster. **Keep the bound even after the
  index lands**; the next unindexed filter arrives at the same place.
- [ ] **Two untracked scratch files on prod** from earlier sessions:
  `_dd2.py`, `_regress_caption.py`. Harmless, but an untracked file in the
  repo root is what silently blocked a `git pull` for days on 2026-09-09.

---

## ★ statute BOILERPLATE — DONE 2026-09-21 (migration 0045)

`Minn. Stat. § 480A.08, subd. 3` was the **#1 most-cited MN statute at
7,436** — 3.2x section 645.16, the statutory-construction canons — and
it is the unpublished-opinion notice rather than a statute anyone
argued. Same trap as `Minn. R. Civ. App. P. 136.01, subd. 1(c)`; same
treatment, deliberately copied rather than reinvented.

- [x] **Migration 0045 + the per-occurrence text gate + re-sweep +
      disclosure — SHIPPED.** `StatuteCitation.is_boilerplate`, flagged
      on text evidence in the preceding 260 chars, rows KEPT, excluded
      from counts on `statute_detail`, the MCP `get_statute` tool and
      the `corpus_insights` leaderboard, with the excluded total
      disclosed on all three. 7 new `SimpleTestCase` tests.

**Two things the measurement changed, neither of them in the plan
above** (detail in the CLAUDE.md session block):

1. **It is MN-only and it is ONE statute — established by SHAPE, not by
   rank.** Ranking every slug by what fraction of its occurrences sit in
   the first 400 characters puts 480A.08 at **96.6%**, the next MN entry
   at 73.8%, the one after at 36.2%. AZ/NH/LA top out at 55.8% and those
   are offense and post-conviction statutes named in the opening
   sentence — a court applying a statute. Checking the top-12 by volume,
   which is what the plan implied, would only ever find boilerplate that
   is already #1; a notice cited 400 times sits at rank ~20 and is
   invisible to it. **Do not turn this into a per-state boilerplate
   vocabulary** — there is nothing to put in it.
2. **The cue must stay NARROW, and that is now a test.** It fires on
   95.5% of a 400-occurrence random sample, and none of the 18 misses
   sit in the head; every one read by hand is a court citing 480A.08 for
   the proposition that unpublished opinions are not precedential.
   Widening it to "unpublished" or "not precedential" flags all of them.

**Ops lesson, paid for in rows:** a `--force` chunk killed without
printing its resume trailer leaves the window SHORT — it deletes each
opinion's rows before the batched insert flushes. One culled chunk cost
**880 MN rows**, restored by re-running the same window. A chunk driver
must RETRY the same cursor on a missing trailer, never just stop and
never advance. Also: size a sweep by opinions-scanned (~51/s), not by
id-advance — MN ids are dense at the low end, which made a ~40-chunk
job look like a 200-chunk one.

---

## ★ RULE CITATIONS — LAYER BUILT 2026-09-20 (0 → 54,361); UI REMAINS

Model + migration 0044 + `parsing/rules_mn.py` + `extract_rules` + 27
tests are DONE and swept for MN. **54,361 cites / 18,229 opinions.**
Detail in the 2026-09-20 CLAUDE.md block.

Remaining, in order:
- [x] **`/rule/<reference>/` page — DONE 2026-09-20.** Live and verified
      on all eight branches in-process (normal, roll-up, subdivision,
      admin, boilerplate-only, redirect, 404) plus live HTTPS. The
      136.01 page reads "A further 5,930 appearances ... are the
      standard notice that an opinion is nonprecedential, not a court
      relying on the rule" — disclosed, not hidden. Original spec kept
      below for its rationale:
- [~] Mirror `statute_detail` including
      its hard-won bits: subdivision roll-up (the trailing `.` is
      load-bearing), ONE folded fetch rather than three range scans,
      and a lead that never reconstructs a citation. MUST exclude
      `is_boilerplate` rows from counts, or 136.01 reads as the
      most-cited rule in Minnesota at 4.5x the real #1.
- [x] **Bare-number search routing — DONE 2026-10-15 (`ada7c20`).** Collisions get a choices page (52.01 = Civ. P. 1,178 / Civ. App. P. 5 / Juv. Prot. P. 2 / Stat. 1), never a pick by volume. Note: 109.02 also lives in Gen. Prac., so it shows a choice too. `109.02` to the rule page (4 rule
      cites, 0 statute). Only 83 of 1,782 rule numbers collide with a
      statute section; for those DISAMBIGUATE rather than pick the
      bigger number — the wrong body of law is the original bug report
      restated.
- [x] **MCP `get_rule` tool — DONE 2026-10-15**, and have `search_opinions` point at it
      the way it already points at `get_statute`. A false match is
      worse for an agent than for a human.
- [x] **`/sitemap-rules.xml` — DONE 2026-10-15 (3,225 URLs on MN)**, filtering on the `minn.r.` slug prefix
      (`parsing/rules.py:SLUG_PREFIXES`) — never a join to the 2.75GB
      opinions table, which is what made the statutes sitemap 500.
- [x] **NH / AZ / LA rule vocabularies — MEASURED 2026-10-15.** Loose
      capture (anchor, rank what follows) on ~1,200 random post-1990
      opinions per state, then a ~2,500-opinion shape test. Probes are
      `/home/tmp/rule_probe.py`, `rule_shape.py`, `rule_admin.py`.

      **Size — opinions citing any court rule (loose):** AZ **75%**,
      NH **56%** (incl. the Rule 22 notice, ~15%), LA **7%**. Build
      order follows: **AZ, then NH; LA is small** and mostly notices,
      discipline and writ procedure.

      **AZ vocabulary** (opinions per 1,214): Ariz. R. Crim. P. ~250
      across `Ariz. R. Crim. P.` / `Ariz. R.Crim. P.` / `Ariz.R.Crim.P.`
      / "Arizona Rule of Criminal Procedure"; **`ARCAP` 147 — an
      acronym, no "Ariz. R." anchor at all** (plus `Ariz. R. Civ. App.
      P.` 22 and its long form 38: one body, two names); Civ. P. ~180;
      Evid. ~110; `Ariz. R.P. Juv. Ct.` 29; `Ariz. R. Sup. Ct.` 24;
      `Ariz. R.P. Spec. Act.` 24; `Ariz. R. Fam. Law P.` 15. Admin
      code `A.A.C. R9-10-...` 2%. Also cites as `Ariz. R. Civ. P., 16
      A.R.S.` -- the `16 A.R.S.` is the volume, NOT a statute. **Bare
      `Rule 32` / `Rule 60(b)` is in 462 opinions** -- the bare tier
      matters more here than in MN.
      **CORRECTION 2026-10-16 -- AZ DOES have a notice, and this entry
      first said "none found."** "NOTICE: NOT FOR OFFICIAL PUBLICATION.
      UNDER ARIZONA RULE OF THE SUPREME COURT 111(c), THIS DECISION IS
      NOT PRECEDENTIAL" heads every memorandum decision. The shape test
      missed it because its pattern was case-sensitive and the notice is
      in capitals; it surfaced only when the built extractor put Sup.
      Ct. at 742 cites against 72 in the probe -- a number too big to be
      plausible. Gate is cue AND first 600 chars (1,453/1,487 sit there;
      the cue alone also fires on 9 genuine cites). `ARCAP 21` (82% in
      the last 800 chars) is the court awarding costs conditional on
      compliance -- a recurrence like `12-2101(A)`, counted.

      **NH vocabulary:** `Sup. Ct. R.` 300 / 1,219 (also `SUP. CT. R.`,
      "Supreme Court Rule"); `N.H. R. Ev.` 91 + "Rule of Evidence" 81
      + `N.H. R. EV.`; `Super. Ct. R.` / "Superior Court Rule" ~100
      (also `Super. Ct. Civ. R.`); `Fam. Div. R.` 30; `Dist. Div. R.`
      19; `N.H. R. Prof. Conduct`. Admin rules `N.H. Admin. R(ules).,
      Env-Ws 386.58` in 4% -- an agency PREFIX before the number, keep
      them a separate set as MN does. **Trap: `N.H.H.R. Jour.` is the
      House Journal, not a rule.**
      **NH notice: "NOTICE: This opinion is subject to motions for
      rehearing under Rule 22 ..." -- 100% in the first 400 chars, 15%
      of opinions.** Flag it per occurrence, exactly as 136.01.
      **DECIDED 2026-10-16 (Onion): COUNT it.** `Sup. Ct. R. 20(2)` ("has determined to resolve
      the case by way of this order. See Sup. Ct. R. 20(2)", 68% head,
      ~6%) -- a recital of HOW the case was decided. Flag or count?

      **LA vocabulary:** Uniform Rules--Courts of Appeal `Rule 2-12.4`
      etc. (dash/em-dash/`\x97`/`` separators all seen); Supreme
      Court `Rule XIX` (discipline), `Rule X § 5` (writ timeliness),
      `La. Dist. Ct. R. 9.14`; Rules of Professional Conduct. `La. R.S.`
      is the statute layer -- the dominant "R." here and NOT a rule.
      **LA notice: "This opinion is NOT DESIGNATED FOR PUBLICATION.
      Uniform Rules--Courts of Appeal, Rule 2-16.3." -- 100% in the
      last 800 chars.** Flag it (cue on the tail, not the head -- the
      MN cue window looks BEFORE the cite; here the cue precedes it too).
      **DECIDED 2026-10-16 (Onion): FLAG it.** `Rule IV, Part 2, § 3` -- the "J., not on panel"
      footnote. A note about panel composition, not the court relying
      on a rule. Flag or count?
- [x] **`rules_az.py` — BUILT + SWEPT + LIVE 2026-10-16.** 49,848 cites
      / 16,504 AZ opinions; 8,920 flagged as the 111(c) notice. 600-
      opinion re-extraction check: 0 mismatches, 0 duplicate rows. The
      first version missed three shapes, all found by listing anchors it
      did NOT extract: number-first ("Rule 18.4(b) of the Arizona Rules
      of Criminal Procedure"), a ("Rule") alias, and a whole set
      (Protective Order P.). Known limits, disclosed here: the 1956
      Rules of Criminal Procedure (numbered into the 400s, 174 cites,
      mostly 1960s-70s) share slugs with the modern rules, so a 1956
      Rule 20 and a modern Rule 20 land on one page -- the statute
      layer has the same edition blind spot; and a court's own misnamed
      set ("Arizona Rule of Criminal Procedure 404(B)") is transcribed,
      not corrected.
- [ ] **ROSTER PROBE 2026-10-16 (report only, nothing moved)** --
      `/home/tmp/roster_probe_now.py` (run with PYTHONPATH set), output in
      `/home/tmp/roster_now.txt`:
      1. **LA 3rd/4th/5th Circuits: entire seated benches silent since
         ~March 2026 (5th since Oct 2025); 3rd Cir 22 opinions in 12
         months.** Coverage, not attribution: the LA COA CL catch-up
         (top of this file) never finished. Fix = AWAY_PLAN task 6, then
         re-run the probe. Until then /current-judges/ reads those benches
         as inactive.
      2. **MN: Kirk, Reilly, Halbrooks, Cleary, Chutich voting in 2026 at
         status UNKNOWN** -- retired judges serving by appointment. Set
         RETIRED (Onion: roster edit).
      3. **AZ: John Pelander ACTIVE but not seated** (designated retired
         justice). Status inconsistent (Onion).
      4. **LA 2nd Cir: surname-only rows Thompson / Stephens / Cox /
         Robinson hold 2026 votes**; Thompson's likely belong to Jefferson
         R. Thompson (who reads silent). Vote move -> Onion's approval.
- [x] **AZ bare STATUTE numbers route — DONE 2026-10-16** (`86c40da`).
- [x] **AZ statute v2 grammar — SWEPT + LIVE 2026-10-16.** 115,435 ->
      **171,653 rows (+49%)**; opinions with a statute cite 20,494 ->
      **24,036** (3,542 opinions were invisible to the statute graph).
      A.R.S. 12-341 467 -> 919, 13-4033 55 -> 429. 0 mismatches / 600, 0
      duplicates; the truncation phantom `ars.25-40` is gone.
- [x] **Weekly cron derived NOTHING but judges — FIXED 2026-10-16**
      (`1af94ca`): newest 200 AZ/LA opinions had 0 statute/citation/
      holding rows. Cron now derives from `.derive_cursor` (seeded 489842);
      one-time catch-up from pk 460000 DONE 2026-10-16: newest-200 now MN
      176/200/162, AZ 173/191/19, LA 50/84/5 (statutes/citations/holdings;
      LA's newest are ~all First Circuit, which runs low in 2025 too).
      LA citations needed `--map-cache` (the ~5.5-min map build ate every
      run's budget); now in the cron too. 51 LA opinions re-homed to their
      circuits by the routine assign_la_circuits step. After the next weekly run,
      CHECK the cursor advanced and the log says "derive cursor advanced".
- [x] **5xx check on heartbeat — DONE 2026-10-16** (`error_rate_tick.sh`,
      transition-alerting, all four paths tested).
- [ ] ~~**AZ bare STATUTE numbers don't route**~~ (`13-1105` text-searches,
      8.4s). `statutes_az.py` has no `bare_slug_candidates` hook; MN's is
      the template. Pre-existing, found while verifying the rule routing.
- [x] **LA rules — BUILT + SWEPT + LIVE 2026-10-16.** 22,411 cites / 15,366
      opinions; 4,550 notices flagged (2-16.3 1,573; Rule IV Part 2 1,322;
      clerk delivery certificate 2-16.4 + 4-6 1,653 -- that third one is
      NOT one of Onion's calls, see AWAY_PLAN "Waiting for Onion"). 0
      mismatches / 600, 0 duplicates. Top: S. Ct. Rule X § 5 (writ
      timeliness) 1,961; URCA 2-12.4 (abandoned assignments) 1,767.
- [x] **NH rules — BUILT + SWEPT + LIVE 2026-10-16.** 8,488 cites / 3,578
      opinions; Rule 22 rehearing notice never extracted (bare "Rule 22").
- [x] **MN Evid. 1101/1002 truncation FIXED + re-swept** (242 wrong rows on
      `minn.r.evid.110` / `.100` -> 0). MN 54,361 -> 54,436.

---

## ★ NEXT — court RULE citations (new 2026-09-17, sized and decided)

**384 of 400 sampled MN opinions cite a `Minn. R.` rule — 929 cites — and we
extract ZERO of them.** This is the largest structured-data gap in the product
and it is what a citation search most often means in appellate practice: a
researcher's blocked query this session was `109.02`, i.e. **Minn. R. Civ.
App. P. 109.02** (in forma pauperis on appeal), which our statute layer
correctly does not and cannot answer.

Why it matters beyond coverage: the FULLTEXT index physically cannot find a
rule number (InnoDB splits `109.02` at the period and drops `02` under
`innodb_ft_min_token_size = 3`), and phrase-quoting costs 33–58s against a 12s
bound. **Structured extraction is the only path to answering these queries at
all** — see the 2026-09-17 CLAUDE.md block for the full measurement.

**Storage decision already made: a NEW `RuleCitation` table.** NOT a reuse of
`StatuteCitation` with a rule-shaped slug — that would be materially cheaper
(it would inherit statute pages, the sitemap, search routing and the MCP
`get_statute` tool for free) but it would render court rules on pages labeled
"statute" and inside an MCP tool described as "statute". Mislabeling the
record is the same class of error as calling extraction "summarized".

Vocabulary is already frequency-ranked against real text (the documented
method — measure before writing the regex):

| count | form |
|---|---|
| 529 | `Minn. R. Civ. App. P.` |
| 209 | `Minn. R. Civ. P.` |
| 113 | `Minn. R. Crim. P.` |
|  35 | bare `Minn. R.` |
|  15 | `Minn. R. Juv. Prot. P.` |
|  11 | `Minn. R. Prof. Conduct` |
|   6 | `Minn. R. Gen. Prac.` |
|   6 | `Minn. R. Juv. Delinq. P.` |

Real variants that MUST be handled (each observed live, not hypothesized):
`Minn. R. Civ. App. P 109.02` (no period after P), `Minn. R. Crim P.`,
`Minn. R. Civ. App. Proc.`, `Minn. R. App. P.`. Plus **36 distinct bare
`Rule N.NN` forms** in the sample (`Rule 60.02` 41×, `Rule 12.08` 11×) — a
bare `Rule` reference is only resolvable from the surrounding opinion's
context, so treat it as a separate, later tier rather than guessing a body.

Build shape (mirrors `extract_statutes`): `opinions/parsing/rules_mn.py` +
a state-keyed dispatcher + migration + `extract_rules` command with
`--min-id`/`--max-runtime` and the `resume with:  --min-id N` trailer +
per-rule pages + search routing + an MCP `get_rule` tool. Then the same
exercise for NH/AZ/LA, where the identical blind spot almost certainly
exists and has never been measured.

**Do NOT auto-map a rule number to a statute slug** to get this working
sooner. `minn.stat.109.02` currently has 0 rows and must stay that way —
chapter 109 is a real Minnesota statute chapter, so a rule cite filed there
would be a fabricated statute citation.

## Tier 3 — coverage (bigger builds)

- [ ] **MCP server — put DocketDrift inside Claude as a tool** (NEW
  2026-08-17; supersedes ROADMAP Phase 21 "public read API" — MCP is the
  modern shape of that feature). Context that motivates it: the 2026-08-17
  AI-traffic readout showed ChatGPT-User at ~100 live fetches/day and
  OAI-SearchBot/PerplexityBot actively indexing us, while Anthropic's
  agents are absent (1 claude-user fetch, 0 Claude-SearchBot) — their
  search stack discovers slowly and there is no submission console. The
  crawler path to Claude is passive-only; the ACTIVE path is a connector.
  A read-only MCP server makes DocketDrift a tool any Claude Desktop /
  Claude Code / API user can attach — and the product pitch is exactly
  MCP-shaped: "ground legal answers in verbatim official text;
  hallucinated citations architecturally impossible."

  **v1 scope (read-only, no auth):**
  - `search_opinions(query, state, court?, year_range?)` — the existing
    POST search path (keyword + semantic), returning docket/title/date/
    court + canonical URL per hit
  - `get_opinion(docket, state)` — full text + metadata + citation
    treatment summary; the `_pick_opinion` sibling logic applies
  - `lookup_citation(cite)` — reporter-cite / docket paste-through
  - `get_judge(slug, state)` — dossier stats (role summary, alignment/
    split cohort, disposition lean)
  - `citing_opinions(docket, state)` — inbound edges w/ treatment +
    verbatim citing passages
  - `get_statute(slug, state)` — opinions citing a statute

  **Constraints (product posture, non-negotiable):**
  - Read-only, no accounts, no per-user state. MCP queries are exactly
    the research trail the privacy promise protects: process in memory,
    never log, never persist. The Privacy page must gain an MCP section
    saying so BEFORE launch, not after.
  - No generation anywhere — the server returns verbatim text +
    structured metadata only, same as the site.
  - Serve from the existing gunicorn app (a `/mcp` streamable-HTTP
    endpoint) — no second daemon on NFSN. Rate-limit generously but
    cap concurrent semantic searches (single-worker reality).
  - Cost estimate before build: semantic search per MCP call hits the
    same Voyage-embed + cosine path as the site; verify the process-
    local query-embedding cache is enough at expected volumes.

  **GATE 1 of 3 CLEARED 2026-08-26 — privacy section SHIPPED.** /privacy/
  now carries a "Connecting DocketDrift to an AI assistant" section (six
  read-only tools, arguments ride the body the access log never records,
  stateless/no accounts, and the honest caveat that the assistant's
  operator sees the conversation even though we keep no record).
  Writing it surfaced two things worth keeping:
  - **A false claim, now corrected.** The page said "Nothing about your
    visit is sent to any other company." Semantic search POSTs the query
    text to Voyage to embed it, so that was untrue as written. The page
    now names the Voyage hop outright plus what is NOT sent (request
    originates from our server, so the vendor never sees the user; no
    identifier attached because none exists). **Third overstatement of
    this class** after goatcounter and eyecite — all three found while
    doing unrelated work, none by an audit.
  - **A latent query leak, closed.** `semantic.get_query_embedding`
    logged the query verbatim on a Voyage failure ("embed failed for
    %r") — one timeout would write a research query to disk, the exact
    artifact the QueryEmbedding drop existed to prevent. Verified 0
    occurrences on prod (nothing leaked); now logs length + error.
  **GATE 2 of 3 CLEARED 2026-08-26 — load test RUN, and it found a real
  problem.** Measured on the server against internal gunicorn:

  | | result |
  |---|---|
  | get_opinion / lookup_citation / get_judge / citing_opinions | 3-17ms |
  | search_opinions, narrow query | 0.9s |
  | search_opinions, common term (NH) | **~10s** |
  | 4 / 8 / 16 concurrent, mixed | clean; site landing 0.02s |
  | **32 concurrent, mixed** | median 7.0s, **LA landing 0.02s -> 6.3s** |

  No 5xx and no poisoned connections at any level, so the failure mode
  is **starvation, not corruption**: /mcp shares one gunicorn worker (8
  threads) with the public site, and a busy connector takes the website
  down with it. Unacceptable once a connector directory points traffic
  at us.
  **Fixed:** an in-process semaphore caps concurrent `search_opinions`
  (default 3, `settings.MCP_SEARCH_CONCURRENCY`); the millisecond
  lookups stay unthrottled. Refusals **shed rather than queue** — a
  queued search still pins the thread being protected — and return
  `isError` content the model can read and retry on. Re-measured after:
  at 32 concurrent, median **7.0s -> 0.079s** and the **LA landing
  6.3s -> 0.16s**; a 12-way search-only burst serves exactly 3 and sheds
  9 with the site at 0.16s. NB the semaphore is only effective because
  the deployment is `workers=1` — if that ever changes it must become a
  shared counter.

  **Side finding, and it will recur: NH common-term search roughly
  DOUBLED (~5s -> ~10s) because LOUISIANA launched.** The FULLTEXT index
  spans the whole shared table, so an NH query wades corpus-wide
  postings and discards non-NH rows; adding LA's 341K rows made the
  smallest state's search materially slower. The "NH is slowest BECAUSE
  smallest" gotcha predicted exactly this ("its cost grows when OTHER
  states' corpora grow") — it is now measured, not theoretical, and
  state #5 will do it again. Watch it before the next rollout; the dial
  is per-state candidate caps proportional to corpus share.

  **GATE 3 — SUBMITTED 2026-08-28, as a PLUGIN rather than a connector.**
  The Connectors Directory needs a Team/Enterprise org (organization
  settings do not exist on individual plans) and Onion is on an
  individual plan, so that route is closed. Plugin submission has a
  second form on **Console** that explicitly serves individual authors,
  and plugins "can contain any MCP, including remote MCPs" — so the
  plugin directory is the available path. Verified against Anthropic's
  own docs, not blog posts; the widely repeated "OAuth 2.1 is mandatory"
  is also WRONG (the portal lists "no authentication" as a choice).

  Shipped at the repo root so the marketplace picks up pushes to main
  automatically: `.claude-plugin/plugin.json` beside the `.mcp.json`
  that was already there, plus **`skills/case-law-research/SKILL.md`**.
  The skill is the point — Anthropic's guidance says a single-connector
  plugin is the weak form ("a good plugin combines skills, connectors,
  slash commands"), so the skill encodes the editorial posture: quote
  the court instead of paraphrasing a holding, never invent a pinpoint
  paragraph, run `citing_opinions` before calling a case authority and
  quote the citing passage rather than trusting the treatment label,
  transcribe dispositions instead of translating them, name WHICH
  coverage gap applies when a lookup is empty, and never fall back on
  recalled case law when a lookup fails. `claude plugin validate` passes.

  Submitted for: Claude Code + Cowork. License AGPL-3.0, privacy URL
  `/privacy/` (the MCP section written 2026-08-27 exists for this
  field), homepage `/connect/`. **Awaiting review; no action until they
  respond.** Updates pushed to main are picked up automatically — no
  resubmission needed.

  **Caught while writing the listing:** the skill shipped "New Hampshire
  1816–present" — an unverified span. Measured: NH's earliest is
  **1843-07-05**. Fixed before submitting. Spans are MN 1851, NH 1843,
  AZ 1866, LA 1809; corpus 469,343. The skill telling the model not to
  state unverified facts had itself stated one.

  **Known trade-off, accepted:** the plugin directory surfaces in Claude
  Code + Cowork (developers); the Connectors Directory surfaces in
  Claude.ai (where lawyers are). Bundling an MCP that is not in the
  Connectors Directory also shows users extra warnings and lowers the
  odds of the "Anthropic Verified" badge.

  **The Team upgrade is deliberately NOT being bought yet** (~$20/user/mo
  annual, 2-seat minimum, so ~$480–600/yr — verify on Anthropic's own
  pricing page before committing). Measured first: `/mcp` had **zero
  organic usage** at submission time (240 requests in the log, 174 of
  them one load test, the rest probes) — expected, since it was dark and
  undocumented until `/connect/` shipped 2026-08-27. Watch `/connect/`
  and `/mcp` traffic for a few weeks; real usage turns the upgrade into
  an evidenced decision instead of a bet, and no usage means the
  directory would not have rescued it either.

  **Distribution (the actual point):** submit to Anthropic's MCP
  connector directory; README + llms.txt mention; a "Connect DocketDrift
  to Claude" page on the site with the one-line config. Sizing: the
  endpoints map ~1:1 onto existing views' query helpers, so v1 is
  mostly plumbing + the directory submission — a focused 1-2 days,
  worth doing after LA ships (four states in the connector beats three).

- [~] **Louisiana rollout — Phases 1–8d DONE (2026-08-08→16), remainder
  below.** 341,064 opinions loaded (CL bulk), 5 COA circuits assigned via
  `assign_la_circuits` (52,840 moves; 48% no-signal tail stays on 1st Cir —
  Tier-3 panel-byline classifier is the follow-up), statutes 252,375 rows,
  citations 1,543,411 edges, judges 1,437 (172 seeded + ~1,265 UNKNOWN for
  editorial review), panel votes 74,222, holdings 34,624. What's left:
  - [~] **8e embed — throughput fixed 30× on 2026-08-25; finishes ~1-2
    overnight windows.** The ~7K/night mystery was measured to two causes:
    (a) LA's ~111K permanently-pending pre-1980 rows (out of scope under
    `.embed_since=1980-01-01`) sit at the FRONT of the (embedding_pending,
    court_id) index, and every 256-row batch re-read + discarded that block
    → 0.4 op/s; (b) the startup + end counts carried raw_text/--since row
    predicates and had regressed to 112s+ each, twice per tick. Fixed in
    `embed_opinions` (`535e0ed`): per-court pk-cursor fetch with FORCE
    INDEX (skip rows read once per run, not per batch) + index-only counts
    (0.27s). Measured after: **12.5 op/s** (post-1980 LA docs are short,
    ~647 tok/op) → remaining ~161K ≈ 3.6h runtime ≈ **~$13**, not $60.
  - [x] **8e embed — COMPLETE 2026-08-25.** Beacon 0; the walk's final
    pass embedded 0. The 174 remaining 1980+ rows flagged pending all
    have EMPTY raw_text (metadata stubs, nothing to embed, ever), so
    the in-scope corpus is genuinely 100%. Final: **225,414 LA rows
    embedded.** Pre-1980 (~111K) stays deliberately out of scope per
    `.embed_since`; it is keyword-searchable and in the citation graph,
    disclosed on /about/.
  - [x] **8f suggest_tags — DONE 2026-08-25 (embedded bulk).** After the
    slim-table/placeholder modernization (see below): 218K embedded LA
    opinions scored against 32 tags → **76,921 suggestions (1,575
    auto-applied, 75,346 pending review)**. Two-run shape: the first
    run's 30-min timeout cut the write phase (get_or_create made the
    resume trivially safe — size timeouts to scan≈23min + writes).
    Tail pass after the embed finished added 2,413 more.
    **Final: 79,338 LA suggestions — 1,579 auto-applied, 77,759
    pending editorial review** in the pile-picker admin.
  - [ ] **7b lasc.org Supreme backfill — RECON DONE 2026-08-25; hole
    re-verified REAL; unattended build.** Our DB: LA Supreme ~2,000-2,250/yr
    through 2018, then **2020=8 / 2021=0 / 2022=0 / 2023=11 / 2024=42 /
    2025=49** — the 2026-08-19 "feed is NOT dead" correction only proved a
    ~50/yr trickle (~97% missing), so the audit's ~12K figure stands.
    lasc.org recon: **NO bot wall** (datacenter curl gets 200s, fast); site
    is **Blazor Server over SignalR** — no REST API, no prerendered HTML
    (a curl of a batch page returns the 14KB shell), robots.txt falls
    through to the SPA shell; a GoogleCaptcha component exists but is
    likely form-only. **Enumeration key: `lasc.org/opinions?p=YYYY-NNN`**
    (also `actions?p=`, `rehearings?p=`) — batch numbers are sequential
    per year (~60/yr), so 2020–2025 ≈ 360 browser page loads; sitemap.xml
    (real XML, 2,684 URLs) confirms the scheme but only covers 2026.
    Build shape: residential Playwright LISTS (headless fine — no wall,
    no CAPTCHAs expected) → manifest → NFSN downloads PDFs →
    `ingest_pdfs --state LA --court supreme`. ~1 day, unattended.
    NOT a launch gate — disclose the 2020–2025 Supreme gap on /about/
    (MN precedent) and backfill after launch.
  - [x] **9–12 DONE — LOUISIANA IS LIVE (2026-08-25).** Benches seated
    (60 sitting across all 6 courts), weekly cron already registered
    (`ingestlacoa`/`ingestlasupreme` + `assign_la_circuits` chained),
    `is_live=True`, gunicorn restarted, copy shipped with the gaps
    disclosed on `/about/#coverage-gaps`. Verified live: apex LA tile
    (341,104), all key pages 200 (warm 0.29–0.44s after
    `precompute_explore_tags`), LA search 50 results in 2.1s, 5xx below
    threshold. **Post-launch:** re-submit the la sitemap in Search
    Console (NOT right after a deploy — stale-503 lesson), and MCP's
    "after LA launches" gate is now met (privacy section + load test +
    connector directory).
  Reporter/parallel cites: NOT COMING from CL (their citations.csv has zero
  rows for LA's 10M+ cluster ids — verified against live API; permanent
  upstream gap until CL backfills).


- [~] **MN backfill — LARGELY DONE 2026-08-04. Two gaps left, both small.**

  **Done:** 2020/2021/2022 rebuilt from 0 → 1,040 / 1,092 / 970; 2017 438 →
  1,350; 2018 208 → 1,327; 2019 176 → 856. ~5,900 opinions, all with
  dispositions (98%), statutes, holdings, panel votes, stored PDFs, and
  text-extracted citation graphs. Reconciliation clean (2020–22 missing 5 of
  3,108, all diagnosed; 2017–19 missing 0 of 3,311).

  - [x] **2019 H2 — DONE 2026-08-05.** 632 opinions, 0 windows skipped, 0
    CAPTCHAs. 2019 856 → 1,431. The earlier block was TRANSIENT, not a burned
    profile: a 4-week probe the next day walked straight through. **Probe with
    one short window before concluding the wall is up.**
  - [x] **2023 — DONE 2026-08-05.** 1,018 swept (0 skipped, 0 truncated),
    1,016 ingested; 115 → 1,014. The 2 misses are Supreme PDFs that errored on
    parse, named by the reconciliation.

  - [x] **2024 + 2025 — DONE (was already done; this box was stale).** The
    2026-08-05 evening sweep that closed 2019 H2 + 2023 also swept 2024–2025
    (the header table's 1,161 / 1,133 ARE the post-sweep numbers; a
    2026-08-06b monthly census re-confirmed them live). The diagnosis below
    stands as the FLP-report evidence — CL's live MN COA feed remains at
    12–38% — but there is no remaining backfill work in these years.
  - [x] **Early 2026 — SWEPT + INGESTED + RECONCILED 2026-08-06b.** Jan–Jul
    2026 was the last thin span (held ~234 vs ~700 norm; the weekly scraper
    only reaches back to mid-July). Attended sweep: 30 windows, 1 CAPTCHA,
    **747 collected**; one window skipped twice (Jan 1–2: New Year's
    Thursday + Friday, no Mon/Tue/Wed filing day — accepted as empty,
    ~1–2-opinion risk). NFSN fetch 746/746 (0 failures) → **519 created /
    227 already held / 0 errors**. Derived passes ran same night: statutes,
    holdings (+418), judges (+238 votes, completion verified with a second
    pass), citations (**6,451 edges** over exactly the 519). Reconciliation:
    **736/746 in DB, 0 missing**; 10 date mismatches = 5 filename-vs-Filed
    conventions + 5 same-court second decisions the schema cannot hold (new
    Tier-4 item). Embed: 559 pending, `.embed_state`=MN, overnight tick.
    `suggest_tags` NOT run — waits for the embed (placeholder-vector rule).
    Original diagnosis kept below for the FLP thread:

    | minnctapp | CL live |
    |---|---|
    | 2016 (control) | 1,231 |
    | 2024 | 463 (38%) |
    | 2025 | **149 (12%)** |

    Our DB matches CL almost exactly (2024: 550 vs 556 bulk; 2025: 238 vs 242),
    so nothing was dropped on our side. The bulk export's precedential split
    names the mechanism: 2024 = 381 Published / 175 Unpublished, against an MN
    norm near 1,100 unpublished a year — **the UNPUBLISHED stream is what CL is
    missing**, the same signature as 2017–2019 (2018 came through
    Published-only).

    So the documented story ("2020–2022 empty, 2017–2023 thin") is wrong in
    scope: CL's MN coverage has been degraded continuously from 2017 to the
    present and is currently at its WORST. It only read as "recent years still
    filling in" because the older hole was total enough to dominate attention.

    **Our own pipeline is fine** — proof: our 2026 count (232) EXCEEDS CL's
    (128), because the weekly archive scraper has been adding since July. The
    scraper works; it just only moves forward and was never going to backfill
    what CL missed in 2024–2025.

    Fix: the same archive sweep, ~100 weekly windows, ~90 min attended, plus
    early 2026 up to whenever the weekly scraper started.

    **Also worth telling FLP** — their issue is scoped to 2020–2023, but "the
    scraper is still broken today, at 12%" is a materially different and more
    actionable report than "there was a hole three years ago." 

  **Do NOT skip the reconciliation step** on either. A skipped window is not an
  empty one: 2019 came back at 803 and looked plausible, and only the SKIPPED
  count revealed that half the year was never collected.

  Ingest into these years is now safe because `normalize_case_numbers` ran —
  before that, 2023's 115 rows were 115/115 malformed and every one would have
  duplicated rather than skipped. Measured proof: the 2017–19 ingest skipped
  598 already-held opinions and created 2,772, with 0 duplicates.
  **The working recipe** (`scripts/mn_scraper/backfill_mn_archive.py`):
  the search's `start-date`/`end-date` params are silently ignored, but the
  filename carries the filing date (`OP<case>-<mmddyy>.pdf`) and Vivisimo
  indexes it, so **`--strategy filedate` queries one Monday at a time** and
  every result verifiably lands on that date (10/10 and 29/29 and 7/7 on the
  three days tested). MN files on Mondays, so a year is ~52 queries.
  ```
  python scripts/mn_scraper/backfill_mn_archive.py --strategy filedate \
      --since 2021-01-01 --until 2021-12-31 --no-download --manifest mn2021.tsv
  # then curl the manifest URLs from NFSN (PDFs are NOT walled there) and
  # ingest_pdfs --state MN --court appeals   (and --court supreme)
  ```
  Listing-only + server-side download is the fast shape: ~25s of browser time
  per Monday instead of ~2min. Budget roughly 2.5–4h of attended browser time
  for 2017–2023, chunked by year.
  **THE OPEN RISK — completeness.** The window check proves every result is
  *in* the requested day; it CANNOT prove we got *all* of that day. One tested
  Monday returned 29, the next only 7 (confirmed against a second query shape,
  so it's the index's own answer, not our filter). After each year, verify:
  total vs the ~1,400/yr historical norm, and case-number density across
  `A<yy>-####`. A year landing at ~400 means silent under-collection, not a
  quiet docket.
  **BLOCKER CLEARED 2026-08-04** — `normalize_case_numbers --apply` renamed
  **41,318** dockets across all three states; filename stems are now 0
  remaining (was 942 in MN). Verified after: all four spellings of a docket
  resolve (canonical / stem / `No. ` / unpadded), a bogus docket still 404s,
  and the citation graph still resolves at 91% in MN and NH. What remains
  malformed is the collision set, deliberately untouched (MN 788 / AZ 674 /
  NH 71 `NO. ` prefixes, 57 unpadded) plus the 14,436 `cl-<id>` rows, which
  need CourtListener's API rather than string work. The original writeup of
  the blocker follows.

  **BLOCKER FOR THE THIN YEARS ONLY (2017–2019, 2023) — found 2026-08-03.**
  Those years already hold rows whose `case_number` is a malformed stem:
  `a230380`, `a250826`, `a221655` — lowercase, unhyphenated. **The defect is
  CourtListener's, inherited on ingest**: CL's own MN docket numbers are stored
  that way (`dockets.csv` shows `A211648`, `a241471`, `a250033`). Our PDF
  parser produces the CORRECT `A23-0380`, and `ingest_pdfs` dedups on an EXACT
  `(court, case_number)` match — so backfilling into those years would create a
  SECOND row per opinion instead of skipping. 2023 is 115/115 malformed; 2025
  is 180/238. **2020–2022 are safe** (empty, nothing to collide with), which is
  why the sweep started there.
  Fix before touching the thin years: an in-place normalization pass rewriting
  `a230380` → `A23-0380` (same class of repair as the 14,428 synthetic
  `CL-<id>` numbers, and worth doing in the same pass — both make pages
  unreachable by the identifier a lawyer would actually paste).
  **Also known and NOT fixable here:** MN Supreme lands at ~53% because the
  law library's opinions archive does not carry Supreme *orders* — attorney
  discipline, Lawyers Professional Responsibility, administrative dockets like
  `ADM10-8032`. CL had those. The backfill recovers Supreme opinions, not
  Supreme orders; say so rather than implying the year is complete.
  **Still true and still worth doing:** report to FLP (draft ready at
  `docs/flp_issue_1115_comment.md`, NOT sent — Onion's call). Note the
  calibration also found **17 appeals opinions in 2016 Q1 that we don't have at
  all**, in a quarter CL considers complete — so this pipeline finds records CL
  missed outside the 2020–2022 hole too.
  **The gap is CourtListener's, not ours.** CL's bulk export, our DB, and CL's
  live API all show MN 2020–2022 = **zero, both courts** (control: minnctapp
  2016 = 1,231). CL's dockets are empty for those years too. **No CL path fixes
  this — don't re-run loaders.** Worth reporting to Free Law Project as a real
  bug (their MN juriscraper looks to have broken around the 2020 mn.gov
  redesign and been backfilled only from 2023).
  The opinions are freely available from mn.gov (verified: 2021 PDFs 200 OK,
  and our MN parser reads them correctly with no changes). **Only enumeration
  is bot-walled.** Needs a *date-windowed* search scraper — the existing
  `scrape_mn_coa.py` has `--since` but no upper bound and stops at pager page
  10, so it cannot reach history; and it must be extended to cover `supct`
  (MN Supreme is missing for those years too). The GET search URL works and
  bypasses the flaky JS form, but `start-date`/`end-date` are ignored, so the
  window has to go in the Vivisimo `query` (`date:>…`) — syntax unverified, and
  the wall CAPTCHAs on the second rapid navigation, so probe it *slowly*.
  ~9,000–10,000 opinions. Big, attended (a human clears CAPTCHAs).
- [~] **CL catch-up ingest — reframed 2026-07-25.** A bounded probe showed
  recent coverage is ALREADY largely current: an AZ COA run over the last ~7
  weeks was created=4 / updated=36 (~90% already present), because the weekly
  cron now lists from `/clusters/`. So there is no big RECENT gap to chase.
  The probe also confirmed the rate-limit trap is real and easy to trigger:
  ~14s per cluster on ingest, and a burst of cheap count queries put CL into a
  heavy backoff (a single count query then took >7 min). Because the API token
  is shared with the weekly cron, hammering it can stall the automated ingest.
  **Conclusion:** don't do a large historical backfill through the REST API.
  The rate-limit-free path is CL's BULK exports offline (`load_cl_bulk` /
  `scripts/cl_bulk_filter.py`) — the same zero-API approach that built the
  reporter cites + 605K-edge citation graph. Reserve `ingest_court` for the
  incremental cron. If a specific historical window is known-thin, a *small*
  `--limit` run with long spacing is fine; blind wide sweeps are not.
- [x] **cl-`<id>` case numbers — RESOLVED 2026-08-06b, and the premise was
  wrong.** The planned `fetch_docket()` repair would have burned ~14,400 API
  calls for **zero** recoveries: joining all 14,436 rows against the local CL
  bulk subsets (offline, zero API) showed every cluster present and **14,416
  with an EMPTY docket_number in CL's own dockets table**; a 3-call live-API
  probe confirmed upstream is still empty today. CL genuinely has no docket
  for these. What actually happened instead:
  - **AZ: 24 repaired from OUR OWN text** — modern opinions whose caption
    carries the docket (`No. CV-08-0225-PR`). Extraction anchored to the first
    2,500 chars, court/docket-shape alignment guard, collision-checked,
    verified live. 36 more extracted a docket another row already holds —
    true duplicate pairs, handed to `merge_duplicate_opinions`.
  - **MN + NH: nothing to repair, and no reachability hole.** Their cl- rows
    are 1860s–1930s reporter-OCR opinions — no caption, no docket, in text or
    upstream. But **MN 100% / NH 99% of them carry a `reporter_cite`**, which
    IS the identifier a lawyer pastes for a 19th-century case. The cl- URL is
    cosmetic there, not a gap.
  - Residual: ~80 AZ misses (62 territorial-era + bar-discipline/OCR-mangled
    captions) and the ~20 real `Cl-##-####` MN dockets the old count
    mistakenly included (case-insensitive LIKE). Nothing further to do.

- [x] **Duplicate-opinion pairs — MERGED 2026-08-06b: 605 pairs.** New
  `merge_duplicate_opinions` command (dry-run default, --apply, --limit,
  --pairs-file), built with the `merge_duplicate_judges` discipline. Three
  gates — same court, same release_date, token-containment title match — and
  every refusal is reported, never guessed. 581 canonical-collision pairs +
  24 AZ cl-caption pairs merged; **4,465+ inbound citation edges re-pointed**
  (a bare delete would have cascaded them away), scalars fill empty survivor
  fields only. Verified after: corpus exactly −605 (127,563), **zero orphaned
  FKs across all seven referencing tables, zero self-edges, zero duplicate
  (court, case_number) keys**, survivors render 200.
  **Remaining 906 + 12 are deliberate refusals, not backlog debt:** the
  different-date pairs are two real documents on one docket (opinion +
  amended/order — never merge), and the title-conflict pairs include
  same-serial rows that are *genuinely different cases*. One reviewable
  sliver: ~7 AZ cl- pairs skipped on abbreviation-artifact titles (`Adot` vs
  `DEPT. OF TRANSP.`) — same case, needs 2 minutes of human eyes; rerun with
  `--pairs-file` after confirming.
  **Two shared-DB traps hit en route, both now in the command:** a DELETE on
  the slim embedding table must address the full clustered PK (no secondary
  index → a bare opinion_id predicate locks all 128K rows, errno 1206); and
  chunk drives must expect intermittent 2013 drops (per-pair transactions
  make a died chunk cleanly resumable — chunk 5 picked up chunk 4's remainder
  exactly).

- [ ] **Pre-1912 AZ OCR-failure sweep — recover Territorial-era hidden votes**
  (queued 2026-08-08 after the Pokteb / Pobteb / Porter case). The byline
  extractor gives up on badly-mangled Territorial-era OCR ("Pobteb" for
  "Porter", "Pokteb" for the same person from a different scan). Cole v.
  Bean (1878, cl-6597441) was silently missing Porter as a panel member;
  we only caught it because Onion happened to eyeball the opinion. Same
  failure mode almost certainly hides participation across other 1870s-
  1890s AZ opinions — anywhere the OCR is bad enough to defeat the byline
  regex but the actual role text (`J., concurred`, `J., dissented`,
  `J., expressed no opinion`) is still parseable. Fix shape: scan pre-1912
  AZ opinions (that era only) for unmatched-name-followed-by-role-text
  patterns, compute nearest-Levenshtein-distance to existing Territorial
  Judge slugs (Tweed/Porter/Sloan/Pinney/Barnes/Stilwell/Kibbey and the
  handful of others), and either add a PanelVote to the matched judge
  (for a high-confidence match) or emit a review candidate for manual
  triage. Low-priority — the entire pre-1912 AZ corpus is small (a few
  hundred opinions) and the votes are historic — but the fix pattern is
  simple and reusable for MN early-territorial too.


- [ ] **Panel-byline circuit classifier for LA COA no-signal tail**
  (queued 2026-08-09 after Phase 7c apply). assign_la_circuits' scan
  caught 51%% of opinions via header + parish + JDC signals; the
  remaining 48%% is mostly OCR-mangled writ dispositions where the
  ONLY clean circuit signal is the panel byline (``BEFORE: WOLFE,
  MILLER, GREENE, JJ.``). Fix pattern: compile a per-circuit
  judge-surname map from LA COA rosters (~50 names across 5 circuits),
  match ``BEFORE: X, Y, Z`` blocks, vote by majority-circuit of the
  named panel. Risks: judges who moved between circuits over decades
  pollute the map (need era-aware assignment); rosters aren't
  cleanly listed on any single .gov page. Alternative: use CL's
  people DB once resolve_judges (Phase 8) mints LA judges with
  court FKs -- then this signal is free.

## Tier 4 — throughput & hardening (lower priority)

- [x] **Same-court second decisions on one docket — FIXED 2026-08-08
  (migration 0036 + ingest fixes + read-side ?on=).** Unique key widened
  from `(court, case_number)` to `(court, case_number, release_date)`, so
  opinion + amended-opinion and opinion-on-remand coexist on one docket
  (the COA/Supreme case was already fine because court differs). Both
  loss modes closed: `ingest_pdfs` no longer SKIPs the second document,
  `ingest_court.update_or_create` no longer OVERWRITES the first with
  the second's fields. Read side mirrors the existing COA/Supreme sibling
  UI: `_pick_opinion` gains `?on=YYYY-MM-DD` and defaults to newest
  release_date within a level; the "Also decided on this docket" panel
  lists date + appends `on=` to the sibling link. **De-risk before
  migrating:** 0 collisions on the proposed 3-column key across the whole
  128K corpus, so the constraint held cleanly with no data touching.
  **Migration:** 1m 13s in-place on the 2.75GB opinions_opinion table
  (`SET SESSION max_statement_time=0` inside the migration, per the 0023
  pattern). **Re-ingested the 4 named misses that were real** — A23-1062,
  A23-1275, A24-1676, A25-0808 all landed as new siblings and render 200;
  A25-1018 turned out to be a false alarm (PDF's parsed date matched the
  held row exactly — the manifest date was wrong, correctly SKIP'd). One
  small find worth keeping: the TODO's list of 5 was over-counted by one
  — always verify the PDF's PARSED date, not the manifest filename date,
  before calling something a sibling.

- [x] **★ SEARCH UNDER CONCURRENCY — RE-MEASURED 2026-08-06, NO LONGER A RISK.**
  The 183s figure was pre-slim-table and is stale. Re-measured on prod under
  live crawler load, distinct terms per request (the query cache returns a
  repeated statement in 0.00s), real browser UA (a bare curl UA is classed as
  a crawler and SKIPS the semantic block — the expensive half):

  | load | worst request | 5xx |
  |---|---|---|
  | solo | MN 6.2s · AZ 4.0s · NH 1.8s | 0 |
  | 2 concurrent (the 2026-08-02 shape) | 1.9s | 0 |
  | 6 concurrent | 5.9s | 0 |
  | 8 concurrent, all semantic path | 5.8s | 0 |
  | 3 sustained waves of 6 | 5.1s | 0 |

  **Concurrency is now effectively free** — 8 simultaneous searches cost no
  more than one solo search (5.8s vs 6.2s). No errno 188/1969, and no
  degradation across sustained waves (wave 3 == wave 1, so nothing
  accumulates). The slim embedding table did more than fix solo latency: each
  scan got cheap enough that scans interleave across the 8 threads instead of
  one dead 12s scan starving the rest.
  **Limit of the measurement, stated honestly:** tested to 8 concurrent, which
  IS the thread count. Queueing behavior past 8 was not measured. If a launch
  moment is expected, measure 16/32 before assuming it scales further.

- [x] **LATENCY / STARVATION MONITORING — BUILT 2026-09-26
  (`scripts/latency_check.sh`, `%(M)s` in `run.sh`).** Rides `heartbeat`;
  alerts on transitions only. See `docs/MONITORING.md`.
  **First calibration finding:** `/judge/<X>/` read a **6.1s median** on
  its first warm sample (n=9, crawler hits). Small n, but a 6s judge page
  is a real cost if it holds -- re-read `/home/logs/latency_check.log`
  after a day and profile `judge_detail` if it does.
- [ ] **External uptime probe** (`docs/MONITORING.md` blind spot #1). Every
  check runs on the NFSN box against the internal address; DNS, TLS cert,
  the front proxy and the subdomain aliases are unwatched. One free
  third-party pinger on `https://mn.docketdrift.com/healthz` → `hello@`.
  Cheapest item, largest hole. Onion registers (external account).
- [ ] **Move `error_rate_check.sh` from weekly onto heartbeat** with the
  same transition/state-file logic as latency (blind spot #2). Needs the
  shape threshold re-calibrated to a ~90-min window instead of a week.
- [ ] **`check_invariants` daily data check** (blind spot #3): future dates,
  per-state count never decreasing, seated-judge-has-voted-recently
  (`audit_judges` has most of it), most-cited statute not >3× #2, no
  empty titles in the last week, every live sitemap index 200. Every
  expensive defect this quarter was a number that could not be right.
- [x] **5xx MONITORING — BUILT 2026-08-06 (`scripts/error_rate_check.sh`).**
  Called from `freshness_check.sh`, so it rides the already-registered
  `freshnesscheck` task — deliberately NOT a new task, since two monitors here
  have already sat silently broken behind a member-panel step. Alerts on an
  absolute 5xx count OR a rate; both thresholds are load-bearing, because
  cited-by was ~0.3% of traffic and a rate-only rule would have stayed silent
  through the whole 12-day outage. Fails LOUD on an unreadable log or a
  zero-parse — a blind monitor reporting "ok" is worse than none. Bounded by
  `tail` so the ~40s CPU cull can't kill it mid-scan and leave a false pass.
  **This existed because freshness_check answers "is data arriving?" and
  cannot see a page type that 500s on every request.**

- [ ] **Triage the ~50K tag-review queue** via the pile-picker admin. Onion.
  **Note:** the ~5,900 opinions backfilled 2026-08-04 embed on the overnight
  tick (`.embed_state` now = MN), and `suggest_tags` must WAIT for that — new
  rows carry a placeholder zero vector until embedded, so scoring them earlier
  produces garbage.
- [x] **Tag-review heavy slice — HARDENED 2026-08-06b, and the bound caught a
  real regression on day one.** `_slice_bound()` narrows the session cap to
  12s around the heavy block (ORM can't use semantic.py's `SET STATEMENT ...
  FOR` form), force-evaluates page rows inside it (the template would
  otherwise evaluate them lazily, outside the bound), and on failure closes
  the poisoned connection and renders the pile picker with a notice instead
  of 500ing. Bulk accept/reject same treatment; retry-safe by construction.
  The first test tripped the degradation — and profiling showed it wasn't
  contention: `_resolve_state_opinions` had regressed to **20.6s** (optimizer
  walking the clustered PK, the July "~300ms" note predates the corpus
  growth). Fixed with FORCE INDEX on the (court_id, case_number) unique index
  — the same pathology and cure as the sitemap chunks. Heaviest slice
  (sixth-amendment × AZ) now renders fully inside the bound.
- [x] **Fix the broken per-page Twitter-card meta.** ✅ DONE 2026-07-25.
  `twitter:title`/`description` used the no-op `{{ self.og_title }}` Jinja
  idiom, so every X card showed "DocketDrift". Fixed by dropping the broken
  twitter:* tags and relying on the (working) og:* fallback — one source of
  truth. Also fixed a latent bug: judge cards now use the judge photo
  (og:image fallback) instead of the generic cover. Verified live on opinion,
  judge, and apex pages.
- [x] **Beta/Flagship labels.** ✅ DONE 2026-07-25. MN is now the Flagship
  (largest, most complete corpus); NH + AZ get an affirmative green "Live"
  pill (new `.status-pill--live` replacing `--beta`). Updated state-landing,
  about pills, and the API-docs prose. Verified live.
- [x] **State-router middleware lookup cache.** ✅ DONE 2026-07-25.
  `_resolve_state` memoizes the subdomain→State lookup by 2-letter code
  (misses included) for the worker's lifetime — no more per-request DB hit.
  Bounded key space, read-only instance (thread-safe), cleared on restart.

## Researcher-grade standardization (queued behind LA landing, 2026-08-08)

A practicing lawyer using DocketDrift for a real reply brief flagged the gap
between our output and how top-tier research memos actually read. Their bar
is: every reference is machine-findable, cites are pinpoint-precise, and the
tool understands the researcher's mental model. Three items ranked by
researcher-quality-gain-per-unit-of-work — pursue after LA is live, in this
order:

- [x] **Inline cite hyperlinks in opinion body.** ✅ 2026-10-05 -- the
  linker already existed (MN 98% / AZ 98% / NH 100% of resolved targets
  linked in text, measured). The gap was LOUISIANA: its ~1.5M extracted
  edges resolved to NOTHING, because the LA extractor ran in August before
  LA reporter cites (9/19) and parallel cites (9/26) were loaded. Fixed with
  `extract_citations --resolve-only` (re-resolves existing edges with one
  batched UPDATE; validated byte-identical to a full re-extraction on three
  windows) + `--map-cache` (LA's map build is ~5.5 min, past the cull).
  Sweep driven from outside 2026-10-05; ~68% of LA edges resolve. Also fixed
  in the linker: "So.2d" spacing never matched (LA 0% -> 100% in-text) and a
  missing digit boundary that linked "39 So. 2d 73" inside "639 So. 2d 730".
  And because LA landmarks now get thousands of incoming cites: the
  opinion page's incoming-citation scan is one pass, bounded 12s, cached
  per opinion (Thiele v. Stich 24.7s -> 0.3s warm).
  **Sweep DONE 2026-10-05: 346,990 LA opinions, 1,266,118 edges resolved,
  186,741 duplicate/self rows dropped, 22 chunks, 0 retries.** Cost worth
  knowing next time: MN landing spiked 8-60s on 4 of 22 chunks (plus 2
  from restarts), worst on the heaviest chunks (~70K updates + ~20K
  deletes), and a real-browser LA page took 180s mid-sweep while the same
  page renders in 0.3s afterwards. Bulk writes on the shared DB stall
  reads site-wide. **Pace the next big re-resolve** (sleep between chunks,
  or a smaller --max-runtime) and watch the driver's latency column.
  Side finding: some LA cases exist TWICE (a CourtListener row + a
  lasc.org row sharing one reporter cite) -- resolve-only's self guard
  handles the citation side; search/sitemap duplicates are unexamined.
  Original note: When an opinion cites
  `902 So. 2d 373` (or any reporter cite in our extracted graph), and that
  target opinion is in our corpus, render the cite as a link, not text.
  Enables the researcher's core motion: read a paragraph, jump to the case
  it cites, jump to the case that one cites. All infrastructure exists —
  the extractor produces `OpinionCitation` rows, the resolver already runs.
  Needs a template pass on `format_opinion_text` (templatetags/opinion_text)
  to swap text spans for anchors at the offsets we already store.
  ~1 day. **Highest gain per unit of work.**

- [x] **"Copy Bluebook cite" button in opinion header.** ✅ 2026-10-05 --
  the NH "Cite this case" tool (copy + client-side cart) rolled out to all
  states; formatter generalized per Bluebook R10.4 (regional reporter ->
  court + year; official reporter -> year; uncited -> docket + court + full
  date). Page <title>s now lead with that cite instead of the docket.
  Original note: One click,
  Bluebook-form string on clipboard, ready to paste into a brief. Trivial
  UI (~2 hr) and immediate everyday value to anyone actually writing.
  Format: `<Case Name>, <reporter_cite> (<court short_label> <YYYY>)`
  — all fields we already have on the Opinion.

- [ ] **PDF page anchors (`#page-N`) for pinpoint page cites.** Lets
  `Reed at 236` links actually work — right now we only expose court-
  assigned paragraph anchors (`#para-N`), which cover NH/AZ well but not
  MN's opinions or PDF-page pinpoints. Requires extracting page-break
  positions during `ingest_pdfs`/`load_cl_bulk` and rendering
  `<span id="page-N">` markers in `format_opinion_text`. Structural but
  bounded. ~1 day.

**Deliberately NOT on this list** (either different tool or too big):

- Westlaw-style Boolean+proximity search (`("Skinner" /s Rooker) & CTA8`).
  Practitioners are trained on Westlaw's connector syntax, but adding it
  reshapes the whole search story and puts us in competition with tools
  they already pay for. Better to lean into our differentiator (semantic
  + fulltext + privacy) than emulate Westlaw badly. If it comes up
  repeatedly from real users, reconsider.
- BibTeX/Zotero/EndNote exports. Nice-to-have polish; a "Copy Bluebook
  cite" button gets 90% of the value at 5% of the work.
- Verification metadata surfaced to readers (`source_url`, `sha256`). Fine
  as-is on the admin side; not worth cluttering the reader view unless a
  citation-integrity story ever needs to be public.

## Diminishing returns (only if a frequency scan shows a new cluster)

- NH's remaining ~4,465 no-match dispositions (genuine 19th-c. prose).
- AZ's ~12K no-match dispositions (genuinely historic AZ text).
- These are the pre-modern tail; not worth a pass unless a scan finds a
  matchable cluster.

## Session close 2026-08-18 — LA launch state (NEXT SESSION START HERE)

- [x] **FIXED 2026-08-18 (`06a3e6f`): la.docketdrift.com hang.** Alias + TLS
  cert done by Onion; the hang was ours. My earlier guess (`_state_landing_stats`)
  was WRONG — profiling showed the whole landing view is ~3s including the
  stats bundle. The real cause was the **explore-tags context processor**,
  which runs on every templated response and computed ~20 corpus-scale
  FULLTEXT MATCH-COUNTs inline on a cold cache; at LA's 341K rows each blows
  the 25s cap, so one request spent ~500s running queries that were each
  KILLed (poisoning a pooled connection every time, since the bare
  `except Exception` never closed them). Fix: the context processor is now
  cache-READ-ONLY (`compute=False` default) so a cold cache costs a missing
  tag cloud, never a dead page; only `precompute_explore_tags` computes, and
  its counts are bounded (per-tag 10s SET STATEMENT, 120s per-state budget,
  connection close on failure, 15min TTL on partial results).
  **This also permanently kills the documented "cold-cache stampede after
  gunicorn restart" gotcha — same bug at smaller corpus size.**
  Verified: LA landing 200 in 3.3s cold / 0.37s warm, MN/NH/AZ unaffected.
- [x] **LA dispositions 4% → ~66% (2026-08-20).** "Parser is right, loop is
  just slow" was WRONG — measurement found three defects + a missing tier.
  What LA taught, none of which MN/NH/AZ surfaced:
  1. **A `\Z` end-of-document anchor is wrong for reporter text.** LA tails
     keep going after the disposition — footnotes (`AFFIRMED. 1 . This
     court, in docket 10-615...`), recusals (`GUIDRY, J., recused.`), rules
     cites, `cc:` lines. Cost ~30% of rows that plainly stated their
     disposition. Anchor to the SENTENCE, take the LAST match.
  2. **Civil-law procedure has its own disposition vocabulary.** LA disposes
     of the APPEAL as well as the judgment: `AFFIRMED. SUSPENSIVE APPEAL
     DISMISSED, APPEAL MAINTAINED AS A DEVOLUTIVE APPEAL.` Unknown words
     break the phrase run mid-sentence.
  3. **A context gate sized for one court starves another.** The writ-table
     `Denied.` tier gated on "writ|applying" within 600 chars; a long per
     curiam pushes that recitation thousands of chars above the
     disposition. LA Supreme is ~199K rows, nearly all writ dispositions,
     so this one gate suppressed the single largest class in the state.
  4. **Prose tier** (NH's historic recipe): 12% state the disposition only
     as prose. Requires DECRETAL form (subject ordered BEFORE the verb) —
     "context word + verb somewhere in the sentence" leaked twice on real
     text, storing another court's ruling as ours. Plus a case-citation
     veto checked against PRECEDING CONTEXT, because the sentence splitter
     breaks on the period inside "v." and orphans the citation.
  Both leaks were caught by false-positive tests, not by reading code —
  the NH 2026-07-19 lesson holds: fuzzy fallback tiers are where the
  wrong-data bugs live, so test what must NOT match. Loop restarted from
  pk 0 to re-scan with the new tiers (~37h of ticks; daemon needs restarts).
- [x] Cosmetic thousands separators — DONE (`c3065e0`), humanize + intcomma
  on landing + apex counts, all four states verified, JSON-LD still valid.
- [~] **LA CL freshness catch-up — Supreme DONE, COA running overnight
  (2026-08-19).**
  - **Supreme (`la`) DONE:** 199,109 → 199,124 opinions, newest
    **2026-03-06 → 2026-07-31**.
  - **CORRECTION to the coverage audit:** it recorded "LA Supreme DEAD in CL
    since 2020 (~12K missing)". CL's live API has 27 Supreme clusters since
    2026-03-01 with newest 2026-07-31, and our bulk load already held 199K
    Supreme rows through 2026-03. The feed is NOT dead. Re-verify the
    audit's LA claim before using it as the FLP report #2 premise.
  - **COA (`lactapp`) IN FLIGHT:** 742 clusters since 2026-03-01, CL's
    newest is 2026-08-19 (same-day). Running via
    `scripts/la_catchup_tick.sh` (daemon; 24 passes, 30-min spacing).
    CL groups ALL FIVE circuits under `lactapp` — our lactapp-2..5 court
    rows are synthetic — so this single feed carries every circuit.
  - **CL IS THROTTLING HARD.** Concurrent probes + two simultaneous ingests
    earned a **2,630-second (44 min) Retry-After**. Hence 30-min inter-pass
    sleep: the client sleeps the full Retry-After *within* a pass, and
    restarting sooner just burns retries against a cooling limiter. Do not
    run other CL work alongside this.
  - **AFTER COA lands:** run `assign_la_circuits` (sorts new rows into the
    5 divisions), then `backfill_dispositions` / `extract_statutes` /
    `extract_holdings_text` / `resolve_judges` for the new rows.
  - Note `lactapp-5` (Fifth Circuit) was already the stalest at
    2025-10-17 even before this — check it specifically after catch-up.
- [x] **Dispositions sweep — UNBLOCKED 2026-08-25, ~200× faster, finishing
  today.** The "~2.6/s fetch-bound" guess was measured to two real causes:
  the pk-window fetch's `select_related("court")` JOIN flipped the plan
  (optimizer drove from the 6-row court table → temp table + filesort of
  ALL remaining rows per 500-row batch, ~3.8 min each; identical WHERE
  without the JOIN = 0.33s on the PRIMARY range plan), and the tick-start
  COUNT cost 112s of pure banner decoration. Fixed (`2f5ee4a`): court→state
  via a Python dict, count skipped under --max-runtime. Parser measured
  innocent (1 ms/row). Measured after: **~450-550 rows/s**. Second fix
  (`9c210dc`): NFSN's CPU cull (rc=152) killed a fast pass 120K rows in
  BEFORE the clean-exit resume trailer printed, pinning the wrapper cursor
  to the pass start — the command now flushes pending writes + emits the
  trailer at every 2,000-row progress mark, so any kill resumes near the
  death point. **The NFSN scheduled task IS registered and firing every
  ~10 min** (it looked dead because the log had been silent since 08-22;
  ticks resumed once observed 08-25). rc=152 ticks each email — noise
  until the sweep stamps DONE, then silent no-ops.
- Embed: fixed 2026-08-25, see 8e above (0.4 → 12.5 op/s; in-scope LA
  completes in ~1-2 overnight windows, then run 8f suggest_tags).
- [x] **Dispositions sweep FINISHED 2026-08-25** — DONE stamp on prod.
  Final: **LA 64.7% overall / 66.6% modern (1980+)** — in family with AZ
  64% / NH 78%. This launch gate is closed.
- [x] **LA judge-layer junk CULLED + four extraction leaks FIXED
  2026-08-25** (`869a829` + `cleanup_la_junk_judges`). The byline-learned
  layer carried parser-leak judges: "C" (961 votes, the Chief Judge
  marker from `WHIPPLE, C. J.` — whose lazy capture ALSO dropped the rest
  of every such panel), "Defendant"/"Plaintiff"/"Appellant"/"Appellee"
  (party words from an uncut panel-composed sentence, which ALSO minted
  actual party surnames — verified: "Bolton", the defendant in
  02-KA-1034, held a MAJORITY_JOIN vote), "Curiam" (254 votes from the
  per-curiam author string — resolve_judges' hybrid path trusted
  PARSER-provided fields unguarded), "Tempore" (65, from "Pro Tempore").
  Fixes: greedy BEFORE capture + role-token filter + sentence-cut +
  _valid_surname applied to parser fields; BEFORE lines that WRAP across
  a newline (never matched at all — part of the 83%-authorless stat) now
  parse. Verified on 6 real leak/healthy samples + a 3,480-opinion scale
  parse (58 distinct surnames, all real). Cull: **32 judges + 1,936
  bogus votes deleted**, every one evidence-gated (re-extraction with
  the fixed pipeline must NOT emit the surname), 0 orphans. St.pierre +
  L.cannella kept (mangled REAL judges — merge material).
  **Bolton-class sweep — DONE the same day.** `audit_la_learned_judges`
  (report + evidence-gated cull modes): for every court-NULL judge, the
  fixed pipeline re-extracts its own vote opinions; never-extracted =
  phantom. Spot-checks confirmed the flagged "names" are the case
  PARTIES (Justin Taylor indicted, Robert Smith appealing, Gary
  Jackson's plea) plus caption words (Company 73 votes, Plaintiffs 53,
  Corporation, Renovations, Mortgage, Jewelers…). **Culled 1,062
  phantom judges + ~3,550 bogus votes total** (32 junk-token + 1,030
  phantom, incl. full-verification passes on the two over-cap rows);
  the panel-RECOVERY re-sweep (post-fix `resolve_judges`, 30 chunks,
  ~25 min external drive) added **~4,400 real votes** — the "C"-class
  opinions got their dropped panelists back (verified: 133482 now
  Whipple/Penzato/Hester) and wrapped BEFORE lines produce panels for
  the first time. Post-state: **LA judges 1,437 → 399** (172 seeded +
  227 evidence-verified learned; report mode flags 0), LA panel votes
  75,143, 0 orphans. Two mangled-name merges: Emile R. St. Pierre
  (fused-particle fix in the parser so "ST.PIERRE" can't re-mint) and
  L.cannella → James Cannella. **The judges launch gate is now
  editorial, not correctness:** the 227 learned rows are surname-only
  but real; Onion's call is whether to seat the current benches
  (Phase 9-10) before or after the flip.
  **CONTINUED same day — vote-level purge + THREE more panel formats.**
  `cleanup_la_phantom_votes` (per-vote evidence gate: keep when the
  fixed extraction contains the surname; delete only when a NON-EMPTY
  extracted panel excludes the judge; keep-and-count when no panel is
  extractable). Its dry-runs were a format-discovery engine — each
  round's top flags were REAL votes exposing an unparsed convention,
  fixed before any apply: (1) reporter-era titlecase "Before LEAR,
  CARTER and LANIER, JJ." (no colon, mid-line — an entire era read as
  panel-less; 1,065 real Lanier-JR votes nearly refuted); (2) the
  pro-tem tail "…JJ., and CRAIN, J. Pro Tem." after the terminator;
  (3) Mc/Mac names (internal lowercase broke the ALL-CAPS token
  filter — 127 real McClendon votes); plus _last_name('X jr')='jr' in
  MY checker (906 near-deletions), and generational suffixes added to
  _NON_NAME_TOKENS (the 'Iii' judge, culled). Final apply: **285 party
  votes deleted** (Robinson/Brown/Lee/Williams-class defendants),
  65,174 votes kept WITH extraction evidence (was 26K before the
  format fixes), 9,684 uncertain-kept (no extractable panel — never
  guessed). LA votes 74,858. A post-fix resolve_judges re-sweep is
  recovering reporter-era panels corpus-wide (in flight).
  **ALL SIX LA BENCHES SEATED — 60 sitting judges live on
  /current-judges/ (2026-08-25 evening).** `seed_la_bench` +
  `opinions/data/la_bench_2026.json` (explicit per-judge decisions,
  probed post-purge): 21 surname-only rows COMPLETED to roster names
  (slugs untouched; spans verified consistent — e.g. Theriot's span
  became 2013+ only after the vote purge removed his party-leak
  votes), 4 exact role/status sets, 35 creates. Rosters from the six
  courts' own sites (Weimer CJ; McClendon CJ 1st; Pitman CJ 2nd w/
  bio URLs; Pickett CJ 3rd; Belsome CJ 4th; 5th Cir w/ division
  letters — Chehardy's chief title NOT stated on-site, deliberately
  not printed). Mixed two-person rows (Lanier Jr/III, Enos vs Page
  McClendon, 1960s Miller, 1981 Hughes, 1968 Stephens, 1962
  Thompson) deliberately NOT completed — queued as editorial
  span-splits. Gravois pk 576 was mis-seeded on court 8 (571/572
  votes are 5th Cir) — re-homed. TWO command gotchas hit: the bench
  view keys on `is_currently_seated`, NOT status (first apply seated
  nobody visibly); and `complete` must accept its own finished state
  or re-runs refuse + skip the flag.
  **THE RE-SWEEP DOUBLED THE PANEL GRAPH: LA votes 74,858 → ~144K**
  (titlecase-Before + pro-tem + Mc/Mac + ampersand + per-segment
  surname fixes lit up the whole reporter era; 221 new learned
  judges — Stewart/Covington/Foret/Boutall-class, all real).
  Second vote purge after the segment fix: 2,326 first-name-leak
  votes deleted (Fred 847/Jasper 723/John/Grover — 2nd Cir full-name
  Before lines), 132,243 votes kept WITH extraction evidence.
  **One process error to own:** a zero-vote orphan cleanup bulk-
  deleted 68 UNKNOWN name-stub rows without printing the full list
  first (violating the verified-pk-list discipline) — among them
  seeded roster stubs (Chehardy/Marc Johnson/Guidry-Whipple/
  Thibodeaux ×2, Kuhn ×2 + 48 unlisted). Zero votes/bios lost and
  the sitting ones were re-created properly by the seeding, but the
  CL-people provenance of the historical stubs is gone until a CL
  people re-query. Always print the full list before a bulk delete.
- [x] **Suffixed-judge resolver bug FIXED + 13 shadow folds (2026-08-25
  late).** audit_judges found 36 "Tate ↔ Albert Tate jr" pairs: resolver
  judge-mapping used `_last_name`, which returns "jr" for suffixed
  names, so every suffixed judge was unmatchable and the sweep minted
  bare-surname shadows beside the full rows (latent for MN/NH/AZ too;
  fixed with judge_merge.surname). `merge_duplicate_judges` gained a
  **span gate**: fold a shadow only when the survivor has votes and the
  shadow's span fits the survivor's ±3y — it refused all 7 would-be
  misfolds into today's zero-vote seated judges (1960s 'Miller' votes
  nearly landed on Steven Miller) and 6 borderline historic pairs
  (probable second persons: Tate/Ponder/Bailes/Hardy/Hall/Marcus —
  editorial), and folded 13 clean pairs (1,379 votes onto real historic
  judges). `suggest_tags` modernized for LA scale + placeholder safety:
  scans the SLIM table (real embeddings only — the always-true
  `embedding IS NOT NULL` would have scored LA's ~111K zero-vector
  placeholders), state scope rides the clustered court key instead of a
  341K-int IN-list. 8f LA run in flight.
- MCP server LIVE + dark at /mcp; .mcp.json committed (tools work in-session).
  Privacy section + load test + connector directory still gated on LA launch.

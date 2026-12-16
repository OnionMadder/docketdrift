#!/bin/sh
# Derive the citation layers (statutes, citations, holdings, rules) for every
# opinion ingested since the last successful pass.
#
# WHY THIS IS NOT IN cron-ingest.sh ANY MORE (2026-11-16). The derive phase
# was added to the weekly cron on 2026-10-16, and from that week on the cron
# never finished: NFSN culls a scheduled task at ~10 minutes, and ingest +
# resolve_judges + derive does not fit -- extract_citations alone spends
# ~4.4 minutes building Louisiana's resolution map before scanning anything.
# The kill was SILENT (no "cursor HELD" line, no failure email): .derive_cursor
# sat at 489842 for a month, 203 new opinions got no citation layers, and the
# steps AFTER derive (judge spans, IndexNow) stopped running too -- every
# judge with a new vote showed a stale "last voted" date.
#
# Now: heartbeat.sh calls this every tick. Almost every tick is a ~2s no-op
# (cursor == newest pk). When there is new work it runs each step with
# --min-id at the cursor and advances the cursor ONLY if every step
# succeeded, so a failed or culled pass re-derives the same window next tick
# (every step is idempotent). Map caches live 168h; a cold LA rebuild costs
# ~4.4 min once a week and is written atomically, so even a pass culled after
# it is progress for the next one.
#
# Stamps .derive_last_ok on every successful pass (including no-ops);
# heartbeat.sh alerts when that stamp goes stale.
#
# A very large backlog (thousands of rows, e.g. after a bulk catch-up) may not
# fit in one tick; run the steps by hand in chunks for that, as before.
set -u

BASE=/home/private/docketdrift
CURSOR="$BASE/.derive_cursor"
OK_STAMP="$BASE/.derive_last_ok"
PY="$BASE/.venv/bin/python"

cd "$BASE" || exit 1

# Single-flight by LEASE, not lockf. On 2026-11-28 a derive run hung while
# holding its lockf lock, in a process this account's shell cannot see or
# kill, and every tick after it failed ("cannot open .derive.lock:
# Permission denied", 2,366 times) until 2026-12-15. A kernel lock lives as
# long as its holder; a lease expires. A tick takes the lease by creating
# LEASE (mkdir is atomic); a lease older than LEASE_STALE_MIN belongs to a
# run that was culled or hung (a normal pass is at most ~6 min), and is
# taken over. Every step is idempotent, so the rare overlap with a hung run
# that later wakes up costs a repeated window, never wrong data.
LEASE="$BASE/.derive.lease"
LEASE_STALE_MIN=20
if ! mkdir "$LEASE" 2>/dev/null; then
    if [ -n "$(find "$LEASE" -maxdepth 0 -mmin +"$LEASE_STALE_MIN" 2>/dev/null)" ]; then
        echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] taking over a stale lease (older than ${LEASE_STALE_MIN}m)"
        rm -rf "$LEASE"
        mkdir "$LEASE" 2>/dev/null || exit 0
    else
        exit 0   # another tick is deriving right now; normal
    fi
fi
trap 'rm -rf "$LEASE"' EXIT INT TERM

stamp() { date -u +%Y-%m-%dT%H:%M:%SZ; }

# Explore-tags phrase counts (2026-12-15). Its own cursor lives in the
# database (ExploreTagSweep), so it runs every tick: the first full sweep
# takes ~25 min of reading spread over several ticks, after which each tick
# reads only the new opinions. A failure here never holds the derive cursor;
# it simply resumes next tick. Logged only when it did something.
TAGOUT=$("$PY" manage.py count_explore_tags --max-runtime 120 2>&1)
TAGRC=$?
case "$TAGOUT" in
    *"scanned 0 opinions"*"caught up"*) [ "$TAGRC" -eq 0 ] || echo "$TAGOUT" ;;
    *) echo "[$(stamp)] explore tags (rc=$TAGRC): $(echo "$TAGOUT" | tail -2 | tr '\n' ' ')" ;;
esac

# Judge spans (2026-12-15). Scraped MN/NH opinions get their votes days
# after the weekly full refresh in cron-ingest.sh, so judge pages showed a
# "last voted" date up to a week old. This WIDENS spans from votes newer
# than .span_cursor (a panelvote pk), on its own cursor because votes can
# land after the derive cursor has moved. A missing cursor starts at the
# newest vote (the weekly full refresh covers everything before it). It
# never shrinks a span: removals and moves wait for the weekly refresh.
SPAN_CURSOR="$BASE/.span_cursor"
SFROM=$(cat "$SPAN_CURSOR" 2>/dev/null)
case "$SFROM" in
    ''|*[!0-9]*)
        SFROM=$("$PY" -c "
import django, os
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'docketdrift_site.settings')
django.setup()
from opinions.models import PanelVote
print(PanelVote.objects.order_by('-pk').values_list('pk', flat=True).first() or 0)
" 2>/dev/null)
        case "$SFROM" in ''|*[!0-9]*) SFROM="" ;; *) echo "$SFROM" > "$SPAN_CURSOR" ;; esac
        ;;
esac
if [ -n "$SFROM" ]; then
    SPANOUT=$("$PY" manage.py backfill_judge_spans --since-vote-id "$SFROM" 2>&1)
    SNEW=$(echo "$SPANOUT" | sed -n 's/.*vote cursor: \([0-9][0-9]*\)$/\1/p' | tail -1)
    if [ -n "$SNEW" ]; then
        [ "$SNEW" != "$SFROM" ] && echo "$SNEW" > "$SPAN_CURSOR" \
            && echo "[$(stamp)] judge spans: $(echo "$SPANOUT" | tail -1)"
    else
        echo "[$(stamp)] judge spans FAILED (cursor held at $SFROM): $(echo "$SPANOUT" | tail -2 | tr '\n' ' ')"
    fi
fi

FROM=$(cat "$CURSOR" 2>/dev/null)
case "$FROM" in
    ''|*[!0-9]*)
        echo "[$(stamp)] ERROR: $CURSOR missing or not a number -- nothing derived"
        exit 1
        ;;
esac

TOP=$("$PY" -c "
import django, os
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'docketdrift_site.settings')
django.setup()
from opinions.models import Opinion
print(Opinion.objects.order_by('-pk').values_list('pk', flat=True).first() or 0)
" 2>/dev/null)
case "$TOP" in
    ''|*[!0-9]*)
        echo "[$(stamp)] ERROR: could not read the newest opinion pk"
        exit 1
        ;;
esac

if [ "$TOP" -le "$FROM" ]; then
    date +%s > "$OK_STAMP"
    exit 0
fi

STATES=$("$PY" -c "
import django, os
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'docketdrift_site.settings')
django.setup()
from opinions.models import State
print(' '.join(State.objects.filter(is_live=True).order_by('code').values_list('code', flat=True)))
" 2>/dev/null)
if [ -z "$STATES" ]; then
    echo "[$(stamp)] ERROR: no live states found"
    exit 1
fi

echo "[$(stamp)] derive start: pk > $FROM (newest $TOP), states: $STATES"
FAILED=""
step() {
    if ! "$@" > /tmp/derive_step.$$ 2>&1; then
        echo "!!! FAILED: $*"
        tail -5 /tmp/derive_step.$$
        FAILED="$FAILED $3:$5"
    else
        tail -1 /tmp/derive_step.$$ | sed "s/^/  $3 $5: /"
    fi
    rm -f /tmp/derive_step.$$
}

# Re-home LA circuits / AZ divisions (2026-12-16). Both arrive down one CL
# feed and land on the court that owns the CL id. cron-ingest.sh re-homes
# right after its ingest, but that ingest is often killed at the ~10-minute
# cull under CL throttling, and for six weeks (Nov-Dec 2026) 73 LA opinions
# sat on the First Circuit, leaving the 2nd-5th Circuit benches looking
# silent on /current-judges/. Idempotent and ~1-2s, so it runs whenever new
# opinions arrive. Logged, but a failure does not hold the derive cursor:
# the next tick with new work retries it.
REHOME_SINCE=$(date -v-60d +%Y-%m-%d)
for cmd in "assign_la_circuits --apply --since $REHOME_SINCE --max-runtime 120" \
           "assign_az_divisions --apply"; do
    if OUT=$("$PY" manage.py $cmd 2>&1); then
        echo "  rehome ${cmd%% *}: $(echo "$OUT" | grep -E 'HELD|APPLIED' | tr '\n' ' ')"
    else
        echo "!!! rehome FAILED: $cmd"; echo "$OUT" | tail -3
    fi
done

for st in $STATES; do
    step "$PY" manage.py extract_statutes --state "$st" --min-id "$FROM"
    step "$PY" manage.py extract_citations --state "$st" --min-id "$FROM" \
        --map-cache "$BASE/.citemap.$st.json" --map-cache-hours 168
    step "$PY" manage.py extract_holdings_text --state "$st" --min-id "$FROM"
    step "$PY" manage.py extract_rules --state "$st" --min-id "$FROM"
done

if [ -n "$FAILED" ]; then
    echo "[$(stamp)] derive cursor HELD at $FROM (failed:$FAILED)"
    exit 1
fi
echo "$TOP" > "$CURSOR"
date +%s > "$OK_STAMP"
echo "[$(stamp)] derive cursor advanced $FROM -> $TOP"

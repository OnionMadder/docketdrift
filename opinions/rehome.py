"""Shared guard for the re-homing commands (assign_la_circuits,
assign_az_divisions).

Opinions are unique on (court, case_number, release_date). If the target
court already holds a row with the same docket and date, moving another row
there raises IntegrityError -- and before 2026-12-16 that one error aborted
the whole apply, so a single duplicate stopped every other opinion from
being re-homed for six weeks (LA Nov-Dec 2026: 73 opinions on the wrong
circuit). A colliding row is a DUPLICATE to resolve by hand, never something
to move, so it is held back and reported while everything else moves.
"""
from __future__ import annotations

from opinions.models import Opinion


def split_collisions(opinion_ids, target_court_id):
    """Return (movable_ids, collisions) for moving ``opinion_ids`` to
    ``target_court_id``. ``collisions`` is a list of
    (moving_id, existing_id, case_number, release_date).

    One equality lookup per row on the (court_id, case_number, release_date)
    unique index: an IN-list on case_number flips MariaDB off that index into
    a clustered walk of the 2.75GB table (CLAUDE.md gotcha).
    """
    rows = list(
        Opinion.objects.filter(pk__in=list(opinion_ids))
        .values_list("id", "case_number", "release_date")
    )
    movable, collisions = [], []
    for oid, case_number, release_date in rows:
        existing = (
            Opinion.objects.filter(
                court_id=target_court_id,
                case_number=case_number,
                release_date=release_date,
            )
            .exclude(pk=oid)
            .values_list("id", flat=True)
            .first()
        )
        if existing:
            collisions.append((oid, existing, case_number, release_date))
        else:
            movable.append(oid)
    return movable, collisions

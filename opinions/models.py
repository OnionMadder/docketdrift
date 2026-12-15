"""
Multi-tenant judicial-opinion schema for DocketDrift.

State is the tenant. Every Opinion belongs to a Court, every Court belongs
to a State; a Judge is scoped to a State. The incoming subdomain
(e.g. `mn.docketdrift.com`) is resolved to a State by
``opinions.middleware.StateRouterMiddleware`` and attached as
``request.state``, which views use to filter every query.

Embedding storage: ``OpinionHolding.embedding`` is a JSONField for now so the
schema is portable between SQLite (dev) and MariaDB. When we deploy to MariaDB
11.7+, we migrate that column to a native VECTOR type for indexed similarity.
Until then similarity is computed in Python on demand.
"""
from django.db import models


_LA_CIRCUIT_ORDINAL = {"1": "1st", "2": "2d", "3": "3d", "4": "4th", "5": "5th"}


class State(models.Model):
    """A US state we cover. USPS 2-letter code is the primary key."""

    code = models.CharField(
        max_length=2,
        primary_key=True,
        help_text="USPS 2-letter code, uppercase. e.g. 'MN'.",
    )
    name = models.CharField(max_length=64, unique=True)
    slug = models.SlugField(
        max_length=64,
        unique=True,
        help_text="Lowercase subdomain slug; matches code.",
    )
    is_live = models.BooleanField(
        default=False,
        help_text="True once this state's subdomain is advertised on the apex picker.",
    )

    class Meta:
        ordering = ["code"]

    def __str__(self):
        return f"{self.code} - {self.name}"


class Court(models.Model):
    """An appellate court within a state."""

    class Level(models.TextChoices):
        SUPREME = "SUPREME", "Supreme Court"
        APPEALS = "APPEALS", "Court of Appeals"

    state = models.ForeignKey(State, on_delete=models.PROTECT, related_name="courts")
    level = models.CharField(max_length=16, choices=Level.choices)
    division = models.CharField(
        max_length=32,
        blank=True,
        default="",
        help_text=(
            "Division / district designator for multi-panel appellate systems "
            "(e.g. '1' and '2' for the Arizona Court of Appeals' two divisions; "
            "'1st'-'6th' for California's districts). Empty for single-court "
            "levels -- a state Supreme Court, or a unified Court of Appeals like "
            "Minnesota's. Part of the court's identity, so (state, level, "
            "division) is unique."
        ),
    )
    name = models.CharField(
        max_length=128,
        help_text="Display name, e.g. 'Minnesota Supreme Court'.",
    )
    slug = models.SlugField(max_length=64)
    courtlistener_id = models.CharField(
        max_length=32,
        unique=True,
        help_text="CourtListener court identifier (e.g. 'minn', 'minnctapp').",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = [("state", "level", "division")]
        ordering = ["state__code", "level", "division"]

    def __str__(self):
        return self.name

    @property
    def short_label(self) -> str:
        """Compact label for the doc-table court pill (e.g. 'Minn. Ct. App.').

        New states are added here when they go live -- the per-state map
        beats trying to derive abbreviations algorithmically (Tex. vs Tx.,
        Cal. vs Calif. -- legal Bluebook convention varies). Fall through
        to ``self.name`` for any unmapped court so nothing breaks if a row
        ships before its label is curated. A division suffix (e.g.
        'Ariz. Ct. App. Div. 1', or 'La. Ct. App. 1st Cir.' for LA)
        is appended when the court carries one.
        """
        base = self._base_short_label()
        if self.division:
            # LA calls its five appellate panels "circuits", not
            # "divisions", so the Bluebook cite reads e.g.
            # 'La. Ct. App. 1st Cir.' -- override the AZ-style
            # "Div. N" suffix for LA only.
            if self.state_id == "LA":
                ord_ = _LA_CIRCUIT_ORDINAL.get(self.division, self.division)
                return f"{base} {ord_} Cir."
            return f"{base} Div. {self.division}"
        return base

    def _base_short_label(self) -> str:
        if self.state_id == "MN":
            if self.level == self.Level.SUPREME:
                return "Minn."
            if self.level == self.Level.APPEALS:
                return "Minn. Ct. App."
        if self.state_id == "NH":
            if self.level == self.Level.SUPREME:
                return "N.H."
        if self.state_id == "AZ":
            if self.level == self.Level.SUPREME:
                return "Ariz."
            if self.level == self.Level.APPEALS:
                return "Ariz. Ct. App."
        if self.state_id == "LA":
            if self.level == self.Level.SUPREME:
                return "La."
            if self.level == self.Level.APPEALS:
                return "La. Ct. App."
        return self.name

    @property
    def level_slug(self) -> str:
        """Lowercase level for use in CSS modifier classes (court-pill--supreme)."""
        return (self.level or "").lower()


class Judge(models.Model):
    """A judge -- scoped to a state, optionally bound to a specific court.

    One row per person. Sources combine into the same table:

    - The MN judiciary site scraper sets the current roster (photo, bio,
      appointment date, ``is_currently_seated=True``).
    - The opinion parser learns historical judges from authored bylines
      (``status=UNKNOWN`` until matched against CL).
    - CourtListener ``/people/`` resolution backfills canonical ``full_name``
      and ``courtlistener_id`` on matched rows.

    The ``source_id`` field lets the scraper find its own rows again on
    re-run (e.g. mncourts.gov slug) without duplicating.
    """

    class Status(models.TextChoices):
        ACTIVE = "ACTIVE", "Active"
        SENIOR = "SENIOR", "Senior"
        RETIRED = "RETIRED", "Retired"
        # A lower-court judge (typically a state Superior Court judge) or a
        # retired justice temporarily assigned to sit on this appellate
        # court by supreme-court order. They're NOT a regular member of
        # this court, but their opinions here are real. See the "Sitting
        # by designation" footnote pattern in AZ COA opinions for the
        # signal source. Distinguishes real designees from phantom OCR
        # rows in the "no court + not seated" bucket -- both look the
        # same otherwise.
        DESIGNATED = "DESIGNATED", "Sitting by designation"
        UNKNOWN = "UNKNOWN", "Unknown"

    class Role(models.TextChoices):
        CHIEF_JUSTICE = "CHIEF_JUSTICE", "Chief Justice"
        VICE_CHIEF_JUSTICE = "VICE_CHIEF_JUSTICE", "Vice Chief Justice"
        ASSOCIATE_JUSTICE = "ASSOCIATE_JUSTICE", "Associate Justice"
        CHIEF_JUDGE = "CHIEF_JUDGE", "Chief Judge"
        VICE_CHIEF_JUDGE = "VICE_CHIEF_JUDGE", "Vice Chief Judge"
        JUDGE = "JUDGE", "Judge"
        UNKNOWN = "UNKNOWN", "Unknown"

    state = models.ForeignKey(State, on_delete=models.PROTECT, related_name="judges")
    court = models.ForeignKey(
        "Court",
        on_delete=models.PROTECT,
        related_name="judges",
        null=True,
        blank=True,
        help_text="Primary court this judge sits on. Null for historical or unmapped rows.",
    )
    full_name = models.CharField(max_length=128)
    slug = models.SlugField(max_length=128)
    status = models.CharField(
        max_length=16,
        choices=Status.choices,
        default=Status.UNKNOWN,
    )
    role = models.CharField(
        max_length=24,
        choices=Role.choices,
        default=Role.UNKNOWN,
        blank=True,
    )
    is_currently_seated = models.BooleanField(
        default=False,
        help_text="True if this judge appears on the current judicial roster.",
    )
    appointment_date = models.DateField(
        null=True,
        blank=True,
        help_text="When this judge took the bench in their current role.",
    )
    # How much of appointment_date the SOURCE actually states. Courts often
    # publish only "appointed in 2019" or "in December 2017"; a DateField
    # forces a day, and rendering that placeholder ("Appointed January 1,
    # 2007") states a date no source gave us. Templates print only the
    # parts the source supports.
    class DatePrecision(models.TextChoices):
        DAY = "day", "Day"
        MONTH = "month", "Month"
        YEAR = "year", "Year"

    appointment_date_precision = models.CharField(
        max_length=5,
        choices=DatePrecision.choices,
        default=DatePrecision.DAY,
        help_text=(
            "How much of appointment_date the source states. 'year' renders "
            "as '2019', 'month' as 'December 2017'."
        ),
    )
    # Which event appointment_date records. Court bios give one or the
    # other ("appointed May 15, 2025" vs "taking his seat on January 18,
    # 2023"), and they can fall in different years -- labeling a seat date
    # "Appointed" misstates the source.
    class DateEvent(models.TextChoices):
        APPOINTED = "appointed", "Appointed"
        SEATED = "seated", "Seated"

    appointment_date_event = models.CharField(
        max_length=9,
        choices=DateEvent.choices,
        default=DateEvent.APPOINTED,
        help_text="Whether appointment_date is the appointment or the day the judge took the seat.",
    )
    # Editorial, set from a SOURCED date (the court's own word, an order,
    # an obituary) -- never inferred from votes. Opinions a judge joined
    # keep being filed for months after they leave, so last_vote_date runs
    # past retirement and cannot stand in for it (Gass retired 2026-06-30
    # with votes to 09-03; Thumma 08-28 with votes to 09-24, per the
    # Division One HR office). /current-judges/ uses this to keep a recent
    # retiree out of "Also hearing cases", which is for judges serving by
    # appointment, not for a departed judge's pipeline.
    retirement_date = models.DateField(
        null=True,
        blank=True,
        help_text=(
            "When this judge left the bench, from a cited source. Leave empty "
            "if unknown -- do not infer it from the last vote."
        ),
    )
    # DERIVED, denormalized on purpose (2026-08-26). The active span is
    # MIN/MAX release_date over the judge's panel votes. Computing it live
    # means joining panel votes to the 2.75GB opinions table and reading a
    # non-covered column per vote, which crossed max_statement_time and
    # 500'd /current-judges/ on MN (27.4s measured; AZ 23.9s, LA 14.7s
    # right behind it). The span only changes when new opinions land, so
    # it belongs on this small table, refreshed by `backfill_judge_spans`
    # after each ingest -- not recomputed per request. NULL = no votes on
    # record, which is a real state (roster rows with no in-corpus
    # opinions), NOT "not yet computed".
    first_vote_date = models.DateField(
        null=True,
        blank=True,
        help_text=(
            "Derived: earliest opinion release_date this judge sat on. "
            "Maintained by backfill_judge_spans; do not edit by hand."
        ),
    )
    last_vote_date = models.DateField(
        null=True,
        blank=True,
        help_text=(
            "Derived: latest opinion release_date this judge sat on. "
            "Maintained by backfill_judge_spans; do not edit by hand."
        ),
    )
    bio_url = models.URLField(
        max_length=512,
        blank=True,
        default="",
        help_text="Link to the judge's official bio page (e.g. mncourts.gov/judges/...).",
    )
    bio_summary = models.TextField(
        blank=True,
        default="",
        help_text="Short paragraph from the official bio. Plain text, no HTML.",
    )
    photo_url = models.URLField(
        max_length=512,
        blank=True,
        default="",
        help_text="External URL of the official portrait. Self-hosted later.",
    )
    photo_credit = models.CharField(
        max_length=160,
        blank=True,
        default="",
        help_text=(
            "Public attribution line for the portrait, shown under the photo "
            "on the judge's page -- e.g. 'Arizona Court of Appeals, Division "
            "One'. Set ONLY when a court supplied the image to us directly. "
            "Leave empty for scraped portraits: crediting a court for an "
            "image we took off its website would imply cooperation that "
            "didn't happen."
        ),
    )
    courtlistener_id = models.CharField(
        max_length=64,
        blank=True,
        default="",
        db_index=True,
        help_text="CourtListener person identifier, when known.",
    )
    cl_absent = models.BooleanField(
        default=False,
        help_text=(
            "A human confirmed this is a real judge that CourtListener's "
            "people DB does not carry (CL is FJC/federal-heavy and omits many "
            "state judges -- e.g. NH's Hantz Marconi). This is a TERMINAL "
            "resolution state, equal to having a courtlistener_id: it takes "
            "the row out of the 'unresolved / needs a CL lookup' pile without "
            "faking an id. Leave False for rows not yet reviewed."
        ),
    )
    source_id = models.CharField(
        max_length=128,
        blank=True,
        default="",
        db_index=True,
        help_text="Stable ID from the source roster (e.g. mncourts.gov slug). For scraper idempotency.",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = [("state", "slug")]
        ordering = ["full_name"]
        indexes = [
            models.Index(fields=["state", "is_currently_seated"]),
            models.Index(fields=["court", "is_currently_seated"]),
        ]

    def __str__(self):
        return f"{self.full_name} ({self.state_id})"

    @property
    def appointment_display(self) -> str:
        """appointment_date at the precision its source supports, or ''."""
        d = self.appointment_date
        if not d:
            return ""
        if self.appointment_date_precision == self.DatePrecision.YEAR:
            return str(d.year)
        if self.appointment_date_precision == self.DatePrecision.MONTH:
            return d.strftime("%B %Y")
        return "%s %d, %d" % (d.strftime("%B"), d.day, d.year)

    @property
    def appointment_label(self) -> str:
        """'Appointed November 2017' / 'Seated January 18, 2023', or ''."""
        if not self.appointment_date:
            return ""
        return "%s %s" % (self.get_appointment_date_event_display(), self.appointment_display)

    def get_absolute_url(self) -> str:
        """Public URL for this judge's dossier.

        Powers the Django admin "View on site" link in the change-form
        header, so the editor can hop from /admin/opinions/judge/N/change/
        on the apex straight to /judge/<slug>/ on the correct state
        subdomain. Returned as an absolute https URL with the state
        subdomain baked in because:
        - the admin lives on docketdrift.com (apex)
        - the public dossier lives on <state>.docketdrift.com
        - Judge.Meta.unique_together = (state, slug), so the same slug
          can recur across states -- the subdomain disambiguates.
        """
        return f"https://{self.state.slug}.docketdrift.com/judge/{self.slug}/"


class JudgeSlugAlias(models.Model):
    """A retired judge slug that must keep resolving, via 301, forever.

    ``Judge.slug`` is a PUBLIC URL KEY. Once a dossier has been indexed,
    linked from an opinion page, or cited by an AI agent grounding an
    answer, that URL is a promise. Renaming a slug without leaving a
    forwarding address breaks every one of those -- and on the state
    Google crawls hardest, breaking the sitting bench's five pages is the
    worst possible thing to 404.

    So slug changes go through ``rename_judge_slug``, which writes the old
    value here before changing the live one. ``judge_detail`` falls back to
    this table and issues a permanent redirect, which also tells search
    engines to move their index entry rather than drop it.

    Why a table and not a hardcoded dict: the first use is the five NH
    justices seeded on 2026-06-05 with an internal provenance marker
    ("fallback-<name>", meaning hand-curated rather than scraped) that
    leaked into the URL and stayed public for 79 days. That will not be
    the last slug we need to correct, and the next one should not need a
    code change.
    """

    slug = models.SlugField(
        max_length=128,
        help_text="The OLD slug that should redirect.",
    )
    judge = models.ForeignKey(
        Judge, on_delete=models.CASCADE, related_name="slug_aliases",
        help_text="The judge this old slug now points to.",
    )
    note = models.CharField(
        max_length=200, blank=True, default="",
        help_text="Why the slug changed (shown only in admin).",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        # Scoped per state for the same reason Judge.slug is: the same
        # slug can legitimately exist in two states, and the subdomain
        # disambiguates. Enforced via the judge's state in the view.
        unique_together = [("judge", "slug")]
        indexes = [models.Index(fields=["slug"])]
        verbose_name_plural = "judge slug aliases"

    def __str__(self):
        return f"{self.slug} -> {self.judge.slug}"


def _opinion_pdf_upload_path(instance, filename):
    """Where uploaded opinion PDFs live under MEDIA_ROOT.

    Lays them out as ``opinions/<state>/<year>/<basename>`` so a glance at the
    media tree mirrors the editorial taxonomy. ``instance.court`` may not yet
    be saved when ``upload_to`` runs on a fresh row, so we guard fk access.
    """
    state_code = "unk"
    year = "unsorted"
    try:
        if instance.court_id and instance.court.state_id:
            state_code = (instance.court.state_id or "unk").lower()
    except Exception:
        pass
    try:
        if instance.release_date:
            year = str(instance.release_date.year)
    except Exception:
        pass
    return f"opinions/{state_code}/{year}/{filename}"


class Opinion(models.Model):
    """A published appellate opinion."""

    court = models.ForeignKey(Court, on_delete=models.PROTECT, related_name="opinions")
    case_number = models.CharField(
        max_length=64,
        help_text="Docket number as published, e.g. 'A23-0123'.",
    )
    reporter_cite = models.CharField(
        max_length=64,
        blank=True,
        default="",
        db_index=True,
        help_text=(
            "Canonical reporter citation OTHERS use to cite this opinion, "
            "e.g. '2026 N.H. 7' (NH neutral cite). Populated by the state "
            "parser. The resolution key for the OpinionCitation graph and "
            "for paste-a-cite search routing."
        ),
    )
    title = models.TextField(help_text="Case caption / title.")
    release_date = models.DateField(db_index=True)
    is_precedential = models.BooleanField(default=True)
    disposition = models.CharField(
        max_length=128,
        blank=True,
        default="",
        help_text="Overall result for the case (e.g. 'Affirmed', 'Reversed and remanded'). "
                  "Separate from per-holding direction on OpinionHolding.",
    )
    raw_text = models.TextField(blank=True, default="")
    html_content = models.TextField(blank=True, default="")
    source_url = models.URLField(max_length=512, blank=True, default="")
    courtlistener_id = models.CharField(
        max_length=64,
        blank=True,
        default="",
        db_index=True,
    )
    sha256 = models.CharField(
        max_length=64,
        blank=True,
        default="",
        help_text="Hash of the raw text, for dedupe.",
    )
    disposition_bucket = models.CharField(
        max_length=24,
        blank=True,
        default="",
        db_index=True,
        help_text="Auto-populated outcome bucket slug (affirmed / reversed / vacated / ...). "
                  "Indexed for fast filtering from the sidebar Outcomes legend.",
    )

    class ReviewStatus(models.TextChoices):
        AI_ONLY = "ai_only", "Processed"
        FLAGGED = "flagged", "Flagged for review"
        REVIEWED = "reviewed", "Human-reviewed"

    review_status = models.CharField(
        max_length=16,
        choices=ReviewStatus.choices,
        default=ReviewStatus.AI_ONLY,
        db_index=True,
        help_text=(
            "Editorial review state. Shown publicly so readers know whether a "
            "human has read and curated this opinion vs. whether it has only "
            "been machine-processed. Default for ingested opinions is "
            "AI-processed; flip via admin action when reviewed."
        ),
    )
    reviewed_by = models.CharField(
        max_length=120,
        blank=True,
        default="",
        help_text="Username of the editor who marked this opinion human-reviewed.",
    )
    reviewed_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="Auto-stamped when review_status flips to human-reviewed.",
    )
    review_notes = models.TextField(
        blank=True,
        default="",
        help_text="Internal editor notes. Not shown publicly.",
    )

    # ------------------------------------------------------------------
    # Summarized holding (LLM-extracted editorial summary). NH-only so far
    # (proving-ground rollout). This is the ONE place the site lets an LLM
    # produce prose -- a 2-3 sentence summary of what the court held, drawn
    # strictly from the opinion's own text. It carries its OWN review-status
    # field, parallel to `review_status` above and using the same enum +
    # dot-color convention, so a reader can tell at a glance whether the
    # summary is machine-only (amber) or human-curated (cyan). Surfaced on
    # opinion_detail under a "Summarized holding" header (NOT "AI"), and
    # disclosed in full on /how-we-differ/. Populated by extract_holdings.
    # ------------------------------------------------------------------
    holding_summary = models.TextField(
        blank=True,
        default="",
        help_text=(
            "What the court held. Populated by extract_holdings as the court's "
            "OWN sentence, quoted verbatim -- not a paraphrase or a generated "
            "summary. Empty until extraction runs, and the public section "
            "doesn't render when blank (a blank holding is honest; a guessed "
            "one would misstate the record)."
        ),
    )
    holding_source_paras = models.JSONField(
        default=list,
        blank=True,
        help_text=(
            "Court-assigned paragraph numbers (ints) the holding was drawn "
            "from, so the UI can deep-link 'From paragraphs ¶12, ¶47' to the "
            "cite-anchored #para-N targets. ONLY the court's own [¶N] markers "
            "ever appear here -- empty list when the opinion carries none, "
            "since a synthesized pinpoint cite would misstate the record."
        ),
    )
    holding_review_status = models.CharField(
        max_length=16,
        choices=ReviewStatus.choices,
        default=ReviewStatus.AI_ONLY,
        db_index=True,
        help_text=(
            "Editorial review state of the holding -- SAME enum + public "
            "dot-color semantics as review_status, but tracked independently. "
            "Defaults to AI_ONLY on fresh extraction; flip to REVIEWED via the "
            "admin holdings-review action once a human has read and "
            "(optionally) edited it."
        ),
    )
    holding_reviewed_by = models.CharField(
        max_length=120,
        blank=True,
        default="",
        help_text="Username of the editor who marked this holding human-reviewed.",
    )
    holding_reviewed_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="Auto-stamped when holding_review_status flips to human-reviewed.",
    )
    holding_extracted_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="When holding extraction last ran for this opinion.",
    )
    holding_model = models.CharField(
        max_length=64,
        blank=True,
        default="",
        help_text=(
            "Provenance of holding_summary -- which extractor produced it "
            "(e.g. 'extractive-v1'). Deterministic extraction is the default "
            "and quotes the court verbatim; if an LLM is ever run over the "
            "residual it records its model id here instead, so the two methods "
            "stay auditable side by side on every row."
        ),
    )

    tags = models.ManyToManyField(
        "Tag",
        blank=True,
        related_name="opinions",
        help_text="Editorial tags applied to this opinion. Public; see Tag model.",
    )

    pdf_file = models.FileField(
        upload_to=_opinion_pdf_upload_path,
        blank=True,
        null=True,
        help_text=(
            "Optional uploaded PDF. If provided and raw_text is empty, the "
            "text is extracted on save (via pypdf) and the sha256 computed. "
            "Re-uploading without clearing raw_text won't re-extract."
        ),
    )
    embedding_pending = models.BooleanField(
        default=True,
        help_text=(
            "Set to False after embed_opinions writes a vector to the raw "
            "SQL `embedding` VECTOR column. Indexed alongside court_id so "
            "the embed batch fetch (`WHERE embedding_pending = TRUE AND "
            "court_id IN (...)`) is a fast index scan instead of a full "
            "table walk against the unindexable VECTOR column's IS NULL "
            "predicate. Without this column, every embed batch on a "
            "low-coverage state scanned the whole opinions_opinion table "
            "and put the wrapper's lifetime at ~10 min before NFSN's "
            "wallclock supervisor culled it for sustained CPU."
        ),
    )

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        unique_together = [("court", "case_number", "release_date")]
        ordering = ["-release_date"]
        indexes = [
            models.Index(fields=["-release_date"]),
            # Composite index used by embed_opinions' batch fetch. Order
            # matters: embedding_pending first because it's the most
            # selective filter once the corpus is mostly embedded (~3% of
            # rows TRUE at peak); court_id second so the state filter
            # narrows further inside that subset.
            models.Index(
                fields=["embedding_pending", "court_id"],
                name="op_pending_court_idx",
            ),
        ]

    def __str__(self):
        return f"{self.case_number}: {self.title[:60]}"

    def get_absolute_url(self) -> str:
        """Public URL for this opinion -- powers admin "View on site".

        State subdomain baked in for the same reason as Judge: the
        admin sits on the apex, the dossier lives on the per-state
        subdomain, and (court, case_number) uniqueness is per-court
        so the subdomain disambiguates.

        Built with reverse(), NOT an f-string: dockets carry spaces and
        commas ("No. 35908", "1 CA-CV 24-0308"), and a raw space in a URL
        handed to an agent is the same bug as the old AZ sitemap. reverse()
        percent-encodes exactly as the site's own links do.
        """
        from django.urls import reverse
        path = reverse("opinions:detail", kwargs={"case_number": self.case_number})
        return f"https://{self.court.state.slug}.docketdrift.com{path}"

    @property
    def disposition_class(self) -> str:
        """CSS bucket slug for color-coding the disposition pill.

        Reads the stored ``disposition_bucket`` column (populated at save
        time from ``compute_disposition_bucket``). Falls back to recomputing
        when the column is empty -- helpful for the brief window before the
        backfill data migration runs.
        """
        if self.disposition_bucket:
            return self.disposition_bucket
        from opinions.utils import compute_disposition_bucket
        return compute_disposition_bucket(self.disposition)

    def extract_text_from_pdf(self) -> str:
        """Return concatenated plain text from the attached PDF, or ''.

        Reads the bytes into a ``BytesIO`` so we never close the underlying
        UploadedFile handle -- if we did (e.g. via ``with self.pdf_file.open():``),
        Django's subsequent ``FieldFile.save()`` inside ``pre_save`` would
        ``seek(0)`` on a closed file and raise ``ValueError: I/O operation on
        closed file``, blowing up the whole admin save. We rewind the source
        handle afterward so storage.save() reads from byte zero. Defensive
        about pypdf failures (encrypted PDFs, malformed pages, etc.) -- a
        ``return ""`` is the caller's signal that extraction didn't work.
        """
        if not self.pdf_file:
            return ""
        try:
            import pypdf  # local import keeps pypdf off the cold-start path
            from io import BytesIO

            f = self.pdf_file
            try:
                f.seek(0)
            except Exception:
                pass
            data = f.read()
            try:
                f.seek(0)
            except Exception:
                pass

            reader = pypdf.PdfReader(BytesIO(data))
            chunks = []
            for page in reader.pages:
                text = (page.extract_text() or "").strip()
                if text:
                    chunks.append(text)
            # Join with form-feed (\f, U+000C) so downstream renderers
            # can split on page boundaries and mint #page-N deep-link
            # anchors -- same convention CL's plain_text uses.
            # format_opinion_text splits on \f BEFORE the blank-line
            # chunk pass, so an admin-uploaded PDF gets page anchors
            # for free without a separate ingest pass.
            return "\n\f\n".join(chunks)
        except Exception:
            return ""

    def save(self, *args, **kwargs):
        # Extract text from a freshly-uploaded PDF the first time we see one
        # without an existing raw_text. Re-uploads don't re-extract unless the
        # caller clears raw_text first -- that's the "trust the user" escape
        # hatch if the first extraction came out garbled.
        if self.pdf_file and not self.raw_text:
            extracted = self.extract_text_from_pdf()
            if extracted:
                import hashlib
                self.raw_text = extracted
                if not self.sha256:
                    self.sha256 = hashlib.sha256(
                        extracted.encode("utf-8")
                    ).hexdigest()
        # Keep the indexed outcome bucket in sync with the free-form
        # disposition string on every save.
        from opinions.utils import compute_disposition_bucket
        self.disposition_bucket = compute_disposition_bucket(self.disposition)

        # Auto-stamp reviewed_at on transition into the human-reviewed state
        # via direct form edits. Admin bulk actions stamp explicitly, so this
        # is the catch-all for one-off edits where the editor flips the
        # dropdown but forgets to fill in the timestamp.
        if (
            self.review_status == self.ReviewStatus.REVIEWED
            and self.reviewed_at is None
        ):
            from django.utils import timezone
            self.reviewed_at = timezone.now()

        # Same catch-all for the parallel holding review state: a one-off form
        # edit that flips holding_review_status to REVIEWED without filling in
        # the timestamp gets stamped here (the admin bulk action stamps
        # explicitly).
        if (
            self.holding_review_status == self.ReviewStatus.REVIEWED
            and self.holding_reviewed_at is None
        ):
            from django.utils import timezone
            self.holding_reviewed_at = timezone.now()

        super().save(*args, **kwargs)

        # After the row has a pk, run the state's opinion parser. Fills empty
        # Opinion fields and writes an audit row to ParseLog. The parser is
        # idempotent: it skips if a ParseLog already exists with a matching
        # raw_text_sha256, so re-saves and cron re-runs are no-ops.
        if self.raw_text and self.court_id:
            self._maybe_run_parser()

    def _maybe_run_parser(self) -> None:
        """Run the state parser, populate empty fields, write ParseLog.

        Idempotent on ``raw_text_sha256``: skips when a ParseLog already
        exists for this Opinion + state + text-hash. Wrapped in a broad
        try/except so a parser regression never blocks an Opinion save --
        the cron-ingested rows are the most important to protect, and
        failures are routed to the ``opinions`` logger so they surface in
        the daemon log instead of vanishing.
        """
        import hashlib
        import logging
        import time

        try:
            from opinions.parsing import REGISTRY, parse as parse_state

            state_code = self.court.state_id  # State PK is the 2-letter code.
            if not state_code:
                return

            text_hash = hashlib.sha256(self.raw_text.encode("utf-8")).hexdigest()
            if ParseLog.objects.filter(
                opinion=self,
                parser_state=state_code,
                raw_text_sha256=text_hash,
            ).exists():
                return

            started = time.time()
            result = parse_state(state_code, self.raw_text)
            elapsed_ms = int((time.time() - started) * 1000)
            if result is None:
                return  # No parser registered for this state; don't log noise.

            # Populate empty Opinion fields. Never overwrite human input.
            changed = []
            if result.case_number and not self.case_number:
                self.case_number = result.case_number
                changed.append("case_number")
            if result.case_name and not self.title:
                self.title = result.case_name
                changed.append("title")
            if result.reporter_cite and not self.reporter_cite:
                self.reporter_cite = result.reporter_cite
                changed.append("reporter_cite")
            if result.release_date and not self.release_date:
                self.release_date = result.release_date
                changed.append("release_date")
            if result.disposition and not self.disposition:
                self.disposition = result.disposition
                changed.append("disposition")
                from opinions.utils import compute_disposition_bucket
                self.disposition_bucket = compute_disposition_bucket(self.disposition)
                changed.append("disposition_bucket")
            # is_precedential default is True; only the parser's explicit
            # "False" finding (saw the nonprecedential footer) overrides.
            if result.is_precedential is False and self.is_precedential is True:
                self.is_precedential = False
                changed.append("is_precedential")

            if changed:
                type(self).objects.filter(pk=self.pk).update(
                    **{f: getattr(self, f) for f in changed}
                )

            parser = REGISTRY.get(state_code)
            ParseLog.objects.create(
                opinion=self,
                parser_state=state_code,
                parser_version=getattr(parser, "version", "v1"),
                extracted=result.as_dict(),
                missing_fields=result.missing_fields(),
                raw_text_sha256=text_hash,
                duration_ms=elapsed_ms,
            )
        except Exception:
            logging.getLogger("opinions").exception(
                "Parser run failed for Opinion id=%s", self.pk
            )


class PanelVote(models.Model):
    """How a single judge participated in a single opinion."""

    class Vote(models.TextChoices):
        MAJORITY_AUTHOR = "MAJORITY_AUTHOR", "Majority author"
        MAJORITY_JOIN = "MAJORITY_JOIN", "Joined majority"
        CONCURRENCE_AUTHOR = "CONCURRENCE_AUTHOR", "Concurrence author"
        CONCURRENCE_JOIN = "CONCURRENCE_JOIN", "Joined concurrence"
        DISSENT_AUTHOR = "DISSENT_AUTHOR", "Dissent author"
        DISSENT_JOIN = "DISSENT_JOIN", "Joined dissent"
        RECUSED = "RECUSED", "Recused"
        NOT_PARTICIPATING = "NOT_PARTICIPATING", "Did not participate"

    opinion = models.ForeignKey(Opinion, on_delete=models.CASCADE, related_name="panel_votes")
    judge = models.ForeignKey(Judge, on_delete=models.CASCADE, related_name="panel_votes")
    vote_type = models.CharField(max_length=24, choices=Vote.choices)

    class Meta:
        unique_together = [("opinion", "judge")]
        indexes = [
            models.Index(fields=["judge", "vote_type"]),
        ]

    def __str__(self):
        return f"{self.judge} -> {self.get_vote_type_display()} on opinion {self.opinion_id}"


class OpinionHolding(models.Model):
    """An extracted legal holding within an opinion."""

    class Direction(models.TextChoices):
        AFFIRMED = "AFFIRMED", "Affirmed"
        REVERSED = "REVERSED", "Reversed"
        REMANDED = "REMANDED", "Remanded"
        VACATED = "VACATED", "Vacated"
        SUPPRESSED = "SUPPRESSED", "Suppressed"
        ADMITTED = "ADMITTED", "Admitted"
        GRANTED = "GRANTED", "Granted"
        DENIED = "DENIED", "Denied"
        OTHER = "OTHER", "Other"

    opinion = models.ForeignKey(Opinion, on_delete=models.CASCADE, related_name="holdings")
    statute_cited = models.CharField(
        max_length=128,
        blank=True,
        default="",
        db_index=True,
        help_text="Normalized statute reference, e.g. 'Minn. Stat. 609.185'.",
    )
    legal_issue_tag = models.CharField(
        max_length=128,
        blank=True,
        default="",
        help_text="Free-form tag for the legal issue addressed.",
    )
    holding_direction = models.CharField(
        max_length=16,
        choices=Direction.choices,
        default=Direction.OTHER,
    )
    holding_text = models.TextField()
    embedding = models.JSONField(
        null=True,
        blank=True,
        help_text=(
            "Sentence embedding for similarity search; null until generated. "
            "Migrate to MariaDB VECTOR column for indexed lookups in prod."
        ),
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["opinion", "id"]

    def __str__(self):
        return f"Holding on opinion {self.opinion_id}: {self.holding_text[:60]}"


class StatuteCitation(models.Model):
    """One reference to a Minnesota (or other-state) statute within an opinion.

    Opinions routinely cite the same statute multiple times -- each
    occurrence gets its own row, with ``text_offset`` recording the
    character position. Lets the public statute page show every citing
    opinion AND lets us pull surrounding-text context for each hit. Query-
    time dedup (DISTINCT or .distinct()) collapses to "one row per
    opinion" when the editor just wants the list of opinions, not the
    list of every individual mention.

    ``reference_slug`` is the URL-safe normalized form used in
    ``/statute/<reference>/``. Stable across reruns of the extractor as
    long as the parser produces the same canonical form for the same
    citation -- which is why the slug is dot-separated rather than
    label-derived (`minn.stat.609.185` instead of `minn-stat-609-185`).

    ``is_boilerplate`` marks an occurrence that is a procedural notice
    rather than the court relying on the statute. Today that is exactly
    one citation in one state: every unpublished Minnesota opinion opens
    by reciting Minn. Stat. Sec. 480A.08, subd. 3, the statute that
    restricts citing it. Counted plainly, that publication-status footer
    was the MOST-CITED STATUTE IN MINNESOTA at 7,436 cites -- 3.2x the
    statutory-construction canons at 645.16.

    The row is KEPT and flagged, never discarded: 480A.08 also has
    genuine citations, where a court relies on it for the proposition
    that unpublished opinions are not precedential. The flag is set PER
    OCCURRENCE on text evidence in front of the cite, so those keep
    counting. Pages and tools exclude flagged rows from their counts and
    DISCLOSE the excluded total rather than silently shrinking a number
    a reader could check against a full-text search.

    Same field, same reasoning and the same 260-character cue as
    ``RuleCitation.is_boilerplate``, which solved this first for Minn.
    R. Civ. App. P. 136.01, subd. 1(c).
    """

    opinion = models.ForeignKey(
        "Opinion",
        on_delete=models.CASCADE,
        related_name="statute_citations",
    )
    reference_slug = models.CharField(
        max_length=64,
        db_index=True,
        help_text=(
            "Normalized lowercase statute reference, URL-safe. "
            "e.g. 'minn.stat.609.185' or 'minn.stat.ch.169'."
        ),
    )
    reference_display = models.CharField(
        max_length=128,
        help_text="Display form as it appears in the opinion (e.g. 'Minn. Stat. § 609.185').",
    )
    chapter = models.CharField(
        max_length=16,
        db_index=True,
        help_text="Chapter number portion of the citation. Always set.",
    )
    section = models.CharField(
        max_length=16,
        blank=True,
        default="",
        help_text="Section portion (the digits after '.' in 609.185). Blank for chapter-only cites.",
    )
    subdivision = models.CharField(
        max_length=16,
        blank=True,
        default="",
        help_text="Subdivision (subd. 1, subd. 2a, ...). Blank when absent.",
    )
    text_offset = models.IntegerField(
        default=0,
        help_text=(
            "Character offset in opinion.raw_text where this citation "
            "starts. Used to pull surrounding context for the statute page."
        ),
    )
    is_boilerplate = models.BooleanField(
        default=False,
        help_text=(
            "True when this occurrence is a procedural notice rather than "
            "the court relying on the statute. Kept, not dropped."
        ),
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [
            models.Index(fields=["reference_slug"]),
            models.Index(fields=["chapter", "section"]),
        ]
        ordering = ["opinion", "text_offset"]


class RuleCitation(models.Model):
    """One reference to a COURT RULE (or administrative rule) in an opinion.

    Deliberately NOT a reuse of StatuteCitation. A court rule is a
    different kind of record from a statute: Minn. R. Civ. App. P.
    109.02 is the in-forma-pauperis rule, Minn. Stat. 109.02 is
    unrelated, and a reader who searched `109.02` was being handed
    statute-shaped noise for months because we extracted no rules at
    all. Storing rules in a table named for statutes -- and surfacing
    them on a page labeled "statute" -- would mislabel the source of
    law, the same class of error as calling extraction "summarizing".

    ``rule_set`` carries WHICH body of rules: `civ.app.p`, `civ.p`,
    `crim.p`, `evid`, `juv.prot.p`, `juv.delinq.p`, `prof.conduct`,
    `jud.conduct`, `gen.prac` -- and `admin` for Minnesota
    ADMINISTRATIVE rules (Minn. R. 3310.2921, agency rules numbered
    NNNN.NNNN and subdivided with `subp.`), which share the "Minn. R."
    abbreviation with court rules and nothing else. Display labels come
    from ``parsing/rules.py``; nothing reconstructs a citation by hand.

    ``is_boilerplate`` marks the nonprecedential-opinion disclaimer,
    which cites Minn. R. Civ. App. P. 136.01, subd. 1(c) at the top of
    every unpublished MN opinion. Measured: 31% of all rule cites are
    that one string, 85% of them in the first 400 characters, while
    every other rule cite spreads flat through the document. It is a
    publication-status notice, not the court engaging with a rule --
    counted plainly it would make 136.01 the most-cited rule in
    Minnesota by an order of magnitude. The row is KEPT (we do not
    discard the court's own text) and flagged, so leaderboards and
    "cited by" counts can exclude it while nothing is silently dropped.
    """

    opinion = models.ForeignKey(
        "Opinion",
        on_delete=models.CASCADE,
        related_name="rule_citations",
    )
    reference_slug = models.CharField(
        max_length=64,
        db_index=True,
        help_text=(
            "Normalized lowercase rule reference, URL-safe. "
            "e.g. 'minn.r.civ.app.p.136.01.subd.1' or 'minn.r.admin.3310.2921'."
        ),
    )
    reference_display = models.CharField(
        max_length=128,
        help_text="Canonical display form, e.g. 'Minn. R. Civ. App. P. 136.01, subd. 1(c)'.",
    )
    rule_set = models.CharField(
        max_length=24,
        db_index=True,
        help_text="Which body of rules: civ.app.p, civ.p, crim.p, evid, ... or 'admin'.",
    )
    rule_number = models.CharField(
        max_length=16,
        db_index=True,
        help_text="Rule number portion (136.01, 60.02, 404, 3310.2921).",
    )
    subdivision = models.CharField(
        max_length=16,
        blank=True,
        default="",
        help_text="subd. N for court rules, subp. N for administrative. Blank when absent.",
    )
    subsection = models.CharField(
        max_length=16,
        blank=True,
        default="",
        help_text="Parenthetical subsection, e.g. the 'c' of 136.01, subd. 1(c). Display-only.",
    )
    is_boilerplate = models.BooleanField(
        default=False,
        help_text=(
            "True when this occurrence is the nonprecedential-opinion "
            "disclaimer rather than a substantive citation. Kept, not dropped."
        ),
    )
    text_offset = models.IntegerField(
        default=0,
        help_text="Character offset in opinion.raw_text where this citation starts.",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [
            models.Index(fields=["reference_slug"]),
            models.Index(fields=["rule_set", "rule_number"]),
            models.Index(fields=["reference_slug", "is_boilerplate"],
                         name="rule_slug_boiler_idx"),
        ]
        ordering = ["opinion", "text_offset"]

    def __str__(self):
        return self.reference_display


class OpinionCitation(models.Model):
    """A citation FROM one opinion TO another case -- a citation-graph edge.

    ``citing_opinion`` references ``cited_reference`` (a reporter cite). When
    that cite resolves to an opinion in our corpus, ``cited_opinion`` is set
    (an INTERNAL edge); otherwise it stays null (external authority -- federal,
    other-state, or an NH opinion we don't hold). Built by
    ``extract_citations``; the extractor dedups to one row per
    (citing_opinion, cited_reference). This is DocketDrift's KeyCite/Shepard's
    layer -- "who cites this, and how."
    """

    class Treatment(models.TextChoices):
        CITED = "CITED", "Cited"
        FOLLOWED = "FOLLOWED", "Followed"
        DISTINGUISHED = "DISTINGUISHED", "Distinguished"
        OVERRULED = "OVERRULED", "Overruled"
        CRITICIZED = "CRITICIZED", "Criticized"
        EXPLAINED = "EXPLAINED", "Explained"

    class Source(models.TextChoices):
        BULK = "bulk", "CourtListener bulk citation map"
        EXTRACTED = "extracted", "Extracted from this opinion's text"

    cited_reference = models.CharField(
        max_length=64,
        db_index=True,
        help_text="Reporter cite as referenced, e.g. '2026 N.H. 7'. Always set.",
    )
    source = models.CharField(
        max_length=16,
        choices=Source.choices,
        default=Source.EXTRACTED,
        help_text=(
            "Where this edge came from. 'bulk' = CourtListener's citation-map "
            "export (load_citation_edges): resolved against THEIR full corpus, "
            "so it can reach cases we don't hold, but carries no context quote "
            "and no treatment. 'extracted' = parsed from the citing opinion's "
            "own text (extract_citations): carries a quote and a classified "
            "treatment, and is the only source that can cover opinions "
            "CourtListener has no data for. Both are kept -- the two sources "
            "resolve different things, so neither supersedes the other. "
            "Display prefers 'extracted' when both describe the same pair."
        ),
    )
    treatment = models.CharField(
        max_length=16,
        choices=Treatment.choices,
        default=Treatment.CITED,
        db_index=True,
        help_text="How the citing opinion treats the cited case (Phase 14b classifier; default CITED).",
    )
    context = models.TextField(
        blank=True,
        default="",
        help_text="Text window around the citation -- for treatment cues + display.",
    )
    context_quote = models.TextField(
        blank=True,
        default="",
        help_text=(
            "Clean, sentence-trimmed passage from the CITING opinion that "
            "states the proposition this case is cited for -- the public "
            '"How this document has been cited" quote (Google-Scholar style). '
            "Set by the extractor; empty when no clean sentence was found."
        ),
    )
    context_embedding = models.JSONField(
        null=True,
        blank=True,
        help_text=(
            "voyage-law-2 embedding of context_quote (1024 floats), set by "
            "embed_citations. Null until embedded. Used only to cluster "
            "near-identical citing passages (cluster_citations); not indexed "
            "and never read at request time."
        ),
    )
    cluster_label = models.PositiveIntegerField(
        null=True,
        blank=True,
        db_index=True,
        help_text=(
            "Index of the similar-passage cluster this edge belongs to, "
            "WITHIN its cited_opinion's incoming citations. Set by "
            "cluster_citations; null until clustered or for external edges."
        ),
    )
    is_cluster_lead = models.BooleanField(
        default=False,
        db_index=True,
        help_text=(
            "True for the one representative edge per cluster -- the quote "
            'shown in "How this document has been cited"; the rest are '
            'counted as "and N similar citations".'
        ),
    )
    text_offset = models.IntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    cited_opinion = models.ForeignKey(
        "Opinion",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="citations_received",
        help_text="Resolved target opinion in our corpus; null for external authority.",
    )
    citing_opinion = models.ForeignKey(
        "Opinion",
        on_delete=models.CASCADE,
        related_name="citations_made",
    )

    class Meta:
        ordering = ["citing_opinion", "text_offset"]

    def __str__(self):
        target = self.cited_opinion_id or self.cited_reference
        return f"{self.citing_opinion_id} -> {target} ({self.treatment})"


class ParallelCite(models.Model):
    """Every reporter citation an opinion is known by -- not just the best one.

    ``Opinion.reporter_cite`` holds ONE canonical cite, which is what the
    opinion header displays. But a published opinion is routinely citable
    several ways: Arizona cases carry both a Pacific cite (``202 P.3d 1150``)
    and an official one (``221 Ariz. 236``); Minnesota carries N.W.2d plus
    ``123 Minn. 456``. ``load_reporter_cites`` kept whichever CourtListener
    listed first, so for Arizona we kept Pacific almost every time.

    That single choice is why the Arizona citation graph could not be built:
    measured on 700 AZ opinions, the official ``123 Ariz.`` form is the MOST
    common way AZ opinions cite each other (present in 87% of them) and
    resolved at **0%**, because only 151 of our 27,201 AZ cites were official.
    This table holds all of them so a citation in either form resolves to the
    same opinion.

    A separate table rather than more columns on Opinion: that table is 2.75GB,
    and adding an indexed column to it is the operation that ran 9+ hours
    unkillably during the VECTOR INDEX attempt. This one is small, indexed on
    ``cite`` for resolution lookups, and cheap to rebuild.
    """

    opinion = models.ForeignKey(
        "Opinion", on_delete=models.CASCADE, related_name="parallel_cites",
    )
    cite = models.CharField(
        max_length=64,
        db_index=True,
        help_text="Full citation as '<volume> <reporter> <page>', e.g. '221 Ariz. 236'.",
    )
    reporter = models.CharField(
        max_length=32,
        blank=True,
        default="",
        help_text="Reporter abbreviation alone, e.g. 'Ariz.', 'P.3d', 'N.W.2d'.",
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["opinion", "cite"], name="uniq_parallel_cite_per_opinion",
            )
        ]
        indexes = [models.Index(fields=["cite"], name="parallelcite_cite_idx")]

    def __str__(self):
        return f"{self.opinion_id}: {self.cite}"


class Tag(models.Model):
    """Editorial tag applied to opinions.

    Controlled vocabulary -- the maintainer adds new tags via admin or
    via a seed migration. Tags are categorized so the public browse
    page can group them, and so the maintainer can mentally separate
    "doctrine" tags (Fourth Amendment, due process) from "procedural"
    ones (en banc, summary judgment).

    Slug is the PK so URLs stay stable even if the label changes
    (e.g. ``/mn/tag/fourth-amendment/``). Public-facing.
    """

    class Category(models.TextChoices):
        DOCTRINE = "doctrine", "Doctrine"
        SUBJECT = "subject", "Subject matter"
        PROCEDURAL = "procedural", "Procedural"
        POSTURE = "posture", "Posture / significance"

    slug = models.SlugField(
        primary_key=True,
        max_length=64,
        help_text="URL-safe identifier; used in /tag/<slug>/. Stable; don't change.",
    )
    label = models.CharField(
        max_length=100,
        help_text="Display name shown in chips, browse pages, admin lists.",
    )
    category = models.CharField(
        max_length=24,
        choices=Category.choices,
        default=Category.DOCTRINE,
        db_index=True,
        help_text="Groups tags on the browse page; mental scaffolding for the editor.",
    )
    description = models.TextField(
        blank=True,
        default="",
        help_text="Brief explanation of what this tag covers. Shown on browse pages.",
    )
    embedding = models.JSONField(
        null=True,
        blank=True,
        help_text=(
            "voyage-law-2 embedding of (label + description), input_type='document'. "
            "1024 floats, stored as JSON because the Tag table is tiny (~30-200 rows) "
            "and indexed similarity search isn't needed -- we cosine-compare in Python "
            "against opinion embeddings during suggest_tags. Null until embed_tags has "
            "embedded this tag; suggestion logic skips unembedded tags silently."
        ),
    )
    embedded_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="When this tag was last embedded. Used by embed_tags to skip re-embedding.",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["category", "label"]
        indexes = [
            models.Index(fields=["category", "label"]),
        ]

    def __str__(self):
        return f"{self.label} ({self.get_category_display()})"


class TagSuggestion(models.Model):
    """A computed candidate (Opinion, Tag) pair from semantic similarity.

    Each opinion -> tag suggestion is scored by cosine similarity of their
    embeddings. The maintainer reviews pending suggestions in the bulk-review
    admin (Sprint 1C) and either accepts (which adds the tag to the opinion)
    or rejects (which records the negative so we don't re-suggest).

    Above ``TAG_SUGGESTION_AUTO_APPLY_THRESHOLD`` the suggestion is applied
    automatically and recorded as ``AUTO_APPLIED`` (visible in the admin so
    the maintainer can audit if confidence calibration drifts).

    Unique constraint on (opinion, tag) keeps suggest_tags idempotent --
    re-runs find existing suggestions and skip them; rejected suggestions
    are recorded with status=REJECTED and stay that way.
    """

    class Status(models.TextChoices):
        PENDING = "pending", "Pending review"
        ACCEPTED = "accepted", "Accepted (tag applied)"
        REJECTED = "rejected", "Rejected"
        AUTO_APPLIED = "auto_applied", "Auto-applied (high confidence)"

    opinion = models.ForeignKey(
        Opinion,
        on_delete=models.CASCADE,
        related_name="tag_suggestions",
    )
    tag = models.ForeignKey(
        Tag,
        on_delete=models.CASCADE,
        related_name="suggestions",
    )
    confidence = models.FloatField(
        help_text="Cosine similarity 0.0-1.0 between opinion + tag embeddings at scoring time.",
    )
    status = models.CharField(
        max_length=16,
        choices=Status.choices,
        default=Status.PENDING,
        db_index=True,
    )
    reviewed_at = models.DateTimeField(null=True, blank=True)
    reviewed_by = models.CharField(
        max_length=120,
        blank=True,
        default="",
        help_text="Username of the editor who accepted/rejected this suggestion.",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = [("opinion", "tag")]
        ordering = ["-confidence"]
        indexes = [
            models.Index(fields=["status", "-confidence"]),
            models.Index(fields=["tag", "status"]),
        ]

    def __str__(self):
        return f"{self.opinion_id} -> {self.tag_id} ({self.confidence:.2f}, {self.status})"



class StateRequest(models.Model):
    """A reader's request to add their state's appellate corpus.

    Surfaced on the apex page so visitors who don't see their state get a
    way to register interest without emailing the maintainer. The admin
    list groups these so we can see which states have the most demand and
    prioritize expansion accordingly.

    No auth required to submit (public CTA), so we keep the surface area
    small: state_name (free-text -- could be "California", "CA", "PR"),
    optional email for follow-up, optional notes for context. ip_address
    is admin-only and exists for anti-spam triage; never displayed.
    """

    state_name = models.CharField(
        max_length=64,
        help_text="What the user typed -- could be 'California', 'CA', 'Puerto Rico'.",
    )
    email = models.EmailField(
        blank=True,
        default="",
        help_text="Optional. If provided, we'll email when their state goes live.",
    )
    notes = models.TextField(
        blank=True,
        default="",
        help_text="Optional. Anything the requester wants to tell us.",
    )
    ip_address = models.GenericIPAddressField(
        null=True,
        blank=True,
        help_text="For anti-spam triage. Admin-only; never shown publicly.",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["state_name"]),
            models.Index(fields=["-created_at"]),
        ]

    def __str__(self):
        return f"{self.state_name} requested {self.created_at:%Y-%m-%d}"


class ParseLog(models.Model):
    """Audit trail for opinion parser runs.

    Records which parser version ran against which Opinion text, what it
    extracted, and what fields it couldn't fill in. Lets us:
    - Sort opinions by parse completeness (find rows needing human review).
    - Catch quality regressions when we tweak parser rules between versions.
    - Skip re-parsing unchanged text via the raw_text_sha256 cache key.
    """

    opinion = models.ForeignKey(
        "Opinion",
        on_delete=models.CASCADE,
        related_name="parse_logs",
    )
    parser_state = models.CharField(
        max_length=2,
        help_text="State code (e.g. 'MN') of the parser that ran.",
    )
    parser_version = models.CharField(
        max_length=16,
        default="v1",
        help_text="Bumped when parser rules change in a way that affects output.",
    )
    extracted = models.JSONField(
        default=dict,
        help_text="The full ParsedOpinion serialized as JSON (release_date is ISO).",
    )
    missing_fields = models.JSONField(
        default=list,
        help_text="Tracked top-level fields the parser couldn't fill in.",
    )
    raw_text_sha256 = models.CharField(
        max_length=64,
        help_text="SHA-256 of raw_text at parse time. Used to skip re-parses of unchanged text.",
    )
    duration_ms = models.IntegerField(
        default=0,
        help_text="Wall-clock parse time in milliseconds.",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["parser_state", "-created_at"]),
            models.Index(fields=["opinion", "-created_at"]),
        ]

    def __str__(self):
        return (
            f"ParseLog({self.parser_state}/{self.parser_version}) "
            f"for opinion {self.opinion_id}"
        )


class RemovalRequest(models.Model):
    """An internal, admin-only note that someone asked us to remove or
    de-index a specific opinion.

    Purpose is operational, not editorial: when the same page comes up
    twice, or when a request arrives about an opinion that has already
    been looked at, the maintainer needs to see that immediately rather
    than reconstructing it from email. It changes NOTHING about how the
    opinion is served -- no noindex, no suppression, no public marker.
    The public answer to a removal request lives at ``/takedown/`` and is
    unchanged by this row existing.

    A SEPARATE TABLE, not columns on Opinion. ``opinions_opinion`` is
    2.75GB and an indexed ADD COLUMN there is the multi-hour rebuild
    documented in the VECTOR INDEX gotcha (migration 0026 took 39 minutes
    for seven columns). This table is tiny, so the migration is instant
    and a second request about the same opinion is just another row.

    ON WHAT IS STORED. Deliberately minimal. ``requester`` is a short
    label so repeat correspondence can be recognized -- not a contact
    record -- and there is no field for the message body, the sender's
    address, or anything else that arrives with a request. Keep it that
    way: the project's rule is that we cannot produce what we never
    stored, and a removal request is a record ABOUT a named person who
    is usually the subject of the opinion. If a particular matter needs
    a paper trail beyond a line of notes, that belongs in the
    maintainer's own files, not in the corpus database.

    NEVER render any of this publicly. No view, template, sitemap,
    JSON-LD block or MCP tool reads this model, and that is the whole
    safety property -- it holds by construction because nothing outside
    ``admin.py`` queries it.
    """

    class Status(models.TextChoices):
        RECEIVED = "received", "Received -- not yet answered"
        DECLINED = "declined", "Declined (per /takedown/ policy)"
        CORRECTED = "corrected", "Declined, but we fixed an error they found"
        DEINDEXED = "deindexed", "De-indexed (rare, discretionary)"
        SEALED = "sealed", "Removed under a sealing order"
        WITHDRAWN = "withdrawn", "Withdrawn / no further contact"

    opinion = models.ForeignKey(
        "Opinion", on_delete=models.CASCADE, related_name="removal_requests",
    )
    received_on = models.DateField(
        help_text="Date the request arrived.",
    )
    status = models.CharField(
        max_length=16,
        choices=Status.choices,
        default=Status.RECEIVED,
        db_index=True,
    )
    requester = models.CharField(
        max_length=120,
        blank=True,
        default="",
        help_text=(
            "Short label only, so a repeat request is recognizable "
            "(usually the party named in the opinion). Not a contact record "
            "-- do not paste addresses or message text here."
        ),
    )
    notes = models.TextField(
        blank=True,
        default="",
        help_text=(
            "Internal reasoning: what was asked, what we did, and whether any "
            "factual error was identified and fixed. Never shown publicly."
        ),
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-received_on", "-id"]
        indexes = [
            models.Index(fields=["opinion"], name="removalreq_opinion_idx"),
        ]
        verbose_name = "removal / de-indexing request"
        verbose_name_plural = "removal / de-indexing requests"

    def __str__(self):
        who = self.requester or "unattributed"
        return f"{who} re opinion {self.opinion_id} ({self.get_status_display()})"


class ExploreTagCount(models.Model):
    """How many of a state's opinions contain each explore-tags phrase.

    Sizes the sidebar tag cloud. Until 2026-12-15 the cloud ran 20
    exact-phrase FULLTEXT COUNTs per state, each filtered to the state's
    courts. Phrase matching is slow on this server and the court filter
    reads a row for every corpus-wide match, so most counts hit their
    10-second bound and the cloud showed 0-3 of 20 tags (MN: none).

    These totals are built once by reading every opinion
    (``count_explore_tags``), then extended with only the NEW opinions on
    each heartbeat tick, so the cloud becomes a 20-row lookup. A separate
    small table for the usual reason: nothing here may touch the 2.75GB
    opinions table's schema.

    If ``EXPLORE_TAGS`` changes, run ``count_explore_tags --rebuild``.
    """

    state = models.ForeignKey(
        "State", on_delete=models.CASCADE, related_name="explore_tag_counts",
    )
    tag = models.CharField(max_length=64)
    count = models.PositiveIntegerField(default=0)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["state", "tag"], name="uniq_explore_tag_state"),
        ]

    def __str__(self):
        return f"{self.state_id} {self.tag}: {self.count}"


class ExploreTagSweep(models.Model):
    """Singleton cursor for ``count_explore_tags``: every opinion with
    ``id <= through_pk`` has been counted into ``ExploreTagCount``.

    The cursor moves in the SAME transaction as the counts it covers, so a
    killed run can never count a window twice or skip one.
    ``first_completed_at`` stays NULL until the first full sweep reaches
    the newest opinion; the cloud is not shown before then, because a
    half-swept corpus would size the chips by whichever years were read
    first.
    """

    through_pk = models.BigIntegerField(default=0)
    first_completed_at = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"explore-tag sweep through pk {self.through_pk}"

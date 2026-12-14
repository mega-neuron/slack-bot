from datetime import datetime
from enum import StrEnum

from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    pass


class CallStatus(StrEnum):
    AWAITING_ARTIFACTS = "awaiting_artifacts"  # meeting ended; transcript/recording not ready yet
    TRANSCRIBED = "transcribed"
    ANALYZED = "analyzed"
    SKIPPED = "skipped"  # not a sales call (internal meeting, no calendar event, title filter)
    NO_RECORDING = "no_recording"
    FAILED = "failed"


class TranscriptSource(StrEnum):
    MEET = "meet"
    DEEPGRAM = "deepgram"
    IMPORT = "import"  # transcript file loaded with `salesbot import-call`


class Rep(Base):
    __tablename__ = "reps"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    google_email: Mapped[str] = mapped_column(String(320), unique=True)
    slack_user_id: Mapped[str | None] = mapped_column(String(32))
    role: Mapped[str] = mapped_column(String(20), default="rep")  # rep | manager
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    takes_calls: Mapped[bool] = mapped_column(Boolean, default=True)

    calls: Mapped[list["Call"]] = relationship(back_populates="rep")


class Call(Base):
    __tablename__ = "calls"

    id: Mapped[int] = mapped_column(primary_key=True)
    conference_record: Mapped[str] = mapped_column(String(200), unique=True)  # "conferenceRecords/abc"
    meeting_code: Mapped[str | None] = mapped_column(String(50))
    calendar_event_id: Mapped[str | None] = mapped_column(String(200))
    rep_id: Mapped[int | None] = mapped_column(ForeignKey("reps.id"), index=True)
    title: Mapped[str | None] = mapped_column(String(500))
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    duration_sec: Mapped[int | None] = mapped_column(Integer)
    recording_file_id: Mapped[str | None] = mapped_column(String(200))
    recording_url: Mapped[str | None] = mapped_column(Text)
    prospect_phone: Mapped[str | None] = mapped_column(String(40))  # from the calendar invite description
    transcript_source: Mapped[str | None] = mapped_column(String(20))
    status: Mapped[str] = mapped_column(String(30), index=True)
    # Where the call card was posted in Slack; questions in that thread are about this call.
    slack_channel: Mapped[str | None] = mapped_column(String(32))
    slack_ts: Mapped[str | None] = mapped_column(String(32), index=True)
    status_reason: Mapped[str | None] = mapped_column(Text)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    rep: Mapped[Rep | None] = relationship(back_populates="calls")
    participants: Mapped[list["CallParticipant"]] = relationship(
        back_populates="call", cascade="all, delete-orphan"
    )
    transcript: Mapped["Transcript | None"] = relationship(back_populates="call", cascade="all, delete-orphan")
    analysis: Mapped["CallAnalysis | None"] = relationship(back_populates="call", cascade="all, delete-orphan")
    matches: Mapped[list["DealMatch"]] = relationship(back_populates="call", cascade="all, delete-orphan")

    @property
    def external_participants(self) -> list["CallParticipant"]:
        return [p for p in self.participants if not p.is_internal]


class CallParticipant(Base):
    __tablename__ = "call_participants"

    id: Mapped[int] = mapped_column(primary_key=True)
    call_id: Mapped[int] = mapped_column(ForeignKey("calls.id", ondelete="CASCADE"), index=True)
    name: Mapped[str | None] = mapped_column(String(300))
    email: Mapped[str | None] = mapped_column(String(320), index=True)
    is_internal: Mapped[bool] = mapped_column(Boolean)
    source: Mapped[str] = mapped_column(String(20))  # calendar | meet

    call: Mapped[Call] = relationship(back_populates="participants")


class Transcript(Base):
    __tablename__ = "transcripts"
    # Full-text index used by the question bot's search_transcripts tool (Postgres only).
    __table_args__ = (
        Index("ix_transcripts_fts", text("to_tsvector('english'::regconfig, full_text)"), postgresql_using="gin").ddl_if(
            dialect="postgresql"
        ),
    )

    call_id: Mapped[int] = mapped_column(ForeignKey("calls.id", ondelete="CASCADE"), primary_key=True)
    # [{"speaker": str, "start": float seconds from call start, "text": str}, ...]
    segments: Mapped[list[dict]] = mapped_column(JSONB)
    full_text: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    call: Mapped[Call] = relationship(back_populates="transcript")


class CallAnalysis(Base):
    __tablename__ = "call_analyses"

    call_id: Mapped[int] = mapped_column(ForeignKey("calls.id", ondelete="CASCADE"), primary_key=True)
    is_sales_call: Mapped[bool] = mapped_column(Boolean, default=True)
    summary: Mapped[str] = mapped_column(Text)
    prospect_name: Mapped[str | None] = mapped_column(String(300))
    prospect_company: Mapped[str | None] = mapped_column(String(300))
    prospect_email: Mapped[str | None] = mapped_column(String(320))
    ai_outcome: Mapped[str] = mapped_column(String(30), index=True)
    outcome_evidence: Mapped[str | None] = mapped_column(Text)
    primary_objection_category: Mapped[str] = mapped_column(String(30), index=True)
    objections: Mapped[list[dict]] = mapped_column(JSONB, default=list)
    not_closed_reasons: Mapped[list[str]] = mapped_column(JSONB, default=list)
    next_steps: Mapped[list[str]] = mapped_column(JSONB, default=list)
    model: Mapped[str] = mapped_column(String(100))
    prompt_version: Mapped[str] = mapped_column(String(20))
    analyzed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    call: Mapped[Call] = relationship(back_populates="analysis")


class QaTurn(Base):
    """One question and answer in a Slack thread, kept so follow-up questions have context."""

    __tablename__ = "qa_turns"

    id: Mapped[int] = mapped_column(primary_key=True)
    channel: Mapped[str] = mapped_column(String(32))
    thread_ts: Mapped[str] = mapped_column(String(32), index=True)
    slack_user_id: Mapped[str | None] = mapped_column(String(32))
    question: Mapped[str] = mapped_column(Text)
    answer: Mapped[str] = mapped_column(Text)
    source_call_ids: Mapped[list[int]] = mapped_column(JSONB, default=list)
    model: Mapped[str | None] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class MatchStatus(StrEnum):
    CONFIRMED = "confirmed"  # counts as a closed deal
    NEEDS_REVIEW = "needs_review"  # uncertain; a manager must confirm
    REJECTED = "rejected"  # never re-proposed for this call/payment pair


class Payment(Base):
    """Mirror of a payment record in Airtable."""

    __tablename__ = "payments"

    id: Mapped[int] = mapped_column(primary_key=True)
    airtable_record_id: Mapped[str] = mapped_column(String(40), unique=True)
    email: Mapped[str | None] = mapped_column(String(320))
    email_normalized: Mapped[str | None] = mapped_column(String(320), index=True)
    phone: Mapped[str | None] = mapped_column(String(60))
    phone_normalized: Mapped[str | None] = mapped_column(String(20), index=True)
    name: Mapped[str | None] = mapped_column(String(300))
    amount: Mapped[float | None] = mapped_column(Numeric(14, 2))
    product: Mapped[str | None] = mapped_column(String(300))
    paid_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    synced_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())

    matches: Mapped[list["DealMatch"]] = relationship(back_populates="payment", cascade="all, delete-orphan")


class DealMatch(Base):
    """Links a payment to the sales call that won it."""

    __tablename__ = "deal_matches"
    __table_args__ = (UniqueConstraint("payment_id", "call_id", name="uq_deal_matches_payment_call"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    payment_id: Mapped[int] = mapped_column(ForeignKey("payments.id", ondelete="CASCADE"), index=True)
    call_id: Mapped[int] = mapped_column(ForeignKey("calls.id", ondelete="CASCADE"), index=True)
    method: Mapped[str] = mapped_column(String(20))  # email | phone | domain_name | name | manual
    confidence: Mapped[str] = mapped_column(String(10))  # high | medium | low
    status: Mapped[str] = mapped_column(String(20), index=True)
    reviewed_by: Mapped[str | None] = mapped_column(String(64))
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    payment: Mapped[Payment] = relationship(back_populates="matches")
    call: Mapped[Call] = relationship(back_populates="matches")


class ReviewKind(StrEnum):
    MATCH = "match"  # uncertain payment match to confirm or reject
    UNIDENTIFIED = "unidentified"  # no prospect email or phone, so payments can't be checked
    AI_CLOSED_NO_PAYMENT = "ai_closed_no_payment"  # AI judged the call closed, but no payment was found
    PAID_BUT_AI_LOST = "paid_but_ai_lost"  # payment matched to a call the AI judged lost


class ReviewItem(Base):
    """Something a manager should look at, posted to the review channel."""

    __tablename__ = "review_items"
    __table_args__ = (UniqueConstraint("kind", "call_id", "match_id", name="uq_review_items_kind_call_match"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(30))
    call_id: Mapped[int] = mapped_column(ForeignKey("calls.id", ondelete="CASCADE"), index=True)
    match_id: Mapped[int | None] = mapped_column(ForeignKey("deal_matches.id", ondelete="CASCADE"))
    resolved: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    resolution: Mapped[str | None] = mapped_column(String(200))
    slack_channel: Mapped[str | None] = mapped_column(String(32))
    slack_ts: Mapped[str | None] = mapped_column(String(32))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    call: Mapped[Call] = relationship()
    match: Mapped[DealMatch | None] = relationship()

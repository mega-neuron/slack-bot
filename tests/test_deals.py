import json
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import select

from app.db.models import Call, CallAnalysis, CallParticipant, DealMatch, MatchStatus, Payment, Rep, ReviewItem
from app.deals.airtable_sync import parse_amount, parse_paid_at, sync_payments
from app.deals.matcher import match_payments
from app.deals.normalize import extract_phones, name_similarity, normalize_email, normalize_phone
from app.deals.review import ReviewError, apply_review_action, can_review, link_payment, refresh_review_items
from app.deals.status import DealStatus, deal_statuses
from app.qa.tools import ToolContext, run_tool
from app.reports.weekly import build_weekly_report
from app.slack.blocks import review_item_blocks, weekly_report_blocks

NOW = datetime(2026, 12, 11, 12, tzinfo=UTC)
TZ = "America/New_York"


@pytest.fixture
def airtable(monkeypatch):
    monkeypatch.setenv("AIRTABLE_TOKEN", "pat_test")
    monkeypatch.setenv("AIRTABLE_BASE_ID", "appTest")
    monkeypatch.setenv("AIRTABLE_TABLE", "Payments")
    from app.config import get_settings

    get_settings.cache_clear()


@pytest.fixture
def rep(session):
    rep = Rep(name="John Smith", google_email="john@acme.com", slack_user_id="UJOHN", role="rep", active=True, takes_calls=True)
    session.add(rep)
    session.flush()
    return rep


def make_call(session, rep, days_ago, name="Jane Buyer", email="jane@buyer.co", outcome="follow_up", phone=None, prospect_email=""):
    call = Call(
        conference_record=f"conferenceRecords/{days_ago}-{name}-{email}",
        rep=rep, started_at=NOW - timedelta(days=days_ago), status="analyzed", attempts=0, prospect_phone=phone,
    )
    if email:
        call.participants.append(CallParticipant(name=name, email=email, is_internal=False, source="calendar"))
    call.participants.append(CallParticipant(name=rep.name, email=rep.google_email, is_internal=True, source="calendar"))
    call.analysis = CallAnalysis(
        summary="s", prospect_name=name, prospect_email=prospect_email, ai_outcome=outcome, primary_objection_category="none",
        objections=[], not_closed_reasons=[], next_steps=[], model="m", prompt_version="v1",
    )
    session.add(call)
    session.flush()
    return call


def make_payment(session, days_ago, email=None, name=None, phone=None, record=None, amount=500):
    payment = Payment(
        airtable_record_id=record or f"rec{days_ago}{email or name or phone}",
        email=email, email_normalized=normalize_email(email), phone=phone, phone_normalized=normalize_phone(phone),
        name=name, amount=Decimal(amount), paid_at=NOW - timedelta(days=days_ago),
    )
    session.add(payment)
    session.flush()
    return payment


def matches(session):
    return {(m.payment_id, m.call_id): (m.method, m.status) for m in session.scalars(select(DealMatch))}


# ---------- normalization ----------


def test_email_normalization():
    assert normalize_email(" J.Doe+promo@GoogleMail.com ") == "jdoe@gmail.com"
    assert normalize_email("Jane.Buyer+x@Buyer.co") == "jane.buyer@buyer.co"  # dots only ignored for Gmail
    assert normalize_email("not-an-email") is None


def test_phone_normalization_and_extraction():
    assert normalize_phone("+1 (555) 010-2030") == normalize_phone("555.010.2030") == "5550102030"
    assert normalize_phone("12345") is None
    text = "Booked via form.\nPhone: +1 555-010-2030\nCompany size: 50\nhttps://x.com/12345678901"
    assert extract_phones(text) == ["5550102030"]


def test_name_similarity_ignores_case_accents_and_order():
    assert name_similarity("José García", "garcia jose") == 1.0
    assert name_similarity("Jane Buyer", "Jane Byer") >= 0.9
    assert name_similarity("Jane Buyer", "John Smith") < 0.6


# ---------- Airtable parsing and sync ----------


def test_parse_amount_and_dates():
    assert parse_amount("$1,250.50") == Decimal("1250.50")
    assert parse_amount([99]) == Decimal("99")
    assert parse_amount(None) is None
    assert parse_paid_at("2026-12-05", "2026-12-06T10:00:00.000Z", TZ).isoformat() == "2026-12-05T00:00:00-05:00"
    assert parse_paid_at("2026-12-05T15:30:00.000Z", "x", TZ) == datetime(2026, 12, 5, 15, 30, tzinfo=UTC)
    assert parse_paid_at(None, "2026-12-06T10:00:00.000Z", TZ) == datetime(2026, 12, 6, 10, tzinfo=UTC)


def test_sync_upserts_and_deletes(session):
    records = [
        {"id": "rec1", "createdTime": "2026-12-01T00:00:00.000Z",
         "fields": {"Email": ["Jane@Buyer.co"], "Name": "Jane Buyer", "Amount": 500, "Payment Date": "2026-12-02"}},
        {"id": "rec2", "createdTime": "2026-12-01T00:00:00.000Z", "fields": {"Phone": "+1 555 010 2030"}},
        {"id": "rec3", "createdTime": "2026-12-01T00:00:00.000Z", "fields": {"Notes": "no identity"}},
    ]
    summary = sync_payments(session, records)
    assert (summary.created, summary.skipped) == (2, 1)
    p1 = session.scalar(select(Payment).where(Payment.airtable_record_id == "rec1"))
    assert (p1.email_normalized, p1.amount) == ("jane@buyer.co", Decimal("500"))
    assert session.scalar(select(Payment).where(Payment.airtable_record_id == "rec2")).phone_normalized == "5550102030"

    summary = sync_payments(session, records[:1])
    assert (summary.updated, summary.deleted) == (1, 1)
    assert session.scalars(select(Payment.airtable_record_id)).all() == ["rec1"]


# ---------- matching ----------


def test_email_match_is_confirmed(session, rep, airtable):
    call = make_call(session, rep, days_ago=5)
    payment = make_payment(session, days_ago=2, email="JANE@buyer.co")
    summary = match_payments(session)
    assert summary.confirmed == 1
    assert matches(session) == {(payment.id, call.id): ("email", "confirmed")}


def test_prospect_email_stated_on_call_matches(session, rep, airtable):
    call = make_call(session, rep, days_ago=5, email=None, prospect_email="jane.b@gmail.com")
    payment = make_payment(session, days_ago=1, email="janeb@gmail.com")
    match_payments(session)
    assert matches(session) == {(payment.id, call.id): ("email", "confirmed")}


def test_phone_match_is_confirmed(session, rep, airtable):
    call = make_call(session, rep, days_ago=5, email=None, phone="5550102030")
    payment = make_payment(session, days_ago=1, phone="+1 (555) 010-2030")
    match_payments(session)
    assert matches(session) == {(payment.id, call.id): ("phone", "confirmed")}


def test_same_company_and_name_needs_review(session, rep, airtable):
    call = make_call(session, rep, days_ago=5, name="Jane Buyer", email="jane@buyer.co")
    payment = make_payment(session, days_ago=1, email="accounts@buyer.co", name="Jane Buyer")
    match_payments(session)
    assert matches(session) == {(payment.id, call.id): ("domain_name", "needs_review")}


def test_name_only_needs_review_and_free_mail_is_not_a_company(session, rep, airtable):
    call = make_call(session, rep, days_ago=5, name="Jane Buyer", email="jane@gmail.com")
    payment = make_payment(session, days_ago=1, email="other@gmail.com", name="jane buyer")
    match_payments(session)
    assert matches(session) == {(payment.id, call.id): ("name", "needs_review")}


def test_payment_outside_window_or_before_call_is_unmatched(session, rep, airtable):
    make_call(session, rep, days_ago=50)  # paid 45 days after: outside 30-day window
    make_payment(session, days_ago=5, email="jane@buyer.co")
    make_call(session, rep, days_ago=3, email="early@buyer.co")
    make_payment(session, days_ago=6, email="early@buyer.co")  # paid before the call
    summary = match_payments(session)
    assert summary.unmatched_payments == 2 and not matches(session)


def test_most_recent_call_before_payment_gets_credit(session, rep, airtable):
    make_call(session, rep, days_ago=20)
    second = make_call(session, rep, days_ago=8, name="Jane Buyer ")
    make_call(session, rep, days_ago=1, name="Jane  Buyer")  # after the payment
    payment = make_payment(session, days_ago=3, email="jane@buyer.co")
    match_payments(session)
    assert matches(session) == {(payment.id, second.id): ("email", "confirmed")}


def test_strong_method_beats_more_recent_weak_match(session, rep, airtable):
    by_email = make_call(session, rep, days_ago=10, email="jane@buyer.co")
    make_call(session, rep, days_ago=2, email="someone@else.com", name="Jane Buyer")
    payment = make_payment(session, days_ago=1, email="jane@buyer.co", name="Jane Buyer")
    match_payments(session)
    assert matches(session) == {(payment.id, by_email.id): ("email", "confirmed")}


def test_matched_payment_is_not_rematched_and_rejected_pair_is_skipped(session, rep, airtable):
    older = make_call(session, rep, days_ago=10)
    newer = make_call(session, rep, days_ago=4, name="Jane B.")
    payment = make_payment(session, days_ago=1, email="jane@buyer.co")
    match_payments(session)
    assert match_payments(session).confirmed == 0  # already attributed

    session.scalar(select(DealMatch)).status = MatchStatus.REJECTED
    session.flush()
    match_payments(session)
    assert matches(session) == {
        (payment.id, newer.id): ("email", "rejected"),
        (payment.id, older.id): ("email", "confirmed"),
    }


# ---------- deal status ----------


def test_deal_statuses(session, rep, airtable):
    closed = make_call(session, rep, days_ago=10, email="a@one.co")
    make_payment(session, days_ago=8, email="a@one.co")
    earlier = make_call(session, rep, days_ago=20, email="a@one.co")  # same prospect, payment credited to later call
    review = make_call(session, rep, days_ago=10, name="Rita Review", email="rita@gmail.com")
    make_payment(session, days_ago=8, email="r@gmail.com", name="Rita Review")
    waiting = make_call(session, rep, days_ago=10, email="w@two.co")
    lapsed = make_call(session, rep, days_ago=40, email="l@three.co")
    unknown = make_call(session, rep, days_ago=10, email=None)
    match_payments(session)

    calls = [closed, earlier, review, waiting, lapsed, unknown]
    statuses = deal_statuses(session, calls, NOW)
    assert [statuses[c.id] for c in calls] == [
        DealStatus.CLOSED, DealStatus.WON_ON_LATER_CALL, DealStatus.NEEDS_REVIEW,
        DealStatus.AWAITING_PAYMENT, DealStatus.NO_PURCHASE, DealStatus.UNIDENTIFIED,
    ]


def test_without_airtable_closed_means_ai_outcome(session, rep):
    won = make_call(session, rep, days_ago=3, outcome="closed_on_call")
    other = make_call(session, rep, days_ago=3, outcome="verbal_commit", email="x@y.co")
    assert deal_statuses(session, [won, other]) == {won.id: DealStatus.CLOSED, other.id: DealStatus.NOT_CLOSED}


# ---------- review queue ----------


def test_review_items_created_for_each_problem(session, rep, airtable):
    make_call(session, rep, days_ago=10, name="Rita Review", email="rita@gmail.com")
    make_payment(session, days_ago=8, email="r@gmail.com", name="Rita Review")
    make_call(session, rep, days_ago=5, email=None)
    make_call(session, rep, days_ago=9, email="claims@closed.co", outcome="closed_on_call")
    make_call(session, rep, days_ago=2, email="recent@closed.co", outcome="closed_on_call")  # too recent to flag
    make_call(session, rep, days_ago=6, email="lost@paid.co", outcome="lost")
    make_payment(session, days_ago=4, email="lost@paid.co")
    match_payments(session)

    new, resolved = refresh_review_items(session, NOW)
    assert sorted(i.kind for i in new) == ["ai_closed_no_payment", "match", "paid_but_ai_lost", "unidentified"]
    assert refresh_review_items(session, NOW) == ([], [])  # idempotent


def test_review_item_auto_resolves_when_payment_arrives(session, rep, airtable):
    make_call(session, rep, days_ago=9, email="claims@closed.co", outcome="closed_on_call")
    new, _ = refresh_review_items(session, NOW)
    assert [i.kind for i in new] == ["ai_closed_no_payment"]

    make_payment(session, days_ago=1, email="claims@closed.co")
    match_payments(session)
    new, resolved = refresh_review_items(session, NOW)
    assert not new and [i.kind for i in resolved] == ["ai_closed_no_payment"]
    assert resolved[0].resolution.startswith("Resolved automatically")


def test_confirm_and_reject_review_actions(session, rep, airtable):
    call = make_call(session, rep, days_ago=10, name="Rita Review", email="rita@gmail.com")
    make_payment(session, days_ago=8, email="r@gmail.com", name="Rita Review")
    match_payments(session)
    item = refresh_review_items(session, NOW)[0][0]

    apply_review_action(session, item.id, "confirm", "UBOSS")
    assert item.resolved and item.resolution == "Confirmed by <@UBOSS>"
    assert deal_statuses(session, [call], NOW)[call.id] == DealStatus.CLOSED
    assert apply_review_action(session, item.id, "reject", "UBOSS").match.status == "confirmed"  # resolved items are final


def test_link_payment_by_email_and_record_id_moves_payment(session, rep, airtable):
    first = make_call(session, rep, days_ago=10, email=None)
    second = make_call(session, rep, days_ago=9, email=None, name="Other")
    payment = make_payment(session, days_ago=5, email="payer@x.co", record="recABC")

    link_payment(session, first.id, "Payer@X.co", "UBOSS")
    assert matches(session) == {(payment.id, first.id): ("manual", "confirmed")}
    link_payment(session, second.id, "recABC", "UBOSS")
    assert matches(session) == {
        (payment.id, first.id): ("manual", "rejected"),
        (payment.id, second.id): ("manual", "confirmed"),
    }
    with pytest.raises(ReviewError, match="No payment from"):
        link_payment(session, first.id, "nobody@x.co", "UBOSS")
    with pytest.raises(ReviewError, match="record ID"):
        link_payment(session, first.id, "garbage", "UBOSS")


def test_only_managers_review_when_managers_exist(session, rep):
    assert can_review(session, "UANYONE")  # no managers configured yet
    session.add(Rep(name="Boss", google_email="boss@acme.com", slack_user_id="UBOSS", role="manager", active=True, takes_calls=False))
    session.flush()
    assert can_review(session, "UBOSS") and not can_review(session, "UJOHN")


def test_review_blocks_have_buttons_until_resolved(session, rep, airtable):
    make_call(session, rep, days_ago=10, name="Rita Review", email="rita@gmail.com")
    make_payment(session, days_ago=8, email="r@gmail.com", name="Rita Review")
    match_payments(session)
    item = refresh_review_items(session, NOW)[0][0]
    blocks = review_item_blocks(item, TZ)
    assert "matched by *name*" in blocks[0]["text"]["text"]
    assert [b["action_id"] for b in blocks[1]["elements"]] == ["review_confirm", "review_reject"]
    apply_review_action(session, item.id, "reject", "UBOSS")
    blocks = review_item_blocks(item, TZ)
    assert blocks[-1]["type"] == "context" and "Rejected by <@UBOSS>" in blocks[-1]["elements"][0]["text"]


# ---------- report and question bot ----------


def test_weekly_report_uses_payments_and_excludes_unidentified(session, rep, airtable):
    paid = make_call(session, rep, days_ago=3, email="a@one.co", outcome="follow_up")
    make_payment(session, days_ago=1, email="a@one.co")
    make_call(session, rep, days_ago=4, email="b@two.co", outcome="closed_on_call")  # AI says closed, no payment
    make_call(session, rep, days_ago=5, email=None)
    match_payments(session)

    report = build_weekly_report(session, date(2026, 12, 12), TZ)
    john = report.reps[0]
    assert (john.calls, john.closed, john.unidentified, john.awaiting_payment) == (3, 1, 1, 1)
    assert john.close_rate == 0.5  # 1 closed of 2 checkable calls
    assert report.statuses[paid.id] == DealStatus.CLOSED
    notes = weekly_report_blocks(report)[-1]["elements"][0]["text"]
    assert "payment found in Airtable within 30 days" in notes
    assert "1 call(s) couldn't be checked" in notes and "1 call(s) have no payment yet" in notes


def test_tools_report_deal_status_and_payment(session, rep, airtable):
    call = make_call(session, rep, days_ago=3, email="a@one.co", outcome="follow_up")
    make_payment(session, days_ago=1, email="a@one.co", amount=1200)
    make_call(session, rep, days_ago=4, email=None)
    match_payments(session)
    ctx = ToolContext(session, TZ)

    detail = json.loads(run_tool(ctx, "get_call", {"call_id": call.id})[0])
    assert detail["deal_status"] == "closed" and detail["closed"] is True
    assert detail["payments"][0]["amount"] == "1200.00" and detail["payments"][0]["matched_by"] == "email"

    stats = json.loads(run_tool(ctx, "call_stats", {"date_from": "2026-12-01", "date_to": "2026-12-31"})[0])
    total = stats["total"]
    assert (total["calls"], total["closed"], total["unidentified_excluded_from_rate"], total["close_rate"]) == (2, 1, 1, 1.0)
    unidentified = json.loads(run_tool(ctx, "find_calls", {"deal_status": "unidentified"})[0])
    assert unidentified["total_matching"] == 1

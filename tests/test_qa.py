import json
from datetime import UTC, date, datetime
from types import SimpleNamespace

import pytest

from app.db.models import Call, CallAnalysis, CallParticipant, QaTurn, Rep, Transcript
from app.qa import service
from app.qa.agent import answer_question
from app.qa.context import date_ranges, referenced_call_ids, strip_mentions
from app.qa.service import AccessDenied, access_scope, build_thread_context, handle_question
from app.qa.tools import ToolContext, run_tool
from app.slack.blocks import answer_blocks

TZ = "America/New_York"


def _add_call(session, rep, day, outcome, objection, prospect, company, transcript="", objections=(), **extra):
    call = Call(
        conference_record=f"conferenceRecords/{rep.name}-{day}-{prospect}",
        rep=rep,
        started_at=datetime(2026, 12, day, 15, tzinfo=UTC),
        duration_sec=1800,
        status="analyzed",
        attempts=0,
        transcript_source="meet",
        recording_url=f"https://drive.google.com/file/d/file{day}{prospect}/view",
        **extra,
    )
    call.analysis = CallAnalysis(
        summary=f"{prospect} from {company} discussed the product.",
        prospect_name=prospect,
        prospect_company=company,
        ai_outcome=outcome,
        primary_objection_category=objection,
        objections=list(objections),
        not_closed_reasons=[] if outcome == "closed_on_call" else ["Needs approval"],
        next_steps=[],
        model="m",
        prompt_version="v1",
    )
    call.participants.append(CallParticipant(name=prospect, email=f"{prospect.lower()}@{company.lower()}.com", is_internal=False, source="calendar"))
    call.transcript = Transcript(segments=[], full_text=transcript or f"[00:01] {prospect}: Hello.")
    session.add(call)
    return call


@pytest.fixture
def data(session):
    john = Rep(name="John Smith", google_email="john@acme.com", slack_user_id="UJOHN", role="rep", active=True, takes_calls=True)
    sarah = Rep(name="Sarah Lee", google_email="sarah@acme.com", slack_user_id="USARAH", role="rep", active=True, takes_calls=True)
    boss = Rep(name="Alex Boss", google_email="alex@acme.com", slack_user_id="UBOSS", role="manager", active=True, takes_calls=False)
    session.add_all([john, sarah, boss])
    pricing = {"category": "pricing", "description": "Too expensive", "quote": "That's over our budget", "timestamp": "10:02"}
    timing = {"category": "timing", "description": "Not now", "quote": "Maybe next quarter", "timestamp": "05:00"}
    calls = {
        "j1": _add_call(session, john, 7, "closed_on_call", "none", "Ann", "Alpha"),
        "j2": _add_call(session, john, 8, "lost", "pricing", "Bob", "Beta", objections=[pricing],
                        transcript="[10:02] Bob: That's over our budget, Salesforce integration is missing."),
        "j3": _add_call(session, john, 9, "follow_up", "timing", "Cat", "Gamma", objections=[timing, pricing],
                        meeting_code="abc-defg-hij"),
        "s1": _add_call(session, sarah, 8, "closed_on_call", "none", "Dan", "Delta"),
        "s2": _add_call(session, sarah, 1, "lost", "pricing", "Eve", "Epsilon", objections=[pricing]),
    }
    session.flush()
    return SimpleNamespace(john=john, sarah=sarah, boss=boss, calls=calls, session=session)


def tool(ctx, name, **args):
    text, is_error = run_tool(ctx, name, args)
    return (text if is_error else json.loads(text)), is_error


# ---------- context ----------


def test_date_ranges_on_a_thursday():
    ranges = date_ranges(date(2026, 12, 10))
    assert ranges["this week (Mon–today)"] == (date(2026, 12, 7), date(2026, 12, 10))
    assert ranges["last week (Mon–Sun)"] == (date(2026, 11, 30), date(2026, 12, 6))
    assert ranges["last report week (Sat–Fri)"] == (date(2026, 11, 28), date(2026, 12, 4))
    assert ranges["last month"] == (date(2026, 11, 1), date(2026, 11, 30))


def test_report_week_on_report_day_is_the_week_just_ended():
    assert date_ranges(date(2026, 12, 12))["last report week (Sat–Fri)"] == (date(2026, 12, 5), date(2026, 12, 11))


def test_referenced_calls_by_id_link_and_meeting_code(data):
    j1, j2, j3 = data.calls["j1"], data.calls["j2"], data.calls["j3"]
    j2.recording_file_id = "1AbCdEfGhIjKlMn"
    data.session.flush()
    text = f"compare #{j1.id}, https://drive.google.com/file/d/1AbCdEfGhIjKlMn/view and meet abc-defg-hij, also #99999"
    assert referenced_call_ids(data.session, text) == sorted([j1.id, j2.id, j3.id])


def test_strip_mentions():
    assert strip_mentions("<@U123ABC> how many calls?") == "how many calls?"


# ---------- tools ----------


def test_call_stats_per_rep_for_a_week(data):
    ctx = ToolContext(data.session, TZ)
    result, err = tool(ctx, "call_stats", date_from="2026-12-07", date_to="2026-12-13")
    assert not err
    by_rep = {r["rep"]: r for r in result["reps"]}
    assert (by_rep["John Smith"]["calls"], by_rep["John Smith"]["closed"]) == (3, 1)
    assert (by_rep["Sarah Lee"]["calls"], by_rep["Sarah Lee"]["closed"]) == (1, 1)  # Dec 1 call is outside the range
    assert "Alex Boss" not in by_rep  # managers who don't take calls are excluded
    assert (result["total"]["calls"], result["total"]["closed"], result["total"]["close_rate"]) == (4, 2, 0.5)
    assert set(by_rep["John Smith"]["call_ids"]) <= ctx.seen_call_ids


def test_call_stats_by_first_name(data):
    result, _ = tool(ToolContext(data.session, TZ), "call_stats", date_from="2026-12-01", date_to="2026-12-31", rep_names=["sarah"])
    assert [(r["rep"], r["calls"], r["closed"]) for r in result["reps"]] == [("Sarah Lee", 2, 1)]


def test_unknown_rep_returns_error_listing_reps(data):
    text, err = tool(ToolContext(data.session, TZ), "find_calls", rep_name="Zed")
    assert err and "Known reps" in text and "John Smith" in text


def test_find_calls_by_primary_and_any_objection(data):
    ctx = ToolContext(data.session, TZ)
    primary, _ = tool(ctx, "find_calls", primary_objection="pricing")
    assert primary["total_matching"] == 2
    assert {c["prospect"] for c in primary["calls"]} == {"Bob", "Eve"}
    anywhere, _ = tool(ctx, "find_calls", any_objection="pricing")
    assert {c["prospect"] for c in anywhere["calls"]} == {"Bob", "Cat", "Eve"}


def test_find_calls_closed_and_prospect_filters(data):
    ctx = ToolContext(data.session, TZ)
    closed, _ = tool(ctx, "find_calls", closed=True)
    assert {c["prospect"] for c in closed["calls"]} == {"Ann", "Dan"}
    by_company, _ = tool(ctx, "find_calls", prospect="gamma")
    assert [c["prospect"] for c in by_company["calls"]] == ["Cat"]


def test_find_calls_limit_keeps_exact_total(data):
    result, _ = tool(ToolContext(data.session, TZ), "find_calls", limit=2)
    assert result["total_matching"] == 5 and result["returned"] == 2


def test_get_call_returns_full_analysis(data):
    j2 = data.calls["j2"]
    result, _ = tool(ToolContext(data.session, TZ), "get_call", call_id=j2.id)
    assert result["outcome"] == "lost"
    assert result["objections"][0]["quote"] == "That's over our budget"
    assert result["not_closed_reasons"] == ["Needs approval"]


def test_access_scope_hides_other_reps_calls(data):
    ctx = ToolContext(data.session, TZ, allowed_rep_ids={data.john.id})
    text, err = tool(ctx, "get_call", call_id=data.calls["s1"].id)
    assert err and "not visible" in text
    stats, _ = tool(ctx, "call_stats", date_from="2026-12-01", date_to="2026-12-31")
    assert [r["rep"] for r in stats["reps"]] == ["John Smith"]


def test_search_transcripts(data):
    result, _ = tool(ToolContext(data.session, TZ), "search_transcripts", query="Salesforce integration")
    assert [m["prospect"] for m in result["matches"]] == ["Bob"]
    assert "Salesforce" in result["matches"][0]["snippet"]


def test_invalid_tool_input_is_reported_not_raised(data):
    text, err = run_tool(ToolContext(data.session, TZ), "find_calls", {"limit": 500})
    assert err and "Invalid input" in text
    text, err = run_tool(ToolContext(data.session, TZ), "nope", {})
    assert err


# ---------- agent loop ----------


class FakeClaude:
    """Replays scripted responses and records every request."""

    def __init__(self, responses):
        self.responses, self.requests = list(responses), []
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self._create))

    def _create(self, **kwargs):
        self.requests.append(kwargs)
        return self.responses.pop(0)


def _tool_use(name, input_, id_="tu1"):
    return SimpleNamespace(
        stop_reason="tool_use", model="claude-opus-5-5",
        content=[SimpleNamespace(type="thinking", thinking=""), SimpleNamespace(type="tool_use", id=id_, name=name, input=input_)],
    )


def _final(answer, ids):
    return SimpleNamespace(
        stop_reason="end_turn", model="claude-opus-5-5",
        content=[SimpleNamespace(type="text", text=json.dumps({"answer": answer, "source_call_ids": ids}))],
    )


def test_agent_runs_tools_and_only_cites_calls_it_saw(data):
    john_ids = [data.calls[k].id for k in ("j1", "j2", "j3")]
    fake = FakeClaude([
        _tool_use("call_stats", {"date_from": "2026-12-07", "date_to": "2026-12-13", "rep_names": ["John"]}),
        _final("John made *3* calls this week and closed 1.", [*john_ids, 4242, john_ids[0]]),
    ])
    ctx = ToolContext(data.session, TZ)
    answer = answer_question(ctx, "How many calls did John make this week?", client=fake,
                             today=datetime(2026, 12, 10, 12, tzinfo=UTC))

    assert answer.text.startswith("John made *3* calls")
    assert answer.source_call_ids == john_ids  # unknown 4242 and the duplicate are dropped
    second = fake.requests[1]["messages"]
    assert second[1]["role"] == "assistant" and second[1]["content"][0].type == "thinking"  # passed back unchanged
    result = second[2]["content"][0]
    assert result["type"] == "tool_result" and result["tool_use_id"] == "tu1" and not result["is_error"]
    assert json.loads(result["content"])["total"]["calls"] == 3
    first = fake.requests[0]
    assert "2026-12-07 to 2026-12-10" in first["messages"][0]["content"]  # "this week" resolved for the model
    assert first["fallbacks"] == "default" and "tool_choice" not in first


def test_agent_handles_refusal(data):
    fake = FakeClaude([SimpleNamespace(stop_reason="refusal", model="m", content=[])])
    answer = answer_question(ToolContext(data.session, TZ), "x", client=fake)
    assert "can't help" in answer.text and answer.source_call_ids == []


# ---------- service ----------


def test_visibility_own_restricts_reps_but_not_managers(data, monkeypatch):
    monkeypatch.setenv("QA_VISIBILITY", "own")
    assert access_scope(data.session, "UJOHN") == {data.john.id}
    assert access_scope(data.session, "UBOSS") is None
    with pytest.raises(AccessDenied):
        access_scope(data.session, "USTRANGER")


def test_visibility_all_lets_anyone_ask(data):
    assert access_scope(data.session, "USTRANGER") is None


def test_thread_context_from_call_card_and_history(data):
    j2 = data.calls["j2"]
    j2.slack_channel, j2.slack_ts = "CCALLS", "111.222"
    data.session.add(QaTurn(channel="CCALLS", thread_ts="111.222", question="Was it closed?", answer="No, Bob declined.",
                            source_call_ids=[j2.id]))
    data.session.flush()
    ctx = ToolContext(data.session, TZ)
    context = build_thread_context(data.session, "CCALLS", "111.222", "why not?", ctx)
    assert f"This thread is about call #{j2.id}" in context and "Bob" in context
    assert "Q: Was it closed?\nA: No, Bob declined." in context
    assert j2.id in ctx.seen_call_ids  # so the answer may cite it without re-fetching


def test_handle_question_saves_turn_and_returns_sources(data, monkeypatch):
    j1 = data.calls["j1"]
    fake = FakeClaude([_tool_use("get_call", {"call_id": j1.id}), _final("Yes, Ann bought on the call.", [j1.id])])
    answer, sources, _ = handle_question(data.session, "C1", "999.1", "UJOHN", f"was #{j1.id} closed?", client=fake)
    assert [c.id for c in sources] == [j1.id]
    turn = data.session.scalars(service.select(QaTurn)).one()
    assert (turn.thread_ts, turn.question, turn.source_call_ids) == ("999.1", f"was #{j1.id} closed?", [j1.id])


def test_answer_blocks_list_sources_with_links(data):
    calls = [data.calls["j1"], data.calls["j2"]]
    blocks = answer_blocks("Two calls.", calls, TZ)
    sources = blocks[-1]["elements"][0]["text"]
    assert sources.startswith("*Sources*")
    assert f"#{calls[0].id} · Dec 07, 2026 · John Smith → Ann (Alpha) · Closed · <https://drive.google.com" in sources


def test_repeated_slack_delivery_is_answered_once():
    from app.slack import bot

    class FakeClient:
        def __init__(self):
            self.posts = []

        def chat_postMessage(self, **kwargs):
            self.posts.append(kwargs)
            return {"ts": "1.0"}

    client = FakeClient()
    event = {"channel": "D1", "ts": "1765550000.000100", "text": "help", "user": "U1"}
    bot.respond(client, event)
    bot.respond(client, dict(event))  # Slack redelivers the same message
    bot.respond(client, {**event, "ts": "1765550000.000200"})  # a new message
    assert len(client.posts) == 2

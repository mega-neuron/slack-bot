"""Structured output contract for call analysis. The JSON schema and Pydantic model must stay in sync."""

from enum import StrEnum

from pydantic import BaseModel


class Outcome(StrEnum):
    CLOSED_ON_CALL = "closed_on_call"  # prospect bought or committed to pay on the call
    VERBAL_COMMIT = "verbal_commit"  # clear intent to buy, payment to follow
    FOLLOW_UP = "follow_up"  # next meeting or decision pending
    LOST = "lost"  # prospect declined
    NO_DECISION = "no_decision"  # call ended without direction


class ObjectionCategory(StrEnum):
    PRICING = "pricing"
    TIMING = "timing"
    AUTHORITY = "authority"
    NEED = "need"
    COMPETITOR = "competitor"
    TRUST = "trust"
    OTHER = "other"
    NONE = "none"


class Objection(BaseModel):
    category: ObjectionCategory
    description: str
    quote: str
    timestamp: str


class AnalysisResult(BaseModel):
    is_sales_call: bool
    summary: str
    prospect_name: str
    prospect_company: str
    prospect_email: str
    outcome: Outcome
    outcome_evidence: str
    objections: list[Objection]
    primary_objection_category: ObjectionCategory
    not_closed_reasons: list[str]
    next_steps: list[str]


def _string(description: str) -> dict:
    return {"type": "string", "description": description}


def _string_list(description: str) -> dict:
    return {"type": "array", "items": {"type": "string"}, "description": description}


ANALYSIS_SCHEMA: dict = {
    "type": "object",
    "properties": {
        "is_sales_call": {
            "type": "boolean",
            "description": "False if this is clearly not a sales conversation (internal sync, interview, support).",
        },
        "summary": _string("5-8 sentence summary: who the prospect is, what they need, what was offered, how it ended."),
        "prospect_name": _string("Prospect's full name, or empty string if unknown."),
        "prospect_company": _string("Prospect's company, or empty string if unknown."),
        "prospect_email": _string("Prospect email if stated on the call or given in the metadata, else empty string."),
        "outcome": {"type": "string", "enum": [o.value for o in Outcome]},
        "outcome_evidence": _string("Short quote or paraphrase from the call that justifies the outcome."),
        "objections": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "category": {"type": "string", "enum": [c.value for c in ObjectionCategory if c != "none"]},
                    "description": _string("One sentence describing the objection."),
                    "quote": _string("Verbatim quote from the prospect."),
                    "timestamp": _string("Timestamp of the quote as shown in the transcript, e.g. 12:34."),
                },
                "required": ["category", "description", "quote", "timestamp"],
                "additionalProperties": False,
            },
        },
        "primary_objection_category": {
            "type": "string",
            "enum": [c.value for c in ObjectionCategory],
            "description": "The objection that most blocked the sale; 'none' if there were no objections.",
        },
        "not_closed_reasons": _string_list("Why the deal did not close on this call. Empty if it closed."),
        "next_steps": _string_list("Agreed next steps, with dates if mentioned."),
    },
    "required": [
        "is_sales_call",
        "summary",
        "prospect_name",
        "prospect_company",
        "prospect_email",
        "outcome",
        "outcome_evidence",
        "objections",
        "primary_objection_category",
        "not_closed_reasons",
        "next_steps",
    ],
    "additionalProperties": False,
}

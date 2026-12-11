import json

from app.analysis.schema import ANALYSIS_SCHEMA, AnalysisResult, ObjectionCategory, Outcome


def test_schema_requires_every_property_and_forbids_extras():
    assert set(ANALYSIS_SCHEMA["required"]) == set(ANALYSIS_SCHEMA["properties"])
    assert ANALYSIS_SCHEMA["additionalProperties"] is False
    objection = ANALYSIS_SCHEMA["properties"]["objections"]["items"]
    assert set(objection["required"]) == set(objection["properties"])
    assert objection["additionalProperties"] is False


def test_schema_matches_pydantic_model():
    assert set(ANALYSIS_SCHEMA["properties"]) == set(AnalysisResult.model_fields)
    assert ANALYSIS_SCHEMA["properties"]["outcome"]["enum"] == [o.value for o in Outcome]
    assert ANALYSIS_SCHEMA["properties"]["primary_objection_category"]["enum"] == [c.value for c in ObjectionCategory]


def test_example_response_parses():
    payload = {
        "is_sales_call": True,
        "summary": "Buyer evaluated the product.",
        "prospect_name": "Jane Buyer",
        "prospect_company": "",
        "prospect_email": "",
        "outcome": "follow_up",
        "outcome_evidence": "Let's talk again next Tuesday.",
        "objections": [
            {"category": "pricing", "description": "Too expensive", "quote": "That's over budget", "timestamp": "12:04"}
        ],
        "primary_objection_category": "pricing",
        "not_closed_reasons": ["Needs budget approval"],
        "next_steps": ["Send proposal"],
    }
    result = AnalysisResult.model_validate_json(json.dumps(payload))
    assert result.outcome is Outcome.FOLLOW_UP
    assert result.objections[0].category is ObjectionCategory.PRICING

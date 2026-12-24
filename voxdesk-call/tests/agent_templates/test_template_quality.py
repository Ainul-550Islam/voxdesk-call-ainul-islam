"""Static checks for the new draft templates, not execution or safety proof."""
import re

import pytest
import yaml

from app.agent_templates import REQUIRED_TEMPLATE_IDS, all_templates, get_template, reload_templates
from app.agent_templates.catalog import TEMPLATE_DIR

NEW_IDS = (
    "healthcare_intake_screening",
    "insurance_quote_qualification",
    "restaurant_ordering_reservations",
    "travel_hospitality_concierge",
    "retail_order_status_returns",
    "real_estate_lead_followup",
    "after_hours_answering_service",
    "ivr_replacement_router",
)
EXPECTED_KEYS = {
    "id", "name", "vertical", "summary", "config", "tools", "dynamic_variables",
    "flow", "analysis_schema", "simulation_cases", "kb_placeholders", "compliance_notes",
}
TYPES = {"string", "number", "boolean", "date", "enum", "phone", "email", "list"}


def test_full_catalog_contains_exact_required_ids_and_all_validate():
    reload_templates()
    templates = all_templates()
    assert len(templates) >= 15
    assert {template.id for template in templates} == set(REQUIRED_TEMPLATE_IDS)
    assert all(not template.validate() for template in templates)


@pytest.mark.parametrize("template_id", NEW_IDS)
def test_new_draft_structure_and_scenarios(template_id):
    path = TEMPLATE_DIR / f"{template_id}.yaml"
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert set(raw) == EXPECTED_KEYS
    template = get_template(template_id)
    assert not template.validate()
    assert len(template.simulation_cases) >= 5
    assert len({case.name for case in template.simulation_cases}) == len(template.simulation_cases)
    assert all(case.turns and case.expect_node for case in template.simulation_cases)
    assert any("AI disclosure" in note for note in template.compliance_notes)
    assert any("not an enforced safety control" in note for note in template.compliance_notes)
    assert all("SAMPLE ONLY" in tool["description"] for tool in template.tools)
    assert not any(node["node_type"] == "function" for node in template.flow["nodes"])
    fields = template.analysis_schema["fields"]
    assert len({field["name"] for field in fields}) == len(fields)
    for field in fields:
        assert field["type"] in TYPES
        if field["type"] == "enum":
            assert field.get("values") and len(set(field["values"])) == len(field["values"])
    # Heuristic only: credential scanners cannot prove absence of every secret.
    text = path.read_text(encoding="utf-8")
    assert not re.search(r"(?i)\b(?:api[_-]?key|password|secret|access[_-]?token)\s*:\s*\S+", text)
    assert not re.search(r"\b(?:sk_live_|AKIA)[A-Za-z0-9]{12,}", text)


def test_healthcare_has_required_variables_and_sensitive_scenarios():
    template = get_template("healthcare_intake_screening")
    assert {v.name: v.type for v in template.dynamic_variables} == {
        "patient_name": "string", "dob": "date", "callback_number": "phone",
    }
    text = " ".join(turn for case in template.simulation_cases for turn in case.turns).lower()
    assert "chest pain" in text and "wrong number" in text and "spanish" in text
    notes = " ".join(template.compliance_notes).lower()
    assert "baa" in notes and "phi" in notes and "recording consent" in notes


def test_each_sample_tool_is_not_a_live_endpoint():
    for template_id in NEW_IDS:
        template = get_template(template_id)
        for tool in template.tools:
            assert "endpoint" not in tool
            assert "url" not in tool
            assert "no executor or endpoint" in tool["description"]


def test_scenario_names_are_not_claimed_as_test_results():
    for template_id in NEW_IDS:
        template = get_template(template_id)
        assert all(case.expect_node == "intake" for case in template.simulation_cases)
        assert all(len(case.turns) == 1 for case in template.simulation_cases)

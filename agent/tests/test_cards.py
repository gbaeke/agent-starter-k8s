import json
from pathlib import Path

import pytest
from langchain_core.messages import ToolMessage

from agent import AgentConfig
from cards import cards, load_templates, surface_id
from common import a2ui

AGENT = Path(__file__).parent.parent / "agents" / "weather"
TEMPLATE = [{"id": "root", "component": "Text", "text": {"@path": "/location/name"}}]


def test_the_weather_template_loads_and_has_a_root():
    config = AgentConfig.load(AGENT)
    templates = load_templates(config.folder, config.a2ui)
    ids = [c["id"] for c in templates["get_weather"]]
    assert "root" in ids and len(ids) == len(set(ids))
    assert all("-" not in i for i in ids)  # A2UI ids are identifiers (UAX #31)


def test_a_template_without_root_stops_the_start(tmp_path: Path):
    (tmp_path / "bad.json").write_text(json.dumps([{"id": "main", "component": "Text", "text": "x"}]))
    with pytest.raises(ValueError, match="root"):
        load_templates(tmp_path, {"get_weather": "bad.json"})


def test_surface_ids_are_identifiers():
    assert surface_id("get_weather", "call_AbC-12.3") == "get_weather_call_AbC_12_3"


def test_a_successful_result_becomes_one_card():
    result = {"location": {"name": "Ghent"}}
    ok = ToolMessage(content="{}", tool_call_id="c1", name="get_weather", artifact={"structured_content": result})
    failed = ToolMessage(content="boom", tool_call_id="c2", name="get_weather", status="error")
    other = ToolMessage(content="x", tool_call_id="c3", name="read_file")
    (card,) = cards([ok, failed, other], {"get_weather": TEMPLATE})
    create, components, data = card
    assert create == {
        "version": "1.0",
        "createSurface": {"surfaceId": "get_weather_c1", "catalogId": a2ui.BASIC_CATALOG},
    }
    assert components["updateComponents"] == {"surfaceId": "get_weather_c1", "components": TEMPLATE}
    assert data["updateDataModel"] == {"surfaceId": "get_weather_c1", "path": "/", "value": result}


def test_no_card_without_a_structured_result():
    plain = ToolMessage(content="sunny", tool_call_id="c1", name="get_weather")
    assert cards([plain], {"get_weather": TEMPLATE}) == []

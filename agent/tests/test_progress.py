from pathlib import Path

from langchain_core.messages import AIMessage, ToolMessage

from agent import AgentConfig
from progress import StepTracker, describe_call, fill

CONFIG = AgentConfig.load(Path(__file__).parent.parent / "agents" / "weather")


def call(name="get_weather", call_id="c1", **args):
    return {"name": name, "id": call_id, "args": args}


def test_config_loads_weather_agent():
    assert CONFIG.approve_tools == ["get_weather"]
    assert CONFIG.mcp_url == "http://weather-mcp:8001/mcp"


def test_fill_truncates_and_ignores_missing():
    assert fill("Weather for {location} ({days} days)", {"location": "x" * 100}) == f"Weather for {'x' * 60} ( days)"


def test_describe_call_uses_template_and_builtin_texts():
    assert describe_call(call(location="Ghent"), CONFIG).text == "Preparing a weather lookup for Ghent…"
    skill = describe_call(call("read_file", file_path="/skills/weather-reporting/SKILL.md"), CONFIG)
    assert skill.text == "Reading the weather-reporting skill…" and skill.data["step"] == "skill"
    assert describe_call(call("unknown_tool"), CONFIG).text == "Calling unknown_tool…"


def test_tracker_reports_calls_and_results_with_their_args():
    tracker = StepTracker(CONFIG)
    proposed = tracker.steps({"model": {"messages": [AIMessage("", tool_calls=[call(location="Ghent")])]}})
    result = tracker.steps({"tools": {"messages": [ToolMessage("{}", tool_call_id="c1", name="get_weather")]}})
    assert [s.text for s in proposed] == ["Preparing a weather lookup for Ghent…"]
    assert [s.text for s in result] == ["Got the weather for Ghent"]
    assert result[0].data == {"step": "tool_result", "tool": "get_weather", "ok": True}


def test_tracker_reports_tool_errors():
    tracker = StepTracker(CONFIG)
    error = ToolMessage("I couldn't find a place called 'X'.", tool_call_id="c9", name="get_weather", status="error")
    (step,) = tracker.steps({"tools": {"messages": [error]}})
    assert step.text == "get_weather failed: I couldn't find a place called 'X'."
    assert step.data["ok"] is False


def test_tracker_skips_builtin_results():
    tracker = StepTracker(CONFIG)
    assert tracker.steps({"tools": {"messages": [ToolMessage("...", tool_call_id="c", name="read_file")]}}) == []


def test_tracker_replays_each_approved_call_once_in_order():
    tracker = StepTracker(CONFIG, replay=[("get_weather", "Fetching Lisbon…"), ("get_weather", "Fetching Oslo…")])
    calls = [call(call_id="a", location="Lisbon"), call(call_id="b", location="Oslo")]
    steps = tracker.steps({"model": {"messages": [AIMessage("", tool_calls=calls)]}})
    assert [s.text for s in steps] == ["Fetching Lisbon…", "Fetching Oslo…"]
    later = tracker.steps({"model": {"messages": [AIMessage("", tool_calls=[call(call_id="c", location="Rome")])]}})
    assert later[0].text == "Preparing a weather lookup for Rome…"


def test_tracker_hides_results_of_declined_calls():
    tracker = StepTracker(CONFIG, replay=[("get_weather", "Not running get_weather, as you asked…")], declined=True)
    replayed = tracker.steps({"model": {"messages": [AIMessage("", tool_calls=[call(location="Ghent")])]}})
    rejected = ToolMessage("User rejected the tool call", tool_call_id="c1", name="get_weather", status="error")
    assert [s.text for s in replayed] == ["Not running get_weather, as you asked…"]
    assert tracker.steps({"tools": {"messages": [rejected]}}) == []

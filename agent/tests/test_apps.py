from langchain_core.messages import ToolMessage
from langchain_core.tools import StructuredTool
from mcp.types import TextResourceContents

from apps import UI_MIME_TYPE, AppView, app_cards, load_views, resource_uri

URI = "ui://weather/forecast.html"


def tool(name: str, meta: dict | None) -> StructuredTool:
    metadata = {"mcp": {"tool": {"_meta": meta}}} if meta is not None else None
    return StructuredTool.from_function(lambda: "", name=name, description="d", metadata=metadata)


class FakeClient:
    def __init__(self, contents: list):
        self.contents = contents
        self.reads: list[str] = []

    async def read_resource(self, uri: str) -> list:
        self.reads.append(uri)
        return self.contents


def test_resource_uri_reads_the_tool_meta():
    assert resource_uri(tool("get_weather", {"ui": {"resourceUri": URI}})) == URI
    assert resource_uri(tool("plain", None)) is None
    assert resource_uri(tool("odd", {"ui": {"resourceUri": "https://example.com/x.html"}})) is None


async def test_load_views_reads_each_resource_once():
    html = TextResourceContents(uri=URI, mime_type=UI_MIME_TYPE, text="<!doctype html><p>hi</p>")
    client = FakeClient([html])
    tools = [tool("a", {"ui": {"resourceUri": URI}}), tool("b", {"ui": {"resourceUri": URI}}), tool("c", None)]
    views = await load_views(client, tools)  # pyright: ignore[reportArgumentType]
    assert client.reads == [URI]
    assert set(views) == {"a", "b"} and views["a"].html.startswith("<!doctype html>")


async def test_load_views_skips_a_resource_with_the_wrong_mime_type():
    client = FakeClient([TextResourceContents(uri=URI, mime_type="text/html", text="<p>hi</p>")])
    assert await load_views(client, [tool("a", {"ui": {"resourceUri": URI}})]) == {}  # pyright: ignore[reportArgumentType]


def test_app_cards_carry_input_and_call_result():
    views = {"get_weather": AppView(URI, "<html>")}
    result = {"structured_content": {"t": 1}}
    ok = ToolMessage(content='{"t": 1}', tool_call_id="c1", name="get_weather", artifact=result)
    failed = ToolMessage(content="boom", tool_call_id="c2", name="get_weather", status="error")
    other = ToolMessage(content="x", tool_call_id="c3", name="read_file")
    (card,) = app_cards([ok, failed, other], views, {"c1": {"location": "Ghent"}})
    assert card["resourceUri"] == URI and card["html"] == "<html>" and card["input"] == {"location": "Ghent"}
    assert card["result"] == {"content": [{"type": "text", "text": '{"t": 1}'}], "structuredContent": {"t": 1}}

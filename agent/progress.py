"""What the agent is doing, in words: turns LangGraph "updates" events into progress steps.

A step is a short text for people plus a small data dict for UIs:
  {"step": "thinking"}
  {"step": "tool_call",   "tool": "get_weather", "args": {...}}
  {"step": "tool_result", "tool": "get_weather", "ok": true}
"""

from dataclasses import dataclass, field

from langchain_core.messages import ToolMessage

from agent import AgentConfig

MAX_ARG_CHARS = 60  # arguments are shown to the user; keep them short
MAX_ERROR_CHARS = 200

# Deep Agents' own tools: their calls are worth a line, their results are not.
BUILTIN_CALLS = {"write_todos": "Planning the steps…", "task": "Handing part of the work to a subagent…"}
BUILTIN_TOOLS = {"read_file", "write_file", "edit_file", "ls", "glob", "grep", *BUILTIN_CALLS}


@dataclass(frozen=True)
class Step:
    text: str
    data: dict = field(default_factory=dict)


THINKING = Step("Thinking…", {"step": "thinking"})


class _Args(dict):
    """Fills {placeholders} from tool arguments; a missing one becomes empty."""

    def __missing__(self, key: str) -> str:
        return ""


def fill(template: str, args: dict) -> str:
    shown = _Args({k: str(v)[:MAX_ARG_CHARS] for k, v in args.items()})
    return " ".join(template.format_map(shown).split())


def _skill_name(args: dict) -> str | None:
    path = str(args.get("file_path", ""))
    return path.split("/skills/")[1].split("/", maxsplit=1)[0] if "/skills/" in path else None


def describe_call(call: dict, config: AgentConfig, templates: dict[str, str] | None = None) -> Step:
    """A step for a tool call the model asked for; `templates` overrides the config's progress texts."""
    name, args = call["name"], call.get("args") or {}
    data = {"step": "tool_call", "tool": name, "args": args}
    skill = _skill_name(args) if name == "read_file" else None
    if skill:
        return Step(f"Reading the {skill} skill…", data | {"step": "skill"})
    template = (templates or config.progress).get(name) or BUILTIN_CALLS.get(name) or f"Calling {name}…"
    return Step(fill(template, args), data)


def describe_result(message: ToolMessage, args: dict, config: AgentConfig) -> Step | None:
    name = message.name or "tool"
    if name in BUILTIN_TOOLS:
        return None
    ok = message.status != "error"
    data = {"step": "tool_result", "tool": name, "ok": ok}
    if not ok:
        return Step(f"{name} failed: {str(message.text)[:MAX_ERROR_CHARS]}", data)
    return Step(fill(config.done.get(name) or f"{name} finished", args), data)


def messages_in(update: dict) -> list:
    """Messages added by one LangGraph "updates" event, across all nodes."""
    found = []
    for node_update in update.values():
        if isinstance(node_update, dict):
            found.extend(node_update.get("messages", []) or [])
    return found


class StepTracker:
    """Follows one run and yields the steps worth showing.

    `replay` lists (tool name, text) pairs announced instead of the usual text, in order: on
    resume after an approval, LangGraph replays the approved calls as its first step.

    `declined` names tools the user just rejected: their (error) results are not shown again.
    """

    def __init__(self, config: AgentConfig, replay: list[tuple[str, str]] | None = None, declined: bool = False):
        self.config = config
        self.replay = list(replay or [])
        self.declined = {name for name, _ in self.replay} if declined else set()
        self.args_by_call: dict[str, dict] = {}

    def steps(self, update: dict) -> list[Step]:
        steps = []
        for message in messages_in(update):
            if isinstance(message, ToolMessage) and message.name in self.declined:
                continue
            if isinstance(message, ToolMessage):
                step = describe_result(message, self.args_by_call.get(message.tool_call_id, {}), self.config)
                steps.extend([step] if step else [])
            for call in getattr(message, "tool_calls", None) or []:
                self.args_by_call[call["id"]] = call.get("args") or {}
                steps.append(self._call_step(call))
        return steps

    def _call_step(self, call: dict) -> Step:
        index = next((i for i, (name, _) in enumerate(self.replay) if name == call["name"]), None)
        if index is None:
            return describe_call(call, self.config)
        return describe_call(call, self.config, {call["name"]: self.replay.pop(index)[1]})

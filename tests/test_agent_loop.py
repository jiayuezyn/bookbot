import json

from bookbot.agent.agent import Agent
from bookbot.agent.providers import Completion, ToolCall

from .conftest import ALI


class ScriptedProvider:
    """Plays back fixed LLM turns and records what the agent sent."""

    def __init__(self, turns):
        self.turns = list(turns)
        self.seen = []

    def complete(self, system, messages, tools):
        self.seen.append({"system": "\n".join(system), "messages": list(messages), "tools": [t.name for t in tools]})
        return self.turns.pop(0)

    def tool_results(self, results):
        return [{"role": "tool", "tool_call_id": cid, "content": c} for cid, c, _ in results]


def test_agent_runs_tools_as_the_channel_user(ctx):
    provider = ScriptedProvider([
        Completion({"role": "assistant", "content": ""}, "", [
            ToolCall("1", "find_slots", {"resource_id": "R-ROOM", "date": "2026-12-14"}),
            ToolCall("2", "verify_payment", {"booking_id": "B-X", "approve": True}),  # not allowed for customers
        ]),
        Completion({"role": "assistant", "content": "Monday 09:00 is free."}, "Monday 09:00 is free.", []),
    ])
    agent = Agent(provider)
    assert agent.reply(ctx, ALI, "room monday?") == "Monday 09:00 is free."

    results = {m["tool_call_id"]: m["content"] for m in provider.seen[1]["messages"] if m["role"] == "tool"}
    assert "09:00" in json.loads(results["1"])["free"]["2026-12-14"]
    assert "not available" in json.loads(results["2"])["error"]
    assert "verify_payment" not in provider.seen[0]["tools"]
    assert "- R-AMY: Haircut with Amy (group: Haircut) (has a form)" in provider.seen[0]["system"]  # or the model invents ids

    # Next turn sees text plus one-line tool notes, not the raw tool transcript.
    provider.turns.append(Completion({"role": "assistant", "content": "ok"}, "ok [tools used: x]", []))
    assert agent.reply(ctx, ALI, "thanks") == "ok"  # notes never leak to the user
    user1, assistant1, user2 = [m["content"] for m in provider.seen[-1]["messages"]]
    assert (user1, user2) == ("room monday?", "thanks")
    assert assistant1.startswith("Monday 09:00 is free.")
    assert "find_slots(resource_id=R-ROOM,date=2026-12-14) ok" in assistant1
    assert "verify_payment(booking_id=B-X,approve=True) failed" in assistant1

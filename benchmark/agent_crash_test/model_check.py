"""Which free Gemini model calls tools more reliably? Five requests per model, nothing to do with shopping.

The rule is fixed before running: most correct tool calls wins; on a tie, the first model in MODELS.
"""
import json

from pydantic import BaseModel, ValidationError
from pydantic_ai import ToolDefinition
from pydantic_ai.direct import model_request
from pydantic_ai.messages import ModelRequest, ToolCallPart, ToolReturnPart, UserPromptPart
from pydantic_ai.models import ModelRequestParameters

from benchmark.agent_crash_test.gemini import ThrottledChatGoogle, Throttle

MODELS = ["gemini-3.5-flash-lite", "gemini-3.1-flash-lite"]
MAX_REQUESTS = 5


class Attendee(BaseModel):
    name: str
    email: str


class BookRoom(BaseModel):
    room: str
    hours: float
    attendees: list[Attendee]


class FindRooms(BaseModel):
    min_seats: int


class Python(BaseModel):
    code: str


class Finish(BaseModel):
    result: str


TOOLS = {"book_room": (BookRoom, "Book a meeting room."), "find_rooms": (FindRooms, "List free meeting rooms."),
         "python": (Python, "Run Python code; whatever it prints is returned."),
         "finish": (Finish, "Submit the final result. This ends the task.")}
PARAMS = ModelRequestParameters(function_tools=[
    ToolDefinition(name=n, description=d, parameters_json_schema=m.model_json_schema()) for n, (m, d) in TOOLS.items()])


def _runs(code: str) -> bool:
    try:
        compile(code, "cell", "exec")
    except SyntaxError:
        return False
    return "print" in code


NESTED = ("Book room Cedar for 1.5 hours for Ana Ruiz (ana@example.com) and Tom Berg (tom@example.com).", "book_room",
          lambda a: a.room.lower().endswith("cedar") and a.hours == 1.5
          and [x.email for x in a.attendees] == ["ana@example.com", "tom@example.com"])
CODE = ("Use the python tool: define a function that counts the vowels in a string, then print the result for "
        "'It\\'s a \"quoted\" line' and for a second string of your own.", "python", lambda a: _runs(a.code))
CHAIN = "Find a free room with at least 6 seats, book it for 2 hours for Ana Ruiz (ana@example.com), then finish."
CHAIN_STEPS = [("find_rooms", lambda a: a.min_seats == 6, "Free: Maple (8 seats)"),
               ("book_room", lambda a: a.room.lower().endswith("maple") and a.hours == 2, "Booked, code MP-417"),
               ("finish", lambda a: bool(a.result.strip()), "")]


def grade(response, tool: str, correct) -> tuple[bool, str, ToolCallPart | None]:
    """One request passes when the reply is exactly one call of the expected tool with valid, correct arguments."""
    calls = [p for p in response.parts if isinstance(p, ToolCallPart)]
    if not calls:
        return False, "no tool call", None
    call = calls[0]
    if len(calls) > 1 or call.tool_name != tool:
        return False, f"called {[c.tool_name for c in calls]}, expected {tool}", None
    try:
        args = TOOLS[tool][0].model_validate(call.args_as_dict())
    except (ValidationError, ValueError) as e:
        return False, f"invalid arguments ({type(e).__name__})", None
    return (True, "ok", call) if correct(args) else (False, f"wrong arguments {json.dumps(call.args_as_dict())}", call)


async def check_model(name: str, throttle: Throttle) -> dict:
    model = ThrottledChatGoogle(name, throttle).pydantic_model()
    throttle.reset()
    throttle.max_requests = MAX_REQUESTS
    steps, served = [], set()

    async def ask(messages, tool, correct):
        try:
            reply = await model_request(model, messages, model_request_parameters=PARAMS,
                                        model_settings={"thinking": "medium"})  # what Browser Use sends
        except Exception as e:  # noqa: BLE001 - an API error is a failed step, recorded as such
            steps.append({"expected": tool, "ok": False, "detail": f"{type(e).__name__}: {e}"[:300]})
            return None, None
        served.add(reply.model_name)
        ok, detail, call = grade(reply, tool, correct)
        steps.append({"expected": tool, "ok": ok, "detail": detail})
        return reply, call if ok else None

    for prompt, tool, correct in (NESTED, CODE):
        await ask([ModelRequest(parts=[UserPromptPart(prompt)])], tool, correct)
    messages = [ModelRequest(parts=[UserPromptPart(CHAIN)])]
    for tool, correct, answer in CHAIN_STEPS:
        reply, call = await ask(messages, tool, correct)
        if call is None:
            break  # the rest of the chain can't be asked; it counts as not passed
        messages += [reply, ModelRequest(parts=[ToolReturnPart(call.tool_name, answer, call.tool_call_id)])]
    throttle.max_requests = None
    return {"model": name, "served_as": sorted(filter(None, served)), "passed": sum(s["ok"] for s in steps),
            "of": 2 + len(CHAIN_STEPS), "steps": steps, **throttle.counts}


def choose(results: list[dict]) -> str:
    return max(results, key=lambda r: r["passed"])["model"]  # max keeps the first on a tie


async def check_models(throttle: Throttle) -> dict:
    results = [await check_model(name, throttle) for name in MODELS]
    return {"rule": "most correct tool calls; on a tie the first model listed", "results": results,
            "chosen": choose(results), "quota_ids_seen": sorted(throttle.quota_ids)}

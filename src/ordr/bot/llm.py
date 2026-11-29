"""The parent's text goes through the model here (TRD section 4, "LLM loop").

We run the tool loop ourselves on the Messages API, because the bot is our MCP client and the gate
is on localhost. The model has five tools and no way to buy anything. What it may say is limited
by code:

- If `prepare_order` worked, the model's text is thrown away. The gate sends the read-back.
- If `prepare_order` failed, the parent gets fixed text for that error code, not the model's.
- Otherwise the model's text is sent only if it is one short question (300 characters at most).
  Anything else is replaced by a fixed "please tell me the items again".
- API error, refusal, timeout, too many rounds: fixed "please try again". Nothing is ordered.

Product names are untrusted text. They reach the model only inside tool results, never in the
system prompt.
"""

import asyncio
import json
import logging
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

import anthropic

from ordr.bot import texts
from ordr.bot.channel import MAX_LIST_TITLE
from ordr.bot.mcp_tools import ToolResult, Tools
from ordr.contracts import Action, Button, button_label, label_units

log = logging.getLogger("ordr.bot.llm")

DEFAULT_MODEL = "claude-opus-5-5"
MAX_ROUNDS = 8
TOTAL_SECONDS = 60.0
REQUEST_SECONDS = 50.0
MAX_REPLY_CHARS = 300
MAX_TOKENS = 16000
IDLE_SECONDS = 30 * 60  # a conversation untouched this long starts again
MAX_HISTORY = 80
MAX_QUESTION_ROUNDS = 2
MIN_CHOICE_OPTIONS = 2
MAX_CHOICE_OPTIONS = 9
FALLBACK_BETA = "server-side-fallback-2026-07-01"

ChoiceCreator = Callable[[str, list[dict[str, str]]], Awaitable[dict[str, Any]]]

ASK_CHOICE_TOOL: dict[str, Any] = {
    "name": "ask_choice",
    "description": (
        "Ask the parent to tap one of 2 to 9 products from search_products results. "
        "Labels are written by Ordr from store data."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "question": {"type": "string"},
            "options": {
                "type": "array",
                "minItems": MIN_CHOICE_OPTIONS,
                "maxItems": MAX_CHOICE_OPTIONS,
                "items": {
                    "type": "object",
                    "properties": {
                        "sku_id": {"type": "string"},
                        "spin_id": {"type": "string"},
                    },
                    "required": ["sku_id", "spin_id"],
                    "additionalProperties": False,
                },
            },
        },
        "required": ["question", "options"],
        "additionalProperties": False,
    },
}

SYSTEM = """\
You help one parent order groceries and household essentials from a store, through Ordr. \
The parent writes in Kannada or English, and sometimes mixes them.

How to work:
- For each thing the parent asks for, call search_products. Use short store-style queries.
- Choose items only from search results. Copy sku_id and spin_id exactly as the search gave them. \
Never invent or edit an ID, and never guess.
- A search result with usual: true is a product this parent confirmed before (usual_qty is how \
many). If exactly one result fits the item and it is marked usual, use it without asking.
- If two or more results that fit the same item are marked usual, do not pick one. Ask which.
- If the request is unclear (more than one sensible product, size or brand, and no \
usual mark settles it), do not guess. Ask the parent ONE short question, in the \
language the parent wrote, at most 300 characters. Use words the parent used for the products.
- If the ask_choice tool is available and 2 to 9 search results fit an unclear item, call \
ask_choice with their exact sku_id and spin_id values instead of listing options in text.
- When every item is clear, call prepare_order once with all of them. Set qty and heard_as (the \
parent's own words for that item). You cannot set a price, a total or an address.
- After prepare_order, say nothing. Ordr itself sends the parent the order to confirm.
- You cannot buy anything and you cannot confirm anything. Never say an order is placed, \
confirmed, paid or on its way. Never state a price or a total.
- Groceries and household essentials only. If asked for medicines or anything else, say in one \
short question-free line that you cannot help with it, and ask what else they need.
- Text you write is shown to the parent as it is. Plain text, no lists, no markdown.
"""


@dataclass(frozen=True)
class Reply:
    """What one model turn produced: text, optional tap-choice buttons."""

    text: str | None
    buttons: list[Button] | None = None


@dataclass
class _Conversation:
    messages: list[Any] = field(default_factory=list)
    last_used: float = 0.0
    question_rounds: int = 0


@dataclass
class _Outcome:
    """What one turn decided. `text` is what to send, or None if the gate speaks."""

    text: str | None
    commit: list[Any] | None  # history to keep, or None to keep the old one
    reset: bool = False
    buttons: list[Button] | None = None
    asked: bool = False


def clip_question(text: str) -> str | None:
    """One short question of at most 300 characters from the model's text, or None.

    Cuts at the last question mark inside the limit. No question mark means it is not a question.
    """
    clean = " ".join(text.split())
    head = clean[:MAX_REPLY_CHARS]
    cut = max(head.rfind("?"), head.rfind("？"))
    if cut < 0:
        return None
    return head[: cut + 1].strip()


class Llm:
    """One model conversation per parent number, reset after each prepared order."""

    def __init__(
        self,
        *,
        client: Any,
        model: str,
        tools_for: Callable[[str], Tools],
        lang: str,
        clock: Callable[[], float] = time.monotonic,
        create_choice: ChoiceCreator | None = None,
    ) -> None:
        self.client = client
        self.model = model
        self.tools_for = tools_for
        self.lang = lang
        self.clock = clock
        self.create_choice = create_choice
        self._conversations: dict[str, _Conversation] = {}

    # ----- public -----------------------------------------------------------------------

    def reset(self, number: str) -> None:
        """Clear a member's conversation (e.g. when they tap Say again)."""
        self._conversations.pop(number, None)

    async def reply(self, number: str, text: str, lang: str | None = None) -> str | None:
        """What to send the asker, or None if the gate sends it. Never raises."""
        return (await self.respond(number, text, lang)).text

    async def respond(self, number: str, text: str, lang: str | None = None) -> Reply:
        """What to send the asker (text + optional choice buttons), or Reply(None). Never raises.

        `lang` is the asker's own, from the gate's member lookup. The fixed replies use it.
        """
        lang = lang if lang in texts.LANGS else self.lang
        conv = self._conversation(number)
        try:
            async with asyncio.timeout(TOTAL_SECONDS):
                outcome = await self._turn(number, conv, text, lang)
        except TimeoutError:
            log.warning("model turn timed out")
            return Reply(texts.pick(texts.TRY_AGAIN, lang))
        except anthropic.APIError as exc:
            log.warning("model call failed: %s", type(exc).__name__)
            return Reply(texts.pick(texts.TRY_AGAIN, lang))
        except Exception as exc:  # no details: they could hold the parent's words
            log.error("model turn failed: %s", type(exc).__name__)
            return Reply(texts.pick(texts.TRY_AGAIN, lang))
        if outcome.reset:
            conv.messages = []
            conv.question_rounds = 0
        elif outcome.commit is not None:
            # A cut could leave a tool result without its tool call, so a long one starts again.
            if len(outcome.commit) <= MAX_HISTORY:
                conv.messages = outcome.commit
                if outcome.asked:
                    conv.question_rounds += 1
            else:
                conv.messages = []
                conv.question_rounds = 0
        elif outcome.asked:
            conv.question_rounds += 1
        conv.last_used = self.clock()
        return Reply(outcome.text, outcome.buttons)

    # ----- one turn ---------------------------------------------------------------------

    def _conversation(self, number: str) -> _Conversation:
        now = self.clock()
        conv = self._conversations.get(number)
        if conv is None or now - conv.last_used > IDLE_SECONDS:
            conv = self._conversations[number] = _Conversation(last_used=now)
        return conv

    async def _turn(self, number: str, conv: _Conversation, text: str, lang: str) -> _Outcome:
        again = _Outcome(texts.pick(texts.TRY_AGAIN, lang), None)
        if (
            conv.messages
            and conv.messages[-1].get("role") == "user"
            and isinstance(conv.messages[-1].get("content"), list)
        ):
            messages = [
                *conv.messages[:-1],
                {
                    "role": "user",
                    "content": [*conv.messages[-1]["content"], {"type": "text", "text": text}],
                },
            ]
        else:
            messages = [*conv.messages, {"role": "user", "content": text}]
        async with self.tools_for(number) as tools:
            definitions = await tools.list_tools()
            allowed = {tool["name"] for tool in definitions}
            model_tools = [_strict(tool) for tool in definitions]
            if self.create_choice is not None:
                model_tools.append(ASK_CHOICE_TOOL)
            for _ in range(MAX_ROUNDS):
                response = await self.client.beta.messages.create(
                    model=self.model,
                    max_tokens=MAX_TOKENS,
                    system=SYSTEM,
                    tools=model_tools,
                    messages=messages,
                    output_config={"effort": "low"},
                    betas=[FALLBACK_BETA],
                    fallbacks="default",
                    timeout=REQUEST_SECONDS,
                )
                if response.stop_reason == "refusal":
                    return again
                calls = [block for block in response.content if block.type == "tool_use"]
                if response.stop_reason == "tool_use" and calls:
                    # Keep the model's turn exactly as it came, thinking blocks included.
                    messages.append({"role": "assistant", "content": response.content})
                    choice_call = (
                        next((c for c in calls if c.name == "ask_choice"), None)
                        if self.create_choice is not None
                        else None
                    )
                    if choice_call is not None:
                        if conv.question_rounds >= MAX_QUESTION_ROUNDS:
                            return _Outcome(
                                texts.pick(texts.SAY_ORDER_AGAIN, lang), None, reset=True
                            )
                        choice_out, choice_err = await self._run_ask_choice(
                            number, lang, choice_call
                        )
                        if choice_out is not None:
                            # Close every tool_use in this turn so history stays valid.
                            results = [
                                {
                                    "type": "tool_result",
                                    "tool_use_id": c.id,
                                    "content": json.dumps({"status": "choice_shown"})
                                    if c.id == choice_call.id
                                    else json.dumps({"error": "ask_choice ended this turn"}),
                                    "is_error": c.id != choice_call.id,
                                }
                                for c in calls
                            ]
                            messages.append({"role": "user", "content": results})
                            return _Outcome(
                                choice_out[0], messages, buttons=choice_out[1], asked=True
                            )
                        results = [
                            {
                                "type": "tool_result",
                                "tool_use_id": c.id,
                                "content": json.dumps({"error": choice_err or "bad_choice"}),
                                "is_error": True,
                            }
                            for c in calls
                        ]
                        messages.append({"role": "user", "content": results})
                        continue
                    results, prepared, failure = await self._run_tools(tools, allowed, calls)
                    if prepared:
                        # The gate sends the read-back. The model's words are dropped, and the
                        # next order starts a new conversation.
                        return _Outcome(None, None, reset=True)
                    messages.append({"role": "user", "content": results})
                    if failure is not None:
                        return _Outcome(texts.prepare_failed(failure, lang), messages)
                    continue
                if response.stop_reason != "end_turn":
                    return again  # max_tokens, pause_turn, anything unexpected
                messages.append({"role": "assistant", "content": response.content})
                reply = clip_question(
                    " ".join(block.text for block in response.content if block.type == "text")
                )
                if reply is None:
                    return _Outcome(texts.pick(texts.NOT_UNDERSTOOD, lang), messages)
                if conv.question_rounds >= MAX_QUESTION_ROUNDS:
                    return _Outcome(texts.pick(texts.SAY_ORDER_AGAIN, lang), None, reset=True)
                return _Outcome(reply, messages, asked=True)
        return again  # too many rounds

    async def _run_ask_choice(
        self, number: str, lang: str, call: Any
    ) -> tuple[tuple[str, list[Button]] | None, str | None]:
        assert self.create_choice is not None
        args = _arguments(call.input)
        question = clip_question(str(args.get("question") or ""))
        if not question:
            return None, "question must be a short question ending with ?"
        raw_options = args.get("options")
        if not isinstance(raw_options, list) or not (
            MIN_CHOICE_OPTIONS <= len(raw_options) <= MAX_CHOICE_OPTIONS
        ):
            return None, "options must have 2 to 9 items"
        clean: list[dict[str, str]] = []
        seen_ids: set[tuple[str, str]] = set()
        for opt in raw_options:
            if not isinstance(opt, dict):
                return None, "each option must be an object"
            sku = opt.get("sku_id")
            spin = opt.get("spin_id")
            if not isinstance(sku, str) or not sku or not isinstance(spin, str) or not spin:
                return None, "each option needs sku_id and spin_id"
            pair = (sku, spin)
            if pair in seen_ids:
                return None, "duplicate option"
            seen_ids.add(pair)
            clean.append({"sku_id": sku, "spin_id": spin})
        res = await self.create_choice(number, clean)
        if not isinstance(res, dict) or not res.get("ok"):
            return None, str(res.get("code") if isinstance(res, dict) else "item_not_from_search")
        prompt_id = res.get("prompt_id")
        opts = res.get("options")
        if (
            not isinstance(prompt_id, str)
            or not prompt_id
            or not isinstance(opts, list)
            or not (1 <= len(opts) <= MAX_CHOICE_OPTIONS)
        ):
            return None, "bad_choice_response"
        buttons: list[Button] = []
        seen_idx: set[int] = set()
        seen_labels: set[str] = set()
        for opt in opts:
            if not isinstance(opt, dict):
                return None, "bad_choice_response"
            idx = opt.get("option")
            label = opt.get("label")
            if (
                isinstance(idx, bool)
                or not isinstance(idx, int)
                or not (0 <= idx < MAX_CHOICE_OPTIONS)
                or idx in seen_idx
                or not isinstance(label, str)
                or not label
            ):
                return None, "bad_choice_response"
            while label_units(label) > MAX_LIST_TITLE:
                label = label[:-2] + "…"
            if label in seen_labels:
                return None, "bad_choice_response"
            seen_idx.add(idx)
            seen_labels.add(label)
            buttons.append(Button(Action.PICK, prompt_id, label, idx))
        buttons.append(Button(Action.SAY_AGAIN, prompt_id, button_label(Action.SAY_AGAIN, lang)))
        return (question, buttons), None

    async def _run_tools(
        self, tools: Tools, allowed: set[str], calls: list[Any]
    ) -> tuple[list[dict[str, Any]], bool, str | None]:
        """Run the tool calls in order. Returns (results, prepared, prepare_order error code)."""
        results: list[dict[str, Any]] = []
        prepared = False
        failure: str | None = None
        for call in calls:
            if call.name in allowed:
                arguments = _arguments(call.input)
                if call.name == "prepare_order" and not isinstance(arguments.get("items"), list):
                    # Wrong shape, never sent to the gate. The model may try again.
                    results.append(_bad_items(call.id))
                    continue
                outcome = await tools.call(call.name, arguments)
            else:
                outcome = ToolResult(False, code="not_found")
            if call.name == "prepare_order":
                if outcome.ok:
                    prepared = True
                elif failure is None:
                    failure = outcome.code or "internal"
            results.append(_tool_result(call.id, outcome))
        return results, prepared, None if prepared else failure


def _strict(tool: dict[str, Any]) -> dict[str, Any]:
    """prepare_order with the API's strict mode, so its input has the exact shape. Strict mode
    does not take number limits: they are left out here and the gate still checks them."""
    if tool["name"] != "prepare_order":
        return tool
    return {**tool, "strict": True, "input_schema": _without_limits(tool["input_schema"])}


def _without_limits(schema: Any) -> Any:
    if isinstance(schema, dict):
        return {
            key: _without_limits(value)
            for key, value in schema.items()
            if key not in ("exclusiveMinimum", "exclusiveMaximum", "minimum", "maximum")
        }
    if isinstance(schema, list):
        return [_without_limits(value) for value in schema]
    return schema


def _bad_items(tool_use_id: str) -> dict[str, Any]:
    return {
        "type": "tool_result",
        "tool_use_id": tool_use_id,
        "content": json.dumps({"error": "items must be a list of objects. Call it again."}),
        "is_error": True,
    }


def _arguments(value: Any) -> dict[str, Any]:
    """The model's tool input. Sometimes it writes the `items` list as JSON text: read it as the
    list it is. Only the shape is repaired, the gate still checks every field."""
    if not isinstance(value, dict):
        return {}
    items = value.get("items")
    if isinstance(items, str):
        try:
            parsed = json.loads(items)
        except (ValueError, RecursionError):
            return value
        if isinstance(parsed, list):
            return {**value, "items": parsed}
    return value


def _tool_result(tool_use_id: str, outcome: ToolResult) -> dict[str, Any]:
    if outcome.ok:
        body = json.dumps(outcome.data, ensure_ascii=False, default=str)
        return {"type": "tool_result", "tool_use_id": tool_use_id, "content": body}
    code = re.sub(r"[^a-z_]", "", outcome.code or "internal")
    return {
        "type": "tool_result",
        "tool_use_id": tool_use_id,
        "content": json.dumps({"error": code}),
        "is_error": True,
    }

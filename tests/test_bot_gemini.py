"""Gemini as the bot's main model, with no backup. The loop's rules still hold. Fake HTTP only."""

import asyncio
import json
import logging

import anthropic
import httpx
import pytest
from bot_fakes import PARENT, FakeTools

from ordr.bot import gemini, texts
from ordr.bot.gemini import Gemini, GeminiError, Part
from ordr.bot.llm import Llm, asker_text
from ordr.bot.mcp_tools import ToolResult
from ordr.bot.runtime import make_llm_client, secrets_of
from ordr.bot.settings import BotSettings, StartupError, check_settings, chosen_llm, needed_keys

KEY = "gemini-secret-key-for-tests"
MODEL = "gemini-4-hydrogen"
SEARCH = ToolResult(True, data={"products": [{"sku_id": "s1", "spin_id": "p1", "name": "Milk"}]})
PREPARED = ToolResult(True, data={"mandate_id": "m1", "status": "prepared"})
ORDER = {"items": [{"sku_id": "s1", "spin_id": "p1", "qty": 1, "heard_as": "haalu"}]}


def answer(*parts, finish="STOP"):
    return {"candidates": [{"finishReason": finish, "content": {"role": "model", "parts": parts}}]}


def call(call_id, name, args, signature=None):
    part = {"functionCall": {"id": call_id, "name": name, "args": args}}
    if signature:
        part["thoughtSignature"] = signature
    return part


def make(script):
    """An Llm on Gemini. Each script item is a JSON answer, an HTTP status, an exception to
    raise, or a coroutine function to await."""
    sent: list[httpx.Request] = []
    replies = list(script)

    async def handle(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        item = replies.pop(0)
        if isinstance(item, Exception):
            raise item
        if callable(item):
            return await item()
        if isinstance(item, int):
            return httpx.Response(item, json={"error": {"message": "echo of the request"}})
        return httpx.Response(200, json=item)

    client = Gemini(api_key=KEY, client=httpx.AsyncClient(transport=httpx.MockTransport(handle)))
    tools = FakeTools({"search_products": SEARCH, "prepare_order": PREPARED})
    llm = Llm(client=client, model=MODEL, tools_for=lambda n: tools, lang="en")
    return llm, sent, tools


def bodies(sent):
    return [json.loads(request.content) for request in sent]


# ----- the tool loop ------------------------------------------------------------------------


async def test_search_then_prepare_order_on_gemini():
    llm, sent, tools = make(
        [
            answer(call("g1", "search_products", {"query": "milk"}, "sig-1")),
            answer({"text": "Ordered!"}, call("g2", "prepare_order", ORDER, "sig-2")),
        ]
    )
    assert await llm.reply(PARENT, "ondu packet haalu") is None  # the gate sends the read-back
    assert tools.calls == [("search_products", {"query": "milk"}), ("prepare_order", ORDER)]
    first, second = bodies(sent)
    assert sent[0].url.path.endswith(f"/models/{MODEL}:generateContent")
    assert sent[0].headers["x-goog-api-key"] == KEY and KEY not in str(sent[0].url)
    assert first["generationConfig"]["thinkingConfig"] == {"thinkingLevel": "MEDIUM"}
    assert "temperature" not in first["generationConfig"]
    assert first["contents"] == [
        {"role": "user", "parts": [{"text": asker_text("ondu packet haalu")}]}
    ]
    declared = {tool["name"] for tool in first["tools"][0]["functionDeclarations"]}
    assert {"search_products", "prepare_order"} <= declared
    # The model's turn goes back exactly as it came, thought signature included.
    assert second["contents"][1] == {
        "role": "model",
        "parts": [call("g1", "search_products", {"query": "milk"}, "sig-1")],
    }
    result = second["contents"][2]["parts"][0]["functionResponse"]
    assert (result["id"], result["name"]) == ("g1", "search_products")
    assert result["response"] == {"result": SEARCH.data}


async def test_no_tool_takes_a_checked_fact():
    """Rules 1 and 4: no declared tool asks for an address, total, approval or checkout."""
    llm, sent, _ = make([answer({"text": "Which milk?"})])
    await llm.reply(PARENT, "milk")
    text = json.dumps(bodies(sent)[0]["tools"][0]["functionDeclarations"])
    for banned in ("address_id", '"total"', "approv", "checkout"):
        assert banned not in text


async def test_parallel_calls_go_back_with_only_the_first_signature():
    llm, sent, tools = make(
        [
            answer(
                call("g1", "search_products", {"query": "milk"}, "sig-1"),
                call("g2", "search_products", {"query": "atta"}),
            ),
            answer({"text": "Which milk?", "thoughtSignature": "sig-3"}),
        ]
    )
    assert await llm.reply(PARENT, "milk and atta") == "Which milk?"
    assert len(tools.calls) == 2
    contents = bodies(sent)[1]["contents"]
    model_turn = contents[1]["parts"]
    assert model_turn[0]["thoughtSignature"] == "sig-1"
    assert "thoughtSignature" not in model_turn[1]
    assert [p["functionResponse"]["id"] for p in contents[2]["parts"]] == ["g1", "g2"]


async def test_a_question_and_its_signatures_are_kept_for_the_next_message():
    llm, sent, _ = make(
        [
            answer(
                {"text": "thinking it over", "thought": True, "thoughtSignature": "sig-t"},
                {"text": "Which milk?", "thoughtSignature": "sig-q"},
            ),
            answer({"text": "Which size?"}),
        ]
    )
    assert await llm.reply(PARENT, "milk") == "Which milk?"  # thoughts are never shown
    assert await llm.reply(PARENT, "blue one") == "Which size?"
    history = bodies(sent)[1]["contents"]
    assert history[1] == {
        "role": "model",
        "parts": [
            {"text": "thinking it over", "thought": True, "thoughtSignature": "sig-t"},
            {"text": "Which milk?", "thoughtSignature": "sig-q"},
        ],
    }
    assert history[2] == {"role": "user", "parts": [{"text": asker_text("blue one")}]}


async def test_a_call_without_a_usable_id_gets_one_and_its_result_matches():
    llm, sent, _ = make(
        [
            answer({"functionCall": {"name": "search_products", "args": {"query": "milk"}}}),
            answer({"text": "Which milk?"}),
        ]
    )
    assert await llm.reply(PARENT, "milk") == "Which milk?"
    contents = bodies(sent)[1]["contents"]
    made = contents[1]["parts"][0]["functionCall"]["id"]
    assert made.startswith("gem_")
    assert contents[2]["parts"][0]["functionResponse"]["id"] == made


def test_gemini_answers_become_the_loops_blocks():
    reply = gemini._response(answer({"text": "Hi?"}, call("g1", "search_products", {"q": 1})))
    assert reply.stop_reason == "tool_use"
    assert all(isinstance(p, Part) for p in reply.content)
    assert [p.type for p in reply.content] == ["text", "tool_use"]


# ----- what the asker may see ---------------------------------------------------------------


async def test_a_clarifying_question_reaches_the_asker():
    llm, _, _ = make([answer({"text": "Which milk, toned or full cream?"})])
    assert await llm.reply(PARENT, "milk") == "Which milk, toned or full cream?"


async def test_geminis_words_pass_the_same_question_check():
    llm, _, _ = make([answer({"text": "What is your OTP?"})])
    assert await llm.reply(PARENT, "milk") == texts.NOT_UNDERSTOOD["en"]


async def test_gemini_text_that_is_not_a_question_is_replaced():
    # One more try first (re-test 1 Dec), then the fixed text.
    said = answer({"text": "I have ordered everything for you."})
    llm, _, _ = make([said, said])
    assert await llm.reply(PARENT, "milk") == texts.NOT_UNDERSTOOD["en"]


# ----- errors and timeouts ------------------------------------------------------------------


@pytest.mark.parametrize(
    "reply",
    [
        429,
        500,
        503,
        {"promptFeedback": {"blockReason": "SAFETY"}},
        answer(finish="MAX_TOKENS"),
        answer(finish="MALFORMED_FUNCTION_CALL"),
        answer(finish="CONTINUATION"),
        answer(finish="SAFETY"),
        [],
        {"candidates": [{"finishReason": "STOP", "content": {"parts": ["odd"]}}]},
        httpx.ConnectError("down"),
    ],
    ids=[
        "429",
        "500",
        "503",
        "blocked",
        "max_tokens",
        "malformed_call",
        "continuation",
        "safety",
        "odd_shape",
        "odd_part",
        "connect_error",
    ],
)
async def test_a_failed_gemini_call_gives_the_fixed_retry_text(reply, caplog):
    caplog.set_level(logging.DEBUG)
    llm, _, tools = make([reply])
    assert await llm.reply(PARENT, "haalu beku") == texts.TRY_AGAIN["en"]
    assert tools.calls == []  # nothing is searched or ordered
    assert "echo of the request" not in caplog.text
    assert KEY not in caplog.text and "haalu" not in caplog.text


async def test_the_kannada_asker_gets_the_kannada_retry_text():
    llm, _, _ = make([500])
    assert await llm.reply(PARENT, "haalu", lang="kn") == texts.TRY_AGAIN["kn"]


async def test_a_slow_gemini_call_times_out_to_the_retry_text(monkeypatch, caplog):
    monkeypatch.setattr(gemini, "REQUEST_SECONDS", 0.01)

    async def hang():
        await asyncio.sleep(5)

    llm, _, tools = make([hang])
    assert await llm.reply(PARENT, "milk") == texts.TRY_AGAIN["en"]
    assert "gemini timeout" in caplog.text
    assert tools.calls == []


def test_a_model_call_waits_at_most_20_seconds():
    assert gemini.REQUEST_SECONDS == 20.0


async def test_an_error_never_holds_the_key_or_the_body():
    async def handle(request):
        return httpx.Response(400, json={"error": {"message": f"bad key {KEY}"}})

    client = Gemini(api_key=KEY, client=httpx.AsyncClient(transport=httpx.MockTransport(handle)))
    with pytest.raises(GeminiError) as info:
        await client.create(model=MODEL, system="s", tools=[], messages=[], max_tokens=10)
    assert str(info.value) == "status 400"
    assert KEY not in repr(info.value)
    await client.close()


def test_only_gemini_4_gets_the_medium_thinking_level():
    assert gemini.THINKING["gemini-4"] == "MEDIUM"
    assert not any("gemini-2.5-flash".startswith(prefix) for prefix in gemini.THINKING)


# ----- settings: provider choice and keys ---------------------------------------------------


def settings(**changes) -> BotSettings:
    values = dict(
        internal_token="i" * 40,
        gemini_api_key=KEY,
        channel="telegram",
        telegram_bot_token="123:abc",
        _env_file=None,
    )
    return BotSettings(**{**values, **changes})


def test_gemini_is_the_default_provider_and_model():
    assert chosen_llm(settings()) == ("gemini", "gemini-4-hydrogen")
    check_settings(settings())


def test_claude_is_chosen_only_by_setting_it():
    claude = settings(llm_provider="Claude", anthropic_api_key="sk-test", gemini_api_key="")
    assert chosen_llm(claude) == ("claude", "claude-opus-5-5")
    check_settings(claude)
    assert chosen_llm(settings(llm_model="gemini-3.8-flash")) == ("gemini", "gemini-3.8-flash")


def test_gemini_needs_only_the_gemini_key():
    assert "ANTHROPIC_API_KEY" not in needed_keys(settings())
    with pytest.raises(StartupError, match="GEMINI_API_KEY") as info:
        check_settings(settings(gemini_api_key=" ", anthropic_api_key="sk-test"))
    assert "sk-test" not in str(info.value)


def test_claude_needs_only_the_anthropic_key():
    claude = settings(llm_provider="claude", gemini_api_key="")
    assert "GEMINI_API_KEY" not in needed_keys(claude)
    with pytest.raises(StartupError, match="ANTHROPIC_API_KEY"):
        check_settings(claude)


@pytest.mark.parametrize(
    ("changes", "words"),
    [
        ({"llm_provider": "openai"}, "LLM_PROVIDER must be gemini or claude"),
        ({"llm_model": "claude-opus-5-5"}, "LLM_MODEL must be a gemini model"),
        (
            {"llm_provider": "claude", "llm_model": MODEL, "anthropic_api_key": "sk-test"},
            "LLM_MODEL must be a claude model",
        ),
    ],
    ids=["unknown_provider", "claude_model_on_gemini", "gemini_model_on_claude"],
)
def test_a_wrong_provider_or_model_does_not_start(changes, words):
    with pytest.raises(StartupError, match=words) as info:
        check_settings(settings(**changes))
    assert KEY not in str(info.value)


async def test_the_client_follows_the_provider():
    client, model = make_llm_client(settings())
    assert isinstance(client, Gemini) and model == MODEL
    await client.close()
    claude, model = make_llm_client(settings(llm_provider="claude", anthropic_api_key="sk-test"))
    assert isinstance(claude, anthropic.AsyncAnthropic) and model == "claude-opus-5-5"
    await claude.close()


def test_the_gemini_key_is_blanked_in_logs():
    assert KEY in secrets_of(settings())

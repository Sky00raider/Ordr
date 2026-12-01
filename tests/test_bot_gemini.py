"""The Gemini backup: used only when Claude fails, and the loop's rules still hold."""

import asyncio
import json

import anthropic
import httpx
import pytest
from bot_fakes import PARENT, FakeAnthropic, FakeTools, response, text_block, tool_use

from ordr.bot import texts
from ordr.bot.gemini import (
    COOLDOWN_SECONDS,
    SKIP_SIGNATURE,
    FallbackClient,
    Gemini,
    GeminiClient,
)
from ordr.bot.llm import Llm
from ordr.bot.mcp_tools import ToolResult
from ordr.bot.runtime import make_backup_llm, make_llm_client, secrets_of
from ordr.bot.settings import BotSettings, StartupError, check_settings

KEY = "gemini-secret-key-for-tests"
SEARCH = ToolResult(True, data={"products": [{"sku_id": "s1", "spin_id": "p1", "name": "Milk"}]})
PREPARED = ToolResult(True, data={"mandate_id": "m1", "status": "prepared"})
ORDER = {"items": [{"sku_id": "s1", "spin_id": "p1", "qty": 1, "heard_as": "haalu"}]}


def down() -> anthropic.APIConnectionError:
    return anthropic.APIConnectionError(request=httpx.Request("POST", "https://x.test"))


def answer(*parts, finish="STOP"):
    return {"candidates": [{"finishReason": finish, "content": {"role": "model", "parts": parts}}]}


def call(call_id, name, args, signature=None):
    part = {"functionCall": {"id": call_id, "name": name, "args": args}}
    if signature:
        part["thoughtSignature"] = signature
    return part


def make(claude_script, gemini_script, clock=lambda: 0.0, **options):
    sent: list[httpx.Request] = []
    replies = list(gemini_script)

    def handle(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        item = replies.pop(0)
        if isinstance(item, int):
            return httpx.Response(item, json={"error": {"message": "echo of the request"}})
        return httpx.Response(200, json=item)

    claude = FakeAnthropic(claude_script)
    client = FallbackClient(
        primary=claude,
        backup=Gemini(api_key=KEY, client=httpx.AsyncClient(transport=httpx.MockTransport(handle))),
        backup_model="gemini-3.8-flash",
        clock=clock,
        **options,
    )
    tools = FakeTools({"search_products": SEARCH, "prepare_order": PREPARED})
    llm = Llm(client=client, model="claude-opus-5-5", tools_for=lambda n: tools, lang="en")
    return llm, claude, sent, tools


def bodies(sent):
    return [json.loads(request.content) for request in sent]


async def test_gemini_is_not_called_while_claude_works():
    llm, _, sent, _ = make([response([text_block("Which milk?")], "end_turn")], [])
    assert await llm.reply(PARENT, "milk") == "Which milk?"
    assert sent == []


async def test_a_claude_error_goes_to_gemini_and_the_order_is_prepared():
    llm, claude, sent, tools = make(
        [down()],
        [
            answer(call("g1", "search_products", {"query": "milk"}, "sig-1")),
            answer({"text": "Ordered!"}, call("g2", "prepare_order", ORDER, "sig-2")),
        ],
    )
    assert await llm.reply(PARENT, "milk") is None  # the gate sends the read-back
    assert [name for name, _ in tools.calls] == ["search_products", "prepare_order"]
    assert len(claude.requests) == 1  # skipped during the cooldown
    first, second = bodies(sent)
    assert sent[0].url.path.endswith("/models/gemini-3.8-flash:generateContent")
    assert sent[0].headers["x-goog-api-key"] == KEY and KEY not in str(sent[0].url)
    assert first["contents"] == [{"role": "user", "parts": [{"text": "milk"}]}]
    declared = first["tools"][0]["functionDeclarations"]
    assert "prepare_order" in [tool["name"] for tool in declared]
    assert second["contents"][1] == {
        "role": "model",
        "parts": [call("g1", "search_products", {"query": "milk"}, "sig-1")],
    }
    result = second["contents"][2]["parts"][0]["functionResponse"]
    assert (result["id"], result["name"]) == ("g1", "search_products")
    assert result["response"] == {"result": SEARCH.data}


async def test_gemini_can_take_over_in_the_middle_of_a_claude_tool_loop():
    llm, _, sent, _ = make(
        [
            response(
                [
                    tool_use("toolu_1", "search_products", {"query": "milk"}),
                    tool_use("toolu_2", "search_products", {"query": "atta"}),
                ],
                "tool_use",
            ),
            down(),
        ],
        [answer({"text": "Which milk?"})],
    )
    assert await llm.reply(PARENT, "milk and atta") == "Which milk?"
    calls = bodies(sent)[0]["contents"][1]["parts"]
    assert calls[0]["thoughtSignature"] == SKIP_SIGNATURE
    assert "thoughtSignature" not in calls[1]  # only the first of a parallel set


async def test_claude_is_tried_again_after_the_cooldown_with_geminis_turns_in_history():
    now = [0.0]
    llm, claude, _, _ = make(
        [down(), response([text_block("Which size?")], "end_turn")],
        [answer({"text": "thinking it over", "thought": True}, {"text": "Which milk?"})],
        clock=lambda: now[0],
    )
    assert await llm.reply(PARENT, "milk") == "Which milk?"  # thoughts are never shown
    now[0] = COOLDOWN_SECONDS + 1
    assert await llm.reply(PARENT, "blue one") == "Which size?"
    history = claude.requests[1]["messages"]
    assert [block.text for block in history[1]["content"]] == ["Which milk?"]


async def test_a_slow_claude_goes_to_gemini():
    async def hang():
        await asyncio.sleep(5)

    llm, _, _, _ = make([hang], [answer({"text": "Which milk?"})], primary_seconds=0.01)
    assert await llm.reply(PARENT, "milk") == "Which milk?"


async def test_a_claude_refusal_does_not_go_to_gemini():
    llm, _, sent, _ = make([response([text_block("No.")], "refusal")], [])
    assert await llm.reply(PARENT, "milk") == texts.TRY_AGAIN["en"]
    assert sent == []


@pytest.mark.parametrize(
    "reply",
    [429, {"promptFeedback": {"blockReason": "SAFETY"}}, answer(finish="MAX_TOKENS"), []],
    ids=["http_error", "blocked", "max_tokens", "odd_shape"],
)
async def test_when_gemini_also_fails_the_asker_gets_the_fixed_retry_text(reply, caplog):
    llm, _, _, _ = make([down()], [reply])
    assert await llm.reply(PARENT, "milk") == texts.TRY_AGAIN["en"]
    assert "echo of the request" not in caplog.text and KEY not in caplog.text


async def test_geminis_words_pass_the_same_question_check():
    llm, _, _, _ = make([down()], [answer({"text": "What is your OTP?"})])
    assert await llm.reply(PARENT, "milk") == texts.NOT_UNDERSTOOD["en"]


def settings(**changes) -> BotSettings:
    values = dict(
        internal_token="i" * 40,
        anthropic_api_key="sk-test",
        channel="telegram",
        telegram_bot_token="123:abc",
        _env_file=None,
    )
    return BotSettings(**{**values, **changes})


async def test_the_backup_exists_only_with_a_key():
    claude = anthropic.AsyncAnthropic(api_key="sk-test")
    assert make_backup_llm(settings(gemini_api_key="  "), claude) is None
    backup = make_backup_llm(settings(gemini_api_key=KEY), claude)
    assert isinstance(backup, FallbackClient)
    await backup.close()
    assert KEY in secrets_of(settings(gemini_api_key=KEY))


def test_a_gemini_key_needs_a_model():
    check_settings(settings(gemini_model=""))
    with pytest.raises(StartupError, match="GEMINI_MODEL"):
        check_settings(settings(gemini_api_key=KEY, gemini_model=" "))


async def test_gemini_as_the_main_model_is_called_directly_with_llm_model():
    sent: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return httpx.Response(200, json=answer({"text": "Which milk?"}))

    gemini = Gemini(api_key=KEY, client=httpx.AsyncClient(transport=httpx.MockTransport(handle)))
    client = GeminiClient(gemini)
    tools = FakeTools({})
    llm = Llm(client=client, model="gemini-4-hydrogen", tools_for=lambda n: tools, lang="en")
    assert await llm.reply(PARENT, "milk") == "Which milk?"
    assert len(sent) == 1
    assert sent[0].url.path.endswith("/models/gemini-4-hydrogen:generateContent")
    config = json.loads(sent[0].content)["generationConfig"]
    assert config["thinkingConfig"] == {"thinkingLevel": "LOW"}
    await client.close()


async def test_llm_provider_picks_the_client():
    client, closer = make_llm_client(
        settings(llm_provider="Gemini", anthropic_api_key="", gemini_api_key=KEY)
    )
    assert isinstance(client, GeminiClient) and closer is client
    await client.close()
    client, closer = make_llm_client(settings())
    assert isinstance(client, anthropic.AsyncAnthropic) and closer is None
    client, closer = make_llm_client(settings(gemini_api_key=KEY))
    assert isinstance(client, FallbackClient) and closer is client
    await client.close()


def test_gemini_as_main_needs_its_key_not_claudes():
    check_settings(settings(llm_provider="gemini", anthropic_api_key="", gemini_api_key=KEY))
    with pytest.raises(StartupError, match="GEMINI_API_KEY"):
        check_settings(settings(llm_provider="gemini", gemini_api_key=" "))
    with pytest.raises(StartupError, match="LLM_PROVIDER"):
        check_settings(settings(llm_provider="openai"))

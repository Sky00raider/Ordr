"""Recipe ask: dish request asks which usual ingredients are needed first (PRD v1.5 s. 9E)."""

from bot_fakes import PARENT, FakeAnthropic, FakeTools, response, text_block, tool_use

from ordr.bot.llm import SYSTEM, Llm
from ordr.bot.mcp_tools import ToolResult


def test_system_prompt_has_recipe_ask_rule():
    low = SYSTEM.lower()
    assert "bisi bele bath" in low
    assert "which of these do you need" in low
    assert "wait until the parent names the items" in low


async def test_recipe_ask_asks_ingredients_without_ordering_then_orders_named_items():
    tools = FakeTools(
        {
            "search_products": ToolResult(
                True,
                data={"products": [{"sku_id": "sku_toor_1kg", "spin_id": "spin_toor_1kg"}]},
            ),
            "prepare_order": ToolResult(True, data={"mandate_id": "m1", "status": "prepared"}),
        }
    )
    question = "Which of these do you need: toor dal, tamarind, bisi bele bath powder, ghee?"
    client = FakeAnthropic(
        [
            response([text_block(question)], "end_turn"),
            response([tool_use("u1", "search_products", {"query": "toor dal"})], "tool_use"),
            response(
                [
                    tool_use(
                        "u2",
                        "prepare_order",
                        {
                            "items": [
                                {
                                    "sku_id": "sku_toor_1kg",
                                    "spin_id": "spin_toor_1kg",
                                    "qty": 1,
                                    "heard_as": "toor dal",
                                }
                            ]
                        },
                    )
                ],
                "tool_use",
            ),
            response([text_block("Done")], "end_turn"),
        ]
    )
    llm = Llm(client=client, model="claude-opus-5-5", tools_for=lambda _: tools, lang="en")

    # Turn 1: recipe ask -> clarifying question only, 0 tool calls.
    reply1 = await llm.reply(PARENT, "I'm making bisi bele bath", lang="en")
    assert reply1 == question
    assert tools.calls == []

    # Turn 2: asker names the item -> searches and calls prepare_order.
    reply2 = await llm.reply(PARENT, "toor dal", lang="en")
    assert reply2 is None
    assert [name for name, _ in tools.calls] == ["search_products", "prepare_order"]

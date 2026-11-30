"""Unit tests for the manual item-matching eval harness and scoring. No paid APIs."""

import json

from bot_fakes import FakeAnthropic, response, text_block, tool_use

from ordr.bot.llm import SYSTEM
from ordr.matching.eval import (
    CatalogueTools,
    EvalCase,
    ExpectedItem,
    PreparedItem,
    evaluate_dataset,
    format_report,
    load_dataset,
    normalize_size,
    score_case,
    summarize,
)
from ordr.store.catalogue import load_catalogue


async def test_catalogue_tools_searches_and_enforces_rule_5():
    tools = CatalogueTools(load_catalogue())
    res = await tools.call("search_products", {"query": "haalu"})
    assert res.ok
    products = res.data["products"]
    assert len(products) >= 2

    bad = await tools.call(
        "prepare_order",
        {"items": [{"sku_id": "sku_fake", "spin_id": "spin_fake", "qty": 1, "heard_as": "haalu"}]},
    )
    assert not bad.ok and bad.code == "item_not_from_search"

    first = products[0]
    ok = await tools.call(
        "prepare_order",
        {
            "items": [
                {
                    "sku_id": first["sku_id"],
                    "spin_id": first["spin_id"],
                    "qty": 2,
                    "heard_as": "haalu",
                }
            ]
        },
    )
    assert ok.ok
    assert tools.prepared is not None and len(tools.prepared) == 1
    assert tools.prepared[0].qty == 2


def test_normalize_size_handles_metric_and_counts():
    assert normalize_size("500 ml") == normalize_size("500ml") == normalize_size("0.5 L")
    assert normalize_size("half kg") == normalize_size("500 g") == normalize_size("0.5 kg")
    assert normalize_size("1 L") == normalize_size("1000 ml")
    assert normalize_size("1 dozen") == normalize_size("12 pcs")
    assert normalize_size("half dozen") == normalize_size("6 pcs")


def test_score_case_and_summarize_all_verdicts():
    clear = EvalCase(
        id="vn01.ogg",
        lang="kn",
        speaker="elder",
        said="two packets nandini toned milk 500 ml",
        items=(ExpectedItem(item="nandini toned milk", size="500 ml", qty=2),),
        should_ask=False,
    )
    ambiguous = EvalCase(
        id="vn02.ogg",
        lang="en",
        speaker="cook",
        said="get milk",
        items=(ExpectedItem(item="milk", size="", qty=1),),
        should_ask=True,
    )
    prep_ok = [
        PreparedItem(
            sku_id="sku_nandini_toned_500ml",
            spin_id="spin_nandini_toned_500ml",
            name="Nandini Toned Milk",
            brand="Nandini",
            pack="500 ml",
            keywords=("dairy", "haalu"),
            qty=2,
            heard_as="nandini toned milk",
        )
    ]
    prep_wrong = [
        PreparedItem(
            sku_id="sku_nandini_toned_1l",
            spin_id="spin_nandini_toned_1l",
            name="Nandini Toned Milk",
            brand="Nandini",
            pack="1 L",
            keywords=("dairy", "haalu"),
            qty=2,
            heard_as="nandini toned milk",
        )
    ]

    r_match = score_case(clear, prepared=prep_ok, reply=None, elapsed_s=1.0)
    assert r_match.matched and not r_match.asked and not r_match.wrong_without_asking

    r_wrong = score_case(clear, prepared=prep_wrong, reply=None, elapsed_s=1.0)
    assert not r_wrong.matched and not r_wrong.asked and r_wrong.wrong_without_asking

    r_clear_asked = score_case(clear, prepared=None, reply="Which size?", elapsed_s=1.0)
    assert not r_clear_asked.matched and r_clear_asked.asked
    assert not r_clear_asked.wrong_without_asking

    r_ambig_asked = score_case(ambiguous, prepared=None, reply="Which milk?", elapsed_s=1.0)
    assert r_ambig_asked.matched and r_ambig_asked.asked and not r_ambig_asked.wrong_without_asking

    r_ambig_prep = score_case(ambiguous, prepared=prep_ok, reply=None, elapsed_s=1.0)
    assert not r_ambig_prep.matched and not r_ambig_prep.asked and r_ambig_prep.wrong_without_asking

    s = summarize([r_match, r_wrong, r_ambig_asked, r_ambig_prep])
    assert s["total"] == 4
    assert s["matched"] == 2
    assert s["asked"] == 1
    assert s["wrong_without_asking"] == 2


async def test_evaluate_dataset_end_to_end_with_fake_anthropic(tmp_path):
    dataset_path = tmp_path / "expected.json"
    dataset_path.write_text(
        json.dumps(
            [
                {
                    "file": "vn01.ogg",
                    "lang": "kn",
                    "speaker": "elder",
                    "said": "nandini toned milk 500 ml 2 packets",
                    "items": [{"item": "nandini toned milk", "size": "500 ml", "qty": 2}],
                    "should_ask": False,
                },
                {
                    "file": "vn02.ogg",
                    "lang": "en",
                    "speaker": "cook",
                    "said": "haalu",
                    "items": [{"item": "milk", "size": "", "qty": 1}],
                    "should_ask": True,
                },
            ]
        ),
        encoding="utf-8",
    )
    cases = load_dataset(dataset_path)
    client = FakeAnthropic(
        [
            response([tool_use("s1", "search_products", {"query": "nandini milk"})], "tool_use"),
            response(
                [
                    tool_use(
                        "p1",
                        "prepare_order",
                        {
                            "items": [
                                {
                                    "sku_id": "sku_nandini_toned_500ml",
                                    "spin_id": "spin_nandini_toned_500ml",
                                    "qty": 2,
                                    "heard_as": "nandini toned milk 500 ml",
                                }
                            ]
                        },
                    )
                ],
                "tool_use",
            ),
            response([text_block("Which milk and pack size?")], "end_turn"),
        ]
    )
    results = await evaluate_dataset(
        cases,
        client=client,
        model="claude-opus-5-5",
        catalogue=load_catalogue(),
    )
    report = format_report(results)
    assert "Match rate: 100.0% (2/2)" in report
    assert "Ask rate: 50.0% (1/2)" in report
    assert "Wrong without asking: 0.0% (0/2)" in report


def test_system_prompt_keeps_rules_and_no_product_names():
    assert "usual: true" in SYSTEM
    assert "usual_qty" in SYSTEM
    assert "half kg" in SYSTEM
    assert "haalu" in SYSTEM
    for brand in ("Nandini", "Greenmeadow", "Sunrise", "Brightfield", "Golden Fields"):
        assert brand not in SYSTEM


def test_normalize_size_fractions_and_pieces_and_empty_item_rejected():
    assert normalize_size("1/2 kg") == "500g"
    assert normalize_size("1/4 kg") == "250g"
    assert normalize_size("1/2 l") == "500ml"
    assert normalize_size("6 pieces") == "6pcs"
    assert normalize_size("12 pieces") == "12pcs"

    from ordr.matching.eval import items_match

    prep = [
        PreparedItem(
            sku_id="sku_1",
            spin_id="spin_1",
            name="Nandini Toned Milk",
            brand="Nandini",
            pack="500 ml",
            keywords=("milk",),
            qty=1,
            heard_as="milk",
        )
    ]
    assert not items_match((ExpectedItem(item="", size="", qty=1),), prep)


async def test_evaluate_dataset_scores_fallbacks_refusals_and_prepare_errors_as_error():
    import anthropic
    import httpx

    ambiguous = EvalCase(
        id="vn_err.ogg",
        lang="en",
        speaker="cook",
        said="haalu",
        items=(ExpectedItem(item="milk", size="", qty=1),),
        should_ask=True,
    )
    req = httpx.Request("POST", "https://api.anthropic.com/v1/messages")
    client = FakeAnthropic(
        [
            anthropic.APIConnectionError(request=req),
            response([text_block("cannot help")], "refusal"),
            response([text_block("no question mark here")], "end_turn"),
            response(
                [
                    tool_use(
                        "p1",
                        "prepare_order",
                        {
                            "items": [
                                {
                                    "sku_id": "sku_unsearched",
                                    "spin_id": "spin_unsearched",
                                    "qty": 1,
                                    "heard_as": "milk",
                                }
                            ]
                        },
                    )
                ],
                "tool_use",
            ),
        ]
    )
    results = await evaluate_dataset(
        [ambiguous, ambiguous, ambiguous, ambiguous],
        client=client,
        model="claude-opus-5-5",
        catalogue=load_catalogue(),
    )
    assert [r.outcome for r in results] == ["error", "error", "error", "error"]
    assert all(not r.matched and not r.asked and not r.wrong_without_asking for r in results)


async def test_evaluate_dataset_handles_stt_error_and_empty_transcript(tmp_path):
    (tmp_path / "a.ogg").write_bytes(b"audio1")
    (tmp_path / "b.ogg").write_bytes(b"audio2")
    cases = [
        EvalCase(
            id="a.ogg",
            lang="en",
            speaker="elder",
            said="milk",
            items=(),
            should_ask=True,
            file="a.ogg",
        ),
        EvalCase(
            id="b.ogg",
            lang="en",
            speaker="elder",
            said="milk",
            items=(),
            should_ask=True,
            file="b.ogg",
        ),
    ]

    class StubStt:
        async def transcribe(self, audio: bytes, audio_type: str, lang: str) -> str:
            if audio == b"audio1":
                raise RuntimeError("stt down")
            return "   "

    results = await evaluate_dataset(
        cases,
        client=FakeAnthropic([]),
        model="claude-opus-5-5",
        catalogue=load_catalogue(),
        stt=StubStt(),
        audio_dir=tmp_path,
    )
    assert [r.outcome for r in results] == ["error", "error"]
    assert results[0].error == "stt:RuntimeError"
    assert results[1].error == "stt:empty_transcript"

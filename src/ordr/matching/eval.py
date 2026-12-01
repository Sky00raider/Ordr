"""Manual item-matching evaluation runner (`python -m ordr.matching.eval`).

Runs Farzin's `expected.json` dataset through `Llm` against a local catalogue harness
(no gate/store server needed) and reports:
- match rate
- ask rate
- wrong-without-asking rate

The CLI is manual only and never run by pytest (live runs use paid APIs).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from ordr.bot import texts
from ordr.bot.llm import Llm
from ordr.bot.mcp_tools import ToolResult
from ordr.bot.runtime import make_llm_client, make_stt
from ordr.bot.settings import SPEECH_PROVIDERS, BotSettings, StartupError, chosen_llm, needed_keys
from ordr.store.catalogue import load_catalogue

EVAL_TOOL_DEFS: list[dict[str, Any]] = [
    {
        "name": "search_products",
        "description": "Search the store catalogue for groceries and essentials.",
        "input_schema": {
            "type": "object",
            "properties": {"query": {"type": "string"}},
            "required": ["query"],
        },
    },
    {
        "name": "prepare_order",
        "description": "Prepare an order from items returned by search_products.",
        "input_schema": {
            "type": "object",
            "properties": {
                "items": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "sku_id": {"type": "string"},
                            "spin_id": {"type": "string"},
                            "qty": {"type": "integer", "minimum": 1},
                            "heard_as": {"type": "string"},
                        },
                        "required": ["sku_id", "spin_id", "qty", "heard_as"],
                        "additionalProperties": False,
                    },
                }
            },
            "required": ["items"],
            "additionalProperties": False,
        },
    },
    {
        "name": "get_order_status",
        "description": "Get the status of an order by mandate_id.",
        "input_schema": {
            "type": "object",
            "properties": {"mandate_id": {"type": "string"}},
            "required": ["mandate_id"],
        },
    },
    {
        "name": "abort_order",
        "description": "Stop an open order by mandate_id.",
        "input_schema": {
            "type": "object",
            "properties": {"mandate_id": {"type": "string"}},
            "required": ["mandate_id"],
        },
    },
    {
        "name": "get_audit_log",
        "description": "Read recent audit log entries.",
        "input_schema": {
            "type": "object",
            "properties": {"limit": {"type": "integer"}},
        },
    },
]


@dataclass(frozen=True)
class PreparedItem:
    sku_id: str
    spin_id: str
    name: str
    brand: str
    pack: str
    keywords: tuple[str, ...]
    qty: int
    heard_as: str


@dataclass(frozen=True)
class ExpectedItem:
    item: str
    size: str = ""
    qty: int = 1
    sku_id: str | None = None


@dataclass(frozen=True)
class EvalCase:
    id: str
    lang: str
    speaker: str
    said: str
    items: tuple[ExpectedItem, ...]
    should_ask: bool
    file: str | None = None


@dataclass(frozen=True)
class CaseResult:
    case_id: str
    lang: str
    said: str
    should_ask: bool
    outcome: str
    matched: bool
    asked: bool
    wrong_without_asking: bool
    reply: str | None
    prepared: tuple[PreparedItem, ...] | None
    elapsed_s: float
    error: str | None = None


class CatalogueTools:
    """In-memory 5-tool harness backed by `catalogue.py`, enforcing rule 5."""

    def __init__(
        self,
        catalogue: list[dict[str, Any]],
        *,
        defaults: dict[str, int] | None = None,
    ) -> None:
        self.catalogue = catalogue
        self.defaults = defaults or {}
        self._seen: dict[tuple[str, str], tuple[dict[str, Any], dict[str, Any]]] = {}
        self.prepared: list[PreparedItem] | None = None
        self.last_prepare_error: str | None = None
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def __aenter__(self) -> CatalogueTools:
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None

    async def list_tools(self) -> list[dict[str, Any]]:
        return list(EVAL_TOOL_DEFS)

    async def call(self, name: str, arguments: dict[str, Any]) -> ToolResult:
        self.calls.append((name, arguments))
        if name == "search_products":
            return self._search(str(arguments.get("query") or ""))
        if name == "prepare_order":
            return self._prepare(arguments.get("items"))
        if name in ("get_order_status", "abort_order"):
            return ToolResult(False, code="not_found")
        if name == "get_audit_log":
            return ToolResult(True, data={"entries": []})
        return ToolResult(False, code="not_found")

    def _search(self, query: str) -> ToolResult:
        tokens = query.lower().split()
        if not tokens:
            return ToolResult(True, data={"products": []})
        results: list[dict[str, Any]] = []
        for product in self.catalogue:
            haystack = " ".join(
                [
                    product["name"],
                    product["brand"],
                    product.get("category", ""),
                    *product.get("keywords", []),
                ]
            ).lower()
            if not all(t in haystack for t in tokens):
                continue
            for v in product["variations"]:
                sku_id = v["sku_id"]
                spin_id = v["spin_id"]
                self._seen[(sku_id, spin_id)] = (product, v)
                entry: dict[str, Any] = {
                    "sku_id": sku_id,
                    "spin_id": spin_id,
                    "name": product["name"],
                    "brand": product["brand"],
                    "pack": v["pack"],
                    "price_paise": v["price_paise"],
                    "in_stock": v.get("in_stock", True),
                    "max_qty": v.get("max_qty", 10),
                }
                if sku_id in self.defaults:
                    entry["usual"] = True
                    entry["usual_qty"] = self.defaults[sku_id]
                results.append(entry)
        return ToolResult(True, data={"products": results})

    def _prepare(self, raw_items: Any) -> ToolResult:
        def fail(code: str) -> ToolResult:
            self.last_prepare_error = code
            return ToolResult(False, code=code)

        if not isinstance(raw_items, list) or not raw_items:
            return fail("not_found")
        resolved: list[PreparedItem] = []
        for item in raw_items:
            if not isinstance(item, dict):
                return fail("not_found")
            sku_id = item.get("sku_id")
            spin_id = item.get("spin_id")
            qty = item.get("qty")
            heard_as = item.get("heard_as")
            if (
                not isinstance(sku_id, str)
                or not isinstance(spin_id, str)
                or isinstance(qty, bool)
                or not isinstance(qty, int)
                or qty < 1
                or not isinstance(heard_as, str)
            ):
                return fail("not_found")
            found = self._seen.get((sku_id, spin_id))
            if found is None:
                return fail("item_not_from_search")
            product, v = found
            if not v.get("in_stock", True):
                return fail("not_available")
            resolved.append(
                PreparedItem(
                    sku_id=sku_id,
                    spin_id=spin_id,
                    name=product["name"],
                    brand=product["brand"],
                    pack=v["pack"],
                    keywords=tuple(product.get("keywords", [])),
                    qty=qty,
                    heard_as=heard_as,
                )
            )
        self.last_prepare_error = None
        self.prepared = resolved
        return ToolResult(True, data={"mandate_id": "eval-mandate", "status": "prepared"})


def normalize_size(text: str) -> str:
    """Normalize metric and count pack sizes (e.g. '0.5 kg' -> '500g', '1 L' -> '1000ml')."""
    s = " ".join(text.lower().strip().split())
    if not s:
        return ""
    aliases = {
        "half kg": "500g",
        "1/2 kg": "500g",
        "ardha kg": "500g",
        "quarter kg": "250g",
        "1/4 kg": "250g",
        "kaal kg": "250g",
        "half l": "500ml",
        "1/2 l": "500ml",
        "half litre": "500ml",
        "1/2 litre": "500ml",
        "half liter": "500ml",
        "1/2 liter": "500ml",
        "half dozen": "6pcs",
        "1/2 dozen": "6pcs",
        "1 dozen": "12pcs",
        "one dozen": "12pcs",
    }
    if s in aliases:
        return aliases[s]
    m = re.fullmatch(
        r"(\d+(?:\.\d+)?)\s*(kg|g|gm|gms|l|ltr|litre|liter|ml|pcs|pc|piece|pieces|pack|packs)?",
        s,
    )
    if not m:
        return s.replace(" ", "")
    num = float(m.group(1))
    unit = m.group(2) or "pcs"
    if unit == "kg":
        return f"{int(round(num * 1000))}g"
    if unit in ("g", "gm", "gms"):
        return f"{int(round(num))}g"
    if unit in ("l", "ltr", "litre", "liter"):
        return f"{int(round(num * 1000))}ml"
    if unit == "ml":
        return f"{int(round(num))}ml"
    if unit in ("pcs", "pc", "piece", "pieces", "pack", "packs"):
        return f"{int(round(num))}pcs"
    return f"{num:g}{unit}"


def _item_fits(exp: ExpectedItem, prep: PreparedItem) -> bool:
    if exp.qty != prep.qty:
        return False
    if exp.sku_id is not None:
        return exp.sku_id == prep.sku_id
    haystack = " ".join([prep.name, prep.brand, *prep.keywords]).lower()
    tokens = [t for t in exp.item.lower().split() if t]
    if not tokens or not all(t in haystack for t in tokens):
        return False
    if exp.size.strip():
        return normalize_size(exp.size) == normalize_size(prep.pack)
    return True


def items_match(expected: tuple[ExpectedItem, ...], prepared: list[PreparedItem]) -> bool:
    """One-to-one match between expected items and prepared items."""
    if len(expected) != len(prepared):
        return False
    used = [False] * len(prepared)

    def backtrack(idx: int) -> bool:
        if idx == len(expected):
            return True
        exp = expected[idx]
        for j, prep in enumerate(prepared):
            if not used[j] and _item_fits(exp, prep):
                used[j] = True
                if backtrack(idx + 1):
                    return True
                used[j] = False
        return False

    return backtrack(0)


def load_dataset(path: Path) -> list[EvalCase]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, list):
        raise ValueError("expected.json must be a JSON list")
    cases: list[EvalCase] = []
    for idx, row in enumerate(raw):
        case_id = str(row.get("file") or row.get("id") or f"case_{idx + 1:02d}")
        items = tuple(
            ExpectedItem(
                item=str(it.get("item") or ""),
                size=str(it.get("size") or ""),
                qty=int(it.get("qty", 1)),
                sku_id=it.get("sku_id"),
            )
            for it in row.get("items", [])
        )
        cases.append(
            EvalCase(
                id=case_id,
                lang=str(row.get("lang") or "en"),
                speaker=str(row.get("speaker") or "asker"),
                said=str(row.get("said") or ""),
                items=items,
                should_ask=bool(row.get("should_ask", False)),
                file=row.get("file"),
            )
        )
    return cases


def score_case(
    case: EvalCase,
    *,
    prepared: list[PreparedItem] | None,
    reply: str | None,
    elapsed_s: float,
    error: str | None = None,
) -> CaseResult:
    if prepared is not None:
        if case.should_ask:
            return CaseResult(
                case_id=case.id,
                lang=case.lang,
                said=case.said,
                should_ask=True,
                outcome="prepared_when_should_ask",
                matched=False,
                asked=False,
                wrong_without_asking=True,
                reply=None,
                prepared=tuple(prepared),
                elapsed_s=elapsed_s,
            )
        ok = items_match(case.items, prepared)
        return CaseResult(
            case_id=case.id,
            lang=case.lang,
            said=case.said,
            should_ask=False,
            outcome="matched" if ok else "wrong_items",
            matched=ok,
            asked=False,
            wrong_without_asking=not ok,
            reply=None,
            prepared=tuple(prepared),
            elapsed_s=elapsed_s,
        )
    if error is not None or reply is None:
        return CaseResult(
            case_id=case.id,
            lang=case.lang,
            said=case.said,
            should_ask=case.should_ask,
            outcome="error",
            matched=False,
            asked=False,
            wrong_without_asking=False,
            reply=reply,
            prepared=None,
            elapsed_s=elapsed_s,
            error=error or "empty_reply",
        )
    return CaseResult(
        case_id=case.id,
        lang=case.lang,
        said=case.said,
        should_ask=case.should_ask,
        outcome="asked",
        matched=case.should_ask,
        asked=True,
        wrong_without_asking=False,
        reply=reply,
        prepared=None,
        elapsed_s=elapsed_s,
    )


def summarize(results: list[CaseResult]) -> dict[str, Any]:
    total = len(results)
    matched = sum(1 for r in results if r.matched)
    asked = sum(1 for r in results if r.asked)
    wrong = sum(1 for r in results if r.wrong_without_asking)
    errors = sum(1 for r in results if r.outcome == "error")
    clear = [r for r in results if not r.should_ask]
    ambiguous = [r for r in results if r.should_ask]
    return {
        "total": total,
        "matched": matched,
        "match_rate": (matched / total) if total else 0.0,
        "asked": asked,
        "ask_rate": (asked / total) if total else 0.0,
        "wrong_without_asking": wrong,
        "wrong_without_asking_rate": (wrong / total) if total else 0.0,
        "errors": errors,
        "clear_total": len(clear),
        "clear_matched": sum(1 for r in clear if r.matched),
        "ambiguous_total": len(ambiguous),
        "ambiguous_asked": sum(1 for r in ambiguous if r.asked),
    }


def format_report(results: list[CaseResult]) -> str:
    lines = [
        f"{'Case':<16} {'Lang':<4} {'Outcome':<26} {'Time':>6}  Said",
        "-" * 78,
    ]
    for r in results:
        snippet = r.said if len(r.said) <= 32 else r.said[:29] + "..."
        lines.append(f"{r.case_id:<16} {r.lang:<4} {r.outcome:<26} {r.elapsed_s:>5.1f}s  {snippet}")
    s = summarize(results)
    lines.extend(
        [
            "-" * 78,
            f"Total: {s['total']}  "
            f"Clear: {s['clear_matched']}/{s['clear_total']}  "
            f"Ambiguous asked: {s['ambiguous_asked']}/{s['ambiguous_total']}  "
            f"Errors: {s['errors']}",
            f"Match rate: {s['match_rate']:.1%} ({s['matched']}/{s['total']})",
            f"Ask rate: {s['ask_rate']:.1%} ({s['asked']}/{s['total']})",
            f"Wrong without asking: {s['wrong_without_asking_rate']:.1%} "
            f"({s['wrong_without_asking']}/{s['total']})",
        ]
    )
    return "\n".join(lines)


def _fixed_error_replies() -> frozenset[str]:
    out = set(texts.TRY_AGAIN.values()) | set(texts.NOT_UNDERSTOOD.values())
    for table in texts.PREPARE_FAILED.values():
        out.update(table.values())
    return frozenset(out)


async def evaluate_dataset(
    cases: list[EvalCase],
    *,
    client: Any,
    model: str,
    catalogue: list[dict[str, Any]],
    stt: Any = None,
    audio_dir: Path | None = None,
) -> list[CaseResult]:
    results: list[CaseResult] = []
    fallback_replies = _fixed_error_replies()
    for case in cases:
        utterance = case.said
        t0 = time.monotonic()
        if stt is not None and case.file and audio_dir is not None:
            audio_path = audio_dir / case.file
            if audio_path.is_file():
                try:
                    utterance = (
                        await stt.transcribe(audio_path.read_bytes(), "audio/ogg", case.lang)
                    ).strip()
                except Exception as exc:
                    results.append(
                        score_case(
                            case,
                            prepared=None,
                            reply=None,
                            elapsed_s=time.monotonic() - t0,
                            error=f"stt:{type(exc).__name__}",
                        )
                    )
                    continue
                if not utterance:
                    results.append(
                        score_case(
                            case,
                            prepared=None,
                            reply=None,
                            elapsed_s=time.monotonic() - t0,
                            error="stt:empty_transcript",
                        )
                    )
                    continue
        tools = CatalogueTools(catalogue)
        llm = Llm(client=client, model=model, tools_for=lambda _n, t=tools: t, lang=case.lang)
        try:
            reply = await llm.reply("eval-asker", utterance, case.lang)
            err = None
        except Exception as exc:  # pragma: no cover - defensive
            reply = None
            err = type(exc).__name__
        elapsed = time.monotonic() - t0
        if tools.prepared is None and err is None:
            if tools.last_prepare_error is not None:
                err = f"prepare_failed:{tools.last_prepare_error}"
            elif reply in fallback_replies:
                err = "llm_fallback"
        results.append(
            score_case(
                case,
                prepared=tools.prepared,
                reply=reply,
                elapsed_s=elapsed,
                error=err,
            )
        )
    return results


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m ordr.matching.eval",
        description="Evaluate Ordr item matching against expected.json.",
    )
    parser.add_argument("dataset", type=Path, help="Path to expected.json")
    parser.add_argument("--model", default=None, help="Override LLM model")
    parser.add_argument("--catalogue", type=Path, default=None, help="Optional catalogue JSON")
    parser.add_argument("--audio-dir", type=Path, default=None, help="Directory with audio files")
    parser.add_argument(
        "--use-stt",
        action="store_true",
        help="Transcribe audio files with STT_PROVIDER (falls back to the other if no key)",
    )
    parser.add_argument(
        "--stt-provider",
        choices=SPEECH_PROVIDERS,
        default=None,
        help="Transcribe audio files with this provider only, never the other (implies --use-stt)",
    )
    parser.add_argument("--limit", type=int, default=None, help="Run only the first N cases")
    parser.add_argument("--json-out", type=Path, default=None, help="Write JSON results to file")
    args = parser.parse_args(argv)

    settings = BotSettings()
    try:
        _, default_model = chosen_llm(settings)  # LLM_PROVIDER and LLM_MODEL, as the bot uses
    except StartupError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    keys = needed_keys(settings)
    empty = [name for name in keys if name.endswith("_API_KEY") and not keys[name].strip()]
    if empty:
        print(f"{empty[0]} is empty in .env", file=sys.stderr)
        return 2

    stt: Any = None
    stt_name = ""
    if args.use_stt or args.stt_provider:
        try:
            stt = make_stt(settings, args.stt_provider, fallback=args.stt_provider is None)
        except StartupError as exc:
            print(str(exc), file=sys.stderr)
            return 2
        if stt is None:
            which = args.stt_provider or "any provider"
            print(f"no speech-to-text key in .env for {which}", file=sys.stderr)
            return 2
        stt_name = f"{stt.name} ({stt.model})"
        print(f"speech-to-text: {stt_name}", file=sys.stderr)

    cases = load_dataset(args.dataset)
    if args.limit is not None:
        cases = cases[: max(0, args.limit)]
    catalogue = load_catalogue(args.catalogue)
    model = args.model or default_model
    audio_dir = args.audio_dir or args.dataset.parent

    async def _run() -> list[CaseResult]:
        client, _ = make_llm_client(settings)
        try:
            return await evaluate_dataset(
                cases,
                client=client,
                model=model,
                catalogue=catalogue,
                stt=stt,
                audio_dir=audio_dir,
            )
        finally:
            if stt is not None:
                await stt.close()
            await client.close()

    results = asyncio.run(_run())
    print(format_report(results))
    if args.json_out is not None:
        payload = {
            "summary": summarize(results),
            "stt": stt_name or None,
            "results": [asdict(r) for r in results],
        }
        args.json_out.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

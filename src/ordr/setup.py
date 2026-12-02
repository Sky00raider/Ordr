"""Create the household, its approver and its first askers: `python -m ordr.setup`.

People are never read from .env. This command writes them into the gate's database once:

    python -m ordr.setup --approver 91XXXXXXXXXX --approver-label "Niranjan" \\
        --asker "Amma,91XXXXXXXXXX,kn,voice" --asker "Lakshmi cook,91XXXXXXXXXX,kn"

`--asker` is `label,number,lang[,voice|text]`, voice by default. The store account is the
approver's (the dummy store's demo account). The delivery address is the store's first saved
address, so start the store first. Everything is one transaction. It refuses to run if a
household already exists: delete the database file to start again.

Nothing printed or logged holds a number or a label.
"""

import argparse
import asyncio
import sys
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime

from ordr.config import Settings
from ordr.contracts import Role
from ordr.gate import db as gdb
from ordr.gate.store_client import StoreClient, StoreUnavailable

DEMO_ACCOUNT = "demo-instamart-account"

PROBLEMS = {
    "bad_number": "a number must be digits only, at most 20, with the country code",
    "bad_label": "a label must be 1 to 40 characters",
    "bad_lang": "a language must be en or kn",
    "bad_role": "unknown role",
    "no_household": "the household was not created",
    "approver_exists": "a household has one approver only",
    "too_many_askers": f"a household has at most {gdb.MAX_ASKERS} askers",
    "number_taken": "each number can be added once, in one household only",
}


class SetupError(Exception):
    """Setup refused. The message holds no number or label."""


@dataclass(frozen=True)
class MemberSpec:
    label: str
    number: str
    lang: str = "en"
    voice: bool = False


@dataclass(frozen=True)
class SetupResult:
    household_id: str
    approver_id: str
    asker_ids: list[str] = field(default_factory=list)


def create_household_with_members(
    db: gdb.Database,
    *,
    address_id: str,
    address_text: str,
    approver: MemberSpec,
    askers: Sequence[MemberSpec] = (),
    store_account: str = DEMO_ACCOUNT,
    now: datetime | None = None,
    backup_approver: MemberSpec | None = None,
    backup_store_account: str | None = None,
) -> SetupResult:
    """Household, approver(s) and askers in one transaction. Raises SetupError."""
    if len(askers) > gdb.MAX_ASKERS:
        raise SetupError(PROBLEMS["too_many_askers"])
    try:
        with db.tx() as conn:
            if conn.execute("SELECT 1 FROM households LIMIT 1").fetchone() is not None:
                raise SetupError(
                    f"a household already exists in {db.path}. To start again, stop the gate "
                    "and delete that file (and its -wal and -shm files, if any)."
                )
            household_id = gdb.create_household(
                conn,
                store_account=store_account,
                address_id=address_id,
                address_text=address_text,
                now=now,
            )

            def add(spec: MemberSpec, role: Role, acct: str | None = None) -> str:
                return gdb.add_member(
                    conn,
                    household_id=household_id,
                    role=role,
                    label=spec.label,
                    number=spec.number,
                    lang=spec.lang,
                    voice=spec.voice,
                    now=now,
                    store_account=acct,
                )

            approver_id = add(approver, Role.KID, store_account)
            if backup_approver is not None:
                add(
                    backup_approver,
                    Role.KID,
                    backup_store_account or f"{store_account}-backup",
                )
            asker_ids = [add(spec, Role.PARENT) for spec in askers]
    except gdb.MemberError as exc:
        raise SetupError(PROBLEMS.get(exc.code, exc.code)) from None
    except ValueError as exc:
        raise SetupError(str(exc)) from None
    return SetupResult(household_id, approver_id, asker_ids)


async def setup_from_store(
    db: gdb.Database,
    store: StoreClient,
    *,
    approver: MemberSpec,
    askers: Sequence[MemberSpec] = (),
    store_account: str = DEMO_ACCOUNT,
    backup_approver: MemberSpec | None = None,
    backup_store_account: str | None = None,
) -> SetupResult:
    """As `create_household_with_members`, with the store's first saved address, as given."""
    try:
        addresses = await store.get_addresses()
    except StoreUnavailable as exc:
        raise SetupError(f"cannot read the store's saved addresses: {exc}") from exc
    if not addresses:
        raise SetupError("the store has no saved address")
    address_id, address_text = addresses[0]
    return create_household_with_members(
        db,
        address_id=address_id,
        address_text=address_text,
        approver=approver,
        askers=askers,
        store_account=store_account,
        backup_approver=backup_approver,
        backup_store_account=backup_store_account,
    )


def parse_asker(text: str) -> MemberSpec:
    """`label,number,lang[,voice|text]`. Voice is on unless `text` is given."""
    parts = [part.strip() for part in text.split(",")]
    if len(parts) not in (3, 4):
        raise argparse.ArgumentTypeError("an asker is label,number,lang[,voice|text]")
    label, number, lang = parts[:3]
    mode = parts[3] if len(parts) == 4 else "voice"
    if mode not in ("voice", "text"):
        raise argparse.ArgumentTypeError("the last part of an asker is voice or text")
    return MemberSpec(label=label, number=number, lang=lang, voice=mode == "voice")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m ordr.setup", description="Create the Ordr household, approver and askers."
    )
    parser.add_argument("--approver", required=True, metavar="NUMBER", help="approver's number")
    parser.add_argument("--approver-label", required=True, metavar="LABEL")
    parser.add_argument("--approver-lang", choices=gdb.MEMBER_LANGS, default="en")
    parser.add_argument("--approver-voice", action="store_true", help="voice notes on")
    parser.add_argument(
        "--backup-approver", default="", metavar="NUMBER", help="backup approver number"
    )
    parser.add_argument("--backup-approver-label", default="", metavar="LABEL")
    parser.add_argument("--backup-approver-lang", choices=gdb.MEMBER_LANGS, default="en")
    parser.add_argument("--backup-store-account", default="")
    parser.add_argument(
        "--asker",
        action="append",
        default=[],
        type=parse_asker,
        metavar="LABEL,NUMBER,LANG[,voice|text]",
        help=f"an asker, up to {gdb.MAX_ASKERS}",
    )
    parser.add_argument("--store-account", default=DEMO_ACCOUNT)
    return parser


async def _run(args: argparse.Namespace, settings: Settings) -> SetupResult:
    db = gdb.Database(settings.db_path)
    backup = (
        MemberSpec(
            args.backup_approver_label or "Backup",
            args.backup_approver,
            args.backup_approver_lang,
            False,
        )
        if args.backup_approver
        else None
    )
    try:
        return await setup_from_store(
            db,
            StoreClient(settings.store_mcp_url),
            approver=MemberSpec(
                args.approver_label, args.approver, args.approver_lang, args.approver_voice
            ),
            askers=args.asker,
            store_account=args.store_account,
            backup_approver=backup,
            backup_store_account=args.backup_store_account or None,
        )
    finally:
        db.close()


def main(argv: Sequence[str] | None = None) -> None:
    args = build_parser().parse_args(argv)
    try:
        result = asyncio.run(_run(args, Settings()))
    except SetupError as exc:
        print(f"Setup refused: {exc}", file=sys.stderr)
        raise SystemExit(1) from None
    print(f"Household created: 1 approver, {len(result.asker_ids)} asker(s).")


if __name__ == "__main__":
    main()

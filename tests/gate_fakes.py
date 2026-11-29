"""Shared test set-up for the gate: a household with its members. Numbers here are not real."""

from ordr.contracts import Role
from ordr.gate import db as gdb


def make_household(
    conn,
    *,
    asker: str,
    approver: str,
    account: str = "acct1",
    address_id: str = "addr_home",
    address_text: str = "home",
    asker_label: str = "Amma",
    asker_lang: str = "en",
    asker_voice: bool = True,
) -> tuple[str, str, str]:
    """Household, approver and one asker, inside the caller's transaction.

    Returns (household_id, asker_id, approver_id).
    """
    hid = gdb.create_household(
        conn, store_account=account, address_id=address_id, address_text=address_text
    )
    approver_id = gdb.add_member(
        conn,
        household_id=hid,
        role=Role.KID,
        label="Approver",
        number=approver,
        lang="en",
        voice=False,
    )
    asker_id = add_asker(conn, hid, asker, label=asker_label, lang=asker_lang, voice=asker_voice)
    return hid, asker_id, approver_id


def add_asker(
    conn, household_id: str, number: str, *, label: str = "Cook", lang: str = "en", voice=False
) -> str:
    return gdb.add_member(
        conn,
        household_id=household_id,
        role=Role.PARENT,
        label=label,
        number=number,
        lang=lang,
        voice=voice,
    )

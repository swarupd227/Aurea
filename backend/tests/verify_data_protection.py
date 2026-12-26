"""Prove the privacy notice and consent by purpose (B-609): a notice version is what compliance recorded from the document,
added and never edited; a consent names its notice and covers only purposes that notice names; a withdrawal is a new
record and stops only what the product can stop (persona profiling); not on file is never read as not given; another
firm's household is refused; and nothing says a lawful basis.

Runs against a throwaway SQLite database.

    python -m tests.verify_data_protection
"""
from __future__ import annotations

import asyncio
import sys
import uuid
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401  - registers every table on Base.metadata
from app.aurea_core import consents, data_protection, firm_time, persona
from app.core import decision_rights
from app.core.db import Base
from app.core.tools import TOOLS, ToolChangeState
from app.llm.executors import ExecutorError, ToolExecutors
from app.models.consent_registry import ConsentRecord
from app.models.data_protection import DataNotice
from app.models.enums import UserRole
from app.models.governance import LedgerEntry
from app.models.graph import Household, Person
from app.models.identity import User
from app.models.tenant import Firm

PASS, FAIL = [], []


def check(label: str, got, want) -> None:
    ok = got == want
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}: got {got}, want {want}")


async def refused(label: str, coro, *contains: str) -> None:
    try:
        await coro
    except (ExecutorError, consents.ConsentError, data_protection.DataProtectionError) as e:
        ok = all(c.lower() in str(e).lower() for c in contains)
        (PASS if ok else FAIL).append(label)
        print(f"  {'PASS' if ok else 'FAIL'}  {label}: refused - {str(e)[:120]}")
    else:
        FAIL.append(label)
        print(f"  FAIL  {label}: was not refused")


async def main() -> int:
    db = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with db.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        Session = async_sessionmaker(db, expire_on_commit=False)
        async with Session() as s:
            firm = Firm(id=uuid.uuid4(), name="IN", slug="in", base_currency="INR", jurisdiction="IN",
                        settings={"foundation": {"persona_profiling": True, "persona_basis": "As the privacy notice states"}})
            other = Firm(id=uuid.uuid4(), name="IN2", slug="in2", base_currency="INR", jurisdiction="IN", settings={})
            us = Firm(id=uuid.uuid4(), name="US", slug="us", base_currency="USD", jurisdiction="US", settings={})
            s.add_all([firm, other, us])
            await s.flush()
            users = {}
            for key, role, f in (("adv", UserRole.ADVISER, firm), ("comp", UserRole.COMPLIANCE, firm), ("admin", UserRole.ADMIN, firm),
                                 ("ops", UserRole.OPERATIONS, firm), ("client", UserRole.CLIENT, firm), ("uscomp", UserRole.COMPLIANCE, us),
                                 ("usadv", UserRole.ADVISER, us)):
                u = User(id=uuid.uuid4(), firm_id=f.id, email=f"{key}@t", full_name=key.capitalize(), role=role, hashed_password="x")
                s.add(u)
                users[key] = u
            home = Household(id=uuid.uuid4(), firm_id=firm.id, name="Iyer family")
            quiet = Household(id=uuid.uuid4(), firm_id=firm.id, name="Rao family")
            theirs = Household(id=uuid.uuid4(), firm_id=other.id, name="Other family")
            ushome = Household(id=uuid.uuid4(), firm_id=us.id, name="Reyes household")
            s.add_all([home, quiet, theirs, ushome])
            await s.flush()
            anita = Person(id=uuid.uuid4(), firm_id=firm.id, household_id=home.id, full_name="Anita Iyer")
            s.add(anita)
            await s.flush()
            ex = {k: ToolExecutors(s, u.id, u.role, u.firm_id) for k, u in users.items()}
            today = firm_time.today(firm)

            print("\n=== Who records a notice ===")
            check("the rights are compliance's alone", decision_rights.DATA_NOTICE_RECORDERS, frozenset({UserRole.COMPLIANCE}))
            check("the tool is compliance's and pauses", (TOOLS["record_data_notice"].roles_required, TOOLS["record_data_notice"].change_state),
                  ({UserRole.COMPLIANCE}, ToolChangeState.PAUSE_FOR_CONFIRMATION))
            notice = {"version": "v1 2026", "effective_on": (today - timedelta(days=30)).isoformat(),
                      "purposes": "Managing your investments; Meeting our regulatory duties; Understanding you from public sources = persona",
                      "data_categories": "Identity and contact details; Financial details", "document": "Privacy notice v1, compliance drive"}
            for who in ("adv", "admin", "ops"):
                await refused(f"{who} does not record a notice", ex[who].preview_change("record_data_notice", notice), "compliance")
            await refused("a firm outside India records none", ex["uscomp"].preview_change("record_data_notice", notice), "India only")
            await refused("a notice needs its purposes", ex["comp"].preview_change("record_data_notice", {**notice, "purposes": ""}), "purposes")
            await refused("and its kinds of data", ex["comp"].preview_change("record_data_notice", {**notice, "data_categories": " "}), "kinds")
            await refused("and where it is filed", ex["comp"].preview_change("record_data_notice", {**notice, "document": ""}), "filed")
            await refused("a processing key is one the product stops", ex["comp"].preview_change("record_data_notice",
                          {**notice, "purposes": "Marketing = everything"}), "persona")
            card = {r["label"]: r["value"] for r in (await ex["comp"].preview_change("record_data_notice", notice))["rows"]}
            check("the card shows the notice's own words", card["Kinds of data"], "Identity and contact details; Financial details")
            check("and says the lawful basis is not assessed", card["Lawful basis"], "Not assessed: waits for counsel")
            check("showing it writes nothing", (await s.execute(select(DataNotice))).scalars().all(), [])
            out = await ex["comp"].record_data_notice(notice)
            check("recorded and in effect", (out["standing"]["version"], [p["processing"] for p in out["standing"]["purposes"]]),
                  ("v1 2026", [None, None, "persona"]))
            check("the lawful basis reads not assessed", out["lawful_basis"]["state"], "not_assessed")
            check("the answer never claims the Act is met", "meets the act" in out["message"].lower().replace("nothing here says a notice or consent meets the act", ""), False)
            await refused("a version is not edited", ex["comp"].preview_change("record_data_notice", notice), "already on file")
            entry = (await s.execute(select(LedgerEntry).where(LedgerEntry.event_type == "data_notice_recorded"))).scalars().one()
            check("the ledger holds counts, not the words", sorted(entry.content), ["data_categories", "effective_on", "notice_id", "purposes", "version"])

            print("\n=== A consent names its notice and its purposes ===")
            reg = await ex["adv"].read_consents({"household_id": str(home.id)})
            row = reg["data_protection"]["households"][0]
            check("nothing recorded is not on file, never not given", (row["notice_given"], row["purposes"], row["stopped"]), (None, [], []))
            base = {"household_id": str(home.id), "given_by": "Anita Iyer", "method": "signed_form", "evidence": "Signed form, 2 Dec"}
            await refused("a notice given names its version", ex["adv"].preview_change("record_consent", {**base, "kind": "data_notice"}), "version")
            await refused("an unknown version is refused", ex["adv"].preview_change("record_consent",
                          {**base, "kind": "data_notice", "notice_version": "v9"}), "no privacy notice version")
            await refused("a purpose the notice does not name is refused", ex["adv"].preview_change("record_consent",
                          {**base, "kind": "personal_data", "notice_version": "v1 2026", "purposes": "Marketing"}), "not a purpose")
            await refused("a consent is not dated before its notice", ex["adv"].preview_change("record_consent",
                          {**base, "kind": "personal_data", "notice_version": "v1 2026", "given_on": (today - timedelta(days=60)).isoformat()}), "took effect")
            await refused("a notice is given, not withdrawn", ex["adv"].preview_change("record_consent",
                          {**base, "kind": "data_notice", "notice_version": "v1 2026", "status": "withdrawn"}), "recorded as given")
            await refused("the US firm has no such kind", ex["usadv"].preview_change("record_consent",
                          {**base, "household_id": str(ushome.id), "kind": "personal_data", "notice_version": "v1 2026"}), "India only")
            await refused("nor purposes on another kind", ex["usadv"].preview_change("record_consent",
                          {**base, "household_id": str(ushome.id), "kind": "e_delivery", "purposes": "Anything"}), "India only")
            await refused("another firm's household is refused", ex["adv"].preview_change("record_consent",
                          {**base, "household_id": str(theirs.id), "kind": "data_notice", "notice_version": "v1 2026"}), "not found")
            check("a client holds neither tool", [UserRole.CLIENT in TOOLS[t].roles_required for t in ("record_consent", "record_data_notice", "read_consents")],
                  [False, False, False])
            await ex["adv"].record_consent({**base, "kind": "data_notice", "notice_version": "v1 2026"})
            card = {r["label"]: r["value"] for r in (await ex["adv"].preview_change("record_consent",
                    {**base, "kind": "personal_data", "notice_version": "v1 2026"}))["rows"]}
            check("left out, the consent covers every purpose of the notice", card["Purposes"].count(","), 2)
            out = await ex["adv"].record_consent({**base, "kind": "personal_data", "notice_version": "v1 2026"})
            row = out["data_protection"]["households"][0]
            check("the notice given and three purposes stand", (row["notice_given"]["version"], row["notice_current"], row["granted"], row["withdrawn"]),
                  ("v1 2026", True, 3, 0))
            check("each record carries its version", [r["notice_version"] for r in out["records"]], ["v1 2026", "v1 2026"])
            await ex["adv"].record_consent({**base, "kind": "e_delivery", "notice_version": "v1 2026", "purposes": "Managing your investments"})
            tagged = (await s.execute(select(ConsentRecord).where(ConsentRecord.kind == "e_delivery"))).scalars().one()
            check("any kind may carry a purpose", tagged.purposes, ["Managing your investments"])

            print("\n=== A withdrawal is a new record, and stops what the product can stop ===")
            before = await persona.build(s, firm, person_id=str(anita.id), use_model=False)
            check("profiling runs while the purpose stands", before["allowed"], True)
            gone = {**base, "kind": "personal_data", "notice_version": "v1 2026", "status": "withdrawn", "method": "email",
                    "evidence": "Email from Anita, 20 Dec", "purposes": "Managing your investments"}
            card = {r["label"]: r["value"] for r in (await ex["adv"].preview_change("record_consent", gone))["rows"]}
            check("a purpose tied to nothing says it stops no read", card["Stops"], "No read here: none is tied to these purposes")
            out = await ex["adv"].record_consent(gone)
            row = out["data_protection"]["households"][0]
            check("one purpose withdrawn, two stand, nothing stopped", (row["granted"], row["withdrawn"], row["stopped"]), (2, 1, []))
            check("profiling still runs", (await persona.build(s, firm, person_id=str(anita.id), use_model=False))["allowed"], True)
            gone["purposes"] = "Understanding you from public sources"
            card = {r["label"]: r["value"] for r in (await ex["adv"].preview_change("record_consent", gone))["rows"]}
            check("the card says what it stops", card["Stops"], "Persona profiling from public sources")
            count = len((await s.execute(select(ConsentRecord))).scalars().all())
            out = await ex["adv"].record_consent(gone)
            check("the withdrawal is one more row", len((await s.execute(select(ConsentRecord))).scalars().all()), count + 1)
            check("and stops profiling for that household", out["data_protection"]["households"][0]["stopped"], ["persona"])
            after = await persona.build(s, firm, person_id=str(anita.id), use_model=False)
            check("the persona is refused, naming the purpose", (after["allowed"], "withdrawn" in after["refusal"], after["stopped"]["why"]),
                  (False, True, "consent_withdrawn"))
            await refused("the tool refuses too", ex["adv"].execute("read_persona", {"person_id": str(anita.id)}), "withdrawn")
            await ex["adv"].record_consent({**base, "kind": "personal_data", "notice_version": "v1 2026", "purposes": "Understanding you from public sources",
                                            "evidence": "Signed form, 24 Dec"})
            check("a new consent lets it run again", (await persona.build(s, firm, person_id=str(anita.id), use_model=False))["allowed"], True)

            print("\n=== The firm's view counts what is on file ===")
            reg = await ex["comp"].read_consents({})
            c = reg["data_protection"]["counts"]
            check("two households, one with anything on file", (c["households"], c["notice_on_file"], c["consent_on_file"]), (2, 1, 1))
            check("the other firm's household is not in it", "Other family" in [h["household"] for h in reg["data_protection"]["households"]], False)
            check("what a withdrawal stops is listed, and the rest is not stopped",
                  ([x["processing"] for x in reg["data_protection"]["stops"]], reg["data_protection"]["not_stopped"]), (["persona"], "Every other read"))
            check("a firm outside India carries no block", (await ex["uscomp"].read_consents({}))["data_protection"], None)
            check("its kinds leave India's out", [k for k in consents.kinds_for(us) if k in ("data_notice", "personal_data", "risk_profile")], [])
            later = {**notice, "version": "v2 2027", "effective_on": (today + timedelta(days=40)).isoformat()}
            out = await ex["comp"].record_data_notice(later)
            check("a later version waits for its day", (out["standing"]["version"], [n["in_effect"] for n in out["notices"]]), ("v1 2026", [False, True]))
    finally:
        await db.dispose()
    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))

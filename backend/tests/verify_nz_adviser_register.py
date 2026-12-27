"""New Zealand: the adviser register says who is a financial adviser and who is a nominated representative, as a person
recorded it (B-730).

Each is recorded by compliance or a branch leader from the document, added and never edited. A nominated
representative has a nomination on record (its day, expiry, interposed persons) and a scope, and approves a trade only
inside it (FMC Act ss 431G, 431R, 431T; reg 229M). A client is shown the title recorded, so a nominated representative
is not shown as a financial adviser. Nothing is worked out from what anyone did, and a person with nothing recorded is
shown as such and not blocked.

Runs against a throwaway SQLite database; the model and the research store are stubbed.

    python -m tests.verify_nz_adviser_register
"""
from __future__ import annotations

from datetime import date, timedelta
from types import SimpleNamespace as N

from sqlalchemy import func, select

from app.aurea_core import adviser_register as reg, advisers, client_view, law_figures, nz_licence, pre_advice
from app.models.adviser_register import AdviserRegistration
from app.models.identity import AuditEvent
from tests.nz_w1_fixture import approve, book, check, ex, finish, orders_of, propose, refused, run, world


def pure() -> None:
    print("\n=== The register's law ===")
    for key, sec in (("nz_fmc_who_may_advise", "431F"), ("nz_holding_out", "431G"), ("nz_nominated_representative", "431T"),
                     ("nz_nominated_representative_scope", "431R")):
        f = law_figures.get(key, law_figures.VERSIONS[key][0].as_of)
        check(f"{key} cites s {sec}, read on the page", (sec in f.source, "read on the page" in f.source), (True, True))
    check("the nomination record is cited from reg 229M", "229M" in law_figures.get(
        "nz_nominated_representative", law_figures.VERSIONS["nz_nominated_representative"][0].as_of).source, True)
    today = date(2026, 12, 27)
    row = lambda **k: N(kind="nominated_representative", effective_on=date(2026, 1, 1), expires_on=None, expired_on=None, **k)      # noqa: E731
    check("a nomination in effect is current", reg.state_of(row(), today), "current")
    check("one past its expiry date is expired", reg.state_of(N(**{**vars(row()), "expires_on": date(2026, 12, 26)}), today), "expired")
    check("one that expires today is still current", reg.state_of(N(**{**vars(row()), "expires_on": today}), today), "current")
    check("one recorded as expired is expired", reg.state_of(N(**{**vars(row()), "expired_on": date(2026, 12, 1)}), today), "expired")
    check("one that starts tomorrow is not yet in effect", reg.state_of(N(**{**vars(row()), "effective_on": today + timedelta(days=1)}), today), "not_yet")
    check("a financial adviser has no nomination to expire", reg.state_of(N(kind="financial_adviser", effective_on=None, expires_on=None, expired_on=None), today), "current")


async def register() -> None:
    w = await world()
    s, firm = w.s, w.firm
    comp, branch = ex(w, w.compliance), ex(w, w.branch)
    doc = "Engagement letter, people file"

    print("\n=== Nothing recorded reads as nothing recorded ===")
    view = await ex(w, w.adviser).execute("read_adviser_register", {})
    check("the advisers and the paraplanner are listed with nothing recorded",
          (sorted(p["name"] for p in view["people"]), {p["state"] for p in view["people"]}, view["counts"]["not_on_register"]),
          (["Adviser", "Para", "Second"], {"not_on_register"}, 3))
    check("and it says that is not the same as unregistered", "not that the person is unregistered" in view["message"], True)

    print("\n=== Recorded by compliance or a branch leader, from the document ===")
    fa = {"user_id": str(w.adviser.id), "kind": "financial_adviser", "title": "Financial Adviser", "fsp_number": "FSP700123", "document": doc}
    nr = {"user_id": str(w.second.id), "kind": "nominated_representative", "title": "Client Associate", "effective_on": (w.today - timedelta(days=60)).isoformat(),
          "scope_classes": ["fixed_income"], "scope": "Advice on the firm's bond funds to existing clients only", "document": "Nomination record, people file"}
    await refused("an adviser does not record the register", ex(w, w.adviser).preview_change("record_adviser_registration", fa), "Compliance or a branch leader")
    await refused("nor the administrator", ex(w, w.admin).preview_change("record_adviser_registration", fa), "Compliance or a branch leader")
    for label, terms, said in (
        ("a kind that is neither", {**fa, "kind": "adviser"}, "financial_adviser or nominated_representative"),
        ("no title", {**fa, "title": ""}, "title clients are shown"),
        ("no document", {**fa, "document": ""}, "document"),
        ("a scope on a financial adviser", {**fa, "scope_classes": ["equity"]}, "nominated representative only"),
        ("a nominated representative titled financial adviser", {**nr, "title": "Financial Adviser"}, "not shown to clients as a financial adviser"),
        ("a nominated representative with an FSP number", {**nr, "fsp_number": "FSP1"}, "not registered in their own name"),
        ("a nomination with no effective day", {**nr, "effective_on": None}, "takes effect"),
        ("a nomination with no scope classes", {**nr, "scope_classes": []}, "asset classes"),
        ("a nomination with no scope in words", {**nr, "scope": ""}, "provider's own words"),
        ("a scope class that does not exist", {**nr, "scope_classes": ["crypto"]}, "not an asset class"),
        ("an expiry before it takes effect", {**nr, "expires_on": (w.today - timedelta(days=90)).isoformat()}, "before the nomination takes effect"),
        ("an expired day in the future", {**nr, "expired_on": (w.today + timedelta(days=5)).isoformat()}, "cannot be in the future"),
        ("someone who is not this firm's", {**fa, "user_id": "00000000-0000-0000-0000-000000000001"}, "not found"),
    ):
        await refused(f"{label} is refused", comp.preview_change("record_adviser_registration", terms), said)
    card = await comp.preview_change("record_adviser_registration", nr)
    labels = {r["label"]: r["value"] for r in card["rows"]}
    check("the card shows the person, the kind, the title and the scope",
          (labels.get("Person"), labels.get("On the register"), labels.get("Recorded as"), labels.get("Title clients are shown"), labels.get("May advise on")),
          ("Second", "Nothing recorded", "Nominated representative", "Client Associate", "fixed income"))
    check("and wrote nothing", (await s.execute(select(func.count()).select_from(AdviserRegistration))).scalar_one(), 0)
    await comp.execute("record_adviser_registration", fa)
    out = await branch.execute("record_adviser_registration", nr)
    by_name = {p["name"]: p for p in out["people"]}
    check("both are on the register as recorded",
          ((by_name["Adviser"]["kind"], by_name["Adviser"]["fsp_number"]), (by_name["Second"]["kind"], by_name["Second"]["scope_classes"], by_name["Second"]["state"])),
          (("financial_adviser", "FSP700123"), ("nominated_representative", ["fixed_income"], "current")))
    check("the paraplanner still has nothing recorded", (by_name["Para"]["on_register"], out["counts"]), (False, {
        "financial_advisers": 1, "nominated_representatives": 1, "not_on_register": 1, "expired": 0}))
    await refused("a change needs a reason", comp.preview_change("record_adviser_registration", {**nr, "scope_classes": ["fixed_income", "equity"]}), "say why")
    await refused("the same again changes nothing", comp.preview_change("record_adviser_registration", {**nr, "reason": "again"}), "Nothing changes")
    check("each record is on the audit log", (await s.execute(select(func.count()).select_from(AuditEvent).where(
        AuditEvent.event_type == "adviser_register.recorded"))).scalar_one(), 2)

    print("\n=== A client is shown the recorded title ===")
    b = await book(w, "Tui", track="nz_fap")
    await advisers.assign(s, firm.id, actor=w.branch, household_ids=[b.household.id], adviser=str(w.second.id), reason="Relationship recorded")
    brain = {"household": {"id": str(b.household.id)}}
    shown = await client_view.adviser_for(s, firm, brain)
    check("a nominated representative is shown as recorded, not by their own profile title", (shown["name"], shown["title"], w.second.title), ("Second", "Client Associate", "Wealth Adviser"))
    c = await book(w, "Kea", track="nz_fap")
    await advisers.assign(s, firm.id, actor=w.branch, household_ids=[c.household.id], adviser=str(w.adviser.id), reason="Relationship recorded")
    check("a financial adviser is shown as one", (await client_view.adviser_for(s, firm, {"household": {"id": str(c.household.id)}}))["title"], "Financial Adviser")

    print("\n=== A nominated representative approves only inside the recorded scope ===")
    rec, _ = await propose(w, b.mandate)                       # 100% shares to a 50/50 model: it buys bonds
    check("the set buys bonds", sorted({o["asset_class"] for o in rec.payload["order_set"] if o["side"] == "buy"}), ["fixed_income"])
    done = await approve(w, rec, who=w.second)
    check("inside the scope, the approval stands (and waits for the client, as the advice track does)",
          (done.status, done.payload["client_consent"]["status"], await orders_of(w, done)), ("approved", "awaiting", 0))
    d = await book(w, "Ruru", track="nz_fap", equity=0, bonds=100000)       # 100% bonds: it buys shares
    rec2, _ = await propose(w, d.mandate)
    check("this set buys shares", sorted({o["asset_class"] for o in rec2.payload["order_set"] if o["side"] == "buy"}), ["equity"])
    await refused("outside the scope, the nominated representative is refused, and the scope is named", approve(w, rec2, who=w.second),
                  "outside the scope recorded for your nomination (fixed income)", kinds=(pre_advice.PreAdviceError,))
    await s.refresh(rec2)
    check("the proposal is left for someone who may", rec2.status, "proposed")
    done2 = await approve(w, rec2, who=w.adviser)
    check("a financial adviser is not held by a scope", done2.status, "approved")
    e = await book(w, "Weka", track="nz_fap", equity=0, bonds=100000)
    rec3, _ = await propose(w, e.mandate)
    done3 = await approve(w, rec3, who=w.portfolio)
    check("a person with nothing recorded is not blocked by the register", done3.status, "approved")

    print("\n=== An expired nomination ===")
    await comp.execute("record_adviser_registration", {**nr, "expired_on": (w.today - timedelta(days=1)).isoformat(), "scope_classes": [], "scope": "",
                                                       "reason": "Nomination ended when the engagement changed"})
    rows = (await s.execute(select(AdviserRegistration).where(AdviserRegistration.user_id == w.second.id).order_by(AdviserRegistration.version))).scalars().all()
    check("the earlier record is kept as it was", [(r.version, r.expired_on, list(r.scope_classes)) for r in rows],
          [(1, None, ["fixed_income"]), (2, w.today - timedelta(days=1), [])])
    f = await book(w, "Kiwi", track="nz_fap")
    rec4, _ = await propose(w, f.mandate)
    await refused("an expired nominated representative approves no trade", approve(w, rec4, who=w.second), "recorded as expired", kinds=(pre_advice.PreAdviceError,))
    view = await comp.execute("read_adviser_register", {})
    check("the register shows the nomination as expired", ([p["state"] for p in view["people"] if p["name"] == "Second"], view["counts"]["expired"]), (["expired"], 1))

    print("\n=== A licence class that does not sit with the register is flagged, not refused ===")
    await ex(w, w.admin).execute("record_nz_licences", {"licences": ["nz_fap", "nz_dims"], "fap_class": 2, "document": "FMA licence letter, compliance drive",
                                                        "reason": "Recording the class from the licence"})
    await comp.execute("record_adviser_registration", {**nr, "user_id": str(w.para.id), "title": "Paraplanner"})
    pack = await nz_licence.pack(s, firm)
    check("class 2 with a current nominated representative on the register is flagged for a person",
          [(x["key"], x["class"], x["nominated_representatives"]) for x in pack["flags"]], [("class_and_register", 2, 1)])
    await s.close()
    await w.db.dispose()


async def elsewhere() -> None:
    print("\n=== Not for another market ===")
    for j in ("US", "IN", "UK"):
        o = await world(licences=None, jurisdiction=j)
        b = await book(o, "Other")
        await refused(f"{j}: nothing is recorded on the register", ex(o, o.compliance).preview_change("record_adviser_registration", {
            "user_id": str(o.adviser.id), "kind": "financial_adviser", "title": "Financial Adviser", "document": "Engagement letter"}), "New Zealand")
        read = await ex(o, o.compliance).execute("read_adviser_register", {})
        check(f"{j}: the read says it does not apply", (read["applies"], read["people"]), (False, []))
        await advisers.assign(o.s, o.firm.id, actor=o.branch, household_ids=[b.household.id], adviser=str(o.adviser.id), reason="Relationship recorded")
        shown = await client_view.adviser_for(o.s, o.firm, {"household": {"id": str(b.household.id)}})
        check(f"{j}: a client is shown the adviser's own title, as before", shown, {"name": "Adviser", "title": "Wealth Adviser", "email": o.adviser.email})
        rec, _ = await propose(o, b.mandate)
        check(f"{j}: the register holds no approval", await reg.refusal(o.s, o.firm, rec, user_id=o.adviser.id), None)
        await o.s.close()
        await o.db.dispose()


async def main() -> int:
    pure()
    await register()
    await elsewhere()
    return finish()


if __name__ == "__main__":
    run(main)

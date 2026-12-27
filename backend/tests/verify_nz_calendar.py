"""New Zealand: the compliance calendar, with the levies as law figures (B-736).

The FSPR annual confirmation in the month the administrator recorded (FSP Act s 28), the FAP regulatory return (an FMA
excerpt, marked so), the yearly learning plans and entity review (Code standard 9, their day assumed and named), the DIMS
client reports and the limit break report, and what is owed with no date and why. It names a day it assumes, asks nothing
from before the firm came on, compliance records a filing with its reference, and it never says the firm is compliant.

Runs against a throwaway SQLite database.

    python -m tests.verify_nz_calendar
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

from sqlalchemy import func, select

from app.aurea_core import compliance_calendar, law_figures, nz_calendar as cal
from app.models.compliance_calendar import ComplianceFiling
from tests.nz_w1_fixture import check, ex, finish, refused, run, world

DAY = date(2026, 12, 27)


def pure() -> None:
    print("\n=== Fees and levies are law figures with their sources ===")
    for key, value in (("nz_fspr_confirmation_fee", 75), ("nz_levy_fap_base", 340), ("nz_levy_fap_per_nominated_rep", 300),
                       ("nz_levy_financial_adviser", 400), ("nz_levy_client_money", 3600)):
        f = law_figures.get(key, DAY)
        check(f"{key} is {value} with a source", (f.value, bool(f.source)), (value, True))
    check("the DIMS levy is its bands, and no single value", (len(law_figures.amounts("nz_levy_dims_bands", DAY)), law_figures.amounts("nz_levy_dims_bands", DAY)[0]),
          (8, 2200))
    try:
        law_figures.value("nz_levy_dims_bands", DAY)
        check("a banded levy has no one value", "read", "refused")
    except Exception:  # noqa: BLE001
        check("a banded levy has no one value", "refused", "refused")
    f = law_figures.get("nz_fap_regulatory_return", DAY)
    check("the regulatory return is marked an excerpt, page not opened", "page not opened" in f.source, True)
    check("the annual confirmation was read on the page", "read on the page" in law_figures.get("nz_fspr_annual_confirmation", DAY).source, True)
    lo, hi = date(2025, 1, 1), date(2027, 6, 1)
    check("the return is due 30 September for the year to 30 June", ("Year to 30 Jun 2026", date(2026, 9, 30)) in cal._return(lo, hi, None), True)


async def main() -> int:
    pure()
    w = await world()
    s, today = w.s, w.today
    w.firm.created_at = datetime.combine(today - timedelta(days=500), datetime.min.time(), tzinfo=timezone.utc)
    await s.flush()
    comp, admin, adviser = ex(w, w.compliance), ex(w, w.admin), ex(w, w.adviser)

    print("\n=== With no filing month on file the confirmation has no date ===")
    r = await comp.execute("read_compliance_calendar", {})
    check("New Zealand's calendar", (r["applies"], r["market"]), (True, "NZ"))
    keys = {i["obligation"] for i in r["items"]}
    check("no confirmation line is dated", "nz_fspr_confirmation" in keys, False)
    check("it is listed as owed with no date, and why", [u["why"] for u in r["undated"] if u["obligation"] == "nz_fspr_confirmation"],
          ["The filing month is not on file"])
    check("a DIMS firm's custodian lines are undated, with why", sorted(u["obligation"] for u in r["undated"] if "custodian" in u["obligation"]),
          ["nz_custodian_assurance", "nz_custodian_client_reports"])
    check("the licensed lines are there", {"nz_fap_regulatory_return", "nz_learning_plans", "nz_entity_review", "nz_dims_client_reports"} <= keys, True)
    ret = [i for i in r["items"] if i["obligation"] == "nz_fap_regulatory_return"]
    check("the return's line says it is an excerpt", all(i["excerpt"] and not i["read_on_page"] for i in ret), True)
    plans = [i for i in r["items"] if i["obligation"] == "nz_learning_plans"]
    check("the learning plans' day is named as assumed", all(i["assumed"] and "assumed" in i["due_basis"] for i in plans), True)
    start = today - timedelta(days=500)
    check("nothing is asked from before the firm came on", all(date.fromisoformat(i["due_on"]) >= start for i in r["items"]), True)
    check("one upcoming period an obligation, the past ones each", sum(1 for i in ret if i["state"] in ("upcoming", "due_soon")) <= 1, True)
    check("it does not say the firm is compliant", ("does not say the firm is compliant" in r["message"], "does not make the firm compliant" in r["not_compliance"]),
          (True, True))
    check("the levies carry sources and no total", (all(l["source"] for l in r["levies"]["lines"]), r["levies"]["total"], r["levies"]["dims_bands"]["band"]),
          (True, "not_worked", "not_assessed"))
    check("the per-person levies sit beside the register's counts", {l["key"]: l["on_register"] for l in r["levies"]["lines"]
                                                                   if l["key"] in ("nz_levy_fap_per_nominated_rep", "nz_levy_financial_adviser")},
          {"nz_levy_fap_per_nominated_rep": 0, "nz_levy_financial_adviser": 0})
    check("an adviser may not read it", "read_compliance_calendar" in __import__("app.core.tools", fromlist=["x"]).tools_for_role(w.adviser.role), False)

    print("\n=== The filing month, recorded by the administrator ===")
    month = (today.month % 12) + 1
    if month in (12, 1):
        month = 2
    await admin.execute("record_nz_registration", {"confirmation_month": month, "registered_on": (today - timedelta(days=800)).isoformat(),
                                                   "registration_document": "FSPR entry FSP1234, printed and filed", "reason": "From the register entry"})
    r = await comp.execute("read_compliance_calendar", {})
    conf = [i for i in r["items"] if i["obligation"] == "nz_fspr_confirmation"]
    check("the confirmation now has dated lines", len(conf) >= 1, True)
    check("each falls on the last day of the filing month, named as assumed",
          all(date.fromisoformat(i["due_on"]).month == month and (date.fromisoformat(i["due_on"]) + timedelta(days=1)).month != month
              and i["assumed"] for i in conf), True)
    check("the confirmation's law was read on the page", all(i["read_on_page"] for i in conf), True)

    print("\n=== Compliance records a filing, once, with its reference ===")
    past = next(i for i in r["items"] if i["obligation"] == "nz_fap_regulatory_return" and i["state"] == "overdue")
    terms = {"obligation": past["obligation"], "period": past["period"], "reference": "FMA portal acknowledgement RR-2291"}
    await refused("the administrator does not record a filing", admin.preview_change("record_compliance_filing", terms), "compliance")
    await refused("a filing needs its reference", comp.preview_change("record_compliance_filing", {**terms, "reference": "x"}), "where it was filed")
    await refused("India's obligation is not on this calendar", comp.preview_change("record_compliance_filing", {**terms, "obligation": "ia_complaints_monthly"}),
                  "obligation is one of")
    await refused("the limit break report is the monitor's", comp.preview_change("record_compliance_filing", {**terms, "obligation": cal.LIMIT_REPORT}),
                  "record_limit_report")
    card = await comp.preview_change("record_compliance_filing", terms)
    labels = {x["label"]: x["value"] for x in card["rows"]}
    check("the card names what the due day rests on, and that nothing is filed", ("FMA excerpt" in labels["Due day rests on"], "nothing is filed" in labels["Writes"]),
          (True, True))
    check("the card wrote nothing", (await s.execute(select(func.count()).select_from(ComplianceFiling))).scalar(), 0)
    out = await comp.execute("record_compliance_filing", terms)
    line = next(i for i in out["items"] if i["obligation"] == past["obligation"] and i["period"] == past["period"])
    check("filed, with its reference and who recorded it", (line["state"], line["reference"], bool(line["recorded_by"])), ("filed", terms["reference"], True))
    await refused("not twice", comp.preview_change("record_compliance_filing", terms), "was recorded on")

    print("\n=== A firm with no licence on file, and a firm elsewhere ===")
    bare = await world(licences=None)
    r = await ex(bare, bare.compliance).execute("read_compliance_calendar", {})
    check("no licence on file: only the registration's line, and it says so", (r["items"], r["licences_on_file"], [u["obligation"] for u in r["undated"]],
                                                                             "No New Zealand licence is on file" in r["message"]),
          ([], False, ["nz_fspr_confirmation"], True))
    us = await world(jurisdiction="US", licences=None)
    r = await ex(us, us.compliance).execute("read_compliance_calendar", {})
    check("a US firm is told what it was told before", (r["applies"], "no Indian licence" in r["message"]), (False, True))
    check("India's calendar is untouched by a New Zealand firm", (await compliance_calendar.overview(s, w.firm))["applies"], False)
    for x in (w, bare, us):
        await x.s.close()
        await x.db.dispose()
    return finish()


if __name__ == "__main__":
    run(main)

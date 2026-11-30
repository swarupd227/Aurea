"""The yearly recalculation of every family's fee (B-511, L200-5 India section 4).

A fee audit works the whole year again: every family, each bill against its agreement, the mode, SEBI's cap and the
evidence of the assets. This does that and says what differs. It reports and never repairs: it writes its own record and
a ledger entry, and no invoice, credit note, fee term or cash.

  recalculate  Each standing bill of the financial year is worked again from the fee terms it was raised on, over the days
               they ran and no earlier bill already charged, on the assets its snapshot evidences (`fee_file.py`). Assets that
               are not evidenced are "not assessed", never rebuilt. A difference is a line, in money and in basis points a
               year on the assets billed. While the firm has recorded no definition of assets under advice, a bill that counted
               cash is read as billed and what the cash adds is its own line, not called an overcharge.
  the family   SEBI's family of client as recorded (`sebi_family`, else the household, and it says so): what it was billed with
               any second-opinion fee against its cap, on the average of the evidenced securities (an assumption, unreviewed);
               a mode other than the one elected; an advance period too long; no signed agreement; a second-opinion fee with no
               distribution arrangement on file; and two people with a recorded relationship billed as separate families.
  disposition  A person decides each line, with a reason and the document. The person who issued a bill does not explain its
               own variance away. The decision stands on a later run while the finding is the same.
  reimburse    A person records money going back, from its evidence, never more than is outstanding for the line or the family.
               Interest is worked only on the convention the firm recorded.

A GST on a fee is in no figure here, and whether it counts toward the cap is not reviewed. Nothing here says a fee or the
firm complies. The writes are shared by the conversation's tools; the page and the cards read.
"""
from __future__ import annotations

import re
import uuid
from collections import defaultdict
from datetime import date, datetime, timezone
from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import adviser_fees, billing, fee_cap, fee_file, fee_terms, firm_time, law_figures, licences, markets, pre_advice
from app.aurea_core import fees as fees_core
from app.aurea_core import sebi_family
from app.core.db import utcnow
from app.models.billing import FeeArrangement, Invoice
from app.models.enums import UserRole
from app.models.fee_review import (FeeReimbursement, FeeReview, FeeReviewDisposition, FeeReviewLine,
                                   SecondOpinionArrangement)
from app.models.graph import Account, Household, Mandate, Person, RelationshipEdge
from app.models.india_gates import AdviserFeeRecord
from app.models.onboarding import FeeSchedule
from app.models.portfolio import Transaction
from app.models.tenant import Firm
from app.provenance import ledger

RUNNERS = frozenset({UserRole.OPERATIONS, UserRole.BRANCH_LEADER, UserRole.COMPLIANCE})
DECIDERS = RUNNERS
REPAYERS = frozenset({UserRole.OPERATIONS, UserRole.BRANCH_LEADER})
LINE_KINDS: dict[str, tuple[str, tuple[str, ...]]] = {
    "overcharge": ("Charged more", ("reimburse", "explained")),
    "undercharge": ("Charged less", ("not_recovered", "explained")),
    "aua_definition": ("Cash counted, definition not recorded", ("reimburse", "explained")),
    "cap_excess": ("Over the cap", ("reimburse", "explained")),
    "cap_not_assessed": ("Cap not assessed", ("explained",)),
    "aua_not_assessed": ("Assets not evidenced", ("explained",)),
    "not_assessed": ("Bill not assessed", ("explained",)),
    "agreement": ("Agreement", ("explained", "corrected")),
    "no_signed_agreement": ("No signed agreement", ("explained", "corrected")),
    "advance_period": ("Advance period", ("explained", "corrected")),
    "mode_differs": ("Mode differs", ("explained", "corrected")),
    "second_opinion": ("Second-opinion fee", ("explained", "corrected")),
    "family_mapping": ("Family mapping", ("explained", "corrected")),
}
AMOUNT_KINDS = ("overcharge", "undercharge", "aua_definition", "cap_excess")
REFUNDABLE = ("overcharge", "aua_definition", "cap_excess")
NOT_ASSESSED_KINDS = ("aua_not_assessed", "not_assessed", "cap_not_assessed")
DECISIONS = {"reimburse": "Reimburse", "explained": "Explained", "not_recovered": "Not recovered from the client",
             "corrected": "Corrected on file"}
ASSUMPTIONS = [
    "Assets under advice for the cap: securities only, the average of each mandate's evidenced bill snapshots in the year. Unreviewed.",
    "A year's cap is not reduced for a family billed for part of the year. Unreviewed.",
    "GST is in no figure here; whether it counts toward the cap is not reviewed.",
]
TOLERANCE = 0.02           # a householded fee is shared across members, each rounded to the cent
CENT = Decimal("0.01")
MIN_TEXT = 5
RELATION_KINDS = ("spouse", "parent", "child")


class FeeReviewError(ValueError):
    """This cannot be done, with the reason."""


def _d(x) -> Decimal:
    return Decimal(str(x if x is not None else 0))


def _uuid(value, what: str) -> uuid.UUID:
    try:
        return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))
    except ValueError:
        raise FeeReviewError(f"Give the {what} from read_fee_review.")


def _text(value, what: str) -> str:
    said = (value or "").strip()
    if len(said) < MIN_TEXT:
        raise FeeReviewError(what)
    return said[:300]


def _same(a: str | None, b: str | None) -> bool:
    return (a or "").strip().lower() == (b or "").strip().lower()


async def _firm(session: AsyncSession, firm_id: uuid.UUID) -> Firm:
    firm = await session.get(Firm, firm_id)
    if not fee_file.applies(firm):
        raise FeeReviewError("The yearly fee recalculation is built for a licensed Indian firm: its mode and cap rules are SEBI's.")
    return firm


def year_for(firm: Firm, financial_year=None) -> dict:
    market = markets.for_firm(firm)
    today = firm_time.today(firm)
    if financial_year in (None, ""):
        return markets.tax_year(market, today)
    said = str(financial_year).strip()
    found = re.fullmatch(r"(\d{4})-(\d{2})", said)
    month, day = market.tax_year_starts
    year = markets.tax_year(market, date(int(found[1]), month, day)) if found and 1990 < int(found[1]) < 2200 else None
    if year is None or year["label"] != said:
        raise FeeReviewError("Give the financial year as it is named, for example 2026-27.")
    if year["start"] > today:
        raise FeeReviewError(f"The financial year {said} has not started.")
    return year


# ── The recalculation (reads only) ───────────────────────────────────────────

def _days(window: tuple[date, date] | None) -> set[int]:
    return set(range(window[0].toordinal(), window[1].toordinal() + 1)) if window else set()


def _aware(moment: datetime) -> datetime:
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def _fee(schedule: FeeSchedule, own: float, group: float, ppy: int, fraction: float) -> float:
    """The fee of one bill from the agreement: the year's fee on the group, this bill's share, for its part of the period."""
    flat = schedule.fee_type == "flat_fee"
    if not flat and (own <= 0 or group <= 0):
        return 0.0
    annual = fees_core.compute_annual_fee(schedule, group if group > 0 else 1.0)["annual_fee"] or 0.0
    share = own / group if group > 0 else 1.0
    return round(annual * share / ppy * fraction, 2)


class _Year:
    """Everything one year's recalculation reads, loaded once."""

    def __init__(self, session: AsyncSession, firm: Firm, year: dict):
        self.s, self.firm, self.year = session, firm, year

    async def load(self):
        s, fid = self.s, self.firm.id
        self.today = firm_time.today(self.firm)
        self.mandates = {m.id: m for m in (await s.execute(select(Mandate).where(Mandate.firm_id == fid))).scalars().all()}
        self.home = await billing._mandate_households(s, fid, list(self.mandates.values()))
        self.households = {h.id: h.name for h in (await s.execute(select(Household).where(Household.firm_id == fid))).scalars().all()}
        self.families = await sebi_family.load(s, self.firm)
        self.arrangements = {a.id: a for a in (await s.execute(select(FeeArrangement).where(FeeArrangement.firm_id == fid))).scalars().all()}
        self.schedules = {x.id: x for x in (await s.execute(select(FeeSchedule).where(FeeSchedule.firm_id == fid))).scalars().all()}
        self.invoices = list((await s.execute(select(Invoice).where(Invoice.firm_id == fid))).scalars().all())
        self.snapshots = await fee_file.snapshots(s, fid)
        self.recorded = await fee_file.standing_convention(s, fid, "aua_basis")
        self._scope: dict[date, set] = {}
        # The days of each mandate already on an earlier standing bill, in the order they were issued.
        self.earlier: dict[uuid.UUID, set[int]] = {}
        seen: dict[uuid.UUID, set[int]] = defaultdict(set)
        standing = [i for i in self.invoices if i.kind == "invoice" and i.status in billing.STANDING]
        for inv in sorted(standing, key=lambda i: (str(i.issued_at or ""), i.invoice_number or "", str(i.id))):
            covered = _days(billing.covered_days(inv.period_start, inv.period_end, inv.calculation))
            self.earlier[inv.id] = covered & seen[inv.mandate_id]
            seen[inv.mandate_id] |= covered
        self.standing = standing
        return self

    async def scope(self, day: date) -> set:
        """The mandates SEBI's cap reaches on `day`."""
        if day not in self._scope:
            self._scope[day] = await fee_file.aua_scope(self.s, self.firm, list(self.mandates.values()), day)
        return self._scope[day]

    def key_of(self, mandate_id, household_id) -> str:
        mandate = self.mandates.get(mandate_id)
        home = (self.home.get(mandate_id) if mandate else None) or household_id
        if home is None:
            return f"m:{mandate_id}"
        return self.families.key_of(mandate.person_id if mandate else None, home)

    def adviser(self, mandate_id) -> bool:
        mandate = self.mandates.get(mandate_id)
        track = licences.track_for(self.firm, mandate) if mandate else None
        return track is not None and track.key == pre_advice.ADVISER

    def counted(self, inv: Invoice, snapshot, capped_aua: bool) -> float:
        """The assets a bill is worked on, from its snapshot: securities only where the firm recorded that definition for a
        fee the cap reaches, else what the bill itself counted."""
        securities, cash = float(snapshot.securities), float(snapshot.cash)
        if capped_aua and self.recorded is not None:
            return securities if self.recorded.basis == "securities_only" else securities + cash
        return securities if (inv.calculation or {}).get("aua_basis") == "securities_only" else securities + cash

    def group(self, inv: Invoice) -> tuple[list[Invoice] | None, str | None]:
        """The bills a householded fee was shared across, put back together from the bills kept, or why they cannot be."""
        calc = inv.calculation or {}
        total, schedule = calc.get("group_value"), (calc.get("schedule") or {}).get("id")
        out_of_group = {"currency_mismatch", "no_billable_value", "not_in_force"}
        picked: dict = {inv.arrangement_id: inv}
        for other in sorted(self.invoices, key=lambda i: (i.status not in billing.STANDING, str(i.id))):
            c = other.calculation or {}
            if other.kind != "invoice" or other.household_id != inv.household_id or other.period_start != inv.period_start:
                continue
            if not c.get("householded") or (c.get("schedule") or {}).get("id") != schedule or c.get("group_value") is None \
                    or total is None or abs(float(c["group_value"]) - float(total)) > 0.01:
                continue
            if any(x["code"] in out_of_group and x["severity"] == "block" for x in c.get("checks") or []):
                continue
            picked.setdefault(other.arrangement_id, other)
        members = list(picked.values())
        if total is None or abs(sum(float((m.calculation or {}).get("billable_value") or 0) for m in members) - float(total)) > 0.01 * len(members):
            return None, "The householded group cannot be put back together from the bills kept."
        for member in members:
            if fee_file.evidence(self.snapshots.get(member.id), member)["state"] != "evidenced":
                return None, f"The assets of {member.mandate_name}, in the same householded group, are not evidenced."
        return members, None

    async def assess(self, inv: Invoice) -> dict:
        """One standing bill worked again from its agreement. Nothing is assumed where something is missing."""
        calc = inv.calculation or {}
        snapshot = self.snapshots.get(inv.id)
        evidence = fee_file.evidence(snapshot, inv)
        capped = inv.mandate_id in await self.scope(inv.period_end)
        out = {"invoice": inv, "capped": capped, "charged": float(inv.amount), "expected": None, "variance": None, "bps": None,
               "value": None, "years": None, "definition": None, "definition_bps": None, "not_assessed": None, "findings": [],
               "why": [], "evidenced": evidence["state"] == "evidenced", "fee_type": (calc.get("schedule") or {}).get("fee_type")}
        arr = self.arrangements.get(inv.arrangement_id)
        schedule = self.schedules.get(arr.fee_schedule_id) if arr is not None else None
        if arr is None or schedule is None:
            out["not_assessed"] = ("not_assessed", "The fee terms or the schedule this bill was raised on are no longer on file.")
            return out
        out["fee_type"] = schedule.fee_type
        if not arr.is_confirmed:
            out["findings"].append("The fee terms were not confirmed by a second person.")
        if arr.set_by and _same(arr.set_by, arr.confirmed_by):
            out["findings"].append("The same person set and confirmed the fee.")
        if arr.confirmed_at and schedule.updated_at and _aware(schedule.updated_at) > _aware(arr.confirmed_at):
            out["findings"].append("The schedule was edited after the fee was confirmed: it is worked on the schedule as it reads now.")

        period = (inv.period_end - inv.period_start).days + 1
        covered = _days(billing.covered_days(inv.period_start, inv.period_end, calc))
        last = arr.ended_on.toordinal() if arr.ended_on else date.max.toordinal()
        in_force = {d for d in covered if arr.effective_from.toordinal() <= d <= last}
        billable = in_force - self.earlier.get(inv.id, set())
        ppy = billing.PERIODS_PER_YEAR[arr.billing_frequency]
        fraction, years = len(billable) / period, len(covered) / period / ppy
        flat, grouped = schedule.fee_type == "flat_fee", bool(calc.get("householded"))
        capped_aua = capped and not flat

        own = group = securities = securities_group = None
        if out["evidenced"]:
            own = group = self.counted(inv, snapshot, capped_aua)
            securities = securities_group = float(snapshot.securities)
        if not flat or grouped:
            if not out["evidenced"]:
                out["not_assessed"] = ("aua_not_assessed", " ".join(evidence["why"]))
                return out
            if grouped:
                members, why = self.group(inv)
                if members is None:
                    out["not_assessed"] = ("aua_not_assessed", why)
                    return out
                group = sum(self.counted(m, self.snapshots[m.id], capped_aua) for m in members)
                securities_group = sum(float(self.snapshots[m.id].securities) for m in members)
            expected = _fee(schedule, own, group, ppy, fraction)
        else:
            expected = _fee(schedule, 1.0, 1.0, ppy, fraction)      # an unshared flat fee reads no assets
        out["expected"] = expected
        difference = round(float(inv.amount) - expected, 2)
        out["variance"] = 0.0 if abs(difference) <= TOLERANCE else difference
        if own:
            out["value"], out["years"] = own, years
            out["bps"] = round(out["variance"] / own / years * 10_000, 2) if years else None

        cash = float(snapshot.cash) if snapshot is not None else 0.0
        counts_cash = own is not None and cash > 0 and own > securities + 0.005
        if capped_aua and self.recorded is None and counts_cash:
            adds = round(expected - _fee(schedule, securities, securities_group, ppy, fraction), 2)
            if adds > TOLERANCE:
                out["definition"] = adds
                out["definition_bps"] = round(adds / own / years * 10_000, 2) if years else None
                out["cash"] = cash
        if out["variance"]:
            money = lambda v: markets.money(v, inv.currency, dp=2)  # noqa: E731
            repeated, outside = len(self.earlier.get(inv.id, set())), len(covered - in_force)
            if repeated:
                out["why"].append(f"{repeated} day(s) were already on an earlier bill.")
            if outside:
                out["why"].append(f"{outside} day(s) fall outside the dates the terms ran.")
            if capped_aua and self.recorded is not None and self.recorded.basis == "securities_only" \
                    and calc.get("aua_basis") != "securities_only" and cash > 0:
                out["why"].append(f"The bill counted {money(cash)} of cash; the recorded definition is securities only.")
            if not out["why"]:
                out["why"].append("The bill differs from the agreement worked on the assets on file.")
        return out


async def _arrangement_links(session: AsyncSession, firm_id: uuid.UUID) -> dict[uuid.UUID, SecondOpinionArrangement]:
    rows = (await session.execute(select(SecondOpinionArrangement).where(SecondOpinionArrangement.firm_id == firm_id)
                                  .order_by(SecondOpinionArrangement.recorded_at, SecondOpinionArrangement.id))).scalars().all()
    return {r.fee_record_id: r for r in rows}


def _line(kind: str, family: dict, ref: str, detail: str, *, invoice: Invoice | None = None, expected=None, charged=None,
          variance=None, bps=None, household_id=None, currency: str = "INR") -> dict:
    amount = "" if variance is None else f"{float(variance):.2f}"
    return {"kind": kind, "family_key": family["key"], "family": family["name"][:300],
            "household_id": (invoice.household_id if invoice is not None else None) or household_id
            or (uuid.UUID(family["household_ids"][0]) if family["household_ids"] else None),
            "invoice_id": invoice.id if invoice is not None else None, "invoice_number": invoice.invoice_number if invoice is not None else None,
            "mandate_name": invoice.mandate_name if invoice is not None else None,
            "currency": invoice.currency if invoice is not None else currency, "expected": expected, "charged": charged,
            "variance": variance, "bps": bps, "detail": detail[:600], "fingerprint": f"{kind}|{ref}|{amount}"[:240]}


async def recalculate(session: AsyncSession, firm_id: uuid.UUID, financial_year=None) -> dict:
    """The whole year worked again, for every family. Writes nothing."""
    firm = await _firm(session, firm_id)
    year = year_for(firm, financial_year)
    y = await _Year(session, firm, year).load()
    start, end, label, today = year["start"], year["end"], year["label"], y.today
    links = await _arrangement_links(session, firm_id)

    rows = [i for i in y.invoices if i.status in fee_cap.BILLED and start <= i.period_end <= end]
    billed_by: dict[str, list[Invoice]] = defaultdict(list)
    for inv in rows:
        billed_by[y.key_of(inv.mandate_id, inv.household_id)].append(inv)
    # The full population: every family with a bill in the year, fee terms that ran in it, or a mandate an adviser holds.
    mandates_by: dict[str, set] = defaultdict(set)
    population = set(billed_by)
    ran = {a.mandate_id for a in y.arrangements.values() if a.effective_from <= end and (a.ended_on is None or a.ended_on >= start)}
    for m in y.mandates.values():
        if y.home.get(m.id) is None:
            continue
        key = y.key_of(m.id, y.home[m.id])
        mandates_by[key].add(m.id)
        if m.id in ran or (m.is_active and y.adviser(m.id)):
            population.add(key)

    fixed_cap = float(law_figures.value("in_ia_fee_fixed_cap", today))
    families, lines, seen_second, signed = [], [], set(), {}
    totals = defaultdict(float)
    for key in sorted(population, key=str):
        mine = billed_by.get(key, [])
        hh_ids = {y.home[m] for m in mandates_by.get(key, set()) if y.home.get(m)} | {i.household_id for i in mine if i.household_id}
        names = sorted({y.households.get(h) for h in hh_ids if y.households.get(h)} or {i.mandate_name for i in mine})
        recorded_family = y.families.keyed(key)
        family = {"key": key, "name": " + ".join(names), "household_ids": sorted(str(h) for h in hh_ids),
                  "basis": recorded_family.basis if recorded_family else "household",
                  "members": [m["name"] for m in recorded_family.members] if recorded_family else []}
        results = [await y.assess(i) for i in sorted((i for i in mine if i.kind == "invoice" and i.status in billing.STANDING),
                                                      key=lambda i: (i.period_start, i.mandate_name, i.invoice_number or ""))]
        mine_lines: list[dict] = []
        for r in results:
            inv = r["invoice"]
            ref = str(inv.id)
            if r["not_assessed"]:
                kind, why = r["not_assessed"]
                mine_lines.append(_line(kind, family, ref, why, invoice=inv, charged=r["charged"]))
            elif r["variance"]:
                mine_lines.append(_line("overcharge" if r["variance"] > 0 else "undercharge", family, ref, " ".join(r["why"]),
                                        invoice=inv, expected=r["expected"], charged=r["charged"], variance=r["variance"], bps=r["bps"]))
            if r["definition"]:
                mine_lines.append(_line(
                    "aua_definition", family, ref,
                    f"The fee counts {markets.money(r['cash'], inv.currency, dp=2)} of cash. No definition of assets under advice is "
                    "recorded; the cap reading counts securities only. Unreviewed.", invoice=inv,
                    expected=round(r["expected"] - r["definition"], 2), charged=r["expected"], variance=r["definition"], bps=r["definition_bps"]))
            if r["findings"]:
                mine_lines.append(_line("agreement", family, ref, " ".join(r["findings"]), invoice=inv, charged=r["charged"]))

        adviser_households = sorted({y.home[m] for m in mandates_by.get(key, set()) if y.adviser(m) and y.home.get(m)}, key=str)
        terms = await adviser_fees.family_terms(session, firm, adviser_households, start, end)
        second = [x for x in terms["second_opinion"] if start <= x.effective_on <= end]
        second_total = round(sum(float(x.fee or 0) for x in second), 2)

        # The mode elected, the advance period and the signed agreement, on the adviser's bills.
        for r in results:
            inv = r["invoice"]
            if not y.adviser(inv.mandate_id):
                continue
            household_rows = [m for m in terms["mode_rows"] if m.household_id == inv.household_id and m.effective_on <= inv.period_end]
            if r["capped"] and household_rows:
                elected, billed_mode = household_rows[-1].mode, "fixed" if r["fee_type"] == "flat_fee" else "aua"
                if elected != billed_mode:
                    mine_lines.append(_line("mode_differs", family, str(inv.id),
                                            f"Billed in {adviser_fees.MODES[billed_mode]} mode; the election recorded for the period is "
                                            f"{adviser_fees.MODES[elected]} mode ({household_rows[-1].source_document}).",
                                            invoice=inv, charged=r["charged"]))
            if inv.household_id:
                held = await adviser_fees.household_terms(session, firm, inv.household_id)
                too_long = adviser_fees.advance_check({"period_start": inv.period_start.isoformat(),
                                                       "period_end": inv.period_end.isoformat()}, held, today)
                if too_long:
                    mine_lines.append(_line("advance_period", family, str(inv.id), too_long, invoice=inv, charged=r["charged"]))
        for hh in adviser_households:
            if not any(r["invoice"].household_id == hh and y.adviser(r["invoice"].mandate_id) for r in results):
                continue
            if hh not in signed:
                signed[hh] = await pre_advice.signed(session, firm, hh)
            if signed[hh] is False:
                mine_lines.append(_line("no_signed_agreement", family, f"{label}|{hh}",
                                        f"{y.households.get(hh)} was billed and no signed agreement is on file ({pre_advice.CITATION}, para 1(ii)(g)).",
                                        household_id=hh))
        for x in second:
            if x.id in seen_second:
                continue
            seen_second.add(x.id)
            link = links.get(x.id)
            why = None
            if link is None:
                why = "No distribution arrangement is recorded for the assets this fee was charged on."
            elif float(link.assets) + 0.005 < float(x.assets or 0):
                why = (f"The fee is on {markets.money(float(x.assets), 'INR')}, more than the {markets.money(float(link.assets), 'INR')} recorded "
                       f"under the arrangement with {link.distributor}.")
            elif link.since > x.effective_on:
                why = f"The arrangement with {link.distributor} is recorded from {link.since.isoformat()}, after the fee."
            if why:
                mine_lines.append(_line("second_opinion", family, str(x.id), why, charged=float(x.fee or 0), household_id=x.household_id))

        # The family's cap on what it was billed, with any second-opinion fee.
        capped_rows = [i for i in mine if i.mandate_id in await y.scope(i.period_end)]
        capped_results = [r for r in results if r["capped"]]
        capped_billed = round(sum(float(i.amount) for i in capped_rows), 2)
        modes = {r["fee_type"] for r in capped_results if r["fee_type"]}
        by_mandate: dict = defaultdict(list)
        for r in capped_results:
            if r["evidenced"]:
                by_mandate[r["invoice"].mandate_id].append(float(y.snapshots[r["invoice"].id].securities))
        complete = bool(capped_results) and all(r["evidenced"] for r in capped_results)
        aua = round(sum(sum(v) / len(v) for v in by_mandate.values()), 2) if complete else None
        cap = {"state": "outside" if mine else "nothing_billed", "cap": None, "basis": None, "charged": None, "aua": aua, "excess": None,
               "second_opinion_fee": second_total}
        if capped_rows or (second and adviser_households):
            gross = round(capped_billed + second_total, 2)
            switched = terms["switched_on"]
            cap.update(charged=gross, state="not_assessed")
            if gross <= 0:
                cap.update(state="within", basis="nothing stands charged for the year")
            elif modes == {"flat_fee"} and switched is None:
                cap["cap"], cap["basis"] = fee_cap.cap_for(modes, 0.0, today)
            elif complete and modes:
                cap["cap"], cap["basis"] = fee_cap.cap_for(modes, aua, today, switched_on=switched)
            elif (switched or "flat_fee" in modes) and gross <= fixed_cap + 0.005:
                cap.update(state="within", basis="under the fixed cap, which this family's cap is at least")
            if cap["cap"] is not None:
                cap["cap"] = round(cap["cap"], 2)
                cap["state"] = "over" if gross > cap["cap"] + 0.005 else "within"
            if cap["state"] == "over":
                cap["excess"] = round(gross - cap["cap"], 2)
                mine_lines.append(_line("cap_excess", family, f"{label}|{key}",
                                        f"Charged {markets.money(gross, 'INR', dp=2)} for {label} against a cap of "
                                        f"{markets.money(cap['cap'], 'INR', dp=2)} ({cap['basis']}; {pre_advice.CITATION}, para 1(iii)). "
                                        "GST is not counted.", expected=cap["cap"], charged=gross, variance=cap["excess"],
                                        bps=round(cap["excess"] / aua * 10_000, 2) if aua else None))
            elif cap["state"] == "not_assessed":
                mine_lines.append(_line("cap_not_assessed", family, f"{label}|{key}",
                                        "The cap rests on assets under advice and the year's assets are not all evidenced.", charged=gross))

        assessed = [r for r in results if not r["not_assessed"]]
        weight = sum(r["value"] * r["years"] for r in assessed if r["value"] and r["years"])
        gross_variance = sum(abs(r["variance"]) for r in assessed if r["value"] and r["years"])
        over = round(sum(r["variance"] for r in assessed if r["variance"] and r["variance"] > 0), 2)
        under = round(-sum(r["variance"] for r in assessed if r["variance"] and r["variance"] < 0), 2)
        definition = round(sum(r["definition"] or 0 for r in results), 2)
        kinds = [x["kind"] for x in mine_lines]
        status = ("variance" if any(k in AMOUNT_KINDS for k in kinds)
                  else "check" if any(k not in NOT_ASSESSED_KINDS for k in kinds)
                  else "not_assessed" if kinds else "nothing_billed" if not results else "agrees")
        family.update(status=status, bills=len(results), recalculated=len(assessed), not_assessed=len(results) - len(assessed),
                      billed=round(sum(float(i.amount) for i in mine), 2),
                      expected=round(sum(r["expected"] for r in assessed), 2) if assessed else None,
                      overcharge=over, undercharge=under, definition=definition,
                      bps=round(gross_variance / weight * 10_000, 2) if weight else None, cap=cap,
                      modes=sorted("fixed" if m == "flat_fee" else "AUA" for m in modes), lines=len(mine_lines))
        families.append(family)
        lines.extend(mine_lines)
        for k, v in (("bills", len(results)), ("recalculated", len(assessed)), ("overcharge", over), ("undercharge", under),
                     ("definition", definition), ("billed", family["billed"]), ("weight", weight), ("variance", gross_variance)):
            totals[k] += v

    # A recorded relationship between two people who are billed as separate families.
    keys = {f["key"]: f for f in families}
    declared = {frozenset((r.person_id, r.of_person_id)) for r in y.families.relations}
    people = {p.id: p for p in (await session.execute(select(Person).where(Person.firm_id == firm_id))).scalars().all()}
    done = set()
    for edge in (await session.execute(select(RelationshipEdge).where(
            RelationshipEdge.firm_id == firm_id, RelationshipEdge.kind.in_(RELATION_KINDS), RelationshipEdge.from_type == "person",
            RelationshipEdge.to_type == "person").order_by(RelationshipEdge.id))).scalars().all():
        pair = frozenset((edge.from_id, edge.to_id))
        a, b = y.families.of_person(edge.from_id), y.families.of_person(edge.to_id)
        if len(pair) != 2 or pair in done or pair in declared or a is None or b is None or a.key == b.key:
            continue
        first, other = keys.get(a.key), keys.get(b.key)
        if first is None or other is None or not first["bills"] or not other["bills"]:
            continue
        done.add(pair)
        mine_line = _line(
            "family_mapping", first, f"{label}|{'|'.join(sorted(str(p) for p in pair))}",
            f"{people[edge.from_id].full_name} and {people[edge.to_id].full_name} have a recorded relationship ({edge.kind}) and are billed "
            f"as separate families ({first['name']}, {other['name']}). No SEBI family entry says whether they are one: record it from "
            "the declaration. Dependence is not worked out.", household_id=people[edge.from_id].household_id)
        lines.append(mine_line)
        for f in (first, other):
            f["family_mapping"] = f.get("family_mapping", 0) + 1
            if f["status"] in ("agrees", "not_assessed"):
                f["status"] = "check"
        first["lines"] += 1

    families.sort(key=lambda f: f["name"])
    count = lambda status: sum(1 for f in families if f["status"] == status)  # noqa: E731
    cap_lines = [x for x in lines if x["kind"] == "cap_excess"]
    summary = {
        "currency": firm.base_currency or "INR", "families": len(families), "agree": count("agrees"), "with_variance": count("variance"),
        "to_check": count("check"), "not_assessed_families": count("not_assessed"), "nothing_billed": count("nothing_billed"),
        "bills": int(totals["bills"]), "recalculated": int(totals["recalculated"]),
        "not_assessed": int(totals["bills"] - totals["recalculated"]),
        "billed": round(totals["billed"], 2), "overcharge": round(totals["overcharge"], 2), "undercharge": round(totals["undercharge"], 2),
        "definition": round(totals["definition"], 2),
        "bps": round(totals["variance"] / totals["weight"] * 10_000, 2) if totals["weight"] else None,
        "cap_exceptions": len(cap_lines), "cap_excess": round(sum(x["variance"] for x in cap_lines), 2),
        "caps_not_assessed": sum(1 for x in lines if x["kind"] == "cap_not_assessed"),
        "unissued": sum(1 for i in y.invoices if i.kind == "invoice" and i.status in ("draft", "held") and start <= i.period_end <= end),
        "year_finished": end < today, "aua_basis": fee_file.convention_view(y.recorded), "assumptions": ASSUMPTIONS,
        "figures": law_figures.cited(["in_ia_fee_fixed_cap", "in_ia_fee_aua_cap", "in_ia_second_opinion_cap"], today),
    }
    return {"year": label, "start": start, "end": end, "as_of": today, "summary": summary, "families": families, "lines": lines}


# ── Running it ───────────────────────────────────────────────────────────────

async def prepare_run(session: AsyncSession, firm_id: uuid.UUID, role, *, financial_year=None) -> dict:
    if role not in RUNNERS:
        raise FeeReviewError("Operations, a branch leader or compliance runs the yearly fee recalculation.")
    result = await recalculate(session, firm_id, financial_year)
    if not result["families"]:
        raise FeeReviewError(f"No family has a bill, fee terms or an adviser's mandate in {result['year']}: there is nothing to recalculate.")
    return result


async def run(session: AsyncSession, firm_id: uuid.UUID, role, *, by: str, financial_year=None) -> FeeReview:
    """Keep one recalculation and its lines. It writes no invoice, fee term or cash."""
    r = await prepare_run(session, firm_id, role, financial_year=financial_year)
    review = FeeReview(firm_id=firm_id, year_label=r["year"], year_start=r["start"], year_end=r["end"], as_of=r["as_of"],
                       summary=r["summary"], families=r["families"], run_by=by, run_at=utcnow())
    session.add(review)
    await session.flush()
    for line in r["lines"]:
        session.add(FeeReviewLine(firm_id=firm_id, review_id=review.id, **line))
    await session.flush()
    await ledger.append_entry(session, firm_id=firm_id, event_type="fee_recalculation_run", actor=by, content={
        "review_id": str(review.id), "year": review.year_label, "families": r["summary"]["families"], "bills": r["summary"]["bills"],
        "not_assessed": r["summary"]["not_assessed"], "overcharge": r["summary"]["overcharge"],
        "cap_exceptions": r["summary"]["cap_exceptions"], "lines": len(r["lines"])})
    return review


# ── Where each line stands ───────────────────────────────────────────────────

async def _latest(session: AsyncSession, firm_id: uuid.UUID, year_label: str | None = None) -> FeeReview | None:
    query = select(FeeReview).where(FeeReview.firm_id == firm_id)
    if year_label:
        query = query.where(FeeReview.year_label == year_label)
    return (await session.execute(query.order_by(FeeReview.run_at.desc(), FeeReview.id))).scalars().first()


async def _lines(session: AsyncSession, firm_id: uuid.UUID, review_id: uuid.UUID) -> list[FeeReviewLine]:
    return list((await session.execute(select(FeeReviewLine).where(
        FeeReviewLine.firm_id == firm_id, FeeReviewLine.review_id == review_id)
        .order_by(FeeReviewLine.family, FeeReviewLine.kind, FeeReviewLine.invoice_number, FeeReviewLine.fingerprint))).scalars().all())


async def _decisions(session: AsyncSession, firm_id: uuid.UUID) -> dict[str, FeeReviewDisposition]:
    rows = (await session.execute(select(FeeReviewDisposition).where(FeeReviewDisposition.firm_id == firm_id)
                                  .order_by(FeeReviewDisposition.decided_at, FeeReviewDisposition.id))).scalars().all()
    return {r.fingerprint: r for r in rows}


async def reimbursements(session: AsyncSession, firm_id: uuid.UUID) -> list[FeeReimbursement]:
    return list((await session.execute(select(FeeReimbursement).where(FeeReimbursement.firm_id == firm_id)
                                       .order_by(FeeReimbursement.repaid_on, FeeReimbursement.recorded_at))).scalars().all())


def money_state(review: FeeReview, line: FeeReviewLine, lines: list[FeeReviewLine], paid: list[FeeReimbursement]) -> dict:
    """What has gone back for a line and what is still outstanding. A family's bill lines and its cap line can name the same
    money, so a family is never owed more than the larger of the two, less everything already recorded for the year."""
    mine = [x for x in lines if x.family_key == line.family_key and x.kind in REFUNDABLE and x.variance and float(x.variance) > 0]
    bills = sum((_d(x.variance) for x in mine if x.kind != "cap_excess"), Decimal(0))
    excess = sum((_d(x.variance) for x in mine if x.kind == "cap_excess"), Decimal(0))
    invoices = {x.invoice_id for x in lines if x.family_key == line.family_key and x.invoice_id}
    keys = {x.family_key for x in lines} | {f["key"] for f in review.families or []}
    households = next((set(f["household_ids"]) for f in review.families or [] if f["key"] == line.family_key), set())
    family = [p for p in paid if p.year_label == review.year_label and (
        p.family_key == line.family_key or p.invoice_id in invoices
        or (p.family_key not in keys and str(p.household_id) in households))]
    family_paid = sum((_d(p.amount) for p in family), Decimal(0))
    if line.kind == "cap_excess":
        own = family_paid
    else:
        own = sum((_d(p.amount) for p in paid if p.invoice_id == line.invoice_id and p.kind == line.kind
                   and p.year_label == review.year_label), Decimal(0)) if line.invoice_id else Decimal(0)
    if line.kind not in REFUNDABLE:
        return {"reimbursed": Decimal(0), "outstanding": Decimal(0)}
    outstanding = min(_d(line.variance) - own, max(bills, excess) - family_paid)
    return {"reimbursed": own, "outstanding": max(Decimal(0), outstanding)}


async def _current_line(session: AsyncSession, firm_id: uuid.UUID, line_id) -> tuple[FeeReviewLine, FeeReview]:
    line = await session.get(FeeReviewLine, _uuid(line_id, "line's id"))
    if line is None or line.firm_id != firm_id:
        raise FeeReviewError("That line is not this firm's.")
    review = await session.get(FeeReview, line.review_id)
    latest = await _latest(session, firm_id, review.year_label)
    if latest.id != review.id:
        raise FeeReviewError(f"A later recalculation of {review.year_label} stands. Take the line from it (read_fee_review).")
    return line, review


async def prepare_disposition(session: AsyncSession, firm_id: uuid.UUID, role, *, by: str, line_id=None, decision=None, reason=None,
                              document=None) -> dict:
    await _firm(session, firm_id)
    if role not in DECIDERS:
        raise FeeReviewError("Operations, a branch leader or compliance dispositions a fee variance.")
    line, review = await _current_line(session, firm_id, line_id)
    label, allowed = LINE_KINDS[line.kind]
    said = str(decision or "").strip().lower()
    if said not in allowed:
        raise FeeReviewError(f"A '{label}' line is dispositioned as {' or '.join(allowed)}.")
    if line.invoice_id and line.kind in AMOUNT_KINDS and said in ("explained", "not_recovered"):
        inv = await session.get(Invoice, line.invoice_id)
        if inv is not None and _same(inv.issued_by, by):
            raise FeeReviewError("You issued this bill. A second person decides that its variance stands.")
    lines = await _lines(session, firm_id, review.id)
    state = money_state(review, line, lines, await reimbursements(session, firm_id))
    if said != "reimburse" and state["reimbursed"] > 0:
        raise FeeReviewError("Money is already recorded as reimbursed on this line, so it stays to be reimbursed.")
    before = (await _decisions(session, firm_id)).get(line.fingerprint)
    return {"line": line, "review": review, "label": label, "decision": said, "before": before,
            "reason": _text(reason, "Say why, in your own words."),
            "document": _text(document, "Say which document the decision rests on and where it is filed."),
            "outstanding": state["outstanding"]}


async def disposition(session: AsyncSession, firm_id: uuid.UUID, role, *, by: str, **terms) -> FeeReviewDisposition:
    p = await prepare_disposition(session, firm_id, role, by=by, **terms)
    line = p["line"]
    row = FeeReviewDisposition(firm_id=firm_id, line_id=line.id, fingerprint=line.fingerprint, decision=p["decision"], reason=p["reason"],
                               document=p["document"], decided_by=by, decided_at=utcnow())
    session.add(row)
    await session.flush()
    await ledger.append_entry(session, firm_id=firm_id, event_type="fee_variance_dispositioned", actor=by, content={
        "line_id": str(line.id), "review_id": str(line.review_id), "kind": line.kind, "decision": row.decision, "reason": row.reason,
        "document": row.document, "invoice": line.invoice_number})
    return row


async def prepare_reimbursement(session: AsyncSession, firm_id: uuid.UUID, role, *, line_id=None, amount=None, repaid_on=None,
                                method=None, evidence=None, account_id=None, interest_paid=None) -> dict:
    """Every check a recorded reimbursement passes, nothing written."""
    firm = await _firm(session, firm_id)
    if role not in REPAYERS:
        raise FeeReviewError("A reimbursement is recorded by operations or a branch leader, from its evidence.")
    line, review = await _current_line(session, firm_id, line_id)
    if line.kind not in REFUNDABLE:
        raise FeeReviewError("Money goes back on an overcharge, on cash counted in the fee, or on a fee over the cap. This line is none of those.")
    decision = (await _decisions(session, firm_id)).get(line.fingerprint)
    if decision is None or decision.decision != "reimburse":
        raise FeeReviewError("Disposition the line as reimburse first (decide_fee_variance).")
    inv = await session.get(Invoice, line.invoice_id) if line.invoice_id else None
    if inv is not None and inv.status not in billing.STANDING:
        raise FeeReviewError(f"{inv.invoice_number} has been credited since this recalculation. Run it again before recording money back.")
    state = money_state(review, line, await _lines(session, firm_id, review.id), await reimbursements(session, firm_id))
    outstanding = state["outstanding"]
    if outstanding <= 0:
        raise FeeReviewError("Nothing is outstanding on this line: what the family is owed for the year is recorded as reimbursed.")
    money = lambda v: markets.money(v, line.currency, dp=2)  # noqa: E731
    try:
        paid = Decimal(str(amount)).quantize(CENT, rounding=ROUND_HALF_UP)
        interest = Decimal(str(interest_paid if interest_paid not in (None, "") else 0)).quantize(CENT, rounding=ROUND_HALF_UP)
    except Exception:
        raise FeeReviewError("Give the amount reimbursed, as the evidence states it.")
    if not paid.is_finite() or paid <= 0:
        raise FeeReviewError("Give the amount reimbursed, as the evidence states it.")
    if not interest.is_finite() or interest < 0:
        raise FeeReviewError("Interest paid is nothing or more, as the evidence states it.")
    if paid > outstanding:
        raise FeeReviewError(f"{money(paid)} is more than the {money(outstanding)} outstanding.")
    today = firm_time.today(firm)
    if repaid_on in (None, ""):
        raise FeeReviewError("Give the day it was reimbursed, from the evidence. It is not assumed.")
    try:
        day = repaid_on if isinstance(repaid_on, date) else date.fromisoformat(str(repaid_on)[:10])
    except ValueError:
        raise FeeReviewError("Give the day it was reimbursed as YYYY-MM-DD.")
    if day > today:
        raise FeeReviewError("A reimbursement is recorded once it has happened.")
    taken = firm_time.today(firm, inv.debited_at) if inv is not None and inv.debit_status == "posted" and inv.debited_at else None
    billed = firm_time.today(firm, inv.issued_at) if inv is not None and inv.issued_at else None
    earliest = taken or billed or review.year_start
    if day < earliest:
        raise FeeReviewError(f"It cannot have been reimbursed before {earliest.isoformat()}.")
    how = str(method or "").strip().lower()
    if how not in fee_terms.METHODS:
        raise FeeReviewError(f"How it went back is one of {', '.join(fee_terms.METHODS)}.")
    account = None
    if how == "to_account":
        account = await session.get(Account, _uuid(account_id, "account's id")) if account_id else None
        if inv is not None:
            mandates = {inv.mandate_id}
        else:
            homes = next((set(f["household_ids"]) for f in review.families if f["key"] == line.family_key), set())
            all_ = list((await session.execute(select(Mandate).where(Mandate.firm_id == firm_id))).scalars().all())
            of = await billing._mandate_households(session, firm_id, all_)
            mandates = {m.id for m in all_ if str(of.get(m.id)) in homes}
        if account is None or account.firm_id != firm_id or account.mandate_id not in mandates:
            raise FeeReviewError("Say which of this client's billed accounts it went back into (account_id).")
        if account.status == "closed":
            raise FeeReviewError(f"{account.name} is closed. Record how the client was paid instead.")
    elif account_id:
        raise FeeReviewError("An account is named only where the money went back into it (to_account).")

    convention = await fee_file.standing_convention(session, firm_id, "interest")
    due, terms = None, {"state": "no_convention", "said": fee_file.NO_INTEREST}
    if convention is None:
        if interest > 0:
            raise FeeReviewError("No interest convention is recorded, so none is applied. Compliance records it from its document first.")
    else:
        since = taken if convention.runs_from == "taken" else billed
        rate = _d(convention.annual_rate)
        terms = {"state": "not_assessed", "rate_percent": float(rate * 100), "day_count": convention.day_count,
                 "runs_from": convention.runs_from, "document": convention.document,
                 "said": "Interest not assessed: " + ("a family's cap excess has no single date the fee was taken or billed."
                                                      if inv is None else "the day it runs from is not on file for this bill.")}
        if since is not None:
            days = max(0, (day - since).days)
            due = (paid * rate * days / convention.day_count).quantize(CENT, rounding=ROUND_HALF_UP)
            terms.update(state="worked", days=days, since=since.isoformat(), said=None)
    return {"line": line, "review": review, "invoice": inv, "amount": paid, "outstanding": outstanding, "left": outstanding - paid,
            "interest_due": due, "interest_paid": interest, "interest_terms": terms, "repaid_on": day, "method": how, "account": account,
            "evidence": _text(evidence, "Say what shows it was reimbursed (the bank advice or the statement) and where it is filed.")}


async def record_reimbursement(session: AsyncSession, firm_id: uuid.UUID, role, *, by: str, **terms) -> dict:
    """Record the money going back. No invoice is written or changed; only where it went into the client's account here is the
    book's cash raised, as its own entries."""
    if terms.get("line_id"):
        # One at a time a recalculation: two recordings arriving together cannot both take the same outstanding amount.
        line = await session.get(FeeReviewLine, _uuid(terms["line_id"], "line's id"))
        if line is not None:
            await session.execute(select(FeeReview).where(FeeReview.id == line.review_id).with_for_update()
                                  .execution_options(populate_existing=True))
    p = await prepare_reimbursement(session, firm_id, role, **terms)
    line, account = p["line"], p["account"]
    row = FeeReimbursement(
        firm_id=firm_id, line_id=line.id, kind=line.kind, family_key=line.family_key, year_label=p["review"].year_label,
        invoice_id=line.invoice_id, household_id=line.household_id, currency=line.currency, amount=p["amount"],
        interest_due=p["interest_due"], interest_paid=p["interest_paid"], interest_terms=p["interest_terms"], repaid_on=p["repaid_on"],
        method=p["method"], account_id=account.id if account else None, evidence=p["evidence"], recorded_by=by, recorded_at=utcnow())
    session.add(row)
    await session.flush()
    if account is not None:
        account.cash_balance = _d(account.cash_balance) + p["amount"] + p["interest_paid"]
        for kind, value in (("fee_credit", p["amount"]), ("fee_interest", p["interest_paid"])):
            if value > 0:
                session.add(Transaction(
                    firm_id=firm_id, account_id=account.id, instrument_id=None, txn_type=kind, quantity=0, price=0, amount=value,
                    trade_date=p["repaid_on"], lineage={"fee_reimbursement_id": str(row.id), "invoice_number": line.invoice_number,
                                                        "evidence": p["evidence"]}))
        await session.flush()
    await ledger.append_entry(session, firm_id=firm_id, event_type="fee_reimbursed", actor=by, content={
        "reimbursement_id": str(row.id), "line_id": str(line.id), "kind": line.kind, "invoice": line.invoice_number,
        "amount": float(row.amount), "interest_paid": float(row.interest_paid),
        "interest_due": float(row.interest_due) if row.interest_due is not None else None, "outstanding": float(p["left"]),
        "repaid_on": row.repaid_on.isoformat(), "method": row.method, "evidence": row.evidence})
    return p


# ── The second-opinion fee's distribution arrangement ───────────────────────

async def prepare_arrangement(session: AsyncSession, firm_id: uuid.UUID, role, *, fee_record_id=None, distributor=None, arn=None,
                              since=None, assets=None, document=None) -> dict:
    firm = await _firm(session, firm_id)
    if role not in adviser_fees.RECORDERS:
        raise FeeReviewError("An adviser, paraplanner, operations or compliance records the arrangement, from the document.")
    fee = await session.get(AdviserFeeRecord, _uuid(fee_record_id, "second-opinion fee's id"))
    if fee is None or fee.firm_id != firm_id or fee.kind != "second_opinion":
        raise FeeReviewError("That is not a second-opinion fee recorded in this firm.")
    name = " ".join(str(distributor or "").split())
    if len(name) < 2:
        raise FeeReviewError("Name the distributor, as the document does.")
    try:
        began = since if isinstance(since, date) else date.fromisoformat(str(since)[:10])
    except (TypeError, ValueError):
        raise FeeReviewError("Give the day the distribution arrangement began as YYYY-MM-DD, from the document.")
    if began > fee.effective_on:
        raise FeeReviewError(f"The fee is on assets under an arrangement that already existed: it cannot begin after the fee of {fee.effective_on.isoformat()}.")
    try:
        held = round(float(assets), 2)
    except (TypeError, ValueError):
        raise FeeReviewError("Give the assets held under the arrangement, as the document states them.")
    if not held > 0 or held == float("inf"):
        raise FeeReviewError("The assets held under the arrangement are more than nothing.")
    return {"fee": fee, "household": await session.get(Household, fee.household_id), "distributor": name[:200],
            "arn": (" ".join(str(arn or "").split()) or None), "since": began, "assets": held, "firm": firm,
            "document": _text(document, "Say which document shows the arrangement and where it is filed.")}


async def record_arrangement(session: AsyncSession, firm_id: uuid.UUID, role, *, by: str, **terms) -> SecondOpinionArrangement:
    p = await prepare_arrangement(session, firm_id, role, **terms)
    row = SecondOpinionArrangement(
        firm_id=firm_id, household_id=p["fee"].household_id, fee_record_id=p["fee"].id, distributor=p["distributor"],
        arn=p["arn"][:40] if p["arn"] else None, since=p["since"], assets=p["assets"], document=p["document"], recorded_by=by,
        recorded_at=utcnow())
    session.add(row)
    await session.flush()
    await ledger.append_entry(session, firm_id=firm_id, event_type="second_opinion_arrangement_recorded", actor=by, content={
        "fee_record_id": str(row.fee_record_id), "household_id": str(row.household_id), "distributor": row.distributor,
        "since": row.since.isoformat(), "assets": float(row.assets), "document": row.document})
    return row


async def second_opinions(session: AsyncSession, firm_id: uuid.UUID, household_id: uuid.UUID | None = None) -> list[dict]:
    """Each second-opinion fee on file with the arrangement it is linked to, or none."""
    query = select(AdviserFeeRecord).where(AdviserFeeRecord.firm_id == firm_id, AdviserFeeRecord.kind == "second_opinion")
    if household_id is not None:
        query = query.where(AdviserFeeRecord.household_id == household_id)
    links = await _arrangement_links(session, firm_id)
    names = {h.id: h.name for h in (await session.execute(select(Household).where(Household.firm_id == firm_id))).scalars().all()}
    out = []
    for r in (await session.execute(query.order_by(AdviserFeeRecord.effective_on, AdviserFeeRecord.id))).scalars().all():
        link = links.get(r.id)
        out.append({"fee_record_id": str(r.id), "household_id": str(r.household_id), "household_name": names.get(r.household_id),
                    "charged_on": r.effective_on.isoformat(), "fee": float(r.fee or 0), "assets": float(r.assets or 0),
                    "rate": float(r.rate or 0), "document": r.source_document,
                    "arrangement": {"distributor": link.distributor, "arn": link.arn, "since": link.since.isoformat(),
                                    "assets": float(link.assets), "document": link.document, "recorded_by": link.recorded_by} if link else None})
    return out


# ── Reading ──────────────────────────────────────────────────────────────────

def _money(v) -> float | None:
    return float(v) if v is not None else None


def _reimbursement_view(p: FeeReimbursement, numbers: dict) -> dict:
    return {"reimbursement_id": str(p.id), "line_id": str(p.line_id), "kind": p.kind, "invoice_number": numbers.get(p.invoice_id),
            "household_id": str(p.household_id) if p.household_id else None, "year": p.year_label, "currency": p.currency,
            "amount": float(p.amount), "interest_due": _money(p.interest_due), "interest_paid": float(p.interest_paid),
            "interest": p.interest_terms, "repaid_on": p.repaid_on.isoformat(), "method": p.method, "evidence": p.evidence,
            "recorded_by": p.recorded_by}


def line_view(review: FeeReview, line: FeeReviewLine, lines: list, decisions: dict, paid: list, credited: set) -> dict:
    label, allowed = LINE_KINDS[line.kind]
    decision = decisions.get(line.fingerprint)
    money = money_state(review, line, lines, paid)
    if decision is None:
        state = "open"
    elif decision.decision != "reimburse":
        state = decision.decision
    else:
        state = "reimbursed" if money["outstanding"] <= 0 else "to_reimburse"
    return {"line_id": str(line.id), "kind": line.kind, "label": label, "family_key": line.family_key, "family": line.family,
            "household_id": str(line.household_id) if line.household_id else None,
            "invoice_id": str(line.invoice_id) if line.invoice_id else None, "invoice_number": line.invoice_number,
            "mandate_name": line.mandate_name, "currency": line.currency, "expected": _money(line.expected), "charged": _money(line.charged),
            "variance": _money(line.variance), "bps": _money(line.bps), "detail": line.detail, "state": state, "decisions": list(allowed),
            "reimbursed": float(money["reimbursed"]), "outstanding": float(money["outstanding"]),
            "credited_since": line.invoice_id in credited,
            "disposition": {"decision": decision.decision, "reason": decision.reason, "document": decision.document,
                            "decided_by": decision.decided_by} if decision else None}


async def view(session: AsyncSession, firm_id: uuid.UUID, *, financial_year=None, household_id=None) -> dict:
    """The latest recalculation (of a year, if named), with where each line stands, the conventions and the arrangements."""
    firm = await session.get(Firm, firm_id)
    if not fee_file.applies(firm):
        return {"applies": False, "review": None, "families": [], "lines": [], "reimbursements": [], "history": []}
    household = None
    if household_id not in (None, ""):
        household = await session.get(Household, _uuid(household_id, "household"))
        if household is None or household.firm_id != firm_id:
            raise FeeReviewError("That household is not in this firm.")
    wanted = year_for(firm, financial_year)["label"] if financial_year not in (None, "") else None
    review = await _latest(session, firm_id, wanted)
    conventions = {k: fee_file.convention_view(await fee_file.standing_convention(session, firm_id, k)) for k in fee_file.CONVENTION_KINDS}
    out = {"applies": True, "scope": "household" if household else "firm", "household_id": str(household.id) if household else None,
           "household_name": household.name if household else None, "year": wanted or year_for(firm)["label"], "review": None,
           "families": [], "lines": [], "reimbursements": [], "conventions": conventions, "no_interest": fee_file.NO_INTEREST,
           "second_opinions": await second_opinions(session, firm_id, household.id if household else None), "history": []}
    history = (await session.execute(select(FeeReview).where(FeeReview.firm_id == firm_id)
                                     .order_by(FeeReview.run_at.desc(), FeeReview.id).limit(8))).scalars().all()
    out["history"] = [{"review_id": str(r.id), "year": r.year_label, "as_of": r.as_of.isoformat(), "run_by": r.run_by,
                       "bills": r.summary.get("bills"), "overcharge": r.summary.get("overcharge"),
                       "cap_exceptions": r.summary.get("cap_exceptions")} for r in history]
    if review is None:
        return out
    lines = await _lines(session, firm_id, review.id)
    decisions, paid = await _decisions(session, firm_id), await reimbursements(session, firm_id)
    invoices = {i: (number, status) for i, number, status in (await session.execute(select(
        Invoice.id, Invoice.invoice_number, Invoice.status).where(Invoice.firm_id == firm_id))).all()}
    credited = {i for i, (_, status) in invoices.items() if status == "credited"}
    numbers = {i: number for i, (number, _) in invoices.items()}
    views = [line_view(review, x, lines, decisions, paid, credited) for x in lines]
    families = list(review.families or [])
    mine = [p for p in paid if p.year_label == review.year_label]
    if household is not None:
        keys = {f["key"] for f in families if str(household.id) in f["household_ids"]}
        families = [f for f in families if f["key"] in keys]
        views = [v for v in views if v["family_key"] in keys or v["household_id"] == str(household.id)]
        mine = [p for p in mine if p.family_key in keys or p.household_id == household.id]
    out.update(
        year=review.year_label,
        review={"review_id": str(review.id), "year": review.year_label, "from": review.year_start.isoformat(),
                "to": review.year_end.isoformat(), "as_of": review.as_of.isoformat(), "run_by": review.run_by, "summary": review.summary},
        families=families, lines=views, reimbursements=[_reimbursement_view(p, numbers) for p in mine],
        open=sum(1 for v in views if v["state"] == "open"), to_reimburse=sum(1 for v in views if v["state"] == "to_reimburse"),
        credited_since=sum(1 for v in views if v["credited_since"]))
    return out


# ── The fee file ─────────────────────────────────────────────────────────────

async def bill_file(session: AsyncSession, firm_id: uuid.UUID, invoice_id) -> dict:
    """One bill with what it rests on: the agreement, the mode, the cap as billed, the assets and prices, its checks, any credit,
    and what the latest recalculation found. The sample an auditor picks."""
    inv = await session.get(Invoice, _uuid(invoice_id, "bill's id"))
    if inv is None or inv.firm_id != firm_id:
        raise FeeReviewError("That bill is not this firm's.")
    firm = await session.get(Firm, firm_id)
    day = lambda moment: firm_time.today(firm, moment).isoformat() if moment else None  # noqa: E731
    arr = await session.get(FeeArrangement, inv.arrangement_id) if inv.arrangement_id else None
    schedule = await session.get(FeeSchedule, arr.fee_schedule_id) if arr else None
    snapshot = (await fee_file.snapshots(session, firm_id, [inv.id])).get(inv.id)
    election = None
    if fee_file.applies(firm) and inv.household_id:
        rows = [r for r in (await adviser_fees._rows(session, firm_id, [inv.household_id]))
                if r.kind == "mode" and r.effective_on <= inv.period_end]
        election = adviser_fees._row_view(rows[-1]) if rows else None
    notes = (await session.execute(select(Invoice).where(Invoice.firm_id == firm_id, Invoice.credit_of_id == inv.id))).scalars().all()
    found: list[dict] = []
    review = await _latest(session, firm_id, markets.tax_year(markets.for_firm(firm), inv.period_end)["label"]) \
        if fee_file.applies(firm) else None
    paid = await reimbursements(session, firm_id)
    if review is not None:
        lines = await _lines(session, firm_id, review.id)
        decisions = await _decisions(session, firm_id)
        credited = {n.credit_of_id for n in notes}
        found = [line_view(review, x, lines, decisions, paid, credited) for x in lines if x.invoice_id == inv.id]
    calc = inv.calculation or {}
    covered = billing.covered_days(inv.period_start, inv.period_end, calc)
    return {
        "scope": "bill", "invoice_id": str(inv.id), "number": inv.invoice_number, "kind": inv.kind, "status": inv.status,
        "household_id": str(inv.household_id) if inv.household_id else None, "household_name": inv.household_name,
        "mandate_name": inv.mandate_name, "amount": float(inv.amount), "currency": inv.currency,
        "from": covered[0].isoformat() if covered else inv.period_start.isoformat(),
        "to": covered[1].isoformat() if covered else inv.period_end.isoformat(),
        "agreement": {"schedule": schedule.name if schedule else None, "code": schedule.code if schedule else None,
                      "fee_type": schedule.fee_type if schedule else None, "billing_method": arr.billing_method,
                      "billing_frequency": arr.billing_frequency, "householding": arr.householding,
                      "effective_from": arr.effective_from.isoformat(),
                      "ended_on": arr.ended_on.isoformat() if arr.ended_on else None, "set_by": arr.set_by,
                      "confirmed_by": arr.confirmed_by, "confirmed_on": day(arr.confirmed_at), "end_document": arr.end_document}
        if arr else None,
        "mode_elected": election, "billable_value": calc.get("billable_value"), "aua_basis": calc.get("aua_basis"),
        "fee_cap": {k: (calc.get("fee_cap") or {}).get(k) for k in ("year", "cap", "basis", "billed_this_year", "this_bill", "aua", "over", "exempt")}
        if calc.get("fee_cap") else None,
        "assets": fee_file.snapshot_view(snapshot, inv), "checks": inv.checks or [], "overrides": inv.overrides or [],
        "issued_by": inv.issued_by, "issued_on": day(inv.issued_at), "debit_status": inv.debit_status, "taken_on": day(inv.debited_at),
        "credit_notes": [{"number": n.invoice_number, "amount": float(n.amount), "reason": n.credit_reason} for n in notes],
        "findings": found, "recalculated_on": review.as_of.isoformat() if review else None,
        "reimbursements": [_reimbursement_view(p, {inv.id: inv.invoice_number}) for p in paid if p.invoice_id == inv.id],
    }


async def household_file(session: AsyncSession, firm_id: uuid.UUID, household_id, financial_year=None) -> dict:
    """A household's bills of one financial year, each with whether its assets are evidenced."""
    firm = await _firm(session, firm_id)
    household = await session.get(Household, _uuid(household_id, "household"))
    if household is None or household.firm_id != firm_id:
        raise FeeReviewError("That household is not in this firm.")
    year = year_for(firm, financial_year)
    rows = (await session.execute(select(Invoice).where(
        Invoice.firm_id == firm_id, Invoice.household_id == household.id, Invoice.status.in_(fee_cap.BILLED),
        Invoice.period_end >= year["start"], Invoice.period_end <= year["end"])
        .order_by(Invoice.period_start, Invoice.mandate_name, Invoice.invoice_number))).scalars().all()
    snaps = await fee_file.snapshots(session, firm_id, [i.id for i in rows])
    bills = []
    for i in rows:
        evidence = fee_file.evidence(snaps.get(i.id), i) if i.kind == "invoice" else None
        snap = snaps.get(i.id)
        bills.append({"invoice_id": str(i.id), "number": i.invoice_number, "kind": i.kind, "status": i.status, "mandate_name": i.mandate_name,
                      "from": i.period_start.isoformat(), "to": i.period_end.isoformat(), "amount": float(i.amount), "currency": i.currency,
                      "assets_state": evidence["state"] if evidence else None, "assets_why": evidence["why"] if evidence else [],
                      "basis_date": snap.basis_date.isoformat() if snap else None,
                      "securities": float(snap.securities) if snap else None, "cash": float(snap.cash) if snap else None})
    return {"scope": "household", "household_id": str(household.id), "household_name": household.name, "year": year["label"], "bills": bills,
            "second_opinions": await second_opinions(session, firm_id, household.id)}

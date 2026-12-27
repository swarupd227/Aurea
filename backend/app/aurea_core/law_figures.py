"""Figures fixed in law, each with where it comes from and the date it was taken (B-120).

A figure the platform does not hold on a client's file - an exemption, a band, a date a rule starts - is a fact about
the law, and the law moves. So every one used by the regulatory countdown, the tax engines and the estate agent lives
here, once, with its source and the day it was read from that source, and the window it applies to. Nothing reads a
figure without being able to say where it came from; one whose window has closed reports itself as expired rather than
being used as if it were current; and a date that has passed is in force, not a countdown at zero.

A figure that is set year by year (the US exclusions) keeps one version per year under the same key, and is read with
the firm's today (`firm_time.today`), which picks the version in force. Reading one of those without a date is refused,
so a new year can never silently be answered with last year's figure.

Adding or updating a figure is a code change with its citation, as a rule is in aurea_core/rulebook.py. The figures
below were checked against their sources on 20 Nov 2026 (B-197); the deductions, Social Security's base
amounts and Medicare's IRMAA tiers on 22 Nov 2026 (B-190).
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date


@dataclass(frozen=True)
class LawFigure:
    key: str
    label: str
    # A number; None for a figure that is only a date; for unit "bands", a table of (upper bound, rate) with the top
    # band's bound None (it has none), read through bands().
    value: float | tuple[tuple[float | None, float], ...] | tuple[float, ...] | None
    # "USD", "GBP", "NZD", "INR", "rate", "date", "bands" (USD bounds) or "tiers" (USD bounds, then the monthly amounts
    # each tier adds, read through tiers())
    # or "rates" (the list of rates a person may be on, read through rates())
    unit: str
    source: str                 # the instrument or the official publication it was read from
    as_of: date                 # the day the figure was taken from that source
    applies_from: date | None = None
    applies_to: date | None = None   # last day it applies; None while no end is set in law

    def status(self, today: date) -> str:
        if self.applies_to is not None and today > self.applies_to:
            return "expired"
        if self.applies_from is not None and today < self.applies_from:
            return "upcoming"
        return "in_force"

    def view(self, today: date) -> dict:
        return {"key": self.key, "label": self.label, "value": self.value, "unit": self.unit, "source": self.source,
                "as_of": self.as_of.isoformat(),
                "applies_from": self.applies_from.isoformat() if self.applies_from else None,
                "applies_to": self.applies_to.isoformat() if self.applies_to else None,
                "status": self.status(today)}


ALL: tuple[LawFigure, ...] = (
    # ── United States ────────────────────────────────────────────────────────────────────────────────
    # The TCJA's higher exemption was due to fall back on 1 Jan 2026. It did not: P.L. 119-21 set the basic
    # exclusion amount at $15M a person from 2026, indexed after. The sunset this module used to count down to
    # is therefore an expired date, and the $7M "post-sunset" figure it used had no source at all.
    LawFigure("us_tcja_sunset", "TCJA exemption sunset (superseded)", None, "date",
              "Tax Cuts and Jobs Act 2017 (P.L. 115-97) §11061; superseded by P.L. 119-21 §70106",
              date(2025, 7, 4), applies_to=date(2025, 12, 31)),
    LawFigure("us_basic_exclusion", "Federal estate and gift basic exclusion, per person", 15_000_000, "USD",
              "P.L. 119-21 (4 Jul 2025) §70106, amending IRC §2010(c)(3); IRS Rev. Proc. 2025-32 §2.14", date(2025, 10, 9),
              applies_from=date(2026, 1, 1), applies_to=date(2026, 12, 31)),
    LawFigure("us_basic_exclusion", "Federal estate and gift basic exclusion, per person", 15_480_000, "USD",
              "IRS Rev. Proc. 2026-35 §3.44 (IR-2026-133, 5 Nov 2026), indexing P.L. 119-21 §70106", date(2026, 11, 5),
              applies_from=date(2027, 1, 1), applies_to=date(2027, 12, 31)),
    LawFigure("us_estate_tax_rate", "Federal estate tax top rate", 0.40, "rate", "IRC §2001(c)", date(2025, 7, 4)),
    # Ordinary income brackets, each band's upper bound of taxable income and its rate (IRC §1(j), indexed yearly).
    LawFigure("us_brackets_mfj", "Federal income tax brackets, married filing jointly",
              ((24_800, 0.10), (100_800, 0.12), (211_400, 0.22), (403_550, 0.24), (512_450, 0.32), (768_700, 0.35), (None, 0.37)),
              "bands", "IRS Rev. Proc. 2025-32 §4.01, Table 1 (2026)", date(2025, 10, 9),
              applies_from=date(2026, 1, 1), applies_to=date(2026, 12, 31)),
    LawFigure("us_brackets_mfj", "Federal income tax brackets, married filing jointly",
              ((25_600, 0.10), (104_050, 0.12), (218_250, 0.22), (416_650, 0.24), (529_100, 0.32), (793_650, 0.35), (None, 0.37)),
              "bands", "IRS Rev. Proc. 2026-35 §3.01, Table 1 (2027; IR-2026-133, 5 Nov 2026)", date(2026, 11, 5),
              applies_from=date(2027, 1, 1), applies_to=date(2027, 12, 31)),
    LawFigure("us_brackets_single", "Federal income tax brackets, single",
              ((12_400, 0.10), (50_400, 0.12), (105_700, 0.22), (201_775, 0.24), (256_225, 0.32), (640_600, 0.35), (None, 0.37)),
              "bands", "IRS Rev. Proc. 2025-32 §4.01, Table 3 (2026)", date(2025, 10, 9),
              applies_from=date(2026, 1, 1), applies_to=date(2026, 12, 31)),
    LawFigure("us_brackets_single", "Federal income tax brackets, single",
              ((12_800, 0.10), (52_025, 0.12), (109_125, 0.22), (208_325, 0.24), (264_550, 0.32), (661_375, 0.35), (None, 0.37)),
              "bands", "IRS Rev. Proc. 2026-35 §3.01, Table 3 (2027; IR-2026-133, 5 Nov 2026)", date(2026, 11, 5),
              applies_from=date(2027, 1, 1), applies_to=date(2027, 12, 31)),
    # The standard deduction and its additions, which turn income into taxable income (IRC §63; B-190).
    LawFigure("us_standard_deduction_mfj", "Standard deduction, married filing jointly", 32_200, "USD",
              "IRS Rev. Proc. 2025-32 §4.14(1) (2026)", date(2025, 10, 9), applies_from=date(2026, 1, 1), applies_to=date(2026, 12, 31)),
    LawFigure("us_standard_deduction_mfj", "Standard deduction, married filing jointly", 33_200, "USD",
              "IRS Rev. Proc. 2026-35 §3.15(1) (2027; IR-2026-133, 5 Nov 2026)", date(2026, 11, 5),
              applies_from=date(2027, 1, 1), applies_to=date(2027, 12, 31)),
    LawFigure("us_standard_deduction_single", "Standard deduction, single", 16_100, "USD",
              "IRS Rev. Proc. 2025-32 §4.14(1) (2026)", date(2025, 10, 9), applies_from=date(2026, 1, 1), applies_to=date(2026, 12, 31)),
    LawFigure("us_standard_deduction_single", "Standard deduction, single", 16_600, "USD",
              "IRS Rev. Proc. 2026-35 §3.15(1) (2027; IR-2026-133, 5 Nov 2026)", date(2026, 11, 5),
              applies_from=date(2027, 1, 1), applies_to=date(2027, 12, 31)),
    LawFigure("us_aged_addition_married", "Additional standard deduction at 65 or over, married, per person", 1_650, "USD",
              "IRS Rev. Proc. 2025-32 §4.14(3), IRC §63(f) (2026)", date(2025, 10, 9),
              applies_from=date(2026, 1, 1), applies_to=date(2026, 12, 31)),
    LawFigure("us_aged_addition_married", "Additional standard deduction at 65 or over, married, per person", 1_700, "USD",
              "IRS Rev. Proc. 2026-35 §3.15(3), IRC §63(f) (2027)", date(2026, 11, 5),
              applies_from=date(2027, 1, 1), applies_to=date(2027, 12, 31)),
    LawFigure("us_aged_addition_unmarried", "Additional standard deduction at 65 or over, unmarried", 2_050, "USD",
              "IRS Rev. Proc. 2025-32 §4.14(3), IRC §63(f) (2026)", date(2025, 10, 9),
              applies_from=date(2026, 1, 1), applies_to=date(2026, 12, 31)),
    LawFigure("us_aged_addition_unmarried", "Additional standard deduction at 65 or over, unmarried", 2_100, "USD",
              "IRS Rev. Proc. 2026-35 §3.15(3), IRC §63(f) (2027)", date(2026, 11, 5),
              applies_from=date(2027, 1, 1), applies_to=date(2027, 12, 31)),
    # The deduction for seniors: $6,000 for each person 65 or over, 2025 to 2028 only, less 6% of modified AGI over the
    # line. The line is not indexed. It ends with 2028, so a year after reads it as expired and adds nothing.
    LawFigure("us_senior_deduction", "Deduction for seniors, per person 65 or over", 6_000, "USD",
              "P.L. 119-21 §70103, IRC §151(d)(5)(C) (IRS: One Big Beautiful Bill Act, tax deductions for working Americans "
              "and seniors)", date(2025, 7, 4), applies_from=date(2025, 1, 1), applies_to=date(2028, 12, 31)),
    LawFigure("us_senior_deduction_line_mfj", "Deduction for seniors: reduced above this modified AGI, joint return", 150_000, "USD",
              "P.L. 119-21 §70103, IRC §151(d)(5)(C)(ii)", date(2025, 7, 4), applies_from=date(2025, 1, 1), applies_to=date(2028, 12, 31)),
    LawFigure("us_senior_deduction_line_single", "Deduction for seniors: reduced above this modified AGI, other returns", 75_000, "USD",
              "P.L. 119-21 §70103, IRC §151(d)(5)(C)(ii)", date(2025, 7, 4), applies_from=date(2025, 1, 1), applies_to=date(2028, 12, 31)),
    LawFigure("us_senior_deduction_taper", "Deduction for seniors: reduced by this share of modified AGI over the line", 0.06, "rate",
              "P.L. 119-21 §70103, IRC §151(d)(5)(C)(ii)", date(2025, 7, 4), applies_from=date(2025, 1, 1), applies_to=date(2028, 12, 31)),
    # How much of a Social Security benefit is taxed (IRC §86): the base amounts are fixed in the statute, not indexed.
    LawFigure("us_ss_base_mfj", "Social Security taxed above this provisional income, joint return (base amount)", 32_000, "USD",
              "IRC §86(c)(1)(B)", date(1993, 8, 10)),
    LawFigure("us_ss_adjusted_base_mfj", "Social Security taxed at up to 85% above this, joint return (adjusted base amount)", 44_000, "USD",
              "IRC §86(c)(2)(B), added by OBRA 1993 §13215", date(1993, 8, 10)),
    LawFigure("us_ss_base_single", "Social Security taxed above this provisional income, single (base amount)", 25_000, "USD",
              "IRC §86(c)(1)(A)", date(1993, 8, 10)),
    LawFigure("us_ss_adjusted_base_single", "Social Security taxed at up to 85% above this, single (adjusted base amount)", 34_000, "USD",
              "IRC §86(c)(2)(A), added by OBRA 1993 §13215", date(1993, 8, 10)),
    # Long-term capital gains and qualified dividends: 0% to the first line of taxable income, 15% to the second, 20% above
    # (IRC §1(h), §1(j)(5); B-585). The net investment income tax adds 3.8% above a line the statute fixes, not indexed.
    LawFigure("us_ltcg_mfj", "Long-term capital gains rates, joint return", ((98_900, 0.0), (613_700, 0.15), (None, 0.20)), "bands",
              "IRS Rev. Proc. 2025-32 §4.03 (2026)", date(2025, 10, 9), applies_from=date(2026, 1, 1), applies_to=date(2026, 12, 31)),
    LawFigure("us_ltcg_mfj", "Long-term capital gains rates, joint return", ((102_100, 0.0), (633_600, 0.15), (None, 0.20)), "bands",
              "IRS Rev. Proc. 2026-35 §3.03 (2027)", date(2026, 11, 5), applies_from=date(2027, 1, 1), applies_to=date(2027, 12, 31)),
    LawFigure("us_ltcg_single", "Long-term capital gains rates, single", ((49_450, 0.0), (545_500, 0.15), (None, 0.20)), "bands",
              "IRS Rev. Proc. 2025-32 §4.03 (2026)", date(2025, 10, 9), applies_from=date(2026, 1, 1), applies_to=date(2026, 12, 31)),
    LawFigure("us_ltcg_single", "Long-term capital gains rates, single", ((51_050, 0.0), (563_200, 0.15), (None, 0.20)), "bands",
              "IRS Rev. Proc. 2026-35 §3.03 (2027)", date(2026, 11, 5), applies_from=date(2027, 1, 1), applies_to=date(2027, 12, 31)),
    LawFigure("us_niit_rate", "Net investment income tax", 0.038, "rate", "IRC §1411(a)", date(2010, 3, 30)),
    LawFigure("us_niit_line_mfj", "Net investment income tax above this modified AGI, joint return", 250_000, "USD", "IRC §1411(b), not indexed", date(2010, 3, 30)),
    LawFigure("us_niit_line_single", "Net investment income tax above this modified AGI, single", 200_000, "USD", "IRC §1411(b), not indexed", date(2010, 3, 30)),
    LawFigure("us_capital_loss_limit", "Net capital loss deductible against other income a year", 3_000, "USD", "IRC §1211(b)(1)", date(1978, 11, 6)),
    # Giving (B-192). A qualified charitable distribution from an IRA, once the owner has reached 70 and a half, is kept
    # out of income up to a yearly limit, indexed; a one-time gift to a split-interest entity sits inside it.
    LawFigure("us_qcd_age", "Qualified charitable distribution: the IRA owner has reached this age", 70.5, "age",
              "IRC §408(d)(8)(B)(ii)", date(2006, 8, 17)),
    LawFigure("us_qcd_limit", "Qualified charitable distributions kept out of income, a year per IRA owner", 111_000, "USD",
              "IRS Notice 2025-67 (IR-2025-111, 13 Nov 2025), IRC §408(d)(8)(A)", date(2025, 11, 13),
              applies_from=date(2026, 1, 1), applies_to=date(2026, 12, 31)),
    LawFigure("us_qcd_limit", "Qualified charitable distributions kept out of income, a year per IRA owner", 114_000, "USD",
              "IRS Notice 2026-66 (IR-2026-136, 12 Nov 2026), IRC §408(d)(8)(A)", date(2026, 11, 12),
              applies_from=date(2027, 1, 1), applies_to=date(2027, 12, 31)),
    LawFigure("us_qcd_split_interest", "One-time QCD to a split-interest entity (inside the yearly limit)", 55_000, "USD",
              "IRS Notice 2025-67 (IR-2025-111, 13 Nov 2025), IRC §408(d)(8)(F)", date(2025, 11, 13),
              applies_from=date(2026, 1, 1), applies_to=date(2026, 12, 31)),
    LawFigure("us_qcd_split_interest", "One-time QCD to a split-interest entity (inside the yearly limit)", 57_000, "USD",
              "IRS Notice 2026-66 (IR-2026-136, 12 Nov 2026), IRC §408(d)(8)(F)", date(2026, 11, 12),
              applies_from=date(2027, 1, 1), applies_to=date(2027, 12, 31)),
    # From 2026: a deduction for cash gifts by those who do not itemize (not to a donor-advised fund), a floor of 0.5% of
    # AGI under what an itemizer deducts, and an itemized deduction worth at most 35% to the top bracket.
    LawFigure("us_nonitemizer_charity_mfj", "Cash gifts deducted without itemizing, joint return (not to a donor-advised fund)",
              2_000, "USD", "P.L. 119-21 §70424 (IRS: permanent charitable contribution deduction for taxpayers who do not itemize)",
              date(2025, 7, 4), applies_from=date(2026, 1, 1)),
    LawFigure("us_nonitemizer_charity_single", "Cash gifts deducted without itemizing, other returns (not to a donor-advised fund)",
              1_000, "USD", "P.L. 119-21 §70424 (IRS: permanent charitable contribution deduction for taxpayers who do not itemize)",
              date(2025, 7, 4), applies_from=date(2026, 1, 1)),
    LawFigure("us_charity_floor", "Itemized charitable gifts deductible only above this share of AGI", 0.005, "rate",
              "P.L. 119-21 §70425 (IRS Publication 505, 2026)", date(2025, 7, 4), applies_from=date(2026, 1, 1)),
    LawFigure("us_itemized_value_cap", "Itemized deductions worth at most this rate to the top bracket", 0.35, "rate",
              "P.L. 119-21 §70111, IRC §68 (the 2/37 reduction)", date(2025, 7, 4), applies_from=date(2026, 1, 1)),
    LawFigure("us_charity_cash_limit", "Cash gifts to a public charity or donor-advised fund deductible up to this share of AGI",
              0.60, "rate", "IRC §170(b)(1)(G), made permanent by P.L. 119-21", date(2025, 7, 4)),
    LawFigure("us_charity_stock_limit", "Long-held appreciated stock given to a public charity deductible up to this share of AGI",
              0.30, "rate", "IRC §170(b)(1)(C)", date(2025, 7, 4)),
    # Medicare Part B's standard monthly premium, by year (B-191). What the firm states for healthcare on Medicare is
    # beyond it.
    LawFigure("us_part_b_premium", "Medicare Part B standard monthly premium", 202.90, "USD",
              "CMS fact sheet, 2026 Medicare Parts A & B Premiums and Deductibles (14 Nov 2025)", date(2025, 11, 14),
              applies_from=date(2026, 1, 1), applies_to=date(2026, 12, 31)),
    LawFigure("us_part_b_premium", "Medicare Part B standard monthly premium", 209.40, "USD",
              "CMS fact sheet, 2027 Medicare Parts A & B Premiums and Deductibles (17 Nov 2026)", date(2026, 11, 17),
              applies_from=date(2027, 1, 1), applies_to=date(2027, 12, 31)),
    # Medicare's income-related monthly adjustment (IRMAA), by premium year: each tier's upper bound of modified AGI from
    # the tax return two years before, then the monthly Part B and Part D amounts it adds per person. A bound is "at or
    # below", except the last finite one, which is "below" (the top tier starts at it).
    LawFigure("us_irmaa_mfj", "Medicare IRMAA tiers, joint return (premium year)",
              ((218_000, 0.0, 0.0), (274_000, 81.20, 14.50), (342_000, 202.90, 37.50), (410_000, 324.60, 60.40),
               (750_000, 446.30, 83.30), (None, 487.00, 91.00)),
              "tiers", "CMS fact sheet, 2026 Medicare Parts A & B Premiums and Deductibles (14 Nov 2025); 42 CFR 418.2115",
              date(2025, 11, 14), applies_from=date(2026, 1, 1), applies_to=date(2026, 12, 31)),
    LawFigure("us_irmaa_mfj", "Medicare IRMAA tiers, joint return (premium year)",
              ((224_000, 0.0, 0.0), (282_000, 83.70, 15.40), (354_000, 209.40, 39.70), (424_000, 335.00, 64.00),
               (750_000, 460.60, 88.30), (None, 502.40, 96.40)),
              "tiers", "CMS fact sheet, 2027 Medicare Parts A & B Premiums and Deductibles (17 Nov 2026); 42 CFR 418.2115",
              date(2026, 11, 17), applies_from=date(2027, 1, 1), applies_to=date(2027, 12, 31)),
    LawFigure("us_irmaa_single", "Medicare IRMAA tiers, individual return (premium year)",
              ((109_000, 0.0, 0.0), (137_000, 81.20, 14.50), (171_000, 202.90, 37.50), (205_000, 324.60, 60.40),
               (500_000, 446.30, 83.30), (None, 487.00, 91.00)),
              "tiers", "CMS fact sheet, 2026 Medicare Parts A & B Premiums and Deductibles (14 Nov 2025); 42 CFR 418.2115",
              date(2025, 11, 14), applies_from=date(2026, 1, 1), applies_to=date(2026, 12, 31)),
    LawFigure("us_irmaa_single", "Medicare IRMAA tiers, individual return (premium year)",
              ((112_000, 0.0, 0.0), (141_000, 83.70, 15.40), (177_000, 209.40, 39.70), (212_000, 335.00, 64.00),
               (500_000, 460.60, 88.30), (None, 502.40, 96.40)),
              "tiers", "CMS fact sheet, 2027 Medicare Parts A & B Premiums and Deductibles (17 Nov 2026); 42 CFR 418.2115",
              date(2026, 11, 17), applies_from=date(2027, 1, 1), applies_to=date(2027, 12, 31)),
    LawFigure("us_annual_gift_exclusion", "Annual gift exclusion, per donor per recipient", 19_000, "USD",
              "IRS Rev. Proc. 2025-32 §4.42(1) (2026 inflation adjustments)", date(2025, 10, 9),
              applies_from=date(2026, 1, 1), applies_to=date(2026, 12, 31)),
    LawFigure("us_annual_gift_exclusion", "Annual gift exclusion, per donor per recipient", 20_000, "USD",
              "IRS Rev. Proc. 2026-35 §3.46(1) (2027 inflation adjustments; IR-2026-133, 5 Nov 2026)", date(2026, 11, 5),
              applies_from=date(2027, 1, 1), applies_to=date(2027, 12, 31)),
    # ── United Kingdom ───────────────────────────────────────────────────────────────────────────────
    # Autumn Budget 2025 (26 Nov 2025) extended the freeze of both nil-rate bands and the taper by a year, to 5 Apr 2031.
    LawFigure("uk_nrb", "IHT nil-rate band, per person", 325_000, "GBP",
              "IHTA 1984 Sch 1; frozen to 5 Apr 2031 (HMRC policy paper 'Inheritance Tax thresholds', 26 Nov 2025; "
              "Finance Act 2026)", date(2025, 11, 26), applies_to=date(2031, 4, 5)),
    LawFigure("uk_rnrb", "IHT residence nil-rate band, per person", 175_000, "GBP",
              "IHTA 1984 s 8D; frozen to 5 Apr 2031 (HMRC policy paper 'Inheritance Tax thresholds', 26 Nov 2025; "
              "Finance Act 2026)", date(2025, 11, 26), applies_to=date(2031, 4, 5)),
    LawFigure("uk_rnrb_taper", "RNRB taper threshold (£1 per £2 above)", 2_000_000, "GBP",
              "IHTA 1984 s 8D(5); frozen to 5 Apr 2031 (HMRC policy paper 'Inheritance Tax thresholds', 26 Nov 2025; "
              "Finance Act 2026)", date(2025, 11, 26), applies_to=date(2031, 4, 5)),
    LawFigure("uk_iht_rate", "IHT rate", 0.40, "rate", "IHTA 1984 Sch 1", date(2024, 10, 30)),
    LawFigure("uk_pension_iht", "Unused pension funds enter the IHT estate", None, "date",
              "Finance Act 2026 (HMRC 'Inheritance Tax on pensions' technical note 2, 27 Aug 2026): deaths on or after "
              "6 Apr 2027", date(2026, 8, 27), applies_from=date(2027, 4, 6)),
    # Announced at £1M in the Autumn Budget 2024; raised to £2.5M on 23 Dec 2025 before it was enacted.
    LawFigure("uk_bpr_apr_cap", "BPR/APR 100% relief allowance, per person (unused part transfers to a spouse or civil partner)",
              2_500_000, "GBP",
              "IHTA 1984 ss 124D-124E, inserted by Finance Act 2026 Sch 12 (HMRC manual IHTM25520); fixed to 5 Apr 2031",
              date(2026, 4, 7), applies_from=date(2026, 4, 6), applies_to=date(2031, 4, 5)),
    # ── New Zealand ──────────────────────────────────────────────────────────────────────────────────
    LawFigure("nz_ks_govt_rate", "KiwiSaver government contribution per $1 contributed", 0.25, "rate",
              "Income Tax Act 2007 s MK 4, as amended by the Taxation (Budget Measures) Act 2025 (2025 No 26): from 1 Jul 2025",
              date(2025, 5, 29), applies_from=date(2025, 7, 1)),
    LawFigure("nz_ks_govt_max", "KiwiSaver government contribution, yearly maximum", 260.72, "NZD",
              "Income Tax Act 2007 s MK 4, as amended by the Taxation (Budget Measures) Act 2025 (2025 No 26): from 1 Jul 2025",
              date(2025, 5, 29), applies_from=date(2025, 7, 1)),
    LawFigure("nz_ks_govt_income_limit", "KiwiSaver government contribution: none for taxable income above this", 180_000, "NZD",
              "Income Tax Act 2007 ss MK 1-MK 3, as amended by the Taxation (Budget Measures) Act 2025 (2025 No 26): "
              "from 1 Jul 2025", date(2025, 5, 29), applies_from=date(2025, 7, 1)),
    # New Zealand figures read on 26 Dec 2026 for the market alignment (reports/NZ, B-700 to B-720). Each was read on
    # the Inland Revenue, legislation.govt.nz or agency page named; where the source is an Inland Revenue guide and the
    # Act's own section was not opened, the source says "section not read". Only figures something reads are here.
    LawFigure("nz_code_conduct_v2_start", "Code of Professional Conduct for Financial Advice Services, version 2: in force from",
              None, "date",
              "Code of Professional Conduct for Financial Advice Services 2025, version 2, inside cover (approved 20 Aug 2025; "
              "financialadvicecode.govt.nz)", date(2026, 12, 26), applies_from=date(2025, 11, 1)),
    # Bright-line: one 2-year period for all residential land with a bright-line end date on or after 1 Jul 2024. It
    # starts when title is registered and ends when the sale agreement is entered into.
    LawFigure("nz_bright_line_years", "Bright-line period for residential land, from title registration to the sale agreement",
              2, "years",
              "Inland Revenue IR1229 'Bright-line property tax' (March 2026) and 'The bright-line property rule' page; Income Tax "
              "Act 2007 s CB 6A (section not read)", date(2026, 12, 26), applies_from=date(2024, 7, 1)),
    LawFigure("nz_bright_line_start", "Bright-line: the 2-year period applies to a sale with an end date on or after", None, "date",
              "Inland Revenue IR1229 (March 2026); Income Tax Act 2007 s CB 6A (section not read)", date(2026, 12, 26),
              applies_from=date(2024, 7, 1)),
    LawFigure("nz_bright_line_main_home_share",
              "Bright-line main home exclusion: more than this share of the land area, and of the bright-line period", 0.50, "rate",
              "Inland Revenue IR1229 (March 2026); Income Tax Act 2007 s CB 16A (section not read)", date(2026, 12, 26),
              applies_from=date(2024, 7, 1)),
    # KiwiSaver member rates. 3% left the list on 1 Apr 2026 and is available only as a temporary reduction.
    LawFigure("nz_ks_member_rates", "KiwiSaver member contribution rates a member may choose", (0.035, 0.04, 0.06, 0.08, 0.10), "rates",
              "Inland Revenue 'Employee contributions to KiwiSaver accounts' (1 Apr 2026), 'Employer contributions' (28 Jul 2026) "
              "and KS12 (April 2026); KiwiSaver Act 2006 s 64 (section not read)", date(2026, 12, 26), applies_from=date(2026, 4, 1)),
    LawFigure("nz_ks_default_rate", "KiwiSaver default member and compulsory employer contribution rate", 0.035, "rate",
              "Inland Revenue 'KiwiSaver changes' page (8 Apr 2026); Taxation (Budget Measures) Act 2025", date(2026, 12, 26),
              applies_from=date(2026, 4, 1), applies_to=date(2028, 3, 31)),
    LawFigure("nz_ks_default_rate", "KiwiSaver default member and compulsory employer contribution rate", 0.04, "rate",
              "Inland Revenue 'KiwiSaver changes' page (8 Apr 2026); Taxation (Budget Measures) Act 2025", date(2026, 12, 26),
              applies_from=date(2028, 4, 1)),
    LawFigure("nz_ks_temp_reduction_rate",
              "KiwiSaver temporary rate reduction: granted by Inland Revenue for 3 to 12 months, then back to the default", 0.03, "rate",
              "Inland Revenue 'KiwiSaver changes' page (8 Apr 2026)", date(2026, 12, 26), applies_from=date(2026, 4, 1)),
    LawFigure("nz_ks_first_home_years", "KiwiSaver first home withdrawal: years of membership before it is available", 3, "years",
              "Inland Revenue 'KiwiSaver benefits' and 'Getting my KiwiSaver savings early' pages; KiwiSaver Act 2006 sch 1 cl 8 "
              "(section not read)", date(2026, 12, 26)),
    # Prescribed investor rates. 28% is what a PIE applies when the investor gives no rate or IRD number; it is not a
    # person's rate, which is worked from their income in the two prior years.
    LawFigure("nz_pir_rates", "Prescribed investor rates for a New Zealand resident individual", (0.105, 0.175, 0.28), "rates",
              "Inland Revenue IR861 'Prescribed investor rate' (March 2026); Income Tax Act 2007 sch 6 (schedule not read)",
              date(2026, 12, 26)),
    LawFigure("nz_pir_default", "Prescribed investor rate a PIE applies when the investor gives no rate or IRD number", 0.28, "rate",
              "Inland Revenue IR861 (March 2026); Income Tax Act 2007 sch 6 (schedule not read)", date(2026, 12, 26)),
    # An IRD number, for validation only (aurea_core/ird_number.py). The upper limit rose from 150,000,000.
    LawFigure("nz_ird_number_min", "IRD number: invalid below", 10_000_000, "number",
              "Inland Revenue 'Investment Income Reporting File Upload Specification' V1.6 (February 2026) s 4.3 step 1",
              date(2026, 12, 26)),
    LawFigure("nz_ird_number_max", "IRD number: invalid above", 200_000_000, "number",
              "Inland Revenue 'Investment Income Reporting File Upload Specification' V1.6 (February 2026) s 4.3 step 1; Inland "
              "Revenue news 'Increase to IRD number validation upper limit' (10 Feb 2026)", date(2026, 12, 26)),
    # AML/CFT. A suspicious activity report goes to the Commissioner of Police as soon as practicable, and this is the
    # outer limit; a prescribed transaction report is due within its own days of the transaction.
    LawFigure("nz_aml_sar_days", "Suspicious activity report: as soon as practicable, and no later than this many working days "
              "after forming the suspicion", 3, "working days",
              "Anti-Money Laundering and Countering Financing of Terrorism Act 2009 s 40(1) (version as at 1 Jul 2026)",
              date(2026, 12, 26)),
    LawFigure("nz_aml_ptr_cash_threshold", "Prescribed transaction: a domestic physical cash transaction equal to or above", 10_000, "NZD",
              "Anti-Money Laundering and Countering Financing of Terrorism (Prescribed Transactions Reporting) Regulations 2016 "
              "reg 6(b) (version as at 1 Jun 2024)", date(2026, 12, 26)),
    LawFigure("nz_aml_ptr_wire_threshold", "Prescribed transaction: an international wire transfer equal to or above", 1_000, "NZD",
              "Anti-Money Laundering and Countering Financing of Terrorism (Prescribed Transactions Reporting) Regulations 2016 "
              "reg 6(a) (version as at 1 Jun 2024)", date(2026, 12, 26)),
    LawFigure("nz_aml_ptr_days", "Prescribed transaction report: as soon as practicable, and no later than this many working days "
              "after the transaction", 20, "working days",
              "Anti-Money Laundering and Countering Financing of Terrorism Act 2009 s 48A(1) (version as at 1 Jul 2026)",
              date(2026, 12, 26)),
    LawFigure("nz_aml_single_supervisor_start", "The Department of Internal Affairs is the sole AML/CFT supervisor from", None, "date",
              "Anti-Money Laundering and Countering Financing of Terrorism Act 2009 s 5(1) (version as at 1 Jul 2026; s 130 "
              "repealed); Department of Internal Affairs release 'New Era for AML/CFT regulation' (1 Jul 2026)",
              date(2026, 12, 26), applies_from=date(2026, 7, 1)),
    # New Zealand licensing, conduct and supervision (reports/NZ research 1, read 26 Dec 2026; B-725 to B-730). The FMC Act
    # was read on legislation.govt.nz in its version as at 2 Nov 2026 and the FMC Regulations as at 1 Jul 2026. The FMA's
    # own site could not be opened, so what rests on it says "FMA excerpt, page not opened" and waits for a person to
    # read the page. None of these is a figure the platform applies to money: each is the provision a control names.
    LawFigure("nz_fmc_licensed_services", "Market services that need a licence: a financial advice service for retail clients, "
              "and a discretionary investment management service for retail investors", None, "rule",
              "Financial Markets Conduct Act 2013 ss 388(b), (c), 389(2), (3) (version as at 2 Nov 2026; read on the page)",
              date(2026, 12, 26)),
    LawFigure("nz_fmc_who_may_advise", "Who may give regulated financial advice to a retail client for a provider: a financial "
              "adviser or a nominated representative it engages, or the provider itself", None, "rule",
              "Financial Markets Conduct Act 2013 s 431F(1) (version as at 2 Nov 2026; read on the page)", date(2026, 12, 26)),
    LawFigure("nz_fmc_dims_meaning", "A discretionary investment management service: deciding which financial products to buy "
              "or sell for an investor under an authority to manage their holdings. A right to be consulted or to countermand "
              "does not change it", None, "rule",
              "Financial Markets Conduct Act 2013 s 432A(1), (2) (version as at 2 Nov 2026; read on the page). Where advice with "
              "execution ends and a DIMS begins is a question for counsel (research 1, lawyer question 3)", date(2026, 12, 26)),
    LawFigure("nz_fap_licence_classes", "Financial advice provider licence classes: 1 a sole adviser business; 2 any number of "
              "financial advisers and no nominated representatives; 3 nominated representatives as well", None, "rule",
              "FMA 'Classes of financial advice service for full FAP licences' (November 2020): FMA excerpt, page not opened",
              date(2026, 12, 26)),
    LawFigure("nz_dims_client_agreement", "DIMS client agreement: in writing and enforceable, entered into at or before the "
              "investment authority is granted", None, "rule",
              "Financial Markets Conduct Act 2013 ss 430, 431 (as at 2 Nov 2026); Financial Markets Conduct Regulations 2014 "
              "reg 226(1) (as at 1 Jul 2026); read on the page", date(2026, 12, 26)),
    LawFigure("nz_dims_investment_authority", "DIMS investment authority: written, covering the nature or type of investments "
              "and the limits on the proportion of each asset type; if there are no limits, or they can change without the "
              "investor's written consent, it must say so", None, "rule",
              "Financial Markets Conduct Act 2013 s 437(1)-(3) (version as at 2 Nov 2026; read on the page)", date(2026, 12, 26)),
    LawFigure("nz_dims_investment_proposal", "DIMS investment proposal: in writing to each retail investor at or before the "
              "investment authority is granted", None, "rule",
              "Financial Markets Conduct Regulations 2014 reg 206 (version as at 1 Jul 2026; read on the page)", date(2026, 12, 26)),
    LawFigure("nz_dims_service_disclosure", "DIMS service disclosure statement", None, "rule",
              "Financial Markets Conduct Regulations 2014 regs 204-206 (version as at 1 Jul 2026; read on the page as one "
              "finding with the investment proposal: when the statement itself must be given was not read)", date(2026, 12, 26)),
    LawFigure("nz_dims_custody", "DIMS custody: investor money and property held by a body corporate other than the licensee; "
              "an associated person only if the licence's conditions permit", None, "rule",
              "Financial Markets Conduct Act 2013 s 445(1)-(3) (version as at 2 Nov 2026; read on the page)", date(2026, 12, 26)),
    LawFigure("nz_dims_limit_break_days", "DIMS limit break: reported to the FMA as soon as practicable if not corrected within "
              "this many working days of the licensee becoming aware of it", 5, "working days",
              "Financial Markets Conduct Act 2013 s 438 (as at 2 Nov 2026); Financial Markets Conduct Regulations 2014 reg 230 "
              "(as at 1 Jul 2026); read on the page. The definition of working day these use was not read (B-785)",
              date(2026, 12, 26)),
    LawFigure("nz_dims_limit_report_days", "DIMS limit break report to the FMA, saying whether any limit break occurred: within "
              "this many working days after each quarter", 10, "working days",
              "Financial Markets Conduct Regulations 2014 reg 231 (version as at 1 Jul 2026; read on the page). Which quarters "
              "the regulation means, and its working day, were not read (B-785)", date(2026, 12, 26)),
    LawFigure("nz_nominated_representative", "Nominated representative: an individual a provider nominates, who is not a "
              "financial adviser; the provider keeps an up-to-date record with the name, interposed persons, the day the "
              "nomination takes effect, any expiry date and the day it expired", None, "rule",
              "Financial Markets Conduct Act 2013 s 431T(1), (2), (5) (as at 2 Nov 2026); Financial Markets Conduct Regulations "
              "2014 reg 229M (as at 1 Jul 2026); read on the page", date(2026, 12, 26)),
    LawFigure("nz_nominated_representative_scope", "A provider must limit the nature and scope of the advice its nominated "
              "representatives give", None, "rule",
              "Financial Markets Conduct Act 2013 s 431R (version as at 2 Nov 2026; read on the page)", date(2026, 12, 26)),
    LawFigure("nz_holding_out", "Nobody holds out as a provider, a financial adviser or a nominated representative, or as able "
              "to give a kind of advice, where that is not the case", None, "rule",
              "Financial Markets Conduct Act 2013 ss 391, 431G (version as at 2 Nov 2026; read on the page)", date(2026, 12, 26)),
    # New Zealand due diligence on who stands behind an account (B-751): what the document matrix asks for a company,
    # a trust and a person acting for the customer. Each was read on the page; what a document must be is not in them.
    LawFigure("nz_aml_cdd_parties", "Due diligence is done on the customer, any beneficial owner of the customer and any "
              "person acting on behalf of the customer", None, "rule",
              "Anti-Money Laundering and Countering Financing of Terrorism Act 2009 s 11(1) (version as at 1 Jul 2026; read on "
              "the page)", date(2026, 12, 26)),
    LawFigure("nz_aml_cdd_information", "Standard due diligence obtains the person's full name, date of birth, relationship "
              "to the customer if not the customer, and address or registered office", None, "rule",
              "Anti-Money Laundering and Countering Financing of Terrorism Act 2009 s 15 (version as at 1 Jul 2026; read on the "
              "page)", date(2026, 12, 26)),
    LawFigure("nz_aml_company_information", "A company or other legal person: its legal form and proof of existence, its "
              "ownership and control structure, the powers that bind it, and any nominee director, nominee shareholder or "
              "nominee general partner", None, "rule",
              "Anti-Money Laundering and Countering Financing of Terrorism (Requirements and Compliance) Regulations 2011 "
              "reg 11 (in force 1 June 2024; version as at 19 May 2026; read on the page)", date(2026, 12, 26)),
    LawFigure("nz_aml_trust_information", "A trust or other legal arrangement: its legal form and proof of existence, its "
              "ownership and control structure, the powers that bind it, and its settlor(s) and protector(s)", None, "rule",
              "Anti-Money Laundering and Countering Financing of Terrorism (Requirements and Compliance) Regulations 2011 "
              "reg 11A (in force 1 June 2024; version as at 19 May 2026; read on the page)", date(2026, 12, 26)),
    LawFigure("nz_aml_trust_beneficiaries", "A trust's beneficiaries: the name and date of birth of each, or for a "
              "discretionary trust, a charitable trust or a trust with more than 10 beneficiaries a description of each "
              "class", None, "rule",
              "Anti-Money Laundering and Countering Financing of Terrorism Act 2009 s 23(2) (version as at 1 Jul 2026; read on "
              "the page)", date(2026, 12, 26)),
    # New Zealand: the registers, the calendar and privacy (B-735 to B-737, B-795, B-796, B-800, B-802). Taken from the
    # research of 26 Dec 2026 (reports/NZ), not re-read for this build. "read on the page" is a source the research
    # opened; "FMA excerpt, page not opened" is a figure it saw only in a search excerpt, so check it before relying on it.
    # -- complaints and the dispute resolution scheme (B-735) --
    LawFigure("nz_complaint_notice_days", "Complaint: the overview of the internal process and the dispute resolution scheme's "
              "name and contacts are given no later than this many working days after the complaint, unless resolved sooner",
              2, "working days",
              "Financial Markets Conduct Regulations 2014 reg 229F(1)-(3) (version as at 1 Jul 2026; read on the page). The "
              "definition of working day it uses was not read (B-785)", date(2026, 12, 26)),
    LawFigure("nz_complaint_meaning", "A complaint: an expression of dissatisfaction about the advice service where a response "
              "or resolution is expected, expressly or by implication", None, "rule",
              "Financial Markets Conduct Regulations 2014 reg 229F(4) (version as at 1 Jul 2026; read on the page)",
              date(2026, 12, 26)),
    LawFigure("nz_complaint_scheme_months", "Complaint: the client may go to the dispute resolution scheme if there is no final "
              "decision within the shorter of this many months and any period in the scheme's rules", 2, "months",
              "Financial Service Providers (Rules for Approved Dispute Resolution Schemes) Regulations 2024 (SL 2024/31) Sch 2 "
              "cl 1(3), (8) (in force 18 Jul 2024; read on the page). Each scheme's own period was not read", date(2026, 12, 26)),
    LawFigure("nz_complaint_deadline_notice_months", "Complaint: where the final decision is in writing with a deadline notice, "
              "the client has this many months to go to the scheme", 3, "months",
              "Financial Service Providers (Rules for Approved Dispute Resolution Schemes) Regulations 2024 Sch 2 cl 1(4) "
              "(in force 18 Jul 2024; read on the page)", date(2026, 12, 26)),
    LawFigure("nz_complaint_deadline_extension_months", "Complaint: the scheme may extend the deadline notice's period by up to "
              "this many months in exceptional circumstances", 9, "months",
              "Financial Service Providers (Rules for Approved Dispute Resolution Schemes) Regulations 2024 Sch 2 cl 1(5) "
              "(in force 18 Jul 2024; read on the page)", date(2026, 12, 26)),
    LawFigure("nz_complaint_long_stop_years", "Complaint: the scheme takes none made more than this many years after the person "
              "became, or should have become, aware of the facts", 6, "years",
              "Financial Service Providers (Rules for Approved Dispute Resolution Schemes) Regulations 2024 Sch 2 cl 1(7) "
              "(in force 18 Jul 2024; read on the page)", date(2026, 12, 26)),
    LawFigure("nz_scheme_cap_lump_sum", "Dispute resolution scheme: compensation as a lump sum, the higher of this and an amount "
              "both sides agree in writing, plus GST if any", 500_000, "NZD",
              "Financial Service Providers (Rules for Approved Dispute Resolution Schemes) Regulations 2024 Sch 2 cl 2(2)(b), (4) "
              "(in force 18 Jul 2024; read on the page)", date(2026, 12, 26)),
    LawFigure("nz_scheme_cap_weekly", "Dispute resolution scheme: compensation as regular payments, the highest of this a week, "
              "a weekly amount in the scheme's rules or an agreed amount, plus GST if any", 2_600, "NZD",
              "Financial Service Providers (Rules for Approved Dispute Resolution Schemes) Regulations 2024 Sch 2 cl 2(2)(a), (4) "
              "(in force 18 Jul 2024; read on the page). A scheme's own weekly amount was not read", date(2026, 12, 26)),
    LawFigure("nz_scheme_cap_special", "Dispute resolution scheme: special compensation for non-financial loss, stress, "
              "inconvenience or loss of opportunity, up to this plus GST", 10_000, "NZD",
              "Financial Service Providers (Rules for Approved Dispute Resolution Schemes) Regulations 2024 Sch 2 cl 2(2)(c) "
              "(in force 18 Jul 2024; read on the page)", date(2026, 12, 26)),
    LawFigure("nz_dispute_scheme_membership", "Every provider belongs to an approved dispute resolution scheme for its services "
              "to retail clients", None, "rule",
              "Financial Service Providers (Registration and Dispute Resolution) Act 2008 s 48(1) (version as at 1 Jul 2026; "
              "read on the page)", date(2026, 12, 26)),
    LawFigure("nz_dispute_schemes", "The approved dispute resolution schemes: Banking Ombudsman Scheme; Insurance & Financial "
              "Services Ombudsman Scheme; Financial Services Complaints; Financial Dispute Resolution Service", None, "rule",
              "IFSO Scheme release (11 Jul 2024) and MBIE's dispute resolution schemes page (22 May 2024), read on the page. "
              "Whether the list is unchanged since was not verified", date(2026, 12, 26)),
    LawFigure("nz_fspr_scheme_update_days", "FSPR: dispute resolution scheme details are added to the register within this many "
              "working days of registering or of being engaged by a financial advice provider", 10, "working days",
              "Financial Service Providers (Registration and Dispute Resolution) Act 2008 s 17 (version as at 1 Jul 2026) and "
              "the FSPR 'Preparing to register' page (2026); read on the page. The definition of working day was not read "
              "(B-785)", date(2026, 12, 26)),
    # -- the compliance calendar and the levies (B-736) --
    LawFigure("nz_fspr_annual_confirmation", "FSPR annual confirmation: every year by the due date, confirming the registered "
              "details and that the provider is not disqualified", None, "rule",
              "Financial Service Providers (Registration and Dispute Resolution) Act 2008 s 28 (version as at 1 Jul 2026; "
              "read on the page)", date(2026, 12, 26)),
    LawFigure("nz_fspr_filing_month", "FSPR annual confirmation: filed in the month chosen at registration, which cannot be "
              "December or January; none is due in the calendar year of registration", None, "rule",
              "FSPR 'Before filing your annual confirmation' page (no page date, footer 2026; read on the page). The day in "
              "the month it falls due was not read", date(2026, 12, 26)),
    LawFigure("nz_fspr_confirmation_fee", "FSPR annual confirmation fee, plus GST", 75, "NZD",
              "FSPR 'Schedule of fees and levies' page (last updated 21 Sep 2026; read on the page)", date(2026, 12, 26)),
    LawFigure("nz_fspr_criminal_check_fee", "FSPR criminal history check, each, plus GST", 11.30, "NZD",
              "FSPR 'Schedule of fees and levies' page (last updated 21 Sep 2026; read on the page)", date(2026, 12, 26)),
    LawFigure("nz_levy_fap_base", "FMA levy, financial advice provider (Class 6H): base, plus GST, paid with the annual "
              "confirmation", 340, "NZD",
              "FSPR 'Schedule of fees and levies' page, Class 6H (last updated 21 Sep 2026; read on the page)", date(2026, 12, 26)),
    LawFigure("nz_levy_fap_per_nominated_rep", "FMA levy, financial advice provider (Class 6H): for each nominated "
              "representative, plus GST", 300, "NZD",
              "FSPR 'Schedule of fees and levies' page, Class 6H (last updated 21 Sep 2026; read on the page)", date(2026, 12, 26)),
    LawFigure("nz_levy_fap_own_account", "FMA levy, a licensed financial advice provider giving advice on its own account "
              "(Class 6H), plus GST", 1_180, "NZD",
              "FSPR 'Schedule of fees and levies' page, Class 6H (last updated 21 Sep 2026; read on the page)", date(2026, 12, 26)),
    LawFigure("nz_levy_financial_adviser", "FMA levy, each financial adviser (Class 6G), plus GST", 400, "NZD",
              "FSPR 'Schedule of fees and levies' page, Class 6G (last updated 21 Sep 2026; read on the page)", date(2026, 12, 26)),
    LawFigure("nz_levy_dims_bands", "FMA levy, retail DIMS provider (Class 6A), by funds under management, lowest band first, "
              "plus GST: the first is up to $20 million and the last over $2 billion", (2_200, 4_000, 6_500, 11_800, 17_100, 30_000, 45_000, 90_000),
              "amounts",
              "FSPR 'Schedule of fees and levies' page, Class 6A (last updated 21 Sep 2026; read on the page). The bounds of the "
              "bands between the first and the last were not captured, so no firm's band is worked out", date(2026, 12, 26)),
    LawFigure("nz_levy_client_money", "FMA levy, client money or property service (Class 6B), plus GST", 3_600, "NZD",
              "FSPR 'Schedule of fees and levies' page, Class 6B (last updated 21 Sep 2026; read on the page)", date(2026, 12, 26)),
    LawFigure("nz_fap_regulatory_return", "Financial advice provider regulatory return: for 1 July to 30 June, due 30 September",
              None, "rule",
              "FMA 'FAP regulatory returns' page and standard condition 3 for full FAP licences: FMA excerpt, page not opened",
              date(2026, 12, 26)),
    LawFigure("nz_code_learning_yearly", "Code standard 9: each individual plans and completes learning at least annually, and an "
              "entity reviews its procedures, systems and expertise at least annually. It sets no hours and no day", None, "rule",
              "Code of Professional Conduct for Financial Advice Services 2025, version 2, Part 2 standard 9 (read on the page)",
              date(2026, 12, 26), applies_from=date(2025, 11, 1)),
    LawFigure("nz_dims_client_report_days", "DIMS client reports: quarterly, and the annual information after the disclosure "
              "year, each within this many working days", 20, "working days",
              "Financial Markets Conduct Regulations 2014 regs 210-212 (version as at 1 Jul 2026; read on the page). Which "
              "quarters and disclosure year they mean, and their working day, were not read (B-785)", date(2026, 12, 26)),
    LawFigure("nz_custodian_client_report_months", "Custodian's reports to clients: every this many months", 6, "months",
              "Financial Markets Conduct Regulations 2014 reg 229Q (version as at 1 Jul 2026; read on the page)", date(2026, 12, 26)),
    LawFigure("nz_custodian_assurance_months", "Custodian's assurance engagement: obtained from a qualified auditor within this "
              "many months after the relevant date each year", 4, "months",
              "Financial Markets Conduct Regulations 2014 reg 229U(2) (version as at 1 Jul 2026; read on the page). What the "
              "relevant date is was not read", date(2026, 12, 26)),
    LawFigure("nz_custodian_assurance_fma_days", "Custodian's assurance report: a copy to the FMA within this many working days",
              20, "working days",
              "Financial Markets Conduct Regulations 2014 reg 229U(4) (version as at 1 Jul 2026; read on the page). The "
              "definition of working day was not read (B-785)", date(2026, 12, 26)),
    # -- breaches, changes, technology incidents and outsourcing (B-737, B-802) --
    LawFigure("nz_fmc_contravention_report", "A licensee reports a material breach of a market services licensee obligation, or a "
              "material change of circumstances, to the FMA as soon as practicable. The Act gives no number of days", None, "rule",
              "Financial Markets Conduct Act 2013 s 412(1)-(3) (version as at 2 Nov 2026; read on the page)", date(2026, 12, 26)),
    LawFigure("nz_fmc_material_change_meaning", "A material change of circumstances: a change that adversely affects the "
              "licensee's capacity to perform the service effectively, or means a licensing requirement is no longer met",
              None, "rule",
              "Financial Markets Conduct Act 2013 s 410 (version as at 2 Nov 2026; read on the page)", date(2026, 12, 26)),
    LawFigure("nz_fmc_reg191_events", "Insolvency, the bankruptcy of a director and relevant proceedings are reported to the FMA "
              "as soon as practicable", None, "rule",
              "Financial Markets Conduct Regulations 2014 reg 191(1) (version as at 1 Jul 2026; read on the page)",
              date(2026, 12, 26)),
    LawFigure("nz_fap_service_change_days", "Financial advice provider: the FMA is told in writing within this many working days "
              "of implementing a material change to the nature of the advice service or how it is provided", 10, "working days",
              "FMA 'Financial advice provider' page (updated 1 Sep 2026) and standard condition 7 for full FAP licences: FMA "
              "excerpt, page not opened. The definition of working day was not read (B-785)", date(2026, 12, 26)),
    LawFigure("nz_fap_tech_event_days", "Financial advice provider: the FMA is told within this many working days of "
              "discovering an event that materially impacts the information security of critical technology systems",
              10, "working days",
              "FMA 'Financial advice provider' page (updated 1 Sep 2026) and standard condition 5 for full FAP licences: FMA "
              "excerpt, page not opened. The definition of working day was not read (B-785)", date(2026, 12, 26)),
    LawFigure("nz_fap_outsourcing", "Financial advice provider: the provider stays responsible for meeting its licence "
              "conditions when another person does the work", None, "rule",
              "Standard condition 4 for full FAP licences, in the FMA's response to submissions and licence guide: FMA excerpt, "
              "page not opened", date(2026, 12, 26)),
    # -- the Privacy Act 2020 (B-795, B-796) and the Privacy Commissioner's guidance (B-796, B-800) --
    LawFigure("nz_privacy_request_days", "Privacy Act: an access or correction request is decided and the person told as soon as "
              "reasonably practicable, and no later than this many working days after the day it is received", 20, "working days",
              "Privacy Act 2020 ss 44(1) (access), 63 (correction) (version as at 8 Oct 2026; read on the page)",
              date(2026, 12, 26)),
    LawFigure("nz_privacy_working_day", "Privacy Act working day: not a Saturday or Sunday, not a listed public holiday, and not "
              "a day from 25 December to 15 January", None, "rule",
              "Privacy Act 2020 s 7(1) (version as at 8 Oct 2026; read on the page). The list of public holidays is not "
              "modelled here (B-785)", date(2026, 12, 26)),
    LawFigure("nz_privacy_extension", "Privacy Act: the time may be extended for a reasonable period for a large quantity of "
              "information, necessary consultations or complexity; the notice, with the period and the reasons, is given within "
              "the original 20 working days", None, "rule",
              "Privacy Act 2020 ss 48 (access), 65 (correction) (version as at 8 Oct 2026; read on the page)", date(2026, 12, 26)),
    LawFigure("nz_privacy_refusal_grounds", "Privacy Act: access is refused only on a ground in sections 49 to 53, and the "
              "notice gives the reason and the right to complain to the Privacy Commissioner", None, "rule",
              "Privacy Act 2020 ss 46, 49-53 (version as at 8 Oct 2026; read on the page)", date(2026, 12, 26)),
    LawFigure("nz_privacy_correction_statement", "Privacy Act: where a correction is refused, the person is told they may have a "
              "statement of correction attached", None, "rule",
              "Privacy Act 2020 s 63 (version as at 8 Oct 2026; read on the page)", date(2026, 12, 26)),
    LawFigure("nz_privacy_identity", "Privacy Act: only the individual or their representative may ask, and before giving access "
              "the agency is satisfied of the requestor's identity", None, "rule",
              "Privacy Act 2020 ss 40, 57 (version as at 8 Oct 2026; read on the page)", date(2026, 12, 26)),
    LawFigure("nz_privacy_charging", "Privacy Act: a private-sector agency may charge only for making information available, for "
              "assistance where information is released and for attaching a statement of correction, and the charge is reasonable",
              None, "rule",
              "Privacy Act 2020 s 66 (version as at 8 Oct 2026; read on the page)", date(2026, 12, 26)),
    LawFigure("nz_privacy_notifiable_notice", "Privacy Act: a notifiable privacy breach (one it is reasonable to believe has caused, "
              "or is likely to cause, serious harm) is notified to the Privacy Commissioner and to each affected individual as "
              "soon as practicable after becoming aware of it. The Act gives no number of hours or days", None, "rule",
              "Privacy Act 2020 ss 112-115 (version as at 8 Oct 2026; read on the page)", date(2026, 12, 26)),
    LawFigure("nz_privacy_notifiable_guidance_hours", "GUIDANCE, not law: the Privacy Commissioner expects to be told of a notifiable "
              "breach within this many hours of the agency being aware it is notifiable", 72, "hours",
              "Office of the Privacy Commissioner 'Notify us' page (no page date; read on the page). Guidance: the Act's own "
              "words are as soon as practicable", date(2026, 12, 26)),
    LawFigure("nz_privacy_notifiable_fine", "Privacy Act: failing to notify the Commissioner of a notifiable breach without "
              "reasonable excuse is an offence, with a fine not exceeding", 10_000, "NZD",
              "Privacy Act 2020 s 118 (version as at 8 Oct 2026; read on the page)", date(2026, 12, 26)),
    LawFigure("nz_privacy_notifiable_provider", "Privacy Act: a breach at a provider holding information for the firm is the firm's "
              "to notify, and what the provider knows is treated as known by the firm", None, "rule",
              "Privacy Act 2020 ss 11, 120, 121 (version as at 8 Oct 2026; read on the page)", date(2026, 12, 26)),
    LawFigure("nz_opc_ai_guidance", "GUIDANCE, not law: the Privacy Commissioner's expectations of an agency using AI are senior "
              "leadership approval, a necessity and proportionality review, a privacy impact assessment before use, transparency "
              "about use, engagement with Māori, procedures for accuracy and access, human review before acting on outputs, and "
              "no retention or disclosure of personal information by the tool", None, "rule",
              "Office of the Privacy Commissioner 'Artificial intelligence and the Information Privacy Principles' (September "
              "2023) p 1 (read on the page). Whether newer guidance has been issued was not verified", date(2026, 12, 26)),
    # ── India ────────────────────────────────────────────────────────────────────────────────────────
    # An Investment Adviser's fee to an individual or HUF who is not an accredited investor, per family of client
    # across all services, a year. Statutory charges are outside it, and AUA is the value of securities in SEBI's
    # purview, shown by demat or unit statements. The fixed limit is revised by IAASB every three years on the
    # Cost Inflation Index, so it is checked against the circular before a client relies on it.
    LawFigure("in_ia_fee_fixed_cap", "Investment Adviser fee cap, fixed-fee mode, per family a year", 151_000, "INR",
              "SEBI Master Circular for Investment Advisers (6 Feb 2026) para 1(iii)", date(2026, 2, 6)),
    LawFigure("in_ia_fee_aua_cap", "Investment Adviser fee cap, AUA mode, share of AUA per family a year", 0.025, "rate",
              "SEBI Master Circular for Investment Advisers (6 Feb 2026) para 1(iii)", date(2026, 2, 6)),
    # The tax shown beside an Indian firm's fee (B-506, `gst.py`). Assumed and for counsel; whether SEBI's cap counts it is not decided.
    LawFigure("in_gst_fee_rate", "ASSUMED: Goods and services tax added to a fee for advice or portfolio management, rate", 0.18, "rate",
              "ASSUMED: L200-5 India edition (Nov 2026) section 4, a learning document, adds GST at 18 per cent to an adviser's fee; neither "
              "the GST Acts nor a rate notification was read, and it is not reviewed by counsel", date(2026, 11, 30)),
    # ── India: residency (row 7). Taken from the research report's reading of 31 Oct 2026 and the statute's text as
    # amended by the Finance Act 2020. The Income-tax Act 2025 (in force from 1 Apr 2026) carries the test under a
    # renumbered section that was not read, so each is checked by a qualified person before a client relies on it.
    LawFigure("in_res_days_year", "Resident in India: days in India in the year, on their own", 182, "days",
              "Income-tax Act 1961 s.6(1)(a), carried into the Income-tax Act 2025 (renumbered section not read)", date(2026, 10, 31)),
    LawFigure("in_res_days_short", "Resident in India: days in the year, with the earlier years below", 60, "days",
              "Income-tax Act 1961 s.6(1)(c), carried into the Income-tax Act 2025 (renumbered section not read)", date(2026, 10, 31)),
    LawFigure("in_res_days_prior_four", "Resident in India: days in the four years before the year, with the short test", 365, "days",
              "Income-tax Act 1961 s.6(1)(c), carried into the Income-tax Act 2025 (renumbered section not read)", date(2026, 10, 31)),
    LawFigure("in_res_days_citizen_away", "Indian citizen or person of Indian origin who is abroad: the short test's days become", 182, "days",
              "ASSUMED: Income-tax Act 1961 s.6(1) Explanation 1, as amended by the Finance Act 2020, as understood: it applies to a citizen who "
              "left India for employment, or a citizen or person of Indian origin who lives abroad and comes on a visit; the section was not "
              "re-read and counsel has not reviewed it", date(2026, 10, 31)),
    LawFigure("in_res_days_high_income", "Citizen or person of Indian origin visiting with high Indian income: the short test's days become", 120, "days",
              "ASSUMED: Income-tax Act 1961 s.6(1) Explanation 1(b) and s.6(6)(c), as amended by the Finance Act 2020, as understood: a visitor over "
              "the income line is resident from these days and, under 182, not ordinarily resident; the sections were not re-read and counsel has "
              "not reviewed them", date(2026, 10, 31)),
    LawFigure("in_res_income_line", "Indian income, other than foreign sources, above which the 120-day test and deemed residence apply", 1_500_000, "INR",
              "ASSUMED: Income-tax Act 1961 s.6(1) Explanation 1(b), s.6(1A) and s.6(6)(c) and (d), as amended by the Finance Act 2020, as "
              "understood; not re-read and not reviewed by counsel", date(2026, 10, 31)),
    LawFigure("in_res_rnor_days_prior_seven", "Not ordinarily resident: at most this many days in the seven years before the year", 729, "days",
              "Income-tax Act 1961 s.6(6)(b), carried into the Income-tax Act 2025 (renumbered section not read)", date(2026, 10, 31)),
    LawFigure("in_res_rnor_years_nonresident", "Not ordinarily resident: non-resident in at least this many of the ten years before the year", 9, "count",
              "Income-tax Act 1961 s.6(6)(a), carried into the Income-tax Act 2025 (renumbered section not read)", date(2026, 10, 31)),
    # FEMA and RBI conditions for a non-resident's accounts and holdings, laid out and not advised on.
    LawFigure("in_nro_repatriation", "NRO balances and sale proceeds an NRI may remit abroad, a financial year, after tax", 1_000_000, "USD",
              "RBI Master Direction on Remittance of Assets (FED Master Direction 14/2015-16) and FEMA (Non-debt Instruments) Rules 2019; "
              "not re-read in this build, counsel to confirm", date(2026, 10, 31)),
    LawFigure("in_pis_individual_limit", "Portfolio investment: one NRI's or OCI's share of an Indian company's paid-up equity, at most", 0.05, "rate",
              "FEMA (Non-debt Instruments) Rules 2019, Schedule III. The Budget proposal to move the limits to 10% and 24% "
              "is not law and is not encoded", date(2026, 10, 31)),
    LawFigure("in_pis_aggregate_limit", "Portfolio investment: all NRIs' and OCIs' share of an Indian company's paid-up equity, at most, "
              "unless the company resolves higher", 0.10, "rate",
              "FEMA (Non-debt Instruments) Rules 2019, Schedule III. The Budget proposal to move the limits to 10% and 24% "
              "is not law and is not encoded", date(2026, 10, 31)),
    LawFigure("in_majority_age", "Age at which a person is no longer a minor in India", 18, "count",
              "Indian Majority Act 1875 s.3", date(2026, 10, 31)),
    LawFigure("in_majority_age_court_guardian", "Age at which a minor for whom a court appointed a guardian stops being a minor", 21, "count",
              "Indian Majority Act 1875 s.3(1)", date(2026, 10, 31)),
    # ── India: Portfolio Managers (row 8). PM Master Circular (Jul 2025) and the SEBI (Portfolio Managers)
    # Regulations 2020 as read in the research report (section 2 and 3.4); the 2026 Regulations restate them from
    # 1 Apr 2027 and their implementing circulars had not issued on 31 Oct 2026.
    LawFigure("in_pms_min_ticket", "Portfolio Manager: the least a client invests at the start", 5_000_000, "INR",
              "SEBI (Portfolio Managers) Regulations 2020, as read in the research report; the clause was not re-read. "
              "An accredited investor's lower figure is not recorded here", date(2026, 10, 31)),
    LawFigure("in_pms_opex_cap", "Portfolio Manager: operating expenses excluding brokerage, a year, share of average daily AUM, at most", 0.005, "rate",
              "SEBI Master Circular for Portfolio Managers (Jul 2025)", date(2026, 10, 31)),
    LawFigure("in_pms_benchmarks", "Portfolio Manager: benchmarks a strategy may name, at most", 3, "count",
              "SEBI Master Circular for Portfolio Managers (Jul 2025): APMI's list of benchmarks", date(2026, 10, 31)),
    LawFigure("in_pms_exit_load_y1", "Portfolio Manager: exit load in the first year, at most", 0.03, "rate",
              "SEBI Master Circular for Portfolio Managers (Jul 2025)", date(2026, 10, 31)),
    LawFigure("in_pms_exit_load_y2", "Portfolio Manager: exit load in the second year, at most", 0.02, "rate",
              "SEBI Master Circular for Portfolio Managers (Jul 2025)", date(2026, 10, 31)),
    LawFigure("in_pms_exit_load_y3", "Portfolio Manager: exit load in the third year, at most", 0.01, "rate",
              "SEBI Master Circular for Portfolio Managers (Jul 2025)", date(2026, 10, 31)),
    # ── India: complaints (row 10). Read in the research report (section 3): every licence resolves a complaint within
    # 21 calendar days through the entity, then SCORES, then SMART ODR. The acknowledgement period was not found there,
    # so the figure below is assumed by this build and is the firm's own target, never presented as the circular's.
    LawFigure("in_complaint_resolve_days", "A complaint is resolved by the entity within, calendar days of receipt", 21, "days",
              "SEBI circular of Sep 2023 on redressal of investor grievances through SCORES and linking it to online dispute "
              "resolution, as read in the research report; the circular's clause was not re-read", date(2026, 10, 31)),
    LawFigure("in_complaint_ack_days", "ASSUMED: the firm acknowledges a complaint within, calendar days of receipt", 3, "days",
              "Assumed by this build: no acknowledgement period was found in the sources read. The firm's own policy "
              "(settings complaints.ack_days) replaces it", date(2026, 10, 31)),
    LawFigure("in_complaint_pending_months", "Annexure C counts a complaint as long pending after, months", 3, "count",
              "SEBI complaints data format (Annexure C) as read in the research report: pending over three months; the table "
              "was not re-read", date(2026, 10, 31)),
    # -- India: the tax engine (row 11) and KYC (row 12) --
    # Read from the research report's tax notes (Income-tax Act 2025 as Gazetted, overlaid with the Finance Bill and
    # Memorandum 2026). The enacted Finance Act 2026 and the Rules were not read, so each is an estimate for a qualified
    # person to check.
    LawFigure("in_cg_equity_st_rate", 'Short-term gain on listed equity, equity funds and REIT/InvIT units (STT paid), rate', 0.2, "rate",
              'Income-tax Act 2025 s.196 (1961 Act s.111A); research report section 3.2 and its tax notes; the enacted Finance Act 2026 and the Income-tax Rules 2026 were not read', date(2026, 10, 31), applies_from=date(2026, 4, 1)),
    LawFigure("in_cg_equity_lt_rate", 'Long-term gain on listed equity, equity funds and REIT/InvIT units (STT paid), rate', 0.125, "rate",
              'Income-tax Act 2025 s.198 (1961 Act s.112A); research report section 3.2 and its tax notes; the enacted Finance Act 2026 and the Income-tax Rules 2026 were not read', date(2026, 10, 31), applies_from=date(2026, 4, 1)),
    LawFigure("in_cg_equity_lt_exemption", 'Long-term gain on equity a taxpayer may take free of tax in a tax year', 125000, "INR",
              'Income-tax Act 2025 s.198 (1961 Act s.112A); research report section 3.2 and its tax notes; the enacted Finance Act 2026 and the Income-tax Rules 2026 were not read', date(2026, 10, 31), applies_from=date(2026, 4, 1)),
    LawFigure("in_cg_other_lt_rate", 'Long-term gain on other assets, rate, no indexation (real estate: see the cost inflation index)', 0.125, "rate",
              'Income-tax Act 2025 s.197 (1961 Act s.112); research report section 3.2 and its tax notes; the enacted Finance Act 2026 and the Income-tax Rules 2026 were not read', date(2026, 10, 31), applies_from=date(2026, 4, 1)),
    LawFigure("in_cg_equity_months", 'Listed securities and equity-fund units: held longer than this many months to be long-term', 12, "count",
              'Income-tax Act 2025 s.2(101); research report section 3.2 and its tax notes; the enacted Finance Act 2026 and the Income-tax Rules 2026 were not read', date(2026, 10, 31), applies_from=date(2026, 4, 1)),
    LawFigure("in_cg_other_months", 'Unlisted shares, foreign shares, physical gold, land and buildings: held longer than this many months to be long-term', 24, "count",
              "Income-tax Act 2025 s.2(101); the unlisted share, foreign share and gold rows are the research report's inference from the general rule, not a named provision; counsel to confirm", date(2026, 10, 31), applies_from=date(2026, 4, 1)),
    LawFigure("in_cess", 'Health and education cess, on tax plus surcharge', 0.04, "rate",
              'Finance Bill 2026 Memorandum; research report section 3.2 and its tax notes; the enacted Finance Act 2026 and the Income-tax Rules 2026 were not read', date(2026, 10, 31), applies_from=date(2026, 4, 1)),
    LawFigure("in_surcharge_special_cap", 'Surcharge cap on tax on dividends and gains at special rates (ss.196-198); slab-taxed gains are not capped', 0.15, "rate",
              'Finance Bill 2026 Memorandum; research report section 3.2 and its tax notes; the enacted Finance Act 2026 and the Income-tax Rules 2026 were not read', date(2026, 10, 31), applies_from=date(2026, 4, 1)),
    LawFigure("in_loss_carry_years", 'Capital losses carry forward this many tax years, only if the return was filed by its due date', 8, "count",
              'Income-tax Act 2025 ss.108-111 and 121 (return under s.263(1)); research report section 3.2 and its tax notes; the enacted Finance Act 2026 and the Income-tax Rules 2026 were not read', date(2026, 10, 31), applies_from=date(2026, 4, 1)),
    LawFigure("in_cii_2026_27", 'Cost Inflation Index, FY 2026-27', 384, "count",
              'CBDT Notification 85/2026, read through Taxscan and StudyCafe (secondary); research report section 3.2 and its tax notes; the enacted Finance Act 2026 and the Income-tax Rules 2026 were not read', date(2026, 10, 31), applies_from=date(2026, 4, 1)),
    LawFigure("in_cii_2025_26", 'Cost Inflation Index, FY 2025-26', 376, "count",
              'CBDT notification, read through StudyCafe (secondary); research report section 3.2 and its tax notes; the enacted Finance Act 2026 and the Income-tax Rules 2026 were not read', date(2026, 10, 31)),
    LawFigure("in_new_regime_bands", 'Income tax slabs, new regime (the default)',
              ((400_000, 0.0), (800_000, 0.05), (1_200_000, 0.10), (1_600_000, 0.15), (2_000_000, 0.20), (2_400_000, 0.25), (None, 0.30)),
              "bands", 'Income-tax Act 2025 s.202; Finance Bill 2026 Memorandum; research report section 3.2 and its tax notes; the enacted Finance Act 2026 and the Income-tax Rules 2026 were not read', date(2026, 10, 31), applies_from=date(2026, 4, 1)),
    LawFigure("in_old_regime_bands", 'Income tax slabs, old regime, under 60',
              ((250_000, 0.0), (500_000, 0.05), (1_000_000, 0.20), (None, 0.30)),
              "bands", 'Income-tax Act 2025 Part I-B Paragraph A; Finance Bill 2026 Memorandum; research report section 3.2 and its tax notes; the enacted Finance Act 2026 and the Income-tax Rules 2026 were not read', date(2026, 10, 31), applies_from=date(2026, 4, 1)),
    LawFigure("in_old_regime_exemption_senior", "Old regime: basic exemption for a resident aged 60 to 79", 300000, "INR",
              "Finance Bill 2026 Memorandum and HSBC tax reckoner, read in the research notes; research report section 3.2 and its tax notes; the enacted Finance Act 2026 and the Income-tax Rules 2026 were not read", date(2026, 10, 31), applies_from=date(2026, 4, 1)),
    LawFigure("in_old_regime_exemption_super_senior", "Old regime: basic exemption for a resident aged 80 or over", 500000, "INR",
              "Finance Bill 2026 Memorandum and HSBC tax reckoner, read in the research notes; research report section 3.2 and its tax notes; the enacted Finance Act 2026 and the Income-tax Rules 2026 were not read", date(2026, 10, 31), applies_from=date(2026, 4, 1)),
    LawFigure("in_new_regime_std_deduction", 'Standard deduction from salary, new regime', 75000, "INR",
              'HSBC tax reckoner FY 2026-27, read in the research notes (secondary); research report section 3.2 and its tax notes; the enacted Finance Act 2026 and the Income-tax Rules 2026 were not read', date(2026, 10, 31), applies_from=date(2026, 4, 1)),
    LawFigure("in_old_regime_std_deduction", 'Standard deduction from salary, old regime (assumed)', 50000, "INR",
              "Assumed from the 1961 Act's figure; the research notes do not state it; counsel to confirm", date(2026, 10, 31), applies_from=date(2026, 4, 1)),
    LawFigure("in_new_regime_rebate", 'Rebate under s.156, new regime, resident individual, up to this much tax', 60000, "INR",
              'Income-tax Act 2025 s.156; marginal relief above the line is not modelled; research report section 3.2 and its tax notes; the enacted Finance Act 2026 and the Income-tax Rules 2026 were not read', date(2026, 10, 31), applies_from=date(2026, 4, 1)),
    LawFigure("in_new_regime_rebate_line", 'Rebate under s.156, new regime: total income up to', 1200000, "INR",
              'Income-tax Act 2025 s.156; research report section 3.2 and its tax notes; the enacted Finance Act 2026 and the Income-tax Rules 2026 were not read', date(2026, 10, 31), applies_from=date(2026, 4, 1)),
    LawFigure("in_old_regime_rebate", 'Rebate under s.156, old regime, resident individual, up to this much tax', 12500, "INR",
              'Income-tax Act 2025 s.156; research report section 3.2 and its tax notes; the enacted Finance Act 2026 and the Income-tax Rules 2026 were not read', date(2026, 10, 31), applies_from=date(2026, 4, 1)),
    LawFigure("in_old_regime_rebate_line", 'Rebate under s.156, old regime: total income up to', 500000, "INR",
              'Income-tax Act 2025 s.156; research report section 3.2 and its tax notes; the enacted Finance Act 2026 and the Income-tax Rules 2026 were not read', date(2026, 10, 31), applies_from=date(2026, 4, 1)),
    LawFigure("in_surcharge_new", 'Surcharge on income tax by total income, new regime',
              ((5_000_000, 0.0), (10_000_000, 0.10), (20_000_000, 0.15), (None, 0.25)),
              "bands", 'Finance Bill 2026 Memorandum; the Act also tests income without dividends and special-rate gains, which is not modelled; research report section 3.2 and its tax notes; the enacted Finance Act 2026 and the Income-tax Rules 2026 were not read', date(2026, 10, 31), applies_from=date(2026, 4, 1)),
    LawFigure("in_surcharge_old", 'Surcharge on income tax by total income, old regime',
              ((5_000_000, 0.0), (10_000_000, 0.10), (20_000_000, 0.15), (50_000_000, 0.25), (None, 0.37)),
              "bands", 'Finance Bill 2026 Memorandum; research report section 3.2 and its tax notes; the enacted Finance Act 2026 and the Income-tax Rules 2026 were not read', date(2026, 10, 31), applies_from=date(2026, 4, 1)),
    LawFigure("in_advance_tax_15_jun", "Advance tax: share of the year's tax due by 15 June", 0.15, "rate",
              'Income-tax Act 2025, deferment interest table, as read in the research notes; research report section 3.2 and its tax notes; the enacted Finance Act 2026 and the Income-tax Rules 2026 were not read', date(2026, 10, 31), applies_from=date(2026, 4, 1)),
    LawFigure("in_advance_tax_15_sep", "Advance tax: share of the year's tax due by 15 September", 0.45, "rate",
              'Income-tax Act 2025, deferment interest table, as read in the research notes; research report section 3.2 and its tax notes; the enacted Finance Act 2026 and the Income-tax Rules 2026 were not read', date(2026, 10, 31), applies_from=date(2026, 4, 1)),
    LawFigure("in_advance_tax_15_dec", "Advance tax: share of the year's tax due by 15 December", 0.75, "rate",
              'Income-tax Act 2025, deferment interest table, as read in the research notes; research report section 3.2 and its tax notes; the enacted Finance Act 2026 and the Income-tax Rules 2026 were not read', date(2026, 10, 31), applies_from=date(2026, 4, 1)),
    LawFigure("in_advance_tax_15_mar", "Advance tax: share of the year's tax due by 15 March", 1.0, "rate",
              'Income-tax Act 2025, deferment interest table, as read in the research notes; research report section 3.2 and its tax notes; the enacted Finance Act 2026 and the Income-tax Rules 2026 were not read', date(2026, 10, 31), applies_from=date(2026, 4, 1)),
    LawFigure("in_advance_tax_floor", "Advance tax is asked only where the year's tax is at least this much (assumed from the 1961 Act s.208)", 10000, "INR",
              "Assumed from the 1961 Act s.208; the 2025 Act's section was not read; counsel to confirm", date(2026, 10, 31), applies_from=date(2026, 4, 1)),
    LawFigure("in_kyc_bo_company", 'Beneficial owner of a company or partnership: more than this share', 0.1, "rate",
              "SEBI Master Circular on AML/CFT (6 Jun 2024), read through Taxguru's reproduction (research report section 3.3)", date(2026, 10, 31)),
    LawFigure("in_kyc_bo_unincorporated", 'Beneficial owner of an unincorporated body or association: more than this share', 0.15, "rate",
              "SEBI Master Circular on AML/CFT (6 Jun 2024), read through Taxguru's reproduction (research report section 3.3)", date(2026, 10, 31)),
    LawFigure("in_kyc_bo_trust", 'Beneficial owner of a trust: a beneficiary with at least this interest, and always the author, trustee and protector', 0.1, "rate",
              "SEBI Master Circular on AML/CFT (6 Jun 2024), read through Taxguru's reproduction (research report section 3.3)", date(2026, 10, 31)),
    LawFigure("in_kyc_crs_company", 'CRS controlling person of a company: more than this share (a different test from beneficial ownership)', 0.25, "rate",
              'Income-tax Rules 2026 r.238-240 and the CBDT guidance note of 24 Jul 2026, read through a reproduction (research report section 3.3)', date(2026, 10, 31)),
    LawFigure("in_kyc_address_proof_months", 'A deemed address proof (a utility bill) is accepted if no older than this many months; an updated official document follows within 3 months', 2, "count",
              'SEBI Master Circular on KYC (12 Oct 2023) para 17', date(2026, 10, 31)),
    LawFigure("in_kyc_aadhaar_xml_days", 'An Aadhaar XML or Secure QR code used for KYC must be no older than this many days', 3, "days",
              'SEBI Master Circular on KYC (12 Oct 2023) para 41, as read in the research report section 3.3', date(2026, 10, 31)),
    # ── India: family and estate (row 13). Read in the research report (3.7) and the statutes as generally known; none of
    # these clauses was re-read for this build, and each is for counsel before a client relies on it (see counsel_review.py).
    LawFigure("in_family_of_client", "SEBI's family of client: the individual, the spouse, dependent children and dependent parents "
              "(an adult child who is not dependent is a family of their own)", None, "rule",
              "SEBI (Investment Advisers) Regulations 2013 and the IA Master Circular (6 Feb 2026) para 1(iii), as read in the research "
              "report; the definition's clause was not re-read, counsel to confirm", date(2026, 10, 31)),
    LawFigure("in_nominee_cap_demat_mf", "Demat account or mutual fund folio: nominees, at most", 3, "count",
              "SEBI circular of 29 May 2026 on nomination, from 1 Sep 2026, as reproduced; SEBI's own PDF was not opened and one "
              "source says 4, the consultation figure", date(2026, 10, 31), applies_from=date(2026, 9, 1)),
    LawFigure("in_nominee_cap_bank", "Bank account: nominees, at most", 4, "count",
              "Banking Laws (Amendment) Act 2025, provisions on nomination notified from 1 Nov 2025, as reported; not re-read",
              date(2026, 10, 31)),
    LawFigure("in_epf_nominee_family_only", "EPF: a nominee is a member of the member's family (until a family is recorded, any person "
              "may be nominated, and a nomination to a non-member is invalid)", None, "rule",
              "EPF Scheme 1952 para 61 (the research report cites para 44 of the Scheme as reproduced), not re-read", date(2026, 10, 31)),
    LawFigure("in_nomination_opt_out", "A new single-holder demat account or folio needs a nomination or a signed opt-out declaration",
              None, "rule", "SEBI nomination circulars as read in the research report (3.7); the clause was not re-read", date(2026, 10, 31)),
    LawFigure("in_hindu_succession_class_i", "Hindu male intestate: Class I heirs take together, equally (son, daughter, widow, mother, "
              "and the children of a predeceased son or daughter taking their parent's share), then Class II, agnates and cognates", None, "rule",
              "Hindu Succession Act 1956 s.8 and the Schedule, as amended by the 2005 Act (daughters are coparceners by birth: "
              "Vineeta Sharma v Rakesh Sharma, 2020); not re-read", date(2026, 10, 31)),
    LawFigure("in_hindu_succession_female", "Hindu female intestate: sons, daughters and husband first; then the husband's heirs; then her "
              "parents; property from her parents goes back to her father's heirs and from her husband to his, if she leaves no child", None, "rule",
              "Hindu Succession Act 1956 s.15 and s.16; not re-read", date(2026, 10, 31)),
    LawFigure("in_isa_succession", "Christian and other intestate estates: the widow takes one third and the lineal descendants two thirds; "
              "with no descendant the widow takes half and the kindred half. Parsis follow ss.51 to 56 of the same Act", None, "rule",
              "Indian Succession Act 1925 ss.33 and 51-56; not re-read. Muslim succession is under personal law and is not laid out here",
              date(2026, 10, 31)),
    LawFigure("in_probate_not_compulsory", "Probate of a will is no longer compulsory in Mumbai, Chennai and Kolkata", None, "rule",
              "Indian Succession Act 1925 s.213 omitted, December 2025, as reported by several law firms; the Gazette text was not opened",
              date(2026, 10, 31), applies_from=date(2025, 12, 1)),
    # ── India: deadlines (row 14). The dates the Income-tax Act 1961 fixes, which the Income-tax Act 2025 (in force from 1 Apr 2026)
    # carries under renumbered sections that were not read.
    LawFigure("in_advance_tax_dates", "Advance tax instalments: 15 Jun (15%), 15 Sep (45%), 15 Dec (75%), 15 Mar (100%) of the year's "
              "tax; due where the tax after TDS is Rs 10,000 or more", None, "rule",
              "Income-tax Act 1961 ss.207, 208, 211, carried into the Income-tax Act 2025 (renumbered sections not read)", date(2026, 10, 31)),
    LawFigure("in_itr_due_date", "Income-tax return of an individual or HUF not needing an audit: 31 July after the year; 31 October with an audit", None, "rule",
              "Income-tax Act 1961 s.139(1), carried into the Income-tax Act 2025 (renumbered section not read); the due date is "
              "often extended by notification, so the day in force is checked", date(2026, 10, 31)),
    LawFigure("in_dpdp_duties_start", "ASSUMED: the Digital Personal Data Protection Rules' main duties start (sources say 13 or 14 May 2027)", None, "date",
              "DPDP Act 2023 and Rules 2025 as read in the research report; the Gazette was not fetched, so the day is assumed",
              date(2026, 10, 31), applies_from=date(2027, 5, 13)),
    LawFigure("in_pm_regs_2026_start", "SEBI (Portfolio Managers) Regulations 2026 apply (the 2020 Regulations until 31 Mar 2027)", None, "date",
              "SEBI (Portfolio Managers) Regulations 2026 as read in the research report; implementing circulars had not issued on 31 Oct 2026",
              date(2026, 10, 31), applies_from=date(2027, 4, 1)),
    LawFigure("in_ad_code_start", "SEBI Common Advertisement Code operative (Intermediaries Regs 16G-16P)", None, "date",
              "SEBI (Intermediaries) Regulations, as read in the research report", date(2026, 10, 31), applies_from=date(2027, 4, 8)),
    # ── India: the L100 India edition (Nov 2026), B-290 to B-292. Each is as that document reads it and none was re-read against the
    # circular or the Regulations: it says to verify every threshold before client use, so each starts "not reviewed" in the counsel tracker.
    LawFigure("in_sif_min_ticket", "Specialised Investment Fund: the least an investor puts in, across all of one manager's SIF strategies, per PAN", 1_000_000, "INR",
              "SEBI circular of 27 Feb 2025 on Specialised Investment Funds (live from 1 Apr 2025), as read in the L100 India edition (Nov 2026) "
              "section 2.2; the circular was not re-read. An accredited investor is exempt from it", date(2026, 11, 25)),
    LawFigure("in_aif_min_ticket", "Alternative Investment Fund (Category I, II or III): the least an investor commits", 10_000_000, "INR",
              "SEBI (Alternative Investment Funds) Regulations 2012, as read in the L100 India edition (Nov 2026) section 2.2; "
              "the Regulation was not re-read", date(2026, 11, 25)),
    LawFigure("in_aif_min_ticket_employee", "Alternative Investment Fund: the least a manager's own employee or director commits", 2_500_000, "INR",
              "SEBI (Alternative Investment Funds) Regulations 2012, as read in the product-gate backlog row B-290; neither the L100 "
              "edition nor the Regulation was re-read for this figure, so counsel confirms it first", date(2026, 11, 25)),
    LawFigure("in_accredited_criteria", "Accredited investor, an individual: annual income Rs 2 crore, or net worth Rs 7.5 crore with at least half "
              "in financial assets, or a combination of the two", None, "rule",
              "SEBI (Alternative Investment Funds) Regulations 2012 accredited-investor framework, as read in the L100 India edition (Nov 2026) "
              "section 2.2, which says to confirm the exact criteria before using them with a client. Never applied to a client's wealth here: "
              "a certificate is recorded from its document", date(2026, 11, 25)),
    LawFigure("in_ia_advance_fee_months", "Investment Adviser: fees may be collected in advance for at most, months", 12, "count",
              "SEBI Master Circular for Investment Advisers (6 Feb 2026) as amended in April 2025 (earlier, two quarters), as read in the L100 "
              "India edition (Nov 2026) section 4.2; the circular's clause was not re-read", date(2026, 11, 25)),
    LawFigure("in_ia_second_opinion_cap", "Investment Adviser: an AUA-based fee for a second opinion on assets held under a distribution "
              "arrangement, at most, share of those assets a year", 0.025, "rate",
              "SEBI circular of October 2025 on second-opinion fees, as read in the L100 India edition (Nov 2026) section 4.2; the circular "
              "was not re-read", date(2026, 11, 25), applies_from=date(2025, 10, 1)),
    LawFigure("in_ia_deposit_liquid_funds", "Investment Adviser: the refundable deposit with IAASB may be held in liquid or overnight mutual funds", None, "rule",
              "SEBI circular of August 2025 on the Investment Adviser deposit, as read in the L100 India edition (Nov 2026) section 4.2; the "
              "circular was not re-read", date(2026, 11, 25), applies_from=date(2025, 8, 1)),
    # ── India: advice under the IA operating model (B-399). Neither the Regulations nor a circular was re-read.
    LawFigure("in_ia_record_retention_years", "Investment Adviser: records of advice are preserved for at least, years", 5, "years",
              "ASSUMED: SEBI (Investment Advisers) Regulations 2013, regulation 19, as understood (a minimum of five years); the L200-2 India edition "
              "(Nov 2026) section 9 names record retention and gives no period; the Regulations were not re-read", date(2026, 11, 27)),
    LawFigure("in_ia_individual_client_limit", "An individual Investment Adviser moves to non-individual registration above this many clients", 300, "count",
              "ASSUMED: SEBI (Investment Advisers) (Second Amendment) Regulations 2024 and the guidelines of January 2025, as understood (300 clients, "
              "or Rs 3 crore of fees in a year, which is not counted here); the L200-2 India edition (section 9) says to verify the current thresholds; "
              "not re-read", date(2026, 11, 27)),
    LawFigure("in_ia_individual_fee_limit", "An individual Investment Adviser moves to non-individual registration above this much in fees a year", 30_000_000, "INR",
              "ASSUMED: SEBI (Investment Advisers) (Second Amendment) Regulations 2024 and the guidelines of January 2025, as understood (Rs 3 crore of "
              "fees in a financial year, beside the client count); the L200-7 India edition says to verify the current thresholds; not re-read",
              date(2026, 12, 7)),
    LawFigure("in_will_witnesses", "A will is attested by at least this many witnesses", 2, "count",
              "ASSUMED: Indian Succession Act 1925, section 63, as understood; the L200-2 India edition (Nov 2026) sections 7 and 8; not re-read, for counsel", date(2026, 11, 27)),
    LawFigure("in_will_stamp_registration", "A will needs no stamp duty, and registering it is optional", None, "rule",
              "ASSUMED: Registration Act 1908, section 18, and the Indian Stamp Act 1899, as understood; the L200-2 India edition (Nov 2026) sections 7 and 8; not re-read, for counsel", date(2026, 11, 27)),
    LawFigure("in_witness_legatee", "Where it applies, a bequest to a witness of the will (or the spouse of a witness) fails, though the will stands; it is not applied to Hindu wills", None, "rule",
              "ASSUMED: Indian Succession Act 1925, section 67 and Schedule III, as understood; the L200-2 India edition (Nov 2026) sections 7 and 8; not re-read, for counsel", date(2026, 11, 27)),
    LawFigure("in_no_inheritance_tax", "India levies no inheritance or estate duty today", None, "rule",
              "ASSUMED: the Estate Duty Act 1953 as discontinued in 1985, as understood; the L200-2 India edition (Nov 2026) sections 7 and 8; not re-read, for counsel", date(2026, 11, 27)),
    LawFigure("in_trc_rule", "A non-resident claims relief under a tax treaty with a tax residency certificate from the other country, and Form 10F where the certificate lacks the particulars asked", None, "rule",
              "ASSUMED: Income-tax Act 1961 section 90(4) and (5) and rule 21AB, as understood; the Income-tax Act 2025 renumbering was not read; the L200-2 India edition (Nov 2026) sections 7 and 8; not re-read, for counsel", date(2026, 11, 27)),
    LawFigure("in_move_leaving_bank", "A person who becomes a non-resident under FEMA has resident rupee accounts redesignated as NRO accounts", None, "rule",
              "ASSUMED: FEMA (Deposit) Regulations 2016, as understood; the L200-2 India edition (Nov 2026) sections 7 and 8; not re-read, for counsel", date(2026, 11, 27)),
    LawFigure("in_move_leaving_demat", "A non-resident holds securities through non-resident demat and trading accounts, not resident ones", None, "rule",
              "ASSUMED: FEMA rules and depository directions on a change of residential status, as understood; the L200-2 India edition (Nov 2026) sections 7 and 8; not re-read, for counsel", date(2026, 11, 27)),
    LawFigure("in_move_leaving_folios", "A change of residential status is updated on mutual fund folios and KYC records, and some fund houses restrict residents of some countries", None, "rule",
              "ASSUMED: SEBI KYC rules and fund house terms, as understood; the L200-2 India edition (Nov 2026) sections 7 and 8; not re-read, for counsel", date(2026, 11, 27)),
    LawFigure("in_move_leaving_savings", "A PPF account opened while resident may run to maturity and is not extended by a non-resident; EPF and NPS follow their own non-resident rules", None, "rule",
              "ASSUMED: the Public Provident Fund Scheme 2019, the EPF Scheme 1952 and PFRDA rules, as understood; the L200-2 India edition (Nov 2026) sections 7 and 8; not re-read, for counsel", date(2026, 11, 27)),
    LawFigure("in_move_return_accounts", "On return to live in India, NRE and NRO accounts are redesignated as resident accounts or moved to an RFC account; FCNR deposits may run to maturity", None, "rule",
              "ASSUMED: FEMA (Deposit) Regulations 2016 and the foreign currency account rules, as understood; the L200-2 India edition (Nov 2026) sections 7 and 8; not re-read, for counsel", date(2026, 11, 27)),
    LawFigure("in_move_return_demat", "On return, non-resident demat and trading accounts and fund folios are changed to resident status", None, "rule",
              "ASSUMED: depository and SEBI KYC rules on a change of residential status, as understood; the L200-2 India edition (Nov 2026) sections 7 and 8; not re-read, for counsel", date(2026, 11, 27)),
    LawFigure("in_move_return_foreign", "A person who becomes ordinarily resident reports foreign assets and income in the return", None, "rule",
              "ASSUMED: the Income-tax return's foreign asset schedule and the Black Money Act 2015, as understood; the L200-2 India edition (Nov 2026) sections 7 and 8; not re-read, for counsel", date(2026, 11, 27)),
    # ── India: the L100 batch A items (B-293, B-295, B-296, B-299). The L100 edition states the LRS limit and says to verify the tax
    # collected at source, so those are ASSUMED here from the Finance Act 2025 as understood and stand "not reviewed" in the counsel
    # tracker until compliance records counsel's reading. None was re-read against its source on 25 Nov 2026.
    LawFigure("in_lrs_limit_usd", "Liberalised Remittance Scheme: the most a resident individual may remit abroad in a financial year", 250_000, "USD",
              "RBI Master Direction on the Liberalised Remittance Scheme under FEMA, as read in the L100 India edition (Nov 2026) section 7 (international "
              "investing); the direction was not re-read", date(2026, 11, 25)),
    LawFigure("in_lrs_tcs_threshold", "Tax collected at source on a remittance under the Scheme: it starts above this much remitted by a person in a financial year", 1_000_000, "INR",
              "ASSUMED: the Income-tax Act's tax-collected-at-source provision for remittances (1961 Act s.206C(1G)) as amended by the Finance Act 2025, "
              "which raised it to Rs 10 lakh; the L100 India edition (section 7) says the rules were revised in recent Budgets and to verify current rates; "
              "the February 2026 Budget and the Income-tax Act 2025's renumbered section were not read", date(2026, 11, 25)),
    LawFigure("in_lrs_tcs_rate_other", "Tax collected at source on a remittance under the Scheme above the threshold, for investment, gifts and other purposes", 0.20, "rate",
              "ASSUMED: as for in_lrs_tcs_threshold (Finance Act 2025 as understood; the L100 edition says to verify current rates); the Budget of "
              "February 2026 was not read", date(2026, 11, 25)),
    LawFigure("in_lrs_tcs_rate_edu_medical", "Tax collected at source above the threshold, for education and medical treatment", 0.05, "rate",
              "ASSUMED: as for in_lrs_tcs_threshold; shown for a remittance's own purpose, never applied to an order; the February 2026 Budget was not read",
              date(2026, 11, 25)),
    LawFigure("in_lrs_tcs_rate_edu_loan", "Tax collected at source above the threshold, for education financed by a loan from a specified institution", 0.005, "rate",
              "ASSUMED: as for in_lrs_tcs_threshold; shown for a remittance's own purpose, never applied to an order; the February 2026 Budget was not read",
              date(2026, 11, 25)),
    LawFigure("in_upi_autopay_limit_mf", "A UPI Autopay mandate for mutual-fund subscriptions: the most a single debit may be without a further authentication", 100_000, "INR",
              "ASSUMED: RBI's e-mandate framework as raised in December 2023 for mutual funds, insurance premium and credit-card payments, as understood; "
              "not read in the L100 India edition and not re-read; a bank's own limit may be lower", date(2026, 11, 25)),
    LawFigure("in_third_party_minor_limit", "A parent or relative paying for a minor's mutual-fund investment from their own bank: the most one purchase or instalment may be", 50_000, "INR",
              "ASSUMED: AMFI best-practice circular 135/BP/16/10-11 (2010) on third-party payments, as understood; not re-read, and later SEBI circulars on "
              "a minor's folio may treat a parent or guardian differently; the L200-1 India edition section 4.2 says 'within limits' and states no figure",
              date(2026, 11, 27)),
    LawFigure("in_ppf_rule", "Public Provident Fund: 15-year term, up to Rs 1.5 lakh a year, rate set by the Government each quarter; interest and maturity are tax-free", None, "rule",
              "Public Provident Fund Scheme 2019 and the Income-tax Act's exempt-exempt-exempt treatment, as understood; L100 India edition section 7 names the scheme and "
              "says its rates are administratively set; neither was re-read", date(2026, 11, 25)),
    LawFigure("in_ssy_rule", "Sukanya Samriddhi Account: a girl child under 10, up to Rs 1.5 lakh a year for 15 years, matures 21 years after opening; interest tax-free", None, "rule",
              "Sukanya Samriddhi Account Rules 2016, as understood; L100 India edition section 7 names the scheme; not re-read", date(2026, 11, 25)),
    LawFigure("in_scss_rule", "Senior Citizens' Savings Scheme: age 60 or over, up to Rs 30 lakh, five-year term; interest is taxable", None, "rule",
              "Senior Citizens' Savings Scheme Rules 2019 as amended in 2023, as understood; L100 India edition section 7 names the scheme; not re-read", date(2026, 11, 25)),
    LawFigure("in_nsc_rule", "National Savings Certificate: five-year term; interest is taxable and treated as reinvested each year", None, "rule",
              "National Savings Certificates (VIII Issue) Rules 2019, as understood; L100 India edition section 7 names the scheme; not re-read", date(2026, 11, 25)),
    LawFigure("in_nps_rule", "National Pension System: locked in to age 60; at exit 60% may be taken as a lump sum, tax-free, and 40% must buy an annuity", None, "rule",
              "PFRDA regulations as stated in the L100 India edition (Nov 2026) section 7; the regulations and the tax treatment of the lump sum were not re-read",
              date(2026, 11, 25)),
    LawFigure("in_epf_rule", "Employees' Provident Fund: interest is tax-free on yearly employee contributions up to Rs 2.5 lakh (Rs 5 lakh with no employer contribution); "
              "interest on the part above is taxable", None, "rule",
              "ASSUMED: the Income-tax Act's treatment of interest on provident fund contributions as amended in 2021, as understood; L100 India edition section 7 names the "
              "fund as the payroll default beside NPS; not re-read", date(2026, 11, 25)),
    LawFigure("in_gsec_rule", "RBI Retail Direct: an individual buys government securities directly, in lots of Rs 10,000 and multiples; interest is taxable at slab", None, "rule",
              "RBI Retail Direct scheme (2021) as understood and as named in the L100 India edition section 7; the lot size and the tax were not re-read", date(2026, 11, 25)),
    LawFigure("in_mld_rule", "Market-linked debentures: a gain is short-term whatever the holding period, taxed at slab", None, "rule",
              "Income-tax Act's deemed short-term treatment of market-linked debentures from April 2023, as stated in the L100 India edition (Nov 2026) section 7; "
              "tax_india.NEVER_LONG already holds the class; not re-read", date(2026, 11, 25)),
    LawFigure("in_reit_invit_rule", "REIT and InvIT units: a gain on listed units is taxed as listed equity (STT paid); the distributions are taxed by what they are made of", None, "rule",
              "Income-tax Act 2025 as read for in_cg_equity_lt_rate for the units' gain; the character of a distribution (interest, rent, dividend, return of capital) "
              "was not read and is not modelled", date(2026, 11, 25)),
    LawFigure("in_sgb_rule", "Sovereign Gold Bonds: an eight-year term with exit from the fifth year, 2.5% interest taxable; a gain on redemption at maturity is exempt for an individual; "
              "new issuance has been discontinued", None, "rule",
              "ASSUMED: the Sovereign Gold Bond Scheme and the Income-tax Act's exemption on redemption, as understood; the L100 India edition (section 7) says fresh issuance "
              "has been discontinued and to verify current status; neither was re-read", date(2026, 11, 25)),
    LawFigure("in_gold_outside_securities", "Digital gold and physical gold are not securities: they sit outside securities regulation, with no regulator's investor protection of a fund or a bond",
              None, "rule",
              "ASSUMED, unreviewed until counsel records an opinion: SEBI's statement that digital gold is not a security it regulates, as understood, and the L100 India edition "
              "(Nov 2026) section 7; not re-read. A gold ETF, a gold fund and a Sovereign Gold Bond are securities and are not covered by this", date(2026, 12, 6)),
    LawFigure("in_ulip_lock_in_years", "A unit-linked insurance policy is locked in for this many years", 5, "count",
              "IRDAI regulations on linked insurance products, as understood and as named in the L100 India edition section 7 (insurance products); not re-read", date(2026, 11, 25)),
    LawFigure("in_ulip_fmc_cap", "A unit-linked insurance policy: the fund management charge is at most this share of the fund a year", 0.0135, "rate",
              "ASSUMED: IRDAI's cap on the fund management charge, as understood; the L100 India edition names ULIP economics as a deeper topic and was not the source; not re-read",
              date(2026, 11, 25)),
    LawFigure("in_ulip_tax_premium_threshold", "A unit-linked insurance policy issued from 1 February 2021: maturity proceeds lose their exemption when the "
              "premiums payable across the holder's such policies exceed this amount in a year", 250_000, "INR",
              "ASSUMED: the Finance Act 2021 change to section 10(10D) of the Income-tax Act, as understood and as named in the L200-6 requirements; not re-read "
              "and not reviewed by counsel (B-538). The tax itself, a death benefit, and a policy's exact premium basis are not modelled",
              date(2026, 12, 6), applies_from=date(2021, 2, 1)),
    LawFigure("in_pledge_rule", "A loan against securities: the lender marks a lien on the units at the depository or the registrar, and a unit under lien cannot be sold or transferred", None, "rule",
              "Depositories Act and the depositories' bye-laws on pledge, and the L100 India edition (Nov 2026) section 7 on loans against securities; not re-read", date(2026, 11, 25)),
    LawFigure("in_bonus_cost_rule", "Bonus shares: the cost is nil, and the holding period runs from the day they were allotted", None, "rule",
              "ASSUMED: the Income-tax Act's rule on the cost of bonus shares (1961 Act s.55(2)(aa)) as understood; the L200-4 India edition (section 4) says bonus shares "
              "take zero cost with their own acquisition date; the Act and the 2025 Act's renumbered sections were not read", date(2026, 11, 29)),
    LawFigure("in_demerger_cost_rule", "Demerger: the cost is split between the two companies in the proportion the company notifies, and the resulting company's shares "
              "count the period the original shares were held", None, "rule",
              "ASSUMED: the Income-tax Act's demerger provisions (1961 Act ss.49(2C)-(2D) and 2(42A)) as understood; the L200-4 India edition (section 4) says demergers "
              "allocate cost by notified ratios and does not state the holding period; the Act was not read", date(2026, 11, 29)),
    LawFigure("in_rights_cost_rule", "Rights shares: the cost is the amount paid for them, and the holding period runs from the day they were allotted", None, "rule",
              "ASSUMED: the Income-tax Act's rule on the cost of rights shares (1961 Act s.55(2)(aa)) as understood; not read, and not stated in the L200-4 India edition",
              date(2026, 11, 29)),
    LawFigure("in_dividend_tds_threshold", "Tax deducted at source on dividends: a company deducts only when what it pays one shareholder in a year goes above this", 10_000, "INR",
              "ASSUMED: the Income-tax Act's dividend provision (1961 Act s.194) as raised by the Finance Act 2025; the L100 India edition (Nov 2026) section 8.1 says only "
              "'a small threshold'; not re-read", date(2026, 11, 25)),
    LawFigure("in_dividend_tds_rate", "Tax deducted at source on a dividend paid to a resident, rate", 0.10, "rate",
              "ASSUMED: the Income-tax Act's dividend provision (1961 Act s.194) as understood; the L100 India edition section 8.1 says dividends are taxed at slab with TDS above "
              "a small threshold; not re-read", date(2026, 11, 25)),
    LawFigure("in_clubbing_minor_exemption", "Income of a minor child clubbed with a parent: an exemption of this much for each child", 1_500, "INR",
              "Income-tax Act 1961 s.10(32), as understood; the Income-tax Act 2025's renumbered section was not read", date(2026, 11, 25)),
    LawFigure("in_clubbing_rule", "Income from an asset a person gave a spouse, or a minor child, without adequate consideration is added to the giver's income "
              "(a minor child's, to the parent whose income is higher)", None, "rule",
              "Income-tax Act 1961 s.64(1)(iv) and s.64(1A), as understood; the L100 India edition (section 8.3) names the gift exemption and not this rule; the Income-tax "
              "Act 2025's renumbered sections were not read", date(2026, 11, 25)),
    LawFigure("in_gift_relative_exempt", "A gift from a specified relative is not income in the receiver's hands; the relatives are a spouse, a brother or sister of the receiver "
              "or of the receiver's spouse, a brother or sister of either parent, and a lineal ascendant or descendant of the receiver or of the receiver's spouse, and their spouses", None, "rule",
              "Income-tax Act 1961 s.56(2)(x) and its definition of relative, as understood; the L100 India edition (Nov 2026) section 8.3 says gifts between specified relatives "
              "are exempt; the Income-tax Act 2025's renumbered sections were not read", date(2026, 11, 25)),
    LawFigure("in_gift_other_threshold", "A gift from anyone else is income in the receiver's hands only when what they received in the year goes above this", 50_000, "INR",
              "Income-tax Act 1961 s.56(2)(x), as understood; the Income-tax Act 2025's renumbered section was not read", date(2026, 11, 25)),
    # ── India: the L100 batch C items (B-294, B-297, B-298) and the realisation rule (B-464). The L100 edition says cut-off time decides which
    # day's NAV an order gets (section 6.1) and gives no time; the L200-4 edition (section 3) states the times and that every purchase follows the
    # day funds are realised. Both are learning documents, so every figure here is ASSUMED and says verify against the circular before relying on
    # it. No circular was read.
    LawFigure("in_mf_cutoff_standard", "Mutual fund purchase or redemption (not a liquid or overnight scheme): an order taken before this time of day (minutes after midnight, firm time; 900 is 3:00 pm) gets that day's NAV, one after it the next business day's", 900, "minutes",
              "ASSUMED: SEBI's mutual fund cut-off circulars (the 3:00 pm cut-off for equity, hybrid and debt schemes) as understood; the L100 India edition (Nov 2026) "
              "section 6.1 says the cut-off decides the day's NAV and gives no time; verify against the circular, which was not re-read", date(2026, 11, 25)),
    LawFigure("in_mf_cutoff_liquid_purchase", "A liquid or overnight scheme's purchase: the cut-off is this time of day (minutes after midnight; 810 is 1:30 pm), and the funds must be available by it for that day's NAV", 810, "minutes",
              "ASSUMED: SEBI's cut-off circulars for liquid and overnight schemes as understood; the L100 India edition says nothing of the time; verify against the circular, "
              "which was not re-read", date(2026, 11, 25)),
    LawFigure("in_mf_cutoff_liquid_redemption", "A liquid or overnight scheme's redemption: the cut-off is this time of day (minutes after midnight; 900 is 3:00 pm)", 900, "minutes",
              "ASSUMED: SEBI's cut-off circulars for liquid and overnight schemes as understood; verify against the circular, which was not re-read", date(2026, 11, 25)),
    LawFigure("in_mf_realisation_rule", "Every purchase of mutual fund units, whatever its amount, gets the NAV of the day the scheme realises the funds, where that is later than the day the cut-off gives", None, "rule",
              "ASSUMED: L200-4 India edition (Nov 2026) section 3, a learning document: since the 2021 rule change every purchase gets the NAV of the day funds are "
              "realised by the scheme, regardless of amount; that they must be realised before that day's cut-off is as understood. SEBI's circular was not read; "
              "verify against it. It replaces the Rs 2 lakh line read until now, which that change superseded", date(2026, 11, 29)),
    LawFigure("in_ia_group_commission_rule", "An Investment Adviser, and at group level its family of entities, may not earn distribution commission from a client it advises", None, "rule",
              "SEBI (Investment Advisers) Regulations 2013 as amended in 2020 (segregation of advisory and distribution) and the IA Master Circular, as read in the L100 India edition "
              "(Nov 2026) sections 3.1 and 13; the regulations were not re-read, and who counts as the family of entities is for counsel", date(2026, 11, 25)),
    LawFigure("in_nism_validity_years", "A NISM certificate is valid for this many years from its issue, and is renewed by a fresh certificate", 3, "years",
              "NISM's certification norms for investment advisers (X-A, X-B) and distributors (V-A) as understood; the L100 India edition (Nov 2026) sections 4.2 and 9.3 name the "
              "certificates and no validity. Not used to work an expiry: the certificate's own expiry is what a person records. Verify against NISM", date(2026, 11, 25)),
    LawFigure("in_ad_preapproval_rule", "A firm's marketing is approved by its own compliance before it is used, and what is used is what was approved", None, "rule",
              "SEBI Common Advertisement Code (Intermediaries Regs 16G-16P) and the IA Master Circular, as read in the L100 India edition (Nov 2026) section 13 "
              "('advertisement pre-approval under the 2023 advertisement code'); the Code is operative on 8 April 2027 and was not re-read", date(2026, 11, 25)),
    # ── India: the PMLA programme (B-390). From the L200-1 India edition section 5.3; the Act and the Rules were not read, so every row is
    # ASSUMED and stands "not reviewed" in the counsel tracker.
    LawFigure("in_pml_str_working_days", "A suspicious transaction report is filed with FIU-IND within this many working days of concluding suspicion", 7, "count",
              "ASSUMED: the L200-1 India edition (Nov 2026) section 5.3, on the PML (Maintenance of Records) Rules; the Rules were not re-read. Working "
              "days are counted as weekdays, holidays not modelled", date(2026, 11, 27)),
    LawFigure("in_pml_cash_threshold", "Cash transactions above this amount are reported to FIU-IND; monitoring reads deposits against the same line", 1_000_000, "INR",
              "ASSUMED: PML (Maintenance of Records) Rules 2005, the cash transaction line of Rs 10 lakh as understood; the L200-1 India edition section 5.3 "
              "states no amount; the Rules were not re-read, and how connected transactions add up is not modelled", date(2026, 11, 27)),
    LawFigure("in_pml_ctr_due_day", "The monthly reports to FIU-IND are due by this day of the following month", 15, "count",
              "ASSUMED: the L200-1 India edition (Nov 2026) section 5.3 says cash transaction and other prescribed reports run on monthly cycles and gives no "
              "day; the 15th is as understood from the PML (Maintenance of Records) Rules, which were not re-read", date(2026, 11, 27)),
    # ── India: the consolidation workbench (B-389). From the L200-1 India edition section 6.2; no circular, Act or bye-law was re-read, so every row
    # is ASSUMED and stands "not reviewed" in the counsel tracker.
    LawFigure("in_code_change_rule", "A distributor or broker code change re-maps who services a folio at the registrar: no unit moves, nothing is sold and no tax event arises", None, "rule",
              "ASSUMED: the L200-1 India edition (Nov 2026) section 6.2; the AMFI and registrar procedures, with their consent and cooling rules, were not re-read and are not encoded",
              date(2026, 11, 27)),
    LawFigure("in_same_owner_transfer_rule", "An off-market transfer between one person's own demat accounts is not a sale: the cost and the holding period carry; a gift is a transfer with its own tax treatment",
              None, "rule", "ASSUMED: the L200-1 India edition (Nov 2026) section 6.2; the Income-tax Act's provision on what is a transfer was not re-read", date(2026, 11, 27)),
    # ── India: the retirement stack inside the projection (B-395). From the L200-2 India edition section 4; no regulation or Act was
    # re-read, so every row is ASSUMED and stands "not reviewed" in the counsel tracker.
    LawFigure("in_nps_exit_age", "NPS Tier I: the age at which the account is taken to exit", 60, "years",
              "ASSUMED: PFRDA exit regulations as stated in the L200-2 India edition (Nov 2026) section 4 (locked to 60); the regulations were not re-read, "
              "and a premature or deferred exit has its own rules, not encoded", date(2026, 11, 27)),
    LawFigure("in_nps_lump_share", "NPS Tier I at exit: the share of the corpus taken as a lump sum", 0.60, "rate",
              "ASSUMED: PFRDA exit regulations as stated in the L200-2 India edition (Nov 2026) section 4 (60% withdraws); not re-read. A later PFRDA "
              "amendment is believed to let some subscribers take more and buy a smaller annuity: it was not read and is not encoded, so verify before "
              "client use", date(2026, 11, 27)),
    LawFigure("in_nps_annuity_share", "NPS Tier I at exit: the share of the corpus that buys an annuity", 0.40, "rate",
              "ASSUMED: PFRDA exit regulations as stated in the L200-2 India edition (Nov 2026) section 4 (40% must buy an annuity); not re-read. The "
              "smaller shares for a small corpus or under a later amendment were not read and are not encoded, so verify before client use",
              date(2026, 11, 27)),
    LawFigure("in_nps_lump_tax_rule", "NPS at exit: the lump sum of up to 60% of the corpus is exempt from income tax; what is taken above that is not "
              "worked out here", None, "rule",
              "ASSUMED: Income-tax Act 1961 s.10(12A) as understood, and the L200-2 India edition (Nov 2026) section 4 ('60 percent withdraws tax-free'); "
              "the Income-tax Act 2025's renumbered provision was not read", date(2026, 11, 27)),
    LawFigure("in_nps_annuity_tax_rule", "NPS annuity: the amount that buys it is not taxed at exit; the annuity paid is income taxed at slab in the year "
              "it is received", None, "rule",
              "ASSUMED: Income-tax Act 1961 s.80CCD(3) and (5) as understood, and the L200-2 India edition (Nov 2026) section 4 (annuity income taxable at "
              "slab); the Income-tax Act 2025's renumbered provisions were not read", date(2026, 11, 27)),
    LawFigure("in_ppf_annual_cap", "Public Provident Fund: the most one person deposits in a financial year", 150_000, "INR",
              "ASSUMED: Public Provident Fund Scheme 2019 as stated in the L200-2 India edition (Nov 2026) section 4; the Scheme was not re-read",
              date(2026, 11, 27)),
    LawFigure("in_ssy_annual_cap", "Sukanya Samriddhi Account: the most deposited into one account in a financial year", 150_000, "INR",
              "ASSUMED: Sukanya Samriddhi Account Rules 2016 as understood; not re-read and not reviewed by counsel (B-540)", date(2026, 12, 6)),
    LawFigure("in_scss_deposit_cap", "Senior Citizens' Savings Scheme: the most one depositor holds on deposit across every account", 3_000_000, "INR",
              "ASSUMED: Senior Citizens' Savings Scheme Rules 2019 as amended in 2023, as understood; not re-read and not reviewed by counsel (B-540)", date(2026, 12, 6)),
    LawFigure("in_dicgc_limit", "Deposit insurance: the most the Deposit Insurance and Credit Guarantee Corporation pays one depositor in one bank, "
              "principal and interest together, for deposits in the same capacity", 500_000, "INR",
              "ASSUMED: the Deposit Insurance and Credit Guarantee Corporation Act 1961 as amended in 2021, as understood and as named in the L200-6 requirements; "
              "not re-read and not reviewed by counsel (B-540). Which institutions the Act covers, and how a merged bank's deposits add, are not modelled",
              date(2026, 12, 6)),
    LawFigure("in_po_deposit_rule", "Post office time, recurring and monthly-income deposits: sovereign, rate set by the Government; interest is taxable "
              "and is not insured by the deposit insurer", None, "rule",
              "ASSUMED: the Post Office Savings Schemes as understood; their terms and caps were not read and no cap is held (B-540)", date(2026, 12, 6)),
    LawFigure("in_frsb_rule", "RBI Floating Rate Savings Bond: sovereign, the rate resets by a rule the Government states, interest is taxable, "
              "and it cannot be sold on an exchange", None, "rule",
              "ASSUMED: the Floating Rate Savings Bonds 2020 (Taxable) scheme as understood; not read, and the rate is the statement's, never assumed (B-540)",
              date(2026, 12, 6)),
    LawFigure("in_bank_deposit_rule", "A bank deposit: the rate is the deposit's own; interest is taxable at slab; what the deposit insurer pays one depositor "
              "in one bank is limited (in_dicgc_limit)", None, "rule",
              "ASSUMED: as for in_dicgc_limit; not reviewed by counsel (B-540)", date(2026, 12, 6)),
    LawFigure("in_ups_rule","Unified Pension Scheme: an assured-pension option beside NPS for central government staff, recorded here as a "
              "membership; its pension is not worked out", None, "rule",
              "ASSUMED: the L200-2 India edition (Nov 2026) section 4.2, which says to verify current terms; the notification was not read",
              date(2026, 11, 27)),
    LawFigure("in_stamp_duty_securities_transfer", "Stamp duty on a transfer of securities other than debentures on a delivery basis, share of the consideration", 0.00015, "rate",
              "ASSUMED: Indian Stamp Act 1899, Schedule I, as amended with effect from 1 July 2020, as understood; the L200-1 India edition (section 6.2) says duty "
              "'where applicable' and gives no rate; the Act was not re-read", date(2026, 11, 27), applies_from=date(2020, 7, 1)),
    LawFigure("in_stamp_duty_no_consideration_rule", "A transfer of securities that states no consideration (between one person's own accounts, or a gift) carries no stamp duty", None, "rule",
              "ASSUMED: Indian Stamp Act 1899 as amended from 1 July 2020, which charges duty on consideration, as understood; the Act and the depositories' notices were not re-read",
              date(2026, 11, 27)),
    # ── India: tax planning in the plan (B-396). From the L200-2 India edition sections 3 and 11; no Act, circular or scheme was re-read,
    # so every row is ASSUMED and stands "not reviewed" in the counsel tracker.
    LawFigure("in_80ccd2_new_cap", "Employer's NPS contribution deductible under the new regime: at most this share of basic salary and dearness allowance", 0.14, "rate",
              "ASSUMED: Income-tax Act 1961 s.80CCD(2) with s.115BAC, the 14% for every employer under the new regime brought in by the Union Budget of July 2024, "
              "as understood; the L200-2 India edition (Nov 2026) section 3.1 says it remains deductible within the overall employer-contribution cap and gives no "
              "percentage; the Act and the Income-tax Act 2025's renumbered provision were not read", date(2026, 11, 27)),
    LawFigure("in_80ccd2_old_cap", "Employer's NPS contribution deductible under the old regime, for an employer that is not a government: at most this share of basic "
              "salary and dearness allowance", 0.10, "rate",
              "ASSUMED: Income-tax Act 1961 s.80CCD(2) as understood; the higher share for a central or state government employee is not encoded, because the kind of "
              "employer is not on file; the Act was not re-read", date(2026, 11, 27)),
    LawFigure("in_employer_contribution_cap", "Employer's contributions to a provident fund, NPS and superannuation together in a year: what is above this is a taxable "
              "perquisite", 750_000, "INR",
              "ASSUMED: Income-tax Act 1961 s.17(2)(vii) as understood; the L200-2 India edition names the overall cap and gives no figure; the Act was not re-read",
              date(2026, 11, 27)),
    LawFigure("in_regime_business_switch_rule", "With business or professional income, a person who opts out of the new regime may return to it only once, and has no further "
              "choice while that income continues; without such income the regime is chosen year by year", None, "rule",
              "ASSUMED: Income-tax Act 1961 s.115BAC(6) as understood, and the L200-2 India edition (Nov 2026) section 3.1 ('one-time-switch restrictions'); the Act, "
              "the form and its due date were not read", date(2026, 11, 27)),
    LawFigure("in_deposit_interest_rule", "Interest on a bank or company deposit is income taxed at slab in the year it accrues; tax deducted at source is credited against it",
              None, "rule", "ASSUMED: Income-tax Act 1961 s.56 and s.194A as understood; the Act was not re-read", date(2026, 11, 27)),
    LawFigure("in_specified_fund_rule", "Units of a specified (mainly debt) mutual fund bought on or after 1 April 2023: the gain is short-term however long they are held, "
              "and taxed at slab", None, "rule", "ASSUMED: Income-tax Act 1961 s.50AA as understood, and the L200-2 India edition (Nov 2026) section 3.2 (debt fund "
              "gains at slab); the Act was not re-read", date(2026, 11, 27)),
    LawFigure("in_idcw_rule", "An income distribution (IDCW) from a mutual fund is income of the unit holder, taxed at slab in the year it is paid", None, "rule",
              "ASSUMED: Income-tax Act 1961 s.56 as understood, and the L200-2 India edition (Nov 2026) section 3.2 (dividends at slab); the Act was not re-read",
              date(2026, 11, 27)),
    LawFigure("in_arbitrage_equity_rule", "An arbitrage fund that holds at least 65% in listed equity is taxed as an equity-oriented fund", None, "rule",
              "ASSUMED: Income-tax Act 1961 s.112A (the meaning of an equity oriented fund) as understood, and the L200-2 India edition (Nov 2026) section 3.2; a "
              "scheme's own holding is not tested here; the Act was not re-read", date(2026, 11, 27)),
    # B-438: what a switch is for tax. The exception is named and not applied: nothing here reads a merger of schemes.
    LawFigure("in_switch_rule", "A switch from one mutual fund scheme or plan to another, within a fund house or not, is for tax a redemption of the units "
              "switched out, on which a gain or loss arises, and a purchase of the units switched into. A merger of schemes or plans by the fund house is "
              "treated differently and is not read here", None, "rule",
              "ASSUMED: Income-tax Act 1961 s.2(47) (what a transfer is) and s.47(xviii) and (xix) (mergers of schemes and plans) as understood, and the "
              "L200-3 India edition (Nov 2026) section 6; the Act was not re-read", date(2026, 11, 28)),
    # ── India: agreements, disclosures and the NRI checklist (B-391). Each is a practice the L200-1 India edition states; none
    # of the regulations or circulars was read for this build, so each is assumed and for counsel (counsel_review.py).
    LawFigure("in_amc_us_canada_acceptance", "Whether a fund house takes a resident of the United States or Canada is its own policy, driven by FATCA exposure and recorded per fund house or scheme", None, "rule",
              "ASSUMED: section 4.1 and 10; fund houses' own offer documents, as stated in the L200-1 India edition (Nov 2026); not read for this build, counsel to confirm",
              date(2026, 11, 27)),
    LawFigure("in_euin_rule", "A mutual fund transaction through a distributor carries the ARN and the EUIN of the individual who advised it, or the investor's execution-only declaration; a direct plan carries neither", None, "rule",
              "ASSUMED: AMFI guidance on the EUIN, section 3, as stated in the L200-1 India edition (Nov 2026); not read for this build, counsel to confirm",
              date(2026, 11, 27)),
    LawFigure("in_mf_commission_disclosure", "A distributor discloses its commission to the client at specified points", None, "rule",
              "ASSUMED: AMFI and SEBI mutual fund norms, section 3, as stated in the L200-1 India edition (Nov 2026); not read for this build, counsel to confirm",
              date(2026, 11, 27)),
    LawFigure("in_mf_scheme_documents", "The scheme information document (SID) and key information memorandum (KIM) are made available to the investor", None, "rule",
              "ASSUMED: SEBI (Mutual Funds) Regulations, section 3, as stated in the L200-1 India edition (Nov 2026); not read for this build, counsel to confirm",
              date(2026, 11, 27)),
    LawFigure("in_pms_disclosure_document", "A Portfolio Manager gives the client its disclosure document before the agreement is signed", None, "rule",
              "ASSUMED: SEBI (Portfolio Managers) Regulations 2020, section 3, as stated in the L200-1 India edition (Nov 2026); not read for this build, counsel to confirm",
              date(2026, 11, 27)),
    LawFigure("in_pms_direct_onboarding", "A Portfolio Manager offers the client direct onboarding, without a distributor", None, "rule",
              "ASSUMED: SEBI (Portfolio Managers) Regulations 2020 and its circulars, section 3, as stated in the L200-1 India edition (Nov 2026); not read for this build, counsel to confirm",
              date(2026, 11, 27)),
    LawFigure("in_pms_no_upfront_fee", "A Portfolio Manager charges no upfront fee", None, "rule",
              "ASSUMED: SEBI circulars on Portfolio Managers' fees, section 3, as stated in the L200-1 India edition (Nov 2026); not read for this build, counsel to confirm",
              date(2026, 11, 27)),
    LawFigure("in_pms_poa_scope", "A power of attorney to a Portfolio Manager is limited to operating the demat account and debiting fees, as the agreement defines it", None, "rule",
              "ASSUMED: SEBI (Portfolio Managers) Regulations 2020, section 3, as stated in the L200-1 India edition (Nov 2026); not read for this build, counsel to confirm",
              date(2026, 11, 27)),
    LawFigure("in_aif_documents", "An AIF investment rests on the private placement memorandum, the contribution agreement and the investor's consents; drawdowns are contractual obligations", None, "rule",
              "ASSUMED: SEBI (Alternative Investment Funds) Regulations 2012, section 3, as stated in the L200-1 India edition (Nov 2026); not read for this build, counsel to confirm",
              date(2026, 11, 27)),
    LawFigure("in_broking_demat_pack", "A broking and demat relationship signs the exchange-prescribed account opening form, the rights and obligations, the tariff sheet and the demat agreement; running account authorisation and margin terms are signed up to there", None, "rule",
              "ASSUMED: exchange and depository norms, section 3, as stated in the L200-1 India edition (Nov 2026); not read for this build, counsel to confirm",
              date(2026, 11, 27)),
    LawFigure("in_estamp_rule", "An instrument that needs stamp duty is e-stamped; the duty is set by the state and is recorded as the certificate states it", None, "rule",
              "ASSUMED: Indian Stamp Act 1899 and the states' Acts, section 3, as stated in the L200-1 India edition (Nov 2026); not read for this build, counsel to confirm",
              date(2026, 11, 27)),
    # -- India: securities transaction tax on what the product trades (B-434), from the research notes' secondary source.
    LawFigure("in_stt_equity_delivery_rate", "ASSUMED: Securities transaction tax on delivery equity, paid by the buyer and by the seller, rate", 0.001, "rate",
              "ASSUMED: research notes 'India market alignment for Astra', indian_investor_tax.md section 8 (Equity delivery 0.10% buyer and seller), which cites HSBC Mutual Fund's tax reckoner FY 2026-27; the STT schedule (Finance (No. 2) Act 2004), the enacted Finance Act 2026 and the exchanges' circulars were not read",
              date(2026, 10, 31), applies_from=date(2026, 4, 1)),
    LawFigure("in_stt_equity_fund_purchase_rate", "ASSUMED: Securities transaction tax on a purchase of an equity oriented mutual fund unit, rate", 0.0, "rate",
              "ASSUMED: research notes 'India market alignment for Astra', indian_investor_tax.md section 8 (equity MF purchase nil), which cites HSBC Mutual Fund's tax reckoner FY 2026-27; the STT schedule (Finance (No. 2) Act 2004), the enacted Finance Act 2026 and the exchanges' circulars were not read",
              date(2026, 10, 31), applies_from=date(2026, 4, 1)),
    LawFigure("in_stt_equity_fund_exchange_sale_rate", "ASSUMED: Securities transaction tax on a sale of an equity oriented fund unit on an exchange, paid by the seller, rate", 0.00001, "rate",
              "ASSUMED: research notes 'India market alignment for Astra', indian_investor_tax.md section 8 (sale on exchange 0.001% seller), which cites HSBC Mutual Fund's tax reckoner FY 2026-27; the STT schedule (Finance (No. 2) Act 2004), the enacted Finance Act 2026 and the exchanges' circulars were not read",
              date(2026, 10, 31), applies_from=date(2026, 4, 1)),
    LawFigure("in_stt_equity_fund_redemption_rate", "ASSUMED: Securities transaction tax on a redemption of an equity oriented fund unit to the fund, paid by the seller, rate", 0.00001, "rate",
              "ASSUMED: research notes 'India market alignment for Astra', indian_investor_tax.md section 8 (MF redemption to the fund 0.001% seller; read here as applying to equity oriented funds only), which cites HSBC Mutual Fund's tax reckoner FY 2026-27; the STT schedule (Finance (No. 2) Act 2004), the enacted Finance Act 2026 and the exchanges' circulars were not read",
              date(2026, 10, 31), applies_from=date(2026, 4, 1)),
    # -- India: the construction rules the product applies or the L200-3 anchor map names (B-450, `anchor_map.py`). Each rests on the
    # research notes' account (position at 31 Oct 2026) or the L200-3 India edition; this build read no Act, Regulation or circular itself.
    LawFigure("in_ia_risk_profile_rule", "An Investment Adviser collects age, objectives, income, assets, risk appetite and liabilities, assesses capacity for loss, "
              "tells the client the profile, and advises only after the client consents to it by registered email or a physical document", None, "rule",
              "ASSUMED: research notes 'India market alignment for Astra', sebi_intermediary_rules.md section 2, which cites the Investment Adviser Regulations "
              "(amended to 25 Nov 2025) regulation 16 and the IA Master Circular (6 Feb 2026) para 2.2; this build read the notes, not those texts", date(2026, 10, 31)),
    LawFigure("in_ia_suitability_rule", "Advice is appropriate to the client's risk profile and rests on a documented selection process and an understanding of the "
              "product's risks, with a further assessment for a complex product", None, "rule",
              "ASSUMED: research notes 'India market alignment for Astra', sebi_intermediary_rules.md section 2, which cites the Investment Adviser Regulations "
              "(amended to 25 Nov 2025) regulation 17; this build read the notes, not the Regulations", date(2026, 10, 31)),
    LawFigure("in_ia_trade_consent_rule", "An Investment Adviser places no trade for a client without that client's specific and positive consent to every trade", None, "rule",
              "ASSUMED: research notes 'India market alignment for Astra', sebi_intermediary_rules.md section 2, which quotes MITC clause 5 from the IA Master "
              "Circular (6 Feb 2026) Annexure B; this build read the notes, not the circular", date(2026, 10, 31)),
    LawFigure("in_ia_direct_plan_rule", "An Investment Adviser advises direct plans only, wherever they are available, and implements only through direct schemes, "
              "with no consideration at group or family level", None, "rule",
              "ASSUMED: research notes 'India market alignment for Astra', sebi_intermediary_rules.md section 1, which cites the IA Master Circular (6 Feb 2026) "
              "para 1(i)(h) and the Investment Adviser Regulations regulation 22A; this build read the notes, not those texts", date(2026, 10, 31)),
    LawFigure("in_pms_direct_plan_rule", "A portfolio manager puts a client's money into mutual funds only through direct plans, with no distribution fee", None, "rule",
              "ASSUMED: research notes 'India market alignment for Astra', sebi_intermediary_rules.md section 4, which cites regulation 17(1)(g) of the Portfolio "
              "Managers Regulations 2026 (in force from 1 Apr 2027) as substantially restating the current rule; the 2020 Regulations were not re-read", date(2026, 10, 31)),
    LawFigure("in_pms_segregation_rule", "A portfolio manager keeps each client's holdings in separate accounts, and client funds in a separate bank account", None, "rule",
              "ASSUMED: research notes 'India market alignment for Astra', sebi_intermediary_rules.md section 4, which cites regulation 16(8) and 16(9) of the "
              "Portfolio Managers Regulations 2026 (in force from 1 Apr 2027) as substantially restating the current rule; the 2020 Regulations were not re-read",
              date(2026, 10, 31)),
    LawFigure("in_pms_high_water_mark_rule", "A performance fee is charged only on increases above the highest value the client's portfolio has reached, adjusted in "
              "proportion for money put in or taken out; it does not apply to advisory portfolios", None, "rule",
              "ASSUMED: research notes 'India market alignment for Astra', sebi_intermediary_rules.md section 4, which cites the SEBI Master Circular for Portfolio "
              "Managers (Jul 2025) paras 6.1.3.6 to 6.1.3.9; this build read the notes, not the circular", date(2026, 10, 31)),
    LawFigure("in_pms_report_rule", "A portfolio manager reports to each client at least every three months: composition and value, transactions, income, expenses, "
              "risks, defaults and the commission paid to distributors", None, "rule",
              "ASSUMED: research notes 'India market alignment for Astra', sebi_intermediary_rules.md section 4, which cites regulation 24 of the Portfolio Managers "
              "Regulations 2026 (in force from 1 Apr 2027); the 2020 Regulations were not re-read", date(2026, 10, 31)),
    LawFigure("in_mf_categorisation_rule", "Mutual fund schemes are categorised as Equity, Debt, Hybrid, Life Cycle Funds and Other Schemes, one scheme a category "
              "with exceptions for index, fund of funds and sectoral schemes", None, "rule",
              "ASSUMED: research notes 'India market alignment for Astra', sebi_intermediary_rules.md section 5, which cites the SEBI Master Circular for Mutual Funds "
              "(20 Mar 2026) paras 3.7 and 3.10 and lists the categorisation circular of 26 Feb 2026, whose own text was not extracted", date(2026, 10, 31)),
    LawFigure("in_mf_overseas_securities_cap_usd", "ASSUMED: Industry-wide limit on Indian mutual funds' investment in overseas securities", 7_000_000_000, "USD",
              "ASSUMED: research notes 'India market alignment for Astra', crossborder_estate_protection_retirement.md section 1, from secondary sources only (Value "
              "Research; VMint, 25 Jul 2026), which conflict on sub-limits; no SEBI or RBI primary document was read, and the headroom left is not on file",
              date(2026, 10, 31)),
    LawFigure("in_mf_overseas_etf_cap_usd", "ASSUMED: Industry-wide limit on Indian mutual funds' investment in overseas exchange traded funds", 1_000_000_000, "USD",
              "ASSUMED: research notes 'India market alignment for Astra', crossborder_estate_protection_retirement.md section 1, from secondary sources only (Value "
              "Research; VMint, 25 Jul 2026); no SEBI or RBI primary document was read, and the headroom left is not on file", date(2026, 10, 31)),
    # -- India: international routes (B-548, `international_routes.py`). The L200-6 India edition names a foreign-asset disclosure in the ITR and GIFT City
    # IFSC funds, and states no form, schedule, threshold, penalty or fund term for either: both are rules with no value, assumed and unreviewed.
    LawFigure("in_foreign_asset_disclosure_rule", "ASSUMED: A resident's foreign assets are disclosed in the income tax return; what, how and from when is for counsel", None, "rule",
              "ASSUMED: L200-6 India edition (Dec 2026) section 7, a learning document, which names 'foreign-asset disclosure in the ITR' as part of the compliance tail of "
              "investing under the Liberalised Remittance Scheme and states no form, schedule, threshold or penalty; none was read, so the checklist lays out items to confirm "
              "and never says what the law requires", date(2026, 12, 6)),
    LawFigure("in_gift_city_fund_rule", "ASSUMED: GIFT City IFSC funds offer offshore exposure to residents; each fund's terms are what its document states", None, "rule",
              "ASSUMED: L200-6 India edition (Dec 2026) section 7, a learning document, which calls GIFT City a fast-evolving route and states no regulation, tax treatment or "
              "remittance rule for it; none was read, so a fund's terms are recorded from its own document and nothing is assumed", date(2026, 12, 6)),
    # -- India: scheme category checks and the expense ratio slab (B-544, `category_checks.py`). The L200-6 India edition states one category minimum
    # in a number (a "large and mid cap" scheme holds at least 35 percent in each) and states the expense slab only as a shape, a cap that declines as
    # a scheme's assets grow, with the B-30 allowance "revised, verify current status". No slab figure is held here, so a scheme is read against no cap.
    LawFigure("in_mf_large_mid_min_share", "ASSUMED: A 'large and mid cap' scheme holds at least this share of its assets in large caps and at least this share in mid caps", 0.35, "rate",
              "ASSUMED: L200-6 India edition (Dec 2026) section 2, a learning document, which reads a mandate from the SEBI category definition; the categorisation "
              "circular's own text was not read, and counsel has not reviewed it", date(2026, 12, 6)),
    LawFigure("in_mf_expense_slab_rule", "A scheme's total expense ratio is capped on a scale that declines as its assets grow; no cap for any asset size is held here, "
              "so a scheme's recorded ratio is read against no cap", None, "rule",
              "ASSUMED: L200-6 India edition (Dec 2026) section 2, a learning document, which states the shape of the slab and no figure; the SEBI Mutual Fund "
              "Regulations' slab was not read. A cap row, once counsel or research records one from the regulation, is read by `category_checks`", date(2026, 12, 6)),
    LawFigure("in_mf_b30_status_rule", "An additional expense allowance for assets from beyond the top thirty cities has been revised more than once; whether it stands is "
              "unconfirmed and no allowance is applied", None, "rule",
              "ASSUMED: L200-6 India edition (Dec 2026) section 2, which says to verify current status; needs counsel before any allowance is read", date(2026, 12, 6)),
    LawFigure("in_sif_framework_rule", "A Specialised Investment Fund is a strategy inside a mutual fund, in equity, debt or hybrid categories, open, close or "
              "interval ended, so a subscription or redemption need not be daily", None, "rule",
              "ASSUMED: research notes 'India market alignment for Astra', market_infrastructure_products.md section 3, which reports the SEBI circular of 27 Feb 2025 "
              "through secondary sources (TaxGuru, Groww), and sebi_intermediary_rules.md section 1; the circular's own text was not read", date(2026, 10, 31),
              applies_from=date(2025, 4, 1)),
    LawFigure("in_sif_strategy_terms_rule", "A Specialised Investment Fund strategy states its category, its structure (open, interval or close ended), "
              "when units are subscribed and redeemed, how far it may be short and its exit load: each is read from the strategy's own document, and no "
              "limit for short exposure or exit load is held here", None, "rule",
              "ASSUMED: research notes 'India market alignment for Astra', market_infrastructure_products.md section 3 (secondary sources only; it records "
              "that the derivative limits and per-strategy redemption frequency were not confirmed) and L200-6 India edition (Dec 2026) section 4, a learning "
              "document; no SEBI text on a strategy's limits was read", date(2026, 12, 6)),
    LawFigure("in_sif_derivative_statement_rule", "Specialised Investment Fund strategies use derivatives, and the client's suitability file says so", None, "rule",
              "ASSUMED: L200-3 India edition (Nov 2026) section 4, a learning document; no official text on the funds' derivative use was read", date(2026, 11, 28)),
    LawFigure("in_pms_twrr_rule", "A Portfolio Manager's performance is verified as a time-weighted rate of return in the format SEBI prescribes, not as "
              "a model or aggregate figure", None, "rule",
              "ASSUMED: L200-3 India edition (Nov 2026) section 8, a learning document; neither the format nor the circular that sets it was read",
              date(2026, 11, 28)),
    LawFigure("in_aif_category_rule", "Alternative Investment Fund categories: I early-stage or socially desirable sectors; II private equity, debt and fund of funds; "
              "III complex trading strategies, hedge funds among them", None, "rule",
              "ASSUMED: research notes 'India market alignment for Astra', market_infrastructure_products.md section 4, from a secondary source (Zerodha support); "
              "the Alternative Investment Funds Regulations' definitions were not read", date(2026, 10, 31)),
    LawFigure("in_aif_pass_through_rule", "A Category I or II fund's unit holder is taxed on its income as if they had made it directly; its business income and "
              "business loss stay with the fund, and another loss passes only on units held at least 12 months", None, "rule",
              "ASSUMED: research notes 'India market alignment for Astra', indian_investor_tax.md section 8, which cites Income-tax Act 2025 s.224 and, for the "
              "categories and the fund-level business income, a secondary source (Corporate Professionals); the enacted Finance Act 2026 was not read", date(2026, 10, 31),
              applies_from=date(2026, 4, 1)),
    LawFigure("in_aif_cat3_tax_rule", "A Category III fund is generally taxed at the fund level, not passed through to its unit holders", None, "rule",
              "ASSUMED: research notes 'India market alignment for Astra', indian_investor_tax.md section 8, from a secondary source (Corporate Professionals); the "
              "fund-level character rules and tax deduction were seen at secondary level only", date(2026, 10, 31)),
    LawFigure("in_sif_tax_rule", "A Specialised Investment Fund is taxed as a mutual fund by its orientation: an equity-oriented strategy at the equity capital gains "
              "rates, any other at slab on its gain", None, "rule",
              "ASSUMED: L200-6 India edition (Dec 2026) section 4, a learning document; the strategy's own orientation is what a person records from its document, and no "
              "Income-tax text or circular on a SIF's treatment was read", date(2026, 12, 6)),
    LawFigure("in_derivative_income_rule", "Income and loss on specified derivatives, such as an index hedge, is non-speculative business income of the person who "
              "trades them, taxed at slab, and a loss does not join the capital loss buckets", None, "rule",
              "ASSUMED: research notes 'India market alignment for Astra', indian_investor_tax.md section 4, which cites Income-tax Act 2025 s.66(31),(33) for the "
              "speculative definition and states the F&O loss treatment as an inference; the Act's own text was not read here", date(2026, 12, 6),
              applies_from=date(2026, 4, 1)),
    LawFigure("in_fifo_rule", "Cost and holding period of securities held through a depository are worked first in, first out, account by account", None, "rule",
              "ASSUMED: research notes 'India market alignment for Astra', indian_investor_tax.md section 3, which cites Income-tax Act 2025 s.67(7)(c); the account by "
              "account reading rests on a tribunal summary, and no primary source was found for mutual fund units held outside a demat", date(2026, 10, 31),
              applies_from=date(2026, 4, 1)),
    LawFigure("in_no_wash_sale_rule", "No fixed window disallowing a loss on a rebuy was found. A rebuy is never called safe: the general anti-avoidance rule may "
              "apply, and any review window is the product's own choice", None, "rule",
              "ASSUMED: research notes 'India market alignment for Astra', indian_investor_tax.md section 5: secondary sources agree there is no wash-sale rule and the "
              "Income-tax Act 2025 sections read there (ss.67-92, 108-121, 175) contain none; ss.179-180 are the anti-avoidance test; no ruling on an immediate "
              "rebuy was found", date(2026, 10, 31), applies_from=date(2026, 4, 1)),
    LawFigure("in_same_day_netting_rule", "A same-day sale and rebuy of one security in one demat nets and may be treated as speculative, so the product blocks it", None, "rule",
              "ASSUMED: research notes 'India market alignment for Astra', indian_investor_tax.md section 5, a recommendation resting on the speculative transaction "
              "definition (Income-tax Act 2025 ss.66 and 113); exchange netting mechanics were not verified from a primary source (marked unconfirmed)", date(2026, 10, 31)),
    LawFigure("in_bonus_stripping_rule", "A loss is ignored where securities or units were bought within three months before a bonus record date and the original "
              "holding is sold within nine months after it while bonus units are kept", None, "rule",
              "ASSUMED: research notes 'India market alignment for Astra', indian_investor_tax.md section 4, which cites Income-tax Act 2025 s.175(9)-(10); this build "
              "read the notes, not the Act", date(2026, 10, 31), applies_from=date(2026, 4, 1)),
    LawFigure("in_gaar_threshold", "ASSUMED: Aggregate tax benefit in a year up to which the general anti-avoidance rule is not applied", 30_000_000, "INR",
              "ASSUMED: research notes 'India market alignment for Astra', indian_investor_tax.md section 5, which cites rule 10U of the 1962 Rules through a "
              "secondary source (TaxHeal); the 2026 Rules' equivalent was not checked (marked unconfirmed)", date(2026, 10, 31)),
    # -- India: the one incident-reporting clock the product works (B-477, `incidents.py`). Assumed and for counsel. No clock under SEBI's
    # cyber framework (CSCRF) or an exchange's continuity norms is held here, because none was read for the build.
    LawFigure("in_cert_in_report_hours", "ASSUMED: A cyber security incident is reported to CERT-In within this many hours of noticing it", 6, "hours",
              "ASSUMED: research notes 'India market alignment for Astra', kyc_aml_data_cyber.md, which cite the CERT-In Directions No. 20(3)/2022-CERT-In "
              "(28 Apr 2022): incidents of the kinds in its Annexure I reported within 6 hours of noticing; the L200-4 India edition (Nov 2026) section 8, a "
              "learning document, states the same six hours and says to verify current versions. This build read neither the Directions nor Annexure I",
              date(2026, 10, 31)),
)

VERSIONS: dict[str, tuple[LawFigure, ...]] = {}
for _f in ALL:
    VERSIONS[_f.key] = tuple(sorted((*VERSIONS.get(_f.key, ()), _f), key=lambda f: f.applies_from or date.min))
del _f


def get(key: str, today: date | None = None) -> LawFigure:
    """The figure, and for one set year by year, the version in force on `today` (the firm's date). Past every window
    it is the latest, which reports itself expired; before every window, the first, which reports itself upcoming."""
    versions = VERSIONS[key]
    if len(versions) == 1:
        return versions[0]
    if today is None:
        raise ValueError(f"{key} is set year by year: read it with the firm's today")
    for f in versions:
        if f.status(today) == "in_force":
            return f
    started = [f for f in versions if f.applies_from is None or f.applies_from <= today]
    return started[-1] if started else versions[0]


def value(key: str, today: date | None = None) -> float:
    figure = get(key, today)
    if figure.value is None:
        raise ValueError(f"{key} is a date, not an amount")
    if figure.unit in ("bands", "tiers", "rates", "amounts"):
        raise ValueError(f"{key} is a table of {figure.unit}: read it with {figure.unit}()")
    return figure.value


def rates(key: str, today: date | None = None) -> tuple[float, ...]:
    """A list of rates a person may be on, lowest first."""
    figure = get(key, today)
    if figure.unit != "rates":
        raise ValueError(f"{key} is not a list of rates")
    return tuple(float(r) for r in figure.value)


def amounts(key: str, today: date | None = None) -> tuple[float, ...]:
    """A list of amounts, in the order the source gives them."""
    figure = get(key, today)
    if figure.unit != "amounts":
        raise ValueError(f"{key} is not a list of amounts")
    return tuple(float(a) for a in figure.value)


def bands(key: str, today: date | None = None) -> list[tuple[float, float]]:
    """A table of (upper bound, rate), lowest band first; the top band's bound is infinity."""
    figure = get(key, today)
    if figure.unit != "bands":
        raise ValueError(f"{key} is not a table of bands")
    return [(float("inf") if bound is None else float(bound), rate) for bound, rate in figure.value]


def tiers(key: str, today: date | None = None) -> list[tuple[float, ...]]:
    """A table of tiers, lowest first: (upper bound, then the amounts the tier adds); the top tier's bound is infinity."""
    figure = get(key, today)
    if figure.unit != "tiers":
        raise ValueError(f"{key} is not a table of tiers")
    return [(float("inf") if row[0] is None else float(row[0]), *row[1:]) for row in figure.value]


def cited(keys: list[str] | tuple[str, ...], today: date) -> list[dict]:
    """The figures an answer used, each with its source, as-of date and whether it is in force on `today`."""
    return [get(k, today).view(today) for k in keys]

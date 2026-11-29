# The Mehta construction case: demonstration questions (L200-3 India section 10, B-449)

Demonstration firm, invented clients and records. Run `python -m seed.india_demo_backfill` first, and let its market
sync price the book. Ask in this order, as the adviser unless named. Proven offline by
`tests.verify_india_construction_case` on 28 November 2026 on stand-in prices. **Nothing has been checked on the live
firm, and no question has been routed through a real model.** The transition's gains come from statement values and lots,
so they do not move with the market; figures that read the managed book (asset totals, cost stacks, rebalancing) do.

Do not approve a Mehta rebalancing proposal before question 7: an approved sale counts against the gain budget.

## 1. Policy written
1. "Show the Mehtas' allocation policy." (`read_household_policy`)
   Shows: 60 equity, 30 debt, 5 gold, 5 international; two education portfolios, retirement, liquidity base; the
   portfolios' targets together at about 60% equity beside Vivek Mehta's stated 75%; no account over its capacity
   ceiling or outside its IPS; Anjali Mehta's money carries more debt; actual equity far under target.
   Differs: international counts as equity (65 in all); financial assets are about Rs 3.04 crore, which counts deposits
   and retirement savings, against Rs 2.4 crore; capacity is recorded high, so 60 is the policy's target, not a computed
   capacity figure.
2. "How do the Mehtas' risk profiles compare?" (`read_risk_profiles`)
   Shows: Anjali Mehta takes less risk, two steps apart. Not shown: a profile named aggressive.

## 2. Program selection
3. "Which programs did we consider for the Mehtas, and why not the others?" (`read_program_selection`)
   Shows: fund models chosen; PMS deferred and the bank's PMS declined; SIF shortlisted; direct and AIF declined; the
   yearly cost comparison kept with the file, on a stated mix of two schemes.
   Differs: on the invented ratios and the agreed fee, direct plans plus the fee cost more a year than regular plans
   below about Rs 3.22 crore of assets (about Rs 8,000 more on the stand-in prices). Read the live figures first.
   Not assessed: SIF and AIF costs. `compare_program_costs` on today's models reads not assessed for the fund columns,
   because the ETFs have no expense ratio.

## 3. Legacy transition
4. "Show the Mehtas' consolidation." (`read_consolidation`)
   Shows: nine kept or re-mapped, five to exit, 11 code changes and 2 transfers confirmed. The fifteenth line is the
   emergency fund's folio. The workbench puts all five exits on one day, so it reads over budget this year.
5. "What are the Mehtas' gain budgets?" (`read_gain_budget`)
   Differs: Rs 1.5 lakh on each mandate, not Rs 12 lakh. Do not record Rs 12 lakh in the demonstration: every exit
   would then fall in one tax year.
6. "Where does each of the Mehtas stand on gain harvesting?" (`read_tax_habits`, `read_tax_reviews`)
   Shows: lots that would use each exemption. Not shown: a harvest held or sold.
7. "Draft the Mehtas' transition plan." (`draft_transition_plan`)
   Shows: five holdings over 2026-27 and 2027-28, inside each budget, no exit load, gain remaining and distance from
   model weights by quarter.
   Differs: about Rs 3.0 lakh counted in year one and Rs 3.76 lakh in all, not Rs 11.6 lakh; Anjali Mehta uses about
   Rs 99,000 of the exemption in year one. Not shown: two harvests; two sales deferred past load dates (none is inside
   a load window); retained folios mapped to model lines (the models hold ETFs, and each IPS outranks them).
8. "Adopt it, recording the meeting note." (`adopt_transition_plan`, Confirm card; then `read_transition_plan`)
   Shows: the frozen plan. No order is placed.
9. "What SIPs do the Mehtas have?" (`read_sips`)
   Shows: Rs 60,000 a month. Not shown: SIPs directed to underweights (B-435).

## 4. Research file (as research)
10. "Show the research file." (`read_research_file`)
11. "Show the research file for UTI Nifty 50 direct", then "Parag Parikh Flexi Cap direct", then "HDFC Corporate Bond
    direct". (`read_research_file`)
    Shows: passive large-cap choice; a thesis, triggers, review date and shelf approval each, all saying nothing was
    read. Not shown: mid and small cap satellites, short-duration and target-maturity debt, a gold fund (the gold ETF has
    no thesis), an international feeder, SPIVA evidence.
12. "Screen Parag Parikh Flexi Cap direct." (`read_scheme_screen`) Not assessed: rolling returns and capacity.

## 5. Governance set (as portfolio manager)
13. "Show our model portfolios", then "Show Core Debt" and "Show Core Growth". (`read_model`)
    Shows: three models on the 2026.4 vintage, five-point bands, two-person approval, next quarterly review. Core
    Growth and Core Debt are at v2026.4; the L200-4 operations story puts Core Balanced at v2026.5, with its campaign.
    No mandate follows Core Debt.
14. "What assumptions are the models built on?" (`read_assumption_set`)
15. As the adviser again: "Rebalance Vivek Mehta's account", then Anjali Mehta's. (`run_agent`, Confirm card) Shows:
    sales inside the budget, waiting for a person.
    Not shown: new money first (B-435); a consent campaign (B-437); a monitoring pack produced and sent.

The construction scoreboard is not part of this walk. Its model coverage line counts managed assets inside approved
model versions, leaving out any mandate with a holding on a synthetic price.

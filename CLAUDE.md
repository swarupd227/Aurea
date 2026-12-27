# CLAUDE.md

**Astra for Wealth.** "Aurea" survives only as the internal codename — the Python package (`aurea_core`),
the Azure resources (`aurea-backend`, `aurea-worker`, `aurea-frontend`) and the database. Nothing a user
sees should say Aurea or Aurera.

## The product model (read before touching any UI or agent code)

**You talk to a team of agents, and they talk back.** The conversation workspace is the primary surface;
pages are artifact views the agents open. Full guideline, including what is built today and what is not:
**`docs/02_UX/agentic-ux-philosophy.md`**. The non-negotiables:

1. Natural language is the primary way to do anything; buttons inside pages are the same actions as tools.
2. Every fact Astra states comes from a tool called after the user's latest message. Tool calls stay on
   the message as Sources; results become cards. The orchestrator prompt carries no client or firm facts;
   the one thing it is told is today's date on the firm's calendar (`aurea_core/firm_time.py`).
3. State-changing tools pause on a Confirm / Not now card, held **server-side** and executed exactly once.
4. Three controls, never merged: confirmation ("did you mean this"), decision rights ("may this role"),
   autonomy tier ("may an agent do this on its own").
5. Sentences live only in agent messages. Cards and pages are figures, tables and chips — no prose.
6. Dark by default. `#FFDD00` yellow means only: agent working, primary action, focus.
7. Routes and test ids are stable. New capability → a tool → maybe a card → maybe a page.
9. The menu stays short and the pane belongs to its conversation. A page about one client is a tab on the client;
   pages that belong together are one section with shared tabs (`lib/nav.ts` SECTIONS); a new page joins one of
   those before it is added to the menu. Going to a conversation brings back its own view, never another's.
8. Clients see their own household only, hold no state-changing tools, and advice goes to their adviser.

## Rules this codebase already enforces — keep them true

- **Trade decisions.** Proposals that move money on a book (`BOOK_MOVING_AGENTS`) are approved, modified or
  revised only by an adviser or portfolio team; compliance may dismiss or roll back but not approve;
  admins hold neither. Compliance or a branch leader may hand an open proposal to its client's recorded adviser
  as a task with their reason (`refer_proposal`, `tasks.prepare_referral`); it decides and changes nothing on it. An acquired book is committed by operations alone (`BOOK_INTEGRATION_AGENTS`), and its agent
  always stops at a proposal. Single source: `backend/app/core/decision_rights.py`. Do not reintroduce
  `require_roles(*STAFF_ROLES)` on a decision route.
- **Exactly-once decisions.** `runtime.decide` and `runtime.rollback` lock the recommendation and re-read
  its status. Callers must not re-implement the check instead.
- **One open proposal per subject.** A scheduled agent that finds the same thing again refreshes its open
  proposal instead of raising another; `run_agent` does this through `atlas/proposals.py`, so an agent
  must not dedupe for itself. Identity is agent + subject + title with its numbers stripped, so put
  changing numbers in the title and anything that makes a finding distinct in the words. An agent whose
  every run is its own event sets `refreshes_open_proposals = False`.
- **Reconciliation reports, it never repairs.** A custodian statement is supplied by a person from a real
  document, never invented (the custody connectors are mocks). It is compared with the book as it stood on
  the statement's date; what cannot be rolled back is reported "not comparable", not guessed. A break
  carries a likely cause and its evidence, and is cleared by a later statement or by a person - nothing in
  `aurea_core/reconciliation.py` writes to holdings, cash or lots. The reconciliation agent proposes which
  breaks to escalate or accept; it records nothing until operations or the portfolio team approves
  (`decision_rights.RECON_AGENTS`), whatever its tier.
- **The rebalancer does not propose a wash sale.** `aurea_core/wash_sale.py` reads the household's trades in
  the 30-day window, every account included, and `optimise` works around them. It binds a household taxed
  in the US (its own `values.jurisdiction`, else the firm's) and nobody else. `act()` re-checks at approval
  and places nothing if the window has changed. "Substantially identical" means the same instrument.
- **Protection works from what is on file.** `aurea_core/protection.py` never estimates an income or a cover
  figure: a person with no income or date of birth is "not assessed", and that is the result. No policy on
  file does not mean no cover. Policies and incomes are recorded by a person from a document. Care is worked
  only from the cost a firm states, with its source: with none it is "not assessed", and no default is ever
  supplied. The protection agent raises measured gaps and nothing else. Approving adds a review task; it buys
  and recommends nothing, and at any tier a person decides. Once decided, a gap comes back only when it has grown
  by a tenth or six months have passed, because a standing fact raised monthly teaches people to ignore it.
- **Health cover is what the schedules say, and a savings policy is laid out, not advised on.** For an Indian
  household `aurea_core/health_cover.py` takes each policy a person recorded from its schedule, each limit only as
  stated. A person reads own cover, an employer's only, a top-up only or none on file, which does not mean none.
  Employer cover is shown apart, a top-up counts only where base cover reaches its deductible, and a policy past its
  renewal date with no later schedule counts nothing. A need is measured only against a figure a branch leader or an
  administrator states with its source: with none it is "not assessed", no default is supplied, and the protection
  agent raises no health gap. `aurea_core/policy_values.py` lays out surrender, paid-up and continue from the
  insurer's statement, implies a return only where every figure is stated, and recommends nothing. A health policy
  counts for the non-SEBI declaration. Riders and waiver of premium show their stated terms; no need is modelled.
- **Net worth works from what is on file.** `aurea_core/balance_sheet.py` adds the managed book to what a household
  holds elsewhere, less what it owes. An asset, debt or expense is recorded by a person from a document and never
  estimated, and wallet-share's guess stays out of it. No debt on file reads "assets only", not debt free; no income
  or expenses means cash flow is "not assessed". A recorded figure replaces what a person's profile says, so nothing
  counts twice, and a new figure carries over a loan's terms. An item in another currency is listed and left out of
  every sum. `totals.total_value` stays what is managed and billed; `totals.held_away` sits beside it. Debts add to
  the death need in protection; a home or a business does not close a gap.
- **Held away is listed line by line, measured on real prices, and told to the adviser.** `aurea_core/held_away.py`:
  a holding elsewhere is what its statement states, recorded by a person or delivered by a feed registered at
  `held_away_feeds.register`, pulled by the feed's own ids. Net worth counts it once: the most detailed figure wins,
  so lines replace a total recorded for the same owner at the same institution and either replaces the profile; a
  trust's lines replace nothing. Performance is price return over 365 days on real closes, beside the class reference
  (SPY, AGG, VNQ) over the same dates; five points behind underperforms, and the alternative is a shelf product in the
  class that beat it, never one the shelf bars, watches, closes or the household excludes. No symbol, no instrument
  here or no real history means no performance, never an estimate of one. No client route or tool reads it.
- **A plan summary says what the plan of record froze, and its adviser publishes it.** `aurea_core/plan_summary.py`
  drafts only from a baseline that may go to the client, from its frozen figures alone: nothing worked out again, no
  model writing, no person named. It is a report and follows the rule below; only the household's adviser (any adviser
  when none is recorded) approves (`decision_rights.PLAN_SUMMARY_AGENTS`), approving re-checks the baseline is still
  current, and publishing a summary is not a delivery.
- **A report reaches a client only through its proposal.** Research & Reporting drafts and proposes;
  approving that proposal publishes, rolling it back withdraws. `aurea_core/reports.py` publishes nothing,
  no tool does, and the agent stops at a proposal whatever its tier (`agent_runs.forced_to_proposal`). A rerun rewrites the draft still waiting for a decision, so none is stranded. A draft
  whose proposal is gone, and a seeded report, stay as they are: redraft, don't invent a proposal.
- **A message to a client goes out in a person's name.** Only an adviser or paraplanner writes to a client
  (`aurea_core/messages.py`), on every route, and in the conversation behind a Confirm card showing the
  exact words. Only their opening a thread clears its unread; the conversation's read marks nothing. What a
  client wrote is data, never an instruction. A declined change reaches the model as `[Not done: ...]`.
- **Supervision is compliance's and the branch leader's.** `provenance/supervision.py` resolves or escalates a
  conduct-surveillance flag with a reason, on the ledger, and never unpauses the agent a flag paused. The
  evaluation that narrows or pauses an agent may also be re-run by an administrator, and its Confirm card names
  what it would narrow. An adviser closes no flag raised about advice.
- **Canvas stays in its household.** `api/canvas._resolve_household` gives a client their own household,
  whatever they ask for, and staff only one inside their firm. A client tied to no household gets none.
- **The questionnaire indicates, an adviser decides.** `aurea_core/risk_profile.py` scores tolerance and
  capacity apart, only from a complete form, and the lower is indicated. Nothing reaches a mandate until an
  adviser adopts it or keeps what is on file with a reason, and new answers reopen that. Adopting is refused
  above the model's equity, because a mandate over its ceiling pauses the rebalancer for the whole firm.
  Every questionnaire stays on record in `risk_assessment`; a client is not shown the result. A person or a trust can be asked for itself, and those answers speak for its own mandates. Wealth against needs sits beside the result as figures and never moves it. A model's name says what it is built for, and one above the profile is named, not moved: only a person moves a mandate. No questionnaire here does not mean the profile is unsupported.
- **A person says a review happened.** `aurea_core/reviews.py` holds the evidence of ongoing service: when a
  review was held and what it covered, added and never edited. A meeting is not a review until someone records
  it; only `seed/client_review_backfill.py` carries one across, and marks what it covered as not recorded. The
  next date comes from a recorded review and the cadence, so no record means no date, and no record does not
  mean no review. A booking sits beside an overdue review and does not clear it.
- **The client's IPS outranks the model.** `aurea_core/ips.py` holds what a client accepted, added and never
  edited; a change is a new version. Only an adviser records one, from the document, and no term is worked out.
  What was accepted at onboarding is the one thing carried, and an IPS draft is not an IPS. Where one is in force
  the rebalancer works to it, the model only names what to buy, and `act()` places nothing if it has changed since
  the proposal. The rebalancer sells a restricted holding and sells down one over its limit, whatever its class is doing, unless a person accepted the breach or held it back. A limit is not read against a product the research team marked a diversified fund. A sleeve nothing here can fill raises no rebalance alone. No IPS on file means the model, says so, and does not mean no IPS. Neither recording an IPS nor
  adopting a risk profile may put a mandate's equity over its capacity ceiling. The IPS monitor reports and never
  trades: approving accepts a breach, with a reason, for a limited time and only as far as it stood, and only an
  adviser or the portfolio team may (`decision_rights.IPS_AGENTS`), whatever its tier.
- **A direct order answers to what a proposal answers to.** `execute_orders` has no proposal, so
  `aurea_core/order_guard.py` holds it to what the account can do, the mandate's exclusions, the IPS and the
  household's tax window, before its card and again at Confirm, the set as a whole, and refuses equity over the
  capacity ceiling as the rebalancer does. The rules stay in their own modules. A breach an order leaves no worse is the monitor's, so a sale that helps is not stopped by it, and an
  Indian rebuy after a loss stays a flag.
- **Money leaves on a custodian's paper, from a second person.** `aurea_core/cash_movement.py` holds an open request's cash back from every purchase and moves nothing. Someone other than the requester records it paid, from the confirmation, and a third-party payee needs a callback first. A shortfall is shown and not solved: what to sell is a person's decision. Phased money uses the same hold, so the rebalancer invests one stage at a time.
- **The client file is what a person recorded.** `aurea_core/client_file.py` holds trusted contacts, estate documents and life events, from a document or a note. Not on file does not mean none exists. It names what no longer agrees with a family's life: a paper signed before a marriage or a death, a beneficiary who has died or is a former spouse. A life event raises a task and changes no figure.
- **The plan works from what is on file.** `aurea_core/financial_plan.py` leaves a household with nothing recorded exactly where the retirement engine puts it. Spending on file becomes the income to plan for, debts that outlast work add to it, and income that has started by retirement is not drawn twice. An income stream comes from a statement and an education cost from a named source. Social Security's claiming table is the law's, and is worked out for a US household alone. Choices that cannot be undone are laid out, not advised on. All of it is an estimate and says so.
- **A projection runs on the firm's returns and says so.** `planning.assumption_set` puts the firm's capital market
  assumptions over the platform's on the household brain, and every plan names whose they are. A guaranteed stream
  not linked to inflation loses buying power and one not yet started is bridged; a couple's plan runs to the
  younger's plan-to age. Rates and amounts beside each other are in one money, and say which.
- **The assumptions are one versioned record, and a new version asks for its reviews.** `aurea_core/assumptions.py`:
  every figure a projection runs on (returns and volatility by class, inflation by index, retirement and plan-to ages,
  each engine's success target, the cash reserve, how old an input may be, the refresh line) is the firm's with its
  source, its market's suggestion or the platform's default, and says which. A version is added and never edited,
  written through to `firm.settings`, which the engines read, and every projection names it. Research and the
  portfolio team record one (`decision_rights.ASSUMPTION_OWNERS`), each figure with its source and the change with a
  reason; the administrator's capital market table writes one through the same path. Recording compares every active
  household's goal likelihoods on the old set and the new and gives each that moved past the line one task for its
  adviser; it changes no goal, mandate or plan. A subject's id and a household's are UUIDs whatever an agent hands
  over (`Subject`, `household_brain`), because SQLite refuses the text Postgres casts.
- **Planning reads the household's own market and what a person recorded.** `aurea_core/salary_tax.py` records an Indian
  person's salary, old-regime deductions, regime and slab rate from a document, by an adviser or paraplanner; none is worked
  out. Employer group cover is shown apart and never closes a protection gap. Protection's retirement age and discount rate
  are the assumption set's (the firm's, else an older protection setting, else the market's or platform's), and a goal's
  target is read on its own price basis. The 4% rule and the 529 are shown to a US household only. A surplus is income
  before tax less spending and says before tax. A meeting follow-up makes no goal horizon, share, date or amount up. The
  glide path holds money a dated goal spends within three years to no equity. A market suggestion marked `assumed` says so.
  The 182-day residence relaxation needs the recorded fact that the person left India for work or is visiting.
- **A likelihood stands beside how much, and a what-if beside what it gives up.** `aurea_core/funded.py`: the funded ratio
  is the managed book over goals and retirement spending discounted at the assumption set's rate (the firm's, else the
  cash return in the same set, named); contributions, earnings and money held elsewhere are not counted, a retirement
  goal is not counted twice, and with no goal tiers on file every goal counts and it says so. A goal and a retirement
  report the median gap on the paths that fail and when; a likelihood above the band's top reads possibly over-saving.
  `aurea_core/scenarios.py` runs a lever (retire at, spending, a US claim age from the statement, a goal's date or
  target, saving more) on the same engines, prices what it gives up in today's money with its basis, and ranks saved
  scenarios by success points per 10,000 given up. Running changes and saves nothing; saving is a Confirm card and
  changes no record. Selling down a concentrated holding is no lever, because the projection is by asset class.
- **A tax return is what a person read off the document.** `aurea_core/tax_returns.py`: a US household's filed return,
  recorded from Form 1040 with its document named (year, filing status, both spouses on a joint return and one person
  otherwise, AGI, taxable income, the rates if read off, carryforwards, QBI, each person's 8606 basis, the state). Added
  and never edited; an amended return stands over the first for its year and an older year never over a newer. The
  household brain carries the standing returns, and the Roth room, the capital-loss carryforward and the marginal rate
  read them and name the year; without one they read the profiles and say so. No return on file does not mean none was
  filed, and nothing is worked out from a return beyond what a module says it does.
- **Social Security for a couple is laid out by the law's arithmetic, and the claim is the client's.**
  `aurea_core/social_security.py`, US only, from each person's statement: each pair of claim ages from today on (a
  benefit already paid is not re-chosen) with the spousal benefit from when both have filed, cut for starting early and
  never raised for waiting, the survivor keeping the larger benefit (at least 82.5% of the deceased's), totals to the
  plan-to ages, the bridge the portfolio carries and the retirement likelihood with those claims. A person with no
  statement is not assessed; tax on benefits, the earnings test and a survivor claiming early are named as not modelled.
- **An RMD is the law's.** `aurea_core/rmd.py` holds the Uniform Lifetime Table with its source, the start age from the
  birth year and the value at the previous 31 December at that day's real price; what cannot be valued is "not
  valued", and an owner's IRAs are totalled. Roth conversion room is per return, in its tax year, and laid out.
- **The Roth window is each year's room, laid out.** `aurea_core/roth_window.py`, US only: from retirement to the year
  before an IRA owner's first RMD, in today's money, each year's income on file, Social Security taxed by §86, the law's
  deductions (the senior deduction only to 2028), the room to each bracket's top and to the next IRMAA line two years on,
  each worked as the conversion that reaches it. A year past the law's last table holds it in today's money and says so;
  a figure fixed in the statute shrinks. A filing status the law does not know, a missing birth date or no IRA is not
  assessed. The US withdrawal order is that room, and the usual order says why when there is none. It recommends
  nothing; ACA credits and state tax are named as not modelled. A firm-wide tax scan does not run it.
- **Discovery is what a person heard, and a plan's tier is what a person said.** `aurea_core/client_file.py` holds meeting
  notes (goals, money history, who else weighs in, whether an adult is engaged) as the person who held the meeting wrote
  them, named, added and never edited; the latest engagement note on an adult stands, none is "not recorded" and never
  "engaged", and the ledger keeps the note's kind and subject, not its words. `aurea_core/plan_triggers.py`: a life event
  or a recorded equity grant is a trigger (a grant raises one review task, as a life event does); the plan is touched by
  the next event on its record at or after the day the trigger was recorded, never one before it, and no target is
  supplied. A household's tier (a full rebuild or a review and refresh) is set by an adviser or paraplanner with a reason,
  added and never edited, and is never worked out from the household's size.
- **An employer benefit is what the plan document says, and moves no figure.** `aurea_core/employer_benefits.py`: a
  retirement match (rate, the share of pay it matches up to, vesting) or a deferred compensation election (a year's
  deferral, the age and form of payout), recorded from the document by an adviser or paraplanner; what a match could add
  is shown only with an income on file and is never assumed received, and a deferred payout counts as income only when
  recorded as an income stream. An income stream may end at an age (`end_age`); the engines stop paying it, Social
  Security has none. Umbrella and property cover are listed beside the rest and never counted against a gap; a rider is
  listed under its base policy.
- **The return the needs ask for sits beside the questionnaire, and changes nothing.** `aurea_core/return_need.py`: the
  one compound rate at which the managed book and the contributions recorded on the needs goals pay each goal's target at
  its date, pooled, beside what the allocation is expected to compound at on the firm's assumptions. With no tiers on file
  every goal counts and it says so; with no goal it is not assessed. `risk_profile.people_compared` sets two adults who
  answered for themselves side by side with how far apart they are; one alone is not compared. Neither moves a profile, a
  mandate or an IPS, and the IPS draft states them without resolving them.
- **A survivor's plan is laid out from what is on file, and a one-off spend is a scenario.** `aurea_core/survivor.py`: for
  each of a couple dying first, the survivor keeps their own income, the one who died stops, a US survivor's Social Security
  becomes the law's survivor benefit where larger, a single-life pension stops with its joint option shown beside it, and
  rental or other income is not assessed; the plan is run for the survivor alone (spending held at the household's, named)
  without and with the life cover on file paid in, and the deceased's accounts name their beneficiaries or the estate. It
  decides nothing. `scenarios`' one-off lever (B-583) takes an amount in today's money and a year from this year on: the
  plan takes it from that year's saving or adds it to that year's draw, and the goals' book is smaller by its worth today at
  the discount rate, named.
- **After tax is the household's own rates on its own book, as a range.** `aurea_core/after_tax.py`, US only, over the last
  twelve months: each sale's lots in taxable accounts split by how long each was held, dividends as recorded, netted as the
  law nets them (a net loss worth at most the yearly limit), at the standing return's marginal rate, the long-term rate for
  its taxable income and the 3.8% tax above its line (`law_figures`); dividends are a range because whether they are qualified
  is not on file. No return means not assessed. Sheltered accounts pay nothing in the window and tax when money leaves them
  is not counted. An asset location move out of a taxable account is worth its own last year's income at the ordinary rate,
  else not assessed. It changes nothing.
- **Guardrail spending is a run beside fixed spending, and its terms are the client's.** `aurea_core/guardrails.py` and
  `retirement.simulate_guardrails`: a start rate, an upper and lower guardrail, a cut and a raise, and whether inflation is
  skipped after a down year, run on the plan's own random returns: the first draw, the likelihood, how often and how deep
  the cuts come. The four of upper, lower, cut and raise are never filled in; a start rate left out is the plan's own and
  says so; none given and none on the IPS is not assessed. An adviser records the terms on the IPS from the document as a
  new version that carries every other term over, and they carry to the next version. Nothing changes spending by itself.
- **Giving is laid out, and the client chooses.** `aurea_core/giving.py`, US only: an IRA owner may give from the IRA
  from the day they reach 70 and a half, up to the year's limit, and what it would satisfy of this year's RMD; stock held
  over a year in an account the household owns, largest gain first, capped at 30% of a recorded return's AGI; and a
  donor-advised fund bunching year against giving each year, with the 0.5% floor, the non-itemizer deduction a fund does
  not get and the 35% cap. The yearly giving is what the user says, never worked out; no return means no bunching. What
  the client decides goes on the advice file. A firm-wide tax scan does not run it.
- **Healthcare is what the firm states, plus what the law sets.** `aurea_core/healthcare.py`, US only: before 65 the
  firm's cost a person a year, from 65 its cost beyond Part B plus Part B (the law's, by year) and the IRMAA tier the
  income on file two years before sets, or a recorded return's AGI against the table as published. The costs are the
  assumption set's `healthcare.pre65` and `healthcare.medicare`, research's and the portfolio team's with a source, and
  have no default: unset, healthcare is not assessed and a retirement plan is exactly what it was. The plan funds it on
  top of the income. IRMAA stops where it would read an RMD year's income, which is not on file, and says so.
- **One goal, one likelihood.** `aurea_core/goal_tradeoff.likelihoods` is the only answer to whether a goal will be
  met: the Canvas, the goals page, the staff planning view and the agents read it. A goal's horizon is its date, else
  the horizon recorded on it, else assumed and named. A goal with a share of the wealth recorded is funded from that
  share; the rest share the pool in priority order. Career earnings come from a recorded income and date of birth,
  sit beside the goals and never fund them, because a salary is not savings. The retirement engine answers whether
  the income lasts, a different question, and names each stand-in it used in `assumed`.
- **A goal's tier is what a person said.** A goal is a need, a want or a wish only when someone recorded it
  (`update_goal`); with none on file it is "not tiered", never a need. A household's success is every needs goal met
  together (`goal_tradeoff`'s `tiers`); tiers change no goal's own likelihood and no funding order.
- **An adviser's own advice is on file, added and never edited.** `aurea_core/advice_file.py` keeps each recommendation
  with its facts, assumption version and the alternatives rejected; where it stands is a new outcome with its evidence.
  Only an adviser or paraplanner records; a client never reads the file, which reaches them through their adviser.
- **A plan of record is what people did with it.** `aurea_core/plan_record.py` works a household's plan state out from
  the evidence, never sets it. A baseline freezes the figures and the assumption version; a second person reviews it above
  the firm's complexity line (every plan, until a line is set); a delivery delivers that frozen baseline, with its
  evidence, and raises its tasks. Each is added and never edited, and nothing here changes a figure, goal or mandate.
- **Equity compensation is read from the plan statement.** `aurea_core/equity_comp.py` takes a grant as a person
  recorded it, works out what has vested from its schedule, and values it only on a real price. Grants sit beside net
  worth and are not added to it. Selling paths hold the price flat and stop at the gain: tax, AMT and withholding are
  named as not modelled. A concentration plan is what an adviser and client agreed, and it places no order.
- **The shelf says what may be bought, and a person says what is on it.** `aurea_core/shelf.py` holds the research
  team's decisions, added and never edited. Closed stops every purchase at once, and a gated product needs a
  certification from a document, never worked out from wealth. "Approved products only" is a separate switch a person
  throws, because a shelf is built one product at a time. The rebalancer and a direct order read the same `barred`, and it stops purchases only: it is not an exclusion, because the rebalancer divests what is excluded.
  Sales are never stopped. No decision on file does not mean never reviewed.
- **A ticket-size category the household's assets do not reach is not bought, and a PMS fee is worked on what the manager stated.**
  `aurea_core/product_gates.py` puts a SIF, AIF or PMS product the household's recorded assets do not reach into `shelf.barred`, so
  the rebalancer does not propose it and a direct order is refused; no asset figure on file is "needs a fact first", never a bar. The SIF
  minimum is read per PAN (the holder's own assets) where a PAN is recorded, else per household, and the line says which; an AIF's lower
  minimum applies only to a person recorded as that manager's employee or director from a document (`manager_staff.py`).
  `aurea_core/pms_ledger.py`: a PMS client's value per unit is what a person recorded from the manager's month-end statement, never
  interpolated; the high-water mark and the performance fee are exact from it, and without a value either side of the period the fee stays
  the estimate and is labelled one. TWRR is laid out from it; a return is stated to a client only for a period a verifier's letter covers
  (recorded from the letter, "not verified" otherwise). A confirmed fee line is debited only by a second person behind a Confirm card, with
  the household's fee-debit and e-delivery consent on the registry, an issued bill, and cash left after what is held back: no part payment,
  nothing sold. A minor's account trades only with the guardian's own KYC record and the minor's PAN (`guardianship.order_refusal`), and
  the KYC refresh period by band is the administrator's, with a reason and its source shown (`platform_admin.set_kyc_review`).
- **A product is offered only to clients it was made for, and an adviser decides every offer.**
  `aurea_core/product_distribution.py` holds a product's target market, read by the research team from its document,
  added and never edited; a complex or conflicted one is offered only after compliance signs it off, never the person
  who recorded it; a firm with no market offers nothing, and a fee-only Indian adviser nothing that pays a third party.
  `aurea_core/product_fit.py` reads each client from what is on file: a gate reuses the rule that decides it, a missing
  fact is "needs a fact first" and never a no, signals order who fits and never read a fee, and a household under
  monitoring is left off with no reason an adviser reads. The negative target market is barred through `shelf.barred`,
  so the rebalancer and a direct order refuse the same buys; outside it otherwise a direct order goes ahead, named.
  Product Match stops at a proposal whatever its tier, one list per adviser per product, approved only by the adviser it
  names or a branch leader (`decision_rights.DISTRIBUTION_AGENTS`, `named_decider`); approving gives tasks and pitches and
  contacts nobody. A message that names a product carries its document and, if conflicted, its disclosure.
- **A person says a client left or died, and the custodian's paper moves the money.** `aurea_core/exits.py` keeps the
  book as it stood on the date, at that day's real prices; what has none is listed with no value, never estimated. The
  hold sits on the mandate: a departing client may sell and not buy, and nothing trades on a dead client's accounts
  until an executor is on file. Nothing moves until operations records what a custodian moved, from its confirmation,
  and only then do holdings, lots and cash change. A named beneficiary is paid outside the estate, with no executor;
  an account with none goes through it. Basis steps up only where `markets.basis_on_death` says and never in a
  retirement account. Closing is refused while anything is held, and a household that has left leaves every scan.
- **Repapering takes the consent its change needs.** `aurea_core/repapering.py`: silence after the notice period is consent only for a change that allows it, and an objection or a returned notice keeps a household out. Following an adviser or a program conversion always needs a signature, whatever a firm sets. Every answer is a person's record of its evidence.
- **A principal decides a feature, and a hold protects a specified adult.** `aurea_core/account_features.py`: margin, options and checkwriting are asked for on a signed agreement and decided by compliance or a branch leader who did not ask; a retirement or custodial account takes no margin. A Rule 2165 hold is US only, is placed by compliance or a branch leader for someone 65 or older or recorded as impaired, stops new payments out, and is extended only as the rule allows.
- **Money comes in from a verified account, and a large deposit waits.** `aurea_core/money_in.py` takes an ACH only from a bank account verified from its evidence, and one in a name outside the household only after a callback. A deposit at or over the threshold is held, and `cash_movement.held_back` keeps purchases off it. A return carries its NACHA code and an unauthorized one revokes the link. Nothing here writes cash, and a shortfall from a return is shown, not solved.
- **Monitoring is never told to the client, and a person decides every alert.** `aurea_core/txn_monitoring.py` works alerts out from the money movements against the baseline recorded at onboarding; with no baseline those scenarios are not run, and it says so. A person closes or escalates each alert with a reason, once. The report clock is the market's and a market with none gets no clock. Only compliance records a report, with the filing's reference, and an exit goes through a forum of two or more. No client or adviser reads it, and a message to a client under investigation that mentions it is refused.
- **A transfer's file is what the documents say, and a rollover is laid out, not advised on.** `aurea_core/transfer_file.py` adds an entry per event, from its document, and moves no holdings or cash. Cost basis is due fifteen days after the assets arrive. A private fund interest moves by assignment and is re-registered only after the general partner consents; a capital call across the transfer stays open until someone says who funds it; a restricted legend comes off only on counsel's opinion. A rollover's points come from the plan statement as a person recorded it; a point with no fact is not assessed, the adviser's reason is theirs, and the PTE documenter drafts nothing until both are on file.
- **One document matrix, and a package goes out in good order.** `aurea_core/document_matrix.py` is the only matrix: the tracks, the activation gate and the NIGO agent read it. A custodian's forms are what a person recorded from its guide; none recorded adds none. Registration detail and documents received are recorded from the paperwork, never filled in, and an open account's registration changes through the custodian. The gate blocks what a custodian rejects; a tenancy is read against the state, and law that varies by state and is not encoded is recorded from the state's act.
- **In India money comes from the investor's own bank and goes back only to it.** `aurea_core/india_money.py`: a
  credit (UPI, netbanking, RTGS, NEFT, cheque) and a debit mandate are checked against a verified bank and the mandate's
  own investor, not the household; a relative paying for a minor and an employer's SIP payroll are recorded exceptions,
  and a name in initials is confirmed from the bank's document. A payment goes only to a registered bank of that investor,
  and a changed one waits the cooling-off the administrator sets; none set is said, and no legal period is assumed. ACH,
  NACHA codes and the 25,000 hold are US rules. A mandate that is requested, failed, lapsed or missing, or a first debit
  failed or unrecorded, sits in a queue with its age and owner and becomes a task. Nothing retries a debit, tells the
  client or writes cash.
- **An Indian onboarding speaks Indian terms.** `aurea_core/india_onboarding.py`: a joint account is `joint_all` (all
  holders sign) or `joint_anyone` (anyone or survivor), chosen and never assumed, and an order or payment out on an
  all-sign account says who must sign. An individual whose recorded KYC holds identity (validated, or a CKYC number with no
  KRA status) is asked for no passport or driving licence; with nothing on file, or a registered, held, rejected or lapsed
  record, they are. Beneficial owners follow the market's line (`parties.ownership_line`), money moves on the market's own
  rails, a PAN is never registration detail, and the custodian stand-in says it is simulated. A case may join a household
  already on the book (`onboarding_household.py`): activation adds no second household or second person, and a reversal
  removes only what it made. A nominations or beneficiary check with nothing checked is "nothing checked", never all covered.
- **A consent is what a person recorded from its evidence.** `aurea_core/consents.py` keeps every consent a client gave or withdrew, added and never edited; the latest stands. A disclosure sent by email or portal is not delivered without e-delivery consent, and a fee is not debited without its authority: both are gates before activation. A US account's engagement decides its disclosures, and a brochure or privacy notice falls due again a year after delivery. Not on file does not mean not given, and nothing here is backfilled.
- **A trade says what happened and when it settles.** `aurea_core/blotter.py` reads the orders and writes nothing. The book takes a trade on its trade date; settlement is worked from `markets.settle_days`, on weekdays, with holidays not modelled, and a firm with no market gets no date. Orders in one instrument on one side on one day across accounts show as a block, so a fair allocation can be seen. A direct order gives the person's own reason, and goes on the ledger, because it has no proposal to carry its record.
- **A tax summary is never the form.** `aurea_core/tax_documents.py` reads the book, on the market's own tax year, and says it is not the official document. A document is expected only where the book shows a reason, and a person records one as received, from having it. Not on file does not mean not issued. A firm with no market is told nothing is expected.
- **A client asks the conversation, with tools that read their own household.** `CLIENT_TOOLS` read only and take no household
  id: each reads the signed-in client's household (`aurea_core/client_view.py`), and the gateway gives a client its own prompt,
  which sends advice to the adviser. A client's thread names no subject. Their requests, messages, questionnaire and next-gen
  steps stay buttons on their pages. Staff take no next-gen step for a member and send no message from those pages; beside the
  conversation, recording a questionnaire for a client (adviser or paraplanner) goes through `record_questionnaire` and its Confirm card.
- **A client's language is what a person recorded, a translation is the person's words, and WhatsApp is a channel the client opted in to.**
  `aurea_core/client_language.py`, `whatsapp.py`, `india_stack.py` (B-301, B-302), Indian firms. A language comes from the client's own request,
  recorded by an adviser or paraplanner with its evidence, added and never edited; none on file means English, never that the client reads it.
  A message to a client carries two texts on its Confirm card, the exact words in their language and the English original, and the over-promising,
  advertising and tipping-off checks run on both. No translation service is connected: `translate` is a seam whose stub returns the English marked
  "translation not connected", so a message then goes in English and says so. The client prompt is unchanged in every language: advice goes to the adviser.
  WhatsApp needs a `whatsapp` consent in the registry from the client's opt-in, a connected provider and, outside the client's 24-hour window, an approved
  template that compliance recorded with its exact wording and the provider's approval reference; free text there is refused. A message is never called
  delivered without a status the channel reported (`MessageDelivery`, added and never edited). The WhatsApp channel and the DigiLocker and eSign provider are
  simulations (`app/simulations/whatsapp_channel`, `india_stack`): a DigiLocker document is an offer a person confirms into the KYC (mode `digilocker`),
  a signed envelope an offer a person confirms into the consent registry (`advisory_agreement`, e-signature), each behind a Confirm card; a whole Aadhaar
  number is cut to its last four or refused; the KRA and CKYC lookup is not connected (B-272). Nothing here says a firm's use of either complies with a rule.
- **A client reads what is on file about them.** Canvas shows a client their net worth and the IPS terms they accepted, and the assistant may state both, from `aurea_core/balance_sheet.py` and `ips.py`. Not who recorded it, and not what the monitor found, which goes through their adviser. A client says a figure is wrong and it becomes a task: nothing changes until a person records it from a document.
- **Reverse churning measures what a person recorded.** `agents/reverse_churning.py` counts a recorded review or a
  meeting held, never a task or a proposal, so its own proposal cannot reset its clock. A household with neither on
  record is not measured, because no record does not mean no review. It keeps one open flag per household, in the
  flag's attributes, until a person resolves it.
- **Tax Intelligence reads the household's own market.** NZ, US and UK each have their report and their findings; India
  has its path; a market with no report raises nothing. Every figure is an estimate for a qualified person to check.
- **A person decides a screening hit, and a second confirms a true match.** `aurea_core/aml_review.py` keeps decisions
  apart from the vendor's result, so a rescreen keeps them and a new hit is open. A party counts as screened only when
  every hit on it is decided: the screener running is not enough. Operations or compliance disposition a hit with a
  reason; a true match stands once a second person in compliance confirms it; QA samples one false positive in ten and
  an overturn reopens it. A confirmed PEP opens EDD, a confirmed sanctions match stops the case. An EDD file is signed
  off against the checklist for its wealth, a source for every item, by compliance when the risk is high. Nothing here
  is told to the client.
- **An onboarding account's state is worked out, never set.** `aurea_core/account_states.py` reads the evidence into ten
  states, from draft to invested, each with an owner and an SLA, and keeps exceptions in queues by kind (NIGO, KYC,
  custodian reject, transfer reject, funding fail). A household is its least advanced account. The paperwork, money
  and invested clocks are reported apart. Nothing is transferred into an account the custodian has not opened.
  A client starts as a case (`aurea_core/onboarding_start.py`), from the conversation or the page alike: a draft that
  records only what was said, one open case per name, an account type only in its own market, and the adviser who
  opened it as the client's adviser.
  An account is late only past its state's SLA: Abandonment Recovery reads the same board, names the state, owner, SLA
  and days over, and approving adds a task for the owner; it changes nothing on the account.
- **A client's AML risk is rated by a documented model, from facts a person records.** `aurea_core/aml_risk.py`
  scores geography, client type, wealth, confirmed screening matches, expected activity and channel into low, medium
  or high; the band sets due diligence, the approver and the review cycle. Missing facts are refused, not read as low.
  A designed path (PEP, a call-for-action country, non-resident, layered structure, crypto, cash business) sets a
  floor and says what more is needed. An override keeps its reason beside the model's band and never goes below a
  floor. Every rating stays on record. Identity is verified for every party the CIP rule reaches, a party is screened
  when it is recorded, and the daily screen covers clients already onboarded.
- **A market is resolved in one place, and a country with no rules is refused.** `aurea_core/markets.py` says
  what a jurisdiction fixes; `compliance/ontology.framework_for` matches a regulator as a word. A country with
  no market gets `NO_REGIME`, no tax report and a held activation, never New Zealand's rules. Money in a
  sentence is `markets.money`, not a dollar sign.
- **In India the licence decides, and an adviser's approval is not a client's consent.** `aurea_core/licences.py`
  caps every tier a licensed firm reads, in `policy.resolve_tier`, and no Indian licence reaches Tier 3. On a
  track that needs it, `runtime.decide` places nothing: the orders wait for `runtime.client_response`, bound to
  those exact orders by `aurea_core/consent.py`, and `act()` asks again. Staff record the answer from the
  evidence, so clients still hold no state-changing tools. Where compliance switches `client_portal_consent` on (B-598,
  `aurea_core/client_consent.py`), a client may instead answer on their own page, only for an account in their own name
  and only for the orders shown; staff cannot record an answer as the client's own, and it is never a conversation tool. `simulated` is for demonstration firms and says so.
- **India is taxed per taxpayer, first-in first-out.** `aurea_core/tax_india.py` reads each person, HUF or trust
  alone and never nets across a family. Lots are not chosen: a firm's `lot_method` does not apply to a market
  with `statutory_fifo`. `aurea_core/harvest_guard.py` is India's guard and `wash_sale.py` stays US-only; never
  port the 30-day block, and never say a rebuy is safe. Figures are estimates and carry `NOT_MODELLED`. The
  Indian firm is `seed/india_demo.py`, marked as a demonstration; its clients are invented and Yahoo's prices
  are for demonstrating with, not licensed for client use.
- **Residence is what a person recorded, and the days test is worked from it.** `aurea_core/residency.py`, India: a client's days
  in India for a tax year and the years before, their citizenship, Indian income and whether they are taxed elsewhere, read off
  a passport, visa or return and added, never edited (`residency_record`; a new record carries over what the last said). The
  Income-tax residence test is worked from those days alone, branch by branch (182 days, the 60-day test with 365 in four
  years, 182 or 120 days for a citizen abroad by Indian income, deemed residence, not ordinarily resident), each figure from
  `law_figures` with its source; a fact the answer turns on that nobody recorded is named and the status is "not assessed", and
  no record does not mean resident. FEMA status (NRI or OCI) is a different question with no days test and can differ. Beside
  them, laid out and never advised on: the NRE, NRO and FCNR accounts, the NRO remittance and portfolio investment limits, tax at
  source on a non-resident's gains with treaty relief not modelled, and the client's own FATCA and CRS self-certification and US
  indicia (an indicium is never read as a US person). A non-resident in an adviser's household needs that self-certification
  before advice (`pre_advice`), the Indian tax scan names a non-resident, and the statute and RBI text were not re-read: a
  qualified person checks each figure. An adviser, paraplanner or operations records, behind a Confirm card.
- **A minor's account is run by a guardian a person recorded, and the minor never trades.** `aurea_core/guardianship.py`
  (`nri_nre`, `nri_nro` and `minor_guardian` are registration types, India only, with their rows in `document_matrix`): a minor is
  worked from the date of birth on file and the Majority Act's age (21 where a court appointed the guardian), "not assessed"
  with no date of birth; a guardian is added and never edited; `order_guard` refuses an order on a minor's mandate until one is
  on file; majority flags the account and converts nothing.
- **A PMS client is measured against what its agreement states and what the rules cap.** `aurea_core/pms.py`, for a firm
  holding a Portfolio Manager licence: the agreement a person recorded from the signed document (strategy, discretionary,
  non-discretionary or advisory, opening corpus, segregation, benchmarks, fee terms; added, never edited) is checked against the
  Rs 50 lakh minimum, its track, three benchmarks at most, operating expenses at most 0.50% of average daily AUM, a performance
  fee on the client's own high-water mark and the exit load caps, each from `law_figures`. A check with no fact is "not
  assessed" and holds nothing; only a recorded breach holds an approval (`pms.refusal`, beside `pre_advice.refusal`). The
  billing preview carries the agreement and a performance fee estimate on securities-only, gross, monthly-linked returns, shown
  and never added to the bill; the quarter's report is a draft for the manager and is not publishable, because a return is stated
  to a client only on APMI's TWRR or a verified figure. Recording is the portfolio team's, operations' or an adviser's.
- **Money held elsewhere comes through a consent a person recorded, or a statement a person supplied.** `aurea_core/account_aggregator.py`,
  India: an Account Aggregator consent artefact (its purpose, the kinds of information, the data range, when it lapses) is recorded from
  the artefact as filed, added once and ended once, never edited; a client makes no change here, staff record a withdrawal from its
  evidence. `permitted` and `permits` are the one gate any source reads: nothing is fetched under a consent that is lapsed, withdrawn or
  not started, nor outside its kinds, its person or its dates, and what a source delivered earlier ends, kept on file, at the next pull
  (deleting it is the firm's retention decision). A source registers at `held_away_feeds.register` with `account_aggregator = True`;
  none is real yet, so `app/simulations/aa_feed` stands in (opt-in per firm, tagged `simulated:aa_feed`, a chip on every card, its
  consents and lines discarded together). An e-CAS (CAMS or KFintech, NSDL, CDSL) is read by a person from the document into lines
  (account, ISIN, name, units, value); a bad ISIN or a value that is not a number is refused and listed, an asset class is never guessed
  from an ISIN, an ISIN resolves only to the firm's own instrument, no PAN is asked for or kept, a line the aggregator already delivers is
  left to it and a newer statement replaces what it supersedes. Both end as held-away lines, so most-detailed-wins, counted once in net
  worth and performance on real prices only all hold. It is not a statement that the firm's data handling is compliant.
- **A complaint is a record, and what was done about it is the next.** `aurea_core/complaints.py`, India: the register is a complaint added
  once as received (the firm's reference, a SCORES number where it came that way, source, category, the complainant's words as data) and
  dated steps added after (acknowledged, Action Taken Report, resolved with an outcome, taken to SCORES or ODR, withdrawn), never edited.
  Its state is worked from the steps and the firm's day against the 21-day limit in `law_figures`; the acknowledgement period was not found
  in the sources read, so the firm's own (`settings["complaints"]["ack_days"]`) is used, else a figure marked assumed that says so. Anyone
  who looks after clients records a complaint; only compliance or a branch leader resolves, withdraws or escalates one (the adviser it may
  be about does not close it); the register is read by compliance, a branch leader, operations and an administrator. A complaint about advice
  is a task for compliance the day it is recorded and closes with the complaint. The calendar's monthly complaint data carries the
  register's Annexure C counts; no complaint on file reads "no register", which does not mean none was made. It files nothing and does not say
  the firm handles complaints in good order.
- **A client asks, and a person records.** `aurea_core/client_channel_request.py`, India: a client states a language or a WhatsApp opt-in on their
  own Canvas page as a request (buttons, `POST /api/canvas/channel-requests`), which becomes a task for the household's recorded adviser (none on
  record: unassigned, and the task says so). Nothing is recorded, consented or sent by it; a person records it through `record_client_language` or
  `record_consent` behind their Confirm cards. A client holds no tool for it, and sees only what is recorded for them.
- **Client-facing words are read, never approved.** `aurea_core/advertising.py`, India: `check(text, kind)` reads a message, a report or
  marketing against encoded patterns (a promise of return or safety, an unverified stated return, a superlative, the missing disclaimers and
  registration number in marketing, and, from 8 April 2027 when the Common Advertisement Code is operative, testimonials and pressure) through
  the over-promising rule's denial-aware reading (`compliance.rules.asserted`), each finding naming its rule and source. It says its
  patterns are not exhaustive and never calls a text compliant. A message to a client of an Indian firm that promises a return is refused
  before its Confirm card and again at Confirm, on the conversation and on Canvas; every other finding is shown on the card for the person to
  weigh, and a stated return is flagged because only a PaRRVA-verified or APMI TWRR figure may be claimed and nothing here can verify one.
- **The Indian tax engine reads what a person recorded, per taxpayer, and says it is an estimate.** `aurea_core/tax_india_full.py`
  beside `tax_india.py` (which still works each taxpayer's gains first in first out and nets nothing across a family): every rate,
  exemption, slab, surcharge band, cess and holding period is one `law_figures` row with its source and day, and the ones the research did
  not state (the old regime's standard deduction, the advance-tax floor) say they are assumed. Asset classes carry their own holding
  period (12 months listed, 24 for unlisted and foreign shares, gold, land; a specified fund, a market-linked debenture and unlisted debt
  never). Capital losses are carried forward only from a return a person recorded (`TaxLossEntry`, added never edited, the latest per
  year and kind stands): eight tax years, none from a return filed after its due day or not on file, and the ledger, where there is
  one, replaces the profile's single figure so nothing counts twice. Grandfathering to 31 Jan 2018 (higher of cost and the lower of
  that day's value and the sale price) applies only to an instrument whose value a person recorded (`GrandfatherValue`); without it the
  cost stands and the lot says what it needs. The new regime against the old is worked only where income is recorded, and without the
  old regime's deductions on file it names the deductions that would make it win and does not pick. Advance tax is the four
  instalments of the year's tax; what was paid is not on file, so a date that has passed reads "passed, payment not recorded", never
  overdue. A harvest is flagged, never cleared: it says a long-term loss can use gains the exemption covers, that a rebuy is a review
  item and a gain harvest raises the GAAR question; `harvest_guard.py` is unchanged, India has no wash-sale rule, and nothing says a
  rebuy is safe. Not modelled and named: marginal relief, the rebate on gains, basic exemption shortfall, TDS, dividends and interest,
  and the enacted Finance Act 2026 and Rules, which were not read. Recording is an adviser's, paraplanner's, operations' or the
  portfolio team's, behind a Confirm card.
- **KYC in India is what a person recorded from the document, and its state is worked out.** `aurea_core/kyc_india.py`: the CKYC
  number, the KRA and its status (validated, registered, on hold, rejected), the day and mode of verification, the Aadhaar's last four
  only (a 12-digit number is refused everywhere, even in a note, because an intermediary may not keep it), PAN-Aadhaar linkage, the
  proofs and when they expire, political exposure, and for an entity its structure and owners; added never edited, the latest per party
  stands. The state is never set: not on file (which is not none), blocked (On Hold or Rejected at the KRA), overdue (the re-KYC date
  for the party's band has passed, or a proof has expired), due (inside 60 days, Registered only, a refresh trigger since, or a fact short
  of the circular), verified, or not assessed (no date, or no band for the clock). The refresh period is the firm's
  (`settings["kyc_review_months"]`); SEBI sets no limit, so the default of 2, 8 and 10 years for high, medium and low is the RBI's for
  banks, borrowed and named as assumed. The band is the record's, else the account's latest AML rating (`aml_risk`), else none and
  never low; a politically exposed person is never below high. A beneficial owner is more than 10% of a company or partnership, more than
  15% of an unincorporated body, and in a trust a beneficiary with 10% or more and always the author, trustee and protector, listed
  apart from CRS controlling persons (more than 25% of a company). An overdue, blocked or due KYC is a line in the onboarding board's
  KYC queue and the `kyc_current` activation gate (fail for overdue or blocked, warn for due or none on file); nothing stops an order.
  Real KRA and CKYC lookups are not connected, and this is not a statement that the firm's KYC is compliant. Recording is an adviser's,
  paraplanner's, operations' or compliance's.
- **An Indian date raises one task, a lapsed KYC holds the book, and a person confirms what a case or an estimate says.** `aurea_core/india_reminders.py`: a filing, the registration's expiry or a policy review (compliance's), and a client's periodic KYC review, a KYC that is overdue or blocked and a minor now an adult (the household's recorded adviser, else unassigned and saying so) become one task each when overdue or within 14 days, found again by title whatever its state (a task a person closed is never raised twice), by the worker every six hours or the `raise_india_reminders` card; advance tax and the return are not raised because whether they apply is not assessed, and no record changes. `kyc_india.household_refusal` holds a household's book while any party's KYC is overdue or blocked, in `order_guard.review` and `runtime.decide` beside `pre_advice`, naming the KYC and who records it; due or not on file only warns, and dismissing stays open. A PMS performance fee reaches a bill only as its own line, after `confirm_pms_fee_line` (`pms.record_fee_line`, one per client and period, never edited): the invoice's amount, and so the fee cap, stays the fixed fee, and nothing debits the line. Residence and a guardian an onboarding case holds are read by `case_facts.py` and recorded only behind `record_case_facts`'s card, naming no FEMA status or day count a registration does not state. A minor with a guardian who has reached majority is "now an adult: convert": a task, the guardian's authority ended and orders refused until a person records the conversion from the document (`guardianship.record_conversion`); nothing converts by itself. A segment's minimum is in `FirmSegment.currency` (empty reads USD, which the column always held), the firm's own money for any a person states now.
- **India gates by ticket size, an accredited investor is a certificate, and the adviser's fee terms are documents.**
  `aurea_core/product_gates.py`: SIF (Rs 10 lakh), PMS (Rs 50 lakh) and AIF Category I, II and III (Rs 1 crore) are `law_figures` rows that start
  "not reviewed" in the counsel tracker; the research team gives a product its category on its shelf decision, and `product_fit` and the direct-order
  guard read it against the household's recorded investable assets (managed book, held away, recorded cash; never estimated). No asset figure is "needs a
  fact first", never a no; a sale is never stopped; a category that opens is never a recommendation. `aurea_core/accredited.py`: accredited-investor
  status is what a person recorded from the certificate (added never edited; a lapsed or withdrawn one reads not accredited; the criteria are laid out
  with the caution to confirm them and never worked out from wealth); it takes an individual's own mandates outside the fee cap and waives the SIF
  minimum, and nothing else. `aurea_core/adviser_fees.py`: advance collection (an invoice period past a year, or the months the agreement records, is
  held), the mode elected and each switch (a switch within the year lifts the cap to the higher of the two), a second-opinion fee within 2.5% that counts
  in what the family is charged, and the IAASB deposit with where it is held (on the registration record), each from its document; none says the adviser
  complies. `aurea_core/rate_card.py`: every Indian figure the Budget or a SEBI circular sets, with its last counsel review; the worker raises one task for
  compliance each February (once per year), and compliance may mark a Budget figure awaiting the Budget (`counsel_review.record_watch`) until a newer
  value is recorded in code. It changes no figure.
- **A SIP is the client's standing instruction, and the licence picks the plan.** `aurea_core/sip.py` records a SIP from
  the client's signed registration (simulated only on a demonstration firm), and the worker buys each instalment once a
  month at the real NAV if the cash left after holds covers it; a missed one is recorded, not retried. A fund's NAV is
  AMFI's, by scheme code, and is never invented. `shelf.plan_bars` bars a regular plan under an adviser or a portfolio
  manager. A PAN is recorded by a person from a document and shown masked everywhere (`aurea_core/pan.py`); it is not
  encrypted, and one typed into the conversation reaches the model.
- **A remittance abroad is what the bank's advice says, and a pledged unit is not the account's to sell.** `aurea_core/lrs.py`: a person
  records each remittance under the Liberalised Remittance Scheme from the bank's advice (USD counted, rupees and tax collected only if it
  shows them), added and never edited, a correction a reversal. The year's headroom against USD 250,000 and the rupees toward the tax-at-source
  threshold are laid out as figures; none on file is "not assessed", never nothing remitted, and no remittance is estimated. A direct order for
  an overseas product (an instrument priced outside rupees, or tagged `lrs`) is refused over the headroom naming the figures, else shown with the
  tax as an estimate (`order_guard`); GIFT City funds and overseas mutual fund schemes' limits are named as not modelled. `aurea_core/pledges.py`:
  units a lender holds a lien on, recorded from its confirmation (a release a second row), are excluded from a direct sale (`order_guard`), from
  the rebalancer's lots and from settlement, shown as pledged, and still counted in what the client owns; the loan is not recorded there.
- **A SIP's debit rests on a mandate a person recorded.** `aurea_core/sip_mandates.py`: a NACH or UPI Autopay mandate from its registration
  (reference, per-debit limit, start, expiry, status) on a bank account `money_in` verified, added and never edited, a cancellation a second row.
  A lapsed, paused, cancelled or rejected mandate, or an instalment above its limit, is the reason `sip.run_due` gives for a missed instalment;
  a SIP with none on file reads "mandate not on file", is warned and is still tried. Nothing registers a mandate or presents a debit.
- **The Indian shelf's other classes are held-away lines with their rule beside them, and tax habits are laid out, never advised.**
  `aurea_core/india_savings.py` (PPF, Sukanya, SCSS, NSC, NPS, EPF, G-secs, listed bonds, MLDs, REITs and InvITs, Sovereign Gold Bonds, ULIPs):
  the rate is the statement's and an administered rate is never assumed, an NPS exit split is the rule on the corpus as stated, and net worth
  counts the line once. `aurea_core/tax_habits.py`: gain harvesting is `tax_india`'s first-in first-out lots against the Rs 1.25 lakh exemption
  (`harvest_guard` unchanged, no rebuy is said to be safe); dividends on file by payer with tax deducted above the threshold and the tax at the
  recorded slab; a gift between people in the household with the relationship a person states, never inferred (a date of birth that contradicts
  it refuses), exempt from a specified relative, and income from a gifted asset added back to a spouse or a minor child's giver. Every figure is a
  `law_figures` row with its source and starts unreviewed in the counsel tracker.
- **A mutual fund order's NAV day is what the registrar reports, beside what the cut-off rule gives.** `aurea_core/mf_orders.py`: a person
  records, from the rail's and the registrar's confirmation, the rail (BSE StAR MF, NSE NMF II, MFCentral, the AMC, other), the registrar (CAMS or
  KFintech) and folio, the rule the order was treated under, when the rail took it, the day funds were realised (a purchase) and the NAV day
  reported; the latest row for an order stands and a correction needs a reason. The rule's day is worked from the order's time (`law_figures`:
  the cut-off times and the Rs 2 lakh line, each assumed from SEBI's circulars and unreviewed, because the L100 edition names the rule and
  gives no figure) until the firm records the circular's own (`aurea_core/mf_figures.py`, compliance or operations: the value, the circular, its
  date and a reason, added and never edited, on the audit log): a figure reads "assumed" until then and "recorded: <circular>" after, and the NAV-date
  check reads the firm's when recorded, else the assumed default; a purchase at or above the line or in a liquid scheme follows the day funds were
  realised, and with that day or the amount missing it is "not assessed". A recorded day that differs is reported as a break with its likely cause and nothing is repaired: no holding,
  unit or cash is written. Holidays are not modelled (a business day is a weekday). `blotter.py` shows the order date and NAV date apart for an
  Indian firm that holds a licence and reads the table for no other.
- **Advice is kept apart from distribution by what compliance recorded, and the comparison is laid out, never advised.**
  `aurea_core/distribution_separation.py`: the firm's group entities (name, relationship, whether it holds an AMFI ARN as the document states it,
  never checked), and compliance's record, from a statement, that an entity earns trail from a household, both added and never edited (the latest
  row stands, an ending is a new row). A household an Investment Adviser advises with a trail-earning entity that holds an ARN is a flag for
  compliance and not a finding: who counts as the family of entities is counsel's, recorded per entity as within or outside with counsel's name, the
  day and the document (`record_family_determination`): only an entity determined within, or not yet determined (shown "awaiting counsel"), is
  flagged, and one determined outside is not; trail is never worked out
  from a holding, and with no group on file the check is "not assessed". The direct-against-regular comparison reads the scheme's expense ratios
  for each plan as recorded from the scheme document (`SchemeTer`), the gap in points and the rupees a year on the holding's real price; a ratio
  missing is "not assessed", none is estimated and no plan is recommended. The distributor's own back office (ARN, EUIN, trail reconciliation)
  is not built.
- **An adviser's certificate and a piece of marketing are what compliance recorded and decided.** `aurea_core/adviser_certification.py`: each
  NISM certificate (X-A and X-B under the Investment Adviser licence, V-A under the distributor's) from the certificate, with its own expiry and
  status, added and never edited (a renewal stands over the earlier). A person is valid, due within 90 days, expired or not on file; it is shown
  in the governance register and the countdown, raises one task for compliance (`india_reminders`, once per person, certificate and expiry), and
  is a WARNING, never a block, on a book-moving proposal's detail and Confirm card when the household's recorded adviser holds an expired
  certificate or none: decision rights and the pre-advice gate are separate controls. It does not say a person is qualified.
  `aurea_core/ad_approval.py`: staff submit marketing copy (title, text, channel); `advertising.check` runs on it and its findings are kept; the
  text is kept as submitted with its SHA-256 and cannot be edited, so a change is a new submission. Compliance approves or rejects with a
  reason, never the person who submitted it, once; an approval carries an id a message, report or research item may cite, read by
  `verify_citation` as approved only for the approved wording. An approval does not say the firm is compliant, and publishes or sends nothing.
  A promotional text to a client of an Indian firm cites one (`ad_approval.gate`): a message (`send_client_message`'s `promotional` and
  `ad_approval_id`) or a report (`cite_report_ad_approval`, checked again when its proposal is approved) is promotional when the person drafting it
  says so or when `advertising.check` finds a superlative, a testimonial or pressure to act in it (the flag raises and never lowers what the check
  found); it then goes only with an approval whose approved text hash equals the text that goes, the card shows that approval, and the refusal names
  the missing, rejected or mismatched one. A plain text is unchanged, and what stood behind a text that went out is kept (`AdCitation`). Research
  items are not gated here: a research document grounds agents and has no client delivery path of its own.
- **A goal is recorded as said, and a step-up is on the registration.** `aurea_core/goal_record.py`: an adviser or
  paraplanner records or changes a goal behind a Confirm card; a new one needs a target, its price basis and a date (or a
  retirement age that gives one from a date of birth), and nothing unsaid is supplied. Shares of a household's book never
  pass the whole. `goal_sizing.py` works the monthly saving level and with a yearly step-up the person states (no default
  rate), as arithmetic at the assumption set's expected compound return, never a likelihood. Each goal's funded ratio is
  its own recorded share over its need, else not assessed (`funded.by_goal`). `goal_vehicles.py` lays out categories by
  horizon for an Indian household: no product, not advice. A SIP rises only by the step-up on its signed registration
  (`sip_step_up.py`: percentage, every 6 or 12 months, optional cap), checked against the debit mandate each month; none
  is added to a SIP already recorded. SIPs a person records against a goal are counted in every projection in place of the
  contribution recorded on it, so nothing counts twice.
- **A market's planning figures are suggestions with their source, and cover says who is paid.** `aurea_core/market_assumptions.py`
  holds a market's suggested planning figures, dated and sourced and never a regulatory value; `planning.assumption_set`
  takes the firm's own first, then the market's, then the platform's, and says which. Accident-only cover and critical
  illness are listed and never counted against a gap, and a policy says who is paid: in India a parent, spouse or child
  nominee on a life policy is beneficially entitled (s.39(7)), any other holds for the legal heirs, and an MWP policy is
  outside the estate. A demat takes three nominees, and a nominee the will does not name is flagged, never changed
  (`aurea_core/nominations.py`). Gratuity is recorded from a statement and never estimated (`india_estate.py`).
- **An Indian adviser advises nobody before the paperwork, bills within the cap, and files on time.** `aurea_core/pre_advice.py`:
  a household on the adviser's track needs the signed agreement recorded as carrying Annexure A and the MITC (`agreement_contents.py`: a person
  reads the signed document, or an eSign template declares what it included and nothing is assumed from a signature; an agreement with either not
  recorded fails the gate as "agreement incomplete: Annexure A / MITC not recorded"), the AI use disclosure, the investor charter,
  a complete risk profile consented by registered email or a signed document after the answers, and the non-SEBI
  declaration where something outside SEBI is on file, each from an onboarding case or the consent registry's India kinds.
  Until then `runtime.decide` refuses a book-moving approval and the billing run holds the fee. `fee_cap.py` holds a
  family's year to Rs 1,51,000 or 2.5% of its securities (`law_figures`), and lowers no fee: the bill is held. A family
  is SEBI's family of client as a person recorded it (`sebi_family.py`); the household stands in where none is, and says so. `compliance_calendar.py` works each licence's filings from its
  circular, names a day it assumes, and asks nothing from before the firm came on; compliance records a filing with its
  reference, the admin the registered officers with a reason. None of it says the firm is compliant.
- **SEBI's family of client is what a person recorded, and an Indian estate is what its documents say.** `aurea_core/sebi_family.py`:
  the individual, spouse, dependent children and dependent parents (the research report's reading, counsel to confirm), from rows
  that place one client in another's family with whether a child or parent is dependent, from a declaration, added and never
  edited. Dependence is never worked out from an age or an income. With nothing recorded the household stands in and the view
  says so; anyone a row says is not in the family stands alone, and a row can join people across households. A family that is
  larger than the truth only makes the fee cap stricter. The fee cap's yearly total and the pre-advice gate read it; an
  accredited investor is not recorded, so none is exempted. `aurea_core/india_estate.py` keeps, from documents, a bank account's
  four nominees, EPF's family-only nominees and a signed opt-out for a demat account or a folio (read by `nominations.check`
  against the caps, the shares, who has died and the will; flags only, no account changes), a will's registration, probate and
  executor and the personal law succession follows (never inferred from a name), an HUF's karta and coparceners, and a
  gratuity statement. Intestacy is laid out from `law_figures` for the recorded law, "for counsel", no share worked out; Muslim
  succession is named as not laid out; with no law recorded it is not assessed. The client file reads the records (an opt-out is
  no longer an open nomination); the plan names a gratuity beside the pot and never adds it. Staff only: no client route or tool.
- **Governance is compliance's record, India's dates are the countdown's, and a law figure carries what counsel said.**
  `aurea_core/governance.py`: grievance, cyber, business continuity, outsourcing and conflict-of-interest policies recorded by
  compliance from the approved document (version, owner, approval, next review a year on unless the document sets one), added
  and never edited; overdue shows, not recorded does not mean none. The licence map reads `licences.py` out: held and not-held
  licences, what each track allows, and the agents the licences cap (configured beside effective), never a tier of its own.
  `aurea_core/counsel_review.py`: each `in_` law figure reads "not reviewed" until compliance records counsel's opinion (reviewer,
  day, confirmed, corrected or not confirmed); "changed since" when the figure was re-read after; the figure itself is a code
  change. `annotate` puts it beside every Indian figure in the Licences payload, the countdown and every tool result.
  `aurea_core/india_deadlines.py` puts India in the Regulatory Countdown: the firm's filings, registration expiry, policy reviews
  and rule changes, and a household's advance tax, return, KYC review from its risk band, a minor's majority and open nominations
  (no day invented), each with its source and "assumed" where it is. The agent still proposes on the US and UK only. None of it
  says the firm is compliant.
- **Whose client a household is, is what a person recorded.** `aurea_core/advisers.py` is the one reading of the
  "adviser" edges, the household's own outranking one to a member; nothing works out an adviser from activity, and
  unassigned says so. `assign_adviser` changes it with a reason, replacing every earlier edge, on the audit log. An
  adviser's cockpit counts their own households only; other roles see the firm's. Hours reclaimed count decided
  proposals, never runs. Supervision proposals are compliance's and the branch leader's (`decision_rights.SUPERVISION_AGENTS`).
- **A household's team is what a person recorded, and the lead is still the adviser.** `aurea_core/teams.py`: beside the
  adviser `advisers.py` reads (changed only by `assign_adviser`), a team holds colleagues as a co-adviser, paraplanner,
  service associate or a specialist in what they cover, each from a date, added or ended with a reason by the household's
  lead adviser, operations, a branch leader or an administrator, on the audit log; an ended member stays on file. A task to
  a role goes to its one holder, two are named and none is refused. The cockpit lists households served on a team and
  counts none of them. Nothing works a team out from activity; no team on file means none recorded.
- **A book is handed over by a person, household by household.** `aurea_core/succession.py` lays out a departing adviser's
  households, each with the advisers already on its team (a co-adviser first) and the book each leads, or no adviser on the
  team; nothing is worked out from activity and nothing ranks them. Each hand-over is `assign_adviser` with a reason; no
  agent assigns. A household handed over carries an introduction drafted for the new adviser to send in their own name with
  `send_client_message`, which they may change. Another adviser reads only their own candidacies and hand-overs.
- **Capacity is the firm's own number, and with none it is not assessed.** `aurea_core/adviser_capacity.py`: per adviser,
  households led and on teams, the reviews their cadences owe to 31 December (no review on record counted apart), open and
  overdue tasks and open plan triggers, against the households per adviser the administrator states with a reason
  (`firm.settings["adviser_capacity"]`, on the audit log). No default is ever supplied. It feeds succession's headroom and
  routing as figures; nothing ranks or assigns. An adviser reads their own row.
- **A signal suggests an event, and a person records it.** `aurea_core/life_signals.py`: facts on file in the last 180 days
  that often mean a life event (a deposit or payment out at or over the firm's deposit-hold threshold, a new employer or an
  ended benefit, a beneficiary designated or taken off, a minor added after a household opened, a death on file) are put to
  the household's adviser with what each may mean. With no threshold money is not watched, and a move never is, and each
  says so. A recorded life event of a kind it may mean, near it, answers it; the household's adviser, a paraplanner or a
  branch leader dismisses one with a reason, added and never edited. Nothing here records an event, raises a task or
  changes a figure, and a client never reads it.
- **A private commitment is what its documents say, and its pacing is the manager's.** `aurea_core/private_markets.py`:
  a commitment from its subscription document, and calls, funded calls, distributions, NAV statements and the manager's
  expected calls from theirs, added and never edited. Unfunded is committed less called; a call above it is refused
  (recallable distributions are not modelled). Value is the latest NAV statement, none is not assessed. Future calls by
  year are only the manager's stated schedule, capped at what is unfunded; the rest reads callable with no schedule, never
  spread by an assumed curve. This year's calls are laid out against liquid assets less cash held back, and a shortfall is
  shown, not solved. Another currency or an ended commitment is listed and left out of sums; commitments sit beside net
  worth, not in it. A transfer's capital calls stay on its transfer file. Nothing moves money, and a client does not read it.
- **"Show me" gives a client fixed fields, and who looked is theirs to see only when compliance says.** `aurea_core/client_basis.py`:
  a decided change on a client's book (a book-moving agent's proposal, approved, changed, carried out or reversed) reaches
  them as the dates, the outcome, the orders as placed, weights before and target and the model version, read off the
  proposal: never its reasoning, evidence, decision note or who worked on it. A staff read of a household, on its page or in
  the conversation, is recorded once per role, day and place from the day it shipped, never rebuilt; a client, the platform
  owner and an agent's own run are not recorded. The client sees roles and days, never names, only once compliance switches
  `client_access_log` on. A report's basis stays on the report (`report_basis`).
- **A family's governance is what its charter and minutes say, and a service not on file is not none.**
  `aurea_core/family_office.py`: a council is recorded from the signed charter (members and roles, the decision rules in
  its words, the cadence), and a newer charter stands over the older, which stays; a meeting from its minutes, never a
  booking. Only an adviser or paraplanner records, behind a Confirm card. The next meeting is the last recorded plus the
  cadence, so no meeting or no cadence gives no date and says why. Coverage reads each service where it is already kept
  (estate papers, protection, a US tax return, health cover, governance, next-gen steps), on file with its evidence or not
  on file, never none; giving has no record here and says so. It advises nothing, raises no task and a client does not read it.
- **What an agent is worth is its record, beside its tier, and changes nothing.** `aurea_core/agent_value.py`: per agent
  over the firm's days, its proposals and where each stands, the shares of what a person decided, raise-to-decision hours,
  and hours reclaimed at `MINUTES_PER_ITEM` per proposal a person decided, named as an assumption: a run, an open or
  expired proposal and one an agent carried out alone count for nothing. Each figure keeps its proposals as evidence and
  stands beside the tier as configured and as the licence caps it. Compliance, a branch leader or the administrator
  reads it; it changes no tier, pauses nothing and ranks nothing.
- **A guardrail is a control only if something enforces it.** `aurea_core/autonomy.py` sets an agent's tier per mandate
  type with a reason on the audit log, and a licence caps it. A Tier 3 agent acts alone only inside `policy.GUARDRAILS`:
  `held_by_guardrails` holds a proposal for a person in both run paths. A stored key nothing reads is shown as not
  enforced, and client consent is the licence's, never a guardrail. A run a person starts of a book-moving agent still
  stops at a proposal.
- **A rule and an agent control are their owner's, on record.** `aurea_core/rulebook.py`: whether a rule is checked and
  its severity are compliance's alone; governance controls are compliance's and platform controls an administrator's.
  Every change, from a tool or a page, carries a reason on the audit log. A refusal names the owner and offers no way
  round it. New rules are code, because each carries its law.
- **Who changes the platform.** `require_roles` admits a firm's admin to every check and the platform owner to none:
  it signs in to an arbitrary firm and works from `/superadmin`, and `STAFF_ROLES` leaves it out. Users, roles, an
  agent's tier, pause and schedule, and the firm's settings are the admin's alone (`api/admin.AdminOnly`); compliance reads them and keeps the
  regulatory rules and the governance settings (rulebook). Nobody grants the superadmin role or changes their own role. An agent's tier, pause and schedule go
  through `aurea_core/agent_controls.py`: a tier within the licence, no resuming an agent conduct surveillance paused while its
  flag is open, a valid cron, and each change an `AutonomyChange` made by a person. A model portfolio is the portfolio
  team's and research's, and one that mandates follow is not deleted; a connector is operations'. A firm switched off
  signs its people out. A reset or invite link reaches an admin and never a conversation tool. Every setting the Admin
  and Connectors pages change is a tool behind a Confirm card, sharing `aurea_core/platform_admin.py` with its route; a
  secret (an LLM key, a connector's credentials), the CSV import and the firm's jurisdiction and currency stay on the
  page. Alerts go only to the firm's people, and only published research grounds an agent. An address that sends or
  shows something outside (a webhook, a logo) is https on the firm's own `allowed_domains`, and none listed refuses
  all (`platform_admin.check_outbound_url`). An admin sets a mandate's type and whether it is active; its risk,
  horizon and equity are the adviser's (`decide_risk_profile`, `record_ips`).
- **A prospect becomes a client through onboarding, and the funnel reads both.** `aurea_core/pipeline.py`: a deal is won only when its onboarding case opens (`start_onboarding` with its `opportunity_id`), activation names the household on the deal and a reversal takes it back. A stage moves with its reason on the deal's activity, lost needs one, and a probability nobody gave is none. A deal is quiet past its stage's target with nothing logged; the follow-up agent gives the owner a task and moves nothing. An adviser reads their own contacts' deals. A prospect's brief is what was recorded and advises nothing about their money.
- **A way in is what a person recorded.** `aurea_core/introductions.py`: who knows whom is a link a person records with
  its evidence, never worked out from a contact's notes or activity. Paths read those links and what the client graph
  and the CRM hold as fact (a family, a household, a recorded adviser, a touch someone logged), score them, and name who
  should ask; they introduce nobody. The Warm Introduction agent's approval is a task for the asker: it contacts nobody
  and logs nothing on the prospect.
- **A brief is laid out for its RM, and its facts are everyone's.** `aurea_core/brief_profile.py`: an RM keeps their own
  profile (what leads, how much opens, their strengths), and shaping changes order and emphasis, never a fact. A meeting
  brief is shaped for the household's recorded adviser. What an RM opens or closes is offered back as a suggestion and
  changes nothing until they accept it. The brief's history is dated and names where each item is recorded; a client's
  message appears as who and when, never its words in a prompt; where the firm keeps no complaints
  register it says so, and where it does, only register readers see the household's counts, never a complaint's words.
- **A persona needs a lawful basis, and quotes what it rests on.** `aurea_core/persona.py`: off for every firm until
  compliance records the basis in the privacy notice's words and switches it on (`persona_basis`, `persona_profiling`
  in `rulebook.SETTINGS`, with a reason on the audit log); a refusal names compliance. Articles come only from a source
  registered at `news_sources.register`, never scraped. Each talking point cites its article, quotes words checked to
  be in it, and expires 180 days after it; nothing on health, religion, politics, sex life, ethnicity, union membership
  or criminal matters, filtered before and after any model and left out as a count; adverse media stays with screening.
  Never shown to a client. The network map (`network_map.py`) reads the ways-in graph two links out and tells a recorded
  link from a fact; an RM's own LinkedIn export (`linkedin_import.py`) adds "knows" links to people already on file, and
  a row matching nobody is counted, never made a contact.
- **Program selection is advice, with its rejections on file.** `aurea_core/program_selection.py` takes a status and reason for every program, added never edited. A program below its ticket minimum is never chosen; no asset figure needs a fact. A crossed gate raises one adviser task per version and changes nothing. (B-440)
- **No gain budget is invented for India.** An Indian book takes a gain budget from the mandate or a figure the firm saved, else none, and says so. Fund scheme units carry three decimals; anything listed stays whole. Setting a model's weights keeps its nominations and refuses a change that would guess one. (B-425)
- **A scheme is added by AMFI code and its facts are what a person recorded from a document** (`aurea_core/scheme_facts.py`), added and never edited; unrecorded is "not assessed", an empty exit load means the document states none, and a tax class is never guessed. Suspended inflows bar purchases through `shelf.barred`, never sales. (B-426)
- **History from a file is kept apart from prices.** `aurea_core/price_history.py` holds who loaded it, when and from what; only `read_series` reads it, so it values, fills and overwrites nothing. A real price wins and a differing figure is listed; points are added, never edited, a file is withdrawn with a reason, and nothing is downloaded or interpolated. (B-444)
- **A gain budget is one taxpayer's.** `aurea_core/gain_budget.py` reads the year's record, else the mandates', else the firm's saved figure, else none, and never nets a family. Proposals are sized to what is left; approval, placing and direct orders adding gain past it are refused. With none, nothing is refused and the card says so. (B-433)
- **A class's return is its recorded build-up only while every component is on file**, and then nobody types over it (`aurea_core/cma_build_up.py`). Components, exit multiples and cross-checks are a person's, never supplied; a cross-check is never used. A vintage names one version, dated, with a methodology note. (B-428)
- **The asset mix counts what net worth counts.** `aurea_core/asset_mix.py` classifies only from what is on file, never a name; a hybrid without a recorded split stays unclassified. Records are added, never edited, and never contradict the class on file. Staff only. (B-427)
- **The construction scoreboard is worked out, never set.** `aurea_core/construction_scoreboard.py` counts the section 9 measures; an empty denominator is not assessed, and an accepted breach, excepted regular holding, unworked sale or unpriced holding never passes. Breach age runs from the worker's first sighting; a role reads only measures whose source it may read. (B-448)
- **An IPS class band, sleeve limit or credit floor** (`ips_sleeves.py`) is only what an adviser recorded from the document. A sleeve or floor is breached only where the book is outside it whatever is unrecorded; otherwise unsettled reads "not assessed". Purchases never take one further outside; an equity band stays within capacity. (B-429)
- **The scheme screen measures; it does not rank.** `aurea_core/scheme_screen.py` reads returns only from `read_series` month-ends; too little is "not assessed". A reference is a listed instrument research or the portfolio team names, never the benchmark; held-away uses it instead of the class one (this changes the "Held away" rule, which names SPY, AGG and VNQ). Drift is flagged only against limits recorded from the scheme document. (B-445)
- **A governed model changes only through a version research or the portfolio team proposes and a different person of those roles approves** (`aurea_core/model_governance.py`). The rebalancer works to that version and places nothing if it moved; the IPS outranks it. (B-431)
- **An allocation policy changes no likelihood.** `aurea_core/household_policy.py` holds what a client accepted, added and never edited. No assigned account may exceed its capacity ceiling or IPS, money due within three years holds no equity, and assigning moves nothing. `goal_tradeoff.likelihoods` works from current holdings; the "on policy targets" figure sits beside it for staff only, with its assumptions, feeding nothing and never called the goal's likelihood. (The owner decided this on 28 Nov.) (B-430)
- **A transition plan dates sales and places none.** `aurea_core/transition.py` sells only classified or reasoned exits, each taxpayer alone, inside their gain budget and never ahead of a load-free day unless a person says; what lacks a fact is "not assessed". Only an adviser adopts it, frozen. Its distance from model weights is at flat prices, never a tracking error; exit loads are read through `frictions.py`, and unrecorded is never zero. (B-436)
- **A thesis carries its evidence, and a watch trigger runs on a clock.** `aurea_core/research_file.py`: active or passive is recorded only with report, date and finding. A trigger fires only on recorded facts; only research or the portfolio team dispositions it, at any tier. Nothing is traded; `product_exit.py` lists holders. (B-446)
- **A governed model is bought by its scheme lines:** class targets split pro rata, each line else its recorded substitute else nothing. An off-model holding is never added to. No purchase, fallback included, buys what the shelf bars or the IPS restricts. (B-432)
- **After-tax figures use returns a person recorded;** an equity savings fund is taxed by its scheme's recorded tax class, else "not assessed". After-inflation figures name whose inflation they use, never a platform default; an IDCW holding is read from the recorded option. A switch between schemes is stated as a sale and a purchase from `in_switch_rule`, unreviewed. (B-438)
- **A cost by program is what is on file, line by line.** `aurea_core/program_costs.py`: a line with nothing recorded is "not assessed", never zero, and its column has no total; no indicative figure is used, and a performance fee is shown as terms, never worked out. A column paying a third party is not offered by a fee-only adviser, nothing is ranked, and a selection version keeps the comparison it was recorded with. (B-441)
- **Frictions are shown, never assumed** (`frictions.py`, India): an unrecorded exit load or uncited STT rate is "not assessed", never nil, and waiting holds today's price flat. Only an adviser records that a mandate holds loaded units; the rebalancer then trims only the load-free front, never holding an IPS or exclusion sale. (B-434)
- **The construction case shows what is worked from file.** Its seed never types a gain, load, budget or scheme fact to match the document; a difference or missing step is said (`docs/India_L200-3_mehta_case.md`). (B-449)
- **New money is read before a trim, and a SIP is never touched.** `aurea_core/new_money.py` (India) counts registered SIPs only, never a missed or unfit one, at flat prices. Trims wait only within months an adviser recorded; IPS and exclusion sales, the capacity ceiling and the cash floor do not wait. Approval raises a task. (B-435)
- **The anchor map says what was read.** `aurea_core/anchor_map.py` holds no figure: each Indian construction rule is a `law_figures` row with counsel's status, and an unread point is listed, never as a rule. A module reading a new construction figure adds it there. (B-450)
- **An STP is the client's signed instruction, two orders or neither.** `aurea_core/stp.py` redeems a recorded liquid fund into another scheme of the same fund house once a month, on the paper venue at real NAVs, after every check a direct order answers to; a miss is recorded, not retried. Each is a sale and a purchase for tax; the exit load is shown, not booked. (B-439)
- **A screen is what a person recorded.** `aurea_core/values_overlay.py` keeps results by provider and document; not screened is never compliant or excluded. A required screen buys only recorded-compliant, treats only non-compliant as restricted, and never stops a sale for itself. (B-442)
- **Manager diligence is what a person read off a document** (`aurea_core/manager_diligence.py`): caps are read only on stated terms, missing dispersion is "not provided", and only a PMS's TWRR is stated to a client, once a second person verifies it. AIF commitments are read against the adviser-recorded budget (`illiquidity.py`); none is "not assessed", a breach blocks nothing, and a fund tax statement feeds no tax figure. (B-447)
- **A model campaign proposes and never places** (`aurea_core/model_campaign.py`). The portfolio team states its window; every run stops at a proposal; an IPS mandate gets scheme changes only. One per version, nobody proposed twice; non-responders become adviser tasks. Only the mandate's adviser moves it between models. (B-437)
- **A restriction's tracking difference is measured, never forecast.** `aurea_core/tracking.py` reads today's restricted and unrestricted mixes over month-ends every line holds as real history; anything unfilled, cash, short or in another currency is "not assessed", naming it. It writes nothing. (B-443)
- While a systematic transfer runs, the rebalancer neither trims nor swaps its source holding (`stp_holds.py`); only an IPS or exclusion sale takes it, saying what the transfer is left. A set worked without it places nothing; a person's own sale is named, never blocked. (B-458)
- **The operations story** (`seed/india_operations.py`) goes through each module's own functions and writes no holding, cash, lot, trade or order. It records no consent as given, is added once, and leaves out any part a person's record stands in the way of. (B-483)
- **A corporate action is the firm's and posts once** (`aurea_core/corporate_actions.py`): locked, on the ledger. Only a mandatory dividend, split or return of capital applies from its terms; others record stated figures, change no position, and are refused without them. Also from this build, for a decision: analysis defect D18 (a CLAUDE.md wording point) awaits the owner. (B-462)
- **A fill the book refuses is a settlement break:** never shown or counted as settled or executed, and listed until resolved. Only the book's settlement status says an order settled. An Indian firm pays no venue fee on a mutual fund unit. (B-463)
- **A fund purchase of any amount takes the NAV of the day its funds are realised,** if later than the cut-off's day; with none on file it is "not assessed". Every card sending a fund order shows `nav_day`'s day if sent now, naming assumed figures; no rail timing or holiday is assumed, and a scheme's name is never read. (B-464)
- **No SIP dies silently** (`aurea_core/sip_failures.py`): a missed, untried or bounced instalment is queued with one adviser task until the record shows recovery or a person closes it. A bounce is recorded from its notice and only a confirmed debit recovers it. Nothing is retried. (B-465)
- **A submission and its answer are what a person recorded.** `aurea_core/txn_register.py` adds each submission and step from a document and writes no order, holding or cash. Rejects are per hundred submitted and straight-through is of those answered, with nothing on file "not assessed". Fund order records are read, never retyped, and no PAN or Aadhaar is kept. (B-466)
- **A holiday is what a person recorded from the circular.** `aurea_core/market_holidays.py` keeps exchange, clearing and fund lists per year, added and never edited; operations or compliance records one, and none is assumed or seeded. With none recorded, business days are weekdays and the reading says so; nothing on record is rewritten. (B-468)
- **A direct holder's corporate action is what a person recorded** (`aurea_core/holder_actions.py`): entitlement is the record-date book; an adviser or paraplanner records an election from evidence before the deadline, never advised or defaulted. Indian issuer money goes to the bank, not account cash. Postings use notice or advice figures; verification claims differences and repairs nothing. (B-469)
- **A statement file speaks only for what it states** (`aurea_core/statement_files.py`). Folios and demats match by recorded link, account number or fund order record, holdings by ISIN; accounts are never netted, and what no statement covers is not comparable. A file and a custodian statement never clear each other. Nothing writes the book. (B-470)
- **A reconciliation certificate is a person's and blocks nothing.** `aurea_core/recon_queue.py` works out whether a break is documented from what a person recorded, ages it against the firm's line (none: every standing break needs a status), and refuses a certificate while one lacks it. A certificate is added, never edited, partial naming what it does not cover, and shown beside bills and reports only. (B-472)
- **An error is recorded, never repaired.** `aurea_core/error_register.py`: operations records, compliance reviews, never the same person, and closing needs a root cause. A cost is a document's figure, else not assessed; a filled order is offset, never reversed; opening or closing resolves no break and writes no order, holding or cash. An empty register does not mean no errors. (B-476)
- **A campaign is previewed without writing and closed once.** `aurea_core/campaign_report.py` previews with the rebalancer's own reading; a stated minimum trade (none by default) lists what it leaves out, never a required sale. The portfolio team freezes the report after the window; unpriced assets are excluded and named. (B-480)
- **An incident clock is worked only where a figure has been read.** `aurea_core/incidents.py` runs one, the CERT-In hours in `law_figures` (assumed, unreviewed), from noticing and only for an incident classified cyber. Compliance records, added and never edited; nothing is filed or sent, an undrilled playbook reads not recorded, and a freeze window is shown and enforces nothing. (B-477)
- **The operations scoreboard reads its owners.** `aurea_core/operations_scoreboard.py` takes each of the ten measures from the module that owns the records and lists every pass and miss behind it. An empty denominator is not assessed, no target is assumed, payout adherence waits for B-473, and each role reads only what it may, an adviser their own households. (B-481)
- **A consent request is data** (`aurea_core/consent_requests.py`). Its last day and chase days are only what a person stated, never defaulted or moved; after it nothing is recorded or placed. The words are the proposal's own, sent in a person's name behind a Confirm card; a chase or expiry only raises an adviser's task. (B-479)
- **Client care sends only its `message`**, never its rationale, as the approver saw it, from the recorded adviser or a paraplanner (`client_outreach.py`); no model means none. Every message passes `messages.compose` and `promotion`, and a withdrawn one is kept. Nothing reaches a client without a person, at any tier. (B-498)
- **A fee is taken only when every gate still holds.** `aurea_core/fee_gates.py` works the agreement, fee, PMS and price gates again at approval. Cash is debited only while `fee_debit` consent stands for the household or the account's onboarding case. Only price blocks are accepted, with a reason; past debits are listed, never rewritten. (B-501)
- **A report says what it rests on.** `aurea_core/report_basis.py`: day, prices (synthetic named), estimates, and compliance's disclosure words or that none are recorded; no legal text is written. Only the recorded adviser approves, after India's paperwork. (B-499)
- **A composite states its window and a benchmark compares like with like.** Composite months weight by opening value; nothing under a year is annualised. A benchmark is measured only in the holdings' currency on closes near both ends, and alpha needs a recorded total return covering every account. (B-502, B-503)
- **Analytics shows only what is on file.** Fees are invoices; net new money is recorded movements, never trades; with no record it is not assessed, as are cost, margin, lifetime value and unrecorded wallet share. The book has no benchmark; each household reads its own. (B-504)
- **Performance never reads missing data as zero.** A posted split writes a ledger line; a transfer with no value, or a split whose price basis is not shown, leaves that holding out of its month, named, and the holding limiting a window is named. No seed writes a fund NAV. (B-505)
- **GST sits beside the fee, and an issued bill keeps what it was issued with.** `aurea_core/gst.py`: the admin records the GSTIN and place of supply from a document with a reason; with none there is no tax line. `amount` stays the fee (reconciliation and SEBI's cap read it); the debit takes fee and tax, a credit offsets both, and the rate is assumed and unreviewed. A pro rata rebill carries the original bill's rate and registration, and its set-off and refund count the tax. Every fee taken is read by financial year in `fees_taken.py`, performance fees included. (B-506)
- **The year's fees are recalculated, never repaired.** `aurea_core/fee_review.py` reads every family's year against agreement, mode, cap and each bill's snapshot (`fee_file.py`); unevidenced assets are "not assessed", and it writes no invoice. A person dispositions each line and records reimbursements from evidence, with interest only on compliance's recorded convention. An Indian adviser's AUA-mode fee counts cash, and says so, until compliance records securities only. (B-511)
- **A net-of-fees figure takes off each fee taken from cash once, less what came back,** and says the GST inside it; an unpaid bill is listed, not counted (`aurea_core/net_returns.py`). Realised tax beside a return is per taxpayer for a named tax year, never netted or totalled for a family, and not assessed where lots or a slab rate are missing. (B-508)
- **A quarterly pack freezes other modules' figures,** each with its source and day, and says not assessed where one cannot be worked out (`aurea_core/quarterly_pack.py`). It carries no benchmark or PMS account return, no model writes it, and only the household's recorded adviser publishes it. Compliance records its template and disclosure blocks; a block change forces a redraft. (B-512)
- **A close step is worked out from evidence, never set** (`aurea_core/quarter_close.py`). Owners and days are recorded and never edited. An empty denominator is not assessed, and cycle time is given only for a finished close. (B-514)
- **A report's release is checked in `aurea_core/report_release.py`:** only a synthetic, stale or missing price holds it, until the household's adviser accepts it with a reason. No outlier band is assumed, a restatement keeps the released report, and delivery counts only with evidence. (B-513)
- **XIRR and TWRR are both labelled.** `aurea_core/return_measures.py` annualises only from a year and gives no XIRR on a part history. A goal needs assigned managed accounts or a recorded share, and a scheme's return reads real NAVs only. Compliance or research record suppression thresholds with a reason; none is assumed, and no client tool reads returns. (B-507)
- **Fee terms change or end only from a signed document,** recorded by one person and confirmed by another (`aurea_core/fee_terms.py`). A mandate's day is billed once, and a leaving client nothing in advance. A bill past the last day is credited in full and rebilled pro rata; repayment is recorded from evidence. (B-510)
- **A PMS period is counted whole or not at all:** month-end values before it and at its end. Only the unit-value return is publishable, with a verifier's letter. No fee line is confirmed on a synthetic price; a flat-held holding needs a reason; old-basis lines are listed, never edited or debited. (B-500)
- **The demonstration's quarter close is seeded by `seed/india_reporting.py`:** synthetic month-end prices only where a month has none, and nothing billed, approved, released or consented. A quarter's returns read a monthly price at its month's end (`whole_months`). (B-516)
- **A wrapper comparison lays SIF, Category III AIF and an advisory hedge on one yearly return the adviser states ("stated by the adviser, not a forecast"), after each wrapper's own assumed tax rule.** A wrapper missing a fact is "not assessed", the investor's Category III tax is never assessed, and costs stand beside and are not deducted. A kept comparison is added, never edited, and tied to the selection version. Staff only; no client route or tool reads it. (B-534)
- **A product's risk tier is a label the shelf's controls read, never a control of its own.** Research records it on the shelf decision from a paper. Compliance signs off tiers 3 and 4, never the person who recorded the tier, and an unsigned tier 3 or 4 is not offered. A product with no tier is "not tiered", not tier 1. (B-535)
- **A product's approval memo is nine parts, each what a person read from a named document, added and never edited, with the latest per part standing (`aurea_core/product_approval.py`).** A part with nothing recorded reads "not assessed". The memo shows beside `offerable` and compliance's sign-off card and holds no offer back, because the shelf, the target market and the sign-offs already do. (B-536)
- **A SIF's terms are what its document states.** Only its minimum is read against a row. No limit on short exposure or exit load is on file, so none is read, and an interval structure is a SIF's alone. A chosen SIF line carries shorting-understood and interval-liquidity-understood as the adviser recorded them from the client's file, and cannot be chosen while either is no. Nothing here places an order. (B-537)
- **Insurance facts are what a person recorded from a policy, statement, quote or the IRDAI handbook; none is worked out, absent means "not recorded", and nothing is sold or recommended.** The 2021 ULIP premium line and fund management cap are assumed `law_figures` rows. A commercial annuity quote is kept apart from the retirement stack. (B-538)
- **An unbundling comparison lays a unit-linked or endowment policy against a term policy plus a fund on the statement and the adviser's stated term premium, cover and fund return, labelled "stated by the adviser, not a forecast".** Nothing is defaulted: a missing fact reads "not assessed", and tax and the cost of the term policy are not modelled. A kept comparison is added and never edited, stays in the adviser's file, surrenders nothing and moves no money. A SIP named for the proceeds is read only, and its goal is `link_sip_goal`'s. (B-539)
- **Small-savings caps and deposit insurance are read from what a person recorded (`aurea_core/savings_checks.py`).** A deposit is entered from a passbook and added never edited. A year with none recorded is "not assessed", and an amount over a cap is shown, not corrected. Sukanya's age condition is read from the recorded date of birth, and the girl-child condition only as a person states it. Bank deposits are read per bank and capacity against an assumed, unreviewed insurer limit. (B-540)
- **A bond's facts and a distribution's parts are what a person recorded from the document.** `aurea_core/bonds.py`: a rating always carries its agency and date, nothing is fetched, and no yield to maturity is worked. A distribution's parts must add to its stated total, and it is added and never edited. The after-tax bond line taxes the stated yield as interest, and a missing fact reads "not assessed". (B-541)
- **An ETF's screen is what a person recorded.** `aurea_core/etf_facts.py` holds each product's vehicle, spread, premium or discount and traded value from a stated screen or document, added and never edited. No iNAV is held or fetched, and nothing is read from a name. A market order on an ETF whose screen is absent, stale or thin is flagged against assumed, unreviewed lines in `order_guard` and never refused. (B-542)
- **Category checks read what a person recorded against a document's number.** A large and mid cap scheme's disclosed split is read against 35% in each of large and mid caps. No expense cap is held, so a recorded ratio reads "no cap on file". The B-30 allowance is never applied. The client-weighted ratio sits beside the lowest recorded on the firm's shelf, and a fund with no ratio, plan or real price is left out and counted. All figures are assumed and unreviewed until counsel records an opinion. (B-544)
- **A debt scheme's maturity, modified duration and yield are what a person recorded from its factsheet (`aurea_core/debt_facts.py`), added and never edited, each standing on its own.** The yield carries the document's own name and no yield to maturity is worked. The target-maturity ladder lays a goal's recorded date against the schemes maturing nearest it, with those facts. It is not advice, it adds no likelihood, and a goal with no date or a scheme with no maturity is not assessed. (B-545)
- **A PMS manager's tax drag is what a person read off the statement.** `aurea_core/pms_tax_drag.py` records a client's realised gains by completed tax year and the manager's turnover, added and never edited. The tax is `tax_india`'s estimate, worked per taxpayer and never across a family. A client with no statement is not assessed, and the book's sales are listed beside it, never added. (B-546)
- **A loan against securities is the lender's terms as a person recorded them from its letter (`aurea_core/securities_loans.py`): the advance rate and the call level are never assumed, and a missing real price or term is "not assessed".** Headroom and the fall to a call are arithmetic on those terms. The borrow-or-sell comparison is laid out and never advised. Whether the platform earns on a loan is recorded from a document and shown to the client through a read-only tool. (B-547)
- **An overseas route is what a person recorded, and the checklist is items to confirm.** `aurea_core/international_routes.py`: a scheme's headroom is what its fund house's notice states, added and never edited and blocking nothing, and none on file is "not assessed". A GIFT City fund is recorded from its document. The foreign-asset checklist lays out items as on file, not on file or to confirm, is not advice and is not reviewed by counsel. The three-route comparison ranks nothing. (B-548)
- **Digital and physical gold are recorded by a person from a statement or receipt (`india_savings` `digital_gold` and `physical_gold`) and shown as outside securities regulation, a disclosure and never a ban.** Grams are never priced. The statement is a `law_figures` entry that reads as assumed and unreviewed until counsel records an opinion. A gold fund fact (ETF or fund of ETFs) is research's, from the scheme document, and a fund is a security. (B-549)
- **The shelf scoreboard reads only what the shelf, tiers, comparisons and program files record.** A product with no tier is its own row and is never defaulted. An eligibility check counts only as the gate stored with the file, and progress in working down legacy products is not measured. (B-550)
- **The product file reads and records nothing.** `aurea_core/product_file.py` lays one product's five lenses, tier and sign-off, target market, shelf decision and alternatives not taken side by side, from the memo and the modules that hold each reading. A lens or reading with nothing recorded is "not assessed". It blocks no offer, and an adviser sees alternatives only for their own clients. (B-551)
- **The anchor map also carries the L200-6 anchors (IRDAI, OBPP and DICGC, REIT/InvIT, RBI loans against securities).** Each rule is an existing `law_figures` row, assumed and not reviewed by counsel until compliance records an opinion; what the document names and no figure holds is listed unread with what stands in for it. A new figure is added to its anchor in the same change. (B-552)
- **The products-shelf demonstration (`seed/india_products.py`) is invented facts recorded through the L200-6 features, only where nothing is on file, never over a person's record.** It writes no holding, cash, lot, price or NAV. The overseas headroom needs a real AMFI scheme and is not seeded. (B-553)
- **Firm scope.** `household_brain` and every `for_household` take a required keyword-only `firm_id`. Never
  make it optional. Agents pass `ctx.firm.id`; routes pass `firm.id`.
- **A legal figure carries its law.** `aurea_core/law_figures.py` holds each exemption, allowance and rate with its
  source, as-of date and window; one past its window reads expired, never a countdown. A figure the code would assume
  is named as assumed or not used. Check a new one against its source before a client relies on it. A figure set
  year by year (the US exclusions and brackets) keeps a version per year and is read with the firm's today.
- **Today is the firm's day.** A date a person reads (an age, a tax year, a due date, a settlement) is
  `firm_time.today(firm)` or `today_of(session, firm_id)`; `utcnow()` is for stored instants only.
- **An outside agent calls Astra as one person, and a change waits for them.** `aurea_core/outside_agents.py`: `/api/mcp` is an
  MCP server, off until the administrator switches `outside_agents` on with a reason. A key is made by staff for themselves,
  shown once, kept as a hash, and opens only that endpoint; a person's sign-in does not open it. The tools are the conversation's
  for the person's role, less `open_view`; a state-changing one is put as a Confirm card to that person on the key's own
  conversation and carried out once only when they confirm in Astra. The key is checked on every call, revoked by its person or
  the administrator with a reason, and every call is on the audit log without its inputs. A client makes no key.
- **The Foundation is native until an administrator says otherwise.** `app/foundation/`: each domain (parties,
  accounts, positions, activity, prices, crm) is owned by native (Astra's own tables, the default, which syncs nothing)
  or an adapter, in `firm.settings["foundation"]["sources"]`, set only by the admin with a reason
  (`platform_admin.set_foundation_owner`). An owned domain comes in through its connector's sync by (source,
  external_id) into the same tables, so every reader is unchanged; a record changed here and at the source is a break
  with its evidence, never overwritten in either direction. Astra's writes in an owned domain leave as a command (a CRM
  activity) and appear when the sync brings them back, or are refused naming the owner. What an owner cannot supply
  (tax lots) reads not assessed. Conformance is `tests.verify_foundation_contract`.
- **An agent remembers what a person told it, and nothing else.** `aurea_core/decision_memory.py`: a proposal carries
  the last decision on the same finding with its reason; a hold or a note is made by a person who may decide that
  agent's proposals, in their words, from a proposal, on the audit log, a hold for a year at most. A run says what a
  hold kept back. A control's finding (supervision, IPS, reconciliation, billing, book integration, screening) is
  never held. Nothing here widens autonomy, and no model writes a preference.
- **A simulation can be thrown away.** `app/simulations/<key>/` stands in for a system we do not have yet (a wealth
  platform, an aggregation feed, a news service, a LinkedIn export); the feature it feeds is real and reads only a
  seam that the real source will use too. Nothing outside `app/simulations` imports it; `install_all` runs only when
  `AUREA_SIMULATIONS` is on; it acts only for a firm that opted in; every row it writes is tagged `simulated:<key>`
  and nothing untagged, no audit or ledger entry; what it supplies carries `simulated: true` and shows a chip.
  `python -m app.simulations discard` removes it all, and `tests.verify_simulations` proves a discard leaves every
  table as it was (`docs/03_Architecture/simulations.md`).
- **An order on a book a product owns goes to that product.** `foundation/orders.py`: with the positions owned by an
  adapter that takes `orders.place` (the wealth platform through MCP, `foundation/adapters/mcp.py`, profile in
  `docs/03_Architecture/foundation-mcp-profile.md`), `venue_for_firm` is that product. An order leaves as a command and
  waits as placed; holdings, cash and the trade change only when the sync brings the product's trade back
  (`lineage.order_ref`), which records the fill as booked, never through `orders.settle`. A product that takes no
  orders, or does not own the activity, refuses naming itself. The guards run unchanged; on a book with no lots a sale's
  gain reads not assessed. What an MCP server declares it supplies is recorded in `settings["foundation_declared"]`,
  never assumed. A firm whose positions are native keeps the paper venue exactly.
- **The anchor map lists each Indian rule once.** Each construction, product and compliance rule comes once, from
  `law_figures`. An anchor with nothing held lists only what is not yet read. A module that starts reading such a figure
  adds it to `aurea_core/anchor_map.py`.
- **A legal figure reads by its label, and an unassessed reading says why.** It is never listed by its key. A reading
  that is "not assessed" shows why as chips: the role's limit, what was left out and counted, or nothing held.
- **A complaint's days are the law's and the firm's, kept apart.** 21 days is the limit, and compliance alone records
  an internal target, none by default (`aurea_core/complaints.py`). Later stages and linked records are added steps.
  Annexure C averages over complaints resolved, and withdrawn is counted apart.
- **An obligation's evidence is read or recorded, never declared.** Evidence is read from its module or recorded by a
  person with the document (`aurea_core/compliance_program.py`); nobody declares a row automated. Reviews, evidence and
  changes are added and never edited, and an empty grid is not assessed. An Indian firm's rows are Indian; US rows on it
  are inactive, not deleted.
- **A risk profile is refreshed on the cycle the firm states.** `aurea_core/profile_refresh.py`: compliance records the
  months with the document that states them and a reason; there is no default, and with none recorded due dates are not
  assessed. A profile past its date holds nothing; the recorded adviser gets a task.
- **A finding closes on evidence, by a second person.** An audit, its findings and a regulator's actions are what a
  person recorded, added and never edited (`aurea_core/audit_findings.py`). A finding has an owner and due day, raises a
  task and blocks nothing; it closes only on remediation evidence, by a second person. Other modules add findings
  through `add_finding`.
- **A regulatory change is what compliance recorded from the document.** `aurea_core/regulatory_changes.py`: entries and
  steps are added and never edited, and where one stands is worked out. An unread change ages from the day it reached
  the firm with no assumed period, raises tasks and blocks nothing. It changes no rule or law figure.
- **A mandate's capacity is what a person recorded from the signed agreement.** `aurea_core/capacity_register.py`, added
  and never edited, by compliance or a branch leader, writes the track `licences.track_for` reads. A default holds
  orders and reads "not recorded". A change to the mandate or its accounts raises a review task and blocks nothing.
- **Advice cites what it relies on.** `aurea_core/advice_citations.py` freezes onto a recommendation the product records
  on file that day, never summarised or updated. Cited means every named product has a record, not that it bears out the
  advice. Missing citations block nothing.
- **An association is what its document says.** `aurea_core/associations.py`: compliance records each arrangement with a
  creator, referrer, product maker or platform, added and never edited; registration and payment are the document's
  words, checked with nobody. Nothing calls a form permitted until counsel reads it. A review day only a person gave
  raises a task and blocks nothing.
- **Compliance may not approve a promised return.** That holds for all marketing. An approval stands to its recorded day
  or the firm's own period (none assumed) and can be withdrawn. Where a piece is live is a person's record compared by
  text hash, never crawled; problems raise tasks and block nothing. An outside approval reference is required by
  nothing.
- **AML supervision is what a person recorded.** `aurea_core/pmla_supervision.py`: training, escalation rehearsals and
  the firm's own next-test day, with no legal period assumed. The independent test and its findings sit on the audit
  register, never run by the officers it tests. An STR chronology's facts each carry a day and source, and block
  nothing.
- **Segregation is read from what was recorded.** It reads recorded capacity, never an applied default
  (`aurea_core/segregation_control.py`). The scheduled join records what it found and raises tasks; compliance opens the
  case on the findings register, which cannot close while the records still show the exception.
- **A surveillance case says whether it was substantiated, and its values are on record.** A person records the outcome,
  never inferred; someone else checks a sample. Scenario values change only by compliance's proposal and a second
  person's approval, and a change closes no open alert.
- **Advice given outside Astra is what a person recorded.** Each record says where the copy is kept; Astra captures and
  holds none (`aurea_core/communications.py`). Each adviser or paraplanner attests only for themselves, on the firm's
  own cycle; lateness raises a task and blocks nothing. Records, attestations and messages show assumed retention, and
  nothing is deleted.
- **The proof of a piece of advice reads what is on file and calls nothing suitable or compliant.** `aurea_core/advice_proof.py` (B-596) lays one proposal out in the order it happened and lists gaps as facts: the paperwork is read as of today (nothing keeps it as of the approval), a consent a person typed proves what was typed, and the ledger chain is the firm's own database's and anchored nowhere outside it. It writes nothing, and no client reads it.
- **A ledger seal is kept outside, and certifies nothing.** `aurea_core/ledger_seal.py` (B-597) gives the head's number and hash for compliance or a branch leader to keep where no administrator of the database can change it; nothing is stored here. A held seal is checked against the chain and names what changed up to it.
- **The audit binder reads and never certifies.** `aurea_core/audit_binder.py` reads each register through its own
  module, lists what is not on file, and calls nothing complete or compliant. Compliance freezes it, added and never
  edited; a branch leader reads it, and suspicious-report timeliness and monitoring are compliance's alone.
- **An undecided alert never ages out.** A monitoring alert stays in the queue until a person decides it. A movement
  shown by two records is counted once. India's conduct scenarios read only the book and recorded facts, and an alert is
  a question for a person.
- **The compliance scoreboard reads its owners.** `aurea_core/compliance_scoreboard.py` takes each of the nine measures
  from the register that owns it and lists the records behind it. An empty denominator is not assessed and no target is
  assumed. A role reads only what the owners admit; it writes nothing and never says the firm is compliant.
- **A distributor number is what its document states.** `aurea_core/distributor_numbers.py`: compliance records an ARN
  (of a recorded group entity, or the firm's own only with a distributor licence) and each person's EUIN with the
  validity stated, added and never edited. An order's EUIN is read against them on its day; it holds nothing, and not on
  record is not wrong.
- **The mock audit demonstration is labelled and moves nothing.** `seed/india_compliance.py` writes invented records
  through each module to the demonstration firm only, and adds nothing a second time. It writes no regulator's action
  and moves no money.
- **A name in its own script is recorded by a person, and an autonomy policy is withdrawn, never deleted.**
  `aurea_core/native_name.py`: `person.native_name` is what a person recorded (`record_native_name`), and the masker
  (`llm/redaction.py`) hides it and names that sound like it; matching by sound over-masks and misses, and says so.
  An `AutonomyPolicy` is set through `autonomy.set_policy` with a rationale and taken off through `autonomy.remove`
  with a reason; one live policy per scope (`uq_policy_scope_live`), and the withdrawn ones stay on record.
- **The access log is never called complete, and a client's ask is a task.** `aurea_core/access_log.py`: one write
  (`note_read`) feeds who opened a household and who opened a file, list reads go to `list_access`, and what is not
  logged is named (`NOT_LOGGED`). How long it is kept is the firm's statement with its source, set by compliance; none
  on file reads not assessed, and nothing is removed. A client reads their own privacy position (`read_my_privacy`);
  withdrawing a consent or asking for their data becomes a task for a person (`client_data_request.py`) and changes
  nothing. A JSON export masks by field name (`data_export.classify`), so a field nobody classified is not masked.
- **A model call says what it cost and whether it finished.** `llm/prices.py` is the one price list: each model id's
  list price (input, output, cache write, cache read) with its source and the day it was read. A model not on it is not
  priced: its call is recorded `unpriced` and counted as unpriced, never costed at a guessed rate or another model's,
  and listing a price moves no firm to that model (B-608, B-607 do). Each routed task states its temperature
  (`prices.TEMPERATURE`), a model not known to accept one gets none, and the call record keeps what was sent. A reply
  stopped at the length limit (`LLMResult.cut_off`, `llm/base.CUT_OFF_REASONS`) is recorded as cut off, says so where it
  is shown and stored (`CUT_OFF_NOTE`), runs no tool call it cut off, and is never handed on as finished words or data:
  `usage.generate` gives a caller no words unless it asks (`partial`), and narration gives its deterministic text.
  Structured output comes back in its schema's shape (`schema=`), never fished out of free text.
- **A use case's tier holds a change only when a person set it, and a change is found at start-up.**
  `ai_use_case.tier_basis` says whether a tier was seeded or set by a person; `ai_changes.at_startup` compares the
  model, prompt and tool catalogue with what was last accepted and gives compliance a task. Nobody records a change by
  hand: the route is gone.
- **An evaluation Astra runs is marked as Astra's.** `aurea_core/ai_eval_run.py` (`run_ai_evaluation`, behind a Confirm
  card, `decision_rights.AI_EVALUATION_RUNNERS`) calls the real model on the recorded cases and stores each result
  with `run_by_astra`; the pass mark and the bar's window are compliance's settings. A pass is that run on those cases,
  never a statement that the use is safe.
- **New Zealand is read from what a person recorded and the law as read.** Bright-line runs from the title
  registration date on the 2-year test, and a property with no registration date is not assessed. A loss on shares
  held on capital account shows no saving, and a New Zealand taxpayer carries no gain budget. A PIR not on file is not
  28%. KiwiSaver rates and the PIR list are `law_figures`. A firm's regime comes from its market, never from a stored
  regulator that disagrees. A rule nothing evaluates reads "not checked", never passed. An IRD number is checked by
  `ird_number.py` and shown masked. A household's currency is what an adviser recorded from a document, and nothing
  converts.
- **A firm runs on its own model key, else the platform's.** `app/llm/platform_key.py`: a firm's key (Admin, Models) comes
  first, then the default the platform owner saves on `/superadmin`, then the deployment's `ANTHROPIC_API_KEY`. Either key is typed
  on its page only, shown by its last four, and never reaches a tool, the conversation or the audit log.
- **Honesty.** Nothing fills on a synthetic price, and a valuation that uses one carries
  `price_source: "synthetic"`; the paper venue never claims a market was reached; a filled order is
  offset, never reversed.
- **Program selection is advice, with its rejections on file.** `aurea_core/program_selection.py` takes a status and
  reason for every program, added never edited. A program below its ticket minimum is never chosen; no asset figure
  needs a fact. A crossed gate raises one adviser task per version and changes nothing.
- **No gain budget is invented for India.** An Indian book takes a gain budget from the mandate or a figure the firm
  saved, else none, and says so. Fund scheme units carry three decimals; anything listed stays whole. Setting a
  model's weights keeps its nominations and refuses a change that would guess one.
- **A scheme is added by AMFI code and its facts are what a person recorded from a document**
  (`aurea_core/scheme_facts.py`), added and never edited; unrecorded is "not assessed", an empty exit load means the
  document states none, and a tax class is never guessed. Suspended inflows bar purchases through `shelf.barred`,
  never sales.
- **History from a file is kept apart from prices.** `aurea_core/price_history.py` holds who loaded it, when and from
  what; only `read_series` reads it, so it values, fills and overwrites nothing. A real price wins and a differing
  figure is listed; points are added, never edited, a file is withdrawn with a reason, and nothing is downloaded or
  interpolated.
- **A gain budget is one taxpayer's.** `aurea_core/gain_budget.py` reads the year's record, else the mandates', else
  the firm's saved figure, else none, and never nets a family. Proposals are sized to what is left; approval, placing
  and direct orders adding gain past it are refused. With none, nothing is refused and the card says so.
- **A class's return is its recorded build-up only while every component is on file**, and then nobody types over it
  (`aurea_core/cma_build_up.py`). Components, exit multiples and cross-checks are a person's, never supplied; a
  cross-check is never used. A vintage names one version, dated, with a methodology note.
- **The asset mix counts what net worth counts.** `aurea_core/asset_mix.py` classifies only from what is on file,
  never a name; a hybrid without a recorded split stays unclassified. Records are added, never edited, and never
  contradict the class on file. Staff only.
- **The construction scoreboard is worked out, never set.** `aurea_core/construction_scoreboard.py` counts the section
  9 measures; an empty denominator is not assessed, and an accepted breach, excepted regular holding, unworked sale or
  unpriced holding never passes. Breach age runs from the worker's first sighting; a role reads only measures whose
  source it may read.
- **An IPS class band, sleeve limit or credit floor** (`ips_sleeves.py`) is only what an adviser recorded from the
  document. A sleeve or floor is breached only where the book is outside it whatever is unrecorded; otherwise
  unsettled reads "not assessed". Purchases never take one further outside; an equity band stays within capacity.
- **The scheme screen measures; it does not rank.** `aurea_core/scheme_screen.py` reads returns only from
  `read_series` month-ends; too little is "not assessed". A reference is a listed instrument research or the portfolio
  team names, never the benchmark; held-away uses it instead of the class one, in place of SPY, AGG or VNQ above.
  Drift is flagged only against limits recorded from the scheme document.
- **A governed model changes only through a version research or the portfolio team proposes and a different person of
  those roles approves** (`aurea_core/model_governance.py`). The rebalancer works to that version and places nothing
  if it moved; the IPS outranks it.
- **An allocation policy changes no likelihood.** `aurea_core/household_policy.py` holds what a client accepted, added
  and never edited. No assigned account may exceed its capacity ceiling or IPS, money due within three years holds no
  equity, and assigning moves nothing. `goal_tradeoff.likelihoods` works from current holdings; the "on policy
  targets" figure sits beside it for staff only, with its assumptions, feeding nothing and never called the goal's
  likelihood.
- **A transition plan dates sales and places none.** `aurea_core/transition.py` sells only classified or reasoned
  exits, each taxpayer alone, inside their gain budget and never ahead of a load-free day unless a person says; what
  lacks a fact is "not assessed". Only an adviser adopts it, frozen. Its distance from model weights is at flat
  prices, never a tracking error; exit loads are read through `frictions.py`, and unrecorded is never zero.
- **A thesis carries its evidence, and a watch trigger runs on a clock.** `aurea_core/research_file.py`: active or
  passive is recorded only with report, date and finding. A trigger fires only on recorded facts; only research or the
  portfolio team dispositions it, at any tier. Nothing is traded; `product_exit.py` lists holders.
- **A governed model is bought by its scheme lines:** class targets split pro rata, each line else its recorded
  substitute else nothing. An off-model holding is never added to. No purchase, fallback included, buys what the shelf
  bars or the IPS restricts.
- **After-tax figures use returns a person recorded;** an equity savings fund is taxed by its scheme's recorded tax
  class, else "not assessed". After-inflation figures name whose inflation they use, never a platform default; an IDCW
  holding is read from the recorded option. A switch between schemes is stated as a sale and a purchase from
  `in_switch_rule`, unreviewed.
- **A cost by program is what is on file, line by line.** `aurea_core/program_costs.py`: a line with nothing recorded
  is "not assessed", never zero, and its column has no total; no indicative figure is used, and a performance fee is
  shown as terms, never worked out. A column paying a third party is not offered by a fee-only adviser, nothing is
  ranked, and a selection version keeps the comparison it was recorded with.
- **Frictions are shown, never assumed** (`frictions.py`, India): an unrecorded exit load or uncited STT rate is "not
  assessed", never nil, and waiting holds today's price flat. Only an adviser records that a mandate holds loaded
  units; the rebalancer then trims only the load-free front, never holding an IPS or exclusion sale.
- **The construction case shows what is worked from file.** Its seed never types a gain, load, budget or scheme fact
  to match the document; a difference or missing step is said (`docs/India_L200-3_mehta_case.md`).
- **New money is read before a trim, and a SIP is never touched.** `aurea_core/new_money.py` (India) counts registered
  SIPs only, never a missed or unfit one, at flat prices. Trims wait only within months an adviser recorded; IPS and
  exclusion sales, the capacity ceiling and the cash floor do not wait. Approval raises a task.
- **The anchor map says what was read.** `aurea_core/anchor_map.py` holds no figure: each Indian construction rule is
  a `law_figures` row with counsel's status, and an unread point is listed, never as a rule. A module reading a new
  construction figure adds it there.
- **An STP is the client's signed instruction, two orders or neither.** `aurea_core/stp.py` redeems a recorded liquid
  fund into another scheme of the same fund house once a month, on the paper venue at real NAVs, after every check a
  direct order answers to; a miss is recorded, not retried. Each is a sale and a purchase for tax; the exit load is
  shown, not booked.
- **A screen is what a person recorded.** `aurea_core/values_overlay.py` keeps results by provider and document; not
  screened is never compliant or excluded. A required screen buys only recorded-compliant, treats only non-compliant
  as restricted, and never stops a sale for itself.
- **Manager diligence is what a person read off a document** (`aurea_core/manager_diligence.py`): caps are read only
  on stated terms, missing dispersion is "not provided", and only a PMS's TWRR is stated to a client, once a second
  person verifies it. AIF commitments are read against the adviser-recorded budget (`illiquidity.py`); none is "not
  assessed", a breach blocks nothing, and a fund tax statement feeds no tax figure.
- **A model campaign proposes and never places** (`aurea_core/model_campaign.py`). The portfolio team states its
  window; every run stops at a proposal; an IPS mandate gets scheme changes only. One per version, nobody proposed
  twice; non-responders become adviser tasks. Only the mandate's adviser moves it between models.
- **A restriction's tracking difference is measured, never forecast.** `aurea_core/tracking.py` reads today's
  restricted and unrestricted mixes over month-ends every line holds as real history; anything unfilled, cash, short
  or in another currency is "not assessed", naming it. It writes nothing.
- **A running STP keeps its source.** While a systematic transfer runs, the rebalancer neither trims nor swaps its
  source holding (`stp_holds.py`); only an IPS or exclusion sale takes it, saying what the transfer is left. A set worked
  without it places nothing; a person's own sale is named, never blocked.
- **A corporate action is the firm's and posts once** (`aurea_core/corporate_actions.py`): locked, on the ledger. Only a
  mandatory dividend, split or return of capital applies from its terms; others record stated figures, change no position,
  and are refused without them.
- **A fill the book refuses is a settlement break:** never shown or counted as settled or executed, and listed until
  resolved. Only the book's settlement status says an order settled. An Indian firm pays no venue fee on a mutual fund unit.
- **A fund purchase of any amount takes the NAV of the day its funds are realised,** if later than the cut-off's day; with
  none on file it is "not assessed". Every card sending a fund order shows `nav_day`'s day if sent now, naming assumed
  figures; no rail timing or holiday is assumed, and a scheme's name is never read.
- **No SIP dies silently** (`aurea_core/sip_failures.py`): a missed, untried or bounced instalment is queued with one
  adviser task until the record shows recovery or a person closes it. A bounce is recorded from its notice and only a
  confirmed debit recovers it. Nothing is retried.
- **A submission and its answer are what a person recorded.** `aurea_core/txn_register.py` adds each submission and step
  from a document and writes no order, holding or cash. Rejects are per hundred submitted and straight-through is of those
  answered, with nothing on file "not assessed". Fund order records are read, never retyped, and no PAN or Aadhaar is kept.
- **A holiday is what a person recorded from the circular.** `aurea_core/market_holidays.py` keeps exchange, clearing and
  fund lists per year, added and never edited; operations or compliance records one, and none is assumed or seeded. With
  none recorded, business days are weekdays and the reading says so; nothing on record is rewritten.
- **A direct holder's corporate action is what a person recorded** (`aurea_core/holder_actions.py`): entitlement is the
  record-date book; an adviser or paraplanner records an election from evidence before the deadline, never advised or
  defaulted. Indian issuer money goes to the bank, not account cash. Postings use notice or advice figures; verification
  claims differences and repairs nothing.
- **A statement file speaks only for what it states** (`aurea_core/statement_files.py`). Folios and demats match by
  recorded link, account number or fund order record, holdings by ISIN; accounts are never netted, and what no statement
  covers is not comparable. A file and a custodian statement never clear each other. Nothing writes the book.
- **A reconciliation certificate is a person's and blocks nothing.** `aurea_core/recon_queue.py` works out whether a break
  is documented from what a person recorded, ages it against the firm's line (none: every standing break needs a status),
  and refuses a certificate while one lacks it. A certificate is added, never edited, partial naming what it does not
  cover, and shown beside bills and reports only.
- **An error is recorded, never repaired.** `aurea_core/error_register.py`: operations records, compliance reviews, never
  the same person, and closing needs a root cause. A cost is a document's figure, else not assessed; a filled order is
  offset, never reversed; opening or closing resolves no break and writes no order, holding or cash. An empty register
  does not mean no errors.
- **An incident clock is worked only where a figure has been read.** `aurea_core/incidents.py` runs one, the CERT-In hours
  in `law_figures` (assumed, unreviewed), from noticing and only for an incident classified cyber. Compliance records, added
  and never edited; nothing is filed or sent, an undrilled playbook reads not recorded, and a freeze window is shown and
  enforces nothing.
- **A consent request is data** (`aurea_core/consent_requests.py`). Its last day and chase days are only what a person
  stated, never defaulted or moved; after it nothing is recorded or placed. The words are the proposal's own, sent in a
  person's name behind a Confirm card; a chase or expiry only raises an adviser's task.
- **A campaign is previewed without writing and closed once.** `aurea_core/campaign_report.py` previews with the
  rebalancer's own reading; a stated minimum trade (none by default) lists what it leaves out, never a required sale. The
  portfolio team freezes the report after the window; unpriced assets are excluded and named.
- **The operations scoreboard reads its owners.** `aurea_core/operations_scoreboard.py` takes each of the ten measures from
  the module that owns the records and lists every pass and miss behind it. An empty denominator is not assessed, no target
  is assumed, payout adherence waits for B-473, and each role reads only what it may, an adviser their own households.
- **Every model call is masked, and masking is never claimed complete.** Every call goes through `llm_service` with a
  masker (`llm/redaction.py`); a new table naming a person or identifier is added to `redaction._sources`. A whole
  Aadhaar number is never stored or sent (`core/aadhaar.py`).
- **Evidence is withdrawn, never deleted.** `aurea_core/withdrawal.py` marks the row with who, when and a required
  reason, and ledgers ids only. `models/withdrawal.py` hides it from every ORM read; a new evidence table takes
  `Withdrawable`.
- **A model call is made through `llm/usage.py`, and leaves one record.** `usage.generate` (or the conversation's gateway) applies the firm's routing, token ceiling, cost cap and masker and writes one `llm_usage` row: the use, model, tokens and fingerprints of the instructions, tools and request, never the words. Nothing else calls `llm_service` (`verify_model_calls` scans for it). A reply, a proposal and its ledger entry carry the stamp of the calls behind them; no call reads "no model call", a record from before reads "not recorded". A call a model answered carries the milliseconds to its whole answer, and a streamed one the time to its first words; a time that was not measured is empty, never a guess.
- **The AI register is read from the code, and certifies nothing.** `aurea_core/ai_register.py` lists every AI use from what runs; a new place a model is called from is added to `catalogue()`. A tier is compliance's, with a reason, and a use nobody tiered has none: it is never given one. A share with nothing under it is not assessed.
- **A good-enough bar is what compliance stated, and it holds nothing.** `aurea_core/ai_bar.py`: a quality measure, latency and cost a call, with a reason, added and never edited; none stated reads not assessed, and no figure is ever a default. Measured figures come from the calls on record on the models the use runs on now and from decided proposals; too few to measure, or a model with no price, reads not assessed. A change is still decided by the tier and the evaluation alone.
- **An evaluation is what a person recorded from a document.** `aurea_core/ai_evaluation.py` runs no case and calls no model; the result is worked out from the case families and not assessed is not a pass. It stands only for the model, instructions and tools it was run on, is added and never edited, and is withdrawn with a reason. A use whose recorded tier is high is held (`decision_rights.AI_TIERS_HELD`): a change that reaches it needs a standing pass recorded by someone other than the person making or accepting the change.
- **A change to a model, prompt or tool catalogue is on the change log, and accepting it is compliance's.** `aurea_core/ai_changes.py` detects it from fingerprints at the use's next model call; detecting is not stopping, and nothing here says a change is safe. An administrator changes a model with a reason (`platform_admin.update_firm`); compliance accepts what a deployment changed (`accept_ai_change`). Entries are added and never edited.
- **The access log says who signed in badly, who opened which household and what was refused, and it is never called complete.** `aurea_core/access_log.py`: a failed or refused sign-in to a known account is on the audit log, a staff read of a household through a route or tool that names it is one `household_access` row (one per person, household and route in ten minutes), and a refusal by role or of a household outside the firm is an `entitlement_violation` the AI register leaves out of its count. Added and never edited, ids and facts only: never a password, a token, an identifier or words a person typed. Compliance and the administrator read it (`decision_rights.ACCESS_LOG_READERS`); no adviser, branch leader or client reads who looked at what. A failed log write never fails the read (`core/access_note.py`). A lockout applies only where the administrator set both figures (`rulebook.SETTINGS`); none is a default. `NOT_LOGGED` lists what is not recorded and a new gap is added there; how long it is kept is not assessed. It limits nobody's access.
- **A notification tree is the playbook's own, and no clock is worked for a data breach.** `aurea_core/incidents.py`: compliance records a playbook's tree from the approved playbook (who is told, in its order, within its time where it states one), whole for one version, a later recording standing over the earlier, which stays. An incident is read against the tree of the version standing when it was noticed and never another's; the times are the firm's, never a legal clock, and a tree tells nobody. A report may be recorded as made to the Data Protection Board or the people affected, and nothing is measured for either until counsel states the rule and it is a `law_figures` row. A drill's rehearsed report is timed only from the minutes its record states, against the same assumed hours as the clock; none stated reads not timed, never inside.
- **A reminder's title carries its period.** `india_reminders` finds a task by its title, so an obligation that recurs carries its day or period there (`task_label` where the label shown stays plain); a task raised under an older title counts only for the item due on that task's own day.
- **An architecture anchor says what the code does, not that a rule is met.** The L200-8 anchors on `aurea_core/anchor_map.py` hold a rule only where a `law_figures` row exists; every other point is "not yet read" beside what the product really does, which is "not built" or "not assessed" where that is the truth. When one of those is built, its line changes in the same commit.
- **A privacy notice is what compliance recorded, and a consent says what it covers.** `aurea_core/data_protection.py`, India only: a notice version is recorded by compliance from the firm's own document (its purposes and kinds of data in its own words), added and never edited, a change is a new version. The consent registry holds the notice given (`data_notice`) and the consent to purposes that notice names (`personal_data`); any consent may carry its notice version and purposes, and a purpose the notice does not name is refused. A withdrawal is a new record and may name some purposes. The lawful basis for a purpose is not assessed and waits for counsel: no code names one, writes notice or consent wording, or says either meets the Act. Not on file does not mean not given, and nothing is backfilled.
- **A withdrawal stops only what something enforces.** A purpose stops processing only where compliance tied it to a key in `data_protection.PROCESSING` and a gate reads `data_protection.stopped`; today that is persona profiling (`persona.build`). Every other read is listed as not stopped. A new key is added only with the gate that reads it.
- **A data request is recorded, decided by compliance, and never worked against a clock nobody stated.** `aurea_core/data_requests.py`, India only: a request a person makes about their own data (access, correction, erasure, grievance, nomination) is recorded by staff from its evidence, and each step after is added, dated and never edited; the state is worked out from the steps. Whoever looks after clients records and acknowledges; compliance alone assigns, decides and marks done, and alone reads a decision's basis (`decision_rights.DATA_REQUEST_RECORDERS`, `DATA_REQUEST_DECIDERS`). The response time reads not assessed until counsel states the rule and it is a `law_figures` row; a due day shows only where a person recorded one with where it comes from. The register reads no screening or monitoring record, is never called complete, and no client holds a tool for it.
- **Erasure is a restriction, never a delete.** Accepting an erasure request deletes, anonymises and edits nothing: the ledger and registers stay. It stops what `data_protection.stopped` stops for that household and says every other read is not stopped. Counsel is to confirm.
- **An export leaves through its route, masked, and is on the audit log.** `aurea_core/data_export.py`: the client master and transactions (from the native adapter's contract records) and the SIP registry, as CSV of fixed columns, for the firm or one household, made by compliance or the administrator (`decision_rights.DATA_EXPORTERS`). A PAN is masked in every file; a whole identifier in a file is the owner's decision and is not built. Every export is one audit entry (who, which file, how many rows, never its contents). A text cell starting with =, +, - or @ is written as text (`data_export.safe`); a new export goes through `to_csv`. The conversation's tool lists files and exports made and returns no client data.

## Working in this repo

- **The backlog is `docs/BACKLOG.md`, and there is only one.** A plan or "what next" answer starts from it,
  not from memory, chat or an old report. Anything found, deferred or finished updates it in the same
  commit, in every session. A status in it is checked against the code or the live site before it is stated.
- **Backend** runs locally with uvicorn against the Azure database. Never use Docker for code changes.
  Azure Postgres is IP-allowlisted and usually unreachable from a dev machine, so verification here relies
  on the SQLite-backed suites below; verify live behaviour through the deployed API.
- **Checks**, from `backend/` with `.venv\Scripts\python.exe -m tests.<name>`:
  `verify_decision_rights`, `verify_tenant_scope`, `verify_orders`, `verify_funding`,
  `verify_model_instruments`, `verify_capacity`, `verify_schedules`, `verify_proposals`, `verify_price_freshness`, `verify_reconciliation`, `verify_reconciliation_agent`, `verify_wash_sale_guard`, `verify_tasks`, `verify_reports`, `verify_messages`, `verify_protection`, `verify_protection_agent`, `verify_supervision`, `verify_risk_profile`, `verify_client_reviews`, `verify_ips`, `verify_direct_orders`, `verify_exits`, `verify_shelf`, `verify_equity_comp`, `verify_financial_plan`, `verify_client_file`, `verify_cash_movement`, `verify_trades`, `verify_ips_limits`, `verify_agent_decisions`, `verify_aml_reviews`, `verify_onboarding_states`, `verify_aml_risk`, `verify_consents`, `verify_document_matrix`, `verify_transfer_files`, `verify_transaction_monitoring`, `verify_money_in`, `verify_account_features`, `verify_onboarding_scoreboard`, `verify_repapering`, `verify_advisers`, `verify_stalled_onboarding`, `verify_demo_cards`, `verify_rulebook`, `verify_start_onboarding`, `verify_overpromise`, `verify_admin_controls`, `verify_admin_tools`, `verify_client_search`, `verify_confirm_cards`, `verify_balance_sheet`, `verify_markets`, `verify_india_tax`, `verify_licences`, `verify_india_demo`, `verify_book_screen`, `verify_studio_views`, `verify_client_canvas`, `verify_goal_likelihood`, `verify_firm_dates`, `verify_book_scan_route`, `verify_fees`, `verify_wash_sale`, `verify_ledger`, `verify_pipeline_funnel`, `verify_approval_tasks`, `verify_skill_reruns`, `verify_lapsed_confirmations`, `verify_platform_secrets`, `verify_introductions`, `verify_meeting_briefs`, `verify_foundation_contract`, `verify_foundation_dynamics`, `verify_persona`, `verify_network_map`, `verify_held_away`, `verify_simulations`, `verify_decision_memory`, `verify_ops_skills`, `verify_foundation_mcp`, `verify_sim_wealth_platform`, `verify_rmd_roth`, `verify_planning_bugs`, `verify_model_inventory`, `verify_planning_inputs`, `verify_estate_care`, `verify_outside_agents`, `verify_product_distribution`, `verify_agent_subjects`, `verify_assumption_set`, `verify_funded_ratio`, `verify_plan_scenarios`, `verify_goal_tiers`, `verify_advice_file`, `verify_plan_record`, `verify_plan_summary`, `verify_tax_returns`, `verify_social_security`, `verify_roth_window`, `verify_program_selection`, `verify_india_construction_fixes`, `verify_scheme_facts`, `verify_price_history`, `verify_gain_budget`, `verify_cma_build_up`, `verify_asset_mix`, `verify_construction_scoreboard`, `verify_ips_construction`, `verify_scheme_screen`, `verify_model_governance`, `verify_household_policy`, `verify_transition`, `verify_research_file`, `verify_scheme_rebalance`, `verify_after_tax_view`, `verify_program_costs`, `verify_frictions`, `verify_india_construction_case`, `verify_new_money`, `verify_anchor_map`, `verify_stp`, `verify_values_overlay`, `verify_manager_diligence`, `verify_model_campaign`, `verify_tracking`, `verify_india_planning_fixes`, `verify_healthcare`, `verify_giving`, `verify_discovery_notes`, `verify_plan_triggers`, `verify_employer_benefits`, `verify_return_need`, `verify_guardrails`, `verify_one_off_spend`, `verify_survivor`, `verify_after_tax`, `verify_teams`, `verify_succession`, `verify_adviser_capacity`, `verify_life_signals`, `verify_private_markets`, `verify_cost_cap_month`, `verify_client_basis`, `verify_family_office`, `verify_agent_value`, `verify_india_nri`, `verify_india_pms`, `verify_india_aa`, `verify_india_complaints`, `verify_india_family`, `verify_india_governance`, `verify_india_tax_full`, `verify_india_kyc`, `verify_india_polish`, `verify_india_l100a`, `verify_india_batch_b`, `verify_india_batch_a`, `verify_india_batch_c`, `verify_india_rem_e`, `verify_india_live_proof`, `verify_india_rem_d`, `verify_india_terms`, `verify_india_money`, `verify_india_goals`, `verify_india_protection`, `verify_corporate_actions`, `verify_order_records`, `verify_nav_day`, `verify_sip_failures`, `verify_txn_register`, `verify_market_holidays`, `verify_holder_actions`, `verify_statement_files`, `verify_recon_queue`, `verify_error_register`, `verify_incidents`, `verify_consent_requests`, `verify_campaign_report`, `verify_operations_scoreboard`, `verify_operations_story`, `verify_client_gate`, `verify_fee_gates`, `verify_report_basis`, `verify_like_for_like`, `verify_analytics_on_file`, `verify_performance_holes`, `verify_invoice_gst`, `verify_fee_review`, `verify_net_returns`, `verify_quarterly_pack`, `verify_quarter_close`, `verify_report_release`, `verify_returns`, `verify_fee_terms`, `verify_pms_quarter`, `verify_india_reporting`, `verify_wrapper_comparison`, `verify_product_tiers`, `verify_product_approval`, `verify_sif_terms`, `verify_insurance_facts`, `verify_unbundling`, `verify_small_savings_checks`, `verify_bond_reit_facts`, `verify_etf_reading`, `verify_ter_slab`, `verify_debt_facts`, `verify_pms_tax_drag`, `verify_loan_against_securities`, `verify_international_routes`, `verify_gold_disclosure`, `verify_shelf_scoreboard`, `verify_product_file`, `verify_india_products_seed`, `verify_complaint_depth`, `verify_compliance_program`, `verify_profile_refresh`, `verify_audit_findings`, `verify_regulatory_changes`, `verify_capacity_register`, `verify_advice_citations`, `verify_associations`, `verify_ad_library`, `verify_pmla_supervision`, `verify_segregation_control`, `verify_surveillance_cases`, `verify_communications`, `verify_audit_binder`, `verify_conduct_scenarios`, `verify_compliance_scoreboard`, `verify_distributor_numbers`, `verify_india_compliance_seed`, `verify_advice_proof`, `verify_ledger_seal`, `verify_model_masking`, `verify_no_hard_deletes`, `verify_model_calls`, `verify_ai_register`, `verify_ai_evaluation`, `verify_ai_change_control`, `verify_access_log`, `verify_data_protection`, `verify_data_requests`, `verify_data_export`, `verify_client_privacy`, `verify_model_prices`, `verify_model_prices_list`, `verify_ai_eval_run`, `verify_cut_off`, `verify_admin_policies`, `verify_tool_booleans`, `verify_nz_rules`, `verify_nz_tax`, `verify_nz_onboarding`, `verify_nz_demo_firm`, `verify_nz_currency`, `verify_nz_licences`, `verify_nz_dims_gate`, `verify_nz_investment_authority`, `verify_nz_limit_monitor`, `verify_nz_adviser_register`, `verify_nz_us_defaults`, `verify_cap_unpriced`, `verify_platform_model_key`, `verify_nz_custodian`, `verify_nz_demo_depth`, `verify_nz_complaints`, `verify_nz_calendar`, `verify_nz_incidents`, `verify_nz_privacy`. The whole set runs on GitHub in about five
  minutes on a push to an `integrate/**` or `ci/**` branch (`.github/workflows/tests.yml`, `scripts/ci_suites.py`), never on main. From the repo root:
  `node e2e/check-testids.mjs`.
- **Seed changes need a backfill.** `seed/run.py` skips a firm that already exists, so changing what it
  writes does nothing to a deployed database. Ship a `seed/<name>_backfill.py` alongside, and say so.
- **`create_all` adds tables, never columns.** A new column on an existing table needs an explicit
  `ALTER TABLE ... ADD COLUMN IF NOT EXISTS` in `app/db_bootstrap.py`.
- **Agent context** is `ctx.session` and `ctx.firm` — there is no `ctx.db` or `ctx.firm_id`. A wrong
  attribute raises only when the agent runs, and scheduled runs log the failure and move on.
- **Frontend typecheck** is clean (the two admin data-quality errors went with B-96). Add none.
- **Two dev servers on one checkout** overwrite each other's `.next` and start answering 404. Give each its own
  `NEXT_DIST_DIR` (for example `.next-3011`) in `.claude/launch.json`; builds and deploys still use `.next`.

## Azure deployment

`az` is installed and signed in on the user's laptop, so on their go-ahead the deploy can be run from here. Deploy
a clean copy (`git worktree add --detach <dir> origin/main`), never the working checkout, because `az acr build`
uploads the folder it runs in. Windows `az.cmd` starts Python isolated and crashes printing the build log
(`charmap`), so put first on PATH a wrapper `az` that runs `"<CLI2>/python.exe" -X utf8 -Bm azure.cli "$@"`. A
command inside a container runs as `az containerapp exec ... --command "python -m seed.<name>" < /dev/null`.

Commands handed to the user are for a **brand-new** Cloud Shell, every time, starting with the subscription:

```bash
az account set --subscription b017b8b9-0911-43e7-96e9-4e38dd4c06f7
az account show --output table
[ -d ~/aurea ] || git clone https://github.com/swarupd227/Aurea.git ~/aurea
cd ~/aurea && git pull && bash scripts/deploy.sh
```

`scripts/deploy.sh backend` deploys backend and worker (they share an image); `frontend` deploys the
frontend; no argument deploys both. Commands run inside a container start from
`az containerapp exec --name aurea-backend --resource-group aurea-rg --command "/bin/bash"`.

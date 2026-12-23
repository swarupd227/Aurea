import { StatTile } from "@/components/ui";
import { money } from "@/lib/format";
import { ViewLink } from "./ViewNav";

/** `/api/advisers/my-day` and the `read_my_day` tool (backend `aurea_core/advisers.day`). */
export interface MyDay {
  scope: "yours" | "firm";
  currency: string;
  households: number;
  unassigned: number;
  waiting: { count: number; oldest_days: number | null; items: { id: string; title: string; agent_key: string }[] };
  due: {
    count: number; overdue: number; reviews: number; tasks: number; items: { kind: string; what: string; on: string; overdue: boolean }[];
    unrecorded_meetings?: number; no_review_on_record?: number;
  };
  money: { count: number; payments: number; deposits_held: number; value: number; items: { kind: string; what: string; amount: number }[] };
  meetings: { count: number; briefed: number; items: { id: string; title: string; household: string | null; on: string; briefed: boolean }[] };
  /** Households served on a team (B-586): listed beside the book, counted in none of the figures. */
  team?: { count: number; items: { household_id: string; household: string; role: string; specialty: string | null }[] };
  /** Facts on file that may be a life event (B-589): listed, counted in none of the figures. */
  life_signals?: { count: number; items: { key: string; household_id: string; household: string; label: string; on: string }[] };
}

const plural = (n: number, one: string) => `${n} ${one}${n === 1 ? "" : "s"}`;

/** Which households the four figures cover. */
export function scopeLabel(d: MyDay): string {
  if (d.scope === "firm") return `Whole firm · ${plural(d.households, "household")}`;
  if (!d.households) return `No clients assigned to you · ${d.unassigned} unassigned at the firm`;
  return `Your ${plural(d.households, "household")}`;
}

/** The four figures at the top of the cockpit. Each is a count from what is on file; nothing is estimated. */
export function MyDayTiles({ day }: { day: MyDay | null | undefined }) {
  const d = day;
  return (
    <div className="grid grid-cols-2 gap-3 cq-md:grid-cols-4" data-testid="my-day-tiles">
      <StatTile label="Waiting on you" value={d ? d.waiting.count : "—"} accent={d?.waiting.count ? "warn" : undefined}
        hint={d?.waiting.oldest_days != null ? `oldest ${d.waiting.oldest_days}d` : undefined} />
      <StatTile label="Due this week" value={d ? d.due.count : "—"} accent={d?.due.overdue ? "crit" : d?.due.count ? "warn" : undefined}
        hint={d ? [
          `${d.due.overdue} overdue · ${plural(d.due.reviews, "review")} · ${plural(d.due.tasks, "task")}`,
          d.due.unrecorded_meetings ? `${plural(d.due.unrecorded_meetings, "meeting")} held, not recorded` : null,
          d.due.no_review_on_record ? `${d.due.no_review_on_record} with no review on record` : null,
        ].filter(Boolean).join(" · ") : undefined} />
      <StatTile label="Money waiting" value={d ? d.money.count : "—"} accent={d?.money.count ? "info" : undefined}
        hint={d ? (d.money.count ? `${money(d.money.value, d.currency)} · ${plural(d.money.payments, "payment")} · ${d.money.deposits_held} held`
          : "no payment asked for, no deposit on hold") : undefined} />
      <StatTile label="Meetings this week" value={d ? d.meetings.count : "—"}
        accent={d && d.meetings.count > d.meetings.briefed ? "warn" : undefined}
        hint={d && d.meetings.count ? `${d.meetings.briefed} of ${d.meetings.count} briefed` : undefined} />
      {d?.team?.count ? (
        <div className="col-span-full flex flex-wrap items-center gap-1.5" data-testid="my-day-team">
          <span className="chip tabular-nums text-ink-muted">On a team · {d.team.count}</span>
          {d.team.items.map((t) => (
            <ViewLink key={`${t.household_id}:${t.role}:${t.specialty ?? ""}`} href={`/studio/clients/${t.household_id}`}
              className="chip text-ink hover:bg-border-soft">
              {t.household} · {t.specialty ? `${t.specialty} ` : ""}{t.role.replace(/_/g, " ")}
            </ViewLink>
          ))}
          {d.team.count > d.team.items.length && <span className="chip text-ink-muted">+{d.team.count - d.team.items.length} more</span>}
        </div>
      ) : null}
      {d?.life_signals?.count ? (
        <div className="col-span-full flex flex-wrap items-center gap-1.5" data-testid="my-day-life-signals">
          <span className="chip tabular-nums text-ink-muted">May be a life event · {d.life_signals.count}</span>
          {d.life_signals.items.map((s) => (
            <ViewLink key={s.key} href={`/studio/clients/${s.household_id}`} className="chip text-ink hover:bg-border-soft">
              {s.household} · {s.label.toLowerCase()}
            </ViewLink>
          ))}
          {d.life_signals.count > d.life_signals.items.length && <span className="chip text-ink-muted">+{d.life_signals.count - d.life_signals.items.length} more</span>}
        </div>
      ) : null}
    </div>
  );
}

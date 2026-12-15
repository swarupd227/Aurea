/** A household's advice team (aurea_core/teams.py, B-586): the lead adviser on record and each colleague recorded on the
 * team with a role and a date, and who has left it. Tables and chips; the reasons are what a person recorded. */

const roleLabel = (r: string | null | undefined, specialty?: string | null) =>
  `${specialty ? `${specialty} ` : ""}${(r ?? "").replace(/_/g, " ")}`;

export function TeamCard({ result }: { result: any }) {
  const members: any[] = result.members ?? [];
  const ended: any[] = result.ended ?? [];
  return (
    <div className="overflow-hidden rounded-lg border border-border bg-surface" data-testid="team-card">
      <div className="flex flex-wrap items-center gap-2 border-b border-border-soft px-3 py-2">
        <div className="text-sm font-medium text-ink">Team · {result.household}</div>
        {result.lead
          ? <span className="chip">Lead {result.lead.name}</span>
          : <span className="chip text-warn">no adviser on record</span>}
        <span className="chip tabular-nums text-ink-muted">{members.length} on the team</span>
      </div>
      {members.length > 0 ? (
        <div className="overflow-x-auto">
          <table className="w-full text-sm" data-testid="team-members">
            <thead>
              <tr className="text-left text-xs text-ink-muted">
                <th className="px-3 py-1.5 font-normal">Colleague</th>
                <th className="px-3 py-1.5 font-normal">Role</th>
                <th className="px-3 py-1.5 font-normal">Since</th>
                <th className="px-3 py-1.5 font-normal">Reason</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-border-soft">
              {members.map((m) => (
                <tr key={m.id}>
                  <td className="px-3 py-1.5 text-ink">
                    {m.name}{!m.active_user && <span className="chip ml-2 text-warn">inactive user</span>}
                  </td>
                  <td className="px-3 py-1.5 text-ink">{roleLabel(m.role, m.specialty)}</td>
                  <td className="whitespace-nowrap px-3 py-1.5 font-mono text-xs tabular-nums text-ink-soft">{m.since}</td>
                  <td className="px-3 py-1.5 text-xs text-ink-muted">{m.reason}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <div className="px-3 py-2"><span className="chip text-ink-muted">no team recorded beyond the lead</span></div>
      )}
      {ended.length > 0 && (
        <div className="flex flex-wrap gap-1 border-t border-border-soft px-3 py-2" data-testid="team-ended">
          {ended.map((m) => (
            <span key={m.id} className="chip text-ink-muted">{m.name} · {roleLabel(m.role, m.specialty)} · to {m.ended_on}</span>
          ))}
        </div>
      )}
    </div>
  );
}

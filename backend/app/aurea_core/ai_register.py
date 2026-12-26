"""The AI register, read from the code's own catalogue (B-606, L200-8 section 8).

The inventory used to be filled by a seed and could drift from the product: two agents were missing from it. Here every
row comes from the code that runs: the agent registry, the conversation's two prompts and its tool catalogue, the skills
runtime, the persona reader, the administrator's connection test, the local embedding model, the planning engines and the
MCP endpoint. What a firm records about a use (its risk tier, a named owner, a review) is laid beside the row it belongs
to; a use with nothing recorded says so and is never given a tier.

It is read-only and certifies nothing. Whether a use calls a model is read from its module's source and from the calls on
record (llm/usage.py), and it says which. A use's instructions are fingerprinted from the prompt template where the code
has one. An agent's are read out of its module (B-627, `instructions`): what it passes its model calls as `system` and
`prompt`, the assignments and helpers in the same module those are built from, and the shared firm voice. An edit to the
module that touches none of them is not a change to its instructions. Where nothing can be read out, the whole module
is fingerprinted, and the basis says which (aurea_core/ai_changes.py).
"""
from __future__ import annotations

import ast
import importlib
import re
import uuid
from dataclasses import dataclass
from datetime import timedelta, timezone
from functools import lru_cache
from pathlib import Path

from sqlalchemy import case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.llm.base import CUT_OFF_REASONS, is_cut_off
from app.core import decision_rights
from app.core.db import utcnow
from app.llm import fingerprint
from app.models.ai_governance import RISK_TIERS, AIUseCase, EntitlementViolation

# A page route refused for a role, or a household of another firm asked for, is the access log's (B-604), not an AI use's.
ACCESS_KINDS = ("route_forbidden", "firm_scope_refused")
from app.models.enums import UserRole
from app.models.governance import Recommendation
from app.models.identity import AuditEvent, User
from app.models.telemetry import LlmUsage
from app.models.tenant import Firm

MODEL_TASKS = ("advice", "narrative", "classify")
WINDOW_DAYS = 90
EVALUATION = "evaluation"      # llm/usage.EVALUATION, which this module must not import at load
KINDS = {"conversation": "Conversation", "agent": "Agent", "skill": "Skill", "persona": "Persona", "admin_test": "Connection test",
         "embedding": "Local embedding", "engine": "Planning engine", "outside": "Outside agents"}
CERTIFIES = ("A register of where AI is used, read from the code and from what people recorded. It certifies nothing: it "
             "does not say a use is safe, evaluated enough or compliant.")
NOT_COVERED = (
    "Whether an agent calls a model is read from its own module's source and from the calls on record; a call made only "
    "through another module is seen once it has happened.",
    "An agent's instructions are read out of its module: the system and prompt its model calls are given and what, in "
    "the same module, they are built from. Wording built in another module is not seen, and where nothing can be read "
    "out the whole module is fingerprinted and says so.",
    "Speech typed by the browser's dictation and an outside agent's own model are not Astra's calls and are not on record.",
    "Calls made before the record began carry no fingerprint, and those before latency was recorded carry no time.",
    "A bar is what a person stated; the window and the two floors under a measured figure are the firm's where compliance "
    "set them, else the product's own, and say which.",
    "A cost is worked out at the provider's list price on the day it was read. A model with no price there has no cost.",
    "A risk tier the seed wrote is nobody's decision: it is shown as seeded and holds nothing until compliance confirms it.",
)
_CALLS = re.compile(r"\b(?:narrate|written|_generate|usage_mod\.generate|llm_usage\.generate)\(")
_TASK = re.compile(r"""task\s*=\s*["'](\w+)["']""")


class RegisterError(Exception):
    """A change to what is recorded about a use that cannot be made, in words a person can act on."""


@dataclass(frozen=True)
class Use:
    key: str
    kind: str
    name: str
    module: str | None
    calls_model: bool                 # read from the source; the register adds what the record shows
    tasks: tuple[str, ...]            # the routing tasks its calls name
    prompt_fp: str | None             # its instructions, fingerprinted
    prompt_basis: str | None          # "template" | "instructions in the module" | "module source"
    tools_fp: str | None              # the tool catalogue offered with it, fingerprinted
    tools: int = 0
    category: str = "agent"           # the inventory category a firm's row for it carries
    # The whole module's fingerprint, where `prompt_fp` is of the instructions read out of it. Before B-627 it was the
    # instructions' fingerprint, so a log entry or an evaluation that holds it is of this same code (ai_changes.rebase).
    module_fp: str | None = None


def _source(module_name: str) -> tuple[str | None, str]:
    """A module's path under the backend and its source, read from the file that runs."""
    try:
        module = importlib.import_module(module_name)
        path = Path(module.__file__)
        text = path.read_text(encoding="utf-8")
    except Exception:
        return None, ""
    parts = path.parts
    shown = "/".join(parts[parts.index("app"):]) if "app" in parts else path.name
    return shown, text


_MODEL_CALLS = {"narrate", "written", "_generate", "generate"}      # the names a module calls a model through
_WORDS = ("system", "prompt")                                       # what it gives the model as its instructions
INSTRUCTIONS, MODULE = "instructions in the module", "module source"


def _piece(text: str, node: ast.AST) -> str | None:
    """A node's source as written, with its spacing flattened: re-indenting or re-wrapping it is not a change."""
    segment = ast.get_source_segment(text, node)
    return " ".join(segment.split()) if segment else None


def instructions(text: str) -> str | None:
    """An agent's instructions, read out of its module's source: for each model call, what it passes as `system` and
    `prompt`, then whatever in the same module those are built from (an assignment to a name they use, a function or
    method they call), followed three steps out. The shared firm voice counts where it is used. None where the module
    has no such call or cannot be parsed: the caller then fingerprints the whole module and says so."""
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return None
    functions: dict[str, ast.AST] = {}
    assigned: dict[str, list[ast.AST]] = {}
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            functions.setdefault(node.name, node)
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    assigned.setdefault(target.id, []).append(node)
        elif isinstance(node, (ast.AugAssign, ast.AnnAssign)) and isinstance(node.target, ast.Name):
            assigned.setdefault(node.target.id, []).append(node)

    def called(node: ast.Call) -> str | None:
        f = node.func
        return f.id if isinstance(f, ast.Name) else f.attr if isinstance(f, ast.Attribute) else None

    start: list[ast.AST] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and called(node) in _MODEL_CALLS:
            given = [k.value for k in node.keywords if k.arg in _WORDS]
            # Words handed over by position (after the context) are instructions too.
            given += [a for a in node.args[1:] if not isinstance(a, ast.Constant) or isinstance(a.value, str)]
            start += given
    if not start:
        return None
    pieces: set[str] = set()
    seen: set[int] = set()
    frontier = start
    for _ in range(4):
        following: list[ast.AST] = []
        for node in frontier:
            if id(node) in seen:
                continue
            seen.add(id(node))
            piece = _piece(text, node)
            if piece:
                pieces.add(piece)
            for inner in ast.walk(node):
                if isinstance(inner, ast.Name):
                    following += assigned.get(inner.id, [])
                    if inner.id == "firm_voice":
                        pieces.add(_firm_voice())
                elif isinstance(inner, ast.Call) and called(inner) in functions and called(inner) not in _MODEL_CALLS:
                    following.append(functions[called(inner)])
        frontier = following
    return "\n".join(sorted(pieces))


@lru_cache(maxsize=1)
def _firm_voice() -> str:
    """The voice every agent's instructions open with (agents/_common.firm_voice), as written."""
    _module, text = _source("app.agents._common")
    try:
        node = next(n for n in ast.walk(ast.parse(text)) if isinstance(n, ast.FunctionDef) and n.name == "firm_voice")
    except (SyntaxError, StopIteration):
        return "firm_voice"
    return _piece(text, node) or "firm_voice"


def _instructions_fp(text: str) -> tuple[str | None, str | None, str | None]:
    """(fingerprint, basis, the whole module's fingerprint) for a module that calls a model."""
    if not text:
        return None, None, None
    whole = fingerprint.of(text)
    read = instructions(text)
    return (fingerprint.of(read), INSTRUCTIONS, whole) if read else (whole, MODULE, None)


def _tasks(text: str) -> tuple[str, ...]:
    """The routing tasks a module's calls name. A caller's own label for its work is routed as advice (llm/service.route_of)."""
    from app.llm.service import route_of

    routed = {route_of(t) for t in _TASK.findall(text)}
    return tuple(t for t in MODEL_TASKS if t in routed) or MODEL_TASKS      # none written as a literal: it may be any of them


@lru_cache(maxsize=1)
def catalogue() -> tuple[Use, ...]:
    """Every AI use in the code that is running. Built once a process: the code does not change under it."""
    from app.agents.catalogue import CATALOGUE
    from app.atlas.registry import all_agents
    from app.aurea_core.ai_governance import PLANNING_MODELS
    from app.core.tools import TOOLS, anthropic_tool_schema
    from app.llm import gateway
    from app.llm import usage as llm_usage
    from app.skills import runtime as skills

    staff = [anthropic_tool_schema(t) for t in TOOLS.values() if t.roles_required - {UserRole.CLIENT}]
    client = [anthropic_tool_schema(t) for t in TOOLS.values() if UserRole.CLIENT in t.roles_required]
    outside = [t for t in staff if t["name"] != "open_view"]
    uses = [
        Use(llm_usage.CONVERSATION, "conversation", "Conversation with staff", "app/llm/gateway.py", True, (gateway.CONVERSATION_TASK,),
            fingerprint.of(gateway.SYSTEM_PROMPT_TEMPLATE), "template", fingerprint.tools(staff), len(staff), "call_point"),
        Use(llm_usage.CLIENT_CONVERSATION, "conversation", "Conversation with a client", "app/llm/gateway.py", True,
            (gateway.CONVERSATION_TASK,), fingerprint.of(gateway.CLIENT_PROMPT_TEMPLATE), "template", fingerprint.tools(client),
            len(client), "call_point"),
    ]
    for key, agent in sorted(all_agents().items(), key=lambda kv: str(kv[0])):
        module, text = _source(type(agent).__module__)
        calls = bool(_CALLS.search(text))
        name = (CATALOGUE.get(key) or {}).get("name") or getattr(agent, "name", None) or str(key)
        fp, basis, whole = _instructions_fp(text) if calls else (None, None, None)
        uses.append(Use(str(key), "agent", name, module, calls, _tasks(text) if calls else (), fp, basis, None, module_fp=whole))
    module, text = _source("app.aurea_core.persona")
    persona_fp, persona_basis, persona_whole = _instructions_fp(text)
    from app.api.admin import LLM_TEST_SYSTEM
    uses += [
        Use(skills.SKILL_AGENT_KEY, "skill", "Adviser skills", "app/skills/runtime.py", True, ("advice",),
            fingerprint.of(skills._SYSTEM), "template", None),
        Use("persona", "persona", "Persona talking points", module, True, ("classify",), persona_fp, persona_basis, None,
            category="call_point", module_fp=persona_whole),
        Use("llm_test", "admin_test", "Administrator's connection test", "app/api/admin.py", True, ("classify",),
            fingerprint.of(LLM_TEST_SYSTEM), "template", None, category="call_point"),
        Use("research_embeddings", "embedding", "Research retrieval (local embedding model)", "app/llm/embeddings.py", False, (),
            None, None, None, category="call_point"),
        Use("outside_agents", "outside", "Outside agents through MCP", "app/aurea_core/outside_agents.py", False, (), None, None,
            fingerprint.tools(outside), len(outside), "call_point"),
    ]
    for key, (name, module, _method) in PLANNING_MODELS.items():
        uses.append(Use(key, "engine", name, f"app/{module}", False, (), None, None, None, category="model"))
    return tuple(uses)


def use_named(key: str | None) -> Use | None:
    wanted = (key or "").strip().lower().replace(" ", "_")
    by_key = {u.key: u for u in catalogue()}
    if wanted in by_key:
        return by_key[wanted]
    named = [u for u in catalogue() if u.name.lower() == (key or "").strip().lower()]
    return named[0] if len(named) == 1 else None


def models_for(firm: Firm, use: Use) -> dict[str, str]:
    """The model each of the use's tasks is routed to for this firm, now."""
    from app.llm.service import llm_service

    return {task: llm_service.model_for(task, firm.model_config_json or {}) for task in use.tasks}


def _aware(dt):
    return dt if dt is None or dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


async def recorded(session: AsyncSession, firm_id: uuid.UUID) -> dict[str, AIUseCase]:
    """What the firm has recorded about each use, by key. An active row stands over a retired one."""
    rows = (await session.execute(select(AIUseCase).where(AIUseCase.firm_id == firm_id)
                                  .order_by(AIUseCase.created_at))).scalars().all()
    out: dict[str, AIUseCase] = {}
    for row in rows:
        if row.use_case_key not in out or row.status == "active":
            out[row.use_case_key] = row
    return out


def tier_of(row: AIUseCase | None) -> str | None:
    """The tier a firm recorded for a use, or None: a use with no active row has no tier, and is never given one."""
    return row.risk_tier if row is not None and row.status == "active" and row.risk_tier in RISK_TIERS else None


SEEDED, PERSON = "seeded", "person"


def tier_seeded(row: AIUseCase | None) -> bool:
    """The tier is the seed's: nobody at the firm decided it (B-626)."""
    return tier_of(row) is not None and row.tier_basis == SEEDED


def holds(row: AIUseCase | None) -> bool:
    """Whether the use's tier holds a model change or an acceptance until an evaluation passes. A seeded tier holds
    nothing: a control nobody decided is not one. It holds once compliance confirms it or sets another, with a reason."""
    return tier_of(row) in decision_rights.AI_TIERS_HELD and not tier_seeded(row)


async def _call_figures(session: AsyncSession, firm_id: uuid.UUID) -> tuple[dict[str, dict], dict]:
    since = utcnow() - timedelta(days=WINDOW_DAYS)
    rows = (await session.execute(
        select(LlmUsage.agent, func.count(), func.max(LlmUsage.created_at),
               func.sum(case((LlmUsage.is_fallback.is_(True), 1), else_=0)),
               func.count(LlmUsage.prompt_fp), func.count(LlmUsage.request_fp),
               func.sum(case((LlmUsage.stop_reason.in_(sorted(CUT_OFF_REASONS)), 1), else_=0)),
               func.sum(case((LlmUsage.surface == EVALUATION, 1), else_=0)))
        .where(LlmUsage.firm_id == firm_id, LlmUsage.created_at >= since).group_by(LlmUsage.agent))).all()
    by_use = {agent: {"calls": n, "last_call_at": last.isoformat() if last else None, "fallback_calls": int(fb or 0),
                      "with_fingerprint": fp, "sent": sent,
                      # Answers that ran into the length limit (B-625), and calls made to run an evaluation case (B-631).
                      "cut_off_calls": int(cut or 0), "evaluation_calls": int(ev or 0)}
              for agent, n, last, fb, fp, sent, cut, ev in rows}
    ever = set((await session.execute(select(LlmUsage.agent).where(LlmUsage.firm_id == firm_id).distinct())).scalars().all())
    total = sum(v["calls"] for v in by_use.values())
    stamped = sum(v["with_fingerprint"] for v in by_use.values())
    props = (await session.execute(
        select(func.count(), func.count(Recommendation.model_stamp))
        .where(Recommendation.firm_id == firm_id, Recommendation.created_at >= since))).one()
    return by_use, {"ever": ever, "calls": total, "calls_with_fingerprint": stamped, "proposals": props[0], "proposals_stamped": props[1]}


def _share(part: int, whole: int) -> float | None:
    """A share of a whole, or None with nothing to divide by: an empty denominator is not assessed, never 0 or 100%."""
    return round(part / whole, 4) if whole else None


async def register(session: AsyncSession, firm: Firm, *, use: str | None = None) -> dict:
    """The register: every use in the catalogue with what the firm recorded beside it, and the four measures. With
    `use`, that use's own evaluations, changes and recent calls as well. Reading writes nothing."""
    from app.aurea_core import ai_bar, ai_changes, ai_eval_run, ai_evaluation, firm_time
    from app.llm import prices

    cat = catalogue()
    rows = await recorded(session, firm.id)
    people = {u.id: u for u in (await session.execute(select(User).where(User.firm_id == firm.id))).scalars().all()}
    by_use, totals = await _call_figures(session, firm.id)
    evaluations = await ai_evaluation.standing_all(session, firm)
    awaiting = await ai_changes.awaiting(session, firm)
    bars = await ai_bar.readings(session, firm, evaluations)
    awaiting_by_use: dict[str, list[dict]] = {}
    for a in awaiting:
        awaiting_by_use.setdefault(a["use_key"], []).append(a)
    now, uses = utcnow(), []
    for u in cat:
        row = rows.get(u.key)
        tier = tier_of(row)
        person = people.get(row.owner_user_id) if row is not None and row.owner_user_id else None
        seen = u.key in totals["ever"]
        calls_model = u.calls_model or seen
        anchor = (_aware(row.last_reviewed_at) or _aware(row.created_at)) if row is not None else None
        due = anchor + timedelta(days=row.review_cadence_days) if anchor else None
        ev = evaluations.get(u.key) if calls_model else None
        uses.append({
            "key": u.key, "kind": u.kind, "kind_label": KINDS[u.kind], "name": u.name, "module": u.module,
            "calls_model": calls_model,
            "calls_model_basis": ("source" if u.calls_model else "seen on record" if seen else None),
            "models": models_for(firm, u) if calls_model else {},
            "prompt_fp": u.prompt_fp, "prompt_basis": u.prompt_basis, "tools_fp": u.tools_fp, "tools": u.tools,
            "risk_tier": tier, "tier_basis": (row.tier_basis if tier else None), "tier_seeded": tier_seeded(row),
            "on_inventory": row is not None and row.status == "active",
            "owner": person.full_name if person else None, "owner_title": row.owner if row is not None else None,
            "last_reviewed_on": firm_time.today(firm, row.last_reviewed_at).isoformat() if row is not None and row.last_reviewed_at else None,
            "review_due_on": firm_time.today(firm, due).isoformat() if due else None,
            "review_overdue": bool(due and now > due),
            "evaluation": ev, "held": bool(holds(row) and calls_model),
            # A high tier the seed wrote: it would hold a change, and does not until compliance confirms it.
            "would_hold_if_confirmed": bool(tier in decision_rights.AI_TIERS_HELD and tier_seeded(row) and calls_model),
            # What a person said is good enough, what was measured, and the one against the other (aurea_core/ai_bar.py).
            **(bars[u.key] if calls_model else {"bar": None, "measured": None, "against_bar": None}),
            "awaiting_acceptance": [a["kind"] for a in awaiting_by_use.get(u.key, [])],
            **{k: v for k, v in (by_use.get(u.key) or {"calls": 0, "last_call_at": None, "fallback_calls": 0,
                                                       "cut_off_calls": 0, "evaluation_calls": 0}).items()
               if k in ("calls", "last_call_at", "fallback_calls", "cut_off_calls", "evaluation_calls")},
        })

    in_code = {u.key for u in cat}
    from app.core.tools import TOOLS
    tool_rows = {k for k, r in rows.items() if r.category == "tool" and r.status == "active"}
    listed = [u for u in uses if u["on_inventory"]]
    not_in_code = sorted(k for k, r in rows.items() if r.status == "active" and r.category != "tool" and k not in in_code)
    model_uses = [u for u in uses if u["calls_model"]]
    evaluated = [u for u in model_uses if u["evaluation"] and u["evaluation"]["state"] in ("pass", "fail")]
    passed = [u for u in evaluated if u["evaluation"]["state"] == "pass"]
    held = [u for u in model_uses if u["held"]]
    violations = (await session.execute(
        select(EntitlementViolation.violation_type, func.count()).where(
            EntitlementViolation.firm_id == firm.id, EntitlementViolation.violation_type.notin_(ACCESS_KINDS))
        .group_by(EntitlementViolation.violation_type))).all()
    recent = (await session.execute(
        select(func.count()).select_from(EntitlementViolation).where(
            EntitlementViolation.firm_id == firm.id, EntitlementViolation.violation_type.notin_(ACCESS_KINDS),
            EntitlementViolation.occurred_at >= now - timedelta(days=WINDOW_DAYS)))).scalar_one()
    out = {
        "as_of": firm_time.today(firm).isoformat(), "window_days": WINDOW_DAYS,
        "measures": {
            "inventory_currency": {
                "uses_in_code": len(uses), "uses_on_inventory": len(listed), "share": _share(len(listed), len(uses)),
                "uses_missing": [u["key"] for u in uses if not u["on_inventory"]],
                "with_named_owner": sum(1 for u in listed if u["owner"]), "with_tier": sum(1 for u in uses if u["risk_tier"]),
                "seeded_tiers": sum(1 for u in uses if u["tier_seeded"]),
                "seeded_high_tiers": sum(1 for u in uses if u["would_hold_if_confirmed"]),
                "review_overdue": sum(1 for u in listed if u["review_overdue"]),
                "on_inventory_not_in_code": not_in_code,
                "tools_in_code": len(TOOLS), "tools_on_inventory": len(tool_rows & set(TOOLS)),
                "tools_missing": len(set(TOOLS) - tool_rows), "tools_not_in_code": len(tool_rows - set(TOOLS)),
            },
            "evaluation": {
                "uses_calling_a_model": len(model_uses), "evaluated": len(evaluated), "passed": len(passed),
                "pass_rate": _share(len(passed), len(evaluated)),      # of those evaluated on what runs now; none means not assessed
                "not_evaluated": len(model_uses) - len(evaluated),
                "held_uses": len(held), "held_without_a_pass": sum(1 for u in held if not (u["evaluation"] and u["evaluation"]["state"] == "pass")),
            },
            "violations": {"total": sum(n for _, n in violations), "in_window": recent, "by_type": {t: n for t, n in violations}},
            # A use with no bar is not assessed against one, and is counted as that, never as meeting it.
            "bars": {"uses_calling_a_model": len(model_uses), "stated": sum(1 for u in model_uses if u["bar"]),
                     **{state: sum(1 for u in model_uses if u["bar"] and u["against_bar"]["state"] == state)
                        for state in ("met", "not_met", "not_assessed")},
                     # The window and floors every bar is measured on, and whose each is: the firm's or the product's default.
                     **{k: v for k, v in ai_bar.floors(firm).items() if k != "basis"}, "figures_basis": ai_bar.floors(firm)["basis"]},
            # Answers that ran into the length limit in the window, across every use (B-625).
            "cut_offs": {"calls": sum(v["cut_off_calls"] for v in by_use.values()),
                         "uses": sorted(k for k, v in by_use.items() if v["cut_off_calls"])},
            "evidence": {
                "calls": totals["calls"], "calls_with_fingerprint": totals["calls_with_fingerprint"],
                "calls_share": _share(totals["calls_with_fingerprint"], totals["calls"]),
                "proposals": totals["proposals"], "proposals_stamped": totals["proposals_stamped"],
                "proposals_share": _share(totals["proposals_stamped"], totals["proposals"]),
            },
        },
        "uses": uses,
        "awaiting_acceptance": awaiting,
        "who": {"reads": "compliance and an administrator", "sets_a_tier": "compliance", "states_a_bar": "compliance", "records_an_evaluation": "compliance or an administrator",
                "accepts_a_change": "compliance", "changes_a_model": "an administrator"},
        "certifies": CERTIFIES, "not_covered": list(NOT_COVERED),
        # Where a cost comes from (llm/prices.py): the list, and the day it was read.
        "prices": {"source": prices.SOURCE, "source_name": prices.SOURCE_NAME, "as_of": prices.AS_OF.isoformat(),
                   "not_applied": prices.NOT_APPLIED, "models_priced": len(prices.PRICES)},
        # The uses Astra can run its own cases against (aurea_core/ai_eval_run.py), and the firm's pass mark, if any.
        "evaluation_runs": {"uses": list(ai_eval_run.SETS), "pass_mark": ai_eval_run.pass_mark(firm)},
    }
    if use is not None:
        u = use_named(use)
        if u is None:
            raise RegisterError(f"No AI use called '{use}'. They are: {', '.join(x.key for x in cat)}.")
        out["detail"] = {
            "use": next(x for x in uses if x["key"] == u.key),
            "families": ai_evaluation.families_for(u),
            "evaluations": await ai_evaluation.history(session, firm, u.key),
            "bars": await ai_bar.history(session, firm, u.key),
            "changes": await ai_changes.log(session, firm, use_key=u.key),
            "recent_calls": await recent_calls(session, firm, u.key),
        }
    else:
        out["changes"] = await ai_changes.log(session, firm, limit=12)
    return out


async def recent_calls(session: AsyncSession, firm: Firm, use_key: str, limit: int = 10) -> list[dict]:
    """A use's latest calls as their record holds them: model, tokens and fingerprints. No words."""
    rows = (await session.execute(select(LlmUsage).where(LlmUsage.firm_id == firm.id, LlmUsage.agent == use_key)
                                  .order_by(LlmUsage.created_at.desc()).limit(limit))).scalars().all()
    return [{"id": str(r.id), "at": r.created_at.isoformat() if r.created_at else None,
             "task": r.task, "model": r.model, "provider": r.provider, "is_fallback": bool(r.is_fallback),
             "stop_reason": r.stop_reason, "cut_off": is_cut_off(r.stop_reason),
             "input_tokens": r.input_tokens, "output_tokens": r.output_tokens,
             # Prompt caching (B-633): None where the call reported neither, or was made before they were kept.
             "cache_write_tokens": r.cache_write_tokens, "cache_read_tokens": r.cache_read_tokens,
             # None on a call from before a model with no price was marked: it was priced as the table stood then.
             "unpriced": r.unpriced, "cost_usd": None if r.unpriced else r.est_cost,
             "temperature": r.temperature, "for_an_evaluation": r.surface == EVALUATION,
             "masked": r.redacted_count,
             # Milliseconds, or None: a call from before latency was recorded, one no model answered, one not streamed.
             "latency_ms": r.latency_ms, "first_token_ms": r.first_token_ms, "streamed": r.surface == "conversation",
             "prompt_fp": r.prompt_fp, "tools_fp": r.tools_fp, "request_fp": r.request_fp,
             "on_a_reply": r.message_id is not None, "in_a_run": r.run_id is not None} for r in rows]


# --- what a firm records about a use --------------------------------------------------------------------------------------

def _who(role) -> str:
    return "compliance" if UserRole(role) == UserRole.COMPLIANCE else "an administrator"


async def prepare_use(session: AsyncSession, firm: Firm, actor: User, *, use: str | None, risk_tier: str | None = None,
                      owner: str | None = None, reviewed=None, reason: str | None = None) -> dict:
    """Every check `set_use` makes, nothing written. The tier is compliance's alone, because it decides what a change to
    the use needs; the named owner and the review are compliance's or the administrator's."""
    role = UserRole(actor.role)
    if role not in decision_rights.AI_USE_KEEPERS:
        raise RegisterError("What is recorded about an AI use is compliance's or an administrator's to change.")
    u = use_named(use)
    if u is None:
        raise RegisterError(f"No AI use called '{use}'. They are: {', '.join(x.key for x in catalogue())}.")
    row = (await recorded(session, firm.id)).get(u.key)
    now_tier = tier_of(row)
    tier = (risk_tier or "").strip().lower() or None
    if tier is not None and tier not in RISK_TIERS:
        raise RegisterError("A risk tier is low, medium or high.")
    # Giving the tier a seeded use already carries is a decision: it confirms the tier as the firm's own (B-626).
    confirms = tier is not None and tier == now_tier and tier_seeded(row)
    if tier == now_tier and not confirms:
        tier = None
    if tier is not None and role not in decision_rights.AI_USE_TIER_OWNERS:
        raise RegisterError("A use's risk tier is compliance's to set, because it decides what a change to the use needs. "
                            "Say whose it is; do not offer another way to the same effect.")
    person = None
    if (owner or "").strip():
        wanted = owner.strip().lower()
        staff = (await session.execute(select(User).where(User.firm_id == firm.id, User.is_active.is_(True)))).scalars().all()
        named = [p for p in staff if UserRole(p.role) not in (UserRole.CLIENT, UserRole.SUPERADMIN)
                 and wanted in ((p.full_name or "").lower(), (p.email or "").lower())]
        if len(named) != 1:
            raise RegisterError(f"'{owner.strip()}' is not one member of this firm's staff by name. Give the owner's full name as it is on file.")
        person = named[0]
        if row is not None and row.owner_user_id == person.id:
            person = None
    if isinstance(reviewed, str):
        reviewed = reviewed.strip().lower() in ("true", "1", "yes", "on")
    reviewed = bool(reviewed)
    why = (reason or "").strip()
    if tier is None and person is None and not reviewed:
        raise RegisterError("Nothing to record: give a risk tier, an owner by name, or say it was reviewed.")
    if not why:
        raise RegisterError("Give the reason; it goes on the audit log beside the use.")
    if row is None and tier is None:
        raise RegisterError(f"{u.name} is not on the firm's inventory yet, so it has no tier: compliance records its risk tier first.")
    return {"use": u, "row": row, "now_tier": now_tier, "tier": tier, "owner": person, "reviewed": reviewed, "reason": why,
            "confirms": confirms, "now_seeded": tier_seeded(row),
            "now_owner": (await session.get(User, row.owner_user_id)).full_name if row is not None and row.owner_user_id else None}


async def set_use(session: AsyncSession, firm: Firm, actor: User, **terms) -> dict:
    """Record a use's risk tier, its named owner or a review, with the reason on the audit log and the change log. The
    row is the firm's standing record of the use; what it was before stays on both logs."""
    from app.aurea_core import ai_governance

    p = await prepare_use(session, firm, actor, **terms)
    u, row = p["use"], p["row"]
    if row is None:
        row = AIUseCase(firm_id=firm.id, use_case_key=u.key, name=u.name, category=u.category,
                        description=f"{KINDS[u.kind]}, read from the code ({u.module}).", owner="Not recorded",
                        risk_tier=p["tier"], status="active", tier_basis=PERSON)
        session.add(row)
        await session.flush()
    before = {"risk_tier": p["now_tier"], "owner": p["now_owner"]}
    if p["tier"] is not None:
        row.risk_tier, row.tier_basis = p["tier"], PERSON
    if p["owner"] is not None:
        row.owner_user_id, row.owner = p["owner"].id, p["owner"].full_name
    if p["reviewed"]:
        row.last_reviewed_at = utcnow()
    after = {"risk_tier": row.risk_tier, "owner": p["owner"].full_name if p["owner"] else before["owner"]}
    if p["tier"] is not None:
        await ai_governance.log_change(
            session, firm.id, use_case_id=row.id, change_type="risk_tier",
            description=f"{u.name}: risk tier" + (", the seeded tier confirmed" if p["confirms"] else ""),
            changed_by=actor.email, previous_value=before["risk_tier"], new_value=row.risk_tier,
            use_key=u.key, reason=p["reason"], actor_user_id=actor.id)
    session.add(AuditEvent(firm_id=firm.id, actor_id=actor.id, actor_email=actor.email, event_type="ai.use_set", subject=u.name,
                           detail={"use": u.key, "before": before, "after": after, "reviewed": p["reviewed"], "reason": p["reason"],
                                   "tier_was_seeded": p["now_seeded"], "confirmed_seeded_tier": p["confirms"]}))
    await session.flush()
    return {"use": u.key, "name": u.name, "risk_tier": row.risk_tier, "owner": after["owner"], "reviewed": p["reviewed"],
            "confirmed_seeded_tier": p["confirms"]}

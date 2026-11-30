"""Layer 2.1 — Client & household intelligence (Analytics Companion §2.1).

Only what is on file (B-504). Wallet share is read for a household with something recorded or declared as held away;
for any other it is not assessed, because nothing on file does not mean nothing is held. A client's fee is what was
billed to them over the stated period. No lifetime value or value tier is worked out: the firm records nothing either
could rest on."""
from __future__ import annotations

import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from app.aurea_core import firm_time
from app.aurea_core.analytics import billed
from app.aurea_core.analytics._common import gather_brains, positions_of, trailing_year
from app.models.tenant import Firm


async def compute(session: AsyncSession, firm_id: uuid.UUID, brains: list[dict] | None = None) -> dict:
    brains = brains if brains is not None else await gather_brains(session, firm_id)
    firm = await session.get(Firm, firm_id)
    frm, to = trailing_year(firm_time.today(firm))
    fees = await billed.compute(session, firm, frm, to)

    firm_aum = 0.0
    by_class: dict[str, float] = {}
    public = private = 0.0
    clients = []
    wallet = []
    nextgen_total = 0
    multi_entity = 0
    n_persons = n_entities = n_relationships = 0

    for b in brains:
        hh = b["household"]
        aum = b["totals"]["total_value"]
        firm_aum += aum
        for k, v in b["totals"]["by_asset_class"].items():
            by_class[k] = by_class.get(k, 0.0) + v
        for p in positions_of(b):
            if p.get("market_type") == "private":
                private += p["market_value"]
            else:
                public += p["market_value"]

        n_persons += len(b["persons"])
        n_entities += len(b["entities"])
        n_relationships += len(b.get("relationships", []))
        if len(b["entities"]) > 0 and len(b["persons"]) > 0:
            multi_entity += 1
        nextgen_total += sum(1 for p in b["persons"] if p.get("is_next_gen"))

        # Wallet share, only where something held elsewhere is on file.
        held_away = b["totals"].get("held_away", 0) or 0
        if held_away > 0:
            total_wealth = aum + held_away
            wallet.append({"household": hh["name"], "aum": round(aum, 2),
                           "held_away": round(held_away, 2), "total_wealth": round(total_wealth, 2),
                           "wallet_share": round(aum / total_wealth, 4)})

        fee = fees["by_household"].get(hh["id"])
        clients.append({"id": hh["id"], "household": hh["name"], "segment": hh["segment"], "aum": round(aum, 2),
                        "fees_billed": fee, "lifetime_value": None})

    held_total = sum(w["held_away"] for w in wallet)
    managed = sum(w["aum"] for w in wallet)

    return {
        "total_portfolio": {
            "firm_aum": round(firm_aum, 2), "n_households": len(brains),
            "n_accounts": sum(len(b["accounts"]) for b in brains),
            "by_asset_class": {k: round(v, 2) for k, v in by_class.items()},
            "public_value": round(public, 2), "private_value": round(private, 2),
        },
        "householding": {
            "households": len(brains), "persons": n_persons, "entities": n_entities,
            "relationships": n_relationships, "multi_entity_households": multi_entity,
            "next_gen_members": nextgen_total,
        },
        # Over the households with something on file, never the whole firm.
        "wallet_share": {
            "firm_wallet_share": round(managed / (managed + held_total), 4) if wallet else None,
            "held_away_total": round(held_total, 2) if wallet else None,
            "households_on_file": len(wallet), "households_not_assessed": len(brains) - len(wallet),
            "by_household": sorted(wallet, key=lambda w: w["wallet_share"]),
        },
        "clients": sorted(clients, key=lambda r: -r["aum"]),
        "fees_period": {"from": fees["from"], "to": fees["to"]},
    }

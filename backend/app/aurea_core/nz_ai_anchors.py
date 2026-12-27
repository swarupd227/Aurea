"""What the Privacy Commissioner expects of an agency using AI, set beside what the AI register holds (B-800).

For a New Zealand firm the AI register carries eight anchors, each one expectation from the Office of the Privacy
Commissioner's 2023 guidance on AI and the Information Privacy Principles. The guidance is **guidance, not law**, was read
on the page, and whether a newer version exists was not verified: all of that is in its `law_figures` row and is shown.

Beside each anchor is the figure the register already keeps that bears on it, or "not kept here" where it keeps none. An
anchor is a place to look. A figure beside one is a count from the register, never a finding that the expectation is met,
and nothing here says the firm complies with the Privacy Act.
"""
from __future__ import annotations

from datetime import date

from app.aurea_core import nz_registration, nz_working_days as wd
from app.models.tenant import Firm

FIGURE = "nz_opc_ai_guidance"
NOT_KEPT = "not_kept_here"
NOT_A_CLAIM = "Anchors to the Privacy Commissioner's guidance. A figure beside one is a count, not a finding that it is met."
# key, the expectation, what the register keeps that bears on it (a measure's label) or None
ANCHORS = (
    ("leadership_approval", "Senior leadership approval", "Uses with a named owner"),
    ("necessity_review", "Necessity and proportionality review", None),
    ("impact_assessment", "Privacy impact assessment before use", None),
    ("transparency", "Transparency about use", None),
    ("maori_engagement", "Engagement with Māori", None),
    ("accuracy_access", "Procedures for accuracy and access", "Uses evaluated on what runs now"),
    ("human_review", "Human review before acting on outputs", "Uses where a change waits for a person"),
    ("no_retention", "No retention or disclosure of personal information by the tool", None),
)


def applies(firm: Firm | None) -> bool:
    return nz_registration.is_nz(firm)


def view(register: dict, today: date) -> dict:
    """The anchors beside the register's own counts. `register` is `ai_register.register`'s result."""
    m = register["measures"]
    inventory, evaluation = m["inventory_currency"], m["evaluation"]
    held = {
        "leadership_approval": (inventory["with_named_owner"], inventory["uses_on_inventory"]),
        "accuracy_access": (evaluation["evaluated"], evaluation["uses_calling_a_model"]),
        "human_review": (evaluation["held_uses"], evaluation["uses_calling_a_model"]),
    }
    src = wd.cite([FIGURE], today)[0]
    anchors = []
    for key, label, measure in ANCHORS:
        count = held.get(key)
        anchors.append({"key": key, "label": label, "register_holds": measure or NOT_KEPT,
                        "count": count[0] if count else None, "of": count[1] if count else None, "met": "not_assessed"})
    return {"anchors": anchors, "kept": sum(1 for a in anchors if a["register_holds"] != NOT_KEPT),
            "not_kept": sum(1 for a in anchors if a["register_holds"] == NOT_KEPT),
            "source": src["source"], "as_of": src["as_of"], "guidance": True, "is_law": False,
            "read_on_page": src["read_on_page"], "not_a_claim": NOT_A_CLAIM}


def said(v: dict) -> str:
    return (f"For New Zealand the register carries {len(v['anchors'])} anchors to the Privacy Commissioner's 2023 guidance on AI, "
            f"which is guidance and not law: {v['kept']} have a count from the register beside them and {v['not_kept']} are not "
            "kept here. A count beside an anchor is not a finding that it is met.")

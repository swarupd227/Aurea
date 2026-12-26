"""What leaves for a model, and what is kept: personal data is masked on every model call (B-600) and a whole Aadhaar
number is neither stored nor sent (B-601).

    python -m tests.verify_model_masking

Against a throwaway SQLite database, with the model *client* faked, so what is checked is exactly what the provider would
have been handed. No network. Every client here is invented.

  - E1: the conversation (system prompt, the person's words, history, tool results) goes out masked; streamed text is
    restored even when a placeholder is split across chunks; a tool runs on the real value; what is stored and shown is
    the real text; a later turn is masked again;
  - E2: the meeting companion's transcript goes out masked;
  - E4: a client added after the process started is masked;
  - money, dates, years, ids and instrument names go out as written;
  - masking is per firm, and the firm's setting and categories keep their meaning;
  - E3: a whole Aadhaar number is cut to its last four wherever it is typed, and other 12-digit numbers are not touched;
  - B-632: a recorded client's name typed in Devanagari, Tamil or Bengali, in the person's words and in a tool result: hidden
    by its sound where the spelling is close, hidden as recorded once a person records it (`record_native_name`, behind its
    Confirm card), and the spellings it still misses are checked as misses.
"""
from __future__ import annotations

import asyncio
import json
import re
import sys
import uuid
from types import SimpleNamespace

from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401  — registers every table on Base.metadata
from app.agents._common import narrate
from app.agents.meeting_companion import MeetingCompanionAgent
from app.core.db import Base
from app.llm import providers
from app.llm.gateway import Gateway
from app.llm.service import llm_service
from app.models.crm import CrmContact
from app.models.engagement import Task
from app.models.enums import UserRole
from app.models.graph import Account, Household, LegalEntity, Person
from app.models.identity import User
from app.models.portfolio import Instrument
from app.models.tenant import Firm
from app.models.thread import PendingAction, Thread, ThreadKind, ThreadMessage, ToolCall

PASS, FAIL = [], []


def check(label: str, got, want) -> None:
    ok = got == want
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}" + ("" if ok else f": got {got!r}, want {want!r}"))


def absent(label: str, sent: str, *values: str) -> None:
    check(label, [v for v in values if v.lower() in sent.lower()], [])


def present(label: str, sent: str, *values: str) -> None:
    check(label, [v for v in values if v not in sent], [])


# Verhoeff, written out here so the suite does not check the code against itself.
_D = [[0,1,2,3,4,5,6,7,8,9],[1,2,3,4,0,6,7,8,9,5],[2,3,4,0,1,7,8,9,5,6],[3,4,0,1,2,8,9,5,6,7],[4,0,1,2,3,9,5,6,7,8],
      [5,9,8,7,6,0,4,3,2,1],[6,5,9,8,7,1,0,4,3,2],[7,6,5,9,8,2,1,0,4,3],[8,7,6,5,9,3,2,1,0,4],[9,8,7,6,5,4,3,2,1,0]]
_P = [[0,1,2,3,4,5,6,7,8,9],[1,5,7,6,2,8,3,0,9,4],[5,8,0,3,7,9,6,1,4,2],[8,9,1,6,0,4,3,5,2,7],[9,4,5,3,1,2,6,8,7,0],
      [4,2,8,6,5,7,3,9,0,1],[2,7,9,3,8,0,6,4,1,5],[7,0,4,6,9,1,3,2,5,8]]


def _sum(digits: str) -> int:
    c = 0
    for i, ch in enumerate(reversed(digits)):
        c = _D[c][_P[i % 8][int(ch)]]
    return c


def aadhaar(first11: str, *, valid: bool = True) -> str:
    good = next(d for d in "0123456789" if _sum(first11 + d) == 0)
    return first11 + (good if valid else str((int(good) + 1) % 10))


def spaced(n: str, sep: str = " ") -> str:
    return sep.join((n[:4], n[4:8], n[8:]))


AADHAAR = aadhaar("23412341234")
AADHAAR2 = aadhaar("56781234999")
NOT_AADHAAR = aadhaar("23412341234", valid=False)


# ---- a fake provider client ------------------------------------------------------------------------------------
SENT: list[dict] = []
REPLIES: list = []


def _block(b: dict):
    return SimpleNamespace(**b)


class _Stream:
    def __init__(self, chunks, blocks):
        self.chunks, self.blocks = chunks, blocks

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    @property
    def text_stream(self):
        async def gen():
            for c in self.chunks:
                yield c
        return gen()

    async def get_final_message(self):
        return SimpleNamespace(content=[_block(b) for b in self.blocks], stop_reason="end_turn")


class _Messages:
    def stream(self, **kwargs):
        SENT.append(json.loads(json.dumps(kwargs, default=str)))
        reply = REPLIES.pop(0) if REPLIES else say("Noted.")
        return _Stream(*reply(kwargs))

    async def create(self, **kwargs):
        SENT.append(json.loads(json.dumps(kwargs, default=str)))
        reply = REPLIES.pop(0) if REPLIES else say("Noted.")
        _, blocks = reply(kwargs)
        return SimpleNamespace(content=[_block(b) for b in blocks], stop_reason="end_turn",
                               usage=SimpleNamespace(input_tokens=1, output_tokens=1))


providers._anthropic_clients["sk-fake"] = SimpleNamespace(messages=_Messages())


def say(text, *, size: int = 3):
    """A reply streamed in small pieces, so a placeholder is split. `text` may be a function of the request."""
    def reply(kwargs):
        t = text(kwargs) if callable(text) else text
        return [t[i:i + size] for i in range(0, len(t), size)], [{"type": "text", "text": t}]
    return reply


def call_tool(name, inputs):
    def reply(kwargs):
        i = inputs(kwargs) if callable(inputs) else inputs
        return [], [{"type": "tool_use", "id": f"tu_{len(SENT)}", "name": name, "input": i}]
    return reply


def outbound(i: int = -1) -> str:
    """Everything of one request that could carry a client's data: the system prompt and the messages."""
    k = SENT[i]
    return json.dumps({"system": k["system"], "messages": k["messages"]}, ensure_ascii=False)


def everything(since: int = 0) -> str:
    return "\n".join(outbound(i) for i in range(since, len(SENT)))


def token_after(kwargs, before: str) -> str:
    """The placeholders the model was shown for a name, read from the person's words after `before`."""
    text = json.dumps(kwargs["messages"][0]["content"], ensure_ascii=False)
    m = re.search(re.escape(before) + r"(\[[A-Z]+_\d+\](?: \[[A-Z]+_\d+\])*)", text)
    return m.group(1) if m else "[MISSING]"


async def main() -> int:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    Session = async_sessionmaker(engine, expire_on_commit=False)

    async with Session() as s:
        def firm(name, **kw):
            return Firm(id=uuid.uuid4(), name=name, slug=uuid.uuid4().hex[:8], base_currency="INR", jurisdiction="IN",
                        llm_config={"anthropic_api_key": "sk-fake"}, **kw)
        mine, theirs = firm("Banyan Advisers"), firm("Other Advisers")
        s.add_all([mine, theirs])
        await s.flush()

        def user(f, name, role=UserRole.ADVISER, **kw):
            return User(id=uuid.uuid4(), firm_id=f.id, email=f"{uuid.uuid4().hex}@x.test", full_name=name,
                        hashed_password="x", role=role, is_active=True, **kw)
        adviser, stranger = user(mine, "Sunita Rao"), user(theirs, "Peter Olsen")
        hh = Household(id=uuid.uuid4(), firm_id=mine.id, name="Iyer Family")
        their_hh = Household(id=uuid.uuid4(), firm_id=theirs.id, name="Quillfeather Family")
        s.add_all([adviser, stranger, hh, their_hh])
        await s.flush()
        s.add_all([
            Person(id=uuid.uuid4(), firm_id=mine.id, household_id=hh.id, full_name="Lakshmi Iyer", preferred_name="Lakshmi",
                   email="lakshmi.iyer@example.test", pan="ABCPI1234E"),
            Person(id=uuid.uuid4(), firm_id=mine.id, household_id=hh.id, full_name="Will Iyer"),
            Person(id=uuid.uuid4(), firm_id=theirs.id, household_id=their_hh.id, full_name="Zebedee Quillfeather"),
            LegalEntity(id=uuid.uuid4(), firm_id=mine.id, household_id=hh.id, name="Kaveri Looms Private Limited",
                        entity_type="company"),
            Account(id=uuid.uuid4(), firm_id=mine.id, name="Iyer Joint Demat",
                    account_number="IN30012345678901"),
            CrmContact(id=uuid.uuid4(), firm_id=mine.id, full_name="Devendra Pillai", email="dpillai@example.test",
                       phone="+91 98200 11223"),
            Instrument(id=uuid.uuid4(), firm_id=mine.id, symbol="TCS", name="Tata Consultancy Services",
                       asset_class="equity", currency="INR"),
        ])
        await s.commit()

        async def thread(u=adviser):
            t = Thread(firm_id=u.firm_id, kind=ThreadKind.ASK_ASTRA, created_by_user_id=u.id, title="t")
            s.add(t)
            await s.commit()
            return t

        async def turn(t, text, u=adviser):
            return [e async for e in Gateway(s, u.id, u.role, u.firm_id).send_message(t.id, text)]

        def shown(events):
            return "".join(e["text"] for e in events if e["type"] == "token")

        async def stored(t):
            return [m.text for m in (await s.execute(select(ThreadMessage).where(ThreadMessage.thread_id == t.id)
                                                     .order_by(ThreadMessage.created_at))).scalars().all()]

        names = ("Lakshmi", "Iyer", "Kaveri Looms")
        ids = ("lakshmi.iyer@example.test", "ABCPI1234E", "IN30012345678901", "98765 43210", "001234567891",
               "kmp@okaxis")
        kept = ("₹1,50,00,000", "12500000", "4200000.55", "Rs 250000000", "2026-03-31", "2025-2026", "1961",
                str(hh.id), "Tata Consultancy Services", "85%", "5000-10000")

        print("\n=== B-682: the stored-text guard leaves a hash alone ===")
        from app.core import aadhaar as guard
        number = aadhaar("23456789012")
        hashed = "6a72dc" + number + "9f0e1d2c3b4a59687766554433"[:22]
        check("twelve digits inside a hash are not cut, wherever the hash is kept",
              (guard.cut(hashed), guard.cut_value([hashed], "holding_keys"), guard.cut_value({"holding_key": hashed}, "lines")),
              (hashed, [hashed], {"holding_key": hashed}))
        check("the same digits standing alone still are, and so is a labelled one in an identifier column",
              (guard.cut(f"Her number is {number}."), guard.cut_value(f"Aadhaar {number}", "reference")),
              (f"Her number is XXXX XXXX {number[-4:]}.", f"Aadhaar XXXX XXXX {number[-4:]}"))

        print("\n=== E1: the conversation ===")
        t = await thread()
        asked = ("Find Lakshmi Iyer of Kaveri Looms Private Limited. PAN ABCPI1234E, phone +91 98765 43210, "
                 "email lakshmi.iyer@example.test, UPI kmp@okaxis, demat IN30012345678901, account no. 001234567891. "
                 "Holds ₹1,50,00,000 and 12500000 and 4200000.55 and Rs 250000000 as of 2026-03-31 for 2025-2026, "
                 f"born 1961, 85% equity, band 5000-10000, household {hh.id}, in Tata Consultancy Services.")
        REPLIES[:] = [call_tool("search_households", lambda k: {"query": token_after(k, "Find ").split()[-1]}),
                      say(lambda k: f"{token_after(k, 'Find ')} is in that household.")]
        start = len(SENT)
        events = await turn(t, asked)
        first = outbound(start)
        absent("no name goes out", everything(start), *names)
        absent("no PAN, phone, email, UPI or account number goes out", everything(start), *ids)
        present("figures, dates, years, the household id and the instrument go out as written", first, *kept)
        check("the model is told what a placeholder is", "placeholder" in json.dumps(SENT[start]["system"]).lower(), True)
        check("two rounds were run", len(SENT) - start, 2)
        second = SENT[start + 1]["messages"]
        check("the tool result went back masked",
              any(isinstance(m["content"], list) and m["content"][0].get("type") == "tool_result" for m in second), True)
        call = (await s.execute(select(ToolCall).where(ToolCall.tool_key == "search_households"))).scalars().first()
        check("the tool ran on the real name", (call.inputs or {}).get("query"), "Iyer")
        check("and found the household", "Iyer Family" in json.dumps(call.result), True)
        check("the person is shown the real name, split placeholders and all", shown(events), "Lakshmi Iyer is in that household.")
        check("the question is stored as typed", (await stored(t))[0], asked)
        check("the reply is stored restored", (await stored(t))[-1], "Lakshmi Iyer is in that household.")

        print("\n=== a later turn: history is masked again ===")
        start = len(SENT)
        REPLIES[:] = [say("Yes.")]
        await turn(t, "Does Lakshmi still hold it?")
        absent("history carries no name or identifier", outbound(start), *names, *ids)
        present("and keeps its figures", outbound(start), "₹1,50,00,000", "12500000")

        print("\n=== one name, however it is typed ===")
        start = len(SENT)
        REPLIES[:] = [say("Ok.")]
        await turn(await thread(), "what about lakshmi and the IYER account, and Devendra Pillai on +91 98200 11223?")
        absent("first name alone, other cases, a prospect and their phone", outbound(start),
               "lakshmi", "iyer", "devendra", "pillai", "98200")
        start = len(SENT)
        REPLIES[:] = [say("Ok.")]
        await turn(await thread(), "Will the plan hold? Ask Will Iyer.")
        check("a name that is also a word is masked as a name and left as a word",
              ("Will the plan hold?" in outbound(start), "Ask Will" in outbound(start)), (True, False))

        print("\n=== a tool that changes something ===")
        t = await thread()
        REPLIES[:] = [call_tool("create_task", lambda k: {"title": f"Call {token_after(k, 'call ')} about the demat"})]
        events = await turn(t, "Add a task to call Lakshmi Iyer about the demat")
        pending = next((e for e in events if e["type"] == "pending_action"), None)
        check("the card shows the real name", "Lakshmi Iyer" in json.dumps((pending or {}).get("preview")), True)
        if pending:
            await Gateway(s, adviser.id, adviser.role, mine.id).confirm_pending_action(uuid.UUID(pending["pending_action_id"]), True)
        titles = (await s.execute(select(Task.title).where(Task.firm_id == mine.id))).scalars().all()
        check("and the task is written with it", "Call Lakshmi Iyer about the demat" in titles, True)

        print("\n=== E2: the meeting companion ===")
        ctx = SimpleNamespace(session=s, firm=mine, run=None, config={})
        start = len(SENT)
        # The notes come back as the fields of record_meeting_notes (B-625), never as JSON in free text.
        REPLIES[:] = [call_tool("record_meeting_notes",
                                lambda k: {"summary": [re.search(r"\[PERSON_\d+\]", json.dumps(k["messages"])).group(0) + " is worried"],
                                           "sentiment": "cautious", "action_items": [], "proposed_goals": []})]
        notes = await MeetingCompanionAgent()._llm_extract(
            ctx, "Adviser: Hello Lakshmi.\nLakshmi Iyer: PAN ABCPI1234E, we need 12500000 by 2030.")
        absent("the transcript goes out masked", everything(start), "Lakshmi", "Iyer", "ABCPI1234E")
        present("with its figures", everything(start), "12500000", "2030")
        check("and the notes come back with the real name", (notes or {}).get("summary"), ["Lakshmi is worried"])

        print("\n=== E4: a client added after the process started ===")
        REPLIES[:] = [say("Ok.")]
        await narrate(ctx, task="narrative", system="s", prompt="Lakshmi Iyer", fallback="f")
        s.add(Person(id=uuid.uuid4(), firm_id=mine.id, household_id=hh.id, full_name="Farhan Qureshi"))
        await s.commit()
        start = len(SENT)
        REPLIES[:] = [say(lambda k: k["messages"][0]["content"])]
        said = await narrate(ctx, task="narrative", system="s", prompt="Write to Farhan Qureshi.", fallback="f")
        absent("is masked on the next call", outbound(start), "Farhan", "Qureshi")
        check("and restored in what comes back", said, "Write to Farhan Qureshi.")

        print("\n=== per firm ===")
        start = len(SENT)
        REPLIES[:] = [say("[PERSON_1] [PERSON_2] [PERSON_3]")]
        leak = await narrate(SimpleNamespace(session=s, firm=theirs, run=None, config={}), task="narrative",
                             system="s", prompt="Zebedee Quillfeather asked about Lakshmi Iyer", fallback="f")
        absent("their own name is masked", outbound(start), "Zebedee", "Quillfeather")
        present("another firm's name is just words to them", outbound(start), "Lakshmi Iyer")
        check("and a placeholder cannot fetch another firm's name", [n for n in ("Farhan", "Devendra") if n in leak], [])

        print("\n=== the firm's setting ===")
        mine.settings = {"foundation": {"pii_redaction": False}}
        await s.commit()
        start = len(SENT)
        REPLIES[:] = [say("Ok.")]
        await turn(await thread(), f"Lakshmi Iyer, Aadhaar {spaced(AADHAAR)}")
        present("off: names go out", outbound(start), "Lakshmi Iyer")
        absent("off: a whole Aadhaar number still does not", outbound(start), AADHAAR, spaced(AADHAAR))
        mine.settings = {"foundation": {"pii_categories": ["emails"]}}
        await s.commit()
        start = len(SENT)
        REPLIES[:] = [say("Ok.")]
        await turn(await thread(), "Lakshmi Iyer, lakshmi.iyer@example.test, PAN ABCPI1234E")
        check("categories: only what is chosen is masked",
              ("Lakshmi Iyer" in outbound(start), "lakshmi.iyer@example.test" in outbound(start), "ABCPI1234E" in outbound(start)),
              (True, False, True))
        mine.settings = {}
        await s.commit()

        print("\n=== E3: a whole Aadhaar number ===")
        t = await thread()
        start = len(SENT)
        REPLIES[:] = [say("Noted.")]
        await turn(t, f"Lakshmi's Aadhaar is {spaced(AADHAAR)}, spouse's {spaced(AADHAAR2, '-')}, also {AADHAAR}.")
        absent("not sent", everything(start), AADHAAR, spaced(AADHAAR), AADHAAR2, spaced(AADHAAR2, "-"), AADHAAR[:8])
        kept_text = (await stored(t))[0]
        check("stored cut to the last four", kept_text,
              f"Lakshmi's Aadhaar is XXXX XXXX {AADHAAR[-4:]}, spouse's XXXX XXXX {AADHAAR2[-4:]}, also XXXX XXXX {AADHAAR[-4:]}.")

        from app.aurea_core import messages
        from app.provenance import ledger

        msg = messages.from_firm(mine.id, hh.id, f"Your Aadhaar {spaced(AADHAAR)} is noted", author="Sunita Rao")
        note = CrmContact(id=uuid.uuid4(), firm_id=mine.id, full_name="Meera Nair", notes=f"sent aadhaar {AADHAAR}")
        task = Task(firm_id=mine.id, household_id=hh.id, title=f"File {spaced(AADHAAR)}", source="t")
        s.add_all([msg, note, task])
        await s.commit()
        check("a client message, a note and a task title", [AADHAAR[:4] in x for x in (msg.body, note.notes, task.title)],
              [False, False, False])
        note.notes = f"again {spaced(AADHAAR2)}"
        await s.commit()
        check("an edit too", note.notes, f"again XXXX XXXX {AADHAAR2[-4:]}")
        tc = (await s.execute(select(ToolCall))).scalars().first()
        tc.inputs = {"note": f"Aadhaar {AADHAAR}", "account_number": AADHAAR}
        await s.commit()
        check("in stored JSON, free text is cut and an account number is not", tc.inputs,
              {"note": f"Aadhaar XXXX XXXX {AADHAAR[-4:]}", "account_number": AADHAAR})
        tc.inputs = {"aadhaar_number": AADHAAR}
        await s.commit()
        check("a field named Aadhaar is cut", tc.inputs, {"aadhaar_number": f"XXXX XXXX {AADHAAR[-4:]}"})
        entry = await ledger.append_entry(s, firm_id=mine.id, event_type="note", content={"note": f"Aadhaar {AADHAAR}"})
        await s.commit()
        check("a ledger entry holds no whole number", AADHAAR in json.dumps(entry.content), False)
        check("and its chain still verifies", (await ledger.verify_chain(s, mine.id))["valid"], True)

        others = (f"UTR {AADHAAR}; account {AADHAAR}; folio {spaced(AADHAAR)}; ref {AADHAAR}; bad checksum {NOT_AADHAAR}; "
                  f"amount ₹{AADHAAR}; value {AADHAAR}.50; id 3f2a1b4c-{spaced(AADHAAR, '-')}-0a1b2c3d4e5f; card 4111 1111 1111 1111; "
                  f"phone +91{AADHAAR[:10]}; years 2024 2025 2026")
        keep = Task(firm_id=mine.id, household_id=hh.id, title="t", detail=others, source="t") if hasattr(Task, "detail") else \
            CrmContact(id=uuid.uuid4(), firm_id=mine.id, full_name="Ravi Das", notes=others)
        s.add(keep)
        await s.commit()
        check("other 12-digit numbers are not destroyed", getattr(keep, "detail", None) or keep.notes, others)
        labelled = CrmContact(id=uuid.uuid4(), firm_id=mine.id, full_name="Asha Sen", notes=f"Aadhaar no. {spaced(NOT_AADHAAR)}")
        s.add(labelled)
        await s.commit()
        check("one that says it is an Aadhaar is cut whatever its check digit", labelled.notes,
              f"Aadhaar no. XXXX XXXX {NOT_AADHAAR[-4:]}")

        print("\n=== the masker itself ===")
        from app.llm import redaction

        m = await redaction.for_firm(s, mine)
        sample = "Lakshmi Iyer, ABCPI1234E, 001-23-4567, +1 (212) 555-0100, 021 555 1234, +64 21 555 1234, 12-3456-0123456-00"
        hidden = m.mask(sample)
        absent("US, NZ and Indian forms", hidden, "Lakshmi", "ABCPI1234E", "001-23-4567", "555-0100", "555 1234", "0123456")
        check("and back exactly", m.restore(hidden), sample)
        for size in (1, 2, 5, 11):
            r = redaction.StreamRestorer(m)
            text = m.mask("Dear Lakshmi Iyer [note] about ABCPI1234E.")
            out = "".join(r.feed(text[i:i + size]) for i in range(0, len(text), size)) + r.flush()
            check(f"split every {size}", out, "Dear Lakshmi Iyer [note] about ABCPI1234E.")
        abroad = "GB82 WEST 1234 5698 7654 32, +919876543210, 41-2207"
        absent("an IBAN, a phone written together and a short account number", m.mask(abroad), "5698 7654", "9876543210", "41-2207")
        figures = ("Value 12500000.0, ₹90000000, 9876500000 rupees, 100000000, 2024-2025, FY2025-26, 1,23,45,678, "
                   "INE002A01018, 2026-12-14T10:30:00, 15000 to 20000, +1234567.89, +12500000, FY26 2027 2028 2029, "
                   "policy 2030-2031, 1500-2500, 75000 80000, 4500500.75")
        check("figures and instrument codes are left alone", m.mask(figures), figures)
        check("numbers in a result stay numbers",
              m.mask_value({"value": 9876543210, "account_number": "55501234", "phone": "98765 43210"})["value"], 9876543210)
        hid = m.mask_value({"account_number": "55501234", "Lakshmi Iyer": {"email": "a@b.test"}})
        absent("keys and identifier fields are masked", json.dumps(hid), "55501234", "Lakshmi", "a@b.test")
        folio = {"folio": AADHAAR, "aadhaar_number": AADHAAR2}
        check("a twelve-digit folio comes back whole and a field named Aadhaar is cut", m.restore_value(m.mask_value(folio)),
              {"folio": AADHAAR, "aadhaar_number": f"XXXX XXXX {AADHAAR2[-4:]}"})
        try:
            await llm_service.generate(task="classify", system="s", prompt="p")
            check("a model call cannot leave the masker out", "allowed", "refused")
        except TypeError:
            check("a model call cannot leave the masker out", "refused", "refused")

        print("\n=== B-632: a name typed in another script, nothing recorded yet ===")
        from app.aurea_core import native_name
        from app.core.tools import TOOLS, tools_for_role
        from app.models.governance import LedgerEntry
        from app.models.identity import AuditEvent

        deva, tamil, bengali = "लक्ष्मी अय्यर", "லக்ஷ்மி ஐயர்", "লক্ষ্মী আইয়ার"
        t = await thread()
        start = len(SENT)
        REPLIES[:] = [say(lambda k: "ठीक है, " + re.search(r"\[PERSON_\d+\]", json.dumps(k["messages"])).group(0))]
        asked = f"{deva}, {tamil} और {bengali} का खाता दिखाओ"
        events = await turn(t, asked)
        out = outbound(start)
        absent("the given name is hidden by its sound, in Devanagari, Tamil and Bengali", out, "लक्ष्मी", "லக்ஷ்மி", "লক্ষ্মী")
        check("the surname is spelled by another sound in each, and goes out: the miss a match by sound has",
              [w in out for w in ("अय्यर", "ஐயர்", "আইয়ার")], [True, True, True])
        present("the words around it are left", out, "का खाता दिखाओ")
        check("what was hidden by sound is put back as typed, not as the Latin name", shown(events), "ठीक है, लक्ष्मी")
        check("and the question is stored as typed", (await stored(t))[0], asked)
        by_sound = redaction.Masker()
        for name in ("Lakshmi Iyer", "Harpreet Singh", "Anil Rao", "Ravi Das", "Sumit Mukherjee", "Karan Mehta", "Suresh Gupta"):
            by_sound.add_name(name)
        result = [{"role": "user", "content": [{"type": "tool_result", "tool_use_id": "x", "content": json.dumps(
            {"note": "लक्ष्मी और सुरेश गुप्ता ने फ़ोन किया", "task": {"title": "லக்ஷ்மி called"}}, ensure_ascii=False)}]}]
        absent("in a tool result too", json.dumps(by_sound.mask_messages(result), ensure_ascii=False), "लक्ष्मी", "सुरेश", "गुप्ता", "லக்ஷ்மி")
        missed = "सिंह अय्यर राव दास মুখার্জী மேத்தா லக்ஷ்மியின்"
        check("what the sound does not catch: Singh, Iyer, Rao, Das, Mukherjee, Mehta in Tamil, a name with a case ending",
              by_sound.mask(missed), missed)
        hidden = by_sound.mask("मुझे यह करना है")
        check("and what it hides that is no name: करना sounds like Karan", (hidden.count("[PERSON_"), "करना" in hidden), (1, False))
        check("which comes back as typed", by_sound.restore(hidden), "मुझे यह करना है")
        check("a firm with no such name on file hides nothing", (await redaction.for_firm(s, theirs)).mask(deva), deva)

        print("\n=== B-632: a person records the name in its own script ===")
        lakshmi = (await s.execute(select(Person).where(Person.firm_id == mine.id, Person.full_name == "Lakshmi Iyer"))).scalar_one()
        outsider = (await s.execute(select(Person).where(Person.firm_id == theirs.id))).scalars().first()
        tool = TOOLS["record_native_name"]
        check("it is a tool behind a Confirm card, for an adviser, a paraplanner or operations",
              (tool.change_state.name, sorted(r.value for r in tool.roles_required)),
              ("PAUSE_FOR_CONFIRMATION", ["adviser", "operations", "paraplanner"]))
        check("a client holds no such tool", "record_native_name" in tools_for_role(UserRole.CLIENT), False)

        async def refused(label, **kw):
            terms = {"person_id": lakshmi.id, "native_name": deva, "source": "Aadhaar letter, the Hindi side"} | kw
            try:
                await native_name.prepare(s, mine, **terms)
                check(label, "allowed", "refused")
            except native_name.NativeNameError:
                check(label, "refused", "refused")

        await refused("the Latin name again is refused", native_name="Lakshmi Iyer")
        await refused("digits are refused", native_name="लक्ष्मी 2")
        await refused("no source is refused", source=" ")
        await refused("another firm's person is not found", person_id=outsider.id)
        t = await thread()
        REPLIES[:] = [call_tool("record_native_name", {"person_id": str(lakshmi.id), "native_name": f"{deva}, {tamil}",
                                                       "source": "Aadhaar letter, the Hindi side; Tamil as the client wrote it"})]
        events = await turn(t, f"Lakshmi Iyer's name is written {deva} and {tamil}; record it from her Aadhaar letter")
        pending = next((e for e in events if e["type"] == "pending_action"), None)
        card = json.dumps((pending or {}).get("preview"), ensure_ascii=False)
        check("the card shows the person, the spelling and its source", [w in card for w in ("Lakshmi Iyer", deva, tamil, "Aadhaar letter")],
              [True, True, True, True])
        await s.refresh(lakshmi)
        check("nothing is recorded before Confirm", lakshmi.native_name, None)
        if pending:
            await Gateway(s, adviser.id, adviser.role, mine.id).confirm_pending_action(uuid.UUID(pending["pending_action_id"]), True)
        await s.refresh(lakshmi)
        check("recorded as typed, its spellings parted", lakshmi.native_name, f"{deva} / {tamil}")
        entry = (await s.execute(select(LedgerEntry).where(LedgerEntry.firm_id == mine.id,
                                                           LedgerEntry.event_type == "native_name_recorded"))).scalar_one()
        check("the ledger names the person by id and the source, never the name",
              (sorted(entry.content), [w for w in ("Lakshmi", "लक्ष्मी", "லக்ஷ்மி") if w in json.dumps(entry.content, ensure_ascii=False)]),
              (["person_id", "replaced_one", "source"], []))
        audit = (await s.execute(select(AuditEvent).where(AuditEvent.event_type == "person.native_name_recorded"))).scalar_one()
        check("and it is on the audit log with who recorded it", (audit.actor_email, audit.subject), (adviser.email, "Lakshmi Iyer"))
        compliance = user(mine, "Cy Varga", UserRole.COMPLIANCE)
        s.add(compliance)
        await s.commit()
        from app.llm.executors import ExecutorError, ToolExecutors
        try:
            await ToolExecutors(s, compliance.id, compliance.role, mine.id).preview_change(
                "record_native_name", {"person_id": str(lakshmi.id), "native_name": "लक्ष्मी", "source": "A letter she wrote"})
            check("compliance does not record one", "allowed", "refused")
        except ExecutorError:
            check("compliance does not record one", "refused", "refused")

        print("\n=== B-632: once recorded, it is hidden however it sounds ===")
        start = len(SENT)
        REPLIES[:] = [call_tool("search_households", lambda k: {"query": token_after(k, "Find ").split()[-1]}),
                      say(lambda k: f"{token_after(k, 'Find ')} is in that household.")]
        # The call this turn made, told from the earlier ones by id: two calls can share a timestamp.
        earlier = set((await s.execute(select(ToolCall.id).where(ToolCall.tool_key == "search_households"))).scalars().all())
        events = await turn(await thread(), f"Find {deva}")
        absent("typed in Devanagari, neither word goes out, in the words or the tool result", everything(start), "लक्ष्मी", "अय्यर")
        call = next((c for c in (await s.execute(select(ToolCall).where(ToolCall.tool_key == "search_households"))).scalars().all()
                     if c.id not in earlier), ToolCall(inputs={}))
        check("the tool ran on the name as recorded", (call.inputs or {}).get("query"), "Iyer")
        check("and the reply names her as on file", shown(events), "Lakshmi Iyer is in that household.")
        start = len(SENT)
        REPLIES[:] = [say("Ok.")]
        await turn(await thread(), f"{tamil} இன்று அழைத்தார்")
        absent("typed in Tamil", outbound(start), "லக்ஷ்மி", "ஐயர்")
        present("with the rest of the sentence", outbound(start), "இன்று அழைத்தார்")
        m = await redaction.for_firm(s, mine)
        check("one person, one pair of placeholders, in any of the three", (m.mask(deva), m.mask(tamil)), (m.mask("Lakshmi Iyer"),) * 2)
        brain = [{"role": "user", "content": [{"type": "tool_result", "tool_use_id": "x", "content": json.dumps(
            {"persons": [{"full_name": "Lakshmi Iyer", "native_name": lakshmi.native_name}], "note": f"{deva} ने फ़ोन किया"},
            ensure_ascii=False)}]}]
        absent("a tool result that carries it", json.dumps(m.mask_messages(brain), ensure_ascii=False),
               "लक्ष्मी", "अय्यर", "லக்ஷ்மி", "ஐயர்", "Lakshmi", "Iyer")
        check("the Bengali spelling nobody recorded still goes out by its surname", "আইয়ার" in m.mask(bengali), True)
        check("a longer word that starts with the name is left", m.mask("लक्ष्मीनारायण"), "लक्ष्मीनारायण")
        check("another firm does not hide it", (await redaction.for_firm(s, theirs)).mask(deva), deva)
        two = redaction.Masker()
        two.add_native_name("फ़ातिमा बी", "Fatima Bi")
        import unicodedata
        check("composed or not, as the keyboard sent it",
              [two.mask(unicodedata.normalize(form, "फ़ातिमा आईं")).startswith("[PERSON_") for form in ("NFC", "NFD")], [True, True])
        said = redaction.__doc__
        check("the module still says what is not hidden, another script included",
              ("What this does not do" in said, "another script" in said, "Urdu" in said), (True, True, True))

        print("\n=== what the product says ===")
        from app.compliance import rules

        rule = next(r for r in (getattr(rules, n) for n in dir(rules)) if callable(r) and "privacy" in r.__name__.lower())
        said = rule(SimpleNamespace(policy={"pii_redaction": True})).finding
        check("the privacy check does not claim all client data is removed",
              ("on file" in said, "Client PII redacted before model processing." == said), (True, False))

    await engine.dispose()
    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    for f in FAIL:
        print("  FAILED:", f)
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))

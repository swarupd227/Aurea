"""What is hidden from a model, and put back afterwards (B-600).

Every call to a model goes through `llm/service.py`, which takes a `Masker` and cannot be called without one. The masker
swaps each thing below for a placeholder such as [PERSON_1] or [ACCT_2], and puts the real value back in what the model
writes and in the inputs of the tools it asks for, so tools run on real values and people read real words.

  names     the words of every person's name on the firm's file (clients, their people and nominees, prospects, parties,
            payees, staff) and of household names, plus entity and account names as a whole
  emails    email addresses and UPI ids
  accounts  account, folio, demat, policy and bank numbers: those on file, those labelled as one, and bank formats
  ids       PAN, GSTIN, Aadhaar-shaped groups, phone numbers, social security numbers, ID numbers on file and long
            digit runs

The firm's `pii_redaction` setting switches all of it off and `pii_categories` chooses among the four. A whole Aadhaar
number is cut whatever either says (`core/aadhaar.py`).

The names are read from the database on every call, for one firm, so a client added a moment ago is hidden and one
firm's names are never looked for in, or restored into, another's.

Left as written: money, percentages, dates, years, UUIDs and the names of the firm's instruments.

**A name in another script (B-632).** The records hold names in Latin letters, so a name typed in Devanagari, Tamil or
another Indic script is hidden in two ways, and neither is complete:

  recorded   a person's name in its own script (`Person.native_name`, recorded by a person: `aurea_core/native_name.py`)
             is hidden word by word. Where it has as many words as the name on file each word stands for that word, so
             the model sees one placeholder for the person in either script and a tool runs on the name as recorded.
  by sound   a word in an Indic script (Devanagari, Bengali, Gurmukhi, Gujarati, Odia, Tamil, Telugu, Kannada,
             Malayalam) is reduced to a rough key of its consonants and its i, u, e and o vowels, and hidden when a
             name on file reduces to the same key. It is put back exactly as typed. This is a match by sound, with no
             dictionary: it misses a spelling that sounds different from the Latin one (Singh, Iyer, Mukherjee), a
             short name (Rao, Das, Ram, Shah), and it hides an ordinary word that sounds like a name on file.

**What this does not do.** A name that is on no record of the firm (somebody typed for the first time, a person named
only inside a note or an article) is not known to be a name, unless a title such as Mr or Smt stands before it. A
number with no label, not on file and in no known shape, may read as a figure. Initials alone, nicknames and addresses
are not looked for. A name in another script is hidden only as above: not when its spelling is neither recorded nor
close in sound, not with a case ending joined to it (as Tamil, Telugu, Kannada and Malayalam write), not in a script
outside those nine (Urdu, Sinhala, Chinese, Cyrillic and the rest), and only people have a name in their own script on
file, not entities, households, prospects or nominees. It covers what Astra sends to its model provider, not what an
outside agent reads through `/api/mcp`, and not a browser's own speech recognition.
"""
from __future__ import annotations

import json
import re
import unicodedata

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import aadhaar

ALL = ("names", "accounts", "emails", "ids")

_KINDS = "PERSON|NAME|EMAIL|ACCT|ID|PAN|PHONE|AADHAAR"
_TOKEN = re.compile(rf"\[({_KINDS})_(\d+)\]", re.I)
_TOOL_TOKEN = re.compile(rf"\[?\b({_KINDS})_(\d+)\b\]?")     # in a tool's inputs a bracket may be dropped
_PARTIAL = re.compile(r"\[[A-Za-z]{0,8}(?:_\d{0,6})?")

NOTE = ("\n\nSome personal details are hidden from you behind placeholders such as [PERSON_1], [ACCT_2] or [PHONE_3]. "
        "Each stands for a real value: write it exactly as shown, brackets included, in replies and in tool inputs, where "
        "it is put back before anyone sees it. Do not mention that anything is hidden.")

_UUID = re.compile(r"(?i)\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b")
_WHEN = re.compile(r"\b(?:19|20)\d\d-\d\d(?:-\d\d(?:[T ]\d\d:\d\d(?::\d\d(?:\.\d+)?)?(?:Z|[+-]\d\d:?\d\d)?)?)?\b")
_MONEY = re.compile(r"(?i)(?:[₹$£€¥]|\b(?:rs\.?|inr|nzd|usd|gbp|aud|eur|sgd)(?=[\s\d]))\s?-?\d[\d,]*(?:\.\d+)?"
                    r"|\b\d[\d,]*(?:\.\d+)?\s?(?:crores?|cr|lakhs?|lacs?|million|billion|inr|nzd|usd|gbp|rupees|dollars|pounds|"
                    r"units|shares)\b")

_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_UPI = re.compile(r"(?<![\w.@-])[\w.-]{2,}@[A-Za-z]{2,}(?![\w@-])(?!\.\w)")
_PAN = re.compile(r"(?i:(?<![A-Za-z0-9])[A-Z]{5}\d{4}[A-Z](?![A-Za-z0-9]))")
_PAN_SPACED = re.compile(r"(?<![A-Za-z0-9])[A-Z]{5}[ -]\d{4}[ -]?[A-Z](?![A-Za-z0-9])")
_GSTIN = re.compile(r"(?i)(?<![A-Za-z0-9])\d{2}[A-Z]{5}\d{4}[A-Z][0-9A-Z]{3}(?![A-Za-z0-9])")
_AADHAAR_GROUPS = re.compile(r"(?<![\w.,-])\d{4}[ -]\d{4}[ -]\d{4}(?![ -]?\d)(?![\w]|[.,]\d)")
_MASKED_AADHAAR = re.compile(r"XXXX XXXX \d{4}")

_PHONES = (
    re.compile(r"(?<![\w+])\+\d{1,3}[ -]\(?\d{1,5}\)?(?:[ -]?\d{2,6}){1,3}(?![\w]|[.,]\d)"),           # +91 98765 43210
    re.compile(r"(?<![\w+])\+\d{10,14}(?<!000)(?![\w]|[.,]\d)"),                                           # +919876543210
    re.compile(r"(?<![\w.,-])\(\d{2,4}\)[ .-]?\d{3,4}[ .-]?\d{3,4}(?![\w]|[.,]\d)"),               # (212) 555-0100
    re.compile(r"(?<![\w.,-])\d{3}[ .-]\d{3}[ .-]\d{4}(?![\w-]|[.,]\d)"),                          # 212-555-0100
    re.compile(r"(?<![\w.,-])0\d{1,4}[ -]\d{3,4}[ -]?\d{3,4}(?![\w-]|[.,]\d)"),                    # 021 555 1234
    re.compile(r"(?<![\w.,-])(?!\d{5}[ -]?\d\d000)[6-9]\d{4}[ -]?\d{5}(?<!000)(?![\w-]|[.,]\d)"),  # 98765 43210
    re.compile(r"(?<![\w.,-])0\d{8,10}(?![\w-]|[.,]\d)"),                                           # 09876543210
)
_SSN = re.compile(r"(?<![\w-])\d{3}-\d{2}-\d{4}(?![\w-])")
_NZ_BANK = re.compile(r"(?<![\w-])\d{2}-\d{4}-\d{6,8}-\d{2,3}(?![\w-])")
_SHORT_ACCT = re.compile(r"(?<![\w.,$₹£€-])\d{2}-\d{4,}(?<!000)(?![\w-]|[.,]\d)")
_IBAN = re.compile(r"(?<![A-Za-z0-9])[A-Z]{2}\d{2}(?:[ ]?[A-Z0-9]{4}){2,7}(?:[ ]?[A-Z0-9]{1,3})?(?![A-Za-z0-9])")
_DEMAT = re.compile(r"(?<![A-Za-z0-9])IN\d{6}[ -]?\d{8}(?![A-Za-z0-9])")
_LABELLED = re.compile(
    r"(?i)\b(?:a/c|acct|account|folio|demat|dp ?id|client ?id|bo ?id|boid|iban|ssn|ird|nhs|national insurance|ni|"
    r"passport|voter ?id|uan|ucc|ckyc|policy|driving licen[cs]e|bank)\b(?P<word>[ ]*(?:number|num\b|no\b\.?|#|id\b))?"
    r"[ ]*(?:is\b|:|=|-|#)?[ ]*(?P<v>[A-Za-z]{0,8}[/-]?\d(?:[\w/-]|[ ](?=\d{3}))*)")
_LONG = re.compile(r"(?<![\w.,+-])\d{9,}(?<!000)(?![\w-]|[.,]\d)")      # not a round figure

_IDENTIFIER_KEY = re.compile(r"(?i)(?:^|_)(account_number|account_no|bank_account|folio|demat|phone|mobile|callback_number|"
                             r"email|upi|pan|aadhaar|ssn|iban|id_number|tax_id|passport|policy_number|ckyc_number)(?:$|_)")
_KEY_KIND = {"email": "EMAIL", "upi": "EMAIL", "phone": "PHONE", "mobile": "PHONE", "callback_number": "PHONE",
             "pan": "PAN", "aadhaar": "AADHAAR"}
_KIND_CATEGORY = {"PERSON": "names", "NAME": "names", "EMAIL": "emails", "ACCT": "accounts"}

_TITLED = re.compile(r"(?<!\w)(?:Mr|Mrs|Ms|Mx|Dr|Shri|Smt|Kumari)\.?[ ]+([A-Z][a-z]+(?:[ ][A-Z][a-z]+){0,2})")

# Words in a household's or a party's name that name nobody.
_NOT_A_NAME = frozenset("""
the and of for family trust trusts household account accounts holdings holding portfolio fund estate joint retirement
savings investment investments super kiwisaver ira roth demat pms nre nro huf whānau whanau limited ltd pvt private llp
llc inc company co group trustee trustees foundation partnership partners brokerage custody cash main personal client
clients mr mrs ms miss mx dr shri smt kumari late jr sr ii iii van der den de la le da di du bin binti al ul son daughter
wife karta demo demonstration test sample revocable irrevocable living self managed capital wealth asset assets
management services service industries enterprises india indian new zealand children spouse unknown not recorded
executor guardian nominee minor admin platform officer compliance adviser advisor advisers advisory manager operations
portfolio research user system support staff office branch leader paraplanner owner analyst director team charitable
education financial planning cpa esq
""".split())
# Names that are also everyday words: hidden where they read as a name, left where they read as a word.
_ALSO_A_WORD = frozenset("""
will may hope grace rose mark bill sue art max ray pat rich young white brown green black long king price wise major page
law day best park hall wood stone rice bond sunny joy faith summer april june august dawn iris sky star angel gray grey
hill lake field church bank banks money gold silver little short read reed winter spring fall north south east west an so
he she we no do go to in on at is it or if my me us am be by up buy sell hold old all any one two you guy rob pay
""".split())


def _plain(text: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c))


# A word, the vowel signs and joins of an Indic script included: `\w` alone ends a Devanagari word at every sign.
_WORD = re.compile(r"[\w\u0900-\u0963\u0966-\u0d7f]+")
_INDIC = re.compile(r"[\u0900-\u0963\u0966-\u0d7f]+")

# ---- a name by its sound (B-632) --------------------------------------------------------------------------------
# The nine scripts from U+0900 to U+0D7F are laid out alike, so one table by position in the block reads them all.
# Sounds a Latin spelling does not tell apart are folded together (k/g, t/d, p/b, s/sh/ch/j), since Tamil writes each
# pair with one letter and the aspirates are spelled many ways.
_INDIC_SOUND = {
    0x01: "n", 0x02: "n",
    0x15: "k", 0x16: "k", 0x17: "k", 0x18: "k", 0x19: "n", 0x1A: "s", 0x1B: "s", 0x1C: "s", 0x1D: "s", 0x1E: "n",
    0x1F: "t", 0x20: "t", 0x21: "t", 0x22: "t", 0x23: "n", 0x24: "t", 0x25: "t", 0x26: "t", 0x27: "t", 0x28: "n", 0x29: "n",
    0x2A: "p", 0x2B: "p", 0x2C: "p", 0x2D: "p", 0x2E: "m", 0x2F: "y", 0x30: "r", 0x31: "r", 0x32: "l", 0x33: "l", 0x34: "l",
    0x35: "v", 0x36: "s", 0x37: "s", 0x38: "s", 0x39: "h",
    0x58: "k", 0x59: "k", 0x5A: "k", 0x5B: "s", 0x5C: "r", 0x5D: "r", 0x5E: "p", 0x5F: "y",
    0x07: "I", 0x08: "I", 0x3F: "I", 0x40: "I", 0x09: "U", 0x0A: "U", 0x41: "U", 0x42: "U",
    0x0E: "E", 0x0F: "E", 0x10: "E", 0x46: "E", 0x47: "E", 0x48: "E",
    0x12: "O", 0x13: "O", 0x14: "O", 0x4A: "O", 0x4B: "O", 0x4C: "O",
}
_INDIC_OWN = {0x09AF: "s", 0x0A70: "n", 0x0D7A: "n", 0x0D7B: "n", 0x0D7C: "r", 0x0D7D: "l", 0x0D7E: "l", 0x0D7F: "k"}
_LATIN_SOUND = (("ksh", "ks"), ("chh", "s"), ("sh", "s"), ("ch", "s"), ("th", "t"), ("dh", "t"), ("bh", "p"), ("ph", "p"),
                ("gh", "k"), ("kh", "k"), ("jh", "s"), ("ee", "I"), ("oo", "U"), ("ai", "E"), ("ei", "E"), ("au", "O"),
                ("ou", "O"), ("ow", "O"), ("x", "ks"), ("q", "k"), ("c", "k"), ("g", "k"), ("d", "t"), ("b", "p"), ("f", "p"), ("j", "s"),
                ("z", "s"), ("w", "v"), ("i", "I"), ("u", "U"), ("e", "E"), ("o", "O"), ("a", ""))
_KEY_MIN = 3     # shorter keys (Rao, Das, Ram) are shared with too many ordinary words


def _settle(key: str) -> str | None:
    """A key as compared: a y after an i says nothing more, a doubled sound is one, and a short key is no key."""
    key = key.replace("Iy", "I")
    key = "".join(c for i, c in enumerate(key) if i == 0 or c != key[i - 1])
    return key if len(key) >= _KEY_MIN and sum(c.islower() for c in key) >= 2 else None


def indic_key(word: str) -> str | None:
    """The rough sound of a word written in an Indic script."""
    out = []
    for c in word:
        at = ord(c) & 0x7F
        if at == 0x3C and out and out[-1] == "t":      # a dot under a d is the flapped r of Chopra
            out[-1] = "r"
        else:
            out.append(_INDIC_OWN.get(ord(c)) or _INDIC_SOUND.get(at, ""))
    return _settle("".join(out))


def latin_key(word: str) -> str | None:
    """The rough sound of a name as its Latin spelling gives it."""
    low = _plain(word).lower()
    if not low.isascii() or not low.isalpha():
        return None
    out, i = [], 0
    while i < len(low):
        if low[i] == "y":      # a vowel after a consonant unless a vowel follows (Reddy), else a consonant (Iyer, Vijay)
            vowel = i > 0 and low[i - 1] not in "aeiou" and (i + 1 == len(low) or low[i + 1] not in "aeiou")
            out.append("I" if vowel else "y")
            i += 1
            continue
        for said, sound in _LATIN_SOUND:
            if low.startswith(said, i):
                out.append(sound)
                i += len(said)
                break
        else:
            out.append(low[i])
            i += 1
    return _settle("".join(out))


def _lower(text: str) -> str:
    """Lower case, the same length, so a position in one is a position in the other."""
    low = text.lower()
    return low if len(low) == len(text) else "".join(c.lower() if len(c.lower()) == 1 else c for c in text)


class _Index:
    """Many strings looked for at once, by the first word of each. A pattern of every name a firm holds, tried at every
    character, was too slow for a large book."""

    def __init__(self, values, *, plural: bool = False):
        self.plural = plural
        self.by_word: dict[str, list[tuple[int, str]]] = {}
        for value in values:
            low = _lower(value)
            first = _WORD.search(low)
            if first:
                self.by_word.setdefault(first.group(), []).append((first.start(), low))

    def find(self, text: str, low: str) -> list[tuple[int, int]]:
        """Where they stand on their own, the longer first where two start together."""
        hits = []
        for word in _WORD.finditer(low):
            said = word.group()
            found = self.by_word.get(said, ())
            if self.plural and len(said) > 4 and said.endswith("s"):     # "the Iyers": a longer surname may carry an s
                found = [*found, *self.by_word.get(said[:-1], ())]
            for offset, value in found:
                start = word.start() - offset
                end = start + len(value)
                if start < 0 or not low.startswith(value, start) or (start and _word_char(low[start - 1])):
                    continue
                if end < len(low) and _word_char(low[end]):
                    if not (self.plural and len(value) >= 4 and low[end] == "s"
                            and (end + 1 == len(low) or not _word_char(low[end + 1]))):
                        continue
                hits.append((start, end))
        return sorted(set(hits), key=lambda h: (h[0], -h[1]))


def _iban(value: str) -> bool:
    """The IBAN's own check (mod 97), so a run of codes and years is not taken for one."""
    s = value.replace(" ", "")
    return 15 <= len(s) <= 34 and int("".join(str(int(c, 36)) for c in s[4:] + s[:4])) % 97 == 1


def _word_char(c: str) -> bool:
    return c.isalnum() or c == "_" or ("\u0900" <= c <= "\u0d7f" and c not in "\u0964\u0965")


class Masker:
    """One firm's placeholders, for one turn or one call. The same value keeps the same placeholder."""

    def __init__(self, categories=ALL, *, enabled: bool = True):
        self.enabled = enabled
        self.categories = set(categories if categories is not None else ALL)
        self._token: dict[tuple[str, str], str] = {}     # (kind, value) -> placeholder
        self._real: dict[str, str] = {}                  # placeholder -> value
        self._names: dict[str, tuple[str, str, bool]] = {}   # as matched, lower -> (kind, as on file, a word of a name)
        self._sounds: set[str] = set()                   # the rough sound of each word of a name on file (B-632)
        self._known: dict[str, str] = {}                 # an identifier on file -> kind
        self._instruments: set[str] = set()
        self._rx: tuple | None = None

    @classmethod
    def off(cls) -> "Masker":
        """For a call that carries no client's data, and for a firm that has switched redaction off."""
        return cls(enabled=False)

    @property
    def count(self) -> int:
        return len(self._real)

    # ---- what is looked for -----------------------------------------------------------------------------------
    def add_name(self, value: str | None, *, words: bool = True) -> None:
        value = " ".join((value or "").split())
        if len(value) < 2:
            return
        if not words:
            if any(w.lower() not in _NOT_A_NAME for w in value.split()):
                self._put_name(value, "NAME", False)
            return
        for word in re.split(r"[\s,&()/\[\]\"“”:;]+", value):
            word = word.strip(".'’-")
            word = re.sub(r"['’]s$", "", word)
            for part in {word, *word.split("-")}:
                if len(part) >= 2 and part.lower() not in _NOT_A_NAME and not any(c.isdigit() for c in part):
                    self._put_name(part, "PERSON", True)

    def add_native_name(self, native: str | None, on_file: str | None) -> None:
        """A person's name in its own script, as a person recorded it; several spellings are parted by / or a comma. A
        spelling with as many words as the name on file stands for it word by word, so one person has one placeholder
        in either script; otherwise each word stands for itself."""
        latin = [w for w in self._words(on_file)]
        for spelling in re.split(r"[/,;|]+", native or ""):
            words = self._words(spelling)
            for i, word in enumerate(words):
                self._put_name(word, "PERSON", True, shown=latin[i] if len(words) == len(latin) else None)

    @staticmethod
    def _words(value: str | None) -> list[str]:
        out = []
        for word in re.split(r"[\s,&()/\[\]\"“”:;]+", " ".join((value or "").split())):
            word = re.sub(r"['’]s$", "", word.strip(".'’-"))
            if len(word) >= 2 and word.lower() not in _NOT_A_NAME and not any(c.isdigit() for c in word):
                out.append(word)
        return out

    def _put_name(self, value: str, kind: str, word: bool, *, shown: str | None = None) -> None:
        # Both ways Unicode writes one letter (composed and not), so a name matches however the keyboard sent it.
        for form in {value, _plain(value), unicodedata.normalize("NFC", value), unicodedata.normalize("NFD", value)}:
            if _lower(form) not in self._names:
                self._names[_lower(form)] = (kind, shown or value, word)
                self._rx = None
        if word and (sound := latin_key(value)):
            self._sounds.add(sound)

    def add_known(self, value: str | None, kind: str) -> None:
        value = (value or "").strip()
        digits = sum(c.isdigit() for c in value)
        if "@" not in value and (not digits or (len(value) < 6 and value.isdigit()) or len(value) < 4):
            return
        if value not in self._known:
            self._known[value] = kind
            self._rx = None

    def add_instrument(self, value: str | None) -> None:
        if value and len(value) > 2:
            self._instruments.add(value)
            self._rx = None

    def _indexes(self) -> tuple:
        if self._rx is None:
            self._rx = (_Index(self._names, plural=True), _Index(self._known), _Index(self._instruments))
        return self._rx

    # ---- masking ----------------------------------------------------------------------------------------------
    def _placeholder(self, kind: str, value: str) -> str:
        key = (kind, value.lower() if kind in ("PERSON", "NAME") else value)
        token = self._token.get(key)
        if token is None:
            token = f"[{kind}_{len(self._real) + 1}]"
            self._token[key] = token
            self._real[token] = value
        return token

    def _wanted(self, kind: str) -> bool:
        return _KIND_CATEGORY.get(kind, "ids") in self.categories

    def mask(self, text: str, *, labelled_only: bool = False) -> str:
        """`labelled_only` for an identifier field, where twelve digits are cut only if they say they are an Aadhaar."""
        text = aadhaar.cut(text or "", labelled_only=labelled_only)
        if not self.enabled or not text:
            return text
        names, known, instruments = self._indexes()
        low = _lower(text)
        taken = bytearray(len(text))
        found: list[tuple[int, int, str, str]] = []

        def free(a: int, b: int) -> bool:
            return not any(taken[a:b])

        def take(a: int, b: int, kind: str | None = None, value: str = "") -> None:
            if a < b and free(a, b):
                taken[a:b] = b"\x01" * (b - a)
                if kind and self._wanted(kind):
                    found.append((a, b, kind, value))

        def sweep(rx: re.Pattern, kind: str | None, group: int | str = 0) -> None:
            for m in rx.finditer(text):
                take(*m.span(group), kind, m.group(group))

        # What goes out as written is claimed first, so nothing inside it is taken for something else.
        sweep(_UUID, None)
        sweep(_EMAIL, "EMAIL")
        sweep(_UPI, "EMAIL")
        for a, b in known.find(text, low):
            take(a, b, self._known.get(text[a:b], "ID"), text[a:b])
        sweep(_WHEN, None)
        sweep(_MASKED_AADHAAR, None)
        for m in _LABELLED.finditer(text):
            value = m.group("v")
            digits = sum(c.isdigit() for c in value)
            year = re.fullmatch(r"(?:19|20)\d\d(?:[ /-](?:(?:19|20)?\d\d))*", value)
            round_figure = value.endswith("000") and not m.group("word")
            if digits >= 4 and not year and not round_figure:
                take(*m.span("v"), "ACCT", value)
        sweep(_MONEY, None)
        for a, b in instruments.find(text, low):
            take(a, b)
        sweep(_GSTIN, "PAN")
        sweep(_PAN, "PAN")
        sweep(_PAN_SPACED, "PAN")
        sweep(_DEMAT, "ACCT")
        for m in _IBAN.finditer(text):
            if _iban(m.group()):
                take(*m.span(), "ACCT", m.group())
        sweep(_NZ_BANK, "ACCT")
        sweep(_SSN, "ID")
        for m in _AADHAAR_GROUPS.finditer(text):
            if not all(g.startswith(("19", "20")) for g in re.split(r"[ -]", m.group())):     # not four-digit years
                take(*m.span(), "AADHAAR", m.group())
        for rx in _PHONES:
            for m in rx.finditer(text):
                if 8 <= sum(c.isdigit() for c in m.group()) <= 15:
                    take(*m.span(), "PHONE", m.group())
        sweep(_SHORT_ACCT, "ACCT")
        sweep(_LONG, "ID")
        if "names" in self.categories:
            self._mask_names(text, names.find(text, low), free, take)
            if self._sounds:
                for m in _INDIC.finditer(text):      # a name on file typed in another script, by its sound (B-632)
                    if free(*m.span()) and indic_key(m.group()) in self._sounds:
                        take(*m.span(), "PERSON", m.group())

        out, at = [], 0
        for a, b, kind, value in sorted(found):
            out.append(text[at:a])
            if kind in ("PERSON", "NAME"):
                out.append(self._placeholder(kind, self._names.get(_lower(value), (kind, value, False))[1]))
            else:
                out.append(self._placeholder(kind, value))
            at = b
        out.append(text[at:])
        return "".join(out)

    def _mask_names(self, text, spans, free, take) -> None:
        for m in _TITLED.finditer(text):          # somebody titled and on no record yet
            for word in re.finditer(r"[^ ]+", m.group(1)):
                if word.group().lower() not in _NOT_A_NAME and word.group().lower() not in self._names:
                    take(m.start(1) + word.start(), m.start(1) + word.end(), "PERSON", word.group())
        hits = [(a, b) for a, b in spans if free(a, b)]
        starts, ends = {a for a, _ in hits}, {b for _, b in hits}
        for a, b in hits:
            said = text[a:b]
            kind, value, word = self._names[_lower(said)]
            if word and (said.lower() in _ALSO_A_WORD or len(said) <= 2):
                if said.lower() != said.upper() and said not in (value, value.upper(), _plain(value)):   # a script with no case has none to read
                    continue
                before = text[:a].rstrip(" \t\"'(")
                opens = not before or before[-1] in ".!?:\n•-"
                beside = a - 1 in ends or b + 1 in starts
                if opens and not beside and text.strip() != said:
                    continue
            take(a, b, kind, said)

    def mask_value(self, value, key: str = ""):
        """A dict, a list or a string: the strings and the keys are masked, a number stays a number."""
        if isinstance(value, str):
            named = _IDENTIFIER_KEY.search(key)
            if "aadhaar" in key.lower():
                value = aadhaar.cut_value(value, key)
            if (self.enabled and named and ("@" in value or any(c.isdigit() for c in value))
                    and "•" not in value and not _TOKEN.fullmatch(value) and not _UUID.fullmatch(value)):
                kind = _KEY_KIND.get(named.group(1).lower(), "ACCT")
                if self._wanted(kind):
                    return self._placeholder(kind, aadhaar.cut_value(value, key))
            return self.mask(value, labelled_only=bool(named))
        if isinstance(value, dict):
            return {(self.mask(k) if isinstance(k, str) else k): self.mask_value(v, str(k)) for k, v in value.items()}
        if isinstance(value, (list, tuple)):
            return [self.mask_value(v, key) for v in value]
        return value

    def mask_messages(self, messages: list[dict]) -> list[dict]:
        """Anthropic-format messages, masked: words, tool inputs and tool results. Ids of tool calls are left."""
        def block(b):
            if not isinstance(b, dict):
                return b
            if b.get("type") == "text":
                return {**b, "text": self.mask(b.get("text", ""))}
            if b.get("type") == "tool_use":
                return {**b, "input": self.mask_value(b.get("input") or {})}
            if b.get("type") == "tool_result":
                return {**b, "content": content(b.get("content"))}
            return b

        def content(c):
            if isinstance(c, list):
                return [block(b) for b in c]
            if not isinstance(c, str):
                return c
            if c.lstrip()[:1] in ("{", "["):
                try:       # a tool's result: read as data, so a figure stays a figure and an escaped name is seen
                    return json.dumps(self.mask_value(json.loads(c)), ensure_ascii=False)
                except ValueError:
                    pass
            return self.mask(c)

        return [{**m, "content": content(m.get("content"))} for m in messages]

    def system(self, system: str) -> str:
        return self.mask(system)

    # ---- putting it back --------------------------------------------------------------------------------------
    def restore(self, text: str, *, pattern: re.Pattern = _TOKEN) -> str:
        if not self._real or not text:
            return text
        return pattern.sub(lambda m: self._real.get(f"[{m.group(1).upper()}_{m.group(2)}]", m.group()), text)

    def restore_value(self, value):
        if isinstance(value, str):
            return self.restore(value, pattern=_TOOL_TOKEN)
        if isinstance(value, dict):
            return {self.restore_value(k): self.restore_value(v) for k, v in value.items()}
        if isinstance(value, list):
            return [self.restore_value(v) for v in value]
        return value

    def restore_blocks(self, blocks: list[dict]) -> list[dict]:
        return [{**b, "text": self.restore(b.get("text", ""))} if b.get("type") == "text"
                else {**b, "input": self.restore_value(b.get("input"))} if b.get("type") == "tool_use" else b
                for b in blocks]


class StreamRestorer:
    """Restores text as it arrives. The end of a piece that may be half a placeholder waits for the rest."""

    def __init__(self, masker: Masker):
        self.masker, self.held = masker, ""

    def feed(self, piece: str) -> str:
        text, self.held = self.held + piece, ""
        at = text.rfind("[")
        if at >= 0 and self.masker.count and _PARTIAL.fullmatch(text[at:]):
            text, self.held = text[:at], text[at:]
        return self.masker.restore(text)

    def flush(self) -> str:
        text, self.held = self.held, ""
        return self.masker.restore(text)


# ---- what one firm has on file ---------------------------------------------------------------------------------
def _sources():
    """(model, column, what it is). A column holding a person's name is masked word by word, an entity's or an account's
    as a whole. A new table that names a person belongs here."""
    from app.models.balance_sheet import BalanceItem  # noqa: F401  (an institution is not a person: not listed)
    from app.models.cash_movement import CashRequest, StandingInstruction
    from app.models.client_file import TrustedContact
    from app.models.crm import CrmContact
    from app.models.data_protection import DataRequest
    from app.models.exits import ClientExit
    from app.models.graph import Account, AccountBeneficiary, Household, LegalEntity, Person
    from app.models.health_cover import HealthPolicy
    from app.models.identity import User
    from app.models.identity_checks import VerificationAttempt
    from app.models.india_agreements import AifCommitment
    from app.models.india_batch_c import MfOrderRecord
    from app.models.india_family import HufRecord, WillStatus
    from app.models.india_money import IndiaCredit, InwardRemittance, PayerException
    from app.models.kyc import KycRecord
    from app.models.kyc_registry import KycFollowUp, KycLookup
    from app.models.money_in import BankLink
    from app.models.onboarding import BeneficialOwner, OnboardingCase, OnboardingParty, TransferRequest
    from app.models.protection import ProtectionPolicy
    from app.models.residency import GuardianshipRecord
    from app.models.txn_register import TxnSubmission

    words = [(Person, "full_name"), (Person, "preferred_name"), (Household, "name"), (CrmContact, "full_name"),
             (OnboardingCase, "prospect_name"), (OnboardingParty, "legal_name"), (OnboardingParty, "father_name"),
             (BeneficialOwner, "legal_name"), (AccountBeneficiary, "beneficiary_name"), (TrustedContact, "name"),
             (KycRecord, "party_name"), (KycLookup, "party_name"), (KycFollowUp, "party_name"),
             (VerificationAttempt, "party_name"), (User, "full_name"), (GuardianshipRecord, "guardian_name"),
             (HufRecord, "karta_name"), (BankLink, "owner_name"), (ClientExit, "executor"), (WillStatus, "executor"),
             (ProtectionPolicy, "nominee"), (InwardRemittance, "remitter_name"), (IndiaCredit, "payer_name"),
             (PayerException, "payer_name"), (AifCommitment, "investor_name"), (DataRequest, "made_by"),
             (DataRequest, "nominee_name")]
    wholes = [(LegalEntity, "name"), (Account, "name"), (StandingInstruction, "payee"), (CashRequest, "payee")]
    known = [(Person, "email", "EMAIL"), (CrmContact, "email", "EMAIL"), (TrustedContact, "email", "EMAIL"),
             (User, "email", "EMAIL"), (CrmContact, "phone", "PHONE"), (TrustedContact, "phone", "PHONE"),
             (CashRequest, "callback_number", "PHONE"), (TransferRequest, "callback_number", "PHONE"),
             (Person, "pan", "PAN"), (LegalEntity, "pan", "PAN"), (Account, "account_number", "ACCT"),
             (ProtectionPolicy, "policy_number", "ACCT"), (HealthPolicy, "policy_number", "ACCT"),
             (MfOrderRecord, "folio", "ACCT"), (TxnSubmission, "folio_or_demat", "ACCT"),
             (OnboardingParty, "id_number", "ID"), (BeneficialOwner, "id_number", "ID"), (KycRecord, "ckyc_number", "ID")]
    return words, wholes, known


async def load(masker: Masker, session: AsyncSession, firm_id) -> Masker:
    """Read the firm's names and identifiers into the masker. Called before every call, so what was just recorded is
    hidden; a placeholder already given stays."""
    if not masker.enabled:
        return masker
    from app.models.graph import Person
    from app.models.portfolio import Instrument

    async def values(model, column):
        return (await session.execute(
            select(getattr(model, column)).where(model.firm_id == firm_id).distinct())).scalars().all()

    words, wholes, known = _sources()
    for model, column in words:
        for value in await values(model, column):
            masker.add_name(value)
    for native, on_file in (await session.execute(select(Person.native_name, Person.full_name).where(
            Person.firm_id == firm_id, Person.native_name.is_not(None)))).all():
        masker.add_native_name(native, on_file)
    for model, column in wholes:
        for value in await values(model, column):
            masker.add_name(value, words=False)
    for model, column, kind in known:
        for value in await values(model, column):
            masker.add_known(value, kind)
    for value in await values(Instrument, "name"):
        masker.add_instrument(value)
    return masker


async def for_firm(session: AsyncSession, firm, masker: Masker | None = None) -> Masker:
    """The masker the firm's policy asks for, with its names read. Pass one back in to keep its placeholders."""
    from app.core.foundation import policy

    pol = policy(firm)
    if masker is None:
        masker = Masker(pol.get("pii_categories"), enabled=bool(pol["pii_redaction"]))
    return await load(masker, session, firm.id)

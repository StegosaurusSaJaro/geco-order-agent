from dataclasses import dataclass
from datetime import date
from difflib import SequenceMatcher
import re
from typing import Literal

from pydantic import BaseModel, Field, field_validator

from geco_bot.db import Database
from geco_bot.team import agents, answers, changes, lookups, snapshot, topics

MAX_ASKS = 3
MAX_FOLLOW_UPS = 3
MAX_LINKS = 2
MAX_RECENT = 6
MAX_REPLY_ECHO = 200
MAX_CHOICES = 4
MAX_SPLIT = 3
MAX_EVENT_NAMES = 5
MAX_QUESTION_CHARS = 200
READ_LIMITS = {"question": MAX_QUESTION_CHARS, "event_names": MAX_EVENT_NAMES, "change_requests": changes.MAX_CARDS_PER_REPLY}
MIN_CLOSE_CHARS = 4
MIN_WORD_CHARS = 3
MIN_ACCOUNT_WORD_CHARS = 4
MAX_TALK_CHARS = 200
CLOSE_RATIO = 0.8
SKIP_WORDS = frozenset({"the", "and", "of", "for", "with", "co", "ltd", "inc", "pack", "large", "small"})
NUMBER_WORDS = frozenset(
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen twenty thirty forty fifty sixty seventy eighty ninety hundred thousand million billion dozen".split()
)
TALK_FALLBACK = "Happy to help. What would you like to look up?"
NOT_IN_RECORDS = "I don't have that in our records."
EXAMPLE_TOPICS = ("low_stock", "open_questions", "brief_today")
NO_ANSWER_KEYS = ("cannot_help",)
LOOKUP_WORDS = {"product": "that product", "account": "that Account", "sales": "those sales figures", "product_ranking": "that product ranking"}
KEEP_EMPTY = {"product": ("sku", "category"), "account": ("account",), "category": ("category",)}
GROUPS = {"sku": "product", "account": "account", "category": "category"}
BUSINESS_STEMS = ("stock", "order", "sale", "price", "cost", "deliver", "offer", "supplier", "customer", "buyer", "account", "product", "payment", "paid", "invoice", "open", "close", "busy", "busier", "busiest")
UNCLEAR_PART = "I could not tell what to look up for another part of your question. Please ask it again on its own."
CUT_OFF = "I answered the first three parts. Please ask the rest again."
NOUNS = {"sku": "product", "account": "Account", "category": "category"}
ASK_FIELDS = (("sku", ("product", "sales")), ("account", ("account", "product", "sales")), ("category", ("sales",)))
REQUIRED_FIELD = {"product": "sku", "account": "account"}
TOPIC_HELP = dict(
    brief_today="a brief, summary or overview of today, or what to do first",
    open_questions="questions Buyers asked that wait for Staff, the inbox",
    held_orders="orders held for review and why",
    low_stock="products under their minimum stock",
    quiet_accounts="Accounts that stopped ordering or have not ordered for a while",
    supplier_orders="supplier orders waiting for approval or on the way",
    offers="saved Offers",
    events="when an Event or holiday is, and which ones are coming",
    signups="sign-ups waiting for approval",
    flagged_messages="flagged messages",
    unknown_words="words the bot did not understand",
    answers_to_confirm="saved answers waiting to be confirmed",
    account_list="how many Accounts we have and who they are",
    recent_orders="the latest orders from all Accounts",
    what_i_can_do="what you can help with",
)
CHANGE_RULE_PREFIXES = ("- You never change", "- Use `answer` = `change`", "  - `stock`", "  - `minimum_stock`", "  - `event`:", "  - `follow_ups`", "  - `supplier_order_arrived`", "- Copy only what Staff", "- Prices, tiers")
NAMES_SQL = (
    "select sku, name, category, aliases from products where active order by sku",
    "select name from customers order by name",
    "select name from events order by starts_on",
    "select distinct supplier from supplier_orders where supplier is not null order by 1",
)
QUOTED = re.compile(r'"[^"]*"')
FIGURE = re.compile(r"\d[\d,.]*")
WORD = re.compile(r"\w+")
SENTENCE_BREAK = re.compile(r"(:|\s[-\u2013\u2014])\s")


class ChatRead(BaseModel):
    answer: Literal["records", "talk", "not_in_records", "event_stock", "prepare", "why_amount", "offer_recipients", "progress", "change", "point_to_button", "ask_what_meant"]
    asks: list[lookups.Ask] = Field(default_factory=list)
    talk: str | None = None
    question: str | None = Field(default=None, max_length=MAX_QUESTION_CHARS)
    event_names: list[str] = Field(default_factory=list, max_length=MAX_EVENT_NAMES)
    sku: str | None = None
    button: Literal["Do all", "Approve", "Reject"] | None = None
    change_requests: list[changes.ChangeProposal] = Field(default_factory=list, max_length=changes.MAX_CARDS_PER_REPLY)

    @field_validator("question", "event_names", "change_requests", mode="before")
    @classmethod
    def _cut_down(cls, value, info):
        return value[: READ_LIMITS[info.field_name]] if isinstance(value, (str, list)) else value


@dataclass(frozen=True)
class Names:
    products: tuple[dict, ...]
    accounts: tuple[str, ...]
    events: tuple[str, ...]
    suppliers: tuple[str, ...]

    @property
    def categories(self) -> tuple[str, ...]:
        return tuple(sorted({p["category"] for p in self.products}))


def load_names(source) -> Names:
    products, accounts, events, suppliers = (snapshot._query(source, sql) for sql in NAMES_SQL)
    return Names(tuple(products), tuple(r["name"] for r in accounts), tuple(r["name"] for r in events), tuple(r["supplier"] for r in suppliers))


def _instructions() -> str:
    text = (agents.INSTRUCTIONS_DIR / "chat.md").read_text(encoding="utf-8").strip()
    changes_rules = "\n".join(line for line in agents.INSTRUCTIONS["operations"].split("\n") if line.startswith(CHANGE_RULE_PREFIXES))
    topic_lines = "\n".join(f"  - {key}: {words}" for key, words in TOPIC_HELP.items())
    return text.replace("{topics}", topic_lines).replace("{changes}", changes_rules)


INSTRUCTIONS = _instructions()


def _name_lines(names: Names) -> str:
    clean = agents.sanitize_prompt_name
    products = "\n".join(f"- {clean(p['sku'])} | {clean(p['name'])} | {clean(p['category'])}" for p in names.products)
    return "\n".join(
        ["Products:", products, "Accounts:", *(f"- {clean(a)}" for a in names.accounts), "Events:", *(f"- {clean(e)}" for e in names.events), "Suppliers:", *(f"- {clean(s)}" for s in names.suppliers)]
    )


def _echo(reply: str) -> str:
    return FIGURE.sub("#", QUOTED.sub('"..."', agents.sanitize_prompt_name(reply)))[:MAX_REPLY_ECHO]


def _history(data, goal: dict) -> str:
    lines = []
    for msg in data.recent_messages[-MAX_RECENT:]:
        if msg.get("id") == goal.get("id"):
            continue
        if msg.get("staff_text"):
            lines.append(f"- Staff: {agents.sanitize_prompt_name(msg['staff_text'])}")
        if msg.get("reply"):
            lines.append(f"- Reply: {_echo(msg['reply'])}")
    return "\n".join(lines) or "none"


def build_prompt(db: Database, goal: dict, as_of: date, data) -> str:
    names = data.names if data.names is not None else load_names(db)
    message = agents.sanitize_prompt_name(goal.get("staff_text") or "")
    return f"Date: {as_of.isoformat()} ({as_of:%A})\n{_name_lines(names)}\n\nRecent messages, oldest first:\n{_history(data, goal)}\n\nStaff message: {message}"


def read_message(db: Database, goal: dict, as_of: date, data) -> ChatRead:
    return agents.invoke_with_fallback("operations", INSTRUCTIONS, build_prompt(db, goal, as_of, data), ChatRead, validate=ChatRead.model_validate)


def _items(names: Names, field: str) -> list[tuple[str, str, list[str]]]:
    if field == "sku":
        return [(p["sku"], p["name"], [p["name"], *p["aliases"], p["sku"]]) for p in names.products]
    if field == "account":
        return [(a, a, [a]) for a in names.accounts]
    return [(c, c.replace("_", " "), [c.replace("_", " ")]) for c in names.categories]


def _words(term: str) -> list[str]:
    return lookups.NORMALISE(term).split()


def _grams(term: str) -> set[str]:
    words = _words(term)
    return {" ".join(words[i:j]) for i in range(len(words)) for j in range(i + 2, len(words) + 1) if not set(words[i:j]) <= SKIP_WORDS}


def _named(text: str, items: list[tuple[str, str, list[str]]], *, parts: bool = True) -> list[str]:
    owners: dict[str, set[str]] = {}
    for key, _, terms in items:
        for term in terms:
            for gram in {" ".join(_words(term)), *(_grams(term) if parts else ())}:
                owners.setdefault(gram, set()).add(key)
    padded = f" {lookups.NORMALISE(text)} "
    first: dict[str, int] = {}
    for gram, keys in owners.items():
        at = padded.find(f" {gram} ") if gram and len(keys) == 1 else -1
        if at >= 0:
            key = next(iter(keys))
            first[key] = min(at, first.get(key, at))
    return sorted(first, key=first.get)


def _resolve(items: list[tuple[str, str, list[str]]], value: str | None) -> str | None:
    wanted = lookups.NORMALISE(value)
    return next((key for key, label, _ in items if wanted and wanted in (lookups.NORMALISE(key), lookups.NORMALISE(label))), None)


def _close(text: str, terms: list[str]) -> bool:
    heard = [w for w in _words(text) if len(w) >= MIN_CLOSE_CHARS]
    return any(SequenceMatcher(None, h, w).ratio() >= CLOSE_RATIO for term in terms for w in _words(term) for h in heard)


def _shares_word(text: str, terms: list[str]) -> bool:
    heard = set(_words(text))
    return any(len(w) >= MIN_WORD_CHARS and w in heard for term in terms for w in _words(term))


def _carried(out: list[lookups.Ask | str], field: str, items: list[tuple[str, str, list[str]]]) -> set[str]:
    return {key for ask in out if isinstance(ask, lookups.Ask) and (key := _resolve(items, getattr(ask, field)))}


def _capitalised_account(text: str, items: list[tuple[str, str, list[str]]], product_words: set[str]) -> list[str]:
    text = SENTENCE_BREAK.sub(". ", text)
    rest = [m.group() for m in WORD.finditer(text)][1:]
    if 2 * sum(w[0].islower() for w in rest) < len(rest):
        return []
    owners: dict[str, set[str]] = {}
    for key, _, terms in items:
        for term in terms:
            for word in _words(term):
                owners.setdefault(word, set()).add(key)
    found: list[str] = []
    for match in WORD.finditer(text):
        word, before = match.group(), text[: match.start()].rstrip()
        if not before or before[-1] in ".!?" or not word[0].isupper() or word.isupper() or len(word) < MIN_ACCOUNT_WORD_CHARS:
            continue
        keys = set() if lookups.NORMALISE(word) in product_words else owners.get(lookups.NORMALISE(word), set())
        if len(keys) == 1 and not keys & set(found):
            found.append(next(iter(keys)))
    return found


def _complete(asked: list[lookups.Ask], text: str, recent: str, names: Names) -> list[lookups.Ask | str]:
    out: list[lookups.Ask | str] = list(asked)
    for field, kinds in ASK_FIELDS:
        items = _items(names, field)
        labels = {key: label for key, label, _ in items}
        terms = {key: found for key, _, found in items}
        parts = field != "category"
        here, before = _named(text, items, parts=parts), set(_named(recent, items, parts=parts))
        for index, ask in enumerate(out):
            key = _resolve(items, getattr(ask, field)) if isinstance(ask, lookups.Ask) and ask.about in kinds else None
            if key is None or key in here:
                continue
            others = [k for k in here if k != key]
            if len(others) == 1:
                out[index] = ask.model_copy(update={field: others[0]})
            elif _shares_word(text, terms[key]) or _close(text, terms[key]) or key in before:
                continue
            else:
                out[index] = f"Which {NOUNS[field]} do you mean?"
        if field == "account" and not here:
            products = _items(names, "sku")
            product_words = {w for key, _, terms in products if key in _named(text, products) for term in terms for w in _words(term)}
            here = _capitalised_account(text, items, product_words)
        carried = _carried(out, field, items)
        left = [k for k in here if k not in carried]
        empty = [i for i, ask in enumerate(out) if isinstance(ask, lookups.Ask) and ask.about in kinds and not (getattr(ask, field) or "").strip()]
        if not left:
            continue
        if len(left) == 1:
            for index in empty:
                if field not in KEEP_EMPTY.get(out[index].group_by, ()):
                    out[index] = out[index].model_copy(update={field: left[0]})
        elif len(left) > MAX_SPLIT:
            for index in empty:
                out[index] = f"Which {NOUNS[field]} do you mean: {', '.join(labels[k] for k in left[:MAX_CHOICES])}?"
        else:
            for index in reversed(empty):
                ask = out[index]
                group = "total" if ask.group_by == GROUPS[field] else ask.group_by
                out[index : index + 1] = [ask.model_copy(update={field: key, "group_by": group}) for key in left]
        out = [ask for i, ask in enumerate(out) if not isinstance(ask, lookups.Ask) or ask not in out[:i]]
    return out


def _answerable(ask: lookups.Ask | str) -> bool:
    if isinstance(ask, str):
        return True
    if ask.about == "topic":
        return ask.topic in lookups.TOPIC_NAMES
    field = REQUIRED_FIELD.get(ask.about)
    return field is None or bool((getattr(ask, field) or "").strip())


def _lookup(db: Database, ask: lookups.Ask | str, as_of: date) -> topics.LookupAnswer:
    if isinstance(ask, str):
        return topics.LookupAnswer(ask, [], [])
    try:
        return topics.answer_topic(db, ask.topic, as_of) if ask.about == "topic" else lookups.answer(db, ask, as_of)
    except Exception:
        what = ask.topic.replace("_", " ") if ask.about == "topic" else LOOKUP_WORDS.get(ask.about, "that")
        return topics.LookupAnswer(f"I could not look up {what} just now.", [], [])


def records_view(parts: list[topics.LookupAnswer]) -> dict:
    links = list(dict.fromkeys(link for part in parts for link in part.links))[:MAX_LINKS]
    follow_ups = list(dict.fromkeys(q for part in parts for q in part.follow_ups))[:MAX_FOLLOW_UPS]
    return {**answers.empty_advice_view(), "key": "records", "links": answers.clean_page_links(links), "follow_ups": follow_ups}


def answer_asks(db: Database, read: ChatRead, as_of: date, staff_text: str, *, names: Names | None = None, recent: str = "") -> tuple[str, dict] | None:
    completed = _complete(list(read.asks), staff_text, recent, names if names is not None else load_names(db))
    kept = completed[:MAX_ASKS]
    ready = [ask for ask in kept if _answerable(ask)]
    if not ready:
        return None
    parts = [_lookup(db, ask, as_of) for ask in ready]
    notes = [CUT_OFF] if len(completed) > MAX_ASKS else [UNCLEAR_PART] if len(ready) < len(kept) else []
    return "\n\n".join([part.text for part in parts] + notes), records_view(parts)


def mentions_a_name(text: str, names: Names) -> bool:
    groups = [_items(names, "sku"), _items(names, "account"), _items(names, "category"), [(e, e, [e]) for e in names.events], [(s, s, [s]) for s in names.suppliers]]
    return any(_named(text, items) for items in groups)


def _plain(words: str, names: Names | None, *, business: bool) -> bool:
    tokens = _words(words)
    return bool(tokens) and not re.search(r"\d", words) and not NUMBER_WORDS & set(tokens) and not (names and mentions_a_name(words, names)) and not (business and any(t.startswith(BUSINESS_STEMS) for t in tokens))


def talk_reply(read: ChatRead, names: Names) -> tuple[str, dict]:
    words = agents.sanitize_prompt_name(read.talk) if read.talk else ""
    return (words if len(words) <= MAX_TALK_CHARS and _plain(words, names, business=True) else TALK_FALLBACK), {**answers.empty_advice_view(), "key": "talk", "links": [], "follow_ups": []}


def question_reply(read: ChatRead, names: Names | None = None) -> tuple[str, dict]:
    question = agents.sanitize_prompt_name(read.question) if read.question else ""
    if not _plain(question, names, business=False):
        return answers.ask_what_meant()
    return question[:MAX_REPLY_ECHO], {**answers.empty_advice_view(), "key": "ask_what_meant", "links": [], "follow_ups": []}


def not_in_records_reply() -> tuple[str, dict]:
    examples = [topics.QUESTIONS[key] for key in EXAMPLE_TOPICS]
    return f"{NOT_IN_RECORDS} Try asking: {'; '.join(examples)}", {**answers.empty_advice_view(), "key": "not_in_records", "links": [], "follow_ups": examples}

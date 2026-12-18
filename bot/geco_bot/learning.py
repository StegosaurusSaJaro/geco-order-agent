import re
import unicodedata
from decimal import Decimal

NO_MATCH = "NO_MATCH"
MAX_SUGGESTIONS = 3
MAX_QUESTIONS = 3
WORD_LOG_RETENTION_DAYS = 90
MAX_WORD_LENGTH = 120
MAX_LISTED_WORDS = 10
MAX_PO_LENGTH = 60
NUL = "\x00"
CONTROL_CATEGORY = "Cc"
MIN_LOGGED_QUANTITY = Decimal("0.01")
MAX_LOGGED_QUANTITY = Decimal("99999999.99")
WORD_CALLBACK = "word"
NONE_CHOICE = "none"
NONE_LABEL = "None of these"
LEAVE_OUT_LABEL = "Leave it out"
TEACHABLE_KIND = "did_you_mean"
MAX_LOG_ID_DIGITS = 18
UNCLEAR_WORD_TEXT = 'Sorry, I don\'t quite get "{word}". Could you say it a bit more clearly?'
LEFT_OUT_REPLY = "Okay, I left it out of your order. Our team will look at it."
UNAVAILABLE_REPLY = "Sorry, that product isn't available, so I didn't add it."
NEW_DRAFT_NOTE = "You had no open draft, so I started a new one."
SMALL_WORDS = frozenset(
    "a an and any are as at but by for from i in is it its me my of on one or our please some that the them this "
    "those these to we with you your same more another extra less two three four five six seven eight nine ten eleven twelve half".split()
)
PACK_WORDS = frozenset(
    "pack bag sack case carton ctn box tray bottle btl dozen piece pc pcs kg kilo kilos kilogram g gram l litre liter "
    "ml oz part".split()
)
DESCRIBING_WORDS = frozenset("ground plain fresh full fat low mix latte whole sliced powder".split())
MIN_FUZZY_LENGTH = 4
LONG_WORD_LENGTH = 8
SHORT_WORD_EDITS = 1
LONG_WORD_EDITS = 2
MIN_PREFIX_LENGTH = 5
UNPROMOTED_KINDS = frozenset({"different_product", "unclear"})
POSSESSIVE = re.compile(r"['\u2019]s\b")
WORD_SPLIT = re.compile(r"[^a-z0-9]+")
MIN_STEMMED_LENGTH = 3
QUESTION_KIND_MAP = {
    "did_you_mean": "did_you_mean",
    "not_sold": "not_sold",
    "which_one": "general_word",
    "none": "general_word",
}


def clean_text(text: str | None) -> str:
    kept = (c for c in text or "" if c.isspace() or unicodedata.category(c) != CONTROL_CATEGORY)
    return " ".join("".join(kept).split())


def capped_text(text: str | None) -> str:
    return clean_text(text)[:MAX_WORD_LENGTH].strip()


def capped_po_number(text: str | None) -> str | None:
    return clean_text(text)[:MAX_PO_LENGTH].strip() or None


def without_nul(text: str | None) -> str | None:
    return None if text is None else text.replace(NUL, "")


def unique_skus(skus) -> list[str]:
    return list(dict.fromkeys(skus))


def listed_words(words: list[str]) -> str:
    words = unique_skus(words)
    shown = ", ".join(words[:MAX_LISTED_WORDS])
    hidden = len(words) - MAX_LISTED_WORDS
    return f"{shown} and {hidden} more" if hidden > 0 else shown


def normalize_word(word: str) -> str:
    return " ".join((word or "").lower().split())


def word_log_question_kind(question: str) -> str | None:
    return QUESTION_KIND_MAP.get(question)


def known_words_text(
    known_words: dict[str, str] | None,
    catalog_by_sku: dict[str, dict] | None = None,
) -> str:
    if not known_words:
        return ""
    cleaned = {}
    for word, sku in known_words.items():
        clean_word = normalize_word(clean_text(word))
        clean_sku = " ".join((sku or "").split())
        if not clean_word or not clean_sku:
            continue
        if catalog_by_sku is not None and clean_sku not in catalog_by_sku:
            continue
        cleaned[clean_word] = clean_sku
    if not cleaned:
        return ""
    rows = [f"- {word} -> {sku}" for word, sku in sorted(cleaned.items())]
    return "Known words for this account (match these to the given SKU):\n" + "\n".join(rows)


def word_tokens(text: str | None) -> list[str]:
    plain = POSSESSIVE.sub("", unicodedata.normalize("NFKD", (text or "").lower()))
    return [t for t in WORD_SPLIT.split("".join(c for c in plain if not unicodedata.combining(c))) if t]


def stem_word(word: str) -> str:
    if len(word) > MIN_STEMMED_LENGTH + 1 and word.endswith("ies"):
        return word[:-3] + "y"
    if len(word) > MIN_STEMMED_LENGTH and word.endswith("s") and not word.endswith("ss"):
        return word[:-1]
    return word


def edit_distance(a: str, b: str) -> int:
    previous = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        current = [i]
        for j, cb in enumerate(b, 1):
            current.append(min(previous[j] + 1, current[j - 1] + 1, previous[j - 1] + (ca != cb)))
        previous = current
    return previous[-1]


def one_slip_apart(a: str, b: str) -> bool:
    if len(a) == len(b):
        diff = [i for i in range(len(a)) if a[i] != b[i]]
        return len(diff) == 2 and diff[1] == diff[0] + 1 and a[diff[0]] == b[diff[1]] and a[diff[1]] == b[diff[0]]
    short, long = sorted((a, b), key=len)
    return len(long) - len(short) == 1 and any(long[:i] + long[i + 1 :] == short for i in range(len(long)))


def spelled_like(stem: str, own: frozenset[str], catalog_words: frozenset[str]) -> bool:
    if stem in own:
        return True
    if len(stem) < MIN_FUZZY_LENGTH or stem in catalog_words:
        return False
    if len(stem) >= LONG_WORD_LENGTH:
        return any(edit_distance(stem, word) <= LONG_WORD_EDITS for word in own)
    return any(
        one_slip_apart(stem, word) or (len(stem) >= MIN_PREFIX_LENGTH and word.startswith(stem))
        for word in own
    )


def product_stems(product: dict) -> frozenset[str]:
    stems = set()
    texts = [product.get("name"), *(product.get("aliases") or []), product.get("unit_name"), product.get("category")]
    for text in texts:
        tokens = word_tokens(text)
        stems.update(stem_word(t) for t in tokens)
        stems.update(stem_word(a + b) for a, b in zip(tokens, tokens[1:]))
    stems.update(stem_word(t) for t in word_tokens(re.sub(r"\d+", " ", product.get("unit_code") or "")))
    return frozenset(stems)


def catalog_stems(catalog_by_sku: dict[str, dict]) -> frozenset[str]:
    return frozenset().union(*(product_stems(product) for product in catalog_by_sku.values()))


def learned_stems(known_words: dict[str, str] | None, sku: str) -> frozenset[str]:
    return frozenset(
        stem_word(t) for word, word_sku in (known_words or {}).items() if word_sku == sku for t in word_tokens(word)
    )


def fails_word_check(
    line,
    known_words: dict[str, str] | None,
    catalog_by_sku: dict[str, dict],
) -> bool:
    own = product_stems(catalog_by_sku[line.sku]) | learned_stems(known_words, line.sku)
    catalog_words = catalog_stems(catalog_by_sku)
    skipped = SMALL_WORDS | PACK_WORDS | DESCRIBING_WORDS
    text = getattr(line, "product_words", "") or line.raw_text
    content = [
        stem_word(token)
        for token in word_tokens(text)
        if not any(c.isdigit() for c in token) and token not in skipped and stem_word(token) not in skipped
    ]
    matched = [spelled_like(stem, own, catalog_words) for stem in content]
    return not matched or not all(matched)


def resolve_line(
    line,
    known_words: dict[str, str] | None = None,
    catalog_by_sku: dict[str, dict] | None = None,
    draft_skus: frozenset[str] | None = None,
):
    promoted = False
    if (
        catalog_by_sku
        and line.sku in catalog_by_sku
        and line.question == "none"
        and getattr(line, "difference_kind", None) not in UNPROMOTED_KINDS
        and fails_word_check(line, known_words, catalog_by_sku)
    ):
        line = line.model_copy(update={"question": "did_you_mean"})
        promoted = True
    updates = {}
    if getattr(line, "difference_kind", None) == "different_product" and line.question != "which_one":
        updates["sku"] = NO_MATCH
        updates["question"] = "not_sold"
    elif line.question == "which_one" and line.sku != NO_MATCH:
        updates["sku"] = NO_MATCH
    elif line.question == "did_you_mean" and line.sku != NO_MATCH and draft_skus and line.sku in draft_skus and not promoted:
        updates["question"] = "none"
        updates["suggestions"] = []
    elif line.question == "did_you_mean" and line.sku != NO_MATCH:
        others = [sku for sku in line.suggestions if sku != line.sku]
        updates["sku"] = NO_MATCH
        updates["suggestions"] = unique_skus([line.sku, *others])[:MAX_SUGGESTIONS]
    elif getattr(line, "difference_kind", None) == "unclear" and line.question not in ("which_one", "did_you_mean"):
        updates["sku"] = NO_MATCH
        updates["question"] = "none"
        updates["suggestions"] = []
    elif line.question == "not_sold" and line.sku != NO_MATCH:
        updates["sku"] = NO_MATCH

    effective_sku = updates.get("sku", line.sku)
    if effective_sku == NO_MATCH and known_words:
        normalized = {normalize_word(word): sku for word, sku in known_words.items()}
        matched_word = normalize_word(getattr(line, "product_words", ""))
        matched_sku = normalized.get(matched_word)
        if matched_sku and (catalog_by_sku is None or matched_sku in catalog_by_sku):
            updates["sku"] = matched_sku
            updates["question"] = "none"
            updates["suggestions"] = []
            if catalog_by_sku is not None:
                updates["unit"] = catalog_by_sku[matched_sku]["unit_code"]

    return line.model_copy(update=updates) if updates else line


def resolve_output(
    output,
    known_words: dict[str, str] | None = None,
    catalog_by_sku: dict[str, dict] | None = None,
    draft_skus: frozenset[str] | None = None,
):
    if not output.lines:
        return output
    resolved = [
        resolve_line(line, known_words=known_words, catalog_by_sku=catalog_by_sku, draft_skus=draft_skus)
        for line in output.lines
    ]
    return output.model_copy(update={"lines": resolved})


def unmatched_suggestions(lines, catalog_by_sku: dict[str, dict] | None = None) -> list[dict]:
    items = []
    for line in lines:
        if line.sku != NO_MATCH:
            continue
        kind = word_log_question_kind(getattr(line, "question", "none"))
        if kind is None:
            continue
        suggestions = unique_skus(
            sku
            for sku in getattr(line, "suggestions", [])
            if catalog_by_sku is None or sku in catalog_by_sku
        )[:MAX_SUGGESTIONS]
        items.append(
            {
                "word": getattr(line, "product_words", "") or line.raw_text,
                "raw_text": line.raw_text,
                "quantity": line.quantity if line.quantity > 0 else None,
                "question_kind": kind,
                "offered_skus": suggestions,
                "closest_product": getattr(line, "closest_product", None),
                "difference": getattr(line, "difference", ""),
                "customer_wants": getattr(line, "customer_wants", ""),
            }
        )
    return items


def unknown_item(line, catalog_by_sku: dict[str, dict]) -> dict | None:
    for item in unmatched_suggestions([line], catalog_by_sku):
        word = capped_text(item["word"]) or capped_text(item["raw_text"])
        if word:
            quantity = _logged_quantity(item["quantity"])
            return {**item, "word": word, "quantity": quantity, "buyer_unit": line.buyer_unit}
    return None


def _logged_quantity(quantity: float | None) -> Decimal | None:
    if quantity is None:
        return None
    value = Decimal(str(quantity))
    if value.is_finite() and MIN_LOGGED_QUANTITY <= value <= MAX_LOGGED_QUANTITY:
        return value
    return None


def question_text(question_kind: str, word: str, names: list[str]) -> str:
    if question_kind == "not_sold":
        offer = f" Would you like {' or '.join(names)} instead?" if names else ""
        return f"We don't have {word}.{offer}"
    if not names:
        return UNCLEAR_WORD_TEXT.format(word=word)
    ask = "Which one?" if question_kind == "general_word" else "Did you mean\u2026?"
    return f'You asked for "{word}". {ask}'


def rest_text(words: list[str]) -> str:
    return "Also not included: " + listed_words(words)


def choice_data(log_id: int, choice: str) -> str:
    return f"{WORD_CALLBACK}:{log_id}:{choice}"


def readable_log_id(text: str) -> bool:
    return text.isascii() and text.isdigit() and len(text) <= MAX_LOG_ID_DIGITS


def amount_question(product: dict) -> str:
    return (
        f"I haven't added it yet. We sell {product['name']} by the {product['unit_name']}."
        " How many do you need?"
    )

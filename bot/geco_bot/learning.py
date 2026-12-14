import re
import unicodedata
from decimal import Decimal

NO_MATCH = "NO_MATCH"
MAX_SUGGESTIONS = 3
MAX_QUESTIONS = 3
WORD_LOG_RETENTION_DAYS = 90
MAX_WORD_LENGTH = 120
MAX_LISTED_WORDS = 10
NUL = "\x00"
CONTROL_CATEGORY = "Cc"
MIN_LOGGED_QUANTITY = Decimal("0.01")
MAX_LOGGED_QUANTITY = Decimal("99999999.99")
WORD_CALLBACK = "word"
NONE_CHOICE = "none"
NONE_LABEL = "None of these"
TEACHABLE_KIND = "did_you_mean"
HANDLED_OUTCOME = "handled"
WORD_ANSWERED = "This question was already answered."
QUESTION_KIND_MAP = {
    "did_you_mean": "did_you_mean",
    "not_sold": "not_sold",
    "which_one": "general_word",
    "none": "general_word",
}
PACKAGING_WORDS = {
    "bottle": "bottle",
    "bottles": "bottle",
    "btl": "bottle",
    "btls": "bottle",
    "bote": "bottle",
    "carton": "carton",
    "cartons": "carton",
    "ctn": "carton",
    "ctns": "carton",
    "bag": "bag",
    "bags": "bag",
    "sack": "sack",
    "sacks": "sack",
    "sako": "sack",
    "tray": "tray",
    "trays": "tray",
    "pack": "pack",
    "packs": "pack",
    "pk": "pack",
    "case": "case",
    "cases": "case",
    "box": "box",
    "boxes": "box",
    "kahon": "box",
    "pc": "piece",
    "pcs": "piece",
    "piece": "piece",
    "pieces": "piece",
}
MEASURE_UNITS = {
    "kg": "kg", "kgs": "kg", "kilo": "kg", "kilos": "kg", "kilong": "kg", "kilogram": "kg", "kilograms": "kg",
    "g": "g", "gram": "g", "grams": "g", "gramo": "g",
    "lb": "lb", "lbs": "lb", "pound": "lb", "pounds": "lb",
    "l": "l", "liter": "l", "liters": "l", "litre": "l", "litres": "l", "ltr": "l", "litro": "l", "litrong": "l",
    "ml": "ml",
    "dozen": "dozen", "dozens": "dozen", "doz": "dozen", "dosena": "dozen", "dosenang": "dozen",
}
MEASURE_PHRASE = re.compile(
    r"(?<![a-z0-9.])(\d+(?:\.\d+)?)?\s*("
    + "|".join(sorted(MEASURE_UNITS, key=len, reverse=True))
    + r")(?![a-z0-9])"
)
WORD_PATTERN = re.compile(r"[a-z0-9]+")
LEADING_QUANTITY_WORD = re.compile(r"\d+([a-z]+)")


def clean_text(text: str | None) -> str:
    kept = (c for c in text or "" if c.isspace() or unicodedata.category(c) != CONTROL_CATEGORY)
    return " ".join("".join(kept).split())


def capped_text(text: str | None) -> str:
    return clean_text(text)[:MAX_WORD_LENGTH].strip()


def listed_words(words: list[str]) -> str:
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


def _split_words(text: str) -> list[str]:
    return WORD_PATTERN.findall((text or "").lower())


def _product_packaging_kind(product: dict) -> str | None:
    for word in _split_words(product.get("unit_name", "")):
        if word in PACKAGING_WORDS:
            return PACKAGING_WORDS[word]
    return None


def _measures(text: str) -> list[tuple[int, int, Decimal | None, str]]:
    return [
        (m.start(), m.end(), Decimal(m.group(1)) if m.group(1) else None, MEASURE_UNITS[m.group(2)])
        for m in MEASURE_PHRASE.finditer(text)
    ]


def _sizes(*texts: str) -> set[tuple[Decimal, str]]:
    return {
        (amount, unit)
        for text in texts
        for _, _, amount, unit in _measures((text or "").lower())
        if amount is not None
    }


def _buyer_named_different_measure(
    raw_text: str,
    known_word: str,
    product_words: str,
    product: dict,
    quantity: float,
) -> bool:
    text = (raw_text or "").lower()
    word_starts = []
    for words in (known_word, product_words):
        key = normalize_word(words)
        if key:
            pattern = rf"(?<![a-z0-9]){re.escape(key)}(?![a-z0-9])"
            word_starts.extend(m.start() for m in re.finditer(pattern, text))
            text = re.sub(pattern, lambda m: " " * len(m.group()), text)
    word_start = min(word_starts, default=len(text))
    pack_sizes = _sizes(product.get("unit_name", ""))
    item_sizes = pack_sizes | _sizes(product.get("name", ""), *(product.get("aliases") or ()))
    packs = Decimal(str(quantity))
    pack_units = {own_unit for _, own_unit in pack_sizes}
    for start, end, amount, unit in _measures(text):
        if amount is None:
            return True
        names_count = re.search(r"\d", text[:start] + text[end:]) is not None
        is_label = start > word_start or bool(text[:start].strip())
        if is_label and (names_count or unit not in pack_units):
            if (amount, unit) not in item_sizes:
                return True
        elif not any(unit == own_unit and amount == packs * size for size, own_unit in pack_sizes):
            return True
    return False


def _buyer_named_different_unit(
    raw_text: str,
    known_word: str,
    product_words: str,
    product: dict,
    quantity: float,
) -> bool:
    if _buyer_named_different_measure(raw_text, known_word, product_words, product, quantity):
        return True
    own_kind = _product_packaging_kind(product)
    excluded = set(_split_words(known_word))
    excluded.update(_split_words(product_words))
    excluded.update(_split_words(product.get("name", "")))
    for alias in product.get("aliases") or ():
        excluded.update(_split_words(alias))
    remaining = []
    for index, word in enumerate(_split_words(raw_text)):
        match = LEADING_QUANTITY_WORD.fullmatch(word)
        if match:
            if index == 0:
                candidate = match.group(1)
                if candidate not in excluded:
                    remaining.append(candidate)
            continue
        if word not in excluded:
            remaining.append(word)
    if own_kind is None:
        return False
    return any(
        word in PACKAGING_WORDS and PACKAGING_WORDS[word] != own_kind
        for word in remaining
    )


def resolve_line(
    line,
    known_words: dict[str, str] | None = None,
    catalog_by_sku: dict[str, dict] | None = None,
):
    updates = {}
    if getattr(line, "difference_kind", None) == "different_product" and line.question != "which_one":
        updates["sku"] = NO_MATCH
        updates["question"] = "not_sold"
    elif line.question == "which_one" and line.sku != NO_MATCH:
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
                product = catalog_by_sku[matched_sku]
                if _buyer_named_different_unit(
                    getattr(line, "raw_text", ""),
                    matched_word,
                    getattr(line, "product_words", ""),
                    product,
                    line.quantity,
                ):
                    updates["unit"] = NO_MATCH
                else:
                    updates["unit"] = product["unit_code"]

    return line.model_copy(update=updates) if updates else line


def resolve_output(
    output,
    known_words: dict[str, str] | None = None,
    catalog_by_sku: dict[str, dict] | None = None,
):
    if not output.lines:
        return output
    resolved = [resolve_line(line, known_words=known_words, catalog_by_sku=catalog_by_sku) for line in output.lines]
    return output.model_copy(update={"lines": resolved})


def unmatched_suggestions(lines, catalog_by_sku: dict[str, dict] | None = None) -> list[dict]:
    items = []
    for line in lines:
        if line.sku != NO_MATCH:
            continue
        kind = word_log_question_kind(getattr(line, "question", "none"))
        if kind is None:
            continue
        suggestions = [
            sku
            for sku in getattr(line, "suggestions", [])
            if catalog_by_sku is None or sku in catalog_by_sku
        ][:MAX_SUGGESTIONS]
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
            return {**item, "word": word, "quantity": _logged_quantity(item["quantity"])}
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
        return f'We couldn\'t match "{word}".'
    ask = "Which one?" if question_kind == "general_word" else "Did you mean\u2026?"
    return f'You asked for "{word}". {ask}'


def rest_text(words: list[str]) -> str:
    return "Also not included: " + listed_words(words)


def choice_data(log_id: int, choice: str) -> str:
    return f"{WORD_CALLBACK}:{log_id}:{choice}"


def parse_choice_data(data: str) -> tuple[int, str] | None:
    parts = (data or "").split(":", 2)
    if len(parts) != 3 or parts[0] != WORD_CALLBACK or not parts[1].isdigit() or not parts[2]:
        return None
    return int(parts[1]), parts[2]


def _add_hint(name: str, quantity: Decimal | None) -> str:
    if quantity is None:
        return f"reply with how many {name} you need"
    amount = f"{Decimal(quantity).normalize():f}"
    return f'reply with how many you need, for example "{amount} {name}"'


def taught_text(word: str, product_name: str, quantity: Decimal | None) -> str:
    return (
        f'Got it. I\'ll read "{word}" as {product_name} from now on. '
        f"It isn't on your draft yet, so {_add_hint(word, quantity)}."
    )


def picked_text(product_name: str) -> str:
    return f"{product_name} isn't on your draft yet. To add it, {_add_hint(product_name, None)}."


def none_text(word: str) -> str:
    return f'OK, none of those. "{word}" stays off your order, and our team will look at it.'


def words_dropped_in_edit(pending: list[str], unknown: list[dict], buyer_text: str) -> list[str]:
    still_asked = {normalize_word(item["word"]) for item in unknown}
    said = normalize_word(clean_text(buyer_text))
    dropped = []
    for word in pending:
        key = normalize_word(word)
        mentioned = re.search(rf"(?<![a-z0-9]){re.escape(key)}(?![a-z0-9])", said)
        if key not in still_asked and mentioned:
            dropped.append(word)
    return dropped


def released_text(words: list[str]) -> str:
    if not words:
        return ""
    return f"No longer listed: {listed_words(words)}. Send it again if you still need it."

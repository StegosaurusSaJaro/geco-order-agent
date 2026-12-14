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
    "boteng": "bottle",
    "carton": "carton",
    "cartons": "carton",
    "ctn": "carton",
    "ctns": "carton",
    "bag": "bag",
    "bags": "bag",
    "sack": "sack",
    "sacks": "sack",
    "sako": "sack",
    "sakong": "sack",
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
    "kahong": "box",
    "pc": "piece",
    "pcs": "piece",
    "piece": "piece",
    "pieces": "piece",
}
MEASURE_UNITS = {
    "kg": "kg",
    "kgs": "kg",
    "kilo": "kg",
    "kilos": "kg",
    "kilong": "kg",
    "kilogram": "kg",
    "kilograms": "kg",
    "kilogramo": "kg",
    "kilogramos": "kg",
    "g": "g",
    "gm": "g",
    "gms": "g",
    "gr": "g",
    "gram": "g",
    "grams": "g",
    "gramo": "g",
    "gramos": "g",
    "gramong": "g",
    "lb": "lb",
    "lbs": "lb",
    "pound": "lb",
    "pounds": "lb",
    "libra": "lb",
    "libras": "lb",
    "l": "l",
    "lt": "l",
    "ltr": "l",
    "ltrs": "l",
    "liter": "l",
    "liters": "l",
    "litre": "l",
    "litres": "l",
    "litro": "l",
    "litros": "l",
    "litrong": "l",
    "ml": "ml",
    "mls": "ml",
    "milliliter": "ml",
    "milliliters": "ml",
    "millilitre": "ml",
    "millilitres": "ml",
    "mililitro": "ml",
    "mililitros": "ml",
    "doz": "dozen",
    "dozen": "dozen",
    "dozens": "dozen",
    "dosena": "dozen",
    "dosenas": "dozen",
    "dosenang": "dozen",
}
FILLER_WORDS = frozenset({
    "po",
    "pa",
    "na",
    "ng",
    "of",
    "more",
    "para",
    "for",
    "please",
    "pls",
    "and",
    "at",
    "thanks",
    "salamat",
})
WORD_PATTERN = re.compile(r"[a-z0-9]+")
_MEASURE_UNIT_ALTS = "|".join(sorted(MEASURE_UNITS, key=len, reverse=True))
MEASURE_UNIT_PATTERN = re.compile(rf"(?<![a-z])({_MEASURE_UNIT_ALTS})(?![a-z0-9])")
PLAIN_NUMBER_BEFORE_UNIT = re.compile(r"(?:^|(?<=[\s(\[])|(?<=\dx))(\d+(?:\.\d+)?)\s*$")
TAIL_END_WORDS = frozenset({"para", "for"})
FRACTION_OR_COMMA_PATTERN = re.compile(r"\d+(?:\s*/\s*\d+|,\d+)")
TOKEN_PATTERN = re.compile(r"\d+(?:\.\d+)?|[a-z]+")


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


def _own_pack_words(product: dict) -> set[str]:
    own_kind = _product_packaging_kind(product)
    if own_kind is None:
        return set()
    return {word for word, kind in PACKAGING_WORDS.items() if kind == own_kind}


def _learned_word_spans(text: str, known_word: str) -> list[tuple[int, int]]:
    parts = _split_words(known_word)
    if not parts:
        return []
    learned_regex = r"[\s-]+".join(re.escape(part) for part in parts)
    pattern = re.compile(rf"(?<![a-z0-9]){learned_regex}(?![a-z0-9])")
    return [match.span() for match in pattern.finditer(text)]


def _mask_spans(text: str, spans: list[tuple[int, int]]) -> str:
    if not spans:
        return text
    chars = list(text)
    for start, end in spans:
        for i in range(start, end):
            chars[i] = " "
    return "".join(chars)


def _extract_measures(text: str) -> tuple[list[tuple[Decimal, str, int, int]], bool]:
    lowered = (text or "").lower()
    measures = []
    has_unreadable = False
    for match in MEASURE_UNIT_PATTERN.finditer(lowered):
        unit = MEASURE_UNITS[match.group(1)]
        num_match = PLAIN_NUMBER_BEFORE_UNIT.search(lowered[: match.start()])
        if not num_match:
            has_unreadable = True
            continue
        measures.append((Decimal(num_match.group(1)), unit, num_match.start(1), match.end()))
    return measures, has_unreadable


def _product_measure_sizes(product: dict) -> tuple[list[tuple[Decimal, str]], set[tuple[Decimal, str]]]:
    unit_measures, _ = _extract_measures(product.get("unit_name", ""))
    unit_sizes = [(amt, unit) for amt, unit, _, _ in unit_measures]
    all_sizes = set(unit_sizes)
    for field in (product.get("name", ""), *(product.get("aliases") or ())):
        found, _ = _extract_measures(field)
        all_sizes.update((amt, unit) for amt, unit, _, _ in found)
    return unit_sizes, all_sizes


def _tokenize_line(
    lowered: str,
    known_word: str,
    own_pack: set[str],
) -> tuple[list[tuple[str, object]], list[tuple[Decimal, str]], bool]:
    learned_spans = _learned_word_spans(lowered, known_word)
    without_learned = _mask_spans(lowered, learned_spans)
    raw_measures, has_unreadable = _extract_measures(without_learned)
    if has_unreadable:
        return [], [], True
    remainder = _mask_spans(without_learned, [(start, end) for _, _, start, end in raw_measures])
    items: list[tuple[int, str, object]] = [(start, "learned", None) for start, _ in learned_spans]
    for amt, unit, start, _ in raw_measures:
        items.append((start, "measure", (amt, unit)))
    for match in TOKEN_PATTERN.finditer(remainder):
        tok = match.group(0)
        if tok[0].isdigit():
            items.append((match.start(), "number", Decimal(tok)))
        elif tok == "x":
            items.append((match.start(), "x", None))
        elif tok in own_pack:
            items.append((match.start(), "pack", tok))
        elif tok in FILLER_WORDS:
            items.append((match.start(), "filler", tok))
        else:
            items.append((match.start(), "unknown", tok))
    items.sort(key=lambda item: item[0])
    tokens = [(kind, value) for _, kind, value in items]
    measures = [(amt, unit) for amt, unit, _, _ in raw_measures]
    return tokens, measures, False


def _neighbor_non_filler(tokens: list[tuple[str, object]], idx: int, step: int) -> str | None:
    j = idx + step
    while 0 <= j < len(tokens):
        if tokens[j][0] != "filler":
            return tokens[j][0]
        j += step
    return None


def _count_is_proven_at(tokens: list[tuple[str, object]], idx: int, has_measures: bool) -> bool:
    nxt = _neighbor_non_filler(tokens, idx, 1)
    if nxt in ("learned", "pack"):
        return True
    prv = _neighbor_non_filler(tokens, idx, -1)
    if nxt == "x" or prv == "x":
        return True
    if not has_measures and prv == "learned":
        for kind, value in tokens[idx + 1 :]:
            if kind == "filler" and value in TAIL_END_WORDS:
                return True
            if kind == "unknown":
                return False
        return True
    return False


def _is_pack_count_proven(
    raw_text: str,
    known_word: str,
    quantity: float | None,
    product: dict,
) -> bool:
    if quantity is None:
        return False
    qty = Decimal(str(quantity))
    if not qty.is_finite() or qty <= 0:
        return False
    lowered = (raw_text or "").lower()
    if FRACTION_OR_COMMA_PATTERN.search(lowered):
        return False
    tokens, measures, has_unreadable = _tokenize_line(lowered, known_word, _own_pack_words(product))
    if has_unreadable:
        return False
    unit_sizes, all_sizes = _product_measure_sizes(product)
    if len(measures) == 1:
        m_amt, m_unit = measures[0]
        if any(m_unit == u_unit and m_amt == qty * u_amt for u_amt, u_unit in unit_sizes):
            return True
    if all((amt, unit) in all_sizes for amt, unit in measures):
        for idx, (kind, value) in enumerate(tokens):
            if kind == "number" and value == qty and _count_is_proven_at(tokens, idx, bool(measures)):
                return True
    if not measures and qty == 1 and not any(char.isdigit() for char in lowered):
        if not any(kind == "unknown" for kind, _ in tokens):
            return True
    return False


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
                raw_text = getattr(line, "raw_text", "")
                quantity = getattr(line, "quantity", None)
                if _is_pack_count_proven(raw_text, matched_word, quantity, product):
                    updates["unit"] = product["unit_code"]
                else:
                    updates["unit"] = NO_MATCH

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

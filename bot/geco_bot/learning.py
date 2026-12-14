import re

NO_MATCH = "NO_MATCH"
MAX_SUGGESTIONS = 3
QUESTION_KIND_MAP = {
    "did_you_mean": "did_you_mean",
    "not_sold": "not_sold",
    "which_one": "general_word",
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
WORD_PATTERN = re.compile(r"[a-z0-9]+")
LEADING_QUANTITY_WORD = re.compile(r"\d+([a-z]+)")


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
        clean_word = normalize_word(word)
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


def _buyer_named_different_unit(
    raw_text: str,
    known_word: str,
    product_words: str,
    product: dict,
) -> bool:
    own_kind = _product_packaging_kind(product)
    if own_kind is None:
        return False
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

import re

NO_MATCH = "NO_MATCH"
MAX_SUGGESTIONS = 3
QUESTION_KIND_MAP = {
    "did_you_mean": "did_you_mean",
    "not_sold": "not_sold",
    "which_one": "general_word",
}
UNIT_WORDS = {
    "btl": "BTL",
    "btls": "BTL",
    "bottle": "BTL",
    "bottles": "BTL",
    "bote": "BTL",
    "botes": "BTL",
    "ctn": "CTN12",
    "ctns": "CTN12",
    "ctn12": "CTN12",
    "carton": "CTN12",
    "cartons": "CTN12",
    "bag": "BAG1KG",
    "bags": "BAG1KG",
    "bag1kg": "BAG1KG",
    "kg": "BAG1KG",
    "kgs": "BAG1KG",
    "sack": "SACK5KG",
    "sacks": "SACK5KG",
    "sack5kg": "SACK5KG",
    "tray": "TRAY30",
    "trays": "TRAY30",
    "tray30": "TRAY30",
    "pack": "PACK50",
    "packs": "PACK50",
    "pack50": "PACK50",
    "case": "CASE6",
    "cases": "CASE6",
    "case6": "CASE6",
    "box": "BOX",
    "boxes": "BOX",
    "kahon": "BOX",
    "kahons": "BOX",
    "pc": "PC",
    "pcs": "PC",
    "piece": "PC",
    "pieces": "PC",
}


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


def _buyer_named_different_unit(raw_text: str, product_words: str, catalog_unit: str) -> bool:
    text = normalize_word(raw_text)
    words = normalize_word(product_words)
    if words and words in text:
        text = text.replace(words, " ", 1)
    tokens = [t.lstrip("0123456789") for t in re.findall(r"[a-z0-9]+", text)]
    return any(UNIT_WORDS[t] != catalog_unit for t in tokens if t in UNIT_WORDS)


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
        matched_sku = normalized.get(normalize_word(getattr(line, "product_words", "")))
        if matched_sku and (catalog_by_sku is None or matched_sku in catalog_by_sku):
            updates["sku"] = matched_sku
            updates["question"] = "none"
            updates["suggestions"] = []
            if catalog_by_sku is not None:
                catalog_unit = catalog_by_sku[matched_sku]["unit_code"]
                if not _buyer_named_different_unit(
                    getattr(line, "raw_text", ""),
                    getattr(line, "product_words", ""),
                    catalog_unit,
                ):
                    updates["unit"] = catalog_unit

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

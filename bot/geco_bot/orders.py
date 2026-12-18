import hashlib
import re
from decimal import Decimal

from geco_bot.learning import capped_text, listed_words

PLACEHOLDER = re.compile(r"\$?\{(price|stock):([A-Z0-9-]+)\}")
CENT = Decimal("0.01")
DRAFT_HEADING = "Draft order"
DRAFT_DIVIDER = "──────────"
REMOVED_PREFIX = "Removed from your draft: "
MAX_REFUSED_LINES = 5
CATEGORY_LABELS = {
    "dairy": "DAIRY",
    "coffee_tea": "COFFEE & TEA",
    "dry_goods": "DRY GOODS",
    "sauces": "SAUCES",
    "packaging": "PACKAGING",
}


def money(value: Decimal) -> str:
    return f"${value:,.2f}"


def amount(value: Decimal) -> str:
    return f"{Decimal(value).normalize():f}"


def placeholder_skus(reply: str) -> list[str]:
    return sorted({sku for _kind, sku in PLACEHOLDER.findall(reply)})


def reply_facts(products: dict[str, dict]) -> dict[tuple[str, str], str]:
    facts = {}
    for sku, p in products.items():
        facts[("price", sku)] = f"{money(p['unit_price'])} per {p['unit_name']}"
        facts[("stock", sku)] = f"{amount(p['stock_qty'])} x {p['unit_name']}"
    return facts


def fill_placeholders(reply: str, facts: dict[tuple[str, str], str]) -> str:
    def swap(match):
        kind, sku = match.group(1), match.group(2)
        return facts.get((kind, sku), "")

    filled = PLACEHOLDER.sub(swap, reply)
    return re.sub(r"\s+([.,!?])", r"\1", filled)


def price_lines(kept: list[dict], products: dict[str, dict]):
    lines, unpriced = [], []
    for line in kept:
        product = products.get(line["sku"])
        if product is None:
            unpriced.append(line["sku"])
            continue
        unit_price = product["unit_price"]
        tier_price = product.get("tier_price", unit_price)
        offer_id = product.get("offer_id")
        saving_per_unit = product.get("saving_per_unit", Decimal("0.00"))
        line_total = (unit_price * line["quantity"]).quantize(CENT)
        lines.append(
            {
                **line,
                "unit_price": unit_price,
                "tier_price": tier_price,
                "offer_id": offer_id,
                "saving_per_unit": saving_per_unit,
                "line_total": line_total,
            }
        )
    total = sum((line["line_total"] for line in lines), Decimal("0.00"))
    return lines, unpriced, total


def draft_text(
    lines: list[dict],
    products: dict[str, dict],
    total: Decimal,
    dropped: list[str],
    heading: str = DRAFT_HEADING,
    not_included: list[str] | None = None,
    refused_note: str = "",
) -> str:
    rows = [heading, ""]
    for n, line in enumerate(lines, start=1):
        p = products[line["sku"]]
        rows.append(f"{n}. {p['name']}")
        if line.get("saving_per_unit", Decimal("0")) > 0:
            rows.append(
                f"   {amount(line['quantity'])} × {p['unit_name']} @ {money(line['unit_price'])}"
                f" (was {money(line['tier_price'])}, save {money(line['saving_per_unit'])})"
                f" = {money(line['line_total'])}"
            )
        else:
            rows.append(
                f"   {amount(line['quantity'])} × {p['unit_name']} @ {money(line['unit_price'])}"
                f" = {money(line['line_total'])}"
            )
        if line["quantity"] > p["stock_qty"]:
            rows.append(f"   ⚠️ Only {amount(p['stock_qty'])} available, staff will check this line")
    rows.extend([DRAFT_DIVIDER, f"Total: {money(total)}"])
    if dropped:
        rows.append("I couldn't match: " + listed_words(dropped))
    if refused_note:
        rows.append(refused_note)
    if not_included:
        rows.append(not_included_text(not_included))
    rows.extend(["", "Tap Confirm to place it or Cancel to drop it."])
    return "\n".join(rows)


def refused_text(refused: list[dict], catalog_by_sku: dict[str, dict]) -> str:
    if not refused:
        return ""
    lines = []
    for entry in refused[:MAX_REFUSED_LINES]:
        product = catalog_by_sku[entry["sku"]]
        label = capped_text(entry["label"])
        lines.append(
            f'"{label}": we don\'t sell {product["name"]} by that. We sell it by the {product["unit_name"]}.'
        )
    extra = len(refused) - MAX_REFUSED_LINES
    if extra > 0:
        noun = "item" if extra == 1 else "items"
        lines.append(f"And {extra} more {noun} we don't sell by the unit you asked for.")
    return "\n".join(lines)


def dropped_text(dropped: list[str]) -> str:
    return "I couldn't match: " + listed_words(dropped) + ". Please check the product names and try again."


def no_longer_sold_text(names: list[str]) -> str:
    if not names:
        return ""
    return "We no longer sell " + ", ".join(names) + " for your account."


def not_included_text(words: list[str]) -> str:
    return "Not included yet: " + listed_words(words) if words else ""


def draft_token(lines: list[dict]) -> str:
    canonical = sorted(
        (line["sku"], amount(line["quantity"]), line["unit_code"], f"{Decimal(line['unit_price']):.2f}")
        for line in lines
    )
    payload = "\n".join(f"{sku}|{qty}|{unit}|{price}" for sku, qty, unit, price in canonical)
    return hashlib.sha256(payload.encode()).hexdigest()[:8]


def removed_note(old_lines: list[dict], new_lines: list[dict], catalog_by_sku: dict[str, dict]) -> str:
    kept_skus = {line["sku"] for line in new_lines}
    seen: set[str] = set()
    names: list[str] = []
    for line in old_lines:
        sku = line["sku"]
        if sku in kept_skus or sku in seen:
            continue
        seen.add(sku)
        product = catalog_by_sku.get(sku)
        names.append(product["name"] if product else sku)
    if not names:
        return ""
    return f"{REMOVED_PREFIX}{', '.join(names)}"


def price_list_text(rows: list[dict]) -> str:
    categories = {category: [] for category in CATEGORY_LABELS}
    for row in rows:
        categories.setdefault(row["category"], []).append(
            f"{row['name']} — {money(row['unit_price'])} / {row['unit_name']}"
        )
    lines = ["Your price list"]
    for category, products in categories.items():
        if products:
            label = CATEGORY_LABELS.get(category, category.replace("_", " ").upper())
            lines.extend(["", label, *products])
    lines.extend(["", 'Reply with what you need, e.g. "2 cartons oat milk".'])
    return "\n".join(lines)

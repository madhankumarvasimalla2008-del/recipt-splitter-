from __future__ import annotations

import math
import os
import re
from dataclasses import dataclass, field
from typing import Any, Protocol

from rapidfuzz import fuzz, process

CATEGORY_KEYWORDS: dict[str, tuple[str, ...]] = {
    "starters": (
        "starter", "starters", "appetizer", "appetizers", "side", "sides",
        "bread", "garlic", "knots", "fries", "nachos", "dip", "salad",
        "soup", "wings", "bruschetta", "papad", "paneer tikka", "spring roll",
    ),
    "sides": (
        "side", "sides", "fries", "garlic", "bread", "knots", "salad",
        "coleslaw", "mashed", "rice", "naan", "roti", "raita",
    ),
    "drinks": (
        "drink", "drinks", "beverage", "beverages", "coffee", "tea", "chai",
        "latte", "espresso", "soda", "cola", "coke", "pepsi", "sprite",
        "lemonade", "juice", "water", "sparkling", "smoothie", "shake",
        "mocktail", "lassi",
    ),
    "alcohol": (
        "beer", "wine", "cocktail", "whiskey", "vodka", "gin", "rum",
        "tequila", "ipa", "ale", "lager", "margarita", "mojito", "cider",
    ),
    "desserts": (
        "dessert", "desserts", "brownie", "cake", "ice cream", "gelato",
        "tiramisu", "pudding", "pie", "cookie", "cheesecake", "gulab",
        "halwa", "pastry", "muffin", "donut",
    ),
    "veg": (
        "veg", "veggie", "vegetarian", "margherita", "paneer", "tofu",
        "salad", "dosa", "idli", "dal", "mushroom", "spinach", "avocado",
        "falafel", "hummus", "cheese", "garlic knots", "pasta",
    ),
    "non-veg": (
        "chicken", "beef", "pork", "lamb", "mutton", "fish", "salmon",
        "tuna", "shrimp", "prawn", "bacon", "pepperoni", "sausage",
        "steak", "burger", "turkey", "ham", "wings", "crab", "egg",
    ),
    "vegan": (
        "vegan", "tofu", "falafel", "hummus", "salad", "avocado",
        "oat", "soy", "almond", "sorbet", "fruit",
    ),
    "mains": (
        "pizza", "pasta", "burger", "steak", "biryani", "curry", "bowl",
        "ramen", "noodles", "taco", "burrito", "sandwich", "wrap", "dosa",
        "risotto", "entree", "platter",
    ),
}

_CLAUSE_SPLIT_RE = re.compile(
    r"(?:\s*[;\n\.]\s*|\s*,\s*(?=[A-Za-z])(?!(?:[A-Za-z]+\s+(?:pays|gets|has|takes)\s+\d|except\b))"
    r"|\s+\band\s+then\s+)"
)
_TIP_RE = re.compile(
    r"(?:add\s+)?(\d+(?:\.\d+)?)\s*(%)?\s*tip\b|\btip\s*(?:of\s*)?(\d+(?:\.\d+)?)\s*(%)?",
    re.IGNORECASE,
)
_DISCOUNT_RE = re.compile(
    r"(?:add\s+)?(\d+(?:\.\d+)?)\s*(%)?\s*(?:discount|off|promo)\b"
    r"|\bdiscount\s*(?:of\s*)?(\d+(?:\.\d+)?)\s*(%)?",
    re.IGNORECASE,
)
_PAID_BY_RE = re.compile(
    r"\b([A-Za-z][A-Za-z0-9_'\-]{0,30})\s+paid(?:\s+the\s+bill|\s+everything|\s+all)?\b",
    re.IGNORECASE,
)
_TAX_FREE_RE = re.compile(
    r"\b(?:mark|make|set)\s+(.+?)\s+(?:as\s+)?tax[\s\-]?free\b"
    r"|\bno\s+tax\s+(?:on|for)\s+(.+)",
    re.IGNORECASE,
)
_PCT_SPLIT_RE = re.compile(
    r"split\s+(.+?)\s+(\d+)\s*/\s*(\d+)\s+between\s+(.+?)\s+and\s+(.+)",
    re.IGNORECASE,
)
_WEIGHTED_PAIR_RE = re.compile(
    r"([A-Za-z][A-Za-z0-9_'\-]*)\s+(?:pays|gets|has|takes)\s+(\d+)\s*(?:shares?|x)?\s*"
    r"(?:of\s+(.+?))?(?:,\s*|\s+and\s+)"
    r"([A-Za-z][A-Za-z0-9_'\-]*)\s+(?:pays|gets|has|takes)\s+(\d+)\s*(?:shares?|x)?(?:\s+of\s+(.+))?",
    re.IGNORECASE,
)
_SHARED_BETWEEN_RE = re.compile(
    r"(?:split|share)\s+(.+?)\s+(?:between|among|with)\s+(.+)",
    re.IGNORECASE,
)
_EVERYONE_SHARES_RE = re.compile(
    r"(?:everyone|everybody|all)\s+(?:shares?|splits?)\s+(.+)",
    re.IGNORECASE,
)
_SPLIT_EVENLY_RE = re.compile(
    r"(?:split|share)\s+(.+?)\s+(?:evenly|equally)\b",
    re.IGNORECASE,
)
_EXCEPT_RE = re.compile(
    r"split\s+(?:everything|all(?:\s+items)?)\s+evenly\s+except\s+(.+)",
    re.IGNORECASE,
)
_NEGATION_RE = re.compile(
    r"\b([A-Za-z][A-Za-z0-9_'\-]*)\s+(?:didn't|did\s+not|had\s+no|no|without)\s+(?:have\s+)?(.+)"
    r"|\bno\s+(.+?)\s+for\s+([A-Za-z][A-Za-z0-9_'\-]*)",
    re.IGNORECASE,
)
_DIRECT_OWN_RE = re.compile(
    r"\b([A-Za-z][A-Za-z0-9_'\-]*)\s+(?:had|got|ordered|ate|drank|takes|wants)\s+(.+)",
    re.IGNORECASE,
)
_REMAINING_RE = re.compile(
    r"\bsplit\s+(?:the\s+)?(?:remaining|rest|unassigned)(?:\s+items?)?\s*(?:evenly|equally)?\b",
    re.IGNORECASE,
)
_PERSON_REST_RE = re.compile(
    r"\b([A-Za-z][A-Za-z0-9_'\-]*)\s+(?:had|got|gets|takes|wants|pays(?:\s+for)?)\s+"
    r"(?:the\s+)?(?:rest|remaining(?:\s+items?)?|everything\s+else|other\s+items?)\b"
    r"|\b(?:rest|remaining(?:\s+items?)?|everything\s+else|other\s+items?)\s+"
    r"(?:for|to)\s+([A-Za-z][A-Za-z0-9_'\-]*)\b",
    re.IGNORECASE,
)
_STOPWORDS = {"the", "a", "an", "some", "item", "items", "bill", "everything", "all"}
_FUZZY_BLOCKLIST = {
    "rest",
    "else",
    "all",
    "everything",
    "bill",
    "tip",
    "tax",
    "paid",
    "remaining",
    "other",
    "others",
}


@dataclass
class AssistantItem:
    item_id: int
    item: str
    line_total: float
    tax_applies: bool = True
    shares: dict[str, int] = field(default_factory=dict)


@dataclass
class SplitRequest:
    items: list[AssistantItem]
    people: list[str]
    prompt: str = ""
    strategy: str = ""
    tip_mode: str = "percent"
    tip_value: float = 0.0
    discount_mode: str = "percent"
    discount_value: float = 0.0
    tax_included: bool = False
    paid_by: str = ""
    currency: str = "$"


class SplitAssistantAdapter(Protocol):
    mode: str

    def suggest(self, request: SplitRequest) -> dict[str, Any]:
        """Return a structured split proposal without mutating server state."""


def _confidence_label(score: int) -> str:
    if score >= 85:
        return "high"
    if score >= 65:
        return "medium"
    return "low"


def _clean_phrase(raw: str) -> str:
    words = [w for w in re.split(r"\s+", raw.strip()) if w.lower() not in _STOPWORDS]
    return " ".join(words).strip(" ,.;:!?")


def _split_item_list(raw: str) -> list[str]:
    parts = re.split(r"\s*(?:,|\band\b|\b&\b)\s*", raw, flags=re.IGNORECASE)
    return [cleaned for p in parts if (cleaned := _clean_phrase(p))]


def _resolve_person(name: str, known_people: list[str]) -> str:
    cleaned = name.strip(" ,.;:!?")
    if not cleaned:
        return ""
    for existing in known_people:
        if existing.casefold() == cleaned.casefold():
            return existing
    if known_people:
        best = process.extractOne(cleaned, known_people, scorer=fuzz.WRatio)
        if best and best[1] >= 88:
            return str(best[0])
    formatted = cleaned[0].upper() + cleaned[1:]
    known_people.append(formatted)
    return formatted


def _parse_people_list(raw: str, known_people: list[str]) -> list[str]:
    low = raw.strip().lower()
    if low in {"everyone", "everybody", "all", "us"}:
        return list(known_people)
    parts = re.split(r"\s*(?:,|\band\b|\b&\b)\s*", raw, flags=re.IGNORECASE)
    result: list[str] = []
    for part in parts:
        person = _resolve_person(part, known_people)
        if person and person not in result:
            result.append(person)
    return result


def _item_matches_category(item_name: str, category: str) -> bool:
    low = item_name.lower()
    keywords = CATEGORY_KEYWORDS.get(category, ())
    return any(kw in low for kw in keywords)


def _match_items(
    phrase: str, items: list[AssistantItem]
) -> tuple[list[tuple[AssistantItem, int, str]], str | None]:
    cleaned = _clean_phrase(phrase)
    if not cleaned or not items:
        return [], None

    low = cleaned.lower()
    if low in {"everything", "all", "all items"}:
        return [(item, 100, f"Matched all items for '{cleaned}'") for item in items], None
    if low in _FUZZY_BLOCKLIST or len(low) < 2:
        return [], None

    # Check category keyword match
    cat_key = low.rstrip("s") if low not in CATEGORY_KEYWORDS else low
    for key in (low, cat_key, f"{low}s"):
        if key in CATEGORY_KEYWORDS:
            matched = [
                (item, 92, f"Category '{key}' matched '{item.item}'")
                for item in items
                if _item_matches_category(item.item, key)
            ]
            if matched:
                return matched, None

    # Exact or substring match
    substring_hits = [
        (item, 96, f"Matched '{cleaned}' in '{item.item}'")
        for item in items
        if low in item.item.lower()
    ]
    if substring_hits:
        return substring_hits, None

    # Fuzzy match with rapidfuzz
    names = [item.item for item in items]
    best = process.extractOne(cleaned, names, scorer=fuzz.WRatio)
    if best and best[1] >= 65:
        idx = int(best[2])
        score = round(best[1])
        return [(items[idx], score, f"Fuzzy matched '{cleaned}' → '{items[idx].item}'")], None

    suggestion = str(best[0]) if best else None
    return [], suggestion


def _apply_strategy(
    strategy: str,
    items: list[AssistantItem],
    people: list[str],
) -> tuple[dict[str, dict[str, int]], list[dict[str, Any]], list[str]]:
    assignments: dict[str, dict[str, int]] = {}
    explanations: list[dict[str, Any]] = []
    warnings: list[str] = []

    if not people:
        warnings.append("Add at least one person before running a split strategy.")
        return assignments, explanations, warnings
    if not items:
        warnings.append("Load receipt items before running a split strategy.")
        return assignments, explanations, warnings

    if strategy == "shared_starters":
        for item in items:
            if _item_matches_category(item.item, "starters") or _item_matches_category(
                item.item, "sides"
            ):
                assignments[str(item.item_id)] = {p: 1 for p in people}
                explanations.append(
                    {
                        "item_id": item.item_id,
                        "item": item.item,
                        "reason": f"Starter/side '{item.item}' split evenly among {len(people)}.",
                        "confidence": "high",
                        "score": 92,
                    }
                )
        if not explanations:
            warnings.append("No obvious starters or sides were detected on this receipt.")
        return assignments, explanations, warnings

    if strategy == "split_remaining":
        for item in items:
            if not item.shares:
                assignments[str(item.item_id)] = {p: 1 for p in people}
                explanations.append(
                    {
                        "item_id": item.item_id,
                        "item": item.item,
                        "reason": f"Unassigned item '{item.item}' split evenly.",
                        "confidence": "high",
                        "score": 100,
                    }
                )
        if not explanations:
            warnings.append("All items are already assigned.")
        return assignments, explanations, warnings

    if strategy == "fairness_balance":
        totals = {p: 0.0 for p in people}
        unassigned: list[AssistantItem] = []
        for item in items:
            if item.shares:
                total_w = sum(item.shares.values())
                for person, w in item.shares.items():
                    if person in totals and total_w > 0:
                        totals[person] += item.line_total * (w / total_w)
            else:
                unassigned.append(item)
        for item in sorted(unassigned, key=lambda r: r.line_total, reverse=True):
            target = min(people, key=lambda p: totals[p])
            assignments[str(item.item_id)] = {target: 1}
            totals[target] += item.line_total
            explanations.append(
                {
                    "item_id": item.item_id,
                    "item": item.item,
                    "reason": f"Assigned '{item.item}' to {target} to balance totals.",
                    "confidence": "medium",
                    "score": 78,
                }
            )
        return assignments, explanations, warnings

    if strategy == "veg_vs_nonveg":
        veg_people = people[: max(1, len(people) // 2)]
        nonveg_people = people[max(1, len(people) // 2) :] or people
        for item in items:
            is_nonveg = _item_matches_category(item.item, "non-veg")
            is_veg = _item_matches_category(item.item, "veg")
            if is_nonveg:
                assignments[str(item.item_id)] = {p: 1 for p in nonveg_people}
                explanations.append(
                    {
                        "item_id": item.item_id,
                        "item": item.item,
                        "reason": f"Non-veg keyword in '{item.item}' → {', '.join(nonveg_people)}.",
                        "confidence": "high",
                        "score": 90,
                    }
                )
            elif is_veg:
                assignments[str(item.item_id)] = {p: 1 for p in veg_people}
                explanations.append(
                    {
                        "item_id": item.item_id,
                        "item": item.item,
                        "reason": f"Veg keyword in '{item.item}' → {', '.join(veg_people)}.",
                        "confidence": "high",
                        "score": 88,
                    }
                )
            else:
                assignments[str(item.item_id)] = {p: 1 for p in people}
                explanations.append(
                    {
                        "item_id": item.item_id,
                        "item": item.item,
                        "reason": f"Uncertain dietary type for '{item.item}' — shared evenly.",
                        "confidence": "low",
                        "score": 55,
                    }
                )
        return assignments, explanations, warnings

    if strategy == "smart_auto":
        totals = {p: 0.0 for p in people}
        remaining: list[AssistantItem] = []
        for item in items:
            is_shared_cat = any(
                _item_matches_category(item.item, cat)
                for cat in ("starters", "sides", "desserts")
            )
            if is_shared_cat:
                assignments[str(item.item_id)] = {p: 1 for p in people}
                share_amt = item.line_total / len(people)
                for p in people:
                    totals[p] += share_amt
                explanations.append(
                    {
                        "item_id": item.item_id,
                        "item": item.item,
                        "reason": f"Shared starter/side/dessert '{item.item}' split evenly.",
                        "confidence": "high",
                        "score": 92,
                    }
                )
            else:
                remaining.append(item)

        for item in sorted(remaining, key=lambda r: r.line_total, reverse=True):
            target = min(people, key=lambda p: totals[p])
            assignments[str(item.item_id)] = {target: 1}
            totals[target] += item.line_total
            explanations.append(
                {
                    "item_id": item.item_id,
                    "item": item.item,
                    "reason": f"Balanced '{item.item}' to {target} to keep shares even.",
                    "confidence": "medium",
                    "score": 76,
                }
            )
        return assignments, explanations, warnings

    warnings.append(f"Unknown strategy '{strategy}'.")
    return assignments, explanations, warnings


class LocalPrototypeAssistant:
    mode: str = "local-prototype"

    def suggest(self, request: SplitRequest) -> dict[str, Any]:
        known_people = [p.strip() for p in request.people if p.strip()]
        proposed_assignments: dict[str, dict[str, int]] = {}
        proposed_tax_applies: dict[str, bool] = {}
        proposed_extras: dict[str, Any] = {}
        explanations: list[dict[str, Any]] = []
        warnings: list[str] = []

        if request.strategy and not request.prompt.strip():
            proposed_assignments, explanations, warnings = _apply_strategy(
                request.strategy.strip().lower(),
                request.items,
                known_people,
            )
            return {
                "mode": self.mode,
                "proposed_assignments": proposed_assignments,
                "proposed_tax_applies": proposed_tax_applies,
                "proposed_people": known_people,
                "proposed_extras": proposed_extras,
                "explanations": explanations,
                "warnings": warnings,
            }

        prompt = request.prompt.strip()
        if not prompt:
            warnings.append("Enter a prompt or pick a strategy chip.")
            return {
                "mode": self.mode,
                "proposed_assignments": proposed_assignments,
                "proposed_tax_applies": proposed_tax_applies,
                "proposed_people": known_people,
                "proposed_extras": proposed_extras,
                "explanations": explanations,
                "warnings": warnings,
            }

        clauses = [c.strip() for c in _CLAUSE_SPLIT_RE.split(prompt) if c.strip()]
        explicit_clauses: list[str] = []
        deferred_clauses: list[str] = []
        for clause in clauses:
            if _REMAINING_RE.search(clause) or _PERSON_REST_RE.search(clause):
                deferred_clauses.append(clause)
            else:
                explicit_clauses.append(clause)

        best_scores: dict[str, int] = {}
        for clause in explicit_clauses:
            self._handle_clause(
                clause,
                request.items,
                known_people,
                proposed_assignments,
                proposed_tax_applies,
                proposed_extras,
                explanations,
                warnings,
                best_scores,
            )

        for clause in deferred_clauses:
            self._handle_rest_clause(
                clause,
                request.items,
                known_people,
                proposed_assignments,
                explanations,
                warnings,
                best_scores,
            )

        return {
            "mode": self.mode,
            "proposed_assignments": proposed_assignments,
            "proposed_tax_applies": proposed_tax_applies,
            "proposed_people": known_people,
            "proposed_extras": proposed_extras,
            "explanations": explanations,
            "warnings": warnings,
        }

    def _record_assignment(
        self,
        item: AssistantItem,
        shares: dict[str, int],
        reason: str,
        score: int,
        proposed_assignments: dict[str, dict[str, int]],
        explanations: list[dict[str, Any]],
        best_scores: dict[str, int] | None = None,
    ) -> None:
        sid = str(item.item_id)
        if best_scores is not None:
            prev_score = best_scores.get(sid, 0)
            if sid in proposed_assignments and prev_score >= 85 and score < 85:
                return
            best_scores[sid] = max(prev_score, score)
        proposed_assignments[sid] = shares
        explanations.append(
            {
                "item_id": item.item_id,
                "item": item.item,
                "reason": reason,
                "confidence": _confidence_label(score),
                "score": score,
            }
        )

    def _handle_rest_clause(
        self,
        clause: str,
        items: list[AssistantItem],
        known_people: list[str],
        proposed_assignments: dict[str, dict[str, int]],
        explanations: list[dict[str, Any]],
        warnings: list[str],
        best_scores: dict[str, int],
    ) -> None:
        person_match = _PERSON_REST_RE.search(clause)
        if person_match:
            raw_person = person_match.group(1) or person_match.group(2) or ""
            person = _resolve_person(raw_person, known_people)
            if not person:
                warnings.append(f"Could not determine person for '{clause}'.")
                return
            assigned_any = False
            for item in items:
                sid = str(item.item_id)
                if sid not in proposed_assignments and not item.shares:
                    self._record_assignment(
                        item,
                        {person: 1},
                        f"Assigned remaining item '{item.item}' to {person}.",
                        95,
                        proposed_assignments,
                        explanations,
                        best_scores,
                    )
                    assigned_any = True
            if not assigned_any:
                warnings.append("No remaining unassigned items left for that instruction.")
            return

        if _REMAINING_RE.search(clause):
            for item in items:
                sid = str(item.item_id)
                if sid not in proposed_assignments and not item.shares and known_people:
                    self._record_assignment(
                        item,
                        {p: 1 for p in known_people},
                        f"Split remaining '{item.item}' evenly.",
                        95,
                        proposed_assignments,
                        explanations,
                        best_scores,
                    )

    def _handle_clause(
        self,
        clause: str,
        items: list[AssistantItem],
        known_people: list[str],
        proposed_assignments: dict[str, dict[str, int]],
        proposed_tax_applies: dict[str, bool],
        proposed_extras: dict[str, Any],
        explanations: list[dict[str, Any]],
        warnings: list[str],
        best_scores: dict[str, int],
    ) -> None:
        # 1. Tip
        tip_match = _TIP_RE.search(clause)
        if tip_match:
            val_str = tip_match.group(1) or tip_match.group(3)
            pct = bool(tip_match.group(2) or tip_match.group(4))
            proposed_extras["tip_mode"] = "percent" if pct else "flat"
            proposed_extras["tip_value"] = float(val_str)
            explanations.append(
                {
                    "item_id": None,
                    "item": "Bill Extras",
                    "reason": f"Set tip to {val_str}{'%' if pct else ' flat'}.",
                    "confidence": "high",
                    "score": 100,
                }
            )
            return

        # 2. Discount
        disc_match = _DISCOUNT_RE.search(clause)
        if disc_match:
            val_str = disc_match.group(1) or disc_match.group(3)
            pct = bool(disc_match.group(2) or disc_match.group(4))
            proposed_extras["discount_mode"] = "percent" if pct else "flat"
            proposed_extras["discount_value"] = float(val_str)
            explanations.append(
                {
                    "item_id": None,
                    "item": "Bill Extras",
                    "reason": f"Set discount to {val_str}{'%' if pct else ' flat'}.",
                    "confidence": "high",
                    "score": 100,
                }
            )
            return

        # 3. Payer
        paid_match = _PAID_BY_RE.search(clause)
        if paid_match and "share" not in clause.lower():
            payer = _resolve_person(paid_match.group(1), known_people)
            if payer:
                proposed_extras["paid_by"] = payer
                explanations.append(
                    {
                        "item_id": None,
                        "item": "Payer",
                        "reason": f"Marked {payer} as who paid the bill.",
                        "confidence": "high",
                        "score": 98,
                    }
                )
            return

        # 4. Tax-free rule
        tax_match = _TAX_FREE_RE.search(clause)
        if tax_match:
            target = tax_match.group(1) or tax_match.group(2) or ""
            hits, suggestion = _match_items(target, items)
            if not hits:
                hint = f" — did you mean {suggestion}?" if suggestion else ""
                warnings.append(f"Couldn't find '{target.strip()}' for tax-free{hint}")
                return
            for item, score, reason in hits:
                proposed_tax_applies[str(item.item_id)] = False
                explanations.append(
                    {
                        "item_id": item.item_id,
                        "item": item.item,
                        "reason": f"Marked '{item.item}' tax-free ({reason}).",
                        "confidence": _confidence_label(score),
                        "score": score,
                    }
                )
            return

        # 5. Split remaining items evenly
        if _REMAINING_RE.search(clause):
            for item in items:
                sid = str(item.item_id)
                if sid not in proposed_assignments and not item.shares and known_people:
                    self._record_assignment(
                        item,
                        {p: 1 for p in known_people},
                        f"Split remaining '{item.item}' evenly.",
                        95,
                        proposed_assignments,
                        explanations,
                        best_scores,
                    )
            return

        # 6. Split everything evenly except <exclusion>
        except_match = _EXCEPT_RE.search(clause)
        if except_match:
            for item in items:
                if known_people:
                    self._record_assignment(
                        item,
                        {p: 1 for p in known_people},
                        f"Split '{item.item}' evenly.",
                        90,
                        proposed_assignments,
                        explanations,
                        best_scores,
                    )
            clause = except_match.group(1).strip()

        # 7. Exclusion / negation
        neg_match = _NEGATION_RE.search(clause)
        if neg_match:
            person_raw = neg_match.group(1) or neg_match.group(4) or ""
            item_raw = neg_match.group(2) or neg_match.group(3) or ""
            person = _resolve_person(person_raw, known_people)
            for phrase in _split_item_list(item_raw):
                hits, suggestion = _match_items(phrase, items)
                if not hits:
                    hint = f" — did you mean {suggestion}?" if suggestion else ""
                    warnings.append(f"Couldn't find '{phrase}'{hint}")
                    continue
                for item, score, _ in hits:
                    sid = str(item.item_id)
                    existing = dict(
                        proposed_assignments.get(sid)
                        or item.shares
                        or {p: 1 for p in known_people}
                    )
                    existing.pop(person, None)
                    if existing:
                        self._record_assignment(
                            item,
                            existing,
                            f"Excluded {person} from '{item.item}'.",
                            score,
                            proposed_assignments,
                            explanations,
                            best_scores,
                        )
                    else:
                        warnings.append(
                            f"Excluding {person} left '{item.item}' with no one assigned."
                        )
            return

        # 8. Percentage split: split X 60/40 between A and B
        pct_match = _PCT_SPLIT_RE.search(clause)
        if pct_match:
            item_raw = pct_match.group(1)
            w1, w2 = int(pct_match.group(2)), int(pct_match.group(3))
            p1 = _resolve_person(pct_match.group(4), known_people)
            p2 = _resolve_person(pct_match.group(5), known_people)
            divisor = math.gcd(w1, w2) or 1
            shares = {p1: max(1, w1 // divisor), p2: max(1, w2 // divisor)}
            hits, suggestion = _match_items(item_raw, items)
            if not hits:
                hint = f" — did you mean {suggestion}?" if suggestion else ""
                warnings.append(f"Couldn't find '{item_raw.strip()}'{hint}")
                return
            for item, score, _ in hits:
                self._record_assignment(
                    item,
                    shares,
                    f"Split '{item.item}' {w1}/{w2} ({p1}:{shares[p1]}, {p2}:{shares[p2]}).",
                    score,
                    proposed_assignments,
                    explanations,
                    best_scores,
                )
            return

        # 9. Weighted shares pair: Alex pays 2 shares of pizza, Sam pays 1
        w_match = _WEIGHTED_PAIR_RE.search(clause)
        if w_match:
            p1 = _resolve_person(w_match.group(1), known_people)
            w1 = max(1, int(w_match.group(2)))
            p2 = _resolve_person(w_match.group(4), known_people)
            w2 = max(1, int(w_match.group(5)))
            item_raw = w_match.group(3) or w_match.group(6) or ""
            hits, suggestion = _match_items(item_raw, items)
            if not hits:
                hint = f" — did you mean {suggestion}?" if suggestion else ""
                warnings.append(f"Couldn't find '{item_raw.strip()}'{hint}")
                return
            shares = {p1: w1, p2: w2}
            for item, score, _ in hits:
                self._record_assignment(
                    item,
                    shares,
                    f"Weighted split for '{item.item}': {p1} ({w1}x), {p2} ({w2}x).",
                    score,
                    proposed_assignments,
                    explanations,
                    best_scores,
                )
            return

        # 10. Shared between: Split X and Y between A and B
        shared_match = _SHARED_BETWEEN_RE.search(clause)
        if shared_match:
            item_part = shared_match.group(1)
            people_list = _parse_people_list(shared_match.group(2), known_people)
            if not people_list:
                warnings.append("No people recognized in shared split.")
                return
            for phrase in _split_item_list(item_part):
                hits, suggestion = _match_items(phrase, items)
                if not hits:
                    hint = f" — did you mean {suggestion}?" if suggestion else ""
                    warnings.append(f"Couldn't find '{phrase}'{hint}")
                    continue
                for item, score, _ in hits:
                    self._record_assignment(
                        item,
                        {p: 1 for p in people_list},
                        f"Shared '{item.item}' among {', '.join(people_list)}.",
                        score,
                        proposed_assignments,
                        explanations,
                        best_scores,
                    )
            return

        # 11. Everyone shares <items/category> or Split <items/category> evenly
        everyone_match = _EVERYONE_SHARES_RE.search(clause) or _SPLIT_EVENLY_RE.search(clause)
        if everyone_match:
            for phrase in _split_item_list(everyone_match.group(1)):
                hits, suggestion = _match_items(phrase, items)
                if not hits:
                    hint = f" — did you mean {suggestion}?" if suggestion else ""
                    warnings.append(f"Couldn't find '{phrase}'{hint}")
                    continue
                for item, score, _ in hits:
                    self._record_assignment(
                        item,
                        {p: 1 for p in known_people},
                        f"Shared '{item.item}' evenly across everyone.",
                        score,
                        proposed_assignments,
                        explanations,
                        best_scores,
                    )
            return

        # 12. Direct ownership: Alex had the pizza and lemonade
        own_match = _DIRECT_OWN_RE.search(clause)
        if own_match:
            person = _resolve_person(own_match.group(1), known_people)
            for phrase in _split_item_list(own_match.group(2)):
                hits, suggestion = _match_items(phrase, items)
                if not hits:
                    hint = f" — did you mean {suggestion}?" if suggestion else ""
                    warnings.append(f"Couldn't find '{phrase}'{hint}")
                    continue
                for item, score, reason in hits:
                    self._record_assignment(
                        item,
                        {person: 1},
                        f"{reason} → assigned to {person}.",
                        score,
                        proposed_assignments,
                        explanations,
                        best_scores,
                    )
            return

        warnings.append(f"Could not interpret instruction: '{clause}'.")


def get_assistant() -> SplitAssistantAdapter:
    provider = os.environ.get("RECEIPT_AI_PROVIDER", "local-prototype").strip().lower()
    if provider == "local-prototype":
        return LocalPrototypeAssistant()
    return LocalPrototypeAssistant()


def run_ai_split(request: SplitRequest) -> dict[str, Any]:
    return get_assistant().suggest(request)

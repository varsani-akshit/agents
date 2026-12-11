"""The paper's sections and the reader's regions.

Section keys are what System 1 chooses between, so each meaning is written as
the instruction Decision-1 reads: concrete, mutually exclusive where possible.
"""
from __future__ import annotations

SECTIONS: dict[str, dict] = {
    "politics": {
        "title": "Power and politics",
        "meaning": "politics inside one country: governments, parties, elections, leaders, "
                   "protests, unrest, courts and the internal order or disorder of a state",
    },
    "world": {
        "title": "The world order",
        "meaning": "relations between countries: war, conflict, alliances, diplomacy, "
                   "sanctions, trade disputes, tariffs, migration between states",
    },
    "money": {
        "title": "Money and debt",
        "meaning": "central banks, interest rates, inflation, government budgets and debt, "
                   "credit, banking, currencies, economic data and growth",
    },
    "markets": {
        "title": "Markets",
        "meaning": "moves in stock, bond, commodity, currency or crypto markets and the "
                   "flows and positioning behind them",
    },
    "companies": {
        "title": "Companies",
        "meaning": "a specific company or industry: earnings, profit or loss, guidance, "
                   "lawsuits, regulators' cases, deals, mergers, layoffs, major investments",
    },
    "tech": {
        "title": "Technology and discovery",
        "meaning": "technology, artificial intelligence, semiconductors, energy technology, "
                   "science, medicine and inventions",
    },
    "planet": {
        "title": "Planet",
        "meaning": "natural events and the physical world: weather, drought, floods, fires, "
                   "earthquakes, climate, disease outbreaks, food and water supply",
    },
}

ORDER = ["world", "politics", "money", "markets", "companies", "tech", "planet"]

# The reader's priority regions, judged on every article. Kenya ranks like any
# other country, so it is not here.
REGIONS: dict[str, str] = {
    "US": "the United States",
    "AU": "Australia",
    "IN": "India",
}


def options() -> dict[str, str]:
    return {k: v["meaning"] for k, v in SECTIONS.items()}


def title(key: str) -> str:
    return SECTIONS.get(key, {}).get("title", key.title())

"""Versioned prompt library for HomERP product enrichment.

Change ACTIVE_PROMPT to select the production default. Keep experimental
variants here, or pass a prompt string directly to review_inventory(...).
"""

PROMPTS = {
    "original_v1": {
        "name": "Original HomERP",
        "description": "Original inventory enrichment prompt.",
        "text": (
            "Estimate missing food bulk density (g/ml) and typical individual "
            "edible item mass (g), with absolute uncertainty in same units. "
            "Return null when not applicable or ambiguous. For products commonly "
            "sold in standard packages, estimate net contents in grams per package "
            "when the preferred unit is item, or when the product clearly denotes "
            "a packaged food and recipes may count packages. Australian tinned "
            "tomatoes and chickpeas commonly have 400 g net contents; use "
            "product-specific typical sizes, not a universal 400 g rule. Exclude "
            "packaging and use net rather than drained mass. Allow for package "
            "size variation in uncertainty; return null if no reasonable estimate "
            "exists. Do not infer density for discrete produce unless meaningful. "
            "Preserve existing values. Give brief rationale. Return each ID once."
        ),
    },
    "balanced_v1": {
        "name": "Balanced food conversions",
        "description": "Individual-item weights plus practical package and drained-yield conversions.",
        "text": 'Estimate missing food bulk density (g/ml) and typical individual edible item mass (g), with absolute uncertainty in same units. Return null when not applicable or ambiguous. For products commonly sold in standard packages, estimate net contents in grams per package when the preferred unit is item, or when the product clearly denotes a packaged food and recipes may count packages. Australian tinned tomatoes and chickpeas commonly have 400 g net contents; use product-specific typical sizes, not a universal 400 g rule. Exclude packaging and use net rather than drained mass. Allow for package size variation in uncertainty; return null if no reasonable estimate exists. Do not infer density for discrete produce unless meaningful. Preserve existing values. Give brief rationale. Return each ID once.',
    },
    "experimental": {
        "name": "Experimental",
        "description": "A placeholder for the next prompt under development.",
        "text": "",
    },
}

# Change this key to switch the default used by review_inventory().
ACTIVE_PROMPT = "balanced_v1"

if ACTIVE_PROMPT not in PROMPTS:
    raise ValueError(f"Unknown ACTIVE_PROMPT: {ACTIVE_PROMPT}")

DEFAULT_PROMPT = PROMPTS[ACTIVE_PROMPT]["text"]
DEFAULT_PROMPT_ID = ACTIVE_PROMPT

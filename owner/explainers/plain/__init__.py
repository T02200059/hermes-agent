"""[owner] plain — /plain: active review of the latest turn + plain-language rewrite.

Manual only. Automatic triggering was measured and rejected: over the last two
months of non-report turns the user asked for a plain-language version 0 times,
while asking to "expand" 24 times — an auto path would have been pure noise.

No heuristic detector either: readability / undefined-term / missing-unit
problems are semantic, and an L1 linter showed zero discrimination between
"user was confused" and "user asked a technical follow-up" turns.
"""

from owner.explainers.plain.command import handle_plain_command
from owner.explainers.plain.context import build_turn_context, load_turn_context
from owner.explainers.plain.explain import (
    explain,
    explain_async,
    needs_rewrite,
    verdict_of,
)
from owner.explainers.plain.prompt import (
    DEFAULT_LEVEL,
    FINDING_TAGS,
    LEVELS,
    PREFIX,
    cap_for,
    format_delivery,
    normalize_level,
)

__all__ = [
    "DEFAULT_LEVEL",
    "FINDING_TAGS",
    "LEVELS",
    "PREFIX",
    "build_turn_context",
    "cap_for",
    "explain",
    "explain_async",
    "format_delivery",
    "handle_plain_command",
    "load_turn_context",
    "needs_rewrite",
    "normalize_level",
    "verdict_of",
]

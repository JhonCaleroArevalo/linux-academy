"""Versioned scoring rules for Ranked assessments."""

from dataclasses import dataclass
from bisect import bisect_right

from .ranking import MEDALS, RANKS, ROMAN

RULE_VERSION = 4
HARDCORE_GAIN_TENTHS = 22
HARDCORE_TIMEOUT_FACTOR = 3
STREAK_BONUS_START = 10
FREE_STREAK_SHIELDS = 5
SHIELD_REDUCTION_PER_USE = 1
MAX_SHIELD_REDUCTION = 50
ABANDON_SURCHARGE = 100
ABANDON_PENALTIES = {1: 100, 2: 100, 3: 100, RULE_VERSION: ABANDON_SURCHARGE}
DECAY_GRACE_DAYS = 30
DECAY_PER_DAY = 500
THRESHOLDS = (*range(0, 87500, 2500), 88000, 90000, 92500, 95000, 100000)


@dataclass(frozen=True)
class AssessmentTerms:
    seconds: int
    win: int
    loss: int
    version: int = RULE_VERSION


STANDARD_SCORES = {"Normal": (200, 170), "Difficult": (300, 120)}


def hardcore_score(base_win):
    win = base_win * HARDCORE_GAIN_TENTHS // 10
    return win, win * HARDCORE_TIMEOUT_FACTOR


SCORES = {(tier, False): score for tier, score in STANDARD_SCORES.items()} | {
    (tier, True): hardcore_score(win) for tier, (win, _) in STANDARD_SCORES.items()
}


def abandonment_loss(timeout_loss, version=RULE_VERSION):
    return timeout_loss + ABANDON_PENALTIES[version]


def terms(evaluation, hardcore):
    position = evaluation["position"]
    if hardcore and (position <= 20 or evaluation.get("protected_intro")):
        raise ValueError("Hardcore is available from campaign position 21.")
    seconds = evaluation["base_seconds"]
    win, loss = SCORES[evaluation["difficulty"], hardcore]
    return AssessmentTerms(seconds // 2 if hardcore else seconds, win, loss)


def multiplier_tenths(streak):
    return 10 + max(0, streak - STREAK_BONUS_START)


PROTECTION_COSTS = ((5, 1), (10, 2), (20, 3), (25, 4), (30, 8), (35, 16))


def protection_cost(protected_defeats):
    return next((cost for last, cost in PROTECTION_COSTS if protected_defeats < last), 32)


def shield_reduction(used):
    return min(MAX_SHIELD_REDUCTION, max(0, used - FREE_STREAK_SHIELDS) * SHIELD_REDUCTION_PER_USE)


def reward(base, streak, version=RULE_VERSION, *, shields_used=0):
    if version not in ABANDON_PENALTIES:
        raise ValueError("Unknown assessment reward rules.")
    reduction = shield_reduction(shields_used) if version >= 4 else 0
    bonus_steps = multiplier_tenths(streak) - 10
    return base + base * bonus_steps * (100 - reduction) // 1000


def streak_bonus_policy():
    base = SCORES["Difficult", True][0]
    return {
        "bases": [SCORES["Normal", True][0], base],
        "base_wins": STREAK_BONUS_START,
        "bonus_step": "0.1",
        "free_shields": FREE_STREAK_SHIELDS,
        "protection_costs": [*PROTECTION_COSTS, (None, 32)],
        "points_per_shield": SHIELD_REDUCTION_PER_USE,
        "max_reduction": MAX_SHIELD_REDUCTION,
        "example": {"base": base, "wins": 100, "used": 30, "reduction": shield_reduction(30),
                    "bonus": reward(base, 100) - base, "mmr": reward(base, 100, shields_used=30)},
    }


def decay_intervals(inactive_seconds):
    return max(0, inactive_seconds // 86400 - DECAY_GRACE_DAYS)


def standing(mmr):
    if mmr < 0:
        raise ValueError("MMR cannot be negative.")
    division = bisect_right(THRESHOLDS, mmr) - 1
    rank, star = divmod(division, 5)
    return {"name": RANKS[rank], "subdivision": ROMAN[star], "stars": star + 1,
            "medal": MEDALS[rank]}

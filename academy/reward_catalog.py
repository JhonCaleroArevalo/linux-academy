"""Permanent achievement and reward definitions for the free edition."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Achievement:
    id: str
    name: str
    category: str
    requirement: str
    shields: int
    thresholds: tuple
    minimum_catalog: int = 0


ICONS = {
    "Mastery": "terminal-2",
    "Hardcore": "target",
    "Speed": "hourglass",
    "Independence": "book-2",
    "Dedication": "history",
    "Resilience": "shield",
    "Legacy": "circle-check",
}


def achievement(category, key, name, requirement, shields, *thresholds, minimum_catalog=0):
    return Achievement(key, name, category, requirement, shields, thresholds, minimum_catalog)


def mastery(key, name, count, shields):
    requirement = "Complete your first required activity." if count == 1 else f"Complete {count:,} distinct required activities."
    return achievement("Mastery", f"mastery.{key}", name, requirement, shields,
                       ("required", count), minimum_catalog=count)


def hardcore(count, name, shields):
    return achievement("Hardcore", f"hardcore.{count}", name, f"Reach a Hardcore streak of ×{count}.",
                       shields, ("hardcore", count))


def independent(count, name, shields):
    return achievement("Independence", f"independence.{count}", name,
                       f"Win {count} consecutive assessments without Academy hints or guided Pipeline runs.",
                       shields, ("independent", count))


def dedication(count, name, shields):
    return achievement("Dedication", f"dedication.{count}", name, f"Sign in on {count} consecutive UTC days.",
                       shields, ("sign_in_streak", count))


ACHIEVEMENTS = (
    mastery("first", "Hello, World", 1, 1),
    mastery("25", "Bash Apprentice", 25, 2),
    mastery("50", "Shell Adept", 50, 3),
    mastery("100", "Centurion", 100, 4),
    mastery("200", "Command Architect", 200, 7),
    mastery("400", "Linux Veteran", 400, 14),
    mastery("800", "Walking Manual", 800, 22),
    mastery("1600", "The Human Kernel", 1600, 35),
    achievement("Hardcore", "hardcore.first", "First Blood", "Win your first Hardcore assessment.", 2, ("hardcore_wins", 1)),
    hardcore(5, "Awakening", 1),
    hardcore(15, "Unbreakable", 2),
    hardcore(30, "Super Hardcore", 4),
    hardcore(50, "Relentless", 10),
    hardcore(100, "Immortal", 16),
    hardcore(200, "Beyond Human", 25),
    achievement("Hardcore", "hardcore.perfect-100", "Deathless",
                "Win 100 consecutive Hardcore assessments without any defeat.", 22, ("perfect_hardcore", 100)),
    achievement("Hardcore", "hardcore.five-chapters", "On Call",
                "Win at least one Hardcore assessment in each of five different career chapters.", 7, ("hardcore_chapters", 5)),
    achievement("Speed", "speed.first-half", "Fast Fingers", "Win an assessment using less than 50% of its time.", 1, ("speed50", 1)),
    achievement("Speed", "speed.five-30", "Lightning Reflexes",
                "Win five consecutive assessments using less than 30% of the time on each.", 4, ("speed30", 5)),
    achievement("Speed", "speed.ten-50", "Before the Clock",
                "Win ten consecutive assessments using less than 50% of the time on each.", 4, ("speed50", 10)),
    achievement("Speed", "speed.twenty-40", "Speed Demon",
                "Win twenty consecutive assessments using less than 40% of the time on each.", 12, ("speed40", 20)),
    achievement("Speed", "speed.difficult-20", "Race Condition",
                "Win a Difficult assessment using less than 20% of its time.", 4, ("difficult20", 1)),
    achievement("Speed", "speed.four-chapters", "Clockwork",
                "Win an assessment using less than 50% of its time in each of four different career chapters.", 6, ("speed_chapters", 4)),
    achievement("Speed", "speed.five-difficult-30", "Lightspeed",
                "Win five consecutive Difficult assessments using less than 30% of the time on each.", 12, ("difficult30", 5)),
    independent(5, "No Handholding", 1),
    independent(15, "Self-Taught", 3),
    independent(30, "Independent Mind", 7),
    independent(50, "I Am the Manual", 12),
    independent(100, "Absolute Autonomy", 20),
    achievement("Independence", "independence.difficult-20", "Trust Yourself",
                "Win 20 distinct Difficult assessments without Academy hints or guided Pipeline runs.", 10, ("independent_difficult", 20)),
    dedication(3, "I'll Be Back", 1),
    dedication(5, "Daily Daemon", 2),
    dedication(7, "One Week, One Shell", 3),
    dedication(15, "Persistent Process", 5),
    dedication(30, "Always Running", 10),
    dedication(90, "System Uptime", 16),
    dedication(365, "Eternal Daemon", 30),
    achievement("Resilience", "resilience.clean-20", "Green Check",
                "Win 20 distinct assessments on the first validation.", 4, ("clean", 20)),
    achievement("Resilience", "resilience.clean-difficult-10", "Safety Net",
                "Win 10 distinct Difficult assessments on the first validation.", 5, ("clean_difficult", 10)),
    achievement("Resilience", "resilience.clean-eight-chapters", "Fail-Safe",
                "Win an assessment on the first validation in each of eight different career chapters.", 12, ("clean_chapters", 8)),
    achievement("Resilience", "resilience.difficult-five-days", "Five Nines",
                "Win at least one Difficult assessment on each of five distinct UTC days.", 6, ("difficult_days", 5)),
    achievement("Resilience", "resilience.service-reliability", "Service Restored",
                "Complete all required activities in Service Reliability.", 5, ("chapter.service-reliability", 1)),
    achievement("Resilience", "resilience.incident-15", "Incident Ready",
                "Win 15 distinct Difficult assessments in Infrastructure Incidents.", 10, ("difficult.infrastructure-incidents", 15)),
    achievement("Resilience", "resilience.platform-4", "Platform Verified",
                "Win four distinct Difficult assessments in Platform Assurance.", 7, ("difficult.platform-assurance", 4)),
    achievement("Legacy", "legacy.perfect-20", "Flawless",
                "Win 20 consecutive competitive assessments.", 5, ("perfect", 20)),
    achievement("Legacy", "legacy.perfect-50", "Perfectionist",
                "Win 50 consecutive competitive assessments.", 12, ("perfect", 50)),
    achievement("Legacy", "legacy.dual-50", "Dual Boot",
                "Win 50 Standard-mode assessments and 50 Hardcore assessments.", 16, ("standard_wins", 50), ("hardcore_wins", 50)),
    achievement("Legacy", "legacy.complete", "The Completionist",
                "Complete every required activity and optional review in the published catalog.", 25, ("catalog_complete", 1)),
    achievement("Legacy", "legacy.root", "The Chosen One",
                "Reach ROOT I or above on earned competitive MMR.", 12, ("root", 1)),
    achievement("Legacy", "legacy.root-complete", "Living Legend",
                "Earn ROOT and complete every required activity and optional review in the published catalog.", 30,
                ("root", 1), ("catalog_complete", 1)),
)

BY_ID = {item.id: item for item in ACHIEVEMENTS}
CATEGORIES = tuple(ICONS)

if (len(BY_ID) != len(ACHIEVEMENTS) or any(item.category not in ICONS or item.shields < 1
                                        or not item.thresholds for item in ACHIEVEMENTS)):
    raise ValueError("Invalid achievement catalog")

DAILY = (
    ("sign_in", "Daily Login", "Sign in to Academy.", 1),
    ("complete", "Warm Up", "Complete three new required activities.", 3),
    ("fast", "Quick Thinker", "Win three new assessments using less than 75% of the time on each.", 3),
    ("independent", "Self-Reliant", "Complete three new required activities without Academy hints or guided Pipeline runs.", 3),
    ("duty", "Daily Duty", "Complete five new required activities.", 5),
)
STATIC_COUNTS = {10: 1, 100: 3, 200: 3, 400: 5, 800: 5, 1000: 5, 1600: 5}
HARDCORE_MILESTONES = {5: 1, 15: 1, 30: 5}
SOURCES = {
    "rapid_fire": "Rapid Fire",
    "daily": "Daily Rewards",
    "static": "Static Rewards",
    "hardcore": "Hardcore Streak Rewards",
    "achievement": "Achievement Rewards",
}

"""Validate the shared catalog's professional chapters and introductory scope."""

import re


def validate_career(career, units, reviews):
    if career.keys() != {"chapters", "intro_boundary", "protected_intro"}:
        raise ValueError("Invalid career metadata")
    chapters = career["chapters"]
    if not isinstance(chapters, list) or not chapters:
        raise ValueError("The career needs at least one chapter")
    fields = {"id", "role", "title", "responsibility", "card", "units"}
    chapter_ids = set()
    unit_ids = []
    for chapter in chapters:
        if not fields <= chapter.keys() <= fields | {"image"}:
            raise ValueError("Invalid career chapter fields")
        if any(not isinstance(chapter[name], str) or not chapter[name].strip() for name in fields - {"units"}):
            raise ValueError("Invalid career chapter text")
        key = chapter["id"]
        if key in chapter_ids or not re.fullmatch(r"[a-z][a-z0-9-]*", key):
            raise ValueError("Invalid career chapter ID")
        if "image" in chapter and not re.fullmatch(r"career-[a-z0-9-]+\.(?:webp|png|jpg)", chapter["image"]):
            raise ValueError("Invalid career chapter image")
        if not isinstance(chapter["units"], list) or not chapter["units"]:
            raise ValueError("A career chapter must contain a unit")
        chapter_ids.add(key)
        unit_ids.extend(chapter["units"])
    if unit_ids != [unit["unit"] for unit in units] or any(not unit["exercises"] for unit in units):
        raise ValueError("Career chapters must cover the ordered curriculum")
    activities = [item for unit in units for item in unit["exercises"]]
    ids = [item["id"] for item in activities]
    boundary = career["intro_boundary"]
    if boundary not in ids or career["protected_intro"] != ids[:ids.index(boundary)]:
        raise ValueError("The protected introduction must precede its published boundary")
    protected = set(career["protected_intro"])
    for item in activities + reviews:
        context = item["brief"]["context"]
        if not isinstance(context, str) or not context.strip():
            raise ValueError(f"Missing operational context for {item['id']}")
    for item in activities:
        evaluation = item["evaluation"]
        if evaluation["position"] <= 20 and item["id"] not in protected:
            raise ValueError("The original introductory activities must remain protected")
        if item["id"] in protected and evaluation["base_seconds"] < 300:
            raise ValueError("A protected introductory activity requires at least 300 seconds")

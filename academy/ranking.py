RANKS = ("Initiate", "Operator", "Sentinel", "Daemon", "Warden", "Architect", "Sovereign", "ROOT")
MEDALS = tuple(f"medal-academy-{art}.webp" for art in (
    "herald", "guardian", "crusader", "archon", "legend", "ancient", "divine", "immortal",
))
ROMAN = ("I", "II", "III", "IV", "V")


def rank(completed, total):
    if not 0 <= completed <= total or not total:
        raise ValueError("Invalid curriculum progress")
    division = min(39, completed * 40 // total)
    index, stars = divmod(division, 5)
    next_at = ((division + 1) * total + 39) // 40 if division < 39 else None
    next_standing = None
    if next_at is not None:
        next_rank, next_star = divmod(min(39, next_at * 40 // total), 5)
        next_standing = {"name": RANKS[next_rank], "subdivision": ROMAN[next_star],
                         "remaining": next_at - completed}
    return {"next": next_standing, "name": RANKS[index], "index": index, "stars": stars + 1,
            "subdivision": ROMAN[stars], "percent": completed * 100 // total, "medal": MEDALS[index]}

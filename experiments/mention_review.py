"""Experimental review decisions and exact-boundary workload counts."""

from collections import Counter


def title_choice(text, row, spans, titles):
    """Choose a shorter boundary only when the aligned detector supplies both parts."""
    if any(x < b and y > a for x, y in spans for a, b in row["non_person_ranges"]):
        return "non_person_conflict", None
    relevant = [
        m
        for m in row["mentions"]
        if m["title_surface"]
        and any(x < m["end_offset"] and y > m["start_offset"] for x, y in spans)
    ]
    if len(relevant) > 1:
        return "competing_titles", None
    if relevant:
        (mention,) = relevant
        full = mention["start_offset"], mention["end_offset"]
        name = mention["name_start_offset"], mention["name_end_offset"]
        title = mention["title_surface"]
        if title.isalpha() and mention["title_start_offset"] == full[0]:
            return "ambiguous_prefix", None
        if " ".join(title.split()).casefold() not in titles:
            return "unverified_title", None
        if set(spans) == {full, name}:
            return "explicit_title", name
        if set(spans) != {name}:
            return "competing_title_boundary", None
    if len(spans) == 2:
        (a, b), (x, y) = sorted(spans)
        prefix = " ".join(text[a:x].split()).casefold()
        if a < x and b == y and prefix in titles:
            return "unsplit_prefix", None
    return None, None


def screen_groups(text, row, groups, titles, *, use_titles):
    """Keep vetoed groups out of the existing resolver and its agreement anchors."""
    allowed = []
    for group in groups:
        spans = [(c["start"], c["end"]) for c in group["candidates"]]
        reason, choice = title_choice(text, row, spans, titles)
        if reason is None:
            allowed.append(group)
        elif choice and use_titles:
            group.update(status="rule", selected=[list(choice)], rule=reason)
        else:
            group.update(status="review", selected=[], reason=reason)
    return allowed


def workload(items, ref):
    total = Counter(
        review_groups=0,
        review_mentions=0,
        incorrect_accepts=0,
        incorrect_exclusions=0,
        missed_without_proposal=0,
    )
    for item in items:
        row = ref[item["archive_item_id"]]
        skipped = [(m["start"], m["end"]) for m in row.get("ignore_spans", [])]
        gold = {
            (m["start"], m["end"])
            for m in row["mentions"]
            if not m.get("exclude_from_scoring")
        }
        unseen = gold.copy()
        unlocated = gold.copy()
        for group in item["groups"]:
            a, b = group["start"], group["end"]
            expected = {(x, y) for x, y in gold if x < b and a < y}
            unlocated.difference_update(expected)
            for c in group["candidates"]:
                unseen.discard((c["start"], c["end"]))
            if group["status"] == "review":
                total["review_groups"] += 1
                total["review_mentions"] += len(expected)
            elif group["status"] == "excluded":
                total["incorrect_exclusions"] += len(expected)
            else:
                selected = {
                    (s, e)
                    for s, e in group["selected"]
                    if not any(s < y and e > x for x, y in skipped)
                }
                total["incorrect_accepts"] += len(selected - gold)
                total["incorrect_exclusions"] += len(expected - selected)
        total["missed_without_proposal"] += len(unseen)
        total["missed_without_overlap"] += len(unlocated)
    return total

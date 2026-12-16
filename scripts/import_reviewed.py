#!/usr/bin/env python3
"""Import an explicit human-approved edition after validation."""
import argparse
import sys
from datetime import date, datetime
import re

from update_weekly import ROOT, TZ, direct_url, normalized_url, read, title_key, write


def chinese(text, minimum):
    return isinstance(text, str) and len(re.findall(r"[\u3400-\u9fff]", text)) >= minimum


def nonempty(text):
    return isinstance(text, str) and bool(text.strip())


def check(doc, today):
    if not isinstance(doc, dict):
        return ["The JSON root must be an object"]
    errors = []
    week = doc.get("id", "")
    match = re.fullmatch(r"(20\d{2})-W(\d{2})", week) if isinstance(week, str) else None
    try:
        if not match:
            raise ValueError
        date.fromisocalendar(int(match[1]), int(match[2]), 1)
    except ValueError:
        errors.append("id must be a valid ISO YYYY-Www")
    if doc.get("approved_by_editor") is not True:
        errors.append("approved_by_editor must be the boolean true after human review")
    if not chinese(doc.get("headline"), 10) or not chinese(doc.get("summary"), 20):
        errors.append("headline or summary has insufficient Chinese text")
    news = doc.get("news")
    if not isinstance(news, list) or not 1 <= len(news) <= 12:
        errors.append("news must have 1–12 records")
        news = []
    urls, titles, ids = set(), set(), set()
    fields = (("title", 8), ("takeaway", 14), ("description", 22), ("impact", 15), ("verification", 12))
    for index, item in enumerate(news, 1):
        head = f"news[{index}]"
        if not isinstance(item, dict):
            errors.append(f"{head} must be an object")
            continue
        for field, minimum in fields:
            if not chinese(item.get(field), minimum):
                errors.append(f"{head}.{field} has insufficient Chinese text")
        identifier = item.get("id")
        if not nonempty(identifier) or identifier in ids:
            errors.append(f"{head} needs a distinct id")
        else:
            ids.add(identifier)
        if not nonempty(item.get("source")) or not nonempty(item.get("original_title")):
            errors.append(f"{head} needs source and original_title")
        url = item.get("url")
        if not isinstance(url, str) or not direct_url(url):
            errors.append(f"{head} needs a direct original HTTPS URL")
        else:
            canonical = normalized_url(url)
            title = title_key(item.get("original_title") or "") if nonempty(item.get("original_title")) else ""
            if canonical in urls or (title and title in titles):
                errors.append(f"{head} duplicates a source URL or original title")
            urls.add(canonical)
            titles.add(title)
        if any(re.search(r"待查核|待核實|待人工|未經審核|尚未核對|RSS 標題|pending|unverified",
                         str(item.get(key, "")), re.I) for key in ("type", "review_status")):
            errors.append(f"{head} still carries an unverified status")
        value = item.get("date")
        try:
            if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
                raise ValueError
            if date.fromisoformat(value) > today:
                raise ValueError
        except ValueError:
            errors.append(f"{head}.date must be a valid non-future YYYY-MM-DD")
    actions = doc.get("actions", [])
    if not isinstance(actions, list):
        errors.append("actions must be an array")
    else:
        for index, action in enumerate(actions, 1):
            if not isinstance(action, dict) or not chinese(action.get("title"), 4) or not chinese(action.get("method"), 12):
                errors.append(f"actions[{index}] is incomplete")
    return errors


def build_edition(data, db, today):
    edition = {k: v for k, v in data.items() if k not in ("approved_by_editor", "reviewer_notes")}
    edition.update(status="人工審核完成｜繁體中文深度解析", review_status="human_approved")
    previous = next((e for e in db["editions"] if e.get("id") == edition["id"]), None)
    edition["published"] = previous["published"] if previous else today.isoformat()
    edition.setdefault("title", edition["id"] + "｜印刷與燙金箔技術週報")
    edition.setdefault("period", "請參考新聞日期")
    edition.setdefault("competitors", db["editions"][0].get("competitors", []) if db["editions"] else [])
    edition.setdefault("actions", [])
    edition.setdefault("lesson", db["editions"][0].get("lesson") if db["editions"] else None)
    edition.setdefault("background", [])
    for item in edition["news"]:
        item.setdefault("category", "印刷與燙金技術")
        item.setdefault("brand", item["source"])
        item.setdefault("type", "已人工核對來源｜編輯分析")
        item.setdefault("level", "medium")
    return edition, previous


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", default="data/reviewed_import.json")
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--replace-edition", action="store_true")
    args = parser.parse_args()
    today = datetime.now(TZ).date()
    try:
        data = read(ROOT / args.input)
        path = ROOT / "data/issues.json"
        db = read(path)
    except (OSError, ValueError) as exc:
        raise SystemExit(f"Cannot load JSON: {exc}")
    errors = check(data, today)
    if errors:
        for error in errors:
            print("INVALID:", error, file=sys.stderr)
        raise SystemExit(1)
    edition, previous = build_edition(data, db, today)
    if args.check or previous == edition:
        print("CHECK_OK" if args.check else "ALREADY_IMPORTED", edition["id"], len(edition["news"]))
        return
    if previous and not args.replace_edition:
        raise SystemExit("Edition already exists; use --replace-edition only for a complete reviewed replacement.")
    db["editions"] = [e for e in db["editions"] if e.get("id") != edition["id"]]
    db["editions"].insert(0, edition)
    db["generated"] = today.isoformat()
    write(path, db)
    print("IMPORTED", edition["id"], len(edition["news"]))


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""Collect public leads. Only reviewed_import can publish an edition."""
import argparse
import hashlib
import json
import random
import re
import sys
import time
import unicodedata
import urllib.error
import urllib.parse as urlparse
import urllib.request
import xml.etree.ElementTree as ET
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from html import unescape
from html.parser import HTMLParser
from pathlib import Path
from tempfile import NamedTemporaryFile
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
TZ = ZoneInfo("Asia/Taipei")
FALLBACK_TARGET = 6
MAX_ATTEMPTS = 3
MAX_WAIT = 20
MAX_BYTES = 2_500_000

HOT = "熱燙與裝飾"
COLD = "冷燙與應用"
DIGITAL = "數位燙金"
QUALITY = "印刷與品質"
COMPETITOR = "競品動態"
TOPICS = {
    COLD: r"\bcold[- ](?:foil(?:ing)?|transfer)\b|冷燙",
    DIGITAL: r"\b(?:digital (?:foil(?:ing)?|cold foil|embellish\w+|hot stamping)|toner foil(?:ing)?)\b|數位燙",
    HOT: r"\b(?:hot[- ]foil(?:ing)?|hot[- ]stamp(?:ing)?|(?:transfer|stamping|decorative) foils?|foil(?:ing)? (?:stamp(?:ing)?|embossing|decorat\w+)|print embellish\w+)\b|熱燙|燙金|箔轉印",
}
PROCESS = re.compile(
    r"\b(?:uv[- ]cur\w+|uv[- ](?:ink|adhesive)s?|(?:print|inline) inspection|"
    r"flexographic press(?:es)?|(?:label|offset) press(?:es)?|printbar|"
    r"metalli[sz]ed (?:film|pet)|(?:printing|converting) equipment|die[- ]cut\w+)\b", re.I)
CONTEXT = re.compile(r"\b(?:print\w*|label\w*|packag\w*|carton\w*|flexo\w*|offset|converting)\b", re.I)
NOISE = re.compile(
    r"\b(?:market (?:size|report|forecast)|forecast to 20\d\d|stock price|football|hockey|"
    r"bitcoin|aluminium foil roll|kitchen foil|cardmaking|scrapbook\w*|stampin[’']? up)\b", re.I)

@dataclass(frozen=True)
class Feed:
    name: str
    url: str
    kind: str = "industry"
    official_domain: str = ""
    format: str = "rss"


DIRECT = (
    Feed("PostPress", "https://postpressmag.com/feed/"),
    Feed("Packaging Impressions", "https://www.packagingimpressions.com/feed/"),
    Feed("Printing Impressions", "https://www.piworld.com/feed/"),
    Feed("The Packaging Portal", "https://www.thepackagingportal.com/feed/"),
    Feed("Foilco", "https://www.foilco.com/feed/", "official"),
    Feed("LEONHARD KURZ", "https://www.kurz-world.com/en/newsroom/press/", "kurz"),
)
WP_ARCHIVES = tuple(feed for feed in DIRECT if feed.name != "The Packaging Portal" and feed.kind != "kurz")
QUERIES = (
    ('"hot stamping" foil printing', ""),
    ('"cold foil" OR "cold transfer" printing', ""),
    ('"digital embellishment" OR "digital foil" packaging', ""),
    ('"UV curing" OR "print inspection" packaging printing', ""),
    ('site:labelsandlabeling.com foil OR embellishment', ""),
    ('site:apitransfer.com foil OR transfer', "apitransfer.com"),
    ('site:katani.co.jp foil OR stamping', "katani.co.jp"),
)
REVIEW_STEPS = [
    "開啟原文並核對發布日期、產品型號和可查證事實；搜尋轉址須換成直接原文網址。",
    "校對臺灣繁體中文，檢查重複報導，區分廠商宣稱與已驗證事實。",
    "完成編輯核准後，以 GitHub Actions 匯入正式週報。",
]


def clean(value):
    return re.sub(r"\s+", " ", unescape(re.sub(r"<[^>]+>", " ", value or ""))).strip()


def weeks(start, end):
    return f"{start.isocalendar().year}-W{start.isocalendar().week:02d}" if (
        start.weekday() == 0 and end == start + timedelta(days=6)
    ) else f"{start.isoformat()}_to_{end.isoformat()}"


def week_range(today):
    monday = today - timedelta(days=today.weekday())
    return monday - timedelta(days=7), monday - timedelta(days=1)


def normalized_url(url):
    try:
        parts = urlparse.urlsplit(url)
        if parts.scheme != "https" or not parts.hostname or parts.username or parts.password:
            return ""
        if parts.port not in (None, 443):
            return ""
    except ValueError:
        return ""
    query = [(key, val) for key, val in urlparse.parse_qsl(parts.query, keep_blank_values=True)
             if not key.lower().startswith("utm_") and key.lower() not in {"fbclid", "gclid", "oc"}]
    return urlparse.urlunsplit(("https", parts.hostname.removeprefix("www."),
                              parts.path.rstrip("/") or "/", urlparse.urlencode(sorted(query)), ""))


def direct_url(url):
    normalized = normalized_url(url)
    if not normalized:
        return False
    parts = urlparse.urlsplit(normalized)
    google = parts.hostname == "google.com" or parts.hostname.startswith("news.google.")
    bing = parts.hostname == "bing.com" and parts.path.lower() in {"/news/apiclick.aspx", "/news/search"}
    return not (google or bing)


def title_key(title):
    return re.sub(r"[\W_]+", "", unicodedata.normalize("NFKC", title).casefold())


def relevance(title, summary, publisher):
    subject = f"{title} {summary}"
    if NOISE.search(title) or publisher.casefold() == "indexbox":
        return "", 0
    for category, pattern in TOPICS.items():
        if re.search(pattern, title, re.I):
            return category, 4
        if re.search(pattern, summary, re.I) and CONTEXT.search(subject):
            return category, 3
    if PROCESS.search(title) and CONTEXT.search(subject):
        return QUALITY, 2
    return "", 0


def retry_after(value, now):
    if not value:
        return None
    if re.fullmatch(r"[0-9]+", value) and len(value) <= 10:
        return int(value)
    try:
        return max(0, (parsedate_to_datetime(value) - now).total_seconds())
    except (TypeError, ValueError, OverflowError):
        return None


class Fetcher:
    def __init__(self, fetch=urllib.request.urlopen, sleep=time.sleep, clock=time.monotonic):
        self.fetch = fetch
        self.sleep = sleep
        self.clock = clock
        self.cooldown = {}

    def __call__(self, endpoint):
        host = urlparse.urlsplit(endpoint).hostname
        if self.cooldown.get(host, 0) > self.clock():
            raise RuntimeError("略過同站請求｜HTTP 429／伺服器要求暫緩")
        req = urllib.request.Request(endpoint, headers={"User-Agent": "FoilTechIntelligence RSS/1.0"})
        for attempt in range(MAX_ATTEMPTS):
            delay = 2 ** attempt + random.uniform(0, 0.5)
            try:
                with self.fetch(req, timeout=12) as response:
                    body = response.read(MAX_BYTES + 1)
                if len(body) > MAX_BYTES:
                    raise ValueError("來源回應超過大小上限")
                return body
            except urllib.error.HTTPError as exc:
                requested = retry_after(exc.headers.get("Retry-After") if exc.headers else None,
                                        datetime.now(timezone.utc))
                exc.close()
                if exc.code not in {429, 500, 502, 503, 504}:
                    raise
                if requested is not None:
                    delay = max(delay, requested)
                if delay > MAX_WAIT or attempt == MAX_ATTEMPTS - 1:
                    if exc.code == 429 or requested is not None:
                        self.cooldown[host] = self.clock() + max(60, delay)
                    raise
            except (TimeoutError, urllib.error.URLError):
                if attempt == MAX_ATTEMPTS - 1:
                    raise
            self.sleep(delay)


class KurzPress(HTMLParser):
    """Parse the English newsroom cards and keep the publisher's calendar date."""
    def __init__(self):
        super().__init__()
        self.cards = []
        self.card = {}
        self.field = ""

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "div" and attrs.get("id", "").startswith("enfn"):
            self.card = {"url": "", "title": "", "date": ""}
        if not self.card:
            return
        if tag == "a" and attrs.get("href", "").startswith("/en/newsroom/press/"):
            self.card["url"] = urlparse.urljoin(DIRECT[-1].url, attrs["href"])
        if tag == "h3":
            self.field = "title"
        if tag == "h4" and "small" in attrs.get("class", "").split():
            self.field = "date"

    def handle_data(self, data):
        if self.field and self.card:
            self.card[self.field] += data

    def handle_endtag(self, tag):
        if tag == "h3":
            self.field = ""
        if tag == "h4" and self.field == "date":
            self.field = ""
            try:
                day = datetime.strptime(clean(self.card["date"]), "%d/%m/%Y").date().isoformat()
            except ValueError:
                return
            if self.card["url"] and self.card["title"]:
                self.cards.append((clean(self.card["title"]), self.card["url"], day, "LEONHARD KURZ", ""))
            self.card = {}


def feed_rows(feed, body):
    if feed.format == "wordpress":
        posts = json.loads(body)
        if not isinstance(posts, list):
            raise ValueError("來源未回傳文章清單")
        return [(clean(post["title"]["rendered"]), post["link"],
                 post["date_gmt"] + "Z" if post.get("date_gmt") else post["date"][:10],
                 feed.name.removesuffix("｜日期索引"), clean(post.get("excerpt", {}).get("rendered")))
                for post in posts]
    if feed.kind == "kurz":
        parser = KurzPress()
        parser.feed(body.decode("utf-8"))
        if not parser.cards:
            raise ValueError("KURZ 新聞卡片結構無法辨識")
        return parser.cards
    root = ET.fromstring(body)
    for element in root.iter():
        element.tag = element.tag.rsplit("}", 1)[-1]
    if root.tag not in {"rss", "feed", "RDF"}:
        raise ValueError("來源未回傳 RSS／Atom")
    result = []
    for row in root.findall(".//item") + root.findall("./entry"):
        links = [link for link in row.findall("link") if link.get("rel", "alternate") == "alternate"]
        link = next((link.get("href") or link.text for link in links if link.get("href") or link.text), "")
        source = row.findtext("source") or row.findtext("Source") or feed.name
        result.append((clean("".join(row.find("title").itertext())) if row.find("title") is not None else "",
                       clean(link), clean(row.findtext("pubDate") or row.findtext("published") or row.findtext("date")),
                       clean(source), clean(row.findtext("description") or row.findtext("summary"))))
    return result


def published_day(value):
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        return date.fromisoformat(value)
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        moment = parsedate_to_datetime(value)
    return moment.replace(tzinfo=moment.tzinfo or timezone.utc).astimezone(TZ).date()


def archive_feeds(start, end):
    # Ask for one bounded page. Apply the exact Taipei window after parsing.
    params = urlparse.urlencode({
        "after": f"{start - timedelta(days=1)}T00:00:00",
        "before": f"{end + timedelta(days=2)}T00:00:00",
        "per_page": 100, "_fields": "date,date_gmt,link,title,excerpt",
    })
    for feed in WP_ARCHIVES:
        endpoint = urlparse.urljoin(feed.url, "/wp-json/wp/v2/posts") + "?" + params
        yield Feed(f"{feed.name}｜日期索引", endpoint, feed.kind, format="wordpress")


def search_feeds(engine, start, end):
    until = end + timedelta(days=1)
    for keyword, official in QUERIES:
        if engine == "Google":
            endpoint = "https://news.google.com/rss/search?"
            params = {"q": f"{keyword} after:{start - timedelta(days=1)} before:{until}",
                      "hl": "en-US", "gl": "US", "ceid": "US:en"}
        else:
            endpoint = "https://www.bing.com/news/search?"
            params = {"q": keyword, "format": "rss", "setlang": "en-US"}
        yield Feed(f"{engine}｜{keyword}", endpoint + urlparse.urlencode(params), "search", official)


def bing_original(url):
    parts = urlparse.urlsplit(url)
    if parts.hostname in {"bing.com", "www.bing.com"} and parts.path.lower() == "/news/apiclick.aspx":
        return urlparse.parse_qs(parts.query).get("url", [url])[0]
    return url


def collect(start, end, fetch, already_reviewed=(), backfill=False):
    records, stats, errors = [], [], []

    def scan(feeds):
        for feed in feeds:
            counts = Counter()
            try:
                rows = feed_rows(feed, fetch(feed.url))
                counts["read"] = len(rows)
                if feed.format == "wordpress" and len(rows) == 100:
                    errors.append(f"{feed.name}：已達 100 筆查詢上限，較長區間可分週回補")
                for title, url, raw_date, publisher, summary in rows:
                    try:
                        day = published_day(raw_date)
                        url = bing_original(url)
                    except (TypeError, ValueError, OverflowError):
                        counts["invalid"] += 1
                        continue
                    if not normalized_url(url) or not title:
                        counts["invalid"] += 1
                        continue
                    if not start <= day <= end:
                        counts["outside"] += 1
                        continue
                    suffix = " - " + publisher
                    if title.casefold().endswith(suffix.casefold()):
                        title = title[:-len(suffix)]
                    category, score = relevance(title, summary, publisher)
                    if not score:
                        counts["low_relevance"] += 1
                        continue
                    domain = urlparse.urlsplit(url).hostname
                    kind = feed.kind
                    if kind == "kurz" or (feed.official_domain and
                            (domain == feed.official_domain or domain.endswith("." + feed.official_domain))):
                        kind = "official"
                    same_key = normalized_url(url)
                    records.append({
                        "id": "lead-" + hashlib.sha256(same_key.encode()).hexdigest()[:16],
                        "date": day.isoformat(), "category": COMPETITOR if kind == "official" else category,
                        "source": publisher, "source_type": kind, "via": feed.name, "url": url,
                        "original_title": title, "title_zh": "", "relevance_score": score,
                        "review_status": "待人工查核原文",
                        "translation_status": "待人工翻譯",
                        "verification": "請核對原文日期與內容；官方消息屬廠商公開宣稱。"
                        if kind == "official" else "新聞線索，請核對原文日期與內容。",
                    })
                    counts["matched"] += 1
                state = "ok"
            except (OSError, RuntimeError, ValueError, ET.ParseError, KeyError, TypeError) as exc:
                state = "error"
                errors.append(f"{feed.name}：{exc}")
            stats.append({"source": feed.name, "state": state, **counts})

    scan(DIRECT)
    if backfill or len(unique_records(records, already_reviewed)) < FALLBACK_TARGET:
        scan(archive_feeds(start, end))
    scan(search_feeds("Google", start, end))
    eligible = unique_records(records, already_reviewed)
    if len(eligible) < FALLBACK_TARGET or not any(s["state"] == "ok" for s in stats if s["source"].startswith("Google｜")):
        scan(search_feeds("Bing", start, end))
        eligible = unique_records(records, already_reviewed)
    return eligible, stats, errors


def unique_records(records, excluded=()):
    ordered = sorted(records, key=lambda n: (direct_url(n["url"]), n.get("source_type") == "official",
                                              n.get("relevance_score", 0), n["date"]), reverse=True)
    result, urls, titles = [], set(), set()
    for n in excluded:
        urls.add(normalized_url(n.get("url", "")))
        if n.get("original_title"):
            titles.add(title_key(n["original_title"]))
    for item in ordered:
        url, title = normalized_url(item["url"]), title_key(item["original_title"])
        if url in urls or title in titles:
            continue
        urls.add(url)
        titles.add(title)
        result.append(item)
    return result


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def write(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile("w", dir=path.parent, encoding="utf-8", delete=False) as output:
        temporary = Path(output.name)
        try:
            output.write(json.dumps(obj, ensure_ascii=False, indent=2) + "\n")
            output.close()
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def preserve_period(data, payload):
    archive = data / "pending_archive"
    latest_path = data / "pending_news.json"
    if latest_path.exists():
        latest = read(latest_path)
        key = latest.get("week_id", "")
        if re.fullmatch(r"20\d{2}-W\d{2}", key) and not (archive / f"{key}.json").exists():
            write(archive / f"{key}.json", latest)
    target = archive / f'{payload["week_id"]}.json'
    old = read(target) if target.exists() else {}
    prior = old.get("items", [])
    translations = {(title_key(n["original_title"]), n["original_title"]): n
                    for n in prior if n.get("title_zh")}
    # Keep prior results on partial or empty reruns, with preference for a direct publisher link.
    combined = unique_records(payload["items"] + prior)
    for item in combined:
        prev = translations.get((title_key(item["original_title"]), item["original_title"]))
        if prev and not item.get("title_zh"):
            item.update(title_zh=prev["title_zh"], translation_status=prev["translation_status"])
    payload["items"] = combined
    payload["status"] = "候選待人工查核" if combined else "此區間尚無可用候選"
    write(target, payload)
    if payload["scheduled_period"]:
        write(latest_path, payload)
    periods = []
    for path in sorted(archive.glob("*.json"), reverse=True):
        record = read(path)
        periods.append({"id": record["week_id"], "period": record["period"],
                        "count": len(record["items"]), "file": path.name})
    write(data / "pending_index.json", periods)
class OfflineTranslator:
    """Argos Translate en->zh, OpenCC Simplified->Traditional/Taiwan.
    If model download fails, leave English visible as original, not a fake translation.
    """

    def __init__(self):
        self.ready = False
        self.error = ""
        try:
            import argostranslate.package as pkg
            import argostranslate.translate as translate
            from opencc import OpenCC
            self.translate = translate
            self.converter = OpenCC("s2twp")
            installed = pkg.get_installed_packages()
            if not any(x.from_code == "en" and x.to_code == "zh" for x in installed):
                pkg.update_package_index()
                package = next((x for x in pkg.get_available_packages()
                                if x.from_code == "en" and x.to_code == "zh"), None)
                if package is None:
                    raise RuntimeError("no downloadable en-to-zh Argos model")
                pkg.install_from_path(package.download())
            self.ready = True
        except Exception as exc:
            self.error = str(exc)[:180]

    def convert(self, text):
        if not self.ready:
            return ""
        try:
            chinese = self.converter.convert(self.translate.translate(text, "en", "zh"))
            if len(re.findall(r"[\u3400-\u9fff]", chinese)) < 3:
                return ""
            return clean(chinese)
        except Exception:
            return ""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--no-translate", action="store_true")
    parser.add_argument("--from", dest="start", type=date.fromisoformat)
    parser.add_argument("--to", dest="end", type=date.fromisoformat)
    args = parser.parse_args()
    today = datetime.now(TZ).date()
    if bool(args.start) != bool(args.end):
        parser.error("--from and --to must be supplied together")
    start, end = (args.start, args.end) if args.start else week_range(today)
    if start > end or end > today or (end - start).days >= 31:
        parser.error("date range must be chronological, up to 31 days, and cannot end in the future")
    db = read(ROOT / "data/issues.json")
    reviewed = [n for edition in db["editions"] if edition.get("review_status") in {"reviewed", "human_approved"}
                for n in edition.get("news", [])]
    items, stats, errors = collect(start, end, Fetcher(), reviewed, backfill=bool(args.start))
    if items and not args.no_translate:
        translator = OfflineTranslator()
        if translator.error:
            errors.append(f"離線翻譯暫不可用：{translator.error}")
        for item in items:
            translated = translator.convert(item["original_title"])
            if translated:
                item.update(title_zh=translated, translation_status="離線機器初譯｜待人工校對")
    payload = {
        "week_id": weeks(start, end), "period": f"{start}–{end}",
        "collected_at": datetime.now(TZ).isoformat(timespec="seconds"),
        "source_method": "公開產業 RSS／競品官方公開消息／Google News RSS／Bing News RSS",
        "translation_method": "Argos Translate + OpenCC 臺灣繁體中文",
        "scheduled_period": not args.start, "items": items,
        "source_stats": stats, "errors": errors, "review_steps": REVIEW_STEPS,
    }
    mode = "DRY RUN" if args.dry_run else "COLLECTED"
    print(f'{mode} {payload["week_id"]}: {len(items)} eligible candidates; {len(errors)} warnings')
    for stat in stats:
        print(json.dumps(stat, ensure_ascii=False))
    for error in errors:
        print(f"WARN {error}", file=sys.stderr)
    if not args.dry_run:
        preserve_period(ROOT / "data", payload)
    if not any(s["state"] == "ok" for s in stats):
        raise SystemExit("All sources failed; inspect the source diagnostics.")


if __name__ == "__main__":
    main()

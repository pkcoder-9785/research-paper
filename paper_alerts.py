"""Email a digest of new arXiv papers that match the topics in config.toml.

Uses only the Python standard library.

  python paper_alerts.py                       fetch, email, remember what was sent
  python paper_alerts.py --preview out.html    write the email to a file; send nothing
"""
import argparse
import html
import json
import os
import re
import smtplib
import sys
import time
import tomllib
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, time as clock, timedelta, timezone
from email.message import EmailMessage
from itertools import zip_longest
from pathlib import Path

API = "https://export.arxiv.org/api/query"
NS = {
    "a": "http://www.w3.org/2005/Atom",
    "os": "http://a9.com/-/spec/opensearch/1.1/",
}
PAGE_SIZE = 500
REQUEST_GAP = 3.5  # arXiv allows one request every three seconds
RETRY_WAITS = (15, 60, 180, 300)
IST = timezone(timedelta(hours=5, minutes=30))

# A paper appears in the API one to four days after its submission date, so each
# run looks back further than the previous run and relies on seen.json to skip
# papers that were already handled.
LOOKBACK_DAYS = 5
FIRST_RUN_DAYS = 3
MAX_LOOKBACK_DAYS = 14
KEEP_SEEN_DAYS = 45

# Scheduled runs before this time (IST) do nothing. The day's new papers are out by then.
SEND_AFTER = clock(8, 45)


class FetchError(Exception):
    pass


# ---------- arXiv ----------

def http_get(url):
    request = urllib.request.Request(url, headers={"User-Agent": "paper-alerts/1.0"})
    with urllib.request.urlopen(request, timeout=60) as response:
        return response.read()


def parse_feed(data):
    root = ET.fromstring(data)
    total = int(root.findtext("os:totalResults", "0", NS))
    papers = []
    for entry in root.findall("a:entry", NS):
        link = entry.findtext("a:id", "", NS).strip()
        if "/abs/" not in link:  # arXiv reports errors as a feed entry
            raise FetchError("arXiv error: " + clean(entry.findtext("a:summary", "", NS)))
        papers.append({
            "id": re.sub(r"v\d+$", "", link.split("/abs/")[1]),
            "title": clean(entry.findtext("a:title", "", NS)),
            "abstract": clean(entry.findtext("a:summary", "", NS)),
            "authors": [clean(n.text or "") for n in entry.findall("a:author/a:name", NS)],
            "published": entry.findtext("a:published", "", NS)[:10],
        })
    return total, papers


def fetch_page(url, start):
    """Fetch one page, retrying outages and the empty pages arXiv sometimes returns."""
    for wait in (*RETRY_WAITS, None):
        try:
            total, papers = parse_feed(http_get(url))
            if papers or start >= total:
                return total, papers
            problem = f"empty page at {start} of {total}"
        except urllib.error.HTTPError as error:
            if error.code != 429 and error.code < 500:
                raise
            problem = f"HTTP {error.code}"
        except (OSError, ET.ParseError) as error:
            problem = str(error)
        if wait is None:
            raise FetchError(f"arXiv did not answer properly: {problem}")
        print(f"arXiv: {problem}; retrying in {wait}s", file=sys.stderr)
        time.sleep(wait)


def fetch_papers(categories, since, until):
    query = "({}) AND submittedDate:[{:%Y%m%d%H%M} TO {:%Y%m%d%H%M}]".format(
        " OR ".join(f"cat:{c}" for c in categories), since, until)
    found, start = {}, 0
    while True:
        url = API + "?" + urllib.parse.urlencode({
            "search_query": query, "start": start, "max_results": PAGE_SIZE,
            "sortBy": "submittedDate", "sortOrder": "descending"})
        total, papers = fetch_page(url, start)
        found.update((p["id"], p) for p in papers)
        start += len(papers)
        if not papers or start >= total:
            return list(found.values())
        time.sleep(REQUEST_GAP)


def clean(text):
    return " ".join(text.split())


# ---------- filter ----------

def keyword_pattern(keyword):
    words = [re.escape(w) for w in re.split(r"[\s-]+", keyword.strip()) if w]
    return re.compile(r"(?<!\w)" + r"[\s-]+".join(words) + r"s?(?!\w)", re.IGNORECASE)


def rank(papers, config):
    """Return the matching papers, taking the best of each topic in turn.

    Taking turns keeps a busy topic from pushing the others out of the email.
    """
    topics = {name: [keyword_pattern(k) for k in words if k.strip()]
              for name, words in config["topics"].items()}
    exclude = [keyword_pattern(k) for k in config.get("exclude", []) if k.strip()]
    matches = []
    for paper in papers:
        text = paper["title"] + "\n" + paper["abstract"]
        if any(p.search(text) for p in exclude):
            continue
        points_by_topic = {}
        for name, patterns in topics.items():
            points = sum(3 if p.search(paper["title"]) else 1
                         for p in patterns if p.search(text))
            if points:
                points_by_topic[name] = points
        if points_by_topic:
            names = sorted(points_by_topic, key=points_by_topic.get, reverse=True)
            matches.append({**paper, "topics": names, "score": sum(points_by_topic.values())})
    matches.sort(key=lambda p: (p["score"], p["published"], p["id"]), reverse=True)
    queues = [[p for p in matches if p["topics"][0] == name] for name in topics]
    return [p for turn in zip_longest(*queues) for p in turn if p]


# ---------- memory of handled papers ----------

def load_state(path):
    if not path.exists():
        return {"last_run": None, "seen": {}}
    return json.loads(path.read_text(encoding="utf-8"))


def save_state(path, state, papers, now):
    seen = {**state["seen"], **{p["id"]: f"{now:%Y-%m-%d}" for p in papers}}
    oldest = f"{now - timedelta(days=KEEP_SEEN_DAYS):%Y-%m-%d}"
    seen = {k: v for k, v in sorted(seen.items()) if v >= oldest}
    text = json.dumps({"last_run": now.isoformat(timespec="seconds"), "seen": seen}, indent=0)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(text + "\n", encoding="utf-8")
    temporary.replace(path)


def window_start(state, now):
    if not state["last_run"]:
        return now - timedelta(days=FIRST_RUN_DAYS)
    last = datetime.fromisoformat(state["last_run"])
    since = min(now - timedelta(days=LOOKBACK_DAYS), last - timedelta(days=LOOKBACK_DAYS - 1))
    return max(since, now - timedelta(days=MAX_LOOKBACK_DAYS))


def is_due(state, now):
    """Whether a scheduled run should send: weekdays, after SEND_AFTER, once a day."""
    local = now.astimezone(IST)
    if local.weekday() >= 5 or local.time() < SEND_AFTER:
        return False
    last = state["last_run"]
    return not last or datetime.fromisoformat(last).astimezone(IST).date() < local.date()


# ---------- email ----------

def shorten(text, limit):
    return text if len(text) <= limit else text[:limit].rsplit(" ", 1)[0] + "…"


def author_line(authors):
    return ", ".join(authors[:4]) + (f" + {len(authors) - 4} more" if len(authors) > 4 else "")


def build_email(matches, config, now):
    full = matches[:config["max_full"]]
    titles = matches[len(full):len(full) + config["max_titles"]]
    hidden = len(matches) - len(full) - len(titles)
    day = f"{now.astimezone(IST):%d %b %Y}"
    noun = "paper" if len(matches) == 1 else "papers"
    subject = f"{len(matches)} naye research {noun} | {day}"
    esc = html.escape

    text = [subject, ""]
    rows = []
    for number, p in enumerate(full, 1):
        url = "https://arxiv.org/abs/" + p["id"]
        pdf = "https://arxiv.org/pdf/" + p["id"]
        abstract = shorten(p["abstract"], config["abstract_chars"])
        meta = f"{author_line(p['authors'])} · {p['published']}"
        text += [f"{number}. {p['title']}", f"   {url}", f"   {meta}",
                 f"   [{', '.join(p['topics'])}]", f"   {abstract}", ""]
        rows.append(
            f'<div style="padding:18px 0;border-top:1px solid #ddd">'
            f'<div style="font-size:12px;color:#1a6b52">{esc(" · ".join(p["topics"]))}</div>'
            f'<a href="{esc(url)}" style="font-size:17px;font-weight:bold;color:#12355b;'
            f'text-decoration:none;line-height:1.35">{esc(p["title"])}</a>'
            f'<div style="font-size:13px;color:#666;margin:4px 0 8px">{esc(meta)}</div>'
            f'<div style="font-size:14px;line-height:1.55">{esc(abstract)}</div>'
            f'<div style="font-size:14px;margin-top:8px"><a href="{esc(url)}">Paper page</a>'
            f' &nbsp; <a href="{esc(pdf)}">PDF</a></div></div>')
    if titles:
        text += ["Aur bhi papers:", ""]
        rows.append('<h2 style="font-size:16px;margin:24px 0 8px;padding-top:18px;'
                    'border-top:1px solid #ddd">Aur bhi papers</h2><ul style="padding-left:20px">')
        for p in titles:
            url = "https://arxiv.org/abs/" + p["id"]
            text.append(f"- {p['title']}\n  {url}")
            rows.append(f'<li style="font-size:14px;margin-bottom:8px">'
                        f'<a href="{esc(url)}">{esc(p["title"])}</a></li>')
        rows.append("</ul>")
    if hidden:
        note = (f"{hidden} aur papers match hue jo yahan nahi dikhaye gaye. "
                "Kam papers chahiye to config.toml mein keywords tight kariye.")
        text += ["", note]
        rows.append(f'<p style="font-size:13px;color:#666">{esc(note)}</p>')

    body = (
        '<!DOCTYPE html><html><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1"></head>'
        '<body style="margin:0;background:#fff;color:#222;font-family:Arial,sans-serif">'
        '<div style="max-width:640px;margin:0 auto;padding:20px">'
        f'<h1 style="font-size:21px;margin:0 0 4px">{len(matches)} naye research {noun}</h1>'
        f'<div style="font-size:13px;color:#666;margin-bottom:16px">{day} · har topic ke best match pehle</div>'
        + "".join(rows) + "</div></body></html>")
    return subject, "\n".join(text), body


def send_email(subject, text, body):
    # Gmail shows app passwords in groups of four; the spaces are not part of them.
    user = os.environ.get("GMAIL_ADDRESS", "").strip()
    password = "".join(os.environ.get("GMAIL_APP_PASSWORD", "").split())
    to = os.environ.get("EMAIL_TO", "").strip() or user
    message = EmailMessage()
    message["Subject"], message["From"], message["To"] = subject, user, to
    message.set_content(text)
    message.add_alternative(body, subtype="html")
    with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=60) as smtp:
        smtp.login(user, password)
        smtp.send_message(message)


# ---------- main ----------

def main(argv=None):
    parser = argparse.ArgumentParser(description="Email new arXiv papers on your topics.")
    parser.add_argument("--config", type=Path, default=Path("config.toml"))
    parser.add_argument("--state", type=Path, default=Path("seen.json"))
    parser.add_argument("--preview", type=Path, metavar="FILE",
                        help="write the email to FILE; send nothing, remember nothing")
    parser.add_argument("--scheduled", action="store_true",
                        help="do nothing unless today's email is due and not sent yet")
    args = parser.parse_args(argv)

    if not args.preview:
        secrets = {"GMAIL_ADDRESS": "GMAIL", "GMAIL_APP_PASSWORD": "GMAIL_APP_PASSWORD"}
        missing = [secret for name, secret in secrets.items() if not os.environ.get(name)]
        if missing:
            sys.exit("Ye GitHub Secrets nahi mile: " + ", ".join(missing))

    config = tomllib.loads(args.config.read_text(encoding="utf-8"))
    state = load_state(args.state)
    now = datetime.now(timezone.utc)
    if args.scheduled and not is_due(state, now):
        print("Nothing due now")
        return
    papers = fetch_papers(config["categories"], window_start(state, now), now)
    new = [p for p in papers if p["id"] not in state["seen"]]
    matches = rank(new, config)
    print(f"{len(papers)} papers fetched, {len(new)} new, {len(matches)} match")

    if matches:
        subject, text, body = build_email(matches, config, now)
        if args.preview:
            args.preview.write_text(body, encoding="utf-8")
            print(f"Preview: {args.preview}")
        else:
            send_email(subject, text, body)
            print("Email sent")
    if not args.preview:
        save_state(args.state, state, matches, now)


if __name__ == "__main__":
    main()

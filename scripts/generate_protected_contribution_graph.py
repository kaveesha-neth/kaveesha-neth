"""Render aggregate GitHub activity; ledger subtraction is an estimate, not commit verification."""
from __future__ import annotations

import base64
import calendar
import json
import os
import sys
import tempfile
import time
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from xml.sax.saxutils import escape

ROOT = Path(__file__).resolve().parent.parent
ASSETS = ROOT / "assets"
OWNER = os.getenv("GITHUB_USERNAME", "kaveesha-neth")
GRAPHQL_URL = "https://api.github.com/graphql"
REST_URL = "https://api.github.com"
THEMES = {
    "dark": dict(zip(
        ("text", "muted", "border", "empty", "low", "medium", "high", "peak", "frozen", "frozen_glow", "pending"),
        ("#DCE4ED", "#8B949E", "#242C35", "#161B22", "#21433F", "#34756D", "#4DB6A6", "#72E8D4", "#58A6FF", "#8CCAFF", "#566D75"))),
    "light": dict(zip(
        ("text", "muted", "border", "empty", "low", "medium", "high", "peak", "frozen", "frozen_glow", "pending"),
        ("#1B2530", "#57606A", "#D3DBE4", "#EBEDF0", "#B9E5DC", "#79C8BB", "#329F91", "#087F73", "#0969DA", "#54AEFF", "#8394A0"))),
}
QUERY = """
query($username: String!, $from: DateTime!, $to: DateTime!) {
  viewer { login }
  user(login: $username) {
    contributionsCollection(from: $from, to: $to) {
      contributionCalendar { weeks { contributionDays { date contributionCount } } }
    }
  }
}
"""


@dataclass(frozen=True)
class Day:
    date: date
    total: int
    fallback: bool = False

    @property
    def organic(self):
        return max(0, self.total - int(self.fallback))

    @property
    def state(self):
        if self.total == 0:
            return "pending" if self.fallback else "empty"
        if self.organic == 0:
            return "frozen"
        return "peak" if self.organic >= 8 else "high" if self.organic >= 5 else "medium" if self.organic >= 2 else "low"


def request_json(url, token, payload=None):
    if not token:
        raise RuntimeError("Required authentication token missing")
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
               "User-Agent": "profile-contribution-renderer", "X-GitHub-Api-Version": "2022-11-28"}
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    if data is not None:
        headers["Content-Type"] = "application/json"
    for attempt in range(3):
        try:
            with urlopen(Request(url, data=data, headers=headers), timeout=25) as response:
                return json.load(response)
        except HTTPError as error:
            # Never log response bodies: they may contain private details.
            if error.code not in {429, 500, 502, 503, 504} or attempt == 2:
                raise RuntimeError(f"GitHub API request failed (HTTP {error.code})") from None
        except (URLError, TimeoutError):
            if attempt == 2:
                raise RuntimeError("GitHub API connection failed") from None
        time.sleep(2 ** (attempt + 1))


def fetch_contributions(token, now):
    today = now.astimezone(timezone.utc).date()
    start = today - timedelta(days=364)
    result = request_json(GRAPHQL_URL, token, {"query": QUERY, "variables": {
        "username": OWNER, "from": f"{start}T00:00:00Z",
        "to": now.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}})
    if result.get("errors"):
        raise RuntimeError("GitHub GraphQL query failed; check token permissions")
    try:
        data = result["data"]
        if data["viewer"]["login"].lower() != OWNER.lower():
            raise RuntimeError("Unexpected contribution token owner")
        weeks = data["user"]["contributionsCollection"]["contributionCalendar"]["weeks"]
        counts = {}
        for week in weeks:
            for item in week["contributionDays"]:
                day = parse_date(item["date"])
                count = item["contributionCount"]
                if type(count) is not int or count < 0 or day in counts:
                    raise ValueError
                if start <= day <= today:
                    counts[day] = count
        if set(counts) != {start + timedelta(days=i) for i in range(365)}:
            raise RuntimeError("Incomplete contribution calendar")
        return counts
    except (KeyError, TypeError, ValueError):
        raise RuntimeError("Invalid contribution calendar") from None


def parse_date(value):
    parsed = date.fromisoformat(value)
    if parsed.isoformat() != value:
        raise ValueError("Expected ISO calendar date")
    return parsed


def parse_ledger(raw):
    dates = set()
    for number, line in enumerate(raw.splitlines(), 1):
        if not line.strip():
            continue
        try:
            entry = json.loads(line)
            if not isinstance(entry, dict):
                raise ValueError
            day = parse_date(entry["date"])
            timestamp = datetime.fromisoformat(entry["timestamp"].replace("Z", "+00:00"))
            if timestamp.tzinfo is None:
                raise ValueError
            observed = entry["observed_contributions"]
            if type(observed) is not int or observed < 0:
                raise ValueError
            if not isinstance(entry["type"], str) or type(entry["automated"]) is not bool:
                raise ValueError
            if entry["type"] == "automated_fallback":
                if entry["automated"] is not True:
                    raise ValueError
                dates.add(day)
        except (ValueError, TypeError, KeyError, AttributeError):
            raise RuntimeError(f"Invalid ledger record at line {number}") from None
    return dates


def directory_entries(result):
    if not isinstance(result, list) or len(result) >= 1000:
        raise RuntimeError("Invalid or potentially truncated ledger directory")
    try:
        return {item["name"]: item["type"] for item in result}
    except (TypeError, KeyError):
        raise RuntimeError("Invalid ledger directory") from None


def fetch_fallback_dates(token):
    base = f"{REST_URL}/repos/{OWNER}/streak-keeper"
    request_json(base, token)
    entries = directory_entries(request_json(f"{base}/contents?ref=main", token))
    if "data" not in entries:
        return set()
    if entries["data"] != "dir":
        raise RuntimeError("Unexpected ledger directory type")
    files = directory_entries(request_json(f"{base}/contents/data?ref=main", token))
    if "activity.jsonl" not in files:
        return set()
    if files["activity.jsonl"] != "file":
        raise RuntimeError("Unexpected ledger file type")
    result = request_json(f"{base}/contents/data/activity.jsonl?ref=main", token)
    try:
        if result["encoding"] != "base64" or not result["content"]:
            raise ValueError
        raw = base64.b64decode("".join(result["content"].split()), validate=True).decode("utf-8")
    except (ValueError, KeyError, TypeError):
        raise RuntimeError("Invalid or oversized ledger content") from None
    return parse_ledger(raw)


def merge_calendar(counts, fallback_dates):
    return [Day(day, count, day in fallback_dates) for day, count in sorted(counts.items())]


def current_streak(days, today, organic_only=False):
    lookup = {day.date: day for day in days}
    def active(day):
        return day.organic > 0 if organic_only else day.total > 0
    cursor = today
    if cursor in lookup and not active(lookup[cursor]):
        cursor -= timedelta(days=1)
    streak = 0
    while cursor in lookup and active(lookup[cursor]):
        streak += 1
        cursor -= timedelta(days=1)
    return streak


def metrics(days, today):
    active = sum(day.total > 0 for day in days)
    return {"protected_streak": current_streak(days, today),
            "organic_streak": current_streak(days, today, True),
            "freeze_days": sum(day.state == "frozen" for day in days),
            "organic_ratio": 100 * sum(day.organic > 0 for day in days) / active if active else 0}


def calendar_position(day, first):
    origin = first - timedelta(days=(first.weekday() + 1) % 7)
    return divmod((day - origin).days, 7)


def svg_shell(body, theme_name, description, definitions=""):
    theme = THEMES[theme_name]
    return f'''<svg xmlns="http://www.w3.org/2000/svg" width="780" height="270" viewBox="0 0 780 270" role="img" aria-labelledby="title description">
<title id="title">Contribution continuity</title>
<desc id="description">{escape(description)}</desc>
<defs><style>text{{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Helvetica,Arial,sans-serif;fill:{theme['text']}}}.muted{{fill:{theme['muted']}}}</style>{definitions}</defs>
<text x="390" y="22" text-anchor="middle" font-size="15" font-weight="600">Contribution continuity</text>
{body}
</svg>
'''


def render_placeholder(theme_name):
    return svg_shell('<text x="390" y="132" text-anchor="middle" font-size="15" class="muted">Awaiting first data refresh</text>\n'
                     '<text x="390" y="157" text-anchor="middle" font-size="11" class="muted">No contribution statistics have been loaded.</text>',
                     theme_name, "Awaiting first authenticated GitHub data refresh. No activity data displayed.")


def render_svg(days, theme_name, today):
    if not days or len(days) != 365 or days[-1].date != today or any(
            b.date - a.date != timedelta(days=1) for a, b in zip(days, days[1:])):
        raise ValueError("Renderer requires 365 consecutive days ending today")
    theme, stats = THEMES[theme_name], metrics(days, today)
    # 365 days span at most 53 Sunday-aligned columns: right edge = 764.5.
    graph_x, graph_y, cell, pitch = 52, 57, 10.5, 13.5
    columns = calendar_position(days[-1].date, days[0].date)[0] + 1
    graph_width = (columns - 1) * pitch + cell
    body, months, last_month_x = [], set(), -100
    for day in days:
        column, row = calendar_position(day.date, days[0].date)
        x, y = graph_x + column * pitch, graph_y + row * pitch
        tooltip = f"{day.date} · {day.total} total · {day.organic} estimated organic · {day.state}"
        body.append(f'<g class="cell" style="--delay:{column * .027:.3f}s"><rect x="{x}" y="{y}" width="{cell}" height="{cell}" rx="2" fill="{theme[day.state]}"><title>{escape(tooltip)}</title></rect></g>')
        if day.state == "frozen":
            # A sibling outline keeps the repeating pulse independent of entrance opacity.
            body.append(f'<rect class="freeze-pulse" x="{x}" y="{y}" width="{cell}" height="{cell}" rx="2" fill="none" stroke="{theme["frozen_glow"]}" stroke-width=".8" opacity=".3"/>')
        month = (day.date.year, day.date.month)
        if month not in months:
            months.add(month)
            label_x = min(x, 742)
            if label_x - last_month_x >= 30:
                body.append(f'<text x="{label_x}" y="47" class="muted" font-size="10">{calendar.month_abbr[day.date.month]}</text>')
                last_month_x = label_x
    for row, label in [(1, "Mon"), (3, "Wed"), (5, "Fri")]:
        body.append(f'<text x="10" y="{graph_y + row * pitch + 8}" class="muted" font-size="10">{label}</text>')
    body.append(f'<g clip-path="url(#calendar-clip)" pointer-events="none"><rect class="sweep" x="{graph_x - 85}" y="{graph_y}" width="80" height="91.5" fill="url(#sweep-gradient)" opacity="0"/></g>')
    body.append('<text x="52" y="170" class="muted" font-size="10">Less</text>')
    for index, state in enumerate(("empty", "low", "medium", "high", "peak")):
        body.append(f'<rect x="{82 + index * 14}" y="161" width="10" height="10" rx="2" fill="{theme[state]}"/>')
    body.append('<text x="154" y="170" class="muted" font-size="10">More</text>')
    for state, x, label in [("pending", 490, "Unconfirmed"), ("frozen", 635, "Streak freeze")]:
        if state == "frozen" or any(day.state == state for day in days):
            body.append(f'<rect x="{x}" y="161" width="10" height="10" rx="2" fill="{theme[state]}"/><text x="{x + 16}" y="170" class="muted" font-size="10">{label}</text>')
    body.append(f'<line x1="52" y1="186" x2="764" y2="186" stroke="{theme["border"]}" stroke-width=".7"/>')
    items = [("Protected streak", stats["protected_streak"], "peak"), ("Organic streak", stats["organic_streak"], "text"),
             ("Freeze days", stats["freeze_days"], "frozen"), ("Organic consistency", f'{stats["organic_ratio"]:.1f}%', "peak")]
    for index, (label, value, color) in enumerate(items):
        # A full-window streak is a lower bound, never an all-time claim.
        if index < 2 and value == 365:
            value = "365+"
        x = 112 + index * 184
        body.append(f'<g text-anchor="middle"><text x="{x}" y="218" font-size="24" font-weight="600" style="fill:{theme[color]}">{value}</text><text x="{x}" y="237" font-size="11" class="muted">{label}</text></g>')
    body.append('<text x="390" y="260" text-anchor="middle" class="muted" font-size="10">365 days · UTC · organic counts estimated after ledger subtraction</text>')
    definitions = f'''<linearGradient id="sweep-gradient"><stop stop-color="#FFF" stop-opacity="0"/><stop offset=".5" stop-color="#FFF" stop-opacity=".13"/><stop offset="1" stop-color="#FFF" stop-opacity="0"/></linearGradient>
<clipPath id="calendar-clip"><rect x="52" y="57" width="{graph_width}" height="91.5"/></clipPath>
<style>
.cell{{opacity:1}} .sweep{{opacity:0}}
@supports (animation-name:reveal){{
.cell{{animation:reveal .42s cubic-bezier(.22,.61,.36,1) var(--delay,0s) both}}
.freeze-pulse{{animation:breathe 5.8s ease-in-out 2.2s infinite}}
.sweep{{animation:sweep 2s cubic-bezier(.4,0,.2,1) 1.95s both}}
@keyframes reveal{{from{{opacity:0}}to{{opacity:1}}}}
@keyframes breathe{{0%,100%{{opacity:.15}}50%{{opacity:.65}}}}
@keyframes sweep{{0%{{transform:translateX(0);opacity:0}}15%,85%{{opacity:.55}}100%{{transform:translateX({graph_width + 100}px);opacity:0}}}}
}}
@media (prefers-reduced-motion:reduce){{.cell{{animation:none;opacity:1}}.freeze-pulse{{animation:none;opacity:.35}}.sweep{{animation:none;display:none}}}}
</style>'''
    return svg_shell("\n".join(body), theme_name,
        "Rolling 365-day UTC calendar. Teal: estimated organic activity. Blue: recorded fallback with nonzero GitHub activity. Grey: unconfirmed fallback. Subtracting one per ledger date assumes the commit is eligible and indexed; individual commits are not verified. Streaks are bounded by this window; inactive today has grace. Freeze days count freeze-only days. Consistency is organic days divided by active days.", definitions)



def render_activity_card(days, theme_name, today, kind):
    """Render summary and 31-day activity from the same verified snapshot."""
    theme = THEMES[theme_name]
    stats = metrics(days, today)
    text, muted, accent = theme["text"], theme["muted"], theme["peak"]
    height = 164 if kind == "summary" else 260
    body = []
    if kind == "summary":
        longest = running = 0
        best_start = best_end = run_start = None
        for day in days:
            if day.total > 0:
                if running == 0:
                    run_start = day.date
                running += 1
                if running > longest:
                    longest, best_start, best_end = running, run_start, day.date
            else:
                running = 0
        streak = stats["protected_streak"]
        lookup = {d.date: d for d in days}
        end_date = today if lookup.get(today) and lookup[today].total else today - timedelta(days=1)
        start_date = end_date - timedelta(days=streak-1) if streak else None

        def date_range(first, last):
            return f"{first:%b %d, %Y} – {last:%b %d, %Y}" if first and last else "No active streak"

        values = [
            ("365-day contributions", sum(d.total for d in days)),
            ("Protected streak", streak),
            ("Longest streak (365d)", longest),
        ]
        border = theme["border"]
        dates = [date_range(days[0].date, days[-1].date) if days else "No data",
                 date_range(start_date, end_date), date_range(best_start, best_end)]
        for i, (label, value) in enumerate(values):
            x = 130 + i * 260
            display = "365+" if i and value == 365 else str(value)
            if i == 1:
                body.append(f'<circle cx="{x}" cy="53" r="39" fill="none" stroke="{accent}" stroke-width="4" stroke-linecap="round" stroke-dasharray="220 25" transform="rotate(-72 {x} 53)"/>')
                body.append(f'<path d="M390 3 C395 10 401 13 400 20 C399 26 394 29 390 29 C383 29 378 24 380 17 C381 13 385 9 386 5 C386 10 389 12 390 13 C393 9 392 5 390 3Z" fill="{accent}"/>')
            else:
                divider = 260 if i == 0 else 520
                body.append(f'<line x1="{divider}" y1="24" x2="{divider}" y2="130" stroke="{border}" stroke-width="1"/>')
            body.append(f'<g text-anchor="middle"><text x="{x}" y="66" font-size="{30 if i == 1 else 34}" font-weight="600" style="fill:{accent if i == 1 else text}">{display}</text><text x="{x}" y="108" font-size="16" font-weight="500" fill="{accent if i == 1 else muted}">{label}</text></g>')
            body.append(f'<text x="{x}" y="132" text-anchor="middle" font-size="12" fill="{muted}">{escape(dates[i])}</text>')
        body.append(f'<text x="390" y="153" text-anchor="middle" font-size="10" fill="{muted}">UTC · includes recorded automated freezes · rolling 365 days</text>')
    else:
        recent = days[-31:]
        maximum = max(1, max(d.total for d in recent))
        x0, y0, w, h = 48, 204, 702, 150
        def point(i, count):
            return x0 + i * w / 30, y0 - count * h / maximum
        coords = [point(i, d.total) for i, d in enumerate(recent)]
        line = " ".join(f"{x:.2f},{y:.2f}" for x, y in coords)
        for tick in range(4):
            y = y0 - h * tick / 3
            body.append(f'<line x1="{x0}" x2="{x0+w}" y1="{y}" y2="{y}" stroke="{theme["border"]}" stroke-width=".7"/><text x="39" y="{y+4}" text-anchor="end" font-size="10" fill="{muted}">{maximum*tick/3:.0f}</text>')
        body.append(f'<polygon points="{x0},{y0} {line} {x0+w},{y0}" fill="{accent}" opacity=".08"/><polyline points="{line}" fill="none" stroke="{accent}" stroke-width="1.6" stroke-linejoin="round"/>')
        for i, (day, (x, y)) in enumerate(zip(recent, coords)):
            color = theme["frozen"] if day.state == "frozen" else theme["pending"] if day.state == "pending" else accent
            body.append(f'<circle cx="{x:.2f}" cy="{y:.2f}" r="3" fill="{color}"><title>{day.date}: {day.total} total; {day.state}</title></circle>')
            if i % 5 == 0:
                body.append(f'<text x="{x}" y="224" text-anchor="middle" font-size="10" fill="{muted}">{day.date.strftime("%b %d")}</text>')
        body.append(f'<text x="390" y="250" text-anchor="middle" font-size="11" fill="{muted}">31-day activity · blue = freeze-only day · UTC</text>')
    title = "Contribution streaks" if kind == "summary" else "Daily contributions"
    heading = f'<text x="390" y="22" text-anchor="middle" font-size="15" font-weight="600" fill="{text}">{title}</text>' if kind != "summary" else ""
    return f'<svg xmlns="http://www.w3.org/2000/svg" width="780" height="{height}" viewBox="0 0 780 {height}" role="img" aria-label="{title}"><style>text{{font-family:-apple-system,BlinkMacSystemFont,Segoe UI,Helvetica,Arial,sans-serif}}</style>{heading}{"".join(body)}</svg>\n'


def write_outputs(outputs, assets=ASSETS):
    assets.mkdir(parents=True, exist_ok=True)
    staged = []
    try:
        # Finish all data retrieval and rendering before touching published files.
        for theme, svg in outputs.items():
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", newline="\n", dir=assets, delete=False) as handle:
                staged.append((Path(handle.name), assets / (f"protected-contribution-graph-{theme}.svg" if theme in THEMES else f"{theme}.svg")))
                handle.write(svg)
        for temporary, target in staged:
            temporary.replace(target)
    finally:
        for temporary, _ in staged:
            temporary.unlink(missing_ok=True)


def main():
    now = datetime.now(timezone.utc)
    counts = fetch_contributions(os.getenv("CONTRIBUTION_TOKEN"), now)
    fallback_dates = fetch_fallback_dates(os.getenv("STREAK_LEDGER_TOKEN"))
    days = merge_calendar(counts, fallback_dates)
    outputs = {theme: render_svg(days, theme, now.date()) for theme in THEMES}
    for theme in THEMES:
        outputs[f"contribution-streak-{theme}"] = render_activity_card(days, theme, now.date(), "summary")
        outputs[f"contribution-daily-{theme}"] = render_activity_card(days, theme, now.date(), "daily")
    write_outputs(outputs)
    print("Generated all six contribution graphics from one snapshot")


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        # No raw payloads, exception chains, URLs, or private ledger records in logs.
        print(str(error) if isinstance(error, RuntimeError) else "Contribution graph generation failed; existing assets preserved", file=sys.stderr)
        sys.exit(1)

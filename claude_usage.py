#!/usr/bin/env python3
"""Show the most recent Claude subscription limits available on this Mac."""

import argparse
import json
import math
import os
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from datetime import datetime
from email.utils import parsedate_to_datetime
from pathlib import Path

# The installed helpers live inside the signed app bundle.
sys.dont_write_bytecode = True
from claude_desktop import cached_response, latest_sample, ORG_ID

USAGE_URL = "https://api.anthropic.com/api/oauth/usage"
WINDOWS = (("primary", "five_hour", 300), ("secondary", "seven_day", 10_080))
CACHE = Path.home() / "Library" / "Caches" / "AI Usage"
FEED = CACHE / "claude_statusline.json"
STATE = CACHE / "claude_usage_state.json"
MAX_AGE = 15 * 60


class RateLimited(RuntimeError):
    def __init__(self, until):
        super().__init__(f"Usage checks are rate limited until {datetime.fromtimestamp(until):%H:%M}.")
        self.until = until


def read_object(path):
    try:
        obj = json.loads(path.read_bytes())
        return obj if isinstance(obj, dict) else {}
    except (OSError, ValueError):
        return {}


def code_organization(config_dir=None):
    settings = Path.home() / ".claude.json"
    if config_dir and Path(config_dir).expanduser().resolve() != Path.home() / ".claude":
        settings = Path(config_dir).expanduser() / ".claude.json"
    account = read_object(settings).get("oauthAccount")
    org = account.get("organizationUuid") if isinstance(account, dict) else None
    return org if isinstance(org, str) and ORG_ID.fullmatch(org) else None


def access_token():
    try:
        stored = subprocess.run(
            ["/usr/bin/security", "find-generic-password", "-s", "Claude Code-credentials", "-w"],
            capture_output=True, text=True, timeout=10,
        ).stdout.strip()
    except subprocess.TimeoutExpired:
        stored = ""
    if not stored:
        file = Path.home() / ".claude" / ".credentials.json"
        stored = file.read_text() if file.is_file() else ""
    if not stored:
        raise RuntimeError("Open Settings → Usage in Claude Desktop, or sign in to Claude Code.")
    token = (json.loads(stored).get("claudeAiOauth") or {}).get("accessToken")
    if not token:
        raise RuntimeError("No Claude account sign-in saved for Claude Code. Run `claude /login` in Terminal.")
    return token


def read_usage():
    request = urllib.request.Request(USAGE_URL, headers={
        "Authorization": f"Bearer {access_token()}",
        "anthropic-beta": "oauth-2025-04-20",
        "User-Agent": "local-usage-check/1.0",
    })
    try:
        with urllib.request.urlopen(request, timeout=20) as reply:
            return json.load(reply)
    except urllib.error.HTTPError as error:
        if error.code == 401:
            raise RuntimeError("Claude Code sign-in expired. Open Claude Code to refresh it.") from None
        if error.code == 429:
            now = time.time()
            retry = error.headers.get("Retry-After", "")
            try:
                until = now + int(retry) if retry.isdigit() else parsedate_to_datetime(retry).timestamp()
            except (TypeError, ValueError, OverflowError):
                until = now
            raise RateLimited(max(now + 600, until)) from None
        raise RuntimeError(f"Claude usage request failed (HTTP {error.code}).") from None
    except urllib.error.URLError as error:
        raise RuntimeError(f"Claude usage request failed: {error.reason}") from None


def quota_window(used, reset, minutes):
    try:
        if isinstance(reset, str):
            reset = datetime.fromisoformat(reset.replace("Z", "+00:00")).timestamp()
        if reset is not None and (not isinstance(reset, (float, int)) or not math.isfinite(reset)):
            return None
        if isinstance(used, bool) or not isinstance(used, (float, int)) or not 0 <= used <= 100:
            return None
        return {"usedPercent": used, "windowDurationMins": minutes, "resetsAt": reset}
    except (ValueError, OverflowError, OSError):
        return None


def snapshot(windows, fetched, source, org):
    return {"limits": {"claude": dict(zip(("primary", "secondary"), windows))},
            "fetchedAt": fetched, "source": source, "organization": org}


def from_report(usage, fetched, source, org):
    windows = []
    for _, key, minutes in WINDOWS:
        row = usage.get(key) if isinstance(usage, dict) else None
        windows.append(quota_window(row.get("utilization"), row.get("resets_at"), minutes)
                       if isinstance(row, dict) else None)
    return snapshot(windows, fetched, source, org)


def local_readings(sample, org, last):
    if isinstance(last, dict) and last.get("organization") == org:
        yield last
    if org:
        for query in ("?via=plan&pace=1", "?cedar_ember=1&skip_spend=1", "?via=plan", ""):
            report = cached_response(org, query)
            if report:
                fetched, usage = report
                yield from_report(usage, fetched, "Claude Desktop", org)
    if sample and isinstance(sample.get("u"), dict):
        windows = [quota_window(sample["u"].get(key), None, minutes)
                   for key, minutes in (("fh", 300), ("sd", 10_080))]
        yield snapshot(windows, sample["t"] / 1000, "Claude Desktop history", org)
    feed = read_object(FEED)
    if feed and feed.get("organization") == org:
        windows = []
        for _, key, minutes in WINDOWS:
            row = feed.get(key)
            windows.append(quota_window(row.get("used_percentage"), row.get("resets_at"), minutes)
                           if isinstance(row, dict) else None)
        yield snapshot(windows, feed.get("updatedAt"), "Claude Code status line", org)


def newest_windows(readings, now, org):
    """Combine observations for one organization, keeping each window's own clock."""
    by_slot = {"primary": [], "secondary": []}
    for reading in readings:
        if not isinstance(reading, dict):
            continue
        limits = reading.get("limits")
        rows = limits.get("claude") if isinstance(limits, dict) else None
        if not isinstance(rows, dict):
            continue
        for slot, _, minutes in WINDOWS:
            row = rows.get(slot)
            if not isinstance(row, dict):
                continue
            observed = row.get("fetchedAt", reading.get("fetchedAt"))
            if not isinstance(observed, (int, float)) or not 0 < observed <= now:
                continue
            window = quota_window(row.get("usedPercent"), row.get("resetsAt"), minutes)
            if window:
                window.update(fetchedAt=observed, source=row.get("source", reading.get("source")))
                by_slot[slot].append(window)

    selected = []
    for observations in by_slot.values():
        # HTTP dates have second precision. Process a detailed report last on a tie.
        observations.sort(key=lambda w: (int(w["fetchedAt"]), w["resetsAt"] is not None, w["fetchedAt"]))
        previous = None
        for row in observations:
            if (row["resetsAt"] is None and previous and previous["resetsAt"] is not None
                    and previous["fetchedAt"] <= row["fetchedAt"] < previous["resetsAt"]
                    and previous["usedPercent"] <= row["usedPercent"]):
                row["resetsAt"] = previous["resetsAt"]
            previous = row
        if previous:
            expiry = previous["resetsAt"]
            if (expiry if expiry is not None else previous["fetchedAt"] + MAX_AGE) <= now:
                previous = None
        selected.append(previous)

    newest = max((w for w in selected if w), key=lambda w: w["fetchedAt"], default=None)
    return snapshot(selected, newest["fetchedAt"], newest["source"], org) if newest else None


def current_usage(state):
    now = time.time()
    sample = latest_sample(now)
    code_org = code_organization()
    org = sample["org"] if sample else code_org
    best = newest_windows(local_readings(sample, org, state.get("last")), now, org)
    if best and now - best["fetchedAt"] < MAX_AGE:
        return best
    try:
        if sample and code_org != org:
            raise RuntimeError("Open Settings → Usage in Claude Desktop for a new reading.")
        if state.get("blockedUntil", 0) > now:
            raise RateLimited(state["blockedUntil"])
        live = from_report(read_usage(), now, "Claude Code sign-in", org)
        best_live = newest_windows((live,), now, org)
        if not best_live:
            raise RuntimeError("No current usage windows returned. Check Claude Settings → Usage.")
        return newest_windows((best, best_live), now, org)
    except (RuntimeError, OSError, ValueError) as error:
        if isinstance(error, RateLimited):
            state["blockedUntil"] = error.until
        if not best:
            raise
        return {**best, "error": str(error)}


def save_state(state):
    CACHE.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", dir=CACHE, delete=False) as file:
        json.dump(state, file)
    os.replace(file.name, STATE)


def main():
    parser = argparse.ArgumentParser(description="Show current Claude usage limits")
    parser.add_argument("--json", action="store_true", help="Print the quota in the menu app's JSON shape")
    args = parser.parse_args()
    state = read_object(STATE)
    try:
        result = current_usage(state)
    except RateLimited:
        save_state(state)
        raise
    state["last"] = {key: value for key, value in result.items() if key != "error"}
    save_state(state)
    if args.json:
        print(json.dumps(result))
        return
    if result.get("error"):
        print(f"Last known usage. {result['error']}", file=sys.stderr)
    for slot, label in (("primary", "Session (5h)"), ("secondary", "Weekly (7d)")):
        data = result["limits"]["claude"][slot]
        if data:
            reset = data["resetsAt"]
            reset_text = datetime.fromtimestamp(reset).astimezone().strftime("%Y-%m-%d %H:%M %Z") if reset else "unknown"
            print(f"{label}: {100 - data['usedPercent']:g}% remaining; resets {reset_text}")
    if result.get("error"):
        sys.exit(1)


if __name__ == "__main__":
    try:
        main()
    except (OSError, RuntimeError, ValueError, TypeError) as error:
        print(f"claude_usage: {error}", file=sys.stderr)
        sys.exit(1)

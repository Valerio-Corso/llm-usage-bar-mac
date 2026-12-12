# AI Usage

A macOS menu bar app that shows how much of your Claude and Codex (ChatGPT) plan limits you have left, with a countdown when the reset time is available.

| Bars layout | Numbers layout |
| --- | --- |
| ![Bars layout: a bar per window for GPT and CLA, with 60% and 29% remaining](docs/bars-layout.png) | ![Numbers layout: 5h and 7d rows for GPT and CLA with remaining percentage and reset countdown](docs/numbers-layout.png) |

## Install

1. Download `AI Usage.zip` from the [latest release](https://github.com/Valerio-Corso/ai-usage-widget/releases/latest).
2. Unzip it, move **AI Usage.app** to Applications, and open it.

Requirements:

- macOS 11 or later (Apple Silicon or Intel)
- For Claude: Claude Desktop or Claude Code signed in with a Claude subscription
- For Codex: the ChatGPT desktop app (with Codex) signed in
- `/usr/bin/python3` (macOS offers to install it on first use)

To start the widget when you sign in, turn on **Settings → Launch at login** in its menu. If macOS asks for approval, allow AI Usage in Login Items. On macOS 11–12, choose **Settings → Manage login items in Users & Groups…**, select your account, and add AI Usage under **Login Items**.

## Usage

- **Bars layout** shows one bar per window and the remaining percentage of the tightest one. **Numbers layout** shows each window's remaining percentage and time to reset.
- When an identified account has an exhausted window, choose **Notify me when available again**. The widget sends one notification after a newer reading confirms that window has quota again. Codex offers this action when its CLI reports the account and its usage permission, and alerts once it also confirms usage is allowed. Requests survive an app restart. Choose **Cancel availability alert** in the menu or turn off tracking for the provider to clear a request.
- Values turn orange at 20% left and red at 10%.
- Hover for a summary, or click for reset dates, **Settings**, and **Refresh now**. It refreshes every five minutes.
- In **Settings**, choose which services to track and the layout, and turn alerts for expiring Codex reset credits on or off.
- A dimmed value with `⚠` means the last refresh failed. The menu says why.

### Daily target

The bar fills as you use your weekly quota. The marker is today's target, calculated by spreading the available quota evenly until the weekly reset. The fill turns orange at 80% of the target and red when you exceed it.

<img src="docs/daily-target-menu.png" width="318" alt="Expanded menu showing 14.4% left in the Codex daily target and 15.9% left in the Claude daily target until midnight">

The widget saves the target and quota readings locally. If your target is 15% of the weekly quota and you use 2 percentage points at 01:00, reopening at noon still shows 2% used, leaving 13 percentage points if you haven't used any more. A new local day gets a new target.

A reading close to midnight can serve as the starting balance. If the first available reading is later, **Est. daily target** shows the estimated full-day budget left after deducting usage observed since that reading.

### Claude usage sources

AI Usage checks the reports Claude Desktop has already saved on your Mac and shows the source and observation time in the menu. Open **Settings → Usage** inside Claude Desktop to view your plan and give Desktop a chance to refresh its cache. **Open Claude Usage on the Web…** in the widget opens the web dashboard.

Desktop's cached reports can include both percentages and reset times. For Zstandard-compressed reports, the reader can use an existing Homebrew `libzstd` in its default Apple Silicon or Intel location. The separate Desktop history file provides percentages when a recent sample is available. Both formats depend on the installed Desktop version.

If you also use Claude Code, add this to `~/.claude/settings.json` to share its usage readings:

```json
"statusLine": {"type": "command", "command": "/usr/bin/python3 '/Applications/AI Usage.app/Contents/Resources/claude_statusline.py'"}
```

Your terminal status line then also shows them, for example `5h 66% left · 7d 29% left`.

The widget selects the latest usable reading for each window in the organization from Desktop's most recent history sample, or the Claude Code organization if Desktop history is unavailable. When a newer percentage is consistent with the same window, the widget keeps its last reported reset time. After 15 minutes without fresh data it tries the Claude Code network lookup when the organizations match or only Code is available. If that fails, it dims the last known values and hides each window as it expires. A sample without a known reset time expires after 15 minutes.

## Privacy

- **Claude** reads local usage history, organization-specific Desktop usage cache entries, and Claude Code's organization and status-line reading when available. The network fallback uses Claude Code's saved sign-in (Keychain item `Claude Code-credentials` or `~/.claude/.credentials.json`) to call `api.anthropic.com/api/oauth/usage`.
- **Codex**: asks the local Codex CLI that ships with the ChatGPT app.
- It makes no other network requests and collects no analytics. Cached values live in `~/Library/Caches/AI Usage`.

## Troubleshooting

- **Claude sign-in error**: run `claude /login`. If it says the sign-in expired, run `claude` once to refresh it.
- **Check from the terminal**: `python3 claude_usage.py` or `python3 codex_usage.py`.

## Build from source

```sh
zsh build_app.sh
open 'dist/AI Usage.app'
```

This builds a universal app. It is signed with your **Developer ID Application** certificate if you have one, and otherwise signed ad hoc, which only runs on your Mac.

To make a release, save notarization credentials once:

```sh
xcrun notarytool store-credentials AI-Usage-Notary --apple-id YOUR_APPLE_ID --team-id YOUR_TEAM_ID
```

Then run `zsh build_app.sh --notarize`. It notarizes and staples the app and writes `dist/AI Usage.zip`. Set `DEVELOPER_ID` or `NOTARY_PROFILE` to use a different certificate or profile.

## License

[MIT](LICENSE). Not affiliated with Anthropic or OpenAI.

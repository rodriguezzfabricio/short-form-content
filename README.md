# Short-form content research

`./sf harvest URL` collects public item metadata and appends a timestamped sample to the WAL-mode SQLite ledger at `ledger.sqlite3`. It supports YouTube Shorts, TikTok videos, Instagram Reels, and Reddit posts. Completed items emit JSON Lines. Items deferred by a retry window remain queued. The pipeline records `unavailable` for an access restriction or confirmed missing item and `failed` for other extraction failures.

## Research sprint with Claude or Codex

1. Clone the repository and complete the Apple Silicon setup below.

   ```bash
   git clone https://github.com/rodriguezzfabricio/short-form-content.git
   cd short-form-content
   ```

2. Start Claude Code or Codex in the repository root. Tell the agent to read and execute [Michael prompt for claude.md](Michael%20prompt%20for%20claude.md).
3. Open `reports/research_verdict.md` and `reports/first_video_spec.json` after the agent runs its verification script. The agent writes the sprint-specific Python scripts and reports as part of its run. Local data, reports, media, credentials, and the ledger are ignored by Git.

The prompt contains the full research brief and the shell-to-Python handoff. [VALIDATION_REPORT.md](VALIDATION_REPORT.md) records the scraper checks and remaining source limitations.

## Setup on an Apple Silicon Mac

1. Install the tools and put Homebrew ahead of Anaconda in your shell.

   ```bash
   HOMEBREW_NO_ANALYTICS=1 brew install python@3.12 yt-dlp ffmpeg deno
   export PATH="/opt/homebrew/bin:$PATH"
   /opt/homebrew/bin/yt-dlp --version
   ```

   The code requires yt-dlp **2026.10.26** or later. The recorded tests used Homebrew's **2026.11.23** at `/opt/homebrew/bin/yt-dlp`. The launcher and `config.toml` both select Homebrew explicitly. FFmpeg supplies `ffprobe` too. yt-dlp uses the configured Deno executable for JavaScript challenges. For the optional authenticated Instagram path, install `pipx` with Homebrew and run `pipx install --python "$(command -v python3.12)" instaloader`.

2. Create the project environment with Python 3.12.

   ```bash
   python3.12 -m venv .venv
   .venv/bin/python -m pip install -r requirements.txt
   ```

   The first transcript downloads the public faster-whisper tiny weights into the local Hugging Face cache. Audio inference uses CPU INT8 with four threads by default. The launcher disables Hugging Face telemetry. NumPy, SciPy, and scikit-learn are installed for the next analysis stage.

3. Add optional settings to `config.local.toml`. The file is ignored by Git. `./sf --config /path/to/overrides.toml …` selects a different override file. Relative credential paths resolve against the override file, while relative database and media paths resolve against this project.

   ```toml
   [auth]
   youtube_api_key = ""
   reddit_access_token = ""
   instagram_username = ""
   instagram_session = ""
   ```

## Harvest and query

```bash
./sf harvest 'https://www.youtube.com/shorts/IW8j1nNe5xk' --transcribe --features
./sf harvest --batch urls.txt
./sf harvest --batch urls.jsonl --dry-run
./sf query latest --platform youtube
./sf query series youtube W0D8InBUi1E
./sf query aggregate hashtag
./sf query aggregate creator
```

A TXT file takes one URL per line. Blank lines and lines starting with `#` are ignored. A JSONL file takes one URL string or one object such as `{"url":"https://www.instagram.com/reel/Chunk8-jurw/"}` per line. Blank lines are allowed. Invalid lines report their line number and the remaining items still run. Exit 0 indicates success, 1 indicates at least one failed or unavailable item, invalid batch line, or requested feature that could not run, and 2 indicates a command or configuration error. SQLite and JSON Lines preserve successful samples from a mixed batch. Dry run leaves the ledger unopened.

`--transcribe` emits language, transcript text, and per-word seconds from a temporary 16 kHz mono WAV. `--features` measures integrated EBU R128 LUFS and silence with FFmpeg. The speech ratio is the non-silent fraction, which includes music and background sound. The keyframe-only scene pass reports source timestamps and can miss cuts between keyframes. The media cap defaults to 300 seconds. Decoded audio is shared by both stages and cached for 24 hours under `media/.audio-cache/`. `--keep-video` saves a remuxed MKV in `media/` and works with `--dry-run`.

`./sf harvest --dry-run --limit 5 'https://www.youtube.com/@mkbhd'` expands the channel's uploads playlist. Harvest also accepts a YouTube playlist, TikTok profile, or Instagram profile. Instagram profile expansion uses a configured session, cookie jar, or `--browser`. Each collection defaults to 50 items. `--limit` caps bulk items processed in the invocation.

## Sources and credentials

| Platform | Local extraction order and optional enrichment |
| --- | --- |
| YouTube | yt-dlp, then oEmbed for missing display metadata and the public watch page for media gaps. With a key, `videos.list` and `channels.list` batch up to 50 IDs for official metrics. |
| TikTok | yt-dlp, then oEmbed for missing display metadata and public embedded page JSON for gaps such as follower counts. The public page can also be rendered with `--browser`. |
| Instagram | yt-dlp, then a matching cookie jar or configured Instaloader session, then optional rendered-page metadata. ffprobe supplies duration if metadata has a usable media stream without duration. |
| Reddit | Live permalink JSON, then the PullPush archive, yt-dlp, oEmbed breadcrumbs, and the optional rendered post page. |

After local extractors and optional official YouTube enrichment fail to produce a record, the pipeline can run the configured Apify actor with `APIFY_TOKEN` and `--apify-max-usd`. Actor inputs are in `config.toml`. Requests target one item. A POST is submitted once to avoid paying for duplicate actor runs. Free use depends on the Apify account's available credit. Actor responses are matched to the requested permalink or ID.

Per-service pacing applies across each run. Live Reddit uses a six-second floor and PullPush uses a separate 4.5-second floor. Browser mode can generate multiple subresource requests per navigation.

- **YouTube.** In Google Cloud Console, enable YouTube Data API v3 and create an API key restricted to that API. Put it in `auth.youtube_api_key`. With that slot blank, yt-dlp supplies the available fields. `./sf youtube-uploads @jameshoffmann --limit 25` prints the latest channel upload URLs. The uploads playlist can contain both Shorts and long-form video. [Google YouTube Data API setup](https://developers.google.com/youtube/v3/getting-started)
- **Reddit.** `./sf reddit-about videos` uses `/r/videos/about.json`. For authorized API access, set a Reddit OAuth bearer token and a descriptive user agent in `[auth]`. A permalink listing contains top-level comments when Reddit exposes them. The parser keeps up to the configured listing limit, caps each body at 2,000 characters, and flags each truncated body. Replies, placeholders, and removed/deleted bodies are excluded. Reddit score has its own signed column. [Reddit API reference](https://www.reddit.com/dev/api/)
- **Instagram.** For a trusted Instaloader session, run `instaloader --login YOUR_HANDLE --sessionfile /absolute/path/instagram.session` interactively. Set `auth.instagram_username` and `auth.instagram_session`. The cookie-backed yt-dlp fallback uses `auth.cookie_jars.instagram`. Keep session and cookie files private with permissions such as `chmod 600`. [Instaloader login and session options](https://instaloader.github.io/cli-options.html)
- **TikTok.** yt-dlp is the primary extractor. The newest published pyktok repository commit visible during setup was from October 2025. The pinned Homebrew yt-dlp version handled live TikTok metadata including shares and saves, and the public page parser recovered the follower count for the validation item. [pyktok history](https://github.com/dfreelon/pyktok/commits/) · [yt-dlp release](https://github.com/yt-dlp/yt-dlp/releases/tag/2026.11.23)

## DSH and modsearch

Use modsearch `web_search` and `read_page` to scout trends and niches, then pass the discovered item URLs to `sf harvest`. The Playwright provider gives DSH a separate browser-backed `web_fetch` fallback. The included overlay pins both providers because their bundle patches each replace the same DSH `web` config entry. [modsearch](https://github.com/liustack/modsearch) · [DSH Playwright provider](https://github.com/chendefine/dsh-web-fetch-playwright)

Both plugins are installed and configured on this machine in `shortform-web`. Start it with `dsh --profile shortform-web`. To recreate that profile on another machine:

```bash
dsh --profile shortform-web --from-default-profile web --dump-config >/dev/null
dsh plugin --profile shortform-web add @liustack/modsearch@5.10.17 dsh-web-fetch-playwright@0.2.23
dsh --profile shortform-web --patch "$PWD/dsh-shortform.patch.yml" --no-open
```

The overlay expects Google Chrome in `/Applications`. To use an existing browser session, select the plugin's Remote CDP backend in DSH and configure the endpoint of a dedicated Chrome profile that you run with remote debugging on loopback. Its context can retain authorized sign-ins. Chrome may prompt for a challenge. The plugins and scripts report an unresolved verification prompt as an access boundary.

Local commands also work independently of a DSH session.

```bash
./sf fetch 'https://developers.google.com/youtube/v3/docs/videos/list'
./sf fetch 'https://news.ycombinator.com/' --browser
./sf fetch 'https://www.instagram.com/reel/Chunk8-jurw/' --cdp http://127.0.0.1:9222
./sf harvest 'https://www.instagram.com/reel/Chunk8-jurw/' --browser --dry-run
```

`fetch` cleans article HTML to Markdown with trafilatura and passes through JSON responses, including Reddit JSON when accessible. The default is a lightweight HTTP request. `--browser` starts and closes a local Chrome instance. `--cdp` uses a fresh tab in the browser context you provide and closes that tab afterward. Set `[browser].cdp_endpoint` in the override file to use the same endpoint for harvest fallback. An existing endpoint can retain its logged-in state.

## Ledger and schema

`observations` stores samples. The `queue` and `apify_calls` tables track resumable work and paid item claims. `PRAGMA user_version` tracks additive migrations. Version 3 adds transport fields and version 4 adds archive digests and queue state. The primary key is `(platform, item_key, sampled_at)`. A retry with the same key and timestamp upserts the same row. A new harvest has a new UTC timestamp and adds a sample. A share link that never resolves uses its URL as the item key and has a null item ID.

| Group | Columns |
| --- | --- |
| Identity and provenance, required | `platform`, `item_key`, `canonical_url`, `source_url`, `sampled_at`, `status`, `extractor_path`, `issues` |
| Item metadata, nullable | `item_id`, `published_at`, `title`, `caption`, `hashtags`, `duration_seconds`, `sound_name`, `creator_handle`, `creator_followers` |
| Engagement, nullable | `views`, `likes`, `comments_count`, `shares`, `saves` |
| Reddit, nullable | `subreddit`, `reddit_score`, `reddit_comments` |
| Media, nullable | `transcript`, `transcript_words`, `transcript_language`, `scene_timestamps`, `cuts_per_minute`, `loudness_lufs`, `audio_duration_seconds`, `silence_seconds`, `silence_ratio`, `speech_ratio_estimate` |

Timestamp fields are UTC ISO-8601. A date-only publication source produces a null timestamp. An empty list represents an observed empty collection and null represents missing data. JSON columns are stored as SQLite JSON text and decoded by the Python helpers. Counts are from the source shown in `extractor_path`, and like and view definitions can vary by platform. For the numeric input to downstream modeling, run `.venv/bin/python example_loader.py`. `shortform/ledger.py` also provides latest, time series, and latest-per-item aggregates by creator or hashtag.

### Transport overrides

Set these in `config.local.toml` when needed. The default HTTP rotation uses Chrome,
Safari, and Firefox. PullPush uses Chrome when Chrome is in the configured set. Each eligible fallback gets up to two attempts by default.
Breadcrumbs and Apify get one. A rung stops for the run after two failures of the
same class on its platform.

```toml
[net]
impersonate = ["chrome", "safari", "firefox"]
# seed = 42
proxy_id = ""

[net.attempt_budgets]
yt-dlp = 2
tiktok-oembed = 1

[browser]
# profile_dir = "media/browser-profile"
# cdp_endpoint = "http://127.0.0.1:9222"
```

A browser profile or CDP endpoint is optional. Use a dedicated Chrome profile for
`profile_dir`. oEmbed fills missing display metadata, and harvest JSONL includes a
`thumbnail_url` when available. An oEmbed-only result stays failed or unavailable.

Apify requires both `APIFY_TOKEN` and `--apify-max-usd`. The client reserves the
whole cap for one call by default, or a smaller `max_charge_usd` per actor under
`[apify.<platform>]`. It only starts pay-per-event actors whose platform usage
is included in event pricing, using Apify's charge limit on the POST. The client
waits up to 240 seconds for a synchronous result. [Apify pricing and run options](https://docs.apify.com/api/v2/actor-run-sync-get-dataset-items-post).

### Reddit archive and OAuth

When the live Reddit JSON endpoint is blocked, PullPush can provide archived post
fields, scores, and comment counts. `lane: "pullpush"` and `retrieved_on` identify
an archive lookup. The retrieval timestamp is when this scraper received the
archive response. Archived counts can be stale, and some posts have no snapshot.
Comment bodies still require a source that exposes them.

```toml
[auth]
reddit_client_id = ""
reddit_client_secret = ""
reddit_grant = "client_credentials" # or "installed_client"
reddit_refresh_token = "" # optional seed for an authorized refresh grant
reddit_session = "reddit.session"
```

Reddit access tokens are renewed 60 seconds before expiry and saved in the
mode-600 session file. `reddit_access_token` remains a fallback. See the
[Reddit OAuth grant documentation](https://github.com/reddit-archive/reddit/wiki/OAuth2).

### Per-platform cookie jars

Export once from a browser profile you control. This example uses a dedicated
YouTube Chrome profile. Repeat with that platform's profile, item URL, and jar
name for TikTok or Instagram.

```bash
(umask 077; yt-dlp --ignore-config --cookies-from-browser 'chrome:Profile 1' \
  --cookies cookies-youtube.txt --skip-download -- 'https://www.youtube.com/shorts/IW8j1nNe5xk')
chmod 600 cookies-youtube.txt
```

```toml
[auth]
cookie_max_age_days = 30

[auth.cookie_jars]
youtube = "cookies-youtube.txt"
# tiktok = "cookies-tiktok.txt"
# instagram = "cookies-instagram.txt"
```

The scraper checks the Netscape header, sets mode 600, and warns on stderr when
a configured jar exceeds the age limit. The repository ignores `cookies*.txt`.

### Retry windows

Harvest processes one group per platform with a default four-worker cap
(`net.concurrency` accepts 4–6). Requests keep the `rate_seconds` floor and
adapt their intervals to outcomes. A Retry-After at or below
`net.retry_wait_ceiling_seconds` delays that platform. A longer window defers
its remaining work while other platforms continue. Whisper and media analysis
run one item at a time.

Network commands write a JSON manifest under `runs/` and print its path on
stderr. The manifest includes lane attempts, curl HTTP status and block-class
counts, response-body bytes, HTTP latency percentiles, and rate-limit wait
percentiles. HTTP measurements cover curl transfers, including redirects.

### Resuming a batch

`./sf harvest --batch urls.txt` queues the input and drains ready items.
With `--limit`, the batch still queues its item URLs and drains only the requested number.
`./sf harvest` resumes the queue in the configured ledger. Completed and
blocked entries are skipped. Deferred entries stay pending until the server's
retry window ends, and interrupted claims are recovered on the next drain.
A direct item URL still takes a new observation for time-series queries.

A paid Apify attempt needs a stable item ID and a writable ledger. The ledger
stores its item hash before the POST, so timeouts and URL aliases cannot trigger
a second paid start. PullPush observations store the archive payload digest and
retrieval timestamp in the ledger.

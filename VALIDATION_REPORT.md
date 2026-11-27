# Validation report

Live runs were recorded on November 26, 2026 local time on arm64 macOS with Python 3.12.8. The ledger timestamps below use UTC. The Homebrew yt-dlp version was 2026.11.23, Deno was 2.9.8, Instaloader was 4.16, and FFmpeg was 8.0.1.

## Live harvests

Both TXT and JSONL batches exited 0. Each platform has a live row in `ledger.sqlite3`. The YouTube Short with features is an additional live item.

| Item | Extraction path | NULL item fields and reason |
| --- | --- | --- |
| [instagram Chunk8-jurw](https://www.instagram.com/reel/Chunk8-jurw/) | yt-dlp → instaloader → ffprobe-duration | `title`, `views`, `shares`, `saves`, `sound_name`, `creator_followers`. yt-dlp supplied caption, likes, comments, and handle. ffprobe supplied duration. Instaloader’s anonymous request was gated. The accessible sources omitted the listed fields. |
| [reddit 6rrwyj](https://www.reddit.com/r/videos/comments/6rrwyj/that_small_heart_attack/) | reddit-json → yt-dlp → reddit-oembed | `caption`, `published_at`, `duration_seconds`, `views`, `likes`, `comments_count`, `shares`, `saves`, `hashtags`, `sound_name`, `creator_followers`. The permalink JSON returned HTTP 403. yt-dlp requested authentication. The public oEmbed displayed the real post title, author, and subreddit only, so Reddit score and top-level comment bodies are also NULL. |
| [tiktok 7047596209028074758](https://www.tiktok.com/@hankgreen1/video/7047596209028074758) | yt-dlp → tiktok-page | `title`. The item supplied an empty caption and no standalone title. The page payload supplied the follower count. |
| [youtube IW8j1nNe5xk](https://www.youtube.com/shorts/IW8j1nNe5xk) | yt-dlp | `shares`, `saves`, `sound_name`. The public extractor did not expose share or save counts or a sound label. |
| [youtube W0D8InBUi1E](https://www.youtube.com/shorts/W0D8InBUi1E) | yt-dlp | `shares`, `saves`, `sound_name`. The public extractor did not expose share or save counts or a sound label. |

Feature columns are NULL in samples collected without the corresponding stage flags. The first YouTube feature attempt exposed a faster-whisper/PyAV argument mismatch and preserved the partial feature sample. The pipeline was corrected to pass the decoded PCM array to Whisper and verified again on the clip below. The early validation rows were corrected where extractor-generated titles had been stored. Their sample timestamps were preserved.

## Required-field query

The schema declares eight fields required. Item ID is nullable for an inaccessible share link that never resolves. All live validation rows have an item ID.

```sql
SELECT name FROM pragma_table_info("observations") WHERE "notnull" = 1;

WITH latest AS (
  SELECT *, row_number() OVER (PARTITION BY platform, item_key ORDER BY sampled_at DESC) AS rank
  FROM observations
)
SELECT platform, item_id, status, sampled_at,
       (platform IS NOT NULL) + (item_key IS NOT NULL) + (canonical_url IS NOT NULL) +
       (source_url IS NOT NULL) + (sampled_at IS NOT NULL) + (status IS NOT NULL) +
       (extractor_path IS NOT NULL) + (issues IS NOT NULL) AS required_present,
       views, likes, comments_count, creator_followers
FROM latest WHERE rank = 1 ORDER BY platform, item_id;
```

```text
Required: platform, item_key, canonical_url, source_url, sampled_at, status, extractor_path, issues
platform   item_id              status  sampled_at                   required  views     likes   comments  followers
instagram  Chunk8-jurw          ok      2026-11-27T01:01:24.404544Z  8/8       NULL      971989  15703     NULL
reddit     6rrwyj               ok      2026-11-27T01:01:40.259658Z  8/8       NULL      NULL    NULL      NULL
tiktok     7047596209028074758  ok      2026-11-27T01:01:20.289344Z  8/8       1400000   270400  4403      8100000
youtube    IW8j1nNe5xk          ok      2026-11-27T01:03:58.090697Z  8/8       794360    29264   391       2580000
youtube    W0D8InBUi1E          ok      2026-11-27T01:01:09.364133Z  8/8       1206132   68959   1400      2580000
```

`PRAGMA journal_mode` returned `wal`, `PRAGMA user_version` returned `2`, and `PRAGMA integrity_check` returned `ok`. The history query returned 3 samples for `W0D8InBUi1E`, from `2026-11-27T00:57:58.507283Z` through `2026-11-27T01:01:09.364133Z`.

## Feature extraction

`./sf harvest --transcribe --features 'https://www.youtube.com/shorts/IW8j1nNe5xk'` exited 0.

```sql
SELECT item_id, sampled_at, transcript_language, json_array_length(transcript_words) AS word_count,
       json_extract(transcript_words, '$[0]') AS first_word, scene_timestamps, cuts_per_minute,
       loudness_lufs, audio_duration_seconds, silence_seconds, silence_ratio, speech_ratio_estimate, issues
FROM observations WHERE platform = 'youtube' AND item_id = 'IW8j1nNe5xk'
ORDER BY sampled_at DESC LIMIT 1;
```

```text
item_id                IW8j1nNe5xk
sampled_at             2026-11-27T01:03:58.090697Z
language               en
word_count             185
first_word             {'word': 'Generally', 'start': 0.0, 'end': 0.44}
scene_timestamps       [1.0, 3.88, 15.6, 22.28, 26.12, 39.72, 42.64, 52.12]
cuts_per_minute        8.0321
loudness_lufs          -17.62
audio_duration_seconds 59.7682
silence_seconds        3.8741
silence_ratio          0.06482
speech_ratio_estimate  0.93518
issues                 []
```

The example loader returned one complete latest feature row. The feature run finished despite macOS startup warnings from duplicate AVFoundation Objective-C symbols in the OpenCV and PyAV wheels.

## DSH, browser, and regressions

1. The original `web` profile's pinned git dependency `dsh-taskswarm@0.2.38` failed its prepare build with `ERR_PNPM_PREPARE_PACKAGE`. The isolated `shortform-web` profile installed modsearch 5.10.17 and dsh-web-fetch-playwright 0.2.23. DSH's composed config showed `searchProvider: modsearch` and `fetchProvider: playwright`. The profile started. The plugin’s Playwright provider rendered Example Domain using the installed DSH peer dependency.
2. Local plain fetch returned Google API documentation and Hacker News Markdown. Local JSON passthrough returned Reddit oEmbed JSON. Local Chrome and a CDP session rendered Example Domain. The CDP check confirmed that existing page IDs were preserved.
3. A live missing Reddit URL ran against a temporary ledger. `--dry-run` exited 1 with `unavailable` and created no database. The writing run exited 1 and stored `('unavailable', 'zzzzzzzzzz', NULL, NULL)` for status, item ID, views, and title.
4. Local fixtures verified 2,000-character truncation, nested-comment exclusion, signed Reddit score, YouTube 50-ID chunks, actual zeros, extended `Retry-After`, same-sample upsert, an additive migration, time-series reads, and latest-only aggregation. `compileall` and `pip check` exited 0.

## Verification limits

Reddit top-level comments and score were fixture-verified because the live public JSON route rejected anonymous access. Instagram's authenticated Instaloader route, live YouTube Data API requests, and Apify calls require credentials and were outside the keyless run. No implementation TODOs remain.

## Transport hardening verification

The checks below ran on November 26, 2026 local time. The work uses the unchanged base `config.toml`. Live write checks used a temporary ledger. A separate SQLite copy of the project ledger migrated from version 2 to 4 with all 11 existing observations preserved and `integrity_check` returning `ok`.

| Step | Change and proof |
| --- | --- |
| 0 | Baseline commit `901cfc8` and `git check-ignore` verified the rollback point and all eight ignore patterns. The virtual environment has curl_cffi 0.17.0. |
| 1 | `TransportTest` verified impersonation, certifi, the cap, status attributes, and header stripping across same- and cross-origin redirects. TikTok `7047596209028074758` and YouTube `IW8j1nNe5xk` matched their pre-change harvests on every field except `sampled_at` immediately after this step. |
| 2 | `FailureTest` covered all eight classes, browser 403 retry, and the ledger migration. A restricted Reddit route persisted `login_wall`. |
| 3 | `LadderTest` verified budgets, escalation, and the two-failure breaker. Live TikTok, YouTube, and Reddit oEmbed returned data. TikTok's test item had no standalone title. A dedicated Playwright profile enumerated Instagram posts. oEmbed thumbnails are present in harvest JSONL when available. |
| 4 | `RedditTest` exercised OAuth grants, expiration, static fallback, and archive normalization. A live two-item harvest returned scores and comment counts of 14,483/470 and 16/0 from PullPush, about six seconds apart. Both set `lane=pullpush`. |

| Step | Change and proof |
| --- | --- |
| 5 | `CookiesTest` verified jar isolation, age warnings, and mode 600. A live public YouTube harvest succeeded through `cookie-jar` with a header-only fixture jar. |
| 6 | `GovernorTest` clocked a seven-second wait and verified that a 240-second window deferred two TikTok items while YouTube completed. A later live PullPush 429 deferred Reddit for 240 seconds. |
| 7 | `TransportTest` verified manifest counts, bytes, latency, 429 waits, and credential exclusion. A live batch manifest reported two 200s and two 403s. |
| 8 | `QueueTest` verified recovery, deferral, limited drain/resume, terminal skips, and duplicate paid claims. The live batch replay reported zero requests and emitted zero observations. Query verified both archive digests and retrieval timestamps. |
| 9 | `MediaTest` observed HTTP ranges and zero audio requests on a cache hit. It verified a cut at 1.000 s. A live dry-run retained a 2.4 MB MKV and returned 185 words and six keyframe cuts. YouTube uploads, TikTok profiles, and Instagram profiles each yielded one live record with `--limit 1`. A mocked Apify timeout confirmed a 240-second deadline, the charge cap, and one POST across URL aliases. |

### HTTP observations

| Route | Plain curl | curl_cffi with Chrome or the stated live path |
| --- | --- | --- |
| Reddit permalink JSON | www 403. Old Reddit 302, then 200 on `/login/`. | www 403. Old Reddit 302, then 200 on `/login/`. The login page did not contain post JSON. |
| PullPush comments and submissions | Comment 403, submission 403. | Comment 200. Submission 200 for both historical items in each batch. The newest-submissions probe returned 429 and parked Reddit for 240 seconds. |
| oEmbed | TikTok 200 and YouTube 200. | TikTok 200, YouTube 200, Reddit 200. |
| Retired Instagram `?__a=1&__d=dis` | 404. | 404. The rendered Instagram item page also exposed no matching video payload. The Instagram profile page independently exposed a harvestable item. |
| Other measured routes | Reddit RSS probe 404. | Reddit RSS probe 404 and the new-posts page returned a 200 shell with zero post nodes. Apify's read-only actor metadata returned 200. The YouTube creators vanity URL returned 303 → 200 to `/ytcreators` without a channel ID. `@mkbhd` returned 200 and its uploads playlist expanded successfully. |

PullPush's retrieval timestamp describes the archive request. The latest-post probe reached a rate limit, so fresh-post coverage remains unverified. Live credentialed Reddit OAuth, authenticated cookie jars, and the Instaloader session were not exercised. The Apify POST was tested with fixtures and incurred no charge. Proxy transport stays unset. The successful media checks emitted the macOS OpenCV/PyAV duplicate-class warning.

`.venv/bin/python -m unittest discover -s tests -v` passed all 26 tests. `.venv/bin/python -m pip check` and `git diff --check` exited 0.

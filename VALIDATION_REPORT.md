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

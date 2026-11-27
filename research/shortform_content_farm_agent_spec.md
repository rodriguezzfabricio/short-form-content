# Automated Short-Form Content Farm — Engineering Specification for AI Agent

**Status:** Build-Ready Specification (v1.0, November 2026)  
**Target Host:** MacBook Air (M1, 2020) — macOS arm64, 16 GiB unified RAM, ~95 GiB free SSD, no CUDA  
**Budget Model:** Near-$0/month (open-source local tools + free-tier LLM APIs + Venice.ai pay-as-you-go TTS at ~$0.01–$0.015 per 60s video)

---

## 1. Mission, Scope & Hard Constraints

You are building an automated short-form video pipeline that scrapes and reverse-engineers viral content from YouTube Shorts, Instagram Reels, TikTok, and Reddit, extracts repeatable structural patterns (hooks, cut cadence, caption styles, visual overlays), generates original scripts and assets via AI agents, renders 1080×1920 MP4s locally, and supports scheduled publishing plus comment-keyword DM lead-magnet funnels.

### Hardware & Local Environment Guardrails (Non-Negotiable)

| Resource | Available on Host | Mandatory Engineering Rule |
| :--- | :--- | :--- |
| **CPU** | Apple M1 (arm64), 8 cores (4P + 4E) | Cap CPU-bound workers (FFmpeg, Whisper) at **4 threads/workers**. Allow **4–6 async workers** only for network I/O. |
| **GPU** | 8-core Apple Metal / MPS (**No CUDA / ROCm**) | **Zero local video diffusion, zero local LLM weights, zero local talking-head diffusion.** Use Apple hardware H.264 (`h264_videotoolbox`) for video encoding. |
| **RAM** | 16 GiB unified (**~8–10 GB practical ceiling**, swap active) | Enforce a **1-job Mutex (`RENDER_LOCK`)** for Chromium capture and FFmpeg assembly. Peak working set must stay **under 4.5 GB**. Never run Docker + Postgres + Redis. |
| **Disk** | ~95 GiB free SSD | Disable Git LFS on clones, skip optional media packs, stream scraped MP4s to `/tmp`, extract 1 fps keyframes + transcript, and **delete raw MP4s immediately**. Keep rolling scratch **< 5 GB**. |
| **Power / Thermal** | Fanless chassis; often on battery / Low Power Mode | Check battery state before starting batch renders (skip if unplugged and < 25%); insert a 30-second thermal cooldown between consecutive renders; cap unattended batches to 3–5 videos. |
| **Installed Toolchain** | Python 3.12.7 (`uv 0.9.18`), Node.js 24.21.0 (`npm 11.19.0`), Go 1.24.5, OpenJDK 21.0.5, git 2.50.1 | Use **Python + `uv` + SQLite (WAL mode)** for orchestration and **Node.js 24** for OpenMotion / OFM. Do not require Docker daemon or Rust. |

---

## 2. Target Content Archetypes & Human Replacement Rules

Every generated video must target one of five reverse-engineered archetypes. Human talking-head presenters in reference videos are always replaced by an AI persona, 2D reactive rig, or faceless visual layer.

| ID | Archetype | Visual & Audio Production Stack | Human Replacement Strategy |
| :--- | :--- | :--- | :--- |
| **1** | **Programmatic 2D Motion-Diagram Explainers** *(Build First)* | Pure [OpenMotion](https://github.com/nexu-io/openmotion) HTML/SVG/CSS animated diagrams, charts, kinetic type + Venice TTS + `.ass` captions. | None needed (faceless technical canvas). |
| **2** | **Faceless Cartoon Avatar + Gameplay B-Roll + Info Cards** | OpenMotion top-half graphic cards + pre-clipped local gameplay B-roll + word-highlighted `.ass` captions + comment-keyword CTA. | 2D HTML/Canvas PNGTuber rig driven by TTS audio amplitude / word timestamps (0 GPU). |
| **3** | **Faceless Avatar + Fast-Cut Archival/Scraped Media** | Harvested [EAC](https://github.com/Ebony-Vinyl/EAC-design-world) `stock_search` (Wikimedia Commons, Pexels, Pixabay) + beat-sync cuts + `clip.motion` pan/zoom + dual-layer captions. | Pre-rendered 3D-style Mii idle/talking sprite loop (alpha PNG/WebM). |
| **4** | **Hybrid Presenter + UI/Vector Motion Graphics** | OpenMotion talking-head/UI callout templates + animated counters + harvested EAC chunked FFmpeg + lead-magnet CTA. | Split-screen 2D SVG/Canvas vector presenter rig composited over kinetic UI animations. |
| **5** | **Stylized 3D / Illustrated Narrative Explainers** | Free-tier image generation API (Gemini / Hugging Face) for 2–3s illustrated cutaway frames + EAC beat-sync + Ken Burns motion + SFX/CC music bed + bold pop-in captions. | Faceless illustrated storytelling (no local 3D diffusion). |

---

## 3. Repository Decisions (What to Keep, Harvest, or Skip)

Do **not** install all four repositories as full monolithic studios. Follow these exact integration boundaries:

| Repository | License | Role in System | Exact Integration Rule & Caveats |
| :--- | :--- | :--- | :--- |
| [Ebony-Vinyl/dsh-our-free-model](https://github.com/Ebony-Vinyl/dsh-our-free-model) (OFM) | MIT (core) | **LLM & Vision Router** (`127.0.0.1:18899`) | **Use headless.** Lean on its **76-provider Aggregate BYOK lane** (free-tier keys for Gemini, Groq, Cerebras, SambaNova, OpenRouter, NVIDIA NIM) + `combo:<name>` failover chains + RTK tool-output compaction. Put keyless OpenCode/Kilo lanes at the bottom of failover chains as overflow only. **Never** install unscoped `dsh-our-free-model` from npm (untrusted third-party package); clone from GitHub or use `@ebony-vinyl/dsh-our-free-model`. |
| [nexu-io/openmotion](https://github.com/nexu-io/openmotion) | Apache-2.0 | **Primary Reverse-Engineering (`Motion.md`) & HTML-to-MP4 Engine** | **Use headlessly via CLI/MCP.** Clone shallow with LFS disabled: `git -c filter.lfs.process= -c filter.lfs.smudge= -c filter.lfs.required=false clone --depth 1 --single-branch --branch main https://github.com/nexu-io/openmotion.git`. Pin a working commit. **Disable all paid cloud media defaults** (GPT Image, Seedance, Suno, ElevenLabs). |
| [Ebony-Vinyl/EAC-design-world](https://github.com/Ebony-Vinyl/EAC-design-world) | AGPL-3.0 | **Harvested Media Utilities Only** | **Do not run as a second studio.** Port only 4 modules into `renderers/eac_modules/`: (1) chunked multi-pass FFmpeg renderer (OOM prevention), (2) `beats` sync + `clip.motion`/`clip.speed`, (3) `stock_search` (Wikimedia Commons, Pexels, Pixabay, Jamendo CC music), and (4) `faster-whisper-tiny` + `.ass` subtitle burn-in. Skip `media.zip` and Chinese GPT-SoVITS. |
| [superdesigndev/treg](https://github.com/superdesigndev/treg) | Apache-2.0 + non-compete | **Local OAuth & Secret Proxy** (`127.0.0.1:18790`) | **Self-host locally on SQLite (`uv sync && uv run python -m treg`).** Never spend paid `treg.to` catalog credits (TikHub, Firecrawl, Fish Audio, `make-ugc`). Use strictly as a Fernet-encrypted credential vault and single-flight OAuth refresher (`oauth.py`, `health.py`) for YouTube Data API v3 and Meta Graph API tokens. |

---

## 4. Voice Synthesis Specification (Venice.ai + Local Draft Fallback)

Production narration uses the user's **Venice.ai API key** via the OpenAI-compatible [Venice Audio Speech API](https://docs.venice.ai/models/text-to-speech) (`POST https://api.venice.ai/api/v1/audio/speech`).

### Selected Production Voice Models (Pick One Default, Config-Swappable)

| Model | Venice Price / 1M Chars | ~Cost / 60s Short (~825 chars) | ~Cost / 100 Shorts | Best Use Case |
| :--- | :--- | :--- | :--- | :--- |
| **[xAI TTS v1](https://venice.ai/models/tts-xai-v1)** *(Recommended Default)* | **$18.75** | $0.0155 | $1.55 | 26 voices, low latency, supports expressive **speech tags** for pacing and emphasis (ideal for Archetypes 1, 3, 4, 5). Returns `mp3`, `wav`, or `pcm`. |
| **[Inworld TTS-1.5 Max](https://docs.venice.ai/models/text-to-speech)** *(Budget Expressive Alt)* | **$12.50** | $0.0103 | $1.03 | 14 voices, expressive character/agent delivery (ideal for Archetype 2 two-character dialogue or maximum volume). Returns `wav`. |

### Voice Implementation Rules
1. **Local $0 Draft Mode:** Support a `--draft` flag that routes TTS to local **Kokoro-82M** (runs on M1 CPU, ~300 MB RAM, $0) during script/layout iteration so debugging never spends Venice balance. Never pay Venice `$3.50 / 1M chars` for `tts-kokoro` when it runs locally for free.
2. **Mandatory Post-TTS Alignment Step:** Venice `/api/v1/audio/speech` returns raw audio **without word-level timestamps**. Every Venice TTS call must be immediately followed by local `faster-whisper-tiny` (with `pip install "av<19"` to avoid PyAV 19 metadata regressions) to extract millisecond word boundaries for synchronized `.ass` pop-in captions and PNGTuber mouth movement.

---

## 5. Complete Automation DAG & Runtime Topology

### Execution DAG (Mermaid)

```mermaid
flowchart TD
    T[Trigger: macOS launchd cron or CLI URL] --> A

    subgraph IO_LANE["PARALLEL I/O LANE (4–6 async workers · <400 MB RAM)"]
        A["Stage A: Trend Scrape<br/>yt-dlp + Reddit .json + YouTube Data API v3"] -->|/tmp raw MP4| B1
        B1["Stage B1: Extract & Purge<br/>1fps keyframes + faster-whisper-tiny<br/>rm raw_video.mp4 immediately"] --> B2
        B2["Stage B2: Vision Reverse-Engineer<br/>OFM Gateway -> Vision LLM<br/>Emit blueprint.json + Motion.md"] --> C
        C["Stage C: Script & Archetype Router<br/>OFM combo: failover + RTK compaction<br/>Enforce visual variation rules + Archetype 1–5"]

        C --> D1["Stage D1: Voice & Timing<br/>Venice API (xAI TTS v1 / Inworld 1.5 Max)<br/>+ faster-whisper-tiny word timestamps"]
        C --> D2["Stage D2: Visual / Scene Code<br/>OpenMotion HTML/SVG scenes<br/>+ 2D PNGTuber rig if Archetype 2–4"]
        C --> D3["Stage D3: B-Roll, Art & SFX<br/>Harvested EAC stock_search (CC/Pexels)<br/>+ free-tier image API if Archetype 5"]

        D1 --> J["Join Gate: SQLite ASSETS_READY"]
        D2 --> J
        D3 --> J
    end

    J -->|Acquire SQLite RENDER_LOCK| E1

    subgraph M1_LOCK["M1 SERIAL RENDER MUTEX (1 worker max · <4.5 GB RAM)"]
        E1["Stage E1: Frame Capture<br/>Headless OpenMotion Chromium<br/>1080x1920 @ 30fps, safe-zone CSS"] --> E2
        E2["Stage E2: Chunked FFmpeg Assembly<br/>Harvested EAC multi-pass + -threads 4<br/>ASS word captions + h264_videotoolbox<br/>Write out.tmp.mp4 -> atomic rename"] --> E3
        E3["Stage E3: Automated QA & Purge<br/>ffprobe duration/loudness/blackframe<br/>3-frame VLM check via OFM<br/>rm /tmp/frames + release RENDER_LOCK"]
    end

    E3 -->|First 20–30 videos| REV["Human Review Folder<br/>2-min approval gate"]
    REV --> F1
    E3 -.->|After QA calibrated| F1

    subgraph DIST["DISTRIBUTION & 24/7 EDGE FUNNEL"]
        F1["Stage F1: Scheduled Publish<br/>YouTube Data API v3 + Meta Graph API<br/>(Self-hosted Treg OAuth refresh)<br/>TikTok staging export"] --> F2
        F2["Stage F2: Comment-to-DM Funnel<br/>Cloudflare Worker (Free Tier, 24/7)<br/>IG Comment Webhook -> Meta Messaging API DM"] --> F3
        F3["Stage F3: Metrics Feedback<br/>Log views/retention to SQLite<br/>Rank next Stage A scrape weights"]
    end
```

### Monorepo Directory Structure

```text
content-farm/
├── orchestrator/              # Python 3.12 + uv
│   ├── scheduler.py           # launchd / cron loop + battery check
│   ├── state.py               # SQLite WAL queue + RENDER_LOCK with stale timeout
│   ├── scraper.py             # yt-dlp + Reddit .json + YouTube Data API v3
│   ├── extractor.py           # 1fps PNG extraction + faster-whisper-tiny + rm MP4
│   ├── agents.py              # Calls local OFM (:18899) for B2 & C
│   ├── tts.py                 # Venice.ai (xAI TTS v1 / Inworld 1.5 Max) + Kokoro draft
│   └── qa_gate.py             # ffprobe + 3-frame VLM sanity check
├── gateways/                  # Always-on light proxies (<180 MB RAM total)
│   ├── ofm/                   # dsh-our-free-model (:18899)
│   └── treg/                  # Self-hosted treg (:18790) for OAuth refresh
├── renderers/                 # Executed strictly inside 1x RENDER_LOCK
│   ├── openmotion/            # Pinned shallow clone (no Git LFS)
│   ├── eac_modules/           # Harvested chunked FFmpeg, beats, stock_search, ASS
│   └── avatar_rig/            # 2D HTML/Canvas audio-reactive PNGTuber
├── edge-dm/                   # Cloudflare Worker (TypeScript, deployed to free tier)
│   └── webhook.ts             # Meta IG comment keyword ("DESIGN", "eyes") -> DM
└── data/
    ├── farm.db                # SQLite WAL state, variation history, metrics
    ├── cache/                 # Reusable B-roll & CC music (5 GB LRU cap)
    ├── review/                # Rendered MP4s awaiting approval / TikTok staging
    └── tmp/                   # Per-job scratch (purged on completion/failure)
```

### SQLite Job State Machine

Every job row in `data/farm.db` transitions atomically through:
`QUEUED -> SCRAPED -> BLUEPRINTED -> ASSETS_READY -> RENDERING -> QA_PASS -> REVIEW_READY -> PUBLISHED -> PURGED` (or `FAILED_RETRYABLE` / `DEAD_LETTER`).

- **Stale Lock Recovery:** `RENDER_LOCK` stores `(job_id, pid, heartbeat_ts)`. If the MacBook sleeps or crashes mid-encode, a heartbeat older than 180 seconds with a dead PID automatically releases the lock, deletes `out.tmp.mp4`, and re-queues the job from `ASSETS_READY`.

### Stage-by-Stage Component & Data Contracts

| Stage | Core Tool / Repo | Input -> Output Artifact | Concurrency | Retry / Safety Rule |
| :--- | :--- | :--- | :--- | :--- |
| **A · Scrape** | `yt-dlp`, Reddit `.json`, YouTube Data API v3 | Niche config -> `meta.json` + temp MP4 | 4–6 async | Run max 1–2x/day; exponential backoff on 429. |
| **B · Rev-Eng** | `faster-whisper-tiny` + [OFM](https://github.com/Ebony-Vinyl/dsh-our-free-model) vision | Temp MP4 -> `blueprint.json` + `Motion.md` | 2–4 async | Delete temp MP4 inside `finally:` block. |
| **C · Script** | [OFM](https://github.com/Ebony-Vinyl/dsh-our-free-model) (`combo:` + RTK) | `blueprint.json` -> `script.json` + archetype + style seed | 4–6 async | Validate strict JSON schema; enforce non-repeating style seed. |
| **D · Assets** | [Venice TTS](https://docs.venice.ai/models/text-to-speech) + `faster-whisper-tiny` + [OpenMotion](https://github.com/nexu-io/openmotion) + [EAC](https://github.com/Ebony-Vinyl/EAC-design-world) `stock_search` | `script.json` -> `voice.wav`, `words.json`, HTML scene, B-roll/SFX | 4–6 async | Draft mode uses local Kokoro ($0); cache B-roll with 5 GB LRU limit. |
| **E · Render** | [OpenMotion](https://github.com/nexu-io/openmotion) Chromium + [EAC](https://github.com/Ebony-Vinyl/EAC-design-world) chunked FFmpeg | `asset_manifest.json` -> `final.mp4` (1080×1920 @ 30fps) | **1x Mutex** | `-c:v h264_videotoolbox -threads 4`; atomic write `out.tmp.mp4` -> `final.mp4`; 30s cooldown. |
| **F · Publish** | Self-hosted [Treg](https://github.com/superdesigndev/treg) OAuth + Cloudflare Worker | `final.mp4` -> Live Short/Reel + 24/7 DM webhook | Event-driven | Refresh OAuth before upload; TikTok exports to `data/review/tiktok/`. |

---

## 6. Known Flaws, Risks & Mandatory Engineering Mitigations

Any agent implementing this system **must** build mitigations for the following six real-world failure modes:

1. **Platform "200-View Jail" & Repetitive Content Flags:** Identical templates, recycled gameplay loops, and repeated music tracks get throttled or demonetized.
   - *Mitigation:* Store a `style_seed` (palette, font pair, layout variant, music track ID, B-roll clip ID) in `farm.db` and forbid reusing the same combination within the last 15 videos.
2. **TikTok Auto-Posting Restriction & Meta App Review:** TikTok's Content Posting API limits unapproved apps to private/draft uploads. Meta's comment-to-DM webhook requires an Instagram Business/Creator account linked to a Facebook Page, App Review for `instagram_manage_comments` / `instagram_manage_messages`, and hourly DM throttling.
   - *Mitigation:* Auto-publish to YouTube Shorts and Instagram Reels first; drop TikTok-ready MP4s + caption text into `data/review/tiktok/` for manual/scheduled upload until TikTok app audit is complete. Rate-limit Cloudflare Worker DM replies with randomized reply copy.
3. **Silent HTML/SVG Visual Bugs & Safe-Zone Collisions:** LLM-generated OpenMotion scenes can compile cleanly while clipping text off-screen or hiding captions behind TikTok/Reels bottom-right UI buttons.
   - *Mitigation:* Inject a global CSS safe-zone wrapper into every OpenMotion template (**top 15%, bottom 25%, right 15% strictly clear of text/captions**). Require `qa_gate.py` (duration match, loudness check, black-frame detection, 3-frame VLM visual check) AND route the first **20–30 videos** to `data/review/` for human sign-off before enabling auto-publish.
4. **Scraper Rot & Keyless LLM Outages:** Instagram and TikTok regularly break `yt-dlp`/cookie scrapers; OFM's keyless OpenCode/Kilo lanes trigger 6-hour `429` circuit breakers and can change upstream paths without notice.
   - *Mitigation:* Treat YouTube Data API v3 + Reddit `.json` as the primary stable ingestion backbone; limit IG/TikTok scraping to 1–2 low-frequency runs/day. Back OFM's `combo:` chains with legitimate free-tier BYOK keys (Gemini, Groq, Cerebras, OpenRouter) rather than relying solely on keyless lanes.
5. **Venice TTS Missing Word Timestamps:** Calling Venice `/api/v1/audio/speech` returns audio without word boundaries.
   - *Mitigation:* Always pipe Venice audio through local `faster-whisper-tiny` (`av<19`) to produce `words.json` before generating `.ass` captions or PNGTuber mouth keyframes.
6. **Laptop Sleep Corruption, Thermal Throttling & Copyright Claims:** Closing the M1 Air lid mid-encode leaves corrupt files; long batches thermally throttle; scraped archival footage/trending audio triggers Content ID.
   - *Mitigation:* Enforce atomic temp-file renames, stale-lock recovery, battery/plug-in checks, 30s inter-job cooldowns, and CC0/CC-BY media (`Wikimedia Commons`, `Pexels`, `Pixabay`, `Jamendo`) for automated music beds.

---

## 7. Phased Build Roadmap & Acceptance Criteria

Build and verify strictly in this order:

1. **Phase 1 — Core Render Spine (Archetype 1):** Stand up headless `dsh-our-free-model` (`:18899`), shallow-cloned `OpenMotion` (no LFS), `tts.py` (Venice `xAI TTS v1` or `Inworld TTS-1.5 Max` + Kokoro `--draft`), `faster-whisper-tiny` alignment, and `RENDER_LOCK`.
   - *Exit test:* One CLI command turns a topic string into a valid 1080×1920 2D explainer MP4 with synced `.ass` captions, safe-zone compliance, and peak RAM < 4.5 GB.
2. **Phase 2 — Scraping & Reverse-Engineering (Stages A & B):** Implement `scraper.py`, `extractor.py`, and `agents.py` backed by `data/farm.db`.
   - *Exit test:* Passing a viral Short/Reel URL outputs `blueprint.json` + `Motion.md` and leaves 0 bytes of raw MP4 in `data/tmp/`.
3. **Phase 3 — Archetypes 2–5 & Chunked Assembly:** Port EAC's chunked FFmpeg runner, beat-sync, `stock_search`, and build the 2D HTML/Canvas PNGTuber rig.
   - *Exit test:* Batch queue renders 3 consecutive videos across different archetypes using `-c:v h264_videotoolbox` with automatic scratch cleanup and no swap spike.
4. **Phase 4 — Semi-Automated Review, OAuth & Edge DM Funnel (Stage F):** Stand up self-hosted `treg` (`:18790`) for YouTube/Meta OAuth refresh, deploy `edge-dm/webhook.ts` to Cloudflare Workers, and wire `data/review/` approval into scheduled publishing.
   - *Exit test:* Approved video uploads to YouTube Shorts / Instagram Reels and a test comment keyword triggers an automated DM within 5 seconds while the MacBook lid is closed.

---

## 8. Reference Repositories & APIs

- [Ebony-Vinyl/dsh-our-free-model](https://github.com/Ebony-Vinyl/dsh-our-free-model) ([English Docs](https://github.com/Ebony-Vinyl/dsh-our-free-model/blob/main/README_EN.md))
- [nexu-io/openmotion](https://github.com/nexu-io/openmotion) ([Install Guide](https://github.com/nexu-io/openmotion/blob/main/docs/install.md))
- [Ebony-Vinyl/EAC-design-world](https://github.com/Ebony-Vinyl/EAC-design-world)
- [superdesigndev/treg](https://github.com/superdesigndev/treg)
- [Venice.ai Text-to-Speech API Docs](https://docs.venice.ai/models/text-to-speech) ([xAI TTS v1](https://venice.ai/models/tts-xai-v1))

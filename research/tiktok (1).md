# Research Harness Specification: Deterministic Verification, Ledger & Controlled Web Sourcing (Surfaces 1–6)

**Status:** Co-Design Blueprint (v1.0, November 24, 2026)  
**Target Machine:** MacBook Air (M1, 2020) — 16 GiB RAM (~8–10 GB usable), ~95 GiB free SSD, Python 3.12 + `uv`, SQLite (WAL mode)  
**Core Rule:** AI agents never scrape freely, never do math in their heads, and never write unverified facts to memory. **Python scripts fetch, calculate, and verify; AI agents only read verified snapshots and propose structured claims.**

---

## 1. The 6 Research Surfaces & Core Parameters

This harness researches all 6 agreed surfaces so we can discover (a) the highest-potential niches from zero followers, (b) what actually separates breakouts from flops, and (c) the fastest realistic path to money before building the automated `ready_to_upload/` video factory.

| Surface | Core Parameters Extracted | Exact Math Method (Computed by Python Only) |
| :--- | :--- | :--- |
| **1. Longitudinal Creator Histories** | Last 30–50 videos per small/mid creator (<50K subs/followers): `views`, `likes`, `comments`, `duration_sec`, `publish_ts`, `title`. | Robust log-outlier score $Z_{c,i} = \frac{\ln(V_{c,i}+1) - \text{median}_c}{\max(1.4826 \cdot \text{MAD}_c,\, 0.5)}$ with minimum breakout floor ($V \ge 10{,}000$), plus within-creator paired differencing $\Delta X = X_{\text{breakout}} - X_{\text{flop}}$. |
| **2. Lightweight Audio & Pacing Telemetry** | `ffmpeg silencedetect` pauses (>0.35s), `faster-whisper-tiny` word timestamps, `pyloudnorm` loudness (LUFS). | Speaking velocity $\text{WPM} = N_{\text{words}} / (T_{\text{sec}}/60)$, opening 3s density $W_{0\text{–}3}$, dead-air fraction $p_{\text{dead}} = \sum \Delta t_{\text{silence}>0.35\text{s}} / T_{\text{sec}}$, and survival hazard $h(t)$ on your own uploads. |
| **3. Lightweight Shot-Cut & Visual Hash Telemetry** | `PySceneDetect` cut timestamps, 1–2 fps keyframe L1 pixel diffs, 64-bit perceptual hash (`pHash`) on keyframes. | Mean cut interval $\mu_{\text{cut}}$, first-5s cuts $K_{0\text{–}5}$, max static-screen duration, and normalized Hamming distance $d_H(h_{\text{new}}, h_j) / 64$ against prior renders. |
| **4. Platform-Stratified Engagement & Comment Intent** | Available counts per platform (`views`, `likes`, `saves`, `shares`, `comments`) + top public comment text regex. | Beta-Binomial Empirical Bayes shrinkage $\hat{r}_i = \frac{k_i + \alpha_0}{n_i + \alpha_0 + \beta_0}$, within-platform percentile rank $P_i \in [0,1]$, question density ($N_{\text{"?"}}/N_{\text{comments}}$), and DM-keyword ratio ($N_{\text{keyword}}/N_{\text{comments}}$). |
| **5. Upstream Information-Cascade Feeds** | Timestamped velocity from Hacker News, Reddit `.json`, GitHub Trending, arXiv/HF Papers, Wikimedia Pageviews, Google Trends. | Anomaly velocity $Z_{\text{up}}(t) = \frac{\Delta \ln(Y_t+1) - \mu_{\text{topic}}}{\sigma_{\text{topic}}}$ and cascade lag $\Delta t_{\text{lag}} = t_{\text{first breakout}} - t_{\text{upstream spike}}$. Pairs with `Sat < 0.45` to catch fresh topics. |
| **6. Monetization & Policy Grounding** | Official platform rules (YPP, TikTok Creator Rewards, IG Trial Reels), real creator RPMs, affiliate CPA/recurring rates, TikTok Shop categories, and commercial ad presence. | Grounded Niche Expected Value `EV(n)` scored twice per niche: **Fastest Cash EV** (affiliates / TikTok Shop / digital offers) vs. **Scale Ad-RPM EV** (>60s TikTok & 3-min Shorts). |

---

## 2. Repository Structure (`research-harness/`)

Every piece of raw evidence, math, and verification lives in one clean local folder so no agent can lose or corrupt state:

```text
research-harness/
├── config/
│   ├── allowed_sources.yaml     # Strict domain/API allowlist + rate limits
│   └── schemas.py               # Pydantic schemas for every agent & script output
├── ledger/
│   ├── schema.sql               # SQLite WAL tables (append-only claims & audit log)
│   ├── db.py                    # Safe read/write helpers + transaction locks
│   └── research_ledger.db       # Single source of truth
├── raw_snapshots/               # Immutable files named <sha256>.txt or <sha256>.json
├── collectors/                  # Deterministic Python fetchers (NO LLMs)
│   ├── snapshot_proxy.py        # Fetches allowlisted URL -> saves raw text + SHA-256
│   ├── youtube_collector.py     # YouTube Data API v3 + throttled yt-dlp (--sleep-interval)
│   ├── upstream_collector.py    # HN, Reddit .json, GitHub, arXiv, Wikimedia, Trends
│   └── comment_intent.py        # Question density + DM keyword regex extractor
├── telemetry/                   # M1-safe local media extractors (cap 4 threads, purge MP4)
│   ├── audio_pacing.py          # ffmpeg silencedetect + faster-whisper-tiny + pyloudnorm
│   └── visual_pacing.py         # PySceneDetect + 1-2fps L1 diff + 64-bit pHash
├── math_engine/                 # Deterministic stats (agents NEVER compute these)
│   ├── breakout_z.py            # Z_{c,i}, dispersion floor, paired deltas (Delta X)
│   ├── empirical_bayes.py       # Beta-Binomial shrinkage + within-platform percentiles
│   ├── upstream_velocity.py     # Z_up anomaly score + cascade lag
│   └── niche_ev.py              # Dual EV(n): Fastest Cash vs. Ad RPM
├── checkers/                    # The 4 deterministic truth gates
│   ├── verify_sources.py        # Allowlist + snapshot existence + SHA-256 integrity
│   ├── verify_quotes.py         # Exact substring check inside raw_snapshots/
│   ├── verify_math.py           # Recomputes every number from raw DB columns
│   └── verify_context.py        # Anti-context-rot, append-only memory, conflict detector
└── agents/                      # Stateless fresh-context sub-agent runners
    ├── brief_builder.py         # Exports compact (<8K token) verified JSON task briefs
    └── runner.py                # Runs agent -> routes output through all 4 checkers
```

---

## 3. Layer 1: SQLite Ledger & Deterministic Truth Checkers

AI agents suffer from four predictable failure modes during long research projects: **hallucinated citations**, **misquoted rules**, **broken mental math**, and **context rot** (earlier facts getting warped as chat threads grow). We block all four with deterministic Python gates.

### Core Ledger Tables (`ledger/schema.sql`)

| Table | Purpose | Key Guardrails |
| :--- | :--- | :--- |
| `snapshots` | Stores every fetched web page, API JSON, or transcript. | Primary key `snapshot_id`, `url`, `domain`, `fetched_at`, `sha256`, `local_path`. Immutable once written. |
| `creators` & `videos` | Longitudinal 30–50 video histories per creator. | Unique constraint on `(platform, video_id)`. Stores raw integer counts only (no computed rates). |
| `video_telemetry` | Local audio/visual pacing features per video. | Linked by `video_id`: `wpm`, `w_0_3`, `dead_air_pct`, `lufs`, `mean_cut_sec`, `cuts_0_5`, `max_static_sec`, `phash_json`. |
| `computed_metrics` | All math outputs (`z_outlier`, `r_hat`, `p_rank`, `delta_x`, `z_up`, `niche_ev`). | Written **only** by `math_engine/*.py` with `formula_version` and `computed_at`. Agents have read-only access. |
| `claims` | Every qualitative fact, policy rule, RPM range, or monetization finding written by an agent. | Requires `snapshot_id`, `verbatim_quote`, `char_start`, `char_end`, `claim_text`, `numeric_value` (optional), and `status` (`PENDING` / `VERIFIED` / `REJECTED` / `CONFLICT`). |
| `agent_runs` | Full audit trail of every sub-agent call. | Logs `agent_role`, `brief_sha256`, `input_tokens`, `claims_submitted`, `claims_verified`, `claims_rejected`. |

### The 4 Deterministic Checkers (Every Agent Output Must Pass All 4)

1. **`verify_sources.py` (Source & Hash Gate)**
   - Checks that every `url` belongs to an approved domain in `config/allowed_sources.yaml`.
   - Checks that `snapshot_id` exists in the `snapshots` table and that the file on disk in `raw_snapshots/` still matches its recorded `sha256` hash.
   - *Fail action:* Rejects the claim immediately (`REJECTED: INVALID_SOURCE_OR_HASH`).

2. **`verify_quotes.py` (Verbatim Quote & Span Checker)**
   - Every claim submitted by an agent must include a `verbatim_quote` copied from the snapshot it read.
   - The script normalizes whitespace/unicode punctuation in both the quote and `raw_snapshots/<sha256>.txt`, then verifies the **exact substring** exists in the raw file and records `(char_start, char_end)`.
   - *Fail action:* If the quote is paraphrased, altered, or fabricated, the script marks the claim `REJECTED: QUOTE_NOT_FOUND` and returns the exact error so the agent must re-read the snapshot or drop the claim.

3. **`verify_math.py` (Zero-LLM-Math Gate)**
   - Agents are blocked by Pydantic schema from writing to `computed_metrics`.
   - Whenever a summary report or final brief cites a number (like a creator's $Z_{c,i}$, save-to-like $\hat{r}_i$, or niche `EV(n)`), `verify_math.py` recomputes the metric directly from raw SQLite columns and asserts `abs(cited_value - computed_value) <= 1e-4`.
   - Enforces data hygiene: zero `NaN`/`Inf` values in required columns, dispersion floor $\max(1.4826 \cdot \text{MAD}_c, 0.5)$, and minimum breakout floor ($V \ge 10{,}000$).

4. **`verify_context.py` (Anti-Context-Rot & Memory Integrity Gate)**
   - **Fresh Context Per Task:** `brief_builder.py` compiles a fresh, bounded JSON input (strictly under **8,000 tokens**) containing only `VERIFIED` ledger rows relevant to the current step. Agents never inherit long multi-turn chat histories.
   - **Append-Only Memory:** Verified rows in `claims` are never silently overwritten. New findings append new rows linked to new `snapshot_id`s.
   - **Contradiction Detector:** If two `VERIFIED` claims describe the same `(platform, metric_name, niche)` and their numeric ranges disagree by more than 15%, the checker automatically flags both rows as `CONFLICT` and pauses synthesis until resolved with a higher-tier source.
   - **Freshness Check:** Flags any platform-policy snapshot whose publication/fetch date is older than 180 days as `STALE_REVIEW_REQUIRED`.

---

## 4. Layer 2: Controlled Internet Allowlist (`allowed_sources.yaml`)

Agents are **never** let loose on open web search. Every site is assigned to **Tier A** (fetched programmatically by Python scripts) or **Tier B** (fetched through `snapshot_proxy.py` so raw text is saved and hashed before an agent sees it).

| Surface | Tier A: Programmatic Python Collectors (No LLM) | Tier B: Curated Web Sources (Snapshot-Proxied Only) |
| :--- | :--- | :--- |
| **1. Creator Histories** | YouTube Data API v3 (`googleapis.com/youtube/v3`), throttled `yt-dlp` metadata (`youtube.com`, public `tiktok.com` web metadata where exposed) with `--sleep-interval`. | None (all metadata collected deterministically by Python). |
| **2. Audio & Pacing** | Local `ffmpeg silencedetect`, `faster-whisper-tiny`, `pyloudnorm` on temporary audio streams (raw MP4 deleted immediately). | None (100% local deterministic compute). |
| **3. Shot-Cut & Visual Hash** | Local `PySceneDetect`, OpenCV/Pillow 1–2 fps keyframe L1 diff, `imagehash` 64-bit `pHash`. | None (100% local deterministic compute). |
| **4. Engagement & Comments** | YouTube Data API v3 `commentThreads`, public engagement counts, local regex for `?` and DM keywords. | None (100% deterministic extraction). |
| **5. Upstream Trends** | Hacker News Firebase API (`hacker-news.firebaseio.com`), Reddit public JSON (`reddit.com/r/.../.json`), GitHub API (`api.github.com`), arXiv API (`export.arxiv.org`), Hugging Face Papers API (`huggingface.co/api/daily_papers`), Wikimedia Pageviews API (`wikimedia.org/api/rest_v1`), Google Trends (`trends.google.com`). | None (all JSON/API feeds). |
| **6. Policy, Monetization & M1 Stack** | None (qualitative + numeric extraction via verified snapshots). | **Official Policy Docs:** `support.google.com/youtube`, `blog.youtube`, `newsroom.tiktok.com`, `support.tiktok.com`, `about.fb.com`, `creators.instagram.com`, `developers.facebook.com`.<br>**Real Creator Economics:** `reddit.com/r/PartneredYoutube`, `reddit.com/r/TikTokMonetizing`, `reddit.com/r/NewTubers`, `indiehackers.com`.<br>**Affiliate & Payout Directories:** `partnerstack.com`, `impact.com`, `affiliate-program.amazon.com`, `beehiiv.com`, `tiktok.com` Shop Seller University.<br>**M1 Stack & Licenses:** `github.com/nexu-io/openmotion`, `github.com/remotion-dev/remotion`, `docs.venice.ai`, `aistudio.google.com`, `developers.google.com/profile/help/benefits`. |

### Explicitly Blocked / Out-of-Scope Sources
- **No offensive/bypass tooling:** Zero MITM proxies, mobile TLS-pinning bypasses, LAN sniffers, or red-team/ASM scanners (`XingRin`, `InScan`, `fscan`, `CScan`).
- **No generic SEO creator blogs:** Block unverified "how to go viral" listicle blogs unless they publish raw datasets or link directly to an official platform doc.
- **No ungrounded summaries:** Agents cannot cite a search snippet alone—`snapshot_proxy.py` must fetch and hash the full primary page first.

---

## 5. Layer 3: Step-by-Step Researcher Execution Protocol

We execute strictly one phase at a time. No phase starts until the previous phase's deterministic exit gate passes 100%.

| Phase | What Runs | Deterministic Exit Gate |
| :--- | :--- | :--- |
| **Phase 0: Build the Truth Harness** | Create `research_ledger.db`, `allowed_sources.yaml`, `snapshot_proxy.py`, and all 4 checkers (`verify_sources`, `verify_quotes`, `verify_math`, `verify_context`). | Run an automated adversarial test suite: intentionally feed 5 fake quotes, 3 wrong math numbers, 2 blocked domains, and 1 conflicting RPM. **100% must be caught and rejected.** |
| **Phase 1: Seed & Collect Surfaces 1–5** | Pick 6–8 diverse candidate niches (not just tech—include finance, productivity, history/storytelling, consumer tech/gadgets, career/business, health/habits). Pull 30–50 videos per <50K creator via `youtube_collector.py`, run `audio_pacing.py` + `visual_pacing.py`, and purge temp MP4s immediately. | SQLite holds $\ge 600$ videos across $\ge 20$ small/mid creators, 0 raw MP4s left on disk, peak RAM < 4.5 GB, and `verify_math.py` reports 0 schema errors. |
| **Phase 2: Run Deterministic Math Engine** | Run `breakout_z.py`, `empirical_bayes.py`, `upstream_velocity.py` to compute $Z_{c,i}$, paired deltas ($\Delta X$), $\hat{r}_i$, and $P_i$. | Every metric verified by `verify_math.py`. Outputs `verified_quant_findings.json` showing which niches and pacing features actually separate breakouts from flops. |
| **Phase 3: Controlled Agent Research (Surface 6)** | Dispatch 4 stateless sub-agents strictly against `allowed_sources.yaml` Tier B URLs via `snapshot_proxy.py`: **(1) Policy & Compliance**, **(2) Creative & Faceless Forensics**, **(3) Monetization & RPM/Affiliate Economics**, **(4) M1 Render Spine & QA**. | Every claim in `claims` passes `verify_sources.py` + `verify_quotes.py` + `verify_context.py`. Any `CONFLICT` rows are surfaced and resolved before ranking. |
| **Phase 4: Dual EV Verdict & Harness Lock** | Run `niche_ev.py` combining Phase 2 quant data + Phase 3 verified monetization numbers to rank niches by **Fastest Cash EV** and **Scale Ad-RPM EV**. | Produce final 1-page decision report picking the top 1–2 niches, fastest money model, and locked single render engine for your automated `ready_to_upload/` video pipeline. |

---

## 6. Decisions to Lock Together Before Writing Phase 0 Code

Before we write the first Python script in Phase 0, confirm these three choices:

1. **Candidate Niche Pool (6–8 broad niches for Phase 1):** Should we start with a balanced pool—for example: (1) AI/Tech tools, (2) Personal Finance/Side Income, (3) Productivity/Career hacks, (4) Consumer Gadgets/Software Alternatives, (5) History/True-Story explainers, and (6) Science/Health habits—or swap any out?
2. **Primary Data Backbone for Phase 1:** Are you okay using **YouTube Data API v3 + throttled `yt-dlp`** as the primary longitudinal dataset (where views are guaranteed public) and using public TikTok/IG web metadata as secondary validation?
3. **First Script to Build Together:** Should we start immediately by building **Phase 0** (`schema.sql`, `allowed_sources.yaml`, `snapshot_proxy.py`, and the 4 deterministic checkers + adversarial unit test)?

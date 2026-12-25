# YouTube Shorts Agent

This repository owns Shorts script generation and orchestration. Product facts can come from either `Swar-i-K/amazon-video-agent/projects/` or `Swar-i-K/affiliate-control-center/projects/`; the selected source is read-only during a Shorts run.

## What it does

1. You select a project folder from `amazon-video-agent/projects/` or `affiliate-control-center/projects/` and choose the source repository.
2. The workflow checks out both source repositories, resolves the selected project, and fetches only that project's required Git LFS media.
3. It copies the selected project and its referenced product folders into the Shorts workspace and the temporary video-agent render workspace.
4. `scriptgen.py` creates the Shorts narration using only the supplied product facts.
5. Deterministic checks validate product names, exact fact references, product coverage, product order, the single final CTA, and the 30-second maximum.
6. `render_shorts.py` hands the approved script to the connected video-agent renderer through its Python package. The adapter uses an in-memory configuration and suppresses the renderer's stock outro, end card, and ranked-list product-links recap. Brief per-product callout panels remain; duplicate rank chips and the final link-promo recap are suppressed, and the panel disappears when the footage begins. It does not edit or push files to `amazon-video-agent`.
7. The workflow uploads the script, vertical MP4, thumbnail, captions, description, and a pinned comment containing the actual product URLs.

## Shorts script rules

- **Format:** 1080 × 1920 vertical (9:16).
- **Maximum duration:** 30 seconds for single-product, comparison, and ranked-list Shorts.
- **Single product:** 2–5 distinct, useful, fact-backed product points; exact full product name in the first spoken line.
- **Comparison/list:** every product appears exactly once, in the supplied order, with its exact full product name and 2–5 distinct fact-backed points.
- **Evidence:** each narration segment cites exact fact items from that product's `facts.yaml`. Unsupported lines, missing product coverage, and missing facts cause the script to fail rather than export an incomplete Short.
- **CTA:** exactly one final spoken CTA: “The link is in the comments.” for one product; “The links are in the comments.” for multiple products.
- No subscribe/like/share/follow requests, thank-you messages, generic intros, recaps, filler, spoken affiliate disclosures, Amazon mentions, or extra spoken outro.
- No affiliate disclosure, URL, Amazon Associates callout, or promotional end card inside the video. Captions remain burned in.
- Affiliate disclosure and actual product URLs are included in the description and pinned comment.

If all products and their minimum fact coverage cannot fit within 30 seconds, the generator stops with an error. It does not silently remove products or cut their features.

## Product facts

The source of truth is each selected product's `facts.yaml` in the chosen repository. The Shorts agent uses the same project reader for both sources:

- Product name, brand and category.
- Manufacturer claims and verified specifications.
- Supplied hands-on notes, pros, cons and not-for details.
- Optional use cases.

Brand claims remain attributed. Numbers must be present in the relevant product's facts. The generator must not invent firsthand testing, performance results, compatibility, prices, ratings, review counts, or product benefits.

For comparisons and lists, each product's narration can use only that product's own facts. The source list order is preserved exactly.

## One-time setup

Add these secrets to **youtube-affiliate-agent → Settings → Secrets and variables → Actions**:

- `GROQ_API_KEY` for script generation.
- The voice-provider key you actually use: `INWORLD_API_KEY`, `ELEVENLABS_API_KEY`, `OPENAI_API_KEY`, or `OPENROUTER_API_KEY`.

The workflow uses the selected voice provider. Edge voices do not require a provider API key. Usage-billed voice options remain subject to the workflow's per-run approval inputs and the video-agent config safeguards.

**No `VIDEO_AGENT_TOKEN` is required.** The workflow checks out the public video-agent source read-only and renders in its own temporary workspace. It does not dispatch another workflow or push generated scripts into the source repository.

## Run it

1. Open the **Actions** tab in `youtube-affiliate-agent`.
2. Select **YouTube Shorts Agent** → **Run workflow**.
3. Choose **Project source**: `affiliate-control-center` or `amazon-video-agent`. `Auto` checks both and prefers `amazon-video-agent` when the same folder exists in both.
4. Enter the exact project folder name from that repository's `projects/` directory (an ASIN or comparison/list folder).
5. Choose the visual template and voice.
5. Approve usage-billed voice options only if you intend to use them.
6. Run the workflow and download the `shorts-package` artifact.

The artifact contains the generated script and metadata plus the rendered MP4, thumbnail, captions, description, pinned comment, and review files when rendering succeeds. A script-generation or render failure is reported in the workflow summary; a successful GitHub commit alone is not treated as proof of a working video.

## YouTube link behavior

YouTube may not make URLs in Shorts descriptions or comments clickable. The pinned comment includes the actual product URLs for viewers who can copy them. If you need a reliably clickable destination, add your product-links page to the channel profile and consider directing viewers there instead.

## Repository boundaries

- `youtube-affiliate-agent` owns Shorts prompts, script generation, workflow orchestration, source staging, and the renderer adapter.
- `amazon-video-agent` remains the rendering library and one supported product-facts source.
- `affiliate-control-center` is an additional supported project/facts source.
- Both source repositories are checked out read-only. Only the selected project and its referenced product folders are copied into the temporary Shorts/render workspaces; neither source repository is modified.
- The existing long-form `script.md` files remain untouched. Shorts are rendered from the YouTube agent's generated script in a temporary workspace.

## References

- YouTube Shorts duration and aspect ratio: https://support.google.com/youtube/answer/15424877
- Upload Shorts: https://support.google.com/youtube/answer/12779649
- Captions and subtitles: https://support.google.com/youtube/answer/2734796
- Hashtags: https://support.google.com/youtube/answer/6390658
- Video tags: https://support.google.com/youtube/answer/146402
- Shorts link behavior: https://support.google.com/youtube/answer/13748639

# YouTube Shorts Agent

Turns one existing project in `Swar-i-K/amazon-video-agent` into a ready-to-review vertical YouTube Short. It generates a short, fact-checked narration and upload package, hands the script to the video agent, and starts its render workflow.

## What it does

1. You enter one project folder name from `amazon-video-agent/projects/` in the workflow.
2. The agent fetches that project's facts and only its required LFS media.
3. It generates a Shorts script using the project's existing facts, keywords and footage descriptions. It does not invent product features, specs, personal testing or rankings.
4. It creates a title, description intro, a small set of tags, relevant hashtags, a shot list and a review brief.
5. It commits the script to a unique `shorts_scripts/<run-id>.md` path in the video-agent repository, then dispatches the video agent to render that exact file in vertical 9:16 format.
6. The video agent produces the MP4, a portrait thumbnail PNG, burned-in captions, an SRT caption file, description text and a review checklist.

The existing long-form `script.md` is never overwritten. Each run gets its own uniquely named Shorts script file, so concurrent or repeated renders cannot pick up another run’s script.

## YouTube Shorts defaults

- **Frame:** 1080 × 1920 (9:16 vertical).
- **Target duration:** 20–30 seconds for ranked-list Shorts, including five-product lists. Other Shorts use their own shorter format targets.
- **Ranked-list hard cap:** 30 seconds. The workflow disables the renderer's automatic subscribe intro and like/share/thanks outro so narration time goes to product features and the single comments CTA.
- **Captions:** burned into the video plus a timed `.srt` file.
- **Thumbnail:** generated as a 2160 × 3840 (9:16) PNG. A custom 9:16 Shorts thumbnail can be uploaded in YouTube Studio on a computer when the channel is verified. If your channel is not verified or the option is unavailable, select a frame in the YouTube mobile app.
- **Title:** generated under 70 characters (YouTube allows up to 100).
- **Description:** maximum 5,000 characters; first lines explain the video, with the affiliate disclosure and product links supplied by the video agent.
- **Tags:** a concise relevant set. YouTube says tags play a minimal discovery role except for common misspellings, so title and description take priority.
- **Hashtags:** normally 3–5 relevant hashtags, not a large block.

## Affiliate-link limitation

YouTube does **not** make URLs in Shorts descriptions or Shorts comments clickable. The description still contains the affiliate links and disclosure for transparency, but the spoken/on-screen CTA directs viewers to the channel profile link. Add your affiliate landing page or product-links page to the channel profile. You can also attach a related public or unlisted long-form video to a Short where YouTube Studio offers that option.

Do not tell viewers that a URL in the Shorts description or comments is clickable.

## One-time setup

### Required secrets in this repository

In `youtube-affiliate-agent` → Settings → Secrets and variables → Actions, add:

- `GROQ_API_KEY`: the key used by this agent to write the script.
- `VIDEO_AGENT_TOKEN`: a GitHub fine-grained personal access token that can access **only** `Swar-i-K/amazon-video-agent`, with:
  - Contents: Read and write
  - Actions: Read and write

The token is needed because this workflow commits `shorts_script.md` to the video-agent repository and dispatches its render workflow. Do not put the token in a YAML file or commit it.

The voice/render API keys remain in the **amazon-video-agent** repository secrets; this workflow does not copy or expose them.

## Run it

1. Open the **Actions** tab in `youtube-affiliate-agent`.
2. Select **YouTube Shorts Agent** → **Run workflow**.
3. Enter the exact project folder name from `amazon-video-agent/projects/` (for example an ASIN or a comparison/list folder).
4. Choose the visual template and voice.
5. Run the workflow.

The workflow's artifact contains the script, title/description/tags/hashtags, shot list and checks. The workflow summary links to the separate video-agent render run; download the finished MP4 and supporting files from that run's artifact.

### Project types

- Single-product folders are supported.
- Comparison folders are supported.
- Top-N list folders are supported by selecting the three highest-ranked entries for a short cut. The long-form list remains unchanged; the Shorts brief identifies the selected picks.

If a project is blocked because its facts are incomplete, fix the source `facts.yaml` / `compare.yaml` / `list.yaml` in the video-agent repository and rerun.

## Quality and safety rules

- Product facts come only from the selected project's facts files.
- Brand claims remain attributed; first-person statements require supplied hands-on notes.
- No invented prices, ratings, review counts, popularity claims, test results or unsupported product promises.
- Ranked-list Shorts retain every supplied product in its exact order; five-product lists are capped at 30 seconds by compressing each product to one concise, fact-backed sentence.
- The final MP4 and metadata are generated for human review; this agent does not publish to YouTube automatically.

## References

- YouTube Shorts duration and aspect ratio: https://support.google.com/youtube/answer/15424877
- Upload Shorts: https://support.google.com/youtube/answer/12779649
- Shorts thumbnail options: https://support.google.com/youtube/answer/72431
- Captions and subtitles: https://support.google.com/youtube/answer/2734796
- Hashtags: https://support.google.com/youtube/answer/6390658
- Video tags: https://support.google.com/youtube/answer/146402
- Shorts link behavior: https://support.google.com/youtube/answer/13748639

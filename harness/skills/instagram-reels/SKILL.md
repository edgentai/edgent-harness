---
name: instagram-reels
description: End-to-end production workflow for vertical 9:16 (1080x1920) Instagram Reels: retention-engineered scripts, safe-zone typography, TTS voiceover, custom B-roll/slide visuals, burned-in subtitles, ffmpeg assembly, and visual QA.
---

# Instagram Reels Production Workflow (9:16 Vertical Video)

Use this skill whenever the user asks to plan, script, generate assets for, assemble, or review an Instagram Reel, YouTube Short, or TikTok (9:16 vertical, 15-60 seconds).

## 1. Retention-Engineered Script & Shot Plan
Write `outputs/reel_plan.md` first:
- **Target length**: 20-45 seconds (~55-120 spoken words at ~2.6 words/sec).
- **0-2s Hook (Stop the Scroll)**: Open with a sharp pattern interrupt, contrarian claim, visual surprise, or relatable pain point. Zero throat-clearing ("Hey guys, today we're going to...").
- **2-30s Beat Structure**: One visual change or cut every **2.5-4 seconds**. Pair each narration beat with an explicit visual shot, on-screen headline (max 5-7 words), and pacing cue.
- **Final 3-5s Loop / CTA**: End with a clean payoff + single concrete CTA (save, comment a keyword, or try the link in bio) — ideally phrased to loop naturally back into the opening line.

## 2. Instagram Safe-Zone Layout Rules (1080x1920)
Design every generated frame, slide, and subtitle to stay inside the visible safe zone:
- **Top margin**: keep key text below `y = 220px` (avoids camera/header chrome).
- **Bottom margin**: keep subtitles and key visuals above `y = 1480px` (bottom ~23% is covered by username, caption, and audio bar).
- **Right margin**: leave `160px` clear on the right edge (like/comment/share/bookmark buttons).
- High contrast typography (bold sans-serif, dark outline/box behind white text) readable on a phone screen without zooming.

## 3. Asset Generation & Assembly Pipeline
1. **Voiceover (`tts_synthesize`)**:
   - Generate clean spoken narration into `outputs/voiceover.wav` (auto-selects Gemini TTS / OpenAI TTS / local `say`; specify expressive `style` instructions when using Gemini/OpenAI).
   - Check the returned `duration_s` and match total scene timings to the actual audio duration.
2. **Visuals (`generate_image` or `run_python`)**:
   - Generate bespoke 9:16 scenes with `generate_image(aspect_ratio="9:16", output_path="outputs/scene_01.png", ...)` or render crisp kinetic title/diagram slides via `run_python` (Pillow/SVG/Matplotlib) at `1080x1920`.
   - Inspect each visual (attached automatically by `generate_image` or via `read_file`) to catch garbled text or cramped margins.
3. **Subtitles (`outputs/captions.srt` or `outputs/captions.ass`)**:
   - Create short punchy caption chunks (3-5 words per cue, aligned to the voiceover timestamps) positioned in the lower-middle safe zone (`MarginV=420` in ASS, bold high-contrast font).
4. **Assembly (`video_assemble`)**:
   - Call `video_assemble(image_paths=[...], slide_durations=[...], audio_path="outputs/voiceover.wav", subtitles_path="outputs/captions.ass", aspect="9:16", output_path="outputs/reel.mp4")`.
   - Inspect the returned midpoint preview frame (`attach_image_path`) and verify `width=1080`, `height=1920`, `has_audio=True`, and non-zero `duration_s`.
   - Extract additional checks with `frame_at` (e.g., at `t=0.5s` for the hook frame and near the end) if needed.

## 4. Publishing Package & Review Gate
- Also write `outputs/caption_and_hashtags.md` with 2 hook caption variants, 5-8 targeted hashtags, cover-frame suggestion, and posting checklist.
- **Always call `request_review`** before uploading or posting to any live social account (e.g., via Playwright MCP) so the human signs off on the final rendered `outputs/reel.mp4` and caption.

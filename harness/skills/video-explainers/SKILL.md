---
name: video-explainers
description: Produce educational explainer videos (16:9 or 9:16) combining structured storyboards, Manim/Matplotlib/generated diagrams, synced TTS narration, subtitles, and ffmpeg assembly with visual frame verification.
---

# Educational Explainer Video Production

Use this skill when creating an educational explainer video, animated concept walkthrough, slide-cast lecture, or paper-to-video summary.

## 1. Storyboard & Narration Script
Before rendering any pixels, create `outputs/storyboard.json` (or `outputs/storyboard.md`) dividing the video into 5-12 distinct scenes:
- Each scene specifies: `scene_id`, `learning_point`, `narration` (spoken prose, natural contractions, no raw Markdown), `visual_spec` (exact diagram, equation, or plot to display), and `est_seconds`.
- Verify all equations, numbers, and factual claims with `calculate` / `run_python` or `ingest_source` citations before recording narration.

## 2. Audio-First Timing
- Synthesize narration per scene (or full script) via `tts_synthesize` into `outputs/audio/scene_XX.wav` (or `outputs/narration.wav`).
- Measure exact clip durations from the returned `duration_s` (or `ffprobe`) so visuals NEVER drift out of sync with speech.
- Generate an aligned `.srt` / `.ass` subtitle file in `outputs/subtitles.srt`.

## 3. Visual Rendering Options
Choose the cleanest visual backend available on this host:
- **Animated math / algorithms (`manim`)**: If `manim` is installed (`which manim` in `bash`), write a clean Manim scene script, render to MP4, and sync with `video_assemble(video_path=..., audio_path=...)`.
- **Programmatic diagrams & plots (`run_python`)**: Render crisp `1920x1080` (16:9) or `1080x1920` (9:16) PNG slide/diagram sequences using Python (Matplotlib / Pillow / SVG-to-PNG) with consistent dark/light theme, generous whitespace, and legible 36pt+ labels.
- **Illustrated concept art (`generate_image`)**: Generate bespoke visual metaphors or cover slides and inspect each returned image.

## 4. Assembly & Visual Verification
- Combine scenes + narration + subtitles via `video_assemble(output_path="outputs/explainer.mp4", aspect="16:9", ...)`.
- Visually inspect the attached preview frame (and spot-check complex equation scenes via `ingest_source` + `frame_at`) to verify:
  - No clipped text, overlapping plot labels, or unreadable font sizes.
  - Audio duration matches video duration cleanly without abrupt mid-sentence cutoffs.
- Deliver `outputs/explainer.mp4`, `outputs/storyboard.md`, and `outputs/subtitles.srt`.

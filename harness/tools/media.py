"""Multimodal ingestion & media creation tools (100% Python stdlib).

Provides first-class tools for interactive sessions and MCP:
- ``ingest_source``: ingest any PDF, DOCX, PPTX, EPUB, audio, video, or image
  into the content-addressed ``ArtifactStore`` with derived text/timeline views.
- ``tts_synthesize``: generate voiceover narration via Gemini TTS
  (``GEMINI_API_KEY``), OpenAI TTS (``OPENAI_API_KEY``), or local macOS ``say``.
- ``generate_image``: generate slides, diagrams, thumbnails, or B-roll stills
  via Gemini Image or OpenAI Images and attach the result for visual inspection.
- ``video_assemble``: assemble vertical 9:16 Reels, 16:9 explainers, or 1:1
  clips from images/video + audio + SRT/ASS subtitles via ``ffmpeg``, then
  probe the render and attach a midpoint preview frame for visual verification.
"""
from __future__ import annotations

import base64
import json
import os
import re
import shutil
import subprocess
import tempfile
import urllib.error
import urllib.request
import wave
from typing import Any, Optional

from ..core.utils import truncate
from ..modality import audio as audio_mod
from ..modality import image as image_mod
from ..modality import video as video_mod
from ..modality.ingest import IngestError, Ingestor
from ..sandbox.runner import run_subprocess, which
from .registry import ToolContext, ToolFailure, ToolRegistry, ToolSpec

S = {"type": "string"}
I = {"type": "integer"}
N = {"type": "number"}
B = {"type": "boolean"}


def _obj(props: dict[str, Any], required: list[str]) -> dict[str, Any]:
    return {"type": "object", "properties": props, "required": required, "additionalProperties": False}


def _http_json(
    url: str,
    payload: dict[str, Any],
    *,
    headers: Optional[dict[str, str]] = None,
    timeout_s: float = 120.0,
    opener=None,
) -> dict[str, Any]:
    body = json.dumps(payload).encode("utf-8")
    req_headers = {"Content-Type": "application/json", "User-Agent": "edgent-harness/0.2", **(headers or {})}
    req = urllib.request.Request(url, data=body, headers=req_headers, method="POST")
    open_fn = opener or urllib.request.urlopen
    try:
        with open_fn(req, timeout=timeout_s) as resp:
            raw = resp.read()
    except urllib.error.HTTPError as e:
        detail = ""
        try:
            detail = e.read().decode("utf-8", "replace")[:400]
        except Exception:
            pass
        raise ToolFailure("execution_error", f"HTTP {e.code} from media API: {detail or e.reason}", retryable=e.code in (429, 500, 502, 503, 504))
    except Exception as e:  # noqa: BLE001
        raise ToolFailure("execution_error", f"media API request failed: {e}", retryable=True)
    try:
        return json.loads(raw.decode("utf-8"))
    except Exception as e:  # noqa: BLE001
        raise ToolFailure("execution_error", f"invalid JSON response from media API: {e}")


def _http_bytes(
    url: str,
    payload: Optional[dict[str, Any]] = None,
    *,
    headers: Optional[dict[str, str]] = None,
    timeout_s: float = 120.0,
    opener=None,
) -> tuple[bytes, str]:
    body = json.dumps(payload).encode("utf-8") if payload is not None else None
    req_headers = {"User-Agent": "edgent-harness/0.2", **(headers or {})}
    if body is not None:
        req_headers.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(url, data=body, headers=req_headers, method="POST" if body is not None else "GET")
    open_fn = opener or urllib.request.urlopen
    try:
        with open_fn(req, timeout=timeout_s) as resp:
            raw = resp.read()
            ctype = resp.headers.get("Content-Type", "application/octet-stream") if getattr(resp, "headers", None) else "application/octet-stream"
            return raw, ctype
    except urllib.error.HTTPError as e:
        detail = ""
        try:
            detail = e.read().decode("utf-8", "replace")[:400]
        except Exception:
            pass
        raise ToolFailure("execution_error", f"HTTP {e.code} from media API: {detail or e.reason}", retryable=e.code in (429, 500, 502, 503, 504))
    except Exception as e:  # noqa: BLE001
        raise ToolFailure("execution_error", f"media API request failed: {e}", retryable=True)


def _gemini_key(ctx: ToolContext) -> str:
    return (
        str(ctx.extra.get("gemini_api_key") or "").strip()
        or os.environ.get("GEMINI_API_KEY", "").strip()
        or os.environ.get("GOOGLE_API_KEY", "").strip()
    )


def _openai_key(ctx: ToolContext) -> str:
    return str(ctx.extra.get("openai_api_key") or "").strip() or os.environ.get("OPENAI_API_KEY", "").strip()


def _extract_gemini_inline(data: dict[str, Any], mime_prefix: str = "") -> tuple[bytes, str]:
    for cand in data.get("candidates") or []:
        content = cand.get("content") or {}
        for part in content.get("parts") or []:
            inline = part.get("inlineData") or part.get("inline_data")
            if not isinstance(inline, dict):
                continue
            b64 = inline.get("data")
            mime = str(inline.get("mimeType") or inline.get("mime_type") or "")
            if b64 and (not mime_prefix or mime.lower().startswith(mime_prefix)):
                return base64.b64decode(b64), mime
    raise ToolFailure("execution_error", f"Gemini response did not contain inline data matching '{mime_prefix or '*'}'")


def _write_pcm_wav(pcm: bytes, dst: str, sample_rate: int = 24000, channels: int = 1, sample_width: int = 2) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(dst)), exist_ok=True)
    with wave.open(dst, "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(sample_width)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm)


def _probe_duration(path: str) -> Optional[float]:
    if path.lower().endswith(".wav"):
        info = audio_mod.probe_wav(path)
        if info and info.get("duration_s"):
            return round(float(info["duration_s"]), 3)
    vinfo = video_mod.probe(path)
    if vinfo and vinfo.get("duration_s"):
        return round(float(vinfo["duration_s"]), 3)
    return None


# ---------------------------------------------------------------- ingest_source
def ingest_source(ctx: ToolContext, a: dict[str, Any]) -> Any:
    """Ingest a document (PDF/DOCX/PPTX/EPUB), video, audio, or image into the artifact store."""
    rel = str(a["path"])
    full = ctx.workspace.resolve(rel)
    if not os.path.isfile(full):
        raise ToolFailure("not_found", f"file not found: {rel}", remediation="Check the path with list_files or glob_files.")
    work_dir = os.path.join(ctx.config.state_dir, "ingest_work")
    ing = Ingestor(ctx.store, ctx.config.modality, ctx.sidecars, work_dir=work_dir)
    try:
        art = ing.ingest_path(full, source=rel)
    except IngestError as e:
        raise ToolFailure("invalid_arguments", str(e))
    views = [v.name for v in ctx.store.views(art.id)]
    summary_view = ctx.store.get_view(art.id, "summary")
    text_view = ctx.store.get_view(art.id, "text")
    max_preview = int(a.get("max_preview_chars", 4000))
    preview = truncate(text_view.text or "", max_preview) if text_view else ""
    return {
        "artifact_id": art.id,
        "path": rel,
        "modality": art.modality.value,
        "mime": art.mime,
        "size": art.size,
        "views": views,
        "summary": summary_view.data() if summary_view else {},
        "text_preview": preview,
        "untrusted": True,
    }


# ---------------------------------------------------------------- tts_synthesize
def tts_synthesize(ctx: ToolContext, a: dict[str, Any]) -> Any:
    """Synthesize spoken audio (WAV/MP3) using Gemini TTS, OpenAI TTS, or local macOS `say`."""
    text = str(a["text"]).strip()
    if not text:
        raise ToolFailure("invalid_arguments", "text must be non-empty")
    out_rel = str(a.get("output_path") or "outputs/voiceover.wav")
    full_out = ctx.workspace.resolve(out_rel)
    os.makedirs(os.path.dirname(os.path.abspath(full_out)), exist_ok=True)
    provider = str(a.get("provider") or "auto").strip().lower()
    voice = str(a.get("voice") or "").strip()
    model = str(a.get("model") or "").strip()
    style = str(a.get("style") or "").strip()
    timeout_s = float(a.get("timeout_s", 120.0))
    opener = ctx.extra.get("media_opener")

    if provider == "auto":
        if _gemini_key(ctx):
            provider = "gemini"
        elif _openai_key(ctx):
            provider = "openai"
        elif shutil.which("say"):
            provider = "local_say"
        else:
            raise ToolFailure(
                "unavailable",
                "no TTS provider available",
                remediation="Set GEMINI_API_KEY (for Gemini TTS) or OPENAI_API_KEY (for OpenAI TTS), or run on macOS with `say`.",
            )

    if provider == "gemini":
        key = _gemini_key(ctx)
        if not key:
            raise ToolFailure("unavailable", "GEMINI_API_KEY / GOOGLE_API_KEY is not set")
        used_model = model or os.environ.get("GEMINI_TTS_MODEL", "gemini-2.5-flash-tts")
        used_voice = voice or "Kore"
        prompt_text = f"{style}:\n{text}" if style else text
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{used_model}:generateContent?key={key}"
        payload = {
            "contents": [{"parts": [{"text": prompt_text}]}],
            "generationConfig": {
                "responseModalities": ["AUDIO"],
                "speechConfig": {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": used_voice}}},
            },
        }
        data = _http_json(url, payload, timeout_s=timeout_s, opener=opener)
        raw_audio, mime = _extract_gemini_inline(data, mime_prefix="audio/")
        ext = os.path.splitext(full_out)[1].lower()
        if raw_audio[:4] == b"RIFF":
            wav_tmp = full_out if ext == ".wav" else full_out + ".tmp.wav"
            with open(wav_tmp, "wb") as fh:
                fh.write(raw_audio)
        else:
            m_rate = re.search(r"rate=(\d+)", mime)
            rate = int(m_rate.group(1)) if m_rate else 24000
            wav_tmp = full_out if ext == ".wav" else full_out + ".tmp.wav"
            _write_pcm_wav(raw_audio, wav_tmp, sample_rate=rate, channels=1, sample_width=2)
        if ext != ".wav":
            ffmpeg_exe = which("ffmpeg")
            if ffmpeg_exe:
                r = run_subprocess([ffmpeg_exe, "-hide_banner", "-nostats", "-y", "-i", wav_tmp, full_out], os.path.dirname(full_out) or ".", timeout_s=60)
                try:
                    os.remove(wav_tmp)
                except OSError:
                    pass
                if not r.ok:
                    raise ToolFailure("execution_error", f"ffmpeg failed converting TTS audio: {r.stderr[:300]}")
            else:
                os.replace(wav_tmp, full_out)
        return {
            "path": out_rel,
            "provider": "gemini",
            "model": used_model,
            "voice": used_voice,
            "bytes": os.path.getsize(full_out),
            "duration_s": _probe_duration(full_out),
        }

    if provider == "openai":
        key = _openai_key(ctx)
        if not key:
            raise ToolFailure("unavailable", "OPENAI_API_KEY is not set")
        base_url = os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1").rstrip("/")
        used_model = model or os.environ.get("OPENAI_TTS_MODEL", "gpt-4o-mini-tts")
        used_voice = voice or "alloy"
        ext = os.path.splitext(full_out)[1].lower().lstrip(".")
        fmt = ext if ext in ("mp3", "opus", "aac", "flac", "wav", "pcm") else "mp3"
        payload: dict[str, Any] = {"model": used_model, "input": text, "voice": used_voice, "response_format": fmt}
        if style:
            payload["instructions"] = style
        raw_audio, _ = _http_bytes(
            f"{base_url}/audio/speech",
            payload,
            headers={"Authorization": f"Bearer {key}"},
            timeout_s=timeout_s,
            opener=opener,
        )
        with open(full_out, "wb") as fh:
            fh.write(raw_audio)
        return {
            "path": out_rel,
            "provider": "openai",
            "model": used_model,
            "voice": used_voice,
            "bytes": os.path.getsize(full_out),
            "duration_s": _probe_duration(full_out),
        }

    if provider == "local_say":
        say_exe = shutil.which("say")
        if not say_exe:
            raise ToolFailure("unavailable", "macOS `say` command is not available on this host")
        ext = os.path.splitext(full_out)[1].lower()
        target = full_out if ext in (".wav", ".aiff", ".m4a") else full_out + ".tmp.wav"
        cmd = [say_exe]
        if voice:
            cmd.extend(["-v", voice])
        if target.endswith(".wav"):
            cmd.extend(["--file-format=WAVE", "--data-format=LEI16@22050"])
        cmd.extend(["-o", target, text])
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout_s)
        if proc.returncode != 0:
            raise ToolFailure("execution_error", f"say failed: {proc.stderr[:300]}")
        if target != full_out:
            ffmpeg_exe = which("ffmpeg")
            if ffmpeg_exe:
                r = run_subprocess([ffmpeg_exe, "-hide_banner", "-nostats", "-y", "-i", target, full_out], os.path.dirname(full_out) or ".", timeout_s=60)
                try:
                    os.remove(target)
                except OSError:
                    pass
                if not r.ok:
                    raise ToolFailure("execution_error", f"ffmpeg failed converting local_say output: {r.stderr[:300]}")
            else:
                os.replace(target, full_out)
        return {
            "path": out_rel,
            "provider": "local_say",
            "model": "macos-say",
            "voice": voice or "default",
            "bytes": os.path.getsize(full_out),
            "duration_s": _probe_duration(full_out),
        }

    raise ToolFailure("invalid_arguments", f"unknown TTS provider '{provider}'; expected auto, gemini, openai, or local_say")


# ---------------------------------------------------------------- generate_image
def generate_image(ctx: ToolContext, a: dict[str, Any]) -> Any:
    """Generate an image via Gemini Image or OpenAI Images and attach it for visual inspection."""
    prompt = str(a["prompt"]).strip()
    if not prompt:
        raise ToolFailure("invalid_arguments", "prompt must be non-empty")
    out_rel = str(a.get("output_path") or "outputs/image.png")
    full_out = ctx.workspace.resolve(out_rel)
    os.makedirs(os.path.dirname(os.path.abspath(full_out)), exist_ok=True)
    provider = str(a.get("provider") or "auto").strip().lower()
    aspect = str(a.get("aspect_ratio") or "").strip()
    size = str(a.get("size") or "").strip()
    model = str(a.get("model") or "").strip()
    timeout_s = float(a.get("timeout_s", 120.0))
    opener = ctx.extra.get("media_opener")

    if provider == "auto":
        if _gemini_key(ctx):
            provider = "gemini"
        elif _openai_key(ctx):
            provider = "openai"
        else:
            raise ToolFailure(
                "unavailable",
                "no image generation provider configured",
                remediation="Set GEMINI_API_KEY (for Gemini Image) or OPENAI_API_KEY (for OpenAI Images).",
            )

    if provider == "gemini":
        key = _gemini_key(ctx)
        if not key:
            raise ToolFailure("unavailable", "GEMINI_API_KEY / GOOGLE_API_KEY is not set")
        used_model = model or os.environ.get("GEMINI_IMAGE_MODEL", "gemini-2.5-flash-image")
        gen_cfg: dict[str, Any] = {"responseModalities": ["IMAGE", "TEXT"]}
        if aspect:
            gen_cfg["imageConfig"] = {"aspectRatio": aspect}
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{used_model}:generateContent?key={key}"
        data = _http_json(url, {"contents": [{"parts": [{"text": prompt}]}], "generationConfig": gen_cfg}, timeout_s=timeout_s, opener=opener)
        raw, mime = _extract_gemini_inline(data, mime_prefix="image/")
        with open(full_out, "wb") as fh:
            fh.write(raw)
        info = image_mod.describe(raw, mime or "image/png")
        return {
            "path": out_rel,
            "provider": "gemini",
            "model": used_model,
            "bytes": len(raw),
            **info,
            "attach_image_path": out_rel,
        }

    if provider == "openai":
        key = _openai_key(ctx)
        if not key:
            raise ToolFailure("unavailable", "OPENAI_API_KEY is not set")
        base_url = os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1").rstrip("/")
        used_model = model or os.environ.get("OPENAI_IMAGE_MODEL", "gpt-image-1")
        aspect_map = {"9:16": "1024x1536", "16:9": "1536x1024", "1:1": "1024x1024"}
        img_size = size or aspect_map.get(aspect, "1024x1024")
        data = _http_json(
            f"{base_url}/images/generations",
            {"model": used_model, "prompt": prompt, "size": img_size},
            headers={"Authorization": f"Bearer {key}"},
            timeout_s=timeout_s,
            opener=opener,
        )
        items = data.get("data") or []
        if not items:
            raise ToolFailure("execution_error", "OpenAI images API returned empty data list")
        first = items[0]
        if first.get("b64_json"):
            raw = base64.b64decode(first["b64_json"])
        elif first.get("url"):
            raw, _ = _http_bytes(str(first["url"]), timeout_s=timeout_s, opener=opener)
        else:
            raise ToolFailure("execution_error", "OpenAI images response lacked both b64_json and url")
        with open(full_out, "wb") as fh:
            fh.write(raw)
        info = image_mod.describe(raw, "image/png")
        return {
            "path": out_rel,
            "provider": "openai",
            "model": used_model,
            "bytes": len(raw),
            **info,
            "attach_image_path": out_rel,
        }

    raise ToolFailure("invalid_arguments", f"unknown image provider '{provider}'; expected auto, gemini, or openai")


# ---------------------------------------------------------------- video_assemble
_ASPECT_FILTERS = {
    "9:16": "scale=1080:1920:force_original_aspect_ratio=decrease,pad=1080:1920:(ow-iw)/2:(oh-ih)/2:black",
    "16:9": "scale=1920:1080:force_original_aspect_ratio=decrease,pad=1920:1080:(ow-iw)/2:(oh-ih)/2:black",
    "1:1": "scale=1080:1080:force_original_aspect_ratio=decrease,pad=1080:1080:(ow-iw)/2:(oh-ih)/2:black",
    "source": "scale=trunc(iw/2)*2:trunc(ih/2)*2",
}


def _escape_ffmpeg_filter_path(path: str) -> str:
    return path.replace("\\", "\\\\").replace(":", "\\:").replace("'", "\\'")


def video_assemble(ctx: ToolContext, a: dict[str, Any]) -> Any:
    """Assemble an MP4 video from images or a clip + optional audio + optional SRT/ASS subtitles via ffmpeg."""
    ffmpeg_exe = which("ffmpeg")
    if not ffmpeg_exe:
        raise ToolFailure("unavailable", "ffmpeg is required for video_assemble", remediation="Install ffmpeg (e.g. `brew install ffmpeg` or `apt install ffmpeg`).")

    out_rel = str(a["output_path"])
    full_out = ctx.workspace.resolve(out_rel)
    os.makedirs(os.path.dirname(os.path.abspath(full_out)), exist_ok=True)

    video_rel = a.get("video_path")
    image_rels = list(a.get("image_paths") or [])
    if not video_rel and not image_rels:
        raise ToolFailure("invalid_arguments", "provide either 'video_path' or a non-empty 'image_paths' list")
    if video_rel and image_rels:
        raise ToolFailure("invalid_arguments", "provide only one of 'video_path' or 'image_paths'")

    audio_rel = a.get("audio_path")
    audio_full: Optional[str] = None
    if audio_rel:
        audio_full = ctx.workspace.resolve(str(audio_rel))
        if not os.path.isfile(audio_full):
            raise ToolFailure("not_found", f"audio_path not found: {audio_rel}")

    subs_rel = a.get("subtitles_path")
    subs_full: Optional[str] = None
    if subs_rel:
        subs_full = ctx.workspace.resolve(str(subs_rel))
        if not os.path.isfile(subs_full):
            raise ToolFailure("not_found", f"subtitles_path not found: {subs_rel}")

    aspect = str(a.get("aspect") or "source").strip()
    if aspect not in _ASPECT_FILTERS:
        raise ToolFailure("invalid_arguments", f"unknown aspect '{aspect}'; expected one of {sorted(_ASPECT_FILTERS)}")
    vf_parts = [_ASPECT_FILTERS[aspect]]
    if subs_full:
        vf_parts.append(f"subtitles='{_escape_ffmpeg_filter_path(subs_full)}'")
    vf = ",".join(vf_parts)
    fps = int(a.get("fps", 30))
    timeout_s = float(a.get("timeout_s", 300.0))

    sb = ctx.config.sandbox
    sbx_kwargs = {
        "timeout_s": timeout_s,
        "cpu_seconds": max(int(timeout_s), sb.cpu_seconds),
        "memory_bytes": max(3 << 30, sb.memory_bytes),
        "allow_network": False,
        "extra_write_paths": sb.allowed_paths,
        "pass_env": sb.pass_env,
        "unrestricted_host": sb.unrestricted_host,
    }

    concat_file: Optional[str] = None
    try:
        if video_rel:
            video_full = ctx.workspace.resolve(str(video_rel))
            if not os.path.isfile(video_full):
                raise ToolFailure("not_found", f"video_path not found: {video_rel}")
            cmd = [ffmpeg_exe, "-hide_banner", "-nostats", "-y", "-i", video_full]
            if audio_full:
                cmd.extend(["-i", audio_full, "-map", "0:v:0", "-map", "1:a:0", "-shortest"])
            cmd.extend(["-vf", vf, "-r", str(fps), "-c:v", "libx264", "-pix_fmt", "yuv420p"])
            if audio_full:
                cmd.extend(["-c:a", "aac", "-b:a", "192k"])
            else:
                cmd.extend(["-c:a", "copy"])
            cmd.append(full_out)
        else:
            resolved_imgs: list[str] = []
            for rel in image_rels:
                fp = ctx.workspace.resolve(str(rel))
                if not os.path.isfile(fp):
                    raise ToolFailure("not_found", f"image_path not found: {rel}")
                resolved_imgs.append(fp)

            durations_in = a.get("slide_durations")
            if isinstance(durations_in, list) and durations_in:
                if len(durations_in) != len(resolved_imgs):
                    raise ToolFailure("invalid_arguments", f"slide_durations length ({len(durations_in)}) must match image_paths ({len(resolved_imgs)})")
                durations = [max(0.2, float(d)) for d in durations_in]
            elif audio_full:
                aud_dur = _probe_duration(audio_full) or (len(resolved_imgs) * float(a.get("seconds_per_slide", 4.0)))
                per = max(0.5, aud_dur / len(resolved_imgs))
                durations = [per] * len(resolved_imgs)
            else:
                per = max(0.2, float(a.get("seconds_per_slide", 4.0)))
                durations = [per] * len(resolved_imgs)

            scratch_dir = os.path.join(ctx.workspace.path, "scratch")
            os.makedirs(scratch_dir, exist_ok=True)
            fd, concat_file = tempfile.mkstemp(prefix="edgent_concat_", suffix=".txt", dir=scratch_dir)
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                for img_path, dur in zip(resolved_imgs, durations):
                    escaped = img_path.replace("'", "'\\''")
                    fh.write(f"file '{escaped}'\n")
                    fh.write(f"duration {dur:.3f}\n")
                # Repeat final frame per ffmpeg concat demuxer specification.
                last_escaped = resolved_imgs[-1].replace("'", "'\\''")
                fh.write(f"file '{last_escaped}'\n")

            cmd = [ffmpeg_exe, "-hide_banner", "-nostats", "-y", "-f", "concat", "-safe", "0", "-i", concat_file]
            if audio_full:
                cmd.extend(["-i", audio_full])
            cmd.extend(["-vf", vf, "-r", str(fps), "-c:v", "libx264", "-pix_fmt", "yuv420p"])
            if audio_full:
                cmd.extend(["-c:a", "aac", "-b:a", "192k", "-shortest"])
            cmd.append(full_out)

        res = run_subprocess(cmd, ctx.workspace.path, **sbx_kwargs)
        if not res.ok or not os.path.isfile(full_out):
            raise ToolFailure("execution_error", f"ffmpeg failed (rc={res.returncode}): {truncate(res.stderr, 600)}")
    finally:
        if concat_file and os.path.exists(concat_file):
            try:
                os.remove(concat_file)
            except OSError:
                pass

    probe = video_mod.probe(full_out) or {}
    out: dict[str, Any] = {
        "path": out_rel,
        "bytes": os.path.getsize(full_out),
        "aspect": aspect,
        **probe,
    }
    if a.get("preview_frame", True):
        dur = float(probe.get("duration_s") or 0.0)
        mid = max(0.0, dur / 2.0)
        stem = os.path.splitext(os.path.basename(full_out))[0]
        prev_rel = os.path.join("scratch", f"preview_{stem}.png")
        prev_full = ctx.workspace.resolve(prev_rel)
        os.makedirs(os.path.dirname(prev_full), exist_ok=True)
        if video_mod.frame_at(full_out, mid, prev_full, max_side=960):
            out["preview_frame_path"] = prev_rel
            out["attach_image_path"] = prev_rel
    return out


def register_media_tools(registry: ToolRegistry) -> ToolRegistry:
    """Register multimodal ingestion and media creation tools onto ``registry``."""
    specs = [
        ToolSpec(
            "ingest_source",
            "Ingest a PDF, DOCX, PPTX, EPUB, audio, video, or image file into the content-addressed artifact store and build searchable text/scene/transcript views (returns artifact_id and text_preview).",
            _obj({
                "path": S,
                "max_preview_chars": {"type": "integer", "minimum": 200, "maximum": 20000},
            }, ["path"]),
            ingest_source,
            permission="read",
            cost_class="moderate",
        ),
        ToolSpec(
            "tts_synthesize",
            "Generate a voiceover audio file (WAV/MP3) from text via Gemini TTS (GEMINI_API_KEY), OpenAI TTS (OPENAI_API_KEY), or local macOS `say`.",
            _obj({
                "text": S,
                "output_path": S,
                "provider": {"type": "string", "enum": ["auto", "gemini", "openai", "local_say"]},
                "voice": S,
                "model": S,
                "style": S,
                "timeout_s": {"type": "number", "minimum": 5, "maximum": 600},
            }, ["text"]),
            tts_synthesize,
            permission="network",
            side_effects=True,
            idempotent=False,
            timeout_s=180,
            cost_class="moderate",
        ),
        ToolSpec(
            "generate_image",
            "Generate an image (slide visual, diagram, Reel B-roll, thumbnail) via Gemini Image or OpenAI Images, save it to the workspace, and attach it for visual inspection.",
            _obj({
                "prompt": S,
                "output_path": S,
                "provider": {"type": "string", "enum": ["auto", "gemini", "openai"]},
                "aspect_ratio": S,
                "size": S,
                "model": S,
                "timeout_s": {"type": "number", "minimum": 5, "maximum": 300},
            }, ["prompt"]),
            generate_image,
            permission="network",
            side_effects=True,
            idempotent=False,
            timeout_s=180,
            cost_class="expensive",
        ),
        ToolSpec(
            "video_assemble",
            "Assemble an MP4 video (9:16 Reels, 16:9 explainers, 1:1, or source aspect) from image_paths or video_path with optional audio_path and SRT/ASS subtitles_path via ffmpeg, then probe and attach a midpoint preview frame.",
            _obj({
                "output_path": S,
                "video_path": S,
                "image_paths": {"type": "array", "items": S},
                "slide_durations": {"type": "array", "items": N},
                "seconds_per_slide": {"type": "number", "minimum": 0.2, "maximum": 600},
                "audio_path": S,
                "subtitles_path": S,
                "aspect": {"type": "string", "enum": ["9:16", "16:9", "1:1", "source"]},
                "fps": {"type": "integer", "minimum": 1, "maximum": 60},
                "preview_frame": B,
                "timeout_s": {"type": "number", "minimum": 10, "maximum": 900},
            }, ["output_path"]),
            video_assemble,
            permission="compute",
            side_effects=True,
            idempotent=False,
            timeout_s=620,
            cost_class="expensive",
        ),
    ]
    for s in specs:
        registry.register(s)
    return registry

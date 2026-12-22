"""Replaceable sidecar adapters (§1 principle 6).

Each sidecar is a callable. Defaults try local CLIs (tesseract) or an
OpenAI-compatible transcription endpoint; when nothing is available the
sidecar reports ``unavailable`` so the harness can say so honestly instead
of guessing.
"""
from __future__ import annotations

import html
import json
import os
import re
import shutil
import sys
import tempfile
import urllib.request
import uuid
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

from ..sandbox.runner import run_subprocess

OcrFn = Callable[[str], dict[str, Any]]  # path -> {"text": str, "boxes": [...], "available": bool}
SttFn = Callable[[str], dict[str, Any]]  # path -> {"segments": [...], "text": str, "available": bool}
CaptionFn = Callable[[str], dict[str, Any]]  # path -> {"caption": str, "available": bool}
EmbedFn = Callable[[list[str]], list[list[float]]]
TagFn = Callable[[str], dict[str, Any]]  # audio path -> {"events": [...], "available": bool}
DocExtractFn = Callable[[str, str], dict[str, Any]]  # (path, mime) -> {"text": str, "pages": int, "format": str, "available": bool}


def unavailable(what: str) -> dict[str, Any]:
    return {"available": False, "reason": f"{what} sidecar not configured", "text": "", "segments": [], "boxes": [], "events": []}


def _extract_docx(path: str) -> dict[str, Any]:
    with zipfile.ZipFile(path, "r") as zf:
        xml_bytes = zf.read("word/document.xml")
    root = ET.fromstring(xml_bytes)
    paragraphs: list[str] = []
    for p in root.iter():
        if p.tag.endswith("}p") or p.tag == "p":
            texts = [t.text for t in p.iter() if (t.tag.endswith("}t") or t.tag == "t") and t.text]
            line = "".join(texts).strip()
            if line:
                paragraphs.append(line)
    return {"available": True, "format": "docx", "pages": 1, "text": "\n\n".join(paragraphs)}


def _extract_pptx(path: str) -> dict[str, Any]:
    with zipfile.ZipFile(path, "r") as zf:
        slides = sorted(
            (n for n in zf.namelist() if re.fullmatch(r"ppt/slides/slide\d+\.xml", n)),
            key=lambda n: int(re.search(r"slide(\d+)\.xml$", n).group(1)),  # type: ignore[union-attr]
        )
        blocks: list[str] = []
        for idx, name in enumerate(slides, 1):
            root = ET.fromstring(zf.read(name))
            texts = [t.text.strip() for t in root.iter() if (t.tag.endswith("}t") or t.tag == "t") and t.text and t.text.strip()]
            blocks.append(f"[Slide {idx}]\n" + "\n".join(texts))
    return {"available": True, "format": "pptx", "pages": len(slides), "text": "\f".join(blocks)}


def _extract_epub(path: str) -> dict[str, Any]:
    with zipfile.ZipFile(path, "r") as zf:
        html_files = sorted(n for n in zf.namelist() if n.lower().endswith((".xhtml", ".html", ".htm")))
        chapters: list[str] = []
        for name in html_files:
            raw = zf.read(name).decode("utf-8", "replace")
            raw = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", raw, flags=re.S | re.I)
            txt = html.unescape(re.sub(r"<[^>]+>", " ", raw))
            txt = re.sub(r"[ \t]+", " ", txt)
            txt = re.sub(r"\n{3,}", "\n\n", txt).strip()
            if txt:
                chapters.append(txt)
    return {"available": True, "format": "epub", "pages": len(chapters), "text": "\f".join(chapters)}


def _extract_pdf(path: str, timeout_s: float = 120.0) -> dict[str, Any]:
    cwd = os.path.dirname(os.path.abspath(path)) or "."
    # 1. Try poppler `pdftotext` (preserves \f page breaks natively).
    exe = shutil.which("pdftotext")
    if exe:
        r = run_subprocess([exe, "-layout", path, "-"], cwd, timeout_s=timeout_s, cpu_seconds=int(timeout_s), memory_bytes=2 << 30)
        if r.ok:
            pages = [p.strip() for p in r.stdout.split("\f")]
            while pages and not pages[-1]:
                pages.pop()
            numbered = [f"[p.{i}]\n{pg}" for i, pg in enumerate(pages, 1)]
            return {"available": True, "format": "pdf", "extractor": "pdftotext", "pages": len(pages), "text": "\f".join(numbered)}
    # 2. Try optional Python libraries (PyMuPDF `fitz` or `pypdf`) if installed on host.
    for mod_name, snippet in (
        (
            "fitz",
            "import fitz, sys; doc=fitz.open(sys.argv[1]); "
            "print('\\f'.join(f'[p.{i+1}]\\n' + p.get_text('text') for i,p in enumerate(doc)))",
        ),
        (
            "pypdf",
            "import pypdf, sys; r=pypdf.PdfReader(sys.argv[1]); "
            "print('\\f'.join(f'[p.{i+1}]\\n' + (p.extract_text() or '') for i,p in enumerate(r.pages)))",
        ),
    ):
        r = run_subprocess(
            [sys.executable, "-c", snippet, path],
            cwd,
            timeout_s=timeout_s,
            cpu_seconds=int(timeout_s),
            memory_bytes=2 << 30,
        )
        if r.ok and r.stdout.strip():
            pages = r.stdout.split("\f")
            return {"available": True, "format": "pdf", "extractor": mod_name, "pages": len(pages), "text": r.stdout.strip()}
    return {
        "available": False,
        "format": "pdf",
        "reason": "PDF extractor unavailable (install `brew install poppler` for pdftotext, or `pip install pymupdf` / `pypdf`)",
        "text": "",
        "pages": 0,
    }


def default_document_extract(path: str, mime: str = "") -> dict[str, Any]:
    """Extract text from PDF, DOCX, PPTX, or EPUB using stdlib zip/XML or optional host PDF tools."""
    low = path.lower()
    if mime == "application/pdf" or low.endswith(".pdf"):
        return _extract_pdf(path)
    if mime == "application/zip" or low.endswith((".docx", ".pptx", ".epub")):
        try:
            with zipfile.ZipFile(path, "r") as zf:
                names = set(zf.namelist())
            if "word/document.xml" in names:
                return _extract_docx(path)
            if any(n.startswith("ppt/slides/slide") and n.endswith(".xml") for n in names):
                return _extract_pptx(path)
            if "META-INF/container.xml" in names or low.endswith(".epub"):
                return _extract_epub(path)
        except Exception as e:  # noqa: BLE001
            return {"available": True, "format": mime or "zip", "error": str(e), "text": "", "pages": 0}
    return unavailable(f"document extractor ({mime or os.path.splitext(path)[1]})")


def tesseract_ocr(path: str, timeout_s: float = 60.0) -> dict[str, Any]:
    exe = shutil.which("tesseract")
    if not exe:
        return unavailable("OCR (tesseract)")
    cwd = os.path.dirname(os.path.abspath(path)) or "."
    r = run_subprocess([exe, path, "stdout", "tsv"], cwd, timeout_s=timeout_s, cpu_seconds=int(timeout_s), memory_bytes=2 << 30)
    if not r.ok:
        return {"available": True, "error": r.stderr[:300], "text": "", "boxes": []}
    boxes = []
    words = []
    for line in r.stdout.splitlines()[1:]:
        cols = line.split("\t")
        if len(cols) < 12 or not cols[11].strip():
            continue
        try:
            conf = float(cols[10])
            x, y, w, h = (int(cols[6]), int(cols[7]), int(cols[8]), int(cols[9]))
        except ValueError:
            continue
        boxes.append({"text": cols[11], "box": [x, y, w, h], "conf": conf, "line": int(cols[4]), "block": int(cols[2])})
        words.append(cols[11])
    return {"available": True, "text": " ".join(words), "boxes": boxes}


def local_whisper_stt(model: str = "base", timeout_s: float = 600.0) -> SttFn:
    """Speech-to-text through a locally installed OpenAI `whisper` CLI binary."""

    def stt(path: str) -> dict[str, Any]:
        exe = shutil.which("whisper")
        if not exe:
            return unavailable("local whisper CLI")
        with tempfile.TemporaryDirectory(prefix="edgent_whisper_") as tmp:
            r = run_subprocess(
                [exe, path, "--model", model, "--output_format", "json", "--output_dir", tmp],
                tmp,
                timeout_s=timeout_s,
                cpu_seconds=int(timeout_s),
                memory_bytes=4 << 30,
            )
            if not r.ok:
                return {"available": True, "error": r.stderr[:400], "text": "", "segments": []}
            stem = os.path.splitext(os.path.basename(path))[0]
            out_json = os.path.join(tmp, f"{stem}.json")
            if not os.path.exists(out_json):
                return {"available": True, "error": "whisper did not write JSON transcript", "text": "", "segments": []}
            with open(out_json, "r", encoding="utf-8") as fh:
                data = json.load(fh)
        segments = [
            {
                "start": float(s.get("start", 0.0)),
                "end": float(s.get("end", 0.0)),
                "text": str(s.get("text") or "").strip(),
                "conf": float(1.0 + s.get("avg_logprob", -0.1)) if "avg_logprob" in s else 0.9,
                "speaker": s.get("speaker"),
            }
            for s in (data.get("segments") or [])
        ]
        return {"available": True, "text": str(data.get("text") or "").strip(), "segments": segments, "language": data.get("language")}

    return stt


def openai_transcription(base_url: str, api_key: str = "", model: str = "whisper-1", timeout_s: float = 300.0) -> SttFn:
    """Speech-to-text through an OpenAI-compatible ``/audio/transcriptions`` endpoint."""

    def stt(path: str) -> dict[str, Any]:
        boundary = uuid.uuid4().hex
        with open(path, "rb") as f:
            audio = f.read()
        parts = [
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"model\"\r\n\r\n{model}\r\n".encode(),
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"response_format\"\r\n\r\nverbose_json\r\n".encode(),
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"{os.path.basename(path)}\"\r\nContent-Type: application/octet-stream\r\n\r\n".encode() + audio + b"\r\n",
            f"--{boundary}--\r\n".encode(),
        ]
        body = b"".join(parts)
        headers = {"Content-Type": f"multipart/form-data; boundary={boundary}"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        req = urllib.request.Request(base_url.rstrip("/") + "/audio/transcriptions", data=body, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=timeout_s) as resp:
                data = json.loads(resp.read().decode("utf-8"))
        except Exception as e:  # noqa: BLE001
            return {"available": True, "error": str(e), "text": "", "segments": []}
        segments = []
        for s in data.get("segments", []):
            segments.append({"start": float(s.get("start", 0)), "end": float(s.get("end", 0)), "text": s.get("text", "").strip(),
                             "conf": float(1.0 + s.get("avg_logprob", 0.0)) if "avg_logprob" in s else 0.9, "speaker": s.get("speaker")})
        return {"available": True, "text": data.get("text", ""), "segments": segments, "language": data.get("language")}

    return stt


@dataclass
class Sidecars:
    ocr: OcrFn = field(default=tesseract_ocr)
    stt: Optional[SttFn] = None
    caption: Optional[CaptionFn] = None
    embed: Optional[EmbedFn] = None
    audio_tags: Optional[TagFn] = None
    document: DocExtractFn = field(default=default_document_extract)

    @classmethod
    def auto(cls) -> "Sidecars":
        """Auto-wire available host binaries & env-configured STT endpoints."""
        stt: Optional[SttFn] = None
        stt_url = os.environ.get("HARNESS_STT_URL", "").strip()
        stt_key = os.environ.get("HARNESS_STT_API_KEY", "").strip() or os.environ.get("OPENAI_API_KEY", "").strip()
        stt_model = os.environ.get("HARNESS_STT_MODEL", "").strip() or "whisper-1"
        if stt_url:
            stt = openai_transcription(stt_url, api_key=stt_key, model=stt_model)
        elif os.environ.get("OPENAI_API_KEY", "").strip():
            stt = openai_transcription("https://api.openai.com/v1", api_key=os.environ["OPENAI_API_KEY"].strip(), model=stt_model)
        elif shutil.which("whisper"):
            stt = local_whisper_stt(os.environ.get("HARNESS_WHISPER_MODEL", "base"))
        return cls(ocr=tesseract_ocr, stt=stt, document=default_document_extract)

    def run_ocr(self, path: str) -> dict[str, Any]:
        try:
            return self.ocr(path)
        except Exception as e:  # noqa: BLE001
            return {"available": True, "error": str(e), "text": "", "boxes": []}

    def run_stt(self, path: str) -> dict[str, Any]:
        if not self.stt:
            return unavailable("speech-to-text")
        try:
            return self.stt(path)
        except Exception as e:  # noqa: BLE001
            return {"available": True, "error": str(e), "text": "", "segments": []}

    def run_caption(self, path: str) -> dict[str, Any]:
        if not self.caption:
            return unavailable("captioning")
        try:
            return self.caption(path)
        except Exception as e:  # noqa: BLE001
            return {"available": True, "error": str(e), "caption": ""}

    def run_audio_tags(self, path: str) -> dict[str, Any]:
        if not self.audio_tags:
            return unavailable("audio tagging")
        try:
            return self.audio_tags(path)
        except Exception as e:  # noqa: BLE001
            return {"available": True, "error": str(e), "events": []}

    def run_document(self, path: str, mime: str = "") -> dict[str, Any]:
        try:
            return self.document(path, mime)
        except Exception as e:  # noqa: BLE001
            return {"available": True, "format": mime, "error": str(e), "text": "", "pages": 0}

    def status(self) -> dict[str, bool]:
        return {
            "ocr": shutil.which("tesseract") is not None or self.ocr is not tesseract_ocr,
            "stt": self.stt is not None,
            "caption": self.caption is not None,
            "embed": self.embed is not None,
            "audio_tags": self.audio_tags is not None,
            "pdf": shutil.which("pdftotext") is not None,
            "office_zip": True,
            "ffmpeg": shutil.which("ffmpeg") is not None,
            "ffprobe": shutil.which("ffprobe") is not None,
        }

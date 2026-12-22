"""Offline tests for host-access controls, search providers, PDF/Office/STT sidecars,
built-in media tools (ingest_source, tts_synthesize, generate_image, video_assemble),
packaged pedagogy/Reels skills, domain subagents, MCP presets, doctor, and CLI flags.
"""
from __future__ import annotations

import argparse
import base64
import io
import json
import os
import sys
import tempfile
import unittest
import wave
import zipfile
from unittest import mock

from harness.__main__ import _config, main as cli_main
from harness.core.client import MockModelClient, ModelResponse
from harness.core.config import HarnessConfig, SandboxConfig
from harness.core.types import ToolCall
from harness.modality.artifacts import ArtifactStore
from harness.modality.ingest import Ingestor
from harness.modality.sidecars import Sidecars, default_document_extract
from harness.sandbox.runner import _macos_sandbox_profile, _scrubbed_env, run_subprocess
from harness.sandbox.workspace import Workspace, WorkspaceEscape
from harness.session import AgentLoop, PermissionMode, PermissionPolicy, SubagentRegistry, run_doctor
from harness.tools import (
    IdempotencyStore,
    ToolContext,
    build_default_registry,
    list_mcp_presets,
    register_general_tools,
    register_media_tools,
    resolve_mcp_preset,
)
from tests.helpers import have_ffmpeg, png_bytes, write_png, write_wav

_TINY_PNG = png_bytes(4, 4)


class _FakeHTTPResponse:
    def __init__(self, payload: dict | bytes | str, headers: dict[str, str] | None = None, status: int = 200) -> None:
        if isinstance(payload, dict):
            self._body = json.dumps(payload).encode("utf-8")
        elif isinstance(payload, str):
            self._body = payload.encode("utf-8")
        else:
            self._body = payload
        self.headers = headers or {"Content-Type": "application/json"}
        self.status = status

    def read(self, n: int = -1) -> bytes:
        return self._body if n < 0 else self._body[:n]

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def _make_docx(path: str, paragraphs: list[str]) -> str:
    xml_paras = "".join(
        f'<w:p><w:r><w:t>{p}</w:t></w:r></w:p>' for p in paragraphs
    )
    doc_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        f'<w:body>{xml_paras}</w:body></w:document>'
    )
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("word/document.xml", doc_xml)
    return path


def _make_pptx(path: str, slides: list[list[str]]) -> str:
    with zipfile.ZipFile(path, "w") as zf:
        for i, texts in enumerate(slides, 1):
            runs = "".join(f"<a:t>{t}</a:t>" for t in texts)
            slide_xml = (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
                'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
                f"<p:cSld>{runs}</p:cSld></p:sld>"
            )
            zf.writestr(f"ppt/slides/slide{i}.xml", slide_xml)
    return path


def _make_epub(path: str, chapters: list[tuple[str, str]]) -> str:
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("META-INF/container.xml", "<container/>")
        for fn, body in chapters:
            zf.writestr(f"OEBPS/{fn}", f"<html><body><h1>{fn}</h1><p>{body}</p></body></html>")
    return path


class HostAccessAndSandboxTests(unittest.TestCase):
    def test_workspace_allowed_paths_and_unrestricted_host(self):
        ws_dir = tempfile.mkdtemp()
        ext_dir = tempfile.mkdtemp()
        other_dir = tempfile.mkdtemp()

        # Default workspace still blocks external paths
        ws_strict = Workspace.open(ws_dir, create_subdirs=False)
        with self.assertRaises(WorkspaceEscape):
            ws_strict.resolve(os.path.join(ext_dir, "note.txt"))

        # Allowlisted external directory works; non-allowlisted directory remains blocked
        ws_allow = Workspace.open(ws_dir, create_subdirs=False, allowed_paths=[ext_dir])
        ext_file = os.path.join(ext_dir, "note.txt")
        ws_allow.write_text(ext_file, "hello external")
        self.assertEqual(ws_allow.read_text(ext_file), "hello external")
        with self.assertRaises(WorkspaceEscape):
            ws_allow.resolve(os.path.join(other_dir, "secret.txt"))

        # Unrestricted host mode allows arbitrary paths, but never allows deleting protected root
        ws_free = Workspace.open(ws_dir, create_subdirs=False, allow_outside_workspace=True)
        other_file = os.path.join(other_dir, "ok.txt")
        ws_free.write_text(other_file, "free access")
        self.assertEqual(ws_free.read_text(other_file), "free access")
        with self.assertRaises(WorkspaceEscape):
            ws_free.delete("/")

    def test_sandbox_config_serialization_env_passthrough_and_macos_profile(self):
        cfg = HarnessConfig(
            sandbox=SandboxConfig(
                allow_network=True,
                allowed_paths=("/tmp/ext_a",),
                pass_env=("CUSTOM_TOKEN",),
                unrestricted_host=True,
            )
        )
        roundtrip = HarnessConfig.from_dict(cfg.to_dict())
        self.assertEqual(roundtrip.sandbox.allowed_paths, ("/tmp/ext_a",))
        self.assertEqual(roundtrip.sandbox.pass_env, ("CUSTOM_TOKEN",))
        self.assertTrue(roundtrip.sandbox.unrestricted_host)

        with mock.patch.dict(os.environ, {"EDGENT_PASS_OK": "visible", "EDGENT_SECRET_NO": "hidden"}):
            env_default = _scrubbed_env("/tmp")
            self.assertNotIn("EDGENT_PASS_OK", env_default)
            self.assertNotIn("EDGENT_SECRET_NO", env_default)

            env_pass = _scrubbed_env("/tmp", pass_env=("EDGENT_PASS_OK",))
            self.assertEqual(env_pass.get("EDGENT_PASS_OK"), "visible")
            self.assertNotIn("EDGENT_SECRET_NO", env_pass)

            env_full = _scrubbed_env("/tmp", inherit_host_env=True)
            self.assertEqual(env_full.get("EDGENT_SECRET_NO"), "hidden")

            ws_dir = tempfile.mkdtemp()
            r = run_subprocess(
                [sys.executable, "-c", "import os; print(os.environ.get('EDGENT_PASS_OK',''), os.environ.get('EDGENT_SECRET_NO',''))"],
                ws_dir,
                pass_env=("EDGENT_PASS_OK",),
            )
            self.assertTrue(r.ok, r.stderr)
            self.assertEqual(r.stdout.strip(), "visible")

        profile = _macos_sandbox_profile("/tmp/ws", extra_write_paths=("/tmp/extra_dir",))
        self.assertIn(f'(subpath "{os.path.realpath("/tmp/extra_dir")}")', profile)


class SearchAndDocumentSidecarTests(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.ws = Workspace.open(self.d, create_subdirs=False)
        self.cfg = HarnessConfig(state_dir=os.path.join(self.d, ".edgent"))
        os.makedirs(self.cfg.state_dir, exist_ok=True)
        self.store = ArtifactStore(self.cfg.artifacts_dir)
        self.addCleanup(self.store.close)
        self.reg = register_media_tools(register_general_tools(build_default_registry(IdempotencyStore(self.cfg.db_path))))
        self.addCleanup(lambda: self.reg._pool.shutdown(wait=False))

    def _ctx(self, extra=None, sidecars=None):
        return ToolContext(
            "r1",
            "n1",
            self.store,
            self.ws,
            sidecars or Sidecars(),
            self.cfg,
            extra={"policy": PermissionPolicy(mode=PermissionMode.AUTO), **(extra or {})},
        )

    def test_web_search_tavily_and_brave_providers(self):
        seen_urls: list[str] = []

        def fake_opener(req, timeout=None):
            seen_urls.append(req.full_url)
            if "api.tavily.com" in req.full_url:
                return _FakeHTTPResponse({
                    "results": [{"title": "Tavily Hit", "url": "https://tavily.example/1", "content": "Rich API snippet."}]
                })
            if "api.search.brave.com" in req.full_url:
                return _FakeHTTPResponse({
                    "web": {"results": [{"title": "Brave Hit", "url": "https://brave.example/1", "description": "<b>Clean</b> Brave snippet."}]}
                })
            return _FakeHTTPResponse('<a class="result__a" href="https://ddg.example/1">DDG Hit</a><a class="result__snippet">Fallback</a>')

        r_tav = self.reg.call(
            "web_search",
            {"query": "transformers"},
            self._ctx({"web_opener": fake_opener, "tavily_api_key": "tvly-test"}),
        )
        self.assertTrue(r_tav.ok, r_tav.error)
        self.assertEqual(r_tav.output["provider"], "tavily")
        self.assertEqual(r_tav.output["results"][0]["title"], "Tavily Hit")

        r_brv = self.reg.call(
            "web_search",
            {"query": "transformers", "provider": "brave"},
            self._ctx({"web_opener": fake_opener, "brave_api_key": "bsa-test"}),
        )
        self.assertTrue(r_brv.ok, r_brv.error)
        self.assertEqual(r_brv.output["provider"], "brave")
        self.assertEqual(r_brv.output["results"][0]["snippet"], "Clean Brave snippet.")

        with mock.patch.dict(os.environ, {"TAVILY_API_KEY": "", "BRAVE_API_KEY": ""}):
            r_ddg = self.reg.call("web_search", {"query": "transformers"}, self._ctx({"web_opener": fake_opener}))
            self.assertTrue(r_ddg.ok, r_ddg.error)
            self.assertEqual(r_ddg.output["provider"], "duckduckgo")
            self.assertEqual(r_ddg.output["results"][0]["title"], "DDG Hit")

    def test_stdlib_docx_pptx_epub_extraction_and_ingest_source_tool(self):
        docx_p = _make_docx(self.ws.resolve("lecture.docx"), ["Gradient Descent", "Step size eta controls convergence."])
        pptx_p = _make_pptx(self.ws.resolve("deck.pptx"), [["Slide One Title", "Key equation y = mx + b"], ["Slide Two", "Summary points"]])
        epub_p = _make_epub(self.ws.resolve("book.epub"), [("ch1.xhtml", "Bayesian inference updates beliefs.")])

        self.assertIn("Gradient Descent", default_document_extract(docx_p)["text"])
        self.assertIn("[Slide 2]", default_document_extract(pptx_p)["text"])
        self.assertIn("Bayesian inference", default_document_extract(epub_p)["text"])

        # End-to-end via ingest_source tool
        res_docx = self.reg.call("ingest_source", {"path": "lecture.docx"}, self._ctx())
        self.assertTrue(res_docx.ok, res_docx.error)
        self.assertEqual(res_docx.output["modality"], "document")
        self.assertIn("Gradient Descent", res_docx.output["text_preview"])
        self.assertIn("chunks", res_docx.output["views"])

        res_pptx = self.reg.call("ingest_source", {"path": "deck.pptx"}, self._ctx())
        self.assertTrue(res_pptx.ok, res_pptx.error)
        self.assertEqual(res_pptx.output["summary"]["format"], "pptx")
        self.assertEqual(res_pptx.output["summary"]["pages"], 2)

        ing = Ingestor(self.store, sidecars=Sidecars(), work_dir=os.path.join(self.d, "w"))
        art_epub = ing.ingest_path(epub_p)
        self.assertIn("Bayesian inference", self.store.get_view(art_epub.id, "text").text)

    def test_sidecars_auto_wires_env_stt(self):
        with mock.patch.dict(os.environ, {"HARNESS_STT_URL": "http://127.0.0.1:8001/v1", "OPENAI_API_KEY": ""}):
            sc = Sidecars.auto()
            self.assertIsNotNone(sc.stt)
            st = sc.status()
            self.assertTrue(st["stt"])
            self.assertTrue(st["office_zip"])


class MediaCreationToolsTests(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.ws = Workspace.open(self.d, create_subdirs=False)
        self.cfg = HarnessConfig(state_dir=os.path.join(self.d, ".edgent"))
        os.makedirs(self.cfg.state_dir, exist_ok=True)
        self.store = ArtifactStore(self.cfg.artifacts_dir)
        self.addCleanup(self.store.close)
        self.reg = register_media_tools(register_general_tools(build_default_registry(IdempotencyStore(self.cfg.db_path))))
        self.addCleanup(lambda: self.reg._pool.shutdown(wait=False))

    def _ctx(self, extra=None):
        return ToolContext(
            "r1",
            "n1",
            self.store,
            self.ws,
            Sidecars(),
            self.cfg,
            extra={"policy": PermissionPolicy(mode=PermissionMode.AUTO), **(extra or {})},
        )

    def test_tts_synthesize_gemini_pcm_and_openai_mocked(self):
        # 0.25s of 24kHz 16-bit mono silence (12,000 bytes PCM)
        pcm = b"\x00\x00" * 6000
        gemini_resp = {
            "candidates": [{
                "content": {
                    "parts": [{
                        "inlineData": {
                            "mimeType": "audio/L16;codec=pcm;rate=24000",
                            "data": base64.b64encode(pcm).decode("ascii"),
                        }
                    }]
                }
            }]
        }

        def fake_opener(req, timeout=None):
            if "generativelanguage.googleapis.com" in req.full_url:
                return _FakeHTTPResponse(gemini_resp)
            return _FakeHTTPResponse(b"ID3FAKE_MP3_PAYLOAD", headers={"Content-Type": "audio/mpeg"})

        r_gem = self.reg.call(
            "tts_synthesize",
            {"text": "Welcome to our lesson.", "output_path": "outputs/vo.wav", "provider": "gemini", "voice": "Kore", "style": "Warm narrator"},
            self._ctx({"media_opener": fake_opener, "gemini_api_key": "gem-test"}),
        )
        self.assertTrue(r_gem.ok, r_gem.error)
        self.assertEqual(r_gem.output["provider"], "gemini")
        self.assertAlmostEqual(r_gem.output["duration_s"], 0.25, places=2)
        with wave.open(self.ws.resolve("outputs/vo.wav"), "rb") as wf:
            self.assertEqual(wf.getframerate(), 24000)
            self.assertEqual(wf.getnchannels(), 1)

        r_oai = self.reg.call(
            "tts_synthesize",
            {"text": "Hello OpenAI.", "output_path": "outputs/vo.mp3", "provider": "openai"},
            self._ctx({"media_opener": fake_opener, "openai_api_key": "sk-test"}),
        )
        self.assertTrue(r_oai.ok, r_oai.error)
        self.assertEqual(r_oai.output["provider"], "openai")
        self.assertTrue(os.path.isfile(self.ws.resolve("outputs/vo.mp3")))

        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "", "GOOGLE_API_KEY": "", "OPENAI_API_KEY": ""}):
            with mock.patch("shutil.which", return_value=None):
                r_none = self.reg.call("tts_synthesize", {"text": "Hi"}, self._ctx())
                self.assertFalse(r_none.ok)
                self.assertEqual(r_none.error.code, "unavailable")

    def test_generate_image_gemini_and_openai_mocked(self):
        b64_png = base64.b64encode(_TINY_PNG).decode("ascii")

        def fake_opener(req, timeout=None):
            if "generativelanguage.googleapis.com" in req.full_url:
                return _FakeHTTPResponse({
                    "candidates": [{"content": {"parts": [{"inlineData": {"mimeType": "image/png", "data": b64_png}}]}}]
                })
            return _FakeHTTPResponse({"data": [{"b64_json": b64_png}]})

        r_gem = self.reg.call(
            "generate_image",
            {"prompt": "Minimalist neural network diagram", "output_path": "outputs/slide1.png", "aspect_ratio": "9:16", "provider": "gemini"},
            self._ctx({"media_opener": fake_opener, "gemini_api_key": "gem-test"}),
        )
        self.assertTrue(r_gem.ok, r_gem.error)
        self.assertEqual(r_gem.output["attach_image_path"], "outputs/slide1.png")
        self.assertEqual((r_gem.output["width"], r_gem.output["height"]), (4, 4))

        r_oai = self.reg.call(
            "generate_image",
            {"prompt": "Dark night sky", "output_path": "outputs/slide2.png", "aspect_ratio": "16:9", "provider": "openai"},
            self._ctx({"media_opener": fake_opener, "openai_api_key": "sk-test"}),
        )
        self.assertTrue(r_oai.ok, r_oai.error)
        self.assertEqual(r_oai.output["attach_image_path"], "outputs/slide2.png")

    def test_video_assemble_validation_and_real_ffmpeg_render(self):
        r_bad = self.reg.call("video_assemble", {"output_path": "outputs/bad.mp4"}, self._ctx())
        self.assertFalse(r_bad.ok)
        self.assertEqual(r_bad.error.code, "invalid_arguments")

        if not have_ffmpeg():
            self.skipTest("ffmpeg not installed on host")

        write_png(self.ws.path, "s1.png", w=64, h=64)
        write_png(self.ws.path, "s2.png", w=64, h=64)
        write_wav(self.ws.path, "narration.wav", seconds=1.5)

        r_ok = self.reg.call(
            "video_assemble",
            {
                "output_path": "outputs/reel.mp4",
                "image_paths": ["s1.png", "s2.png"],
                "audio_path": "narration.wav",
                "aspect": "9:16",
                "fps": 15,
            },
            self._ctx(),
        )
        self.assertTrue(r_ok.ok, r_ok.error)
        self.assertEqual(r_ok.output["width"], 1080)
        self.assertEqual(r_ok.output["height"], 1920)
        self.assertTrue(r_ok.output["has_audio"])
        self.assertGreater(r_ok.output["duration_s"], 0.5)
        self.assertTrue(r_ok.output.get("attach_image_path"))
        self.assertTrue(os.path.isfile(self.ws.resolve(r_ok.output["attach_image_path"])))


class SkillsSubagentsPresetsAndCLITests(unittest.TestCase):
    def test_builtin_skills_progressive_disclosure_and_workspace_override(self):
        d = tempfile.mkdtemp()
        fake_home = tempfile.mkdtemp()
        ws = Workspace.open(d, create_subdirs=False)
        # Workspace override for `explaining`
        ws.write_text(
            ".edgent/skills/explaining/SKILL.md",
            "---\nname: explaining\ndescription: Custom workspace explainer\n---\nCUSTOM_OVERRIDE_BODY\n",
        )
        client = MockModelClient()
        client.push(
            ModelResponse(text="", tool_calls=[ToolCall("s1", "load_skill", {"name": "instagram-reels"})]),
            ModelResponse(text="Loaded reels skill."),
        )
        loop = AgentLoop(workspace=ws, client=client, policy=PermissionPolicy(mode=PermissionMode.AUTO), home_dir=fake_home)
        try:
            for expected in ("explaining", "socratic-tutoring", "study-materials", "instagram-reels", "video-explainers"):
                self.assertIn(expected, loop.skills.names())
            # Workspace skill cleanly overrode packaged skill
            self.assertEqual(loop.skills.get("explaining").body, "CUSTOM_OVERRIDE_BODY")
            # Progressive disclosure: compact index appears in initial system prompt rather than full reels body
            res = loop.send("sk-1", "Help me make an Instagram Reel")
            self.assertEqual(res.status, "completed")
            sys_prompt_t1 = client.calls[0].messages[0].plain_text()
            self.assertIn("instagram-reels", sys_prompt_t1)
            self.assertNotIn("MarginV=420", sys_prompt_t1)
            # After load_skill, tool output returned full body
            tool_out_t2 = [m.plain_text() for m in client.calls[1].messages if m.role == "tool"][0]
            self.assertIn("MarginV=420", tool_out_t2)
        finally:
            loop.close()

    def test_new_builtin_subagents_and_tutor_spawn_preloads_skills(self):
        reg = SubagentRegistry()
        for role in ("tutor", "examiner", "filmmaker"):
            self.assertIn(role, reg.names())
        self.assertIn("explaining", reg.get("tutor").skills)
        self.assertIn("study-materials", reg.get("examiner").skills)
        self.assertIn("instagram-reels", reg.get("filmmaker").skills)

        d = tempfile.mkdtemp()
        ws = Workspace.open(d, create_subdirs=False)
        client = MockModelClient()
        client.push(
            ModelResponse(text="", tool_calls=[ToolCall("t1", "spawn_subagent", {"role": "tutor", "task": "Explain Bayes theorem"})]),
            # Child tutor subagent reply:
            ModelResponse(text="Intuition first: Bayes updates prior odds with new evidence."),
            # Parent final reply:
            ModelResponse(text="Tutor explained Bayes theorem."),
        )
        loop = AgentLoop(workspace=ws, client=client, policy=PermissionPolicy(mode=PermissionMode.AUTO), home_dir=tempfile.mkdtemp())
        try:
            res = loop.send("sub-tutor", "Teach me Bayes theorem")
            self.assertEqual(res.status, "completed")
            # Child call (index 1) received preloaded explaining + socratic-tutoring skills in system prompt!
            child_sys = client.calls[1].messages[0].plain_text()
            self.assertIn("Skill: explaining", child_sys)
            self.assertIn("Skill: socratic-tutoring", child_sys)
        finally:
            loop.close()

    def test_mcp_presets_doctor_and_cli_config_flags(self):
        pw = resolve_mcp_preset("playwright", "/tmp/myws")
        self.assertEqual(pw["command"], ["npx", "-y", "@playwright/mcp@latest"])
        fs = resolve_mcp_preset("filesystem", "/tmp/myws")
        self.assertEqual(fs["command"][-1], os.path.abspath("/tmp/myws"))
        self.assertGreaterEqual(len(list_mcp_presets("/tmp/myws")), 5)
        with self.assertRaises(ValueError):
            resolve_mcp_preset("nonexistent-preset")

        doc = run_doctor()
        self.assertTrue(doc["ok"])
        self.assertIn("pdftotext", doc["binaries"])
        self.assertIn("api_keys_configured", doc)
        self.assertIn("playwright", doc["mcp_presets"])

        ns = argparse.Namespace(
            config=None,
            state_dir=None,
            base_url=None,
            model=None,
            api_key=None,
            allow_network=False,
            python_bin=None,
            allow_path=["/tmp/shared_assets"],
            pass_env=["GEMINI_API_KEY"],
            unrestricted_host=True,
        )
        cfg = _config(ns)
        self.assertEqual(cfg.sandbox.allowed_paths, (os.path.abspath("/tmp/shared_assets"),))
        self.assertEqual(cfg.sandbox.pass_env, ("GEMINI_API_KEY",))
        self.assertTrue(cfg.sandbox.unrestricted_host)
        self.assertTrue(cfg.sandbox.allow_network)

        # CLI doctor smoke check
        buf = io.StringIO()
        with mock.patch("sys.stdout", buf):
            rc = cli_main(["doctor"])
        self.assertEqual(rc, 0)
        parsed = json.loads(buf.getvalue())
        self.assertIn("mcp_presets", parsed)


if __name__ == "__main__":
    unittest.main()

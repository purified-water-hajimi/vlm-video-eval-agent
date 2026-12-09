"""Check discovery and CLI handoff without a real model invocation."""

import base64
import os
import subprocess
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from vlm_eval.codex_runtime import codex_exec_environment, image_models, run_codex
from vlm_eval.connections import Connections
from vlm_eval.machine_models import downloaded_models, scan_machine


class MachineModelTests(unittest.TestCase):
    def test_dsh_installation_does_not_imply_a_ready_model(self):
        with patch("vlm_eval.machine_models.shutil.which", side_effect=lambda name: name if name == "dsh.cmd" else None), \
                patch("vlm_eval.machine_models.discover_models", return_value=[]), \
                patch("vlm_eval.machine_models.downloaded_models", return_value=[]), \
                patch("vlm_eval.machine_models.codex_catalog", return_value={"status": "missing", "models": []}):
            result = scan_machine()
        self.assertTrue(result["dsh_installed"])
        self.assertEqual(result["services"], [])

    def test_catalog_filters_text_only_and_hidden_models(self):
        result = image_models({"data": [
            {"model": "gpt-image-ready", "inputModalities": ["text", "image"], "isDefault": True},
            {"id": "a-text-model", "inputModalities": ["text"]},
            {"id": "hidden", "inputModalities": ["image"], "hidden": True},
        ]})
        self.assertEqual(result, [{"id": "gpt-image-ready", "name": "gpt-image-ready", "default": True}])

    def test_downloaded_ollama_and_lm_studio_files_are_visible_without_servers(self):
        with TemporaryDirectory() as folder, patch.dict(os.environ, {"OLLAMA_MODELS": ""}):
            home = Path(folder)
            files = [home / ".ollama/models/manifests/registry.ollama.ai/library/qwen/latest",
                     home / ".lmstudio/models/publisher/vision/model.gguf",
                     home / ".lmstudio/models/publisher/vision/mmproj-model.gguf"]
            for file in files:
                file.parent.mkdir(parents=True, exist_ok=True)
                file.touch()
            self.assertEqual(downloaded_models(home), [
                {"runtime": "LM Studio", "name": "publisher/vision/model.gguf"},
                {"runtime": "Ollama", "name": "qwen:latest"},
            ])

    def test_saved_cli_connection_needs_no_url_or_key(self):
        with TemporaryDirectory() as folder:
            store = Connections(Path(folder))
            saved = store.save({"provider": "codex-cli", "model": "gpt-image-ready"})
            profile = saved["profiles"][0]
            self.assertFalse(profile["key_required"])
            self.assertEqual(profile["base_url"], "")

    def test_cli_receives_image_and_prompt_with_restricted_flags(self):
        raw = b"synthetic fixture"

        def run(args, **kwargs):
            self.assertIn("--ephemeral", args)
            self.assertIn("read-only", args)
            self.assertIn("shell_tool", args)
            self.assertEqual(args[-2:], ["--", "-"])
            self.assertEqual(Path(args[args.index("--image") + 1]).read_bytes(), raw)
            self.assertIn("question".encode(), kwargs["input"])
            self.assertEqual(kwargs["env"]["HTTPS_PROXY"], "http://127.0.0.1:7897")
            self.assertEqual(kwargs["env"]["NO_PROXY"], "localhost")
            Path(args[args.index("--output-last-message") + 1]).write_text("answer", encoding="utf-8")
            return subprocess.CompletedProcess(args, 0)

        parts = [{"type": "text", "text": "question"}, {"type": "image_url", "image_url": {
            "url": "data:image/png;base64," + base64.b64encode(raw).decode("ascii")}}]
        with patch("vlm_eval.codex_runtime.subprocess.run", side_effect=run), \
                patch("urllib.request.getproxies_registry", create=True,
                      return_value={"https": "http://127.0.0.1:7897"}), \
                patch.dict(os.environ, {"NO_PROXY": "localhost"}, clear=True):
            self.assertEqual(run_codex("codex.exe", "gpt-image-ready", parts), "answer")

    def test_cli_respects_explicit_proxy_over_windows_settings(self):
        with patch("urllib.request.getproxies_registry", create=True) as registry, \
                patch.dict(os.environ, {"https_proxy": "http://proxy.example.test:8080"}, clear=True):
            self.assertIsNone(codex_exec_environment())
            registry.assert_not_called()

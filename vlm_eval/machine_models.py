"""Inventory of installed models, serving endpoints, and authenticated CLI models."""

import os
import shutil
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .codex_runtime import codex_catalog
from .providers import discover_models


def downloaded_models(home=None):
    home = home if home is not None else Path.home()
    ollama_home = os.environ.get("OLLAMA_MODELS")
    manifest_root = Path(ollama_home).expanduser() if ollama_home else home / ".ollama" / "models"
    found = []
    if manifest_root.is_absolute():
        manifests = manifest_root / "manifests"
        for path in manifests.glob("*/*/*/*"):
            if path.is_file():
                registry, namespace, name, version = path.relative_to(manifests).parts
                prefix = "" if (registry, namespace) == ("registry.ollama.ai", "library") \
                    else f"{namespace}/" if registry == "registry.ollama.ai" else f"{registry}/{namespace}/"
                found.append({"runtime": "Ollama", "name": f"{prefix}{name}:{version}"})
    for root in (home / ".lmstudio" / "models", home / ".cache" / "lm-studio" / "models"):
        for pattern in ("*.gguf", "*/*.gguf", "*/*/*.gguf"):
            for path in root.glob(pattern):
                if path.is_file() and not path.name.lower().startswith("mmproj"):
                    found.append({"runtime": "LM Studio", "name": path.relative_to(root).as_posix()})
    unique = sorted({(item["runtime"], item["name"]) for item in found})
    return [{"runtime": runtime, "name": name} for runtime, name in unique[:100]]


def scan_machine():
    dsh_installed = any(shutil.which(command) for command in ("dsh", "dsh.cmd", "dsh.ps1"))
    with ThreadPoolExecutor(max_workers=3) as pool:
        services = pool.submit(discover_models)
        downloaded = pool.submit(downloaded_models)
        codex = pool.submit(codex_catalog)
        return {"services": services.result(), "downloaded": downloaded.result(),
                "codex": codex.result(), "dsh_installed": dsh_installed}

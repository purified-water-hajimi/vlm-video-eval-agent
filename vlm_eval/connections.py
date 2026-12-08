"""Saved provider profiles with optional Windows user-bound credential storage."""

import base64
import ctypes
import hashlib
import json
import os
import re
import sys
import tempfile
from pathlib import Path
from threading import RLock
from urllib.parse import urlsplit

from .codex_runtime import MODEL_ID
from .providers import CODEX_PROVIDER, normalize_url, validate_key

IS_WINDOWS = sys.platform == "win32"


def protect(data, *, decrypt=False):
    if not IS_WINDOWS:
        raise ValueError("此系统只支持会话内保留 API Key")
    from ctypes import wintypes

    class Blob(ctypes.Structure):
        _fields_ = [("size", wintypes.DWORD), ("data", ctypes.c_void_p)]

    library = ctypes.WinDLL("crypt32", use_last_error=True)
    function = library.CryptUnprotectData if decrypt else library.CryptProtectData
    function.restype = wintypes.BOOL
    function.argtypes = [ctypes.POINTER(Blob), ctypes.c_void_p, ctypes.c_void_p,
                         ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD,
                         ctypes.POINTER(Blob)]
    buffer = ctypes.create_string_buffer(data)
    source = Blob(len(data), ctypes.cast(buffer, ctypes.c_void_p))
    result = Blob()
    if not function(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(result)):
        raise ValueError("Windows 无法读取或保存此 API Key，请重新填写")
    free = ctypes.WinDLL("kernel32").LocalFree
    free.restype = ctypes.c_void_p
    free.argtypes = [ctypes.c_void_p]
    try:
        return ctypes.string_at(result.data, result.size)
    finally:
        free(result.data)


def connection_fields(data):
    provider = data.get("provider", "")
    url = normalize_url(data.get("base_url", ""), provider)
    model = data.get("model", "").strip()
    if not model or len(model) > 200 or any(not char.isprintable() for char in model):
        raise ValueError("请输入有效的模型 ID")
    if provider == "gemini" and not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,127}", model):
        raise ValueError("Gemini 模型 ID 格式无效")
    if provider == CODEX_PROVIDER and not MODEL_ID.fullmatch(model):
        raise ValueError("Codex CLI 模型 ID 无效")
    return {"provider": provider, "base_url": url, "model": model,
            "recheck": data.get("recheck", True) is True,
            "audio": provider == "chat-video" and data.get("audio") is True}


class Connections:
    def __init__(self, root):
        self.file = root / "connections.json"
        self.lock = RLock()
        self.session = {}
        self.verified = {}
        initial = json.loads(self.file.read_text(encoding="utf-8")) if self.file.exists() else {}
        self.records = initial.get("profiles", {})
        self.active = initial.get("active", "")

    def key_for(self, data):
        if data.get("provider") == CODEX_PROVIDER:
            return ""
        entered = validate_key(data.get("api_key", ""))
        if entered:
            return entered
        with self.lock:
            ident = data.get("profile_id", "")
            record = self.records.get(ident)
            if not record or data.get("provider") != record["provider"]:
                return ""
            if normalize_url(data.get("base_url", ""), record["provider"]) != record["base_url"]:
                return ""
            if ident in self.session:
                return self.session[ident]
            encrypted = record.get("encrypted_key")
            if encrypted:
                return protect(base64.b64decode(encrypted), decrypt=True).decode("utf-8")
            return ""

    def status(self):
        with self.lock:
            profiles = []
            for ident, record in self.records.items():
                public = {key: value for key, value in record.items() if key != "encrypted_key"}
                has_key = bool(self.session.get(ident) or record.get("encrypted_key"))
                local = record["provider"] == CODEX_PROVIDER or urlsplit(record["base_url"]).hostname in (
                    "127.0.0.1", "::1", "localhost",
                )
                profiles.append({
                    **public, "id": ident, "remember": bool(record.get("encrypted_key")),
                    "has_key": has_key, "key_required": not local and not has_key,
                    "verified": self.verified.get(ident),
                })
            return {"active": self.active, "profiles": profiles, "can_remember": IS_WINDOWS}

    def save(self, data):
        fields = connection_fields(data)
        identity = [fields[key] for key in ("provider", "base_url", "model")]
        ident = hashlib.sha256(json.dumps(identity).encode()).hexdigest()[:24]
        with self.lock:
            source = data if data.get("profile_id") else {**data, "profile_id": ident}
            key = self.key_for(source)
            record = dict(fields)
            if data.get("remember") is True and key:
                record["encrypted_key"] = base64.b64encode(protect(key.encode())).decode("ascii")
            records = {**self.records, ident: record}
            self.write(records, ident)
            self.records = records
            self.active = ident
            if key:
                self.session[ident] = key
            if data.get("api_key"):
                self.verified.pop(ident, None)
            return self.status()

    def note_verification(self, data, actual_model):
        fields = connection_fields(data)
        with self.lock:
            ident = data.get("profile_id")
            saved = self.records.get(ident)
            if saved and not data.get("api_key") and all(saved[k] == v for k, v in fields.items()):
                self.verified[ident] = actual_model

    def write(self, records, active):
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", delete=False,
                                         dir=self.file.parent, suffix=".tmp") as handle:
            temp_file = Path(handle.name)
            json.dump({"active": active, "profiles": records}, handle, ensure_ascii=False, indent=2)
        try:
            os.replace(temp_file, self.file)
        finally:
            temp_file.unlink(missing_ok=True)

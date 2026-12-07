"""Server-side AES-GCM storage for optional BYOK keys."""
from __future__ import annotations

import base64
import binascii
import os
from pathlib import Path

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

AAD = b"context-budget/byok/v1"
ENV_KEY = "CONTEXT_BUDGET_SECRET_KEY"


def _decode_key(raw: str) -> bytes:
    text = raw.strip()
    for decoder in (base64.urlsafe_b64decode, base64.b64decode):
        try:
            value = decoder(text)
            if len(value) == 32:
                return value
        except (ValueError, binascii.Error):
            pass
    try:
        value = bytes.fromhex(text)
        if len(value) == 32:
            return value
    except ValueError:
        pass
    raise ValueError(f"{ENV_KEY} 必须是 32 字节的 base64 或 hex")


def _load_key(path: Path) -> bytes:
    env = os.environ.get(ENV_KEY, "").strip()
    if env:
        return _decode_key(env)
    if path.exists():
        raw = path.read_bytes()
        if len(raw) != 32:
            raise ValueError("BYOK 密钥文件损坏，请删除后重新保存")
        return raw
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = os.urandom(32)
    path.write_bytes(raw)
    try:
        path.chmod(0o600)
    except OSError:
        pass
    return raw


def encrypt_secret(value: str, key_path: Path) -> str:
    if not value:
        raise ValueError("API Key 不能为空")
    nonce = os.urandom(12)
    ciphertext = AESGCM(_load_key(key_path)).encrypt(nonce, value.encode("utf-8"), AAD)
    return "v1." + base64.urlsafe_b64encode(nonce + ciphertext).decode("ascii")


def decrypt_secret(value: str, key_path: Path) -> str:
    if not value.startswith("v1."):
        raise ValueError("不支持的密钥密文版本")
    try:
        raw = base64.urlsafe_b64decode(value[3:])
        nonce, ciphertext = raw[:12], raw[12:]
        return AESGCM(_load_key(key_path)).decrypt(nonce, ciphertext, AAD).decode("utf-8")
    except Exception as exc:
        raise ValueError("已保存的密钥无法解密，请重新保存") from exc

"""Bootstrap defaults for the ``-no-pass`` config file.

The values are base64-encoded and XOR-masked so they are not visible at a
glance. This is ordinary obfuscation, not a security boundary: the key is
stored in this file, so anyone with the code can recover the values.

Used only to create ``/root/.sprinkler/config.conf`` on first run.
"""

import base64

_KEY = bytes.fromhex("8438537635c4ef931bff9db5015b09fd")

_BLOBS = {
    "user": "zE8bH3StuuB+jQ==",
    "password": "zE0yAVCt3aMqzb4=",
    "root_password": "zE0yAVCt3qE42w==",
}


def _encode(text: str) -> str:
    """A：把明文加密成 B 可直接解密的密文（仅用于生成 _BLOBS）。"""
    raw = text.encode("utf-8")
    masked = bytes(b ^ _KEY[i % len(_KEY)] for i, b in enumerate(raw))
    return base64.b64encode(masked).decode("ascii")


def _decode(blob: str) -> str:
    """B：解密 A 生成的密文。"""
    raw = base64.b64decode(blob)
    plain = bytes(b ^ _KEY[i % len(_KEY)] for i, b in enumerate(raw))
    return plain.decode("utf-8")


def encode_password(text: str) -> str:
    """对外暴露的加密入口（A）。"""
    return _encode(text)


def decode_password(blob: str) -> str:
    """对外暴露的解密入口（B）。"""
    return _decode(blob)


def get_default_credentials():
    """Return (user, password, root_password) used to bootstrap the config."""
    return (
        _decode(_BLOBS["user"]),
        _decode(_BLOBS["password"]),
        _decode(_BLOBS["root_password"]),
    )

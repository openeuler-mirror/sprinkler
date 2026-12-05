"""Bootstrap defaults for the ``-no-pass`` config file.

The values are base64-encoded and XOR-masked so they are not visible at a
glance. This is ordinary obfuscation, not a security boundary: the key is
stored in this file, so anyone with the code can recover the values.

Used only to create ``/root/.sprinkler/config.conf`` on first run.
"""

import base64

_KEY = bytes.fromhex("8438537635c4ef931bff9db5015b09fd")

_BLOBS = {
    "hw_password": "zE0yAVCt3aMqzb4=",
    "root_password": "zE0yAVCt3qE42w==",
}


def encode_password(text: str) -> str:
    raw = text.encode("utf-8")
    masked = bytes(b ^ _KEY[i % len(_KEY)] for i, b in enumerate(raw))
    return base64.b64encode(masked).decode("ascii")


def decode_password(blob: str) -> str:
    raw = base64.b64decode(blob)
    plain = bytes(b ^ _KEY[i % len(_KEY)] for i, b in enumerate(raw))
    return plain.decode("utf-8")


def get_default_passwords():
    """Return (password, root_password) used to bootstrap the config."""
    return (
        decode_password(_BLOBS["hw_password"]),
        decode_password(_BLOBS["root_password"]),
    )

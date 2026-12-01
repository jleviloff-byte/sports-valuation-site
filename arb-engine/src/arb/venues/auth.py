"""Request signing for Kalshi and Polymarket US. Keys stay in memory; nothing is logged.

Kalshi (https://docs.kalshi.com/getting_started/api_keys, checked 2026-12-01):
  msg = ts_ms + METHOD + "/trade-api/v2" + path   (no query string)
  RSA-PSS SHA-256, MGF1(SHA-256), salt = digest length; or Ed25519. Base64 signature.
  Headers KALSHI-ACCESS-KEY, KALSHI-ACCESS-TIMESTAMP, KALSHI-ACCESS-SIGNATURE.
Polymarket US (https://docs.polymarket.us/api-reference/authentication, checked 2026-12-01):
  msg = ts_ms + METHOD + path (no query string), Ed25519 with seed = b64decode(secret)[:32].
  Headers X-PM-Access-Key, X-PM-Timestamp, X-PM-Signature.
"""

from __future__ import annotations

import base64
import time
from pathlib import Path

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ed25519, padding, rsa


def now_ms() -> str:
    return str(int(time.time() * 1000))


class KalshiSigner:
    PREFIX = "/trade-api/v2"

    def __init__(self, key_id: str, private_key_pem: bytes):
        self.key_id = key_id
        self._key = serialization.load_pem_private_key(private_key_pem, password=None)

    @classmethod
    def from_path(cls, key_id: str, path: str) -> KalshiSigner:
        return cls(key_id, Path(path).expanduser().read_bytes())

    def message(self, ts: str, method: str, path: str) -> bytes:
        p = path.split("?")[0]
        if not p.startswith(self.PREFIX):
            p = self.PREFIX + p
        return (ts + method.upper() + p).encode()

    def sign(self, msg: bytes) -> str:
        if isinstance(self._key, rsa.RSAPrivateKey):
            sig = self._key.sign(
                msg,
                padding.PSS(
                    mgf=padding.MGF1(hashes.SHA256()), salt_length=padding.PSS.DIGEST_LENGTH
                ),
                hashes.SHA256(),
            )
        elif isinstance(self._key, ed25519.Ed25519PrivateKey):
            sig = self._key.sign(msg)
        else:  # pragma: no cover
            raise TypeError("unsupported Kalshi key type")
        return base64.b64encode(sig).decode()

    def headers(self, method: str, path: str, ts: str | None = None) -> dict[str, str]:
        ts = ts or now_ms()
        return {
            "KALSHI-ACCESS-KEY": self.key_id,
            "KALSHI-ACCESS-TIMESTAMP": ts,
            "KALSHI-ACCESS-SIGNATURE": self.sign(self.message(ts, method, path)),
        }

    def __repr__(self) -> str:  # never expose key material
        return "KalshiSigner(<redacted>)"


class PolymarketSigner:
    def __init__(self, key_id: str, secret_b64: str):
        self.key_id = key_id
        seed = base64.b64decode(secret_b64)[:32]
        self._key = ed25519.Ed25519PrivateKey.from_private_bytes(seed)

    @staticmethod
    def message(ts: str, method: str, path: str) -> bytes:
        return (ts + method.upper() + path.split("?")[0]).encode()

    def headers(self, method: str, path: str, ts: str | None = None) -> dict[str, str]:
        ts = ts or now_ms()
        sig = base64.b64encode(self._key.sign(self.message(ts, method, path))).decode()
        return {"X-PM-Access-Key": self.key_id, "X-PM-Timestamp": ts, "X-PM-Signature": sig}

    def __repr__(self) -> str:
        return "PolymarketSigner(<redacted>)"

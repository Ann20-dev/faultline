"""HMAC signatures for provider callbacks.

Our callback URL is reachable by the provider, so in principle by anyone.
Without a signature, anyone could POST {"status": "SUCCESS"} and get paid.
The provider signs the exact body bytes with a secret only it and we know.
"""

import hashlib
import hmac

HEADER = "X-Provider-Signature"


def sign(secret: str, body: bytes) -> str:
    return hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def verify(secret: str, body: bytes, signature: str | None) -> bool:
    if not signature:
        return False
    # compare_digest takes the same time whether the first or last character
    # differs, so an attacker can't guess the signature byte by byte (timing attack).
    return hmac.compare_digest(sign(secret, body), signature)

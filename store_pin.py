"""Salted hashing for 4-digit store PINs."""
import hashlib
import hmac
import os


def _scrypt(pin: str, salt: bytes) -> bytes:
    return hashlib.scrypt(pin.encode(), salt=salt, n=2**14, r=8, p=1, dklen=32)


def hash_pin(pin: str) -> str:
    salt = os.urandom(16)
    return f"{salt.hex()}${_scrypt(pin, salt).hex()}"


def verify_pin(pin: str, stored: str) -> bool:
    try:
        salt, digest = (bytes.fromhex(part) for part in stored.split("$"))
    except ValueError:
        return False
    return hmac.compare_digest(_scrypt(pin, salt), digest)

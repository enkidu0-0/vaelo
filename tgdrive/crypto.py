"""Encryption: AES-256-GCM in 512 KiB chunks.

Stored chunk = 12-byte nonce + ciphertext + 16-byte tag. Every encrypted chunk is exactly CHUNK_ENC (524288)
bytes except the last. Chunk i of the encrypted file starts at byte i * CHUNK_ENC; plain byte p lives in chunk
p // CHUNK_PLAIN. A chunk is bound (via AAD) to its file, its position and whether it is the last one, so
swapping, reordering or cutting chunks off the end is detected. Any failure raises InvalidTag - never return
unverified bytes.
"""
import base64
import os
import struct

from cryptography.exceptions import InvalidTag  # noqa: F401  (re-exported for callers)
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from .config import CHUNK_ENC, CHUNK_PLAIN, OVERHEAD

NONCE = 12


def new_key() -> bytes:
    return os.urandom(32)


def new_uid() -> bytes:
    return os.urandom(16)


# ---------- recovery key: master key as 13 groups of 4 base32 characters, e.g. "K7QF-2M9X-..." ----------
def to_recovery(master: bytes) -> str:
    if len(master) != 32:
        raise ValueError("master key must be 32 bytes")
    s = base64.b32encode(master).decode().rstrip("=")           # 52 characters
    return "-".join(s[i:i + 4] for i in range(0, len(s), 4))


def from_recovery(text: str) -> bytes:
    s = "".join(text.split()).replace("-", "").upper()
    s += "=" * (-len(s) % 8)
    try:
        key = base64.b32decode(s)
    except ValueError as e:                                      # binascii.Error is a ValueError
        raise ValueError("wrong recovery key") from e
    if len(key) != 32:
        raise ValueError("wrong recovery key")
    return key


# ---------- file keys are stored "wrapped" (encrypted with the master key) ----------
def wrap(master: bytes, file_key: bytes, file_uid: bytes) -> bytes:
    n = os.urandom(NONCE)
    return n + AESGCM(master).encrypt(n, file_key, b"tgdrive-key" + file_uid)


def unwrap(master: bytes, blob: bytes, file_uid: bytes) -> bytes:
    return AESGCM(master).decrypt(blob[:NONCE], blob[NONCE:], b"tgdrive-key" + file_uid)


# ---------- chunks ----------
def _aad(file_uid: bytes, index: int, last: bool) -> bytes:
    return file_uid + struct.pack(">Q", index) + (b"\x01" if last else b"\x00")


def encrypt_chunk(file_key: bytes, file_uid: bytes, index: int, plain: bytes, last: bool) -> bytes:
    n = os.urandom(NONCE)
    return n + AESGCM(file_key).encrypt(n, plain, _aad(file_uid, index, last))


def decrypt_chunk(file_key: bytes, file_uid: bytes, index: int, blob: bytes, last: bool) -> bytes:
    if len(blob) < OVERHEAD:
        raise InvalidTag()
    return AESGCM(file_key).decrypt(blob[:NONCE], blob[NONCE:], _aad(file_uid, index, last))


# ---------- sizes and offsets ----------
def chunk_count(plain_size: int) -> int:
    return max(1, -(-plain_size // CHUNK_PLAIN))


def enc_size(plain_size: int) -> int:
    return plain_size + chunk_count(plain_size) * OVERHEAD


def locate(plain_offset: int) -> tuple[int, int]:
    """(chunk index, offset inside that chunk's plaintext) for a plain byte offset."""
    return divmod(plain_offset, CHUNK_PLAIN)


def enc_range(index: int) -> tuple[int, int]:
    """Byte range [start, start+CHUNK_ENC) of chunk `index` inside the encrypted file (last one is shorter)."""
    return index * CHUNK_ENC, (index + 1) * CHUNK_ENC


# ---------- whole files (streaming, constant memory) ----------
def encrypt_file(src_path, dst_path, file_key: bytes, file_uid: bytes) -> int:
    """Encrypt src -> dst chunk by chunk. Returns the number of plain bytes. Works for size 0 (one empty chunk)."""
    total = 0
    with open(src_path, "rb") as src, open(dst_path, "wb") as dst:
        cur = src.read(CHUNK_PLAIN)
        index = 0
        while True:
            nxt = src.read(CHUNK_PLAIN) if len(cur) == CHUNK_PLAIN else b""
            last = not nxt
            dst.write(encrypt_chunk(file_key, file_uid, index, cur, last))
            total += len(cur)
            if last:
                return total
            cur, index = nxt, index + 1


def decrypt_file(src_path, dst_path, file_key: bytes, file_uid: bytes) -> int:
    """Decrypt an encrypted file fully. Raises InvalidTag on corruption, reordering or truncation."""
    total = 0
    with open(src_path, "rb") as src, open(dst_path, "wb") as dst:
        cur = src.read(CHUNK_ENC)
        index = 0
        while True:
            nxt = src.read(CHUNK_ENC) if len(cur) == CHUNK_ENC else b""
            last = not nxt
            plain = decrypt_chunk(file_key, file_uid, index, cur, last)
            dst.write(plain)
            total += len(plain)
            if last:
                return total
            cur, index = nxt, index + 1

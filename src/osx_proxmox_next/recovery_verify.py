"""Apple CNKL verification adapted from OpenCorePkg 1.0.7 macrecovery.py.

Copyright (c) 2019, vit9696. BSD-3-Clause; see data/licenses/OpenCorePkg.txt.
Trust anchor is Apple EFI ROM public key 1, shipped independently of downloaded
metadata. No key or digest supplied by the download is trusted as a signature.
Unlike the original generator, authenticate metadata before exposing any chunks;
use explicit checks that remain active with python -O and bounded streaming reads.
"""
from __future__ import annotations

import hashlib
import logging
import struct
from pathlib import Path

log = logging.getLogger(__name__)
APPLE_EFI_ROM_KEY_1 = int(
    "C3E748CAD9CD384329E10E25A91E43E1A762FF529ADE578C935BDDF9B13F2179"
    "D4855E6FC89E9E29CA12517D17DFA1EDCE0BEBF0EA7B461FFE61D94E2BDF72C1"
    "96F89ACD3536B644064014DAE25A15DB6BB0852ECBD120916318D1CCDEA3C84C"
    "92ED743FC176D0BACA920D3FCF3158AFF731F88CE0623182A8ED67E650515F75"
    "745909F07D415F55FC15A35654D118C55A462D37A3ACDA08612F3F3F6571761E"
    "FCCBCC299AEE99B3A4FD6212CCFFF5EF37A2C334E871191F7E1C31960E010A54"
    "E86FA3F62E6D6905E1CD57732410A3EB0C6B4DEFDABE9F59BF1618758C751CD5"
    "6CEF851D1C0EAA1C558E37AC108DA9089863D20E2E7E4BF475EC66FE6B3EFDCF",
    16,
)
HEADER = struct.Struct("<4sIBBBxQQQ")
CHUNK = struct.Struct("<I32s")
MAX_CHUNKS = 1000000


class RecoveryVerificationError(ValueError):
    pass


def authenticated_chunks(path: Path) -> list[tuple[int, bytes]]:
    size = path.stat().st_size
    if size < HEADER.size or size > HEADER.size + CHUNK.size * MAX_CHUNKS + 256:
        raise RecoveryVerificationError("Invalid chunklist length")
    data = path.read_bytes()
    magic, hsize, version, method, sigmethod, count, offset, sigoffset = HEADER.unpack_from(data)
    if (magic != b"CNKL" or hsize != HEADER.size or version != 1 or method != 1
            or sigmethod != 1 or not 0 < count <= MAX_CHUNKS or offset != HEADER.size
            or sigoffset != offset + count * CHUNK.size or len(data) != sigoffset + 256):
        raise RecoveryVerificationError("Malformed or unsigned Apple chunklist")
    digest = hashlib.sha256(data[:sigoffset]).digest()
    # RSA-2048 PKCS#1 v1.5 SHA-256 DigestInfo, exactly as macrecovery; signature is little endian.
    expected = b"\x00\x01" + b"\xff" * 202 + bytes.fromhex("003031300d060960864801650304020105000420") + digest
    signature = int.from_bytes(data[sigoffset:], "little")
    if signature >= APPLE_EFI_ROM_KEY_1 or pow(signature, 65537, APPLE_EFI_ROM_KEY_1) != int.from_bytes(expected, "big"):
        raise RecoveryVerificationError("Invalid Apple chunklist signature")
    chunks = [CHUNK.unpack_from(data, offset + i * CHUNK.size) for i in range(count)]
    if any(length == 0 for length, _ in chunks):
        raise RecoveryVerificationError("Empty recovery chunk")
    return chunks


def verify_image(dmg: Path, chunklist: Path) -> dict:
    chunks = authenticated_chunks(chunklist)
    total = 0
    image_hash = hashlib.sha256()
    with dmg.open("rb") as handle:
        for index, (length, expected) in enumerate(chunks):
            digest = hashlib.sha256()
            remaining = length
            while remaining:
                block = handle.read(min(remaining, 1024 * 1024))
                if not block:
                    raise RecoveryVerificationError(f"Truncated recovery chunk {index}")
                digest.update(block)
                image_hash.update(block)
                remaining -= len(block)
            if digest.digest() != expected:
                raise RecoveryVerificationError(f"Recovery chunk {index} hash mismatch")
            total += length
        if handle.read(1):
            raise RecoveryVerificationError("Recovery image exceeds authenticated chunklist")
    evidence = {"trust_anchor": "Apple EFI ROM key 1 / OpenCorePkg 1.0.7",
                "chunklist_sha256": hashlib.sha256(chunklist.read_bytes()).hexdigest(),
                "dmg_sha256": image_hash.hexdigest(), "chunks": len(chunks), "bytes": total}
    log.info("Authenticated Apple recovery: %s", evidence)
    return evidence

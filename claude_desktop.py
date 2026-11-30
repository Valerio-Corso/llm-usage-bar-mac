"""Read the two known Claude Desktop usage responses from Chromium's Simple Cache."""

import ctypes
import hashlib
import json
import re
import struct
import zlib
from email.utils import parsedate_to_datetime
from pathlib import Path

DESKTOP = Path.home() / "Library" / "Application Support" / "Claude"
MAX_ENTRY = 256 * 1024
HEADER = struct.Struct("<QIIII")
FILE_MAGIC = 0xfcfb6d1ba7725c30
EOF_MAGIC = 0xf4fa6f45970d41d8
ORG_ID = re.compile(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}")


def latest_sample(now):
    try:
        history = json.loads((DESKTOP / "plan-usage-history.json").read_bytes())
        if history.get("version") != 2:
            return None
        return max((s for s in history["samples"] if isinstance(s, dict)
                    and ORG_ID.fullmatch(str(s.get("org")))
                    and isinstance(s.get("t"), (int, float)) and 0 < s["t"] <= now * 1000),
                   key=lambda s: s["t"], default=None)
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return None


def decode_body(body, encoding):
    if encoding == b"zstd":
        # Apple's system Python does not ship a zstd module. Bound the decoded
        # size and use an existing Homebrew library on either Mac architecture.
        for path in ("/opt/homebrew/lib/libzstd.1.dylib", "/usr/local/lib/libzstd.1.dylib"):
            try:
                decompress = ctypes.CDLL(path).ZSTD_decompress
            except (OSError, AttributeError):
                continue
            decompress.argtypes = (ctypes.c_void_p, ctypes.c_size_t, ctypes.c_void_p, ctypes.c_size_t)
            decompress.restype = ctypes.c_size_t
            output = ctypes.create_string_buffer(MAX_ENTRY)
            size = decompress(output, MAX_ENTRY, body, len(body))
            if size <= MAX_ENTRY:
                return output.raw[:size]
        raise ValueError("Unsupported or invalid zstd response")
    if encoding == b"gzip":
        inflater = zlib.decompressobj(16 + zlib.MAX_WBITS)
        decoded = inflater.decompress(body, MAX_ENTRY)
        if inflater.eof:
            return decoded
    if encoding in (b"", b"identity"):
        return body
    raise ValueError("Unsupported or invalid cached response encoding")


def cached_response(org, query):
    key = f"1/0/https://claude.ai/api/organizations/{org}/usage{query}".encode()
    name = hashlib.sha1(key).digest()[:8][::-1].hex() + "_0"
    path = DESKTOP / "Cache" / "Cache_Data" / name
    try:
        with path.open("rb") as entry:
            data = entry.read(MAX_ENTRY + 1)
        if len(data) > MAX_ENTRY:
            return None
        magic, version, key_size, _, _ = HEADER.unpack_from(data)
        body_start = HEADER.size + key_size
        if (magic != FILE_MAGIC or version != 5 or data[HEADER.size:body_start] != key):
            return None

        # File _0 stores key, body + EOF, response metadata, optional key digest, final EOF.
        magic, flags, crc, info_size, _ = HEADER.unpack_from(data, len(data) - HEADER.size)
        if magic != EOF_MAGIC:
            return None
        info_end = len(data) - HEADER.size - (32 if flags & 2 else 0)
        info_start = info_end - info_size
        body_end = info_start - HEADER.size
        if body_end <= body_start:
            return None
        info = data[info_start:info_end]
        if flags & 1 and zlib.crc32(info) != crc:
            return None
        magic, body_flags, crc, _, _ = HEADER.unpack_from(data, body_end)
        body = data[body_start:body_end]
        if magic != EOF_MAGIC or (body_flags & 1 and zlib.crc32(body) != crc):
            return None
        if not re.search(rb"HTTP/[\d.]+ 200(?: [^\0]*)?\0", info):
            return None
        date = re.search(rb"\0date:\s*([^\0]+)", info, re.I)
        if not date:
            return None
        fetched = parsedate_to_datetime(date[1].decode("ascii")).timestamp()
        encoding = re.search(rb"\0content-encoding:\s*([^\0]+)", info, re.I)
        usage = json.loads(decode_body(body, encoding[1].strip().lower() if encoding else b""))
        if isinstance(usage, dict):
            return fetched, usage
    except (OSError, ValueError, OverflowError, struct.error, zlib.error):
        pass
    return None

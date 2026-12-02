"""Guitar Pro 6 ``.gpx`` container format.

A ``.gpx`` file is a *BCFZ* stream (a small LZ77 variant) that decompresses to
a *BCFS* image: a tiny sector-based filesystem holding ``score.gpif`` (the
score as XML) plus a few auxiliary files (``PartConfiguration``,
``LayoutConfiguration``, ``BinaryStylesheet``, ``misc.xml``).

BCFS layout (after the 4-byte ``BCFS`` magic), 4096-byte sectors:

* sector 0: allocation bitmap for sectors 1.. (bit 0 = used, 1 = free)
* sector 1: root directory entry (type 1); its data is a list of int32
  sector numbers, one per file entry
* file entry sector: int32 type (2), name at +0x04, int32 size at +0x8C,
  int32 list of data sector numbers at +0x94 terminated by 0
"""

from __future__ import annotations

import struct

SECTOR = 0x1000
_NAME_OFF = 0x04
_SIZE_OFF = 0x8C
_PTR_OFF = 0x94
_MAX_PTRS = (SECTOR - _PTR_OFF) // 4
_MAX_WORD = 15  # BCFZ word size is a 4-bit field
_MAX_MATCH = (1 << _MAX_WORD) - 1


class GpxFormatError(ValueError):
    pass


# --------------------------------------------------------------------- BCFZ


def bcfz_decompress(blob: bytes) -> bytes:
    """Decompress a BCFZ stream (including its ``BCFZ`` magic)."""
    if blob[:4] != b"BCFZ":
        raise GpxFormatError("not a BCFZ stream")
    expected = struct.unpack_from("<i", blob, 4)[0]
    payload = blob[8:]
    # A string of '0'/'1' characters makes bit slicing fast in pure Python.
    bits = format(int.from_bytes(payload, "big"), f"0{len(payload) * 8}b") if payload else ""
    nbits = len(bits)
    p = 0
    out = bytearray()
    while len(out) < expected:
        if p >= nbits:
            raise GpxFormatError("BCFZ stream ended early")
        flag = bits[p]
        p += 1
        if flag == "1":
            w = int(bits[p : p + 4], 2)
            p += 4
            if w == 0:
                continue
            offset = int(bits[p : p + w][::-1], 2)
            p += w
            size = int(bits[p : p + w][::-1], 2)
            p += w
            src = len(out) - offset
            if src < 0:
                raise GpxFormatError("BCFZ back-reference before start of data")
            out += out[src : src + min(offset, size)]
        else:
            size = int(bits[p : p + 2][::-1], 2)
            p += 2
            for _ in range(size):
                out.append(int(bits[p : p + 8], 2))
                p += 8
    return bytes(out[:expected])


def _rev(value: int, width: int) -> str:
    return format(value, f"0{width}b")[::-1]


def _match_len(data: bytes, a: int, b: int, limit: int) -> int:
    """Length of the common prefix of data[a:] and data[b:], at most limit."""
    n = 0
    step = 16
    while n < limit:
        c = min(step, limit - n)
        if data[a + n : a + n + c] == data[b + n : b + n + c]:
            n += c
            step *= 2
        elif c == 1:
            break
        else:
            step = max(1, c // 2)
    return n


def bcfz_compress(data: bytes) -> bytes:
    """Compress bytes into a BCFZ stream (greedy LZ77 with a hash chain)."""
    out: list[str] = []
    n = len(data)
    table: dict[bytes, list[int]] = {}

    def literals(start: int, end: int) -> None:
        for k in range(start, end, 3):
            chunk = data[k : min(k + 3, end)]
            out.append("0" + _rev(len(chunk), 2) + "".join(format(x, "08b") for x in chunk))

    def remember(pos: int) -> None:
        if pos + 4 <= n:
            lst = table.setdefault(data[pos : pos + 4], [])
            lst.append(pos)
            if len(lst) > 48:
                del lst[:16]

    i = 0
    lit_start = 0
    while i < n:
        best_len = best_off = 0
        if i + 4 <= n:
            for pos in reversed(table.get(data[i : i + 4], ())):
                off = i - pos
                if off > _MAX_MATCH:
                    break
                length = _match_len(data, pos, i, min(off, n - i, _MAX_MATCH))
                if length > best_len:
                    best_len, best_off = length, off
                    if length >= 256:
                        break
        if best_len >= 4:
            literals(lit_start, i)
            w = max(best_off.bit_length(), best_len.bit_length())
            out.append("1" + format(w, "04b") + _rev(best_off, w) + _rev(best_len, w))
            for k in range(i, i + best_len):
                remember(k)
            i += best_len
            lit_start = i
        else:
            remember(i)
            i += 1
    literals(lit_start, n)
    bits = "".join(out)
    pad = (-len(bits)) % 8
    bits += "0" * pad
    body = int(bits, 2).to_bytes(len(bits) // 8, "big") if bits else b""
    return b"BCFZ" + struct.pack("<i", n) + body


# --------------------------------------------------------------------- BCFS


def _entry(body: bytes, sector: int) -> tuple[int, str, int, list[int]]:
    o = sector * SECTOR
    etype = struct.unpack_from("<i", body, o)[0]
    raw_name = body[o + _NAME_OFF : o + _SIZE_OFF].split(b"\0", 1)[0]
    size = struct.unpack_from("<i", body, o + _SIZE_OFF)[0]
    ptrs = []
    for k in range(_MAX_PTRS):
        s = struct.unpack_from("<i", body, o + _PTR_OFF + 4 * k)[0]
        if s == 0:
            break
        ptrs.append(s)
    return etype, raw_name.decode("latin-1"), size, ptrs


def _entry_data(body: bytes, size: int, ptrs: list[int]) -> bytes:
    buf = b"".join(body[s * SECTOR : (s + 1) * SECTOR] for s in ptrs)
    return buf[:size]


def bcfs_read(image: bytes) -> dict[str, bytes]:
    """Read every file in a BCFS image (including its ``BCFS`` magic)."""
    if image[:4] != b"BCFS":
        raise GpxFormatError("not a BCFS image")
    body = image[4:]
    nsectors = len(body) // SECTOR
    files: dict[str, bytes] = {}
    if nsectors > 1:
        etype, _, size, ptrs = _entry(body, 1)
        if etype == 1:  # root directory: follow it
            listing = _entry_data(body, size, ptrs)
            for (sector,) in struct.iter_unpack("<i", listing[: len(listing) // 4 * 4]):
                if 0 < sector < nsectors:
                    t, name, fsize, fptrs = _entry(body, sector)
                    if t == 2 and name:
                        files[name] = _entry_data(body, fsize, fptrs)
            if files:
                return files
    # Fallback: scan sectors for file entries, skipping sectors used as data.
    used: set[int] = set()
    for sector in range(1, nsectors):
        if sector in used:
            continue
        t, name, fsize, fptrs = _entry(body, sector)
        if t == 2 and name and name.isprintable():
            files[name] = _entry_data(body, fsize, fptrs)
            used.update(fptrs)
    return files


def bcfs_write(files: dict[str, bytes]) -> bytes:
    """Build a BCFS image (with ``BCFS`` magic) containing ``files``."""
    sectors: list[bytes] = [b""]  # sector 0 (bitmap) filled in last

    def header(etype: int, name: str, size: int, ptrs: list[int]) -> bytes:
        if len(ptrs) > _MAX_PTRS:
            raise GpxFormatError(f"file {name!r} too large for a BCFS entry")
        encoded = name.encode("latin-1")
        if len(encoded) > _SIZE_OFF - _NAME_OFF - 1:
            raise GpxFormatError(f"file name too long: {name!r}")
        buf = bytearray(SECTOR)
        struct.pack_into("<i", buf, 0, etype)
        buf[_NAME_OFF : _NAME_OFF + len(encoded)] = encoded
        struct.pack_into("<i", buf, _SIZE_OFF, size)
        for k, s in enumerate(ptrs):
            struct.pack_into("<i", buf, _PTR_OFF + 4 * k, s)
        return bytes(buf)

    def chunks(data: bytes) -> list[bytes]:
        return [data[k : k + SECTOR].ljust(SECTOR, b"\0") for k in range(0, len(data), SECTOR)]

    names = list(files)
    root_sector = 1
    sectors.append(b"")  # placeholder for root entry
    listing_sectors_needed = max(1, -(-4 * len(names) // SECTOR))
    listing_start = len(sectors)
    sectors.extend([b""] * listing_sectors_needed)
    entry_sectors = []
    for name in names:
        data = files[name]
        entry_at = len(sectors)
        entry_sectors.append(entry_at)
        sectors.append(b"")
        ptrs = []
        for chunk in chunks(data):
            ptrs.append(len(sectors))
            sectors.append(chunk)
        sectors[entry_at] = header(2, name, len(data), ptrs)
    listing = b"".join(struct.pack("<i", s) for s in entry_sectors)
    listing_ptrs = list(range(listing_start, listing_start + listing_sectors_needed))
    for k, chunk in enumerate(chunks(listing) or [bytes(SECTOR)]):
        sectors[listing_start + k] = chunk
    for k in range(listing_start, listing_start + listing_sectors_needed):
        if not sectors[k]:
            sectors[k] = bytes(SECTOR)
    sectors[root_sector] = header(1, "/", len(listing), listing_ptrs)
    # Pad so the bitmap covers whole bytes, then mark all sectors as used.
    while (len(sectors) - 1) % 8:
        sectors.append(bytes(SECTOR))
    used_bytes = (len(sectors) - 1) // 8
    sectors[0] = bytes(used_bytes) + b"\xff" * (SECTOR - used_bytes)
    return b"BCFS" + b"".join(sectors)


# --------------------------------------------------------------------- .gpx


def read_gpx(blob: bytes) -> dict[str, bytes]:
    """Return the files inside a .gpx (BCFZ or plain BCFS) file."""
    if blob[:4] == b"BCFZ":
        return bcfs_read(bcfz_decompress(blob))
    if blob[:4] == b"BCFS":
        return bcfs_read(blob)
    if blob[:2] == b"PK":
        raise GpxFormatError(
            "this looks like a Guitar Pro 7/8 .gp (zip) file; only Guitar Pro 6 .gpx is supported"
        )
    raise GpxFormatError("not a Guitar Pro 6 .gpx file (expected BCFZ or BCFS header)")


def write_gpx(files: dict[str, bytes], compress: bool = True) -> bytes:
    image = bcfs_write(files)
    return bcfz_compress(image) if compress else image

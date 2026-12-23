from pathlib import Path
import hashlib, zipfile,struct,zlib,sys
icon='res/mipmap-xxxhdpi-v4/ic_launcher.png'
def deflate(data):
    # A small DEFLATE hash table helps these already-packed public time series.
    # Write a normal raw DEFLATE stream, readable by Android and desktop unzip.
    streams = []
    for mem in (5, 6, 7, 8):
        c = zlib.compressobj(9, zlib.DEFLATED, -15, mem)
        streams.append(c.compress(data) + c.flush())
    return min(streams, key=len)

def write_zip(dest, parts):
    # Deterministic classic ZIP, no data descriptors. The two stored resources
    # use Android's 0xd935 alignment field. Re-open and verify every file below.
    central = bytearray()
    stamp = ((2026 - 1980) << 9) | (12 << 5) | 24
    with Path(dest).open('xb') as out:
        for n, data in parts.items():
            name = n.encode('ascii')
            stored = n in ('resources.arsc', icon)
            coded = data if stored else deflate(data)
            start = out.tell()
            extra = b''
            if stored:
                padding = (-(start + 30 + len(name) + 6)) % 4
                extra = struct.pack('<HHH', 0xd935, 2 + padding, 4) + bytes(padding)
            fields = struct.pack('<5H3I2H', 20, 0, 0 if stored else 8, 0, stamp,
                                 zlib.crc32(data), len(coded), len(data), len(name), len(extra))
            out.write(struct.pack('<I', 0x04034b50) + fields + name + extra)
            out.write(coded)
            central.extend(struct.pack('<IH', 0x02014b50, 0x314) + fields +
                           struct.pack('<3H2I', 0, 0, 0, 0o100644<<16, start) + name + extra)
        start = out.tell()
        out.write(central)
        out.write(struct.pack('<I4H2IH', 0x06054b50, 0, 0, len(parts), len(parts),
                              len(central), start, 0))
    return start

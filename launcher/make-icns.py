#!/usr/bin/env python3
"""Assemble a .icns from a single 1024px PNG using ImageMagick for resizing."""

import subprocess
import sys
import tempfile
from pathlib import Path

# icns type code -> pixel size
TYPES = [
    (b"ic07", 128),
    (b"ic08", 256),
    (b"ic09", 512),
    (b"ic10", 1024),
    (b"ic11", 32),    # 16@2x
    (b"ic12", 64),    # 32@2x
    (b"ic13", 256),   # 128@2x
    (b"ic14", 512),   # 256@2x
]


def main() -> int:
    if len(sys.argv) != 3:
        print("usage: make-icns.py <source.png> <out.icns>", file=sys.stderr)
        return 2
    src, dst = Path(sys.argv[1]), Path(sys.argv[2])
    chunks = []
    with tempfile.TemporaryDirectory() as tmp:
        for code, size in TYPES:
            png = Path(tmp) / f"{size}.png"
            subprocess.run(
                ["convert", "-background", "none", str(src), "-resize", f"{size}x{size}", str(png)],
                check=True,
            )
            data = png.read_bytes()
            chunks.append(code + len(data).to_bytes(4, "big") + data)
    body = b"".join(chunks)
    dst.write_bytes(b"icns" + (len(body) + 8).to_bytes(4, "big") + body)
    print(f"wrote {dst} ({dst.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

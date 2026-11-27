"""Chèn hash sha256 do kho Vnstock công bố vào requirements-vnstock.txt (uv không phát hash cho --find-links)."""

from __future__ import annotations

import re
import sys
import urllib.request
from html.parser import HTMLParser
from pathlib import Path

INDEX = "https://vnstocks.com/api/packages/{}"
REQ = Path(__file__).resolve().parent.parent / "requirements-vnstock.txt"


class Links(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.hrefs: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            self.hrefs.extend(v for k, v in attrs if k == "href" and v)


def wheel_hashes(name: str, version: str) -> list[str]:
    with urllib.request.urlopen(INDEX.format(name), timeout=30) as resp:  # noqa: S310 - URL cố định
        parser = Links()
        parser.feed(resp.read().decode())
    prefix = f"{name.replace('-', '_')}-{version}-"
    out = []
    for href in parser.hrefs:
        url, _, frag = href.partition("#sha256=")
        filename = url.rsplit("/", 1)[-1]
        if filename.startswith(prefix) and filename.endswith(".whl") and frag:
            out.append(frag)
    return sorted(set(out))


def main() -> int:
    text = REQ.read_text()
    for name in ("vnstock", "vnstock-oapi"):
        match = re.search(rf"^{re.escape(name)}==(\S+)\n", text, re.M)
        if not match:
            print(f"không thấy {name} trong {REQ.name}", file=sys.stderr)
            return 1
        version = match.group(1)
        hashes = wheel_hashes(name, version)
        if not hashes:
            print(f"kho không có hash cho {name}=={version}", file=sys.stderr)
            return 1
        line = f"{name}=={version}" + "".join(f" \\\n    --hash=sha256:{h}" for h in hashes) + "\n"
        text = text.replace(match.group(0), line, 1)
        print(f"{name}=={version}: {len(hashes)} hash")
    REQ.write_text(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())

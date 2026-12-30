"""ประกอบหน้าเว็บจากไฟล์ย่อยใน static/dashboard/

static/index.html เป็นโครงหน้า แต่ละบรรทัด ``<!--#include dashboard/... -->``
ถูกแทนด้วยเนื้อไฟล์นั้น แก้ไฟล์ย่อยแล้วรีเฟรชหน้าเว็บได้เลย ไม่มีขั้นตอน build
"""

import re
from pathlib import Path

_INCLUDE = re.compile(rb"^<!--#include ([\w./-]+) -->\r?\n", re.MULTILINE)


def _parts(page: Path) -> tuple[bytes, list[Path]]:
    skeleton = page.read_bytes()
    root = page.parent.resolve()
    files = []
    for name in _INCLUDE.findall(skeleton):
        part = (root / name.decode()).resolve()
        if not part.is_relative_to(root):
            raise ValueError(f"include outside static/: {name.decode()}")
        files.append(part)
    return skeleton, files


def build_page(page: Path) -> bytes:
    """Return the complete page. A missing part raises, so a broken page is never served quietly."""
    skeleton, files = _parts(page)
    contents = iter([f.read_bytes() for f in files])
    return _INCLUDE.sub(lambda _m: next(contents), skeleton)


def page_signature(page: Path) -> tuple[int, int]:
    """(newest mtime, total size) of the page and its parts, used as cache key and ETag."""
    _, files = _parts(page)
    stats = [f.stat() for f in (page, *files)]
    return max(s.st_mtime_ns for s in stats), sum(s.st_size for s in stats)

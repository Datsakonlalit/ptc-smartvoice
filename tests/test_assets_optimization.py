import os
from PIL import Image

def test_hero_banner_webp():
    for p in ["static/hero_banner.webp", "deploy_phase2/static/hero_banner.webp"]:
        assert os.path.exists(p), f"{p} must exist"
        sz = os.path.getsize(p)
        assert sz <= 71680, f"{p} size ({sz} bytes) must be <= 70 KiB (71680 bytes)"
        img = Image.open(p)
        assert img.format == "WEBP", f"{p} must be WebP format"


def test_ptc_logo_webp():
    for p in ["static/ptc_logo.webp", "deploy_phase2/static/ptc_logo.webp"]:
        assert os.path.exists(p), f"{p} must exist"
        sz = os.path.getsize(p)
        assert sz <= 5120, f"{p} size ({sz} bytes) must be <= 5 KiB (5120 bytes)"
        img = Image.open(p)
        assert img.format == "WEBP", f"{p} must be WebP format"
        assert img.size == (102, 68), f"{p} dimensions must be 102x68 px, got {img.size}"

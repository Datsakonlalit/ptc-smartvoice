"""Offline Thai TTS Model Downloader for Orange Pi PC Plus PA System.

Downloads Piper TTS Thai model (ONNX + JSON config) into the models/ directory.
Supports both Windows development and Linux/Orange Pi deployment.
"""

import argparse
import logging
from pathlib import Path
import sys
import urllib.error
import urllib.request

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("DownloadOfflineModel")

PROJECT_ROOT = Path(__file__).resolve().parent.parent
MODELS_DIR = PROJECT_ROOT / "models"

# Target model filenames in models/
MODEL_ONNX_NAME = "th_TH-piper.onnx"
MODEL_JSON_NAME = "th_TH-piper.onnx.json"

# List of prioritized mirror sources for the Thai Piper ONNX model
MODEL_URLS = [
    # Hugging Face tranhuyluyen/piper-voices-thai
    "https://huggingface.co/tranhuyluyen/piper-voices-thai/resolve/main/th_TH-mms_female-medium.onnx",
    # Hugging Face raw fallback
    "https://huggingface.co/tranhuyluyen/piper-voices-thai/raw/main/th_TH-mms_female-medium.onnx",
]

CONFIG_URLS = [
    # Hugging Face config json
    "https://huggingface.co/tranhuyluyen/piper-voices-thai/raw/main/th_TH-mms_female-medium.onnx.json",
    "https://huggingface.co/tranhuyluyen/piper-voices-thai/resolve/main/th_TH-mms_female-medium.onnx.json",
]


def _download_file(urls: list[str], dest_path: Path, min_size: int = 100) -> bool:
    """Download a file from a list of URLs with fallback."""
    headers = {"User-Agent": "OrangePi-PA/1.0 (Mozilla/5.0)"}

    for url in urls:
        logger.info(f"Attempting download from: {url}")
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=30) as resp:
                data = resp.read()
                if len(data) >= min_size:
                    dest_path.write_bytes(data)
                    logger.info(f"Successfully downloaded {dest_path.name} ({len(data)} bytes)")
                    return True
                else:
                    logger.warning(f"Downloaded content too small ({len(data)} bytes) from {url}")
        except Exception as e:
            logger.warning(f"Download failed from {url}: {e}")

    return False


def ensure_offline_model_downloaded(force: bool = False) -> bool:
    """Ensure Thai Piper TTS model files exist in models/ directory."""
    MODELS_DIR.mkdir(parents=True, exist_ok=True)
    onnx_path = MODELS_DIR / MODEL_ONNX_NAME
    json_path = MODELS_DIR / MODEL_JSON_NAME

    if not force and onnx_path.exists() and onnx_path.stat().st_size > 100_000 and json_path.exists():
        logger.info(f"Offline Thai model already exists at: {onnx_path}")
        return True

    logger.info("Downloading offline Thai Piper model...")
    json_ok = _download_file(CONFIG_URLS, json_path, min_size=50)
    onnx_ok = _download_file(MODEL_URLS, onnx_path, min_size=1_000_000)

    if onnx_ok and json_ok:
        logger.info(f"Offline Thai model ready in: {MODELS_DIR}")
        return True

    logger.warning(
        "Could not auto-download model from external network. "
        "System will use built-in emergency voice synthesizer or espeak-ng if Piper model is absent."
    )
    return False


def main():
    parser = argparse.ArgumentParser(description="Download Thai TTS offline models")
    parser.add_argument("--force", action="store_true", help="Force re-download even if files exist")
    args = parser.parse_args()

    success = ensure_offline_model_downloaded(force=args.force)
    sys.exit(0 if success else 1)


if __name__ == "__main__":
    main()

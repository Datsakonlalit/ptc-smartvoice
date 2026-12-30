from pathlib import Path

import pytest

from app.codeedit.tuning import ensure_board_config
from app.core import config
from app.web.page import build_page

# static/index.html is a skeleton; tests that inspect the page read the assembled copy.
_BUILT_PAGE = config.BASE_DIR / "tests" / "_built" / "index.html"
_BUILT_PAGE.parent.mkdir(exist_ok=True)
_BUILT_PAGE.write_bytes(build_page(config.BASE_DIR / "static" / "index.html"))
ensure_board_config(config.BASE_DIR)


@pytest.fixture(autouse=True)
def _isolate_live_dotenv(monkeypatch):
    real_env = (config.BASE_DIR / ".env").resolve()
    orig_parse = config._parse_dotenv_file

    def _safe_parse(path: Path) -> dict[str, str]:
        if Path(path).resolve() == real_env:
            return {}
        return orig_parse(path)

    monkeypatch.setattr(config, "_parse_dotenv_file", _safe_parse)

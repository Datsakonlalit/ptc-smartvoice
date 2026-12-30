"""Root ASGI entrypoint for Orange Pi PC Plus Auto-PA (PTC SmartVoice)."""

import uvicorn
from app.api.main import app

__all__ = ["app"]

if __name__ == "__main__":
    uvicorn.run("main:app", host="0.0.0.0", port=8000, reload=False)

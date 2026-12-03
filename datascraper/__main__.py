import os
from pathlib import Path

import uvicorn

if __name__ == "__main__":
    browser_cache = Path.cwd() / ".tools" / "playwright"
    if browser_cache.is_dir():
        os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", str(browser_cache))
    uvicorn.run("datascraper.api:app", host="127.0.0.1", port=8000, workers=1)

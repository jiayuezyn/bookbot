"""Build the website: the marketing page, plus the browser demo with this repo's Python inside it.

    python scripts/build_site.py && python -m http.server -d dist/site
"""

import base64
import io
import shutil
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKIP = {"__main__.py", "config.py", "providers.py", "telegram_bot.py", "sheets.py"}  # need network or secrets

buf = io.BytesIO()
with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
    for f in sorted((ROOT / "bookbot").rglob("*.py")):
        if f.name not in SKIP:
            z.write(f, f.relative_to(ROOT))
    z.write(ROOT / "site/demo/bridge.py", "bridge.py")

out = ROOT / "dist/site"
shutil.rmtree(out, ignore_errors=True)
shutil.copytree(ROOT / "site", out, ignore=shutil.ignore_patterns("bridge.py", "__pycache__"))
page = (out / "demo/index.html").read_text(encoding="utf-8")
assert page.count("__BOOKBOT_ZIP__") == 1
(out / "demo/index.html").write_text(
    page.replace("__BOOKBOT_ZIP__", base64.b64encode(buf.getvalue()).decode()), encoding="utf-8")
print(out)

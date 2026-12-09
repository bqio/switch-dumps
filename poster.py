import re
from pathlib import Path
import urllib.request
import logging

IMG_REGEXP = r"\[img=right\](https?://\S+\.(?:png|jpe?g))\[/img\]"


def from_content(content: str) -> str:
    match = re.search(IMG_REGEXP, content, re.IGNORECASE)
    return match.group(1) if match else ""


def load_into_dir(hash: str, url: str, dir: Path | str) -> str:
    url_p = Path(url)
    ext = url_p.suffix
    dir = Path(dir)
    dir.mkdir(exist_ok=True)
    local = dir / f"{hash}{ext}"
    if local.exists():
        return str(local)
    try:
        urllib.request.urlretrieve(url, local)
        logging.info(f"Image downloaded successfully to {local}")
    except Exception as e:
        logging.info(f"Error downloading image: {e}")
    return str(local)

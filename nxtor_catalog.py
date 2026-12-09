import argparse
import concurrent.futures
from datetime import datetime
import json
import logging
from pathlib import Path
import re
import tempfile
import time
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlencode, urlsplit, urlunsplit
from urllib.request import Request, urlopen
import xml.etree.ElementTree as ET

from ignore import IGNORED_TOPIC_ID


ATOM = "{http://www.w3.org/2005/Atom}"
TITLE_ID = re.compile(r"01[0-9a-f]{11}000", re.IGNORECASE)
PACKAGE_ID = re.compile(r"\[(" + TITLE_ID.pattern + r")\]", re.IGNORECASE)
PACKAGE_VERSION = re.compile(r"\[v(\d+)\]", re.IGNORECASE)
DESCRIPTION_ID = re.compile(r"(?:title\s*id|id\s+игры)\s*[:=]?\s*(" + TITLE_ID.pattern + r")\b", re.IGNORECASE)
INFO_HASH = re.compile(r"[0-9a-f]{40}", re.IGNORECASE)
MAX_CATALOG_SIZE = 32 * 1024 * 1024


def find_title_id(filenames, description):
    package_ids = set()
    for filename in filenames:
        if not filename.lower().endswith((".nsp", ".nsz", ".xci", ".xcz")):
            continue
        version = PACKAGE_VERSION.search(filename)
        if version and int(version[1]) != 0:
            continue
        package_ids.update(match.upper() for match in PACKAGE_ID.findall(filename))
    plain = re.sub(r"\[/?(?:b|i|u|color|size)(?:=[^\]]+)?\]", "", description, flags=re.IGNORECASE)
    explicit_ids = {match.upper() for match in DESCRIPTION_ID.findall(plain)}
    candidates = package_ids or explicit_ids
    return next(iter(candidates)) if len(candidates) == 1 else None


def info_hash(magnet):
    url = urlsplit(magnet)
    if url.scheme == "magnet":
        for value in parse_qs(url.query).get("xt", []):
            if value.lower().startswith("urn:btih:") and INFO_HASH.fullmatch(value[9:]):
                return value[9:].lower()
    return None


def parse_atom(path):
    root = ET.parse(path).getroot()
    if root.tag != ATOM + "feed":
        raise ValueError("Expected an Atom feed")
    rows = {}
    for entry in root.findall(ATOM + "entry"):
        topic = re.search(r"/t/(\d+)$", entry.findtext(ATOM + "id", ""))
        magnet = next((link.get("href", "") for link in entry.findall(ATOM + "link")
                       if link.get("rel") == "enclosure"), "")
        raw_title = entry.findtext(ATOM + "title", "")
        title = re.sub(r"\[.*?\]", "", raw_title).strip()
        if not topic or not info_hash(magnet) or not title:
            raise ValueError("Atom entry is missing a valid topic ID, magnet or title")
        published = datetime.fromisoformat(entry.findtext(ATOM + "updated", ""))
        if published.tzinfo is None:
            raise ValueError("Atom timestamp is missing a timezone")
        topic_id = int(topic[1])
        if topic_id in IGNORED_TOPIC_ID:
            continue
        row = dict(topic_id=topic_id, title=title, magnetURI=magnet, size=0,
                   published_date=int(published.timestamp()), poster="", screenshots=[], description="",
                   title_id=find_title_id((), raw_title))
        if topic_id not in rows or row["published_date"] > rows[topic_id]["published_date"]:
            rows[topic_id] = row
    if not rows:
        raise ValueError("The Atom feed contains no usable topics")
    return rows


def nlib_image(url, title_id, asset):
    if not isinstance(url, str):
        return ""
    parsed = urlsplit(url)
    path_prefix = f"/nx/{title_id}/{asset}"
    if parsed.hostname != "api.nlib.cc" or not (parsed.path == path_prefix or parsed.path.startswith(path_prefix + "/")):
        return ""
    return urlunsplit(("https", "api.nlib.cc", parsed.path, "", ""))


def nlib_request(title_id, language, fields):
    query = urlencode({"lang": language, "fields": fields})
    request = Request(f"https://api.nlib.cc/nx/{title_id}?{query}", headers={
        "Accept": "application/json", "User-Agent": "switch-dumps (https://github.com/bqio/switch-dumps)"
    })
    try:
        with urlopen(request, timeout=8) as response:
            return json.loads(response.read(256 * 1024))
    except HTTPError as error:
        if error.code == 404:
            return {}
        raise


def nlib_metadata(title_id):
    item = nlib_request(title_id, "ru", "type,banner,icon,screens,description")
    if item.get("type") != "base" or str(item.get("id", "")).upper() != title_id:
        return {}
    banner = nlib_image(item.get("banner"), title_id, "banner")
    icon = nlib_image(item.get("icon"), title_id, "icon")
    screens = (item.get("screens") or {}).get("screenshots") or []
    description = item.get("description") or ""
    if not description.strip():
        description = nlib_request(title_id, "en", "description").get("description") or ""
    return {
        "poster": banner.rstrip("/") + "/360p" if banner else icon,
        "screenshots": list(dict.fromkeys(url for value in screens if (url := nlib_image(value, title_id, "screen")))),
        "description": description.strip(),
    }


def read_json(path, default):
    return json.loads(path.read_bytes()) if path is not None and path.is_file() else default


def write_json(path, value, limit=None):
    data = (json.dumps(value, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
    if limit is not None and len(data) > limit:
        raise ValueError(f"{path.name} exceeds {limit} bytes")
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as handle:
        temporary = Path(handle.name)
        try:
            handle.write(data)
            handle.close()
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def merge_dump(source, existing):
    by_topic = {row["topic_id"]: row for row in existing if "topic_id" in row}
    by_hash = {info_hash(row["magnetURI"]): row for row in existing if row.get("magnetURI")}
    merged = []
    consumed = set()
    seen_topics = set()
    for row in source:
        topic = row["topic_id"]
        if topic in seen_topics:
            raise ValueError(f"Duplicate topic {topic} in the dump")
        seen_topics.add(topic)
        previous = by_topic.get(topic)
        if row.get("deleted"):
            if previous is not None:
                consumed.add(id(previous))
            continue
        if not info_hash(row["magnetURI"]) or not row["title"].strip():
            raise ValueError(f"Invalid magnet or title for topic {topic}")
        hashes = [info_hash(row["magnetURI"])] + [value.lower() for value in row.pop("previous_hashes", [])]
        if previous is None:
            previous = next((by_hash[value] for value in hashes if value and value in by_hash), None)
        if previous is not None:
            consumed.add(id(previous))
            previous_id = previous.get("title_id")
            if not row.get("title_id") and previous_id:
                row["title_id"] = previous_id
            if not previous_id or previous_id == row.get("title_id"):
                for key in ("description", "poster", "screenshots"):
                    if previous.get(key):
                        row[key] = previous[key]
            if previous.get("published_date", 0) > row["published_date"]:
                for key in ("magnetURI", "size", "published_date"):
                    row[key] = previous[key]
        merged.append(row)
    if not merged:
        raise ValueError("The dump contains no active catalog entries")
    merged.extend(row for row in existing if id(row) not in consumed)
    return merged


def merge_atom(feed, existing):
    by_topic = {row["topic_id"]: row for row in existing if "topic_id" in row}
    by_hash = {info_hash(row["magnetURI"]): row for row in existing if row.get("magnetURI")}
    newest = max(row.get("published_date", 0) for row in existing)
    if not any(topic in by_topic for topic in feed) and min(row["published_date"] for row in feed.values()) > newest:
        logging.warning("The feed starts after the newest catalog entry. It may have omitted older changes.")
    added = updated = 0
    for topic, row in feed.items():
        incoming_hash = info_hash(row["magnetURI"])
        previous = by_topic.get(topic) or by_hash.get(incoming_hash)
        if previous is None:
            existing.append(row)
            by_hash[incoming_hash] = row
            added += 1
        elif incoming_hash == info_hash(previous["magnetURI"]):
            previous.setdefault("topic_id", topic)
        elif row["published_date"] > previous.get("published_date", 0):
            old_hash = info_hash(previous["magnetURI"])
            if by_hash.get(old_hash) is previous:
                del by_hash[old_hash]
            for key in ("magnetURI", "size", "published_date"):
                previous[key] = row[key]
            by_hash[incoming_hash] = previous
            updated += 1
    print(f"Atom: {len(feed)} topics, {added} added, {updated} updated")
    return existing


def enrich(games, cache):
    now = int(time.time())
    title_ids = {row.get("title_id") for row in games}
    pending = sorted(value for value in title_ids if value and TITLE_ID.fullmatch(value)
                     and (value not in cache or (not cache[value]["media"] and now - cache[value]["checked"] >= 86400)))
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as executor:
        for start in range(0, len(pending), 4):
            batch = pending[start:start + 4]
            try:
                for title_id, media in zip(batch, executor.map(nlib_metadata, batch)):
                    cache[title_id] = {"checked": now, "media": media}
            except (OSError, URLError, ValueError, TypeError, AttributeError) as error:
                logging.warning("Nlib lookup stopped: %s. Using cached and source metadata.", error)
                break
    for row in games:
        for key, value in cache.get(row.get("title_id"), {}).get("media", {}).items():
            if value:
                row[key] = value


def main():
    parser = argparse.ArgumentParser(description="Build a versioned nxtor catalog from a Switch dump or Atom feed")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--dump", type=Path, help="JSON created with dump.py --catalog-source")
    source.add_argument("--atom", type=Path, help="downloaded Switch Atom feed")
    parser.add_argument("--state-dir", type=Path, required=True)
    parser.add_argument("--seed-catalog", type=Path, help="existing catalog used on the first build")
    args = parser.parse_args()
    args.state_dir.mkdir(parents=True, exist_ok=True)
    catalog = args.state_dir / "nxtor.json"
    previous = read_json(catalog if catalog.exists() else args.seed_catalog, {"version": 0, "games": []})
    if isinstance(previous, list):
        previous = {"version": 0, "games": previous}
    existing = previous["games"]
    before = json.dumps(existing, ensure_ascii=False, sort_keys=True)
    if args.dump:
        games = merge_dump(read_json(args.dump, []), existing)
    elif existing:
        games = merge_atom(parse_atom(args.atom), existing)
    else:
        parser.error("Generate a catalog from a full dump before applying Atom updates")
    cache_path = args.state_dir / "nlib-cache.json"
    cache = read_json(cache_path, {})
    enrich(games, cache)
    if not catalog.exists() or before != json.dumps(games, ensure_ascii=False, sort_keys=True):
        version = previous["version"] + 1
        write_json(catalog, {"version": version, "games": games}, MAX_CATALOG_SIZE)
        print(f"Catalog version {version}: {len(games)} entries")
    else:
        print(f"No changes: {len(games)} entries")
    write_json(cache_path, cache)


if __name__ == "__main__":
    main()

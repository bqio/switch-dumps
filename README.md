# switch-dumps

![GitHub Downloads (all assets, all releases)](https://img.shields.io/github/downloads/bqio/switch-dumps/total?style=for-the-badge)

Nintendo Switch rutracker forum dump

## Schema

```python
class Entry:
    title: str # Game title
    magnetURI: str # Magnet uri
    poster: str # Poster URL
    size: int # Size (in bytes)
    published_date: int # Unix epoch
    screenshots: list[str] # Screenshots links (if available)
```

## Usage

```bash
usage: dump.py [-h] [--posters] [--screenshots] xml_path forum_id output

Nintendo Switch rutracker forum dumper script, by bqio

positional arguments:
  xml_path           path to the XML dump file (Path)
  forum_id           rutracker forum id (int)
  output             output json file path (Path)

options:
  -h, --help         show this help message and exit
  --posters, -p      download posters locally (bool)
  --screenshots, -s  add screenshots (if available) to the json dump (bool)
  --catalog-source   also export topic IDs, title IDs, and previous hashes for nxtor
```

## Docker

```bash
docker compose up
```

## nxtor catalog

The Docker run also creates `output/nxtor-source.json`. Use it to build the versioned catalog locally.

```bash
python nxtor_catalog.py --state-dir output/catalog --dump output/nxtor-source.json
```

On the first build, `--seed-catalog path/to/nxtor.json` preserves the artwork and descriptions of matching entries. The generator looks up base game Title IDs in Nlib, caches responses in `nlib-cache.json`, and uses the existing artwork and text when the lookup returns no media. It asks for Russian descriptions and requests English when the Russian field is empty.

To apply a downloaded Atom feed to an existing catalog, run `python nxtor_catalog.py --state-dir output/catalog --atom switch.atom`. A changed magnet has an unknown size until a dump reports it. The catalog version increases when the catalog changes.

## GitHub Actions

**Run dump script and publish release** builds the full dump on the 15th of each month at 03:00 UTC. Between dumps, it checks the Switch Atom feed every two hours. In a manual run, leave **full_dump** enabled to initialize the catalog or rebuild it from the full dump. The monthly release contains `result.json` and `nxtor.json`.

After the first successful full build, configure `https://raw.githubusercontent.com/bqio/switch-dumps/catalog-data/nxtor.json` as the Catalog URL in nxtor. The `catalog-data` branch holds the published catalog and the Nlib cache.

## API

https://api.github.com/repos/bqio/switch-dumps/releases/latest

## Thanks

https://rutracker.org/forum/viewtopic.php?t=5591249

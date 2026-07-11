# Toogether — open barcode data

Open data and tooling behind the **Toogether** shopping-list app's offline barcode
lookup.

The app bundles a compact, offline "popular core" of product barcodes so that scanning
works without a network connection. That core — `off_core.sqlite` — is a **derivative
database** built from the public exports of:

- **[Open Food Facts](https://world.openfoodfacts.org)** (food)
- **Open Beauty Facts**, **Open Pet Food Facts**, **Open Products Facts** (non-food)

which are licensed under the **[Open Database License (ODbL) v1.0](https://opendatacommons.org/licenses/odbl/1-0/)**.

## Open data

In keeping with the ODbL's share-alike terms, the derivative database is made available
under the **same ODbL** — see the latest [**Release**](../../releases/latest).

Schema: `products(gtin14 TEXT, name TEXT, category TEXT, quantity TEXT, source INTEGER)`
— `source`: `0` Open Food Facts · `1` Open Beauty Facts · `2` Open Pet Food Facts ·
`3` Open Products Facts.

## How it's built

`build_off_core.py` reads the public Open Food Facts CSV exports, keeps the most-scanned
products (by `unique_scans_n`) plus the non-food entries, normalizes barcodes to GTIN-14,
and bakes a category per product via `off_category_map.py`. The build de-duplicates
against the app's separate USDA layer (US, public domain / CC0) — pass that DB with
`--usda` (it is not part of this ODbL repo).

```bash
pip install duckdb
python3 build_off_core.py --work /tmp/off --download --usda /path/to/usda_bundle.sqlite
```

## License & attribution

- **Data** (`off_core.sqlite` and its OFF-derived contents): **ODbL v1.0**. Contains
  information from Open Food Facts and sibling projects, made available under the ODbL.
- **Scripts** in this repository: **MIT**.

See [NOTICE.md](NOTICE.md).

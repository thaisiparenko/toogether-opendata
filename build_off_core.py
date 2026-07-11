#!/usr/bin/env python3
"""
build_off_core.py — build off_core.sqlite: the bundled, OFFLINE "popular core" barcode DB
(Open Food Facts + sibling projects), used by the app's offline barcode lookup, in the
resolution chain AFTER the USDA layer and BEFORE any network call.

Source: Open Food Facts (food) + Open Beauty/Pet Food/Products Facts (non-food).
License: **ODbL** (share-alike). This is kept in a SEPARATE file from the CC0 USDA
DB (`usda_bundle.sqlite`) with a per-row `source` column so the two licenses stay
cleanly separable (a "Collective Database", not a merged derivative). See README.

Pipeline:
  OFF CSV dumps (tab-separated)
    -> duckdb: project 6 columns, GTIN-14 normalize (same 14-digit rule the app lookup uses),
               require a name, dedup by GTIN-14, EXCLUDE barcodes already in the bundled
               USDA DB (don't duplicate the US backbone), rank food by unique_scans_n
    -> python: clean names (collapse ws; Title-case only ALL-CAPS; keep Latin/Cyrillic-
               script names — an en+ru app can't display pure Arabic/CJK), scrub stray
               email/URL/phone spam, bake the category via the resolver port
               (off_category_map.py), normalize cl/dl -> ml so the app's parser can read
               EU volumes, dedup food>beauty>pet>products
    -> sqlite: products(gtin14 PK, name, category, quantity, source) WITHOUT ROWID.

Config (confirmed 2026-07-04): 500k top food by unique_scans_n + all non-food.
Global top (region packs are a later phase). Refreshed with app releases.

Deps:  python3, `pip install duckdb` (tested 1.4.x), curl, gzip, ~3 GB free disk.
Run time: a few minutes (mostly the 1.3 GB food dump download / scan).

Usage:
  # reuse already-downloaded dumps under <work> (food.csv.gz, beauty.csv.gz, ...):
  python3 build_off_core.py --work /tmp/off
  # fetch fresh dumps + build:
  python3 build_off_core.py --work /tmp/off --download

Output -> <work>/off_core.new.sqlite. Verify, then copy it over the app's bundled
off_core.sqlite. After ANY category change: run the app's barcode + catalog test suites.
"""
import argparse, gzip, os, re, shutil, sqlite3, subprocess, sys

import off_category_map as ocm

HERE = os.path.dirname(os.path.abspath(__file__))
# USDA dedup DB (US backbone, public domain / CC0). Override with --usda; defaults to a
# copy placed next to this script.
DEFAULT_USDA = os.path.join(HERE, "usda_bundle.sqlite")

DUMPS = {
    # name -> (url, source_int).  source: 0=OFF food, 1=Open Beauty, 2=Open Pet Food, 3=Open Products
    "food":     ("https://static.openfoodfacts.org/data/en.openfoodfacts.org.products.csv.gz", 0),
    "beauty":   ("https://static.openbeautyfacts.org/data/en.openbeautyfacts.org.products.csv.gz", 1),
    "pet":      ("https://static.openpetfoodfacts.org/data/en.openpetfoodfacts.org.products.csv.gz", 2),
    "products": ("https://static.openproductsfacts.org/data/en.openproductsfacts.org.products.csv.gz", 3),
}

FOOD_TARGET = 500_000        # top-N food products to keep (by unique_scans_n)
FOOD_OVERSELECT = 525_000    # pull a bit more so the script-filter still yields FOOD_TARGET


def log(*a):
    print(*a, flush=True)


def ensure_dumps(work, download):
    paths = {}
    for name, (url, _src) in DUMPS.items():
        p = os.path.join(work, f"{name}.csv.gz")
        if not os.path.exists(p):
            if not download:
                sys.exit(f"[error] missing {p} (run with --download, or place the dump there)")
            log(f"[download] {name}: {url}")
            subprocess.run(["curl", "-fL", "--max-time", "1800", "-o", p, url], check=True)
        paths[name] = p
    return paths


# ---- name cleanup ----
def smart_title(s):
    return " ".join((w[:1].upper() + w[1:].lower()) if w else w for w in s.split(" "))


def is_all_caps(s):
    # A cased letter exists AND no lowercase letter anywhere (works for Latin + Cyrillic;
    # scripts without case, e.g. CJK, have no cased letter -> not all-caps -> untouched).
    has_cased = any(ch.isalpha() and ch.lower() != ch.upper() for ch in s)
    return has_cased and not any(ch.islower() for ch in s)


def clean_name(raw):
    if not raw:
        return None
    n = re.sub(r"\s+", " ", raw).strip()
    if not n:
        return None
    if is_all_caps(n):
        n = smart_title(n)
    return n or None


_LATCYR = re.compile(r"[A-Za-zЀ-ӿ]")


def displayable(name):
    # Keep names an en+ru UI can render: must contain >=1 Latin or Cyrillic letter.
    # Drops the ~0.6% pure Arabic/CJK/etc. names in the global top (measured).
    return bool(_LATCYR.search(name))


# ---- quantity: convert cl/dl -> ml so the app's quantity parser (no cl/dl) can read it ----
_CLDL = re.compile(r"^([0-9]+(?:[.,][0-9]+)?)\s*(cl|dl)$", re.IGNORECASE)


def normalize_quantity(q):
    if not q:
        return None
    q = re.sub(r"\s+", " ", q).strip()
    if not q:
        return None
    m = _CLDL.match(q)
    if m:
        val = float(m.group(1).replace(",", "."))
        ml = val * (10 if m.group(2).lower() == "cl" else 100)
        return f"{int(ml) if ml == int(ml) else ml} ml"
    return q


# ---- spam / third-party-PII scrub ----
# OFF is crowd-sourced: a tiny fraction of names/quantities carry stray emails, URLs or
# phone numbers that vandals typed into product fields. Strip them so no third-party PII
# (already public in OFF, but not ours to re-surface) ends up in the bundle or the shown name.
_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
# any whitespace-delimited token containing http(s):// or www. (catches broken/embedded URLs too)
_URL = re.compile(r"(?i)\S*(?:https?://|www\.)\S*")
_PHONE = re.compile(r"\+\d[\d\s().-]{6,}\d|\d{10,}")   # intl "+…" or a run of 10+ digits


def _has_spam(s):
    return bool(s) and bool(_EMAIL.search(s) or _URL.search(s) or _PHONE.search(s))


def scrub_spam_name(name):
    """Strip stray email/URL/phone tokens from a product name. Returns the cleaned name,
    or None if nothing usable remains (>=2 chars incl. a real letter) — i.e. the field was
    pure spam and the row should be dropped."""
    if not name:
        return None
    s = _EMAIL.sub(" ", name)
    s = _URL.sub(" ", s)
    s = _PHONE.sub(" ", s)
    s = re.sub(r"\s+", " ", s).strip(" -–—,;:")
    return s if len(s) >= 2 and re.search(r"[A-Za-zЀ-ӿ]", s) else None


def scrub_spam_quantity(q):
    """Drop a quantity string that carries an email/URL/phone (vandalism); else keep it."""
    return None if _has_spam(q) else q


def load_usda_gtins(con, usda_path):
    con.execute("INSTALL sqlite; LOAD sqlite;")
    con.execute(f"ATTACH '{usda_path}' AS u (TYPE sqlite);")
    con.execute("CREATE TABLE usda AS SELECT DISTINCT gtin14 FROM u.products;")
    con.execute("DETACH u;")
    return con.execute("SELECT count(*) FROM usda").fetchone()[0]


# Project ONLY the columns we need (the food dump is ~200 columns / ~9 GB uncompressed),
# selecting by NAME (robust to column re-ordering), and normalize GTIN-14 exactly like
# the Swift lookup (lpad to 14 digits, digit-length 8..14).
def _project(path, with_scans):
    scans = "TRY_CAST(unique_scans_n AS BIGINT)" if with_scans else "NULL"
    return f"""
      SELECT lpad(regexp_replace(COALESCE(code,''),'[^0-9]','','g'),14,'0') AS gtin14,
             COALESCE(NULLIF(TRIM(product_name),''), NULLIF(TRIM(generic_name),'')) AS name,
             NULLIF(TRIM(quantity),'')        AS qty,
             NULLIF(TRIM(categories_tags),'') AS cats,
             {scans} AS scans
      FROM read_csv('{path}', delim='\t', quote='', header=true, ignore_errors=true,
                    all_varchar=true, null_padding=true)
      WHERE COALESCE(NULLIF(TRIM(product_name),''), NULLIF(TRIM(generic_name),'')) IS NOT NULL
        AND length(regexp_replace(COALESCE(code,''),'[^0-9]','','g')) BETWEEN 8 AND 14
        -- Drop GS1 restricted-circulation / in-store / OFF-internal-placeholder codes
        -- (EAN-13 / UPC-A prefix "2"): not openly scannable global barcodes, so useless in
        -- a scan-lookup DB — and this is where OFF vandalism (spam names) concentrates.
        AND NOT (length(regexp_replace(COALESCE(code,''),'[^0-9]','','g')) IN (12, 13)
                 AND regexp_replace(COALESCE(code,''),'[^0-9]','','g') LIKE '2%')
    """


def select_food(con, path):
    # dedup by gtin14 (keep max scans; deterministic tiebreak), drop USDA overlap,
    # rank by scans desc, strict total order via gtin14. Over-select for the script-filter.
    con.execute(f"""
      CREATE TABLE food AS
      SELECT gtin14, name, qty, cats, scans FROM (
        SELECT *, row_number() OVER (PARTITION BY gtin14
                    ORDER BY scans DESC NULLS LAST, name NULLS LAST, qty NULLS LAST) rn
        FROM ({_project(path, True)})
      ) WHERE rn = 1
    """)
    rows = con.execute(f"""
      SELECT f.gtin14, f.name, f.qty, f.cats FROM food f
      LEFT JOIN usda ON usda.gtin14 = f.gtin14
      WHERE usda.gtin14 IS NULL
      ORDER BY f.scans DESC NULLS LAST, f.gtin14 ASC
      LIMIT {FOOD_OVERSELECT}
    """).fetchall()
    return rows


def select_nonfood(con, path):
    # non-food: all with a name, drop USDA overlap, dedup by gtin14, deterministic order.
    return con.execute(f"""
      SELECT n.gtin14, n.name, n.qty, n.cats FROM (
        SELECT gtin14, name, qty, cats FROM (
          SELECT *, row_number() OVER (PARTITION BY gtin14
                      ORDER BY name NULLS LAST, qty NULLS LAST) rn
          FROM ({_project(path, False)})
        ) WHERE rn = 1
      ) n
      LEFT JOIN usda ON usda.gtin14 = n.gtin14
      WHERE usda.gtin14 IS NULL
      ORDER BY n.gtin14 ASC
    """).fetchall()


def build(paths, usda_path, out, work):
    import duckdb
    ntests = ocm.selftest()
    log(f"[selftest] category map parity OK ({ntests} cases)")

    con = duckdb.connect(os.path.join(work, "_off_build.duckdb"))
    con.execute("PRAGMA threads=4")
    nusda = load_usda_gtins(con, usda_path)
    log(f"[usda] {nusda:,} barcodes to dedup against")

    log("[duckdb] ranking food by unique_scans_n (dedup, drop USDA overlap)…")
    food_rows = select_food(con, paths["food"])
    log(f"[duckdb] pulled {len(food_rows):,} food candidates (over-select of {FOOD_TARGET:,})")

    sib_rows = {}
    for name in ("beauty", "pet", "products"):
        r = select_nonfood(con, paths[name])
        sib_rows[name] = r
        log(f"[duckdb] {name}: {len(r):,} non-food candidates")
    con.close()
    for ext in ("", ".wal"):
        p = os.path.join(work, "_off_build.duckdb" + ext)
        if os.path.exists(p):
            os.remove(p)

    # ---- python: clean, script-filter, bake category, normalize quantity, dedup ----
    seen = set()
    out_rows = []  # (gtin14, name, category|None, quantity|None, source_int)
    dropped_name = dropped_script = dropped_spam = 0

    food_kept = 0
    for gtin14, raw_name, qty, cats in food_rows:
        if food_kept >= FOOD_TARGET:
            break
        name = clean_name(raw_name)
        if not name:
            dropped_name += 1
            continue
        if not displayable(name):
            dropped_script += 1
            continue
        name = scrub_spam_name(name)
        if not name:
            dropped_spam += 1
            continue
        if gtin14 in seen:
            continue
        seen.add(gtin14)
        out_rows.append((gtin14, name, ocm.map_categories(ocm.split_tags(cats)),
                         scrub_spam_quantity(normalize_quantity(qty)), 0))
        food_kept += 1

    nonfood_kept = 0
    for name_key, src in (("beauty", 1), ("pet", 2), ("products", 3)):
        for gtin14, raw_name, qty, cats in sib_rows[name_key]:
            name = clean_name(raw_name)
            if not name:
                dropped_name += 1
                continue
            if not displayable(name):
                dropped_script += 1
                continue
            name = scrub_spam_name(name)
            if not name:
                dropped_spam += 1
                continue
            if gtin14 in seen:
                continue
            seen.add(gtin14)
            out_rows.append((gtin14, name, ocm.map_categories(ocm.split_tags(cats)),
                             scrub_spam_quantity(normalize_quantity(qty)), src))
            nonfood_kept += 1

    log(f"[python] kept food={food_kept:,} non-food={nonfood_kept:,} "
        f"(dropped: no-name={dropped_name:,}, non-Latin/Cyrillic={dropped_script:,}, "
        f"spam/PII={dropped_spam:,})")
    if food_kept < FOOD_TARGET:
        log(f"[WARN] only {food_kept:,} food rows (< target {FOOD_TARGET:,}); raise FOOD_OVERSELECT?")

    # ---- write sqlite ----
    if os.path.exists(out):
        os.remove(out)
    db = sqlite3.connect(out)
    db.execute("PRAGMA page_size=4096")
    db.execute("PRAGMA journal_mode=OFF")
    db.execute("""CREATE TABLE products(gtin14 TEXT PRIMARY KEY, name TEXT NOT NULL,
                                        category TEXT, quantity TEXT, source INTEGER) WITHOUT ROWID;""")
    db.executemany("INSERT OR IGNORE INTO products VALUES(?,?,?,?,?)", out_rows)
    db.commit()
    db.execute("VACUUM")

    # ---- sanity + size ----
    total = db.execute("SELECT count(*) FROM products").fetchone()[0]
    null_cat = db.execute("SELECT count(*) FROM products WHERE category IS NULL").fetchone()[0]
    null_qty = db.execute("SELECT count(*) FROM products WHERE quantity IS NULL").fetchone()[0]
    by_src = db.execute("SELECT source, count(*) FROM products GROUP BY source ORDER BY source").fetchall()
    bad_cat = db.execute(
        f"SELECT count(*) FROM products WHERE category IS NOT NULL AND category NOT IN "
        f"({','.join('?'*len(ocm.ITEM_CATEGORIES))})", tuple(ocm.ITEM_CATEGORIES)).fetchone()[0]
    db.close()

    sz = os.path.getsize(out)
    with open(out, "rb") as fi, gzip.open(out + ".gz", "wb", 9) as fo:
        shutil.copyfileobj(fi, fo)
    gz = os.path.getsize(out + ".gz")

    assert total == len(out_rows), f"row count mismatch: db {total} vs built {len(out_rows)}"
    assert bad_cat == 0, f"{bad_cat} rows have a category outside the 17 ItemCategory cases!"

    log("")
    log(f"[sqlite] {out}")
    log(f"         rows={total:,}  raw={sz/1e6:.1f} MB  gzip={gz/1e6:.1f} MB")
    log(f"         by source (0=food 1=beauty 2=pet 3=products): {by_src}")
    log(f"         category NULL={null_cat:,} ({100*null_cat/total:.1f}%)  "
        f"quantity NULL={null_qty:,} ({100*null_qty/total:.1f}%)")
    log(f"[done] verify '{out}', then copy it over the app's bundled off_core.sqlite")


def main():
    ap = argparse.ArgumentParser(description="Build off_core.sqlite from Open Food Facts + siblings.")
    ap.add_argument("--work", default="/tmp/off", help="dir with *.csv.gz dumps + output (default /tmp/off)")
    ap.add_argument("--download", action="store_true", help="download any missing dumps")
    ap.add_argument("--usda", default=DEFAULT_USDA, help="usda_bundle.sqlite (dedup source)")
    ap.add_argument("--out", default=None, help="output sqlite (default <work>/off_core.new.sqlite)")
    a = ap.parse_args()
    os.makedirs(a.work, exist_ok=True)
    out = a.out or os.path.join(a.work, "off_core.new.sqlite")
    if not os.path.exists(a.usda):
        sys.exit(f"[error] USDA DB not found at {a.usda} (needed for dedup)")
    paths = ensure_dumps(a.work, a.download)
    build(paths, a.usda, out, a.work)


if __name__ == "__main__":
    main()

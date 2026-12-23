"""Export encounter_id berdasarkan tanggal ke CSV (encounter_[date].csv).

Contoh:
    python export_encounter.py --date 2026-11-01
    python export_encounter.py            # hari ini (Asia/Jakarta)
    python export_encounter.py --date 2026-11-01 --org <uuid> --out data/rsefarina
"""
from __future__ import annotations

import argparse
import csv
import os
import sys
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import psycopg
from dotenv import load_dotenv

load_dotenv()

DEFAULT_OUTPUT_DIR = Path(__file__).resolve().parent / "data" / "rsefarina"

# Filter tanggal base encounter:
#  - prefix : id_in_organization LIKE 'REG/IP/YYMMDD-%'  (YYMMDD dari tanggal)
#  - period : tanggal period_start (Asia/Jakarta). period_start di-cast ke timestamptz
#             (sesi dikunci UTC di connect()) agar benar utk timestamp(UTC) maupun timestamptz.
DATE_FILTERS = {
    "prefix": "e.id_in_organization LIKE %(pattern)s",
    "period": "DATE(e.period_start::timestamptz AT TIME ZONE 'Asia/Jakarta') = %(date)s",
}
DEFAULT_PREFIX = "REG/IP/"

QUERY = """
WITH base_encounters AS (
    SELECT e.id, e.id_in_organization, e.continued_from_encounter_id, e.class
    FROM encounter e
    WHERE e.managing_organization = %(org)s
      AND {date_filter}
      AND e.class = %(class)s
),
combined AS (
    SELECT id_in_organization, class FROM base_encounters

    UNION

    SELECT e.id_in_organization, e.class
    FROM encounter e
    JOIN base_encounters b ON e.id = b.continued_from_encounter_id

    UNION

    SELECT e.id_in_organization, e.class
    FROM encounter e
    JOIN base_encounters b ON e.attached_to_encounter_id = b.id
)
SELECT id_in_organization
FROM combined
ORDER BY
    CASE class
        WHEN 'outpatient' THEN 1
        WHEN 'emergency'  THEN 2
        WHEN 'inpatient'  THEN 3
        ELSE 4
    END,
    id_in_organization
"""


def build_query(mode: str) -> str:
    if mode not in DATE_FILTERS:
        raise ValueError(f"mode harus salah satu dari {list(DATE_FILTERS)}")
    return QUERY.replace("{date_filter}", DATE_FILTERS[mode])


def parse_date(value: str | date) -> date:
    if isinstance(value, date):
        return value
    return datetime.strptime(value, "%Y-%m-%d").date()


def today_jakarta() -> date:
    return datetime.now(ZoneInfo("Asia/Jakarta")).date()


def connect() -> psycopg.Connection:
    return psycopg.connect(
        host=os.getenv("DB_HOST", "localhost"),
        port=int(os.getenv("DB_PORT", "5432")),
        user=os.getenv("DB_USER"),
        password=os.getenv("DB_PASSWORD"),
        dbname=os.getenv("DB_NAME"),
        # Samakan dengan server (database UTC) agar hasil tidak bergantung zona klien.
        options="-c TimeZone=UTC",
    )


def fetch_encounter_ids(
    target_date: str | date,
    organization: str | None = None,
    encounter_class: str = "inpatient",
    mode: str = "prefix",
    prefix: str = DEFAULT_PREFIX,
) -> list[str]:
    org = organization or os.getenv("MANAGING_ORGANIZATION")
    if not org:
        raise ValueError("MANAGING_ORGANIZATION belum diset (env atau argumen --org)")
    d = parse_date(target_date)
    params = {
        "org": org,
        "date": d,
        "class": encounter_class,
        "pattern": f"{prefix}{d.strftime('%y%m%d')}-%",
    }
    with connect() as conn, conn.cursor() as cur:
        cur.execute(build_query(mode), params)
        return [row[0] for row in cur.fetchall()]


def export_encounter_csv(
    target_date: str | date,
    output_dir: Path | str = DEFAULT_OUTPUT_DIR,
    organization: str | None = None,
    encounter_class: str = "inpatient",
    mode: str = "prefix",
    prefix: str = DEFAULT_PREFIX,
) -> Path:
    d = parse_date(target_date)
    ids = fetch_encounter_ids(d, organization, encounter_class, mode, prefix)
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    path = out / f"encounter_{d.isoformat()}.csv"
    with path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f, lineterminator="\n")
        writer.writerow(["encounter_id"])
        writer.writerows([i] for i in ids)
    return path


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Export encounter_id per tanggal ke CSV.")
    p.add_argument(
        "--date",
        help="Tanggal YYYY-MM-DD, zona Asia/Jakarta (default: hari ini)",
    )
    p.add_argument("--org", help="managing_organization (default: env MANAGING_ORGANIZATION)")
    p.add_argument("--out", default=str(DEFAULT_OUTPUT_DIR), help="Folder output (default: data/rsefarina)")
    p.add_argument("--class", dest="cls", default="inpatient", help="Class encounter dasar (default: inpatient)")
    p.add_argument(
        "--mode",
        choices=list(DATE_FILTERS),
        default="prefix",
        help="prefix: cocokkan id REG/IP/YYMMDD-%% (default); period: pakai period_start",
    )
    p.add_argument("--prefix", default=DEFAULT_PREFIX, help=f"Prefix id untuk mode prefix (default: {DEFAULT_PREFIX})")
    args = p.parse_args(argv)
    try:
        path = export_encounter_csv(
            args.date or today_jakarta(), args.out, args.org, args.cls, args.mode, args.prefix
        )
    except Exception as exc:  # noqa: BLE001
        print(f"Gagal: {exc}", file=sys.stderr)
        return 1
    print(f"Tersimpan: {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

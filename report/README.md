# Report INA-CBG

Laporan penagihan (rawat inap, rawat jalan & IGD) per organisasi. Hanya query baca ke DB.

## Setup
```
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env   # isi DATABASE_URL
```

## Pakai
```
python report.py --orgid <ORG_ID> --period_start 2026-09-01 [--period_end 2026-11-30] [--output path] [--format md|txt|csv|all]
```
`--period_end` kosong = hari ini. Default `--format all` = `.md` + `.txt` + `.csv` (CSV satu file, tiap bagian dipisah baris kosong, UTF-8 BOM agar terbuka rapi di Excel). Disimpan di `output/`.

Org: RSST `38c789cc-2564-4f39-88ee-1f855b44d99c`, RSAB `12dd43d5-82f4-4fc5-a982-ee87d665f0dc`.

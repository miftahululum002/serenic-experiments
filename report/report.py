#!/usr/bin/env python3
"""Laporan penagihan INA-CBG (rawat inap, rawat jalan & IGD) per organisasi.

Contoh:
  python report.py --orgid 38c789cc-2564-4f39-88ee-1f855b44d99c --period_start 2026-09-01
  python report.py --orgid <id> --period_start 2026-09-01 --period_end 2026-11-30
Jika --period_end kosong, dipakai tanggal hari ini. Koneksi DB dari DATABASE_URL di .env.
"""
import argparse
import csv
import os
import sys
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

import psycopg
from dotenv import load_dotenv

HERE = Path(__file__).resolve().parent

PREP = [
    """
create temp table b as
select e.id, e.class::text cls, to_char(e.period_start,'YYYY-MM') m, (e.period_end is not null) finished,
  coalesce(cb.t,0) tariff,
  nullif(mn.inacbgs_code,'') main_code, mn.claim_amount_rupiah main_claim, mn.inacbgs_description main_desc,
  nullif(pt.inacbgs_code,'') pot_code, pt.claim_amount_rupiah pot_claim, pt.inacbgs_description pot_desc
from encounter e
left join (select encounter_id, sum(total_net_price) t from custom_billing group by 1) cb on cb.encounter_id=e.id
left join lateral (select * from encounter_inacbgs_recommendation r where r.encounter_id=e.id and r.set_name='main' order by created_time desc limit 1) mn on true
left join lateral (select * from encounter_inacbgs_recommendation r where r.encounter_id=e.id and r.set_name='potential' order by created_time desc limit 1) pt on true
where e.managing_organization=%(org)s and e.deleted_time is null
  and e.period_start>=%(start)s and e.period_start<(%(end)s::date + 1)
  and e.class in ('inpatient','outpatient','emergency')
""",
    "update b set main_code=null where main_code ilike 'X-%%'",
    "update b set pot_code=null where pot_code ilike 'X-%%'",
    # g: rawat inap & IGD pakai set main, rawat jalan pakai set potential (main tidak tersedia)
    """
create temp table sev as
select *,
  case split_part(gcode,'-',4) when 'I' then 'Ringan' when 'II' then 'Sedang' when 'III' then 'Berat'
    when '0' then case when cls='emergency' then 'Tanpa tingkat (0)' end end gsev,
  case split_part(pot_code,'-',4) when 'I' then 'Ringan' when 'II' then 'Sedang' when 'III' then 'Berat'
    when '0' then case when cls='emergency' then 'Tanpa tingkat (0)' end end psev,
  case split_part(gcode,'-',4) when 'I' then 1 when 'II' then 2 when 'III' then 3 end glvl,
  case split_part(pot_code,'-',4) when 'I' then 1 when 'II' then 2 when 'III' then 3 end plvl
from (select b.*, case when cls in ('inpatient','emergency') then main_code else pot_code end gcode,
        case when cls in ('inpatient','emergency') then main_claim else pot_claim end gclaim,
        case when cls in ('inpatient','emergency') then main_desc else pot_desc end gdesc from b) x
""",
    """
create temp table sim as
select *, pot_claim-gclaim delta from sev
where cls='inpatient' and gcode is not null and pot_code is not null
""",
    """
create temp table sim_igd as
select *, pot_claim-gclaim delta from sev
where cls='emergency' and gcode is not null and pot_code is not null
""",
]

R = "FM999,999,999,999,999"
M = "FM999,999,999"

INPATIENT = [
    ("[1] Total episode rawat inap",
     "select count(*) total_episode, count(*) filter (where finished) sudah_pulang, count(*) filter (where not finished) masih_dirawat from sev where cls='inpatient'"),
    ("[2] Episode ter-grouping (jumlah & persentase)",
     "select count(*) total, count(*) filter (where gcode is not null) tergrouping, round(100.0*count(*) filter (where gcode is not null)/nullif(count(*),0),2) persen from sev where cls='inpatient'"),
    ("[3] Total nilai klaim INA-CBG episode ter-grouping (Rupiah)",
     f"select to_char(sum(gclaim),'{R}') total_klaim_rp from sev where cls='inpatient' and gcode is not null"),
    ("[4] Tarif RS vs klaim INA-CBG per bulan (ter-grouping & tarif RS > 0)",
     f"select coalesce(m,'TOTAL') bulan, count(*) episode, to_char(sum(tariff),'{R}') tarif_rs, to_char(sum(gclaim),'{R}') klaim_inacbg, to_char(sum(gclaim)-sum(tariff),'{R}') selisih_klaim_minus_tarif, count(*) filter (where gclaim<tariff) klaim_dibawah_tarif, round(100.0*count(*) filter (where gclaim<tariff)/nullif(count(*),0),2) persen_dibawah_tarif from sev where cls='inpatient' and gcode is not null and tariff>0 group by rollup(m) order by grouping(m), m"),
    ("[5] Klaim di bawah / di atas tarif RS (ter-grouping & tarif RS > 0)",
     "select count(*) total, count(*) filter (where gclaim<tariff) klaim_dibawah_tarif, round(100.0*count(*) filter (where gclaim<tariff)/nullif(count(*),0),2) persen_bawah, count(*) filter (where gclaim>tariff) klaim_diatas_tarif, round(100.0*count(*) filter (where gclaim>tariff)/nullif(count(*),0),2) persen_atas, count(*) filter (where gclaim=tariff) sama from sev where cls='inpatient' and gcode is not null and tariff>0"),
    ("[6] Episode belum ter-grouping",
     f"select count(*) jumlah, to_char(coalesce(sum(tariff),0),'{R}') total_tarif_rs, count(*) filter (where finished) sudah_pulang, count(*) filter (where not finished) masih_dirawat from sev where cls='inpatient' and gcode is null"),
    ("[7] Komposisi tingkat keparahan (ter-grouping)",
     "select coalesce(gsev,'Tidak diketahui') keparahan, count(*) episode, round((100.0*count(*)/sum(count(*)) over ())::numeric,2) persen from sev where cls='inpatient' and gcode is not null group by 1 order by 1"),
    ("[8] Simulasi usulan koding AI (set potential) vs koding awal (set main) - hanya episode yang punya keduanya",
     f"select (select count(*) from sim) episode_dibandingkan, count(*) kasus_berubah, round(100.0*count(*)/nullif((select count(*) from sim),0),2) persen_berubah, count(*) filter (where delta>0) kasus_naik_klaim, count(*) filter (where delta<0) kasus_turun_klaim, to_char(sum(delta),'{R}') total_potensi_tambahan_netto, to_char(sum(delta) filter (where delta>0),'{R}') total_tambahan_kasus_naik, to_char(round((percentile_cont(0.5) within group (order by delta))::numeric),'{M}') median_tambahan_per_kasus, count(*) filter (where plvl>glvl) kasus_naik_min_1_keparahan from sim where pot_code<>gcode"),
    ("    Sebaran tambahan per tingkat keparahan usulan AI (untuk grafik \"Potensi tambahan\")",
     f"select coalesce(psev,'Tidak diketahui') keparahan_ai, count(*) kasus, to_char(sum(delta),'{R}') tambahan_rp, to_char(round((percentile_cont(0.5) within group (order by delta))::numeric),'{M}') median_rp from sim where pot_code<>gcode group by 1 order by 1"),
    ("    Transisi keparahan (awal -> AI), kasus berubah",
     f"select coalesce(gsev,'-') awal, coalesce(psev,'-') ai, count(*) kasus, to_char(sum(delta),'{R}') tambahan_rp from sim where pot_code<>gcode group by 1,2 order by 1,2"),
    ("[9] 10 kelompok INA-CBG terbanyak pada simulasi AI (set potential) beserta keparahan",
     "select split_part(pot_code,'-',1)||'-'||split_part(pot_code,'-',2)||'-'||split_part(pot_code,'-',3) kelompok, max(pot_desc) deskripsi, coalesce(psev,'-') keparahan, count(*) kasus from sev where cls='inpatient' and pot_code is not null group by 1,3 order by kasus desc limit 10"),
]

OUTPATIENT = [
    ("[1] Total kunjungan rawat jalan",
     "select count(*) total_kunjungan, count(*) filter (where finished) selesai, count(*) filter (where not finished) belum_selesai from sev where cls='outpatient'"),
    ("[2] Kunjungan ter-grouping",
     "select count(*) total, count(*) filter (where gcode is not null) tergrouping, round(100.0*count(*) filter (where gcode is not null)/nullif(count(*),0),2) persen from sev where cls='outpatient'"),
    ("[3] Total nilai klaim INA-CBG (Rupiah)",
     f"select to_char(sum(gclaim),'{R}') total_klaim_rp from sev where cls='outpatient' and gcode is not null"),
    ("[4] Tarif RS vs klaim INA-CBG per bulan (ter-grouping & tarif RS > 0)",
     f"select coalesce(m,'TOTAL') bulan, count(*) kunjungan, to_char(sum(tariff),'{R}') tarif_rs, to_char(sum(gclaim),'{R}') klaim_inacbg, to_char(sum(gclaim)-sum(tariff),'{R}') selisih_klaim_minus_tarif, count(*) filter (where gclaim<tariff) klaim_dibawah_tarif, round(100.0*count(*) filter (where gclaim<tariff)/nullif(count(*),0),2) persen_dibawah_tarif from sev where cls='outpatient' and gcode is not null and tariff>0 group by rollup(m) order by grouping(m), m"),
    ("[5] Kunjungan klaim di bawah tarif RS + rata-rata (ter-grouping & tarif RS > 0)",
     f"select count(*) total, count(*) filter (where gclaim<tariff) klaim_dibawah_tarif, round(100.0*count(*) filter (where gclaim<tariff)/nullif(count(*),0),2) persen_bawah, to_char(round(avg(gclaim) filter (where gclaim<tariff)::numeric),'{M}') rata_klaim_kasus_bawah, to_char(round(avg(tariff) filter (where gclaim<tariff)::numeric),'{M}') rata_tarif_kasus_bawah, to_char(round(avg(gclaim)::numeric),'{M}') rata_klaim_semua, to_char(round(avg(tariff)::numeric),'{M}') rata_tarif_semua from sev where cls='outpatient' and gcode is not null and tariff>0"),
    ("[6] Kunjungan belum ter-grouping",
     f"select count(*) jumlah, to_char(coalesce(sum(tariff),0),'{R}') total_tarif_rs, count(*) filter (where finished) sudah_selesai_dilayani, count(*) filter (where not finished) belum_selesai from sev where cls='outpatient' and gcode is null"),
    ("[7] Kelompok INA-CBG terbanyak (10 teratas) + porsi",
     f"select gcode kode_inacbg, max(gdesc) deskripsi, count(*) kunjungan, round((100.0*count(*)/sum(count(*)) over ())::numeric,2) persen_kunjungan, to_char(sum(gclaim),'{R}') nilai_klaim_rp, round((100.0*sum(gclaim)/nullif(sum(sum(gclaim)) over (),0))::numeric,2) persen_klaim from sev where cls='outpatient' and gcode is not null group by 1 order by 3 desc limit 10"),
    ("[8] Kelengkapan grouping per bulan",
     "select m bulan, count(*) kunjungan, count(*) filter (where gcode is not null) tergrouping, round(100.0*count(*) filter (where gcode is not null)/nullif(count(*),0),2) persen from sev where cls='outpatient' group by 1 order by 1"),
]

# IGD: susunan sama dengan rawat inap (ada set main & potential), sumber datanya kelas emergency
EMERGENCY = [
    (t.replace("rawat inap", "IGD"),
     q.replace("cls='inpatient'", "cls='emergency'").replace("from sim", "from sim_igd"))
    for t, q in INPATIENT
]


def fmt(v):
    if v is None:
        return "-"
    if isinstance(v, (Decimal, float)):
        return f"{v:.2f}"
    return str(v)


def table(cols, rows):
    data = [[fmt(v) for v in r] for r in rows]
    w = [max(len(c), *(len(r[i]) for r in data)) if data else len(c) for i, c in enumerate(cols)]
    line = lambda cells: " | ".join(c.ljust(w[i]) if i == 0 or not c.replace(",", "").replace(".", "").replace("-", "").isdigit() else c.rjust(w[i]) for i, c in enumerate(cells))
    out = [line(cols), "-+-".join("-" * x for x in w)]
    out += [line(r) for r in data]
    out.append(f"({len(data)} baris)")
    return "\n".join(out)


def run_section(cur, params, title, sql):
    cur.execute(sql, params)
    cols = [d.name for d in cur.description]
    return title, cols, cur.fetchall()


def render_txt(sec):
    title, cols, rows = sec
    return f"{title}\n{table(cols, rows)}\n"


def render_md(sec):
    title, cols, rows = sec
    head = "### " + title.strip()
    if not rows:
        return f"{head}\n\n_Tidak ada data._\n"
    num = lambda c: c.replace(",", "").replace(".", "").replace("-", "").isdigit()
    data = [[fmt(v).replace("|", "\\|") for v in r] for r in rows]
    aligns = ["---:" if all(num(r[i]) for r in data) else "---" for i in range(len(cols))]
    lines = ["| " + " | ".join(cols) + " |", "| " + " | ".join(aligns) + " |"]
    lines += ["| " + " | ".join(r) + " |" for r in data]
    return head + "\n\n" + "\n".join(lines) + "\n"


def parse_date(s):
    try:
        return datetime.strptime(s, "%Y-%m-%d").date()
    except ValueError:
        raise argparse.ArgumentTypeError(f"format tanggal harus YYYY-MM-DD: {s}")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--orgid", required=True, help="ID organisasi (managing_organization)")
    ap.add_argument("--period_start", required=True, type=parse_date, help="YYYY-MM-DD (inklusif)")
    ap.add_argument("--period_end", type=parse_date, default=None, help="YYYY-MM-DD (inklusif); default hari ini")
    ap.add_argument("--output", default=None, help="path file tanpa/dengan ekstensi; default output/laporan-<org>-<start>_<end>")
    ap.add_argument("--format", choices=["md", "txt", "csv", "all"], default="all", help="format keluaran (default all = md + txt + csv)")
    a = ap.parse_args()

    end = a.period_end or date.today()
    if end < a.period_start:
        sys.exit("period_end tidak boleh lebih kecil dari period_start")

    load_dotenv(HERE / ".env")
    url = os.environ.get("DATABASE_URL")
    if not url:
        sys.exit("DATABASE_URL belum diset di .env")

    params = {"org": a.orgid, "start": a.period_start, "end": end}
    conn = psycopg.connect(url, autocommit=True)
    cur = conn.cursor()
    cur.execute("select display_name from organization where id=%s", (a.orgid,))
    row = cur.fetchone()
    if not row:
        sys.exit(f"organisasi {a.orgid} tidak ditemukan")
    org_name = row[0] or a.orgid

    for s in PREP:
        cur.execute(s, params)

    inp = [run_section(cur, params, t, q) for t, q in INPATIENT]
    outp = [run_section(cur, params, t, q) for t, q in OUTPATIENT]
    igd = [run_section(cur, params, t, q) for t, q in EMERGENCY]
    ai_na = ("[9] Peluang koding AI rawat jalan",
             "Tidak dapat dihitung: rawat jalan tidak punya koding awal (set main) sebagai pembanding.")
    notes = [
        'Grouping rawat inap & IGD = set "main" (koding awal); simulasi AI = set "potential".',
        'Kode INA-CBG berawalan "X-" (mis. X-0-97-X FAILED) dianggap BELUM ter-grouping (main maupun potential).',
        "Tarif RS = sum custom_billing.total_net_price per encounter (EMR versi 2). Perbandingan tarif vs klaim hanya untuk yang ter-grouping dan tarif > 0.",
        '"Sudah pulang/selesai" = period_end terisi. Episode deleted tidak diikutkan.',
        'Keparahan dari segmen ke-4 kode INA-CBG (I=Ringan, II=Sedang, III=Berat); "Tanpa tingkat (0)" = kode IGD berakhiran 0; "Tidak diketahui" = selain itu.',
        "Total potensi tambahan = netto (termasuk kasus yang klaimnya turun); kasus naik saja ditampilkan terpisah.",
    ]
    jp_note = 'Rawat jalan hanya punya set "potential"; dipakai sebagai grouping.'
    sub = f"Periode (period_start): {a.period_start} s/d {end} | Dibuat: {datetime.now():%Y-%m-%d %H:%M}"

    txt = "\n".join(
        [f"LAPORAN PENAGIHAN {org_name} ({a.orgid})", sub, "", "===== A. RAWAT INAP =====", ""]
        + [render_txt(x) for x in inp]
        + ["===== B. RAWAT JALAN =====", f"({jp_note})", ""]
        + [render_txt(x) for x in outp]
        + [f"{ai_na[0]}\n{ai_na[1]}\n", "===== C. IGD =====", ""]
        + [render_txt(x) for x in igd]
        + ["CATATAN METODE"] + [f"- {n}" for n in notes]
    ) + "\n"
    md = "\n".join(
        [f"# Laporan Penagihan {org_name}", "", f"- Organisasi: `{a.orgid}`", f"- {sub}", "", "## A. Rawat Inap", ""]
        + [render_md(x) for x in inp]
        + ["## B. Rawat Jalan", "", f"_{jp_note}_", ""]
        + [render_md(x) for x in outp]
        + [f"### {ai_na[0]}\n\n{ai_na[1]}\n", "## C. IGD", ""]
        + [render_md(x) for x in igd]
        + ["## Catatan Metode", ""] + [f"- {n}" for n in notes]
    ) + "\n"

    safe = "".join(c if c.isalnum() else "-" for c in org_name).strip("-").lower()
    base = Path(a.output).with_suffix("") if a.output else HERE / "output" / f"laporan-{safe}-{a.period_start}_{end}"
    base.parent.mkdir(parents=True, exist_ok=True)
    saved = []
    fm = a.format
    if fm in ("md", "all"):
        base.with_suffix(".md").write_text(md, encoding="utf-8")
        saved.append(base.with_suffix(".md"))
    if fm in ("txt", "all"):
        base.with_suffix(".txt").write_text(txt, encoding="utf-8")
        saved.append(base.with_suffix(".txt"))
    if fm in ("csv", "all"):
        p = base.with_suffix(".csv")
        with p.open("w", encoding="utf-8-sig", newline="") as f:
            w = csv.writer(f)
            w.writerow([f"Laporan Penagihan {org_name}", a.orgid, f"{a.period_start} s/d {end}"])
            for label, secs in (("RAWAT INAP", inp), ("RAWAT JALAN", outp)):
                for title, cols, rows in secs:
                    w.writerow([])
                    w.writerow([f"{label} - {title.strip()}"])
                    w.writerow(cols)
                    for r in rows:
                        w.writerow([fmt(v) for v in r])
            w.writerow([])
            w.writerow([f"RAWAT JALAN - {ai_na[0]}"])
            w.writerow([ai_na[1]])
            for title, cols, rows in igd:
                w.writerow([])
                w.writerow([f"IGD - {title.strip()}"])
                w.writerow(cols)
                for r in rows:
                    w.writerow([fmt(v) for v in r])
        saved.append(p)
    print(md if fm in ("md", "all") else txt)
    for p in saved:
        print(f"Tersimpan: {p}")


if __name__ == "__main__":
    main()

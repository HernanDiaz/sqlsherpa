"""Base de datos sintética `synth`: logística de una empresa ficticia.

Sirve para medir con un esquema que el modelo no puede conocer (BIRD es
público). Imita una base heredada: nombres abreviados, códigos que se explican
en tablas de referencia, joins sin declarar, una columna con mayúsculas y
tablas de distracción (copia antigua de envíos, auditoría, KPIs diarios).

    python -m bench.synth.generate

Los datos son deterministas (semilla fija). Vuelve a crear la base desde cero.
"""
import random
from datetime import date, timedelta

import psycopg

from ..config import dsn, load_env
from ..setup_db import _ensure_database, _grant_read_only

SEED = 20261223
START, END = date(2022, 1, 1), date(2024, 12, 31)
SPAN = (END - START).days

SCHEMA = """
CREATE TABLE rgn (rgn_cd text PRIMARY KEY, rgn_nm text NOT NULL);
CREATE TABLE geo_city (city_id int PRIMARY KEY, city_nm text, rgn_cd text, pop int);
CREATE TABLE site_mst (site_id int PRIMARY KEY, site_cd text UNIQUE, site_nm text, city_id int,
    site_typ text, opened_on date, sq_m int);
CREATE TABLE cust (cust_no int PRIMARY KEY, cust_nm text, segment_cd text, city_id int,
    created_dt date, credit_lim numeric(12,2), "IsActive" boolean);
CREATE TABLE cust_contact (contact_id int PRIMARY KEY, cust_no int, email text, phone text, is_primary boolean);
CREATE TABLE itm_cat (cat_id int PRIMARY KEY, cat_nm text, parent_cat_id int);
CREATE TABLE itm (itm_id int PRIMARY KEY, sku text UNIQUE, itm_desc text, cat_id int REFERENCES itm_cat,
    unit_wt_kg numeric(8,2), list_px numeric(10,2), discontinued_flg char(1));
CREATE TABLE supp (supp_id int PRIMARY KEY, supp_nm text, country_iso char(2));
CREATE TABLE itm_supp (itm_id int, supp_id int, lead_days int, cost_px numeric(10,2), PRIMARY KEY (itm_id, supp_id));
CREATE TABLE stk_lvl (site_id int, itm_id int, qty_on_hand int, reorder_pt int, last_cnt_dt date,
    PRIMARY KEY (site_id, itm_id));
CREATE TABLE carrier (carrier_cd text PRIMARY KEY, carrier_nm text, is_internal boolean);
CREATE TABLE shp_stat (stat_cd text PRIMARY KEY, stat_desc text);
CREATE TABLE role_ref (role_cd text PRIMARY KEY, role_title text);
CREATE TABLE emp (emp_id int PRIMARY KEY, first_nm text, last_nm text, site_id int REFERENCES site_mst,
    role_cd text, hire_dt date, term_dt date, mgr_emp_id int, salary numeric(10,2));
CREATE TABLE veh (veh_id int PRIMARY KEY, plate_no text UNIQUE, veh_type text, home_site_id int,
    acq_dt date, odometer_km int);
CREATE TABLE shp_hdr (shp_id int PRIMARY KEY, cust_no int, orig_site_id int, ord_dt date, ship_dt date,
    dlv_dt date, stat_cd text, carrier_cd text, veh_id int);
CREATE TABLE shp_ln (shp_id int REFERENCES shp_hdr, ln_no int, itm_id int, qty int, unit_px numeric(10,2),
    disc_pct numeric(5,2), PRIMARY KEY (shp_id, ln_no));
CREATE TABLE shp_hdr_bak_2023 (shp_id int, cust_no int, orig_site_id int, ord_dt date, ship_dt date,
    dlv_dt date, stat_cd text, carrier_cd text, veh_id int);
CREATE TABLE promo (promo_cd text PRIMARY KEY, promo_desc text, disc_pct numeric(5,2), start_dt date, end_dt date);
CREATE TABLE shp_promo (shp_id int, promo_cd text);
CREATE TABLE rsn_ref (reason_cd text PRIMARY KEY, reason_txt text);
CREATE TABLE returns_rma (rma_no text PRIMARY KEY, shp_id int, itm_id int, qty int, reason_cd text, rma_dt date);
CREATE TABLE cust_feedback (fb_id int PRIMARY KEY, shp_id int, score smallint, comment_txt text, fb_dt date);
CREATE TABLE inv (inv_no text PRIMARY KEY, shp_id int, cust_no int, inv_dt date, due_dt date,
    amt_net numeric(12,2), tax_amt numeric(12,2), cur_cd char(3));
CREATE TABLE pmt (pmt_id int PRIMARY KEY, inv_no text, pmt_dt date, amt numeric(12,2), method_cd text);
CREATE TABLE fx_rate (cur_cd char(3), rate_dt date, rate_to_eur numeric(10,6), PRIMARY KEY (cur_cd, rate_dt));
CREATE TABLE shift_log (emp_id int, shift_dt date, hrs_worked numeric(4,1), overtime_hrs numeric(4,1));
CREATE TABLE maint_evt (evt_id int PRIMARY KEY, veh_id int, evt_dt date, maint_typ text, cost_eur numeric(10,2),
    vendor_nm text);
CREATE TABLE driver_asgn (veh_id int, emp_id int, from_dt date, to_dt date);
CREATE TABLE site_kpi_daily (site_id int, kpi_dt date, picks int, pick_errors int);
CREATE TABLE audit_trail (id bigint PRIMARY KEY, tbl_nm text, rec_key text, action text, ts timestamp, usr text);
CREATE TABLE cfg_param (param_key text PRIMARY KEY, param_val text);
"""

REGIONS = [("NRT", "North"), ("STH", "South"), ("EST", "East"), ("WST", "West"), ("CTR", "Central")]
CITY_PARTS = ["Bel", "Cor", "Dun", "Esk", "Fal", "Gor", "Hal", "Ist", "Jor", "Kel", "Lun", "Mar", "Nor",
              "Ost", "Pel", "Quin", "Ros", "Sal", "Tor", "Ulm", "Vas", "Wey", "Yar", "Zen"]
CITY_ENDS = ["ford", "mouth", "haven", "dale", "bury", "wick", "stead", "holm"]
FIRST = ["Ana", "Bruno", "Carla", "Dario", "Elena", "Felix", "Greta", "Hugo", "Irene", "Jonas", "Klara",
         "Lucas", "Marta", "Nico", "Olga", "Pablo", "Quinn", "Rosa", "Sven", "Tania", "Ugo", "Vera",
         "Walt", "Ximena", "Yusuf", "Zoe"]
LAST = ["Abara", "Brandt", "Castell", "Dorsey", "Eklund", "Ferro", "Galvan", "Holt", "Ibarra", "Jansen",
        "Kowal", "Lindqvist", "Moreau", "Novak", "Okafor", "Petrov", "Quiroga", "Rinaldi", "Sato",
        "Tamm", "Urquhart", "Vidal", "Weiss", "Yilmaz", "Zamora"]
CATS = [(1, "Packaging", None), (2, "Electronics", None), (3, "Furniture", None), (4, "Food & Beverage", None),
        (5, "Tools", None), (6, "Boxes", 1), (7, "Tape & Film", 1), (8, "Cables", 2), (9, "Sensors", 2),
        (10, "Office Chairs", 3), (11, "Shelving", 3), (12, "Snacks", 4), (13, "Beverages", 4),
        (14, "Hand Tools", 5), (15, "Power Tools", 5)]
NOUNS = {6: ["carton", "crate", "mailer box"], 7: ["stretch film", "packing tape", "bubble wrap"],
         8: ["USB-C cable", "HDMI cable", "power cord"], 9: ["temperature sensor", "motion sensor", "RFID tag"],
         10: ["task chair", "stool", "ergonomic chair"], 11: ["steel shelf", "pallet rack", "wall shelf"],
         12: ["granola bar", "trail mix", "rice crackers"], 13: ["sparkling water", "cold brew", "orange juice"],
         14: ["wrench set", "screwdriver kit", "utility knife"], 15: ["cordless drill", "angle grinder", "heat gun"]}
ADJ = ["Basic", "Pro", "Eco", "Heavy-duty", "Compact", "Premium", "Standard", "Mini"]
STATUSES = [("NEW", "New"), ("PCK", "Picking"), ("TRN", "In transit"), ("DLV", "Delivered"),
            ("RTN", "Returned"), ("CNX", "Cancelled")]
CARRIERS = [("NVX", "Norvane Express", True), ("SWF", "Swiftline Freight", False),
            ("PLR", "Polaris Parcel", False), ("KTR", "Kestrel Transport", False)]
ROLES = [("DRV", "Driver"), ("PCK", "Picker"), ("SUP", "Shift Supervisor"), ("MGR", "Site Manager"),
         ("CLK", "Clerk"), ("MEC", "Mechanic")]
REASONS = [("DMG", "Damaged in transit"), ("WRG", "Wrong item shipped"), ("LATE", "Arrived too late"),
           ("NND", "No longer needed"), ("DEF", "Defective")]
SEGMENTS = ["RET", "WHL", "GOV", "ONL"]
SUPPLIERS = ["Arkwell", "Brightmoor", "Caldera", "Dovetail", "Emberline", "Foxglove", "Granite Peak",
             "Harbor & Finch", "Ironbark", "Juniper", "Kittering", "Lodestar", "Marigold", "Northwind",
             "Oakhurst", "Pinecrest", "Quarry Lane", "Redfern", "Silverline", "Thornbury"]
COUNTRIES = ["DE", "PL", "CN", "VN", "US", "ES", "IT", "TR", "MX", "IN"]


def day(rng: random.Random, lo: date = START, hi: date = END) -> date:
    return lo + timedelta(days=rng.randint(0, (hi - lo).days))


def build(rng: random.Random) -> dict[str, list[tuple]]:
    t: dict[str, list[tuple]] = {}
    t["rgn"] = REGIONS
    cities, used = [], set()
    while len(cities) < 60:
        name = rng.choice(CITY_PARTS) + rng.choice(CITY_ENDS)
        if name not in used:
            used.add(name)
            cities.append((len(cities) + 1, name, REGIONS[len(cities) % 5][0], rng.randint(8_000, 900_000)))
    t["geo_city"] = cities

    sites = []
    for i in range(1, 41):
        typ = "WH" if i <= 12 else ("HUB" if i <= 22 else "STORE")
        city = rng.choice(cities)
        sites.append((i, f"{typ[0]}{i:03d}", f"{city[1]} {dict(WH='Warehouse', HUB='Hub', STORE='Store')[typ]}",
                      city[0], typ, day(rng, date(2005, 1, 1), date(2022, 6, 1)),
                      rng.randint(2_000, 40_000) if typ == "WH" else rng.randint(300, 4_000)))
    t["site_mst"] = sites

    custs = []
    for i in range(1, 6001):
        name = f"{rng.choice(LAST)} {rng.choice(['Trading', 'Retail', 'Supplies', 'Group', 'Logistics', 'Market', 'Services', 'Foods'])}"
        seg = rng.choices(SEGMENTS, weights=[45, 25, 8, 22])[0]
        custs.append((10000 + i, f"{name} {i}", seg, rng.choice(cities)[0], day(rng, date(2018, 1, 1), END),
                      rng.choice([5000, 10000, 25000, 50000, 100000]), rng.random() > 0.12))
    t["cust"] = custs
    t["cust_contact"] = []
    cid = 1
    for c in custs:
        for k in range(rng.choice([1, 1, 2, 3])):
            t["cust_contact"].append((cid, c[0], f"contact{cid}@{c[1].split()[0].lower()}.example",
                                      f"+00 {rng.randint(100, 999)} {rng.randint(100000, 999999)}", k == 0))
            cid += 1

    t["itm_cat"] = CATS
    items = []
    for i in range(1, 1201):
        cat = rng.randint(6, 15)
        desc = f"{rng.choice(ADJ)} {rng.choice(NOUNS[cat])}"
        items.append((i, f"SKU-{cat:02d}-{i:05d}", desc, cat, round(rng.uniform(0.05, 40), 2),
                      round(rng.uniform(1.5, 900), 2), "Y" if rng.random() < 0.08 else "N"))
    t["itm"] = items
    t["supp"] = [(i + 1, n, COUNTRIES[i % len(COUNTRIES)]) for i, n in enumerate(SUPPLIERS)]
    t["itm_supp"] = []
    for it in items:
        for s in rng.sample(range(1, 21), rng.choice([1, 1, 2, 3])):
            t["itm_supp"].append((it[0], s, rng.randint(2, 60), round(float(it[5]) * rng.uniform(0.4, 0.8), 2)))
    t["stk_lvl"] = []
    for s in sites:
        n = 400 if s[4] == "WH" else (150 if s[4] == "HUB" else 60)
        for it in rng.sample(items, n):
            t["stk_lvl"].append((s[0], it[0], rng.randint(0, 2000), rng.choice([20, 50, 100, 200]),
                                 day(rng, date(2024, 6, 1), END)))

    t["carrier"] = CARRIERS
    t["shp_stat"] = STATUSES
    t["role_ref"] = ROLES
    emps = []
    for i in range(1, 901):
        site = rng.choice(sites)
        role = rng.choices([r[0] for r in ROLES], weights=[30, 35, 10, 4, 15, 6])[0]
        hire = day(rng, date(2012, 1, 1), date(2024, 6, 30))
        term = day(rng, hire + timedelta(days=30), END) if rng.random() < 0.18 else None
        base = dict(DRV=31000, PCK=27000, SUP=39000, MGR=58000, CLK=30000, MEC=36000)[role]
        emps.append([i, rng.choice(FIRST), rng.choice(LAST), site[0], role, hire, term, None,
                     round(base * rng.uniform(0.85, 1.35), -1)])
    managers = {}
    for e in emps:
        if e[4] == "MGR":
            managers.setdefault(e[3], e[0])
    for e in emps:
        if e[4] != "MGR" and e[3] in managers:
            e[7] = managers[e[3]]
    t["emp"] = [tuple(e) for e in emps]
    drivers = [e for e in emps if e[4] == "DRV"]

    vehs = []
    for i in range(1, 221):
        vt = rng.choices(["VAN", "TRK", "BIKE"], weights=[55, 35, 10])[0]
        vehs.append((i, f"NV-{rng.randint(1000, 9999)}-{chr(65 + i % 26)}{chr(65 + (i * 7) % 26)}", vt,
                     rng.choice(sites[:22])[0], day(rng, date(2015, 1, 1), date(2024, 1, 1)),
                     rng.randint(5_000, 480_000) if vt != "BIKE" else rng.randint(500, 20_000)))
    t["veh"] = vehs
    t["driver_asgn"] = []
    for v in vehs:
        d0 = v[4]
        for _ in range(rng.choice([1, 2, 3])):
            d1 = d0 + timedelta(days=rng.randint(120, 900))
            t["driver_asgn"].append((v[0], rng.choice(drivers)[0], d0, d1 if d1 < END else None))
            if d1 >= END:
                break
            d0 = d1 + timedelta(days=1)

    shps, lines, invs, pmts, promos_used, rmas, fbs = [], [], [], [], [], [], []
    t["promo"] = [("SPRING22", "Spring sale 2022", 10, date(2022, 3, 1), date(2022, 4, 30)),
                  ("BLKFRI22", "Black Friday 2022", 25, date(2022, 11, 20), date(2022, 11, 30)),
                  ("NEWCUST", "New customer welcome", 5, date(2022, 1, 1), date(2024, 12, 31)),
                  ("SUMMER23", "Summer clearance 2023", 15, date(2023, 6, 15), date(2023, 8, 31)),
                  ("BLKFRI23", "Black Friday 2023", 25, date(2023, 11, 20), date(2023, 11, 30)),
                  ("GOVQ4", "Public sector Q4 rebate", 8, date(2024, 10, 1), date(2024, 12, 31)),
                  ("BLKFRI24", "Black Friday 2024", 30, date(2024, 11, 20), date(2024, 11, 30))]
    rate = {"EUR": 1.0, "USD": 0.92, "GBP": 1.17, "PLN": 0.23}
    t["fx_rate"] = []
    d = START
    while d <= END:
        for cur, base in rate.items():
            if cur != "EUR":
                t["fx_rate"].append((cur, d, round(base * rng.uniform(0.95, 1.05), 6)))
        d += timedelta(days=7)
    pid, inv_n, rma_n, fb_n = 1, 1, 1, 1
    origin_sites = sites[:22]
    for sid in range(1, 70001):
        c = rng.choice(custs)
        o = day(rng)
        stat = rng.choices([s[0] for s in STATUSES], weights=[2, 2, 3, 82, 4, 7])[0]
        if o > END - timedelta(days=10):
            stat = rng.choice(["NEW", "PCK", "TRN"])
        ship = o + timedelta(days=rng.randint(0, 4)) if stat in ("TRN", "DLV", "RTN") else None
        dlv = ship + timedelta(days=rng.randint(1, 9)) if stat in ("DLV", "RTN") else None
        carrier = rng.choices([c_[0] for c_ in CARRIERS], weights=[40, 25, 20, 15])[0]
        veh = rng.choice(vehs)[0] if carrier == "NVX" and ship else None
        shps.append((sid, c[0], rng.choice(origin_sites)[0], o, ship, dlv, stat, carrier, veh))
        total = 0.0
        for ln in range(1, rng.choice([1, 1, 2, 2, 3, 4, 6]) + 1):
            it = rng.choice(items)
            q = rng.choice([1, 1, 2, 3, 5, 10, 20, 50])
            px = round(float(it[5]) * rng.uniform(0.9, 1.05), 2)
            disc = rng.choice([0, 0, 0, 0, 5, 10, 15])
            lines.append((sid, ln, it[0], q, px, disc))
            total += q * px * (1 - disc / 100)
            if stat == "RTN" and ln == 1:
                rmas.append((f"RMA-{rma_n:06d}", sid, it[0], max(1, q // 2), rng.choice(REASONS)[0],
                             dlv + timedelta(days=rng.randint(1, 20))))
                rma_n += 1
        for p in t["promo"]:
            if p[3] <= o <= p[4] and rng.random() < (0.5 if p[0] != "NEWCUST" else 0.03):
                if p[0] == "GOVQ4" and c[2] != "GOV":
                    continue
                promos_used.append((sid, p[0]))
        if stat in ("DLV", "RTN"):
            if rng.random() < 0.3:
                score = rng.choices([1, 2, 3, 4, 5], weights=[5, 8, 15, 35, 37] if stat == "DLV" else [40, 30, 15, 10, 5])[0]
                fbs.append((fb_n, sid, score, rng.choice(["", "fast", "late again", "box damaged", "great service", "ok"]),
                            dlv + timedelta(days=rng.randint(0, 15))))
                fb_n += 1
            cur = rng.choices(list(rate), weights=[70, 15, 10, 5])[0]
            net = round(total / rate[cur], 2)
            inv_no = f"INV-{inv_n:07d}"
            idt = dlv
            invs.append((inv_no, sid, c[0], idt, idt + timedelta(days=30), net, round(net * 0.2, 2), cur))
            inv_n += 1
            r = rng.random()
            if r < 0.8:
                pmts.append((pid, inv_no, idt + timedelta(days=rng.randint(0, 45)), round(net * 1.2, 2),
                             rng.choice(["CARD", "WIRE", "WIRE", "CHK"])))
                pid += 1
            elif r < 0.9:
                half = round(net * 0.6, 2)
                pmts.append((pid, inv_no, idt + timedelta(days=rng.randint(0, 20)), half, "WIRE"))
                pmts.append((pid + 1, inv_no, idt + timedelta(days=rng.randint(21, 60)),
                             round(net * 1.2 - half, 2), "WIRE"))
                pid += 2
    t["shp_hdr"], t["shp_ln"], t["inv"], t["pmt"] = shps, lines, invs, pmts
    t["shp_promo"], t["returns_rma"], t["cust_feedback"] = promos_used, rmas, fbs
    t["rsn_ref"] = REASONS
    # Copia antigua e incompleta: estados sin actualizar desde 2023.
    t["shp_hdr_bak_2023"] = [s[:6] + ("TRN" if s[6] == "DLV" and rng.random() < 0.2 else s[6],) + s[7:]
                             for s in shps if s[3] < date(2023, 1, 1) and rng.random() < 0.7]

    t["shift_log"] = []
    for e in emps:
        if e[4] in ("MGR",):
            continue
        d = max(e[5], date(2024, 1, 1))
        stop = e[6] or END
        while d <= stop and d <= END:
            if d.weekday() < 5 and rng.random() < 0.85:
                ot = rng.choice([0, 0, 0, 0, 0.5, 1, 2, 3])
                t["shift_log"].append((e[0], d, 8.0, ot))
            d += timedelta(days=1)
    t["maint_evt"] = []
    for i in range(1, 4001):
        v = rng.choice(vehs)
        typ = rng.choices(["OIL", "TIRE", "BRAKE", "INSPECTION", "ENGINE", "BODY"], weights=[30, 20, 15, 20, 5, 10])[0]
        cost = dict(OIL=120, TIRE=480, BRAKE=350, INSPECTION=90, ENGINE=2400, BODY=900)[typ] * rng.uniform(0.7, 1.6)
        t["maint_evt"].append((i, v[0], day(rng, max(v[4], START)), typ, round(cost, 2),
                               rng.choice(["AutoFix", "Garage Lund", "MetroMotors", "QuickLube", "TruckCare"])))
    t["site_kpi_daily"] = []
    d = date(2024, 1, 1)
    while d <= END:
        for s in sites[:22]:
            picks = rng.randint(200, 4000) if s[4] == "WH" else rng.randint(50, 800)
            t["site_kpi_daily"].append((s[0], d, picks, int(picks * rng.uniform(0, 0.02))))
        d += timedelta(days=1)
    t["audit_trail"] = []
    users = ["etl_job", "svc_billing", "jdoe", "mkraus", "admin"]
    for i in range(1, 150001):
        tbl = rng.choice(["shp_hdr", "inv", "cust", "itm", "pmt"])
        t["audit_trail"].append((i, tbl, str(rng.randint(1, 70000)), rng.choice(["INSERT", "UPDATE", "UPDATE", "DELETE"]),
                                 f"{day(rng)} {rng.randint(0, 23):02d}:{rng.randint(0, 59):02d}:00", rng.choice(users)))
    t["cfg_param"] = [("billing.terms_days", "30"), ("tax.default_rate", "0.20"), ("report.currency", "EUR"),
                      ("wms.version", "4.2.1"), ("fx.source", "ECB weekly")]
    return t


def main() -> None:
    load_env()
    _ensure_database("synth")
    data = build(random.Random(SEED))
    with psycopg.connect(dsn("synth", admin=True), autocommit=True) as conn:
        conn.execute("DROP SCHEMA public CASCADE; CREATE SCHEMA public;")
        conn.execute(SCHEMA)
        for table, rows in data.items():
            if not rows:
                continue
            with conn.cursor().copy(f"COPY {table} FROM STDIN") as cp:
                for r in rows:
                    cp.write_row(r)
            print(f"{table:18} {len(rows):>8}")
        conn.execute("ANALYZE")
    _grant_read_only("synth")
    print("Base 'synth' lista.")


if __name__ == "__main__":
    main()

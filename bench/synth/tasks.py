"""Tareas de la base sintética `synth`, con su consulta de referencia.

Las preguntas usan el lenguaje del negocio, no los nombres de las tablas, y
dicen qué columnas devolver para que no haya más de una interpretación. Se
escribieron antes de ejecutar ningún brazo sobre esta base y no se ajustan
mirando los resultados.

    python -m bench.synth.tasks     # valida y escribe bench/tasks/synth.jsonl y synth_b.jsonl
"""
import json
import re

import psycopg

from ..config import ROOT, dsn, load_env

OUT = ROOT / "bench" / "tasks" / "synth.jsonl"
OUT_B = ROOT / "bench" / "tasks" / "synth_b.jsonl"

# (dificultad, pregunta, pista, SQL de referencia)
TASKS = [
    # --- simples: una tabla, a veces un código ---
    ("simple", "How many customers belong to the government segment?", "",
     "SELECT count(*) FROM cust WHERE segment_cd = 'GOV'"),
    ("simple", "How many products are marked as discontinued?", "",
     "SELECT count(*) FROM itm WHERE discontinued_flg = 'Y'"),
    ("simple", "What is the list price of the product with SKU SKU-08-00345?", "",
     "SELECT list_px FROM itm WHERE sku = 'SKU-08-00345'"),
    ("simple", "How many vehicles of type truck does the fleet have?", "",
     "SELECT count(*) FROM veh WHERE veh_type = 'TRK'"),
    ("simple", "How many customers are currently inactive?", "",
     'SELECT count(*) FROM cust WHERE NOT "IsActive"'),
    ("simple", "What is the current odometer reading in km of the vehicle with plate NV-3811-RP?", "",
     "SELECT odometer_km FROM veh WHERE plate_no = 'NV-3811-RP'"),
    ("simple", "How many employees have left the company (have a termination date)?", "",
     "SELECT count(*) FROM emp WHERE term_dt IS NOT NULL"),
    ("simple", "What is the configured default tax rate?", "",
     "SELECT param_val FROM cfg_param WHERE param_key = 'tax.default_rate'"),
    ("simple", "How many invoices were issued in British pounds?", "",
     "SELECT count(*) FROM inv WHERE cur_cd = 'GBP'"),
    ("simple", "What is the total maintenance cost in EUR of engine repairs?", "",
     "SELECT sum(cost_eur) FROM maint_evt WHERE maint_typ = 'ENGINE'"),
    ("simple", "List the codes of all warehouse sites, sorted ascending.", "",
     "SELECT site_cd FROM site_mst WHERE site_typ = 'WH' ORDER BY site_cd"),
    ("simple", "What discount percentage did the Black Friday 2023 promotion give?", "",
     "SELECT disc_pct FROM promo WHERE promo_desc = 'Black Friday 2023'"),

    # --- moderadas: joins o códigos explicados en tablas de referencia ---
    ("moderate", "How many shipments ordered in 2023 were cancelled?", "",
     "SELECT count(*) FROM shp_hdr h JOIN shp_stat s ON s.stat_cd = h.stat_cd "
     "WHERE s.stat_desc = 'Cancelled' AND h.ord_dt BETWEEN '2023-01-01' AND '2023-12-31'"),
    ("moderate", "How many shipments are currently in transit?", "",
     "SELECT count(*) FROM shp_hdr WHERE stat_cd = 'TRN'"),
    ("moderate", "How many customers are located in the North region?", "",
     "SELECT count(*) FROM cust c JOIN geo_city g ON g.city_id = c.city_id JOIN rgn r ON r.rgn_cd = g.rgn_cd "
     "WHERE r.rgn_nm = 'North'"),
    ("moderate", "How many returns were due to items damaged in transit?", "",
     "SELECT count(*) FROM returns_rma r JOIN rsn_ref x ON x.reason_cd = r.reason_cd "
     "WHERE x.reason_txt = 'Damaged in transit'"),
    ("moderate", "How many employees work as shift supervisors?", "",
     "SELECT count(*) FROM emp e JOIN role_ref r ON r.role_cd = e.role_cd WHERE r.role_title = 'Shift Supervisor'"),
    ("moderate", "How many shipments were handled by the carrier Polaris Parcel?", "",
     "SELECT count(*) FROM shp_hdr h JOIN carrier c ON c.carrier_cd = h.carrier_cd WHERE c.carrier_nm = 'Polaris Parcel'"),
    ("moderate", "In which city is the site with code H015 located? Return the city name.", "",
     "SELECT g.city_nm FROM site_mst s JOIN geo_city g ON g.city_id = s.city_id WHERE s.site_cd = 'H015'"),
    ("moderate", "How many shipments did customer 'Moreau Retail 42' place?", "",
     "SELECT count(*) FROM shp_hdr h JOIN cust c ON c.cust_no = h.cust_no WHERE c.cust_nm = 'Moreau Retail 42'"),
    ("moderate", "What is the email address of the primary contact of customer 13377?", "",
     "SELECT email FROM cust_contact WHERE cust_no = 13377 AND is_primary"),
    ("moderate", "How many units of SKU-07-00777 are on hand across all sites in total?", "",
     "SELECT sum(s.qty_on_hand) FROM stk_lvl s JOIN itm i ON i.itm_id = s.itm_id WHERE i.sku = 'SKU-07-00777'"),
    ("moderate", "How many products belong to the Power Tools category?", "",
     "SELECT count(*) FROM itm i JOIN itm_cat c ON c.cat_id = i.cat_id WHERE c.cat_nm = 'Power Tools'"),
    ("moderate", "How many distinct suppliers are based in Poland?", "",
     "SELECT count(*) FROM supp WHERE country_iso = 'PL'"),
    ("moderate", "What is the average feedback score of shipments delivered by Kestrel Transport? Round to 2 decimals.", "",
     "SELECT round(avg(f.score), 2) FROM cust_feedback f JOIN shp_hdr h ON h.shp_id = f.shp_id "
     "JOIN carrier c ON c.carrier_cd = h.carrier_cd WHERE c.carrier_nm = 'Kestrel Transport'"),
    ("moderate", "How many shipments used the promotion code BLKFRI24?", "",
     "SELECT count(*) FROM shp_promo WHERE promo_cd = 'BLKFRI24'"),
    ("moderate", "What is the total amount paid by wire transfer in 2024?", "",
     "SELECT sum(amt) FROM pmt WHERE method_cd = 'WIRE' AND pmt_dt BETWEEN '2024-01-01' AND '2024-12-31'"),
    ("moderate", "Which supplier has the shortest lead time for the product SKU-08-00345? Return the supplier name.", "",
     "SELECT s.supp_nm FROM itm_supp x JOIN supp s ON s.supp_id = x.supp_id JOIN itm i ON i.itm_id = x.itm_id "
     "WHERE i.sku = 'SKU-08-00345' ORDER BY x.lead_days LIMIT 1"),
    ("moderate", "How many maintenance events did the vehicle with plate NV-6094-XF have?", "",
     "SELECT count(*) FROM maint_evt m JOIN veh v ON v.veh_id = m.veh_id WHERE v.plate_no = 'NV-6094-XF'"),
    ("moderate", "Who is the manager of employee 55? Return first and last name.", "",
     "SELECT m.first_nm, m.last_nm FROM emp e JOIN emp m ON m.emp_id = e.mgr_emp_id WHERE e.emp_id = 55"),

    # --- difíciles: varias tablas, agregación, condiciones combinadas ---
    ("challenging", "Which region has the fewest customers? Return the region name.", "",
     "SELECT r.rgn_nm FROM cust c JOIN geo_city g ON g.city_id = c.city_id JOIN rgn r ON r.rgn_cd = g.rgn_cd "
     "GROUP BY r.rgn_nm ORDER BY count(*) LIMIT 1"),
    ("challenging", "What is the total net invoiced amount in EUR for invoices issued in US dollars in 2024, "
     "converting each invoice with the weekly rate of the same date or the most recent earlier one? Round to 2 decimals.",
     "Rates are published weekly; use the latest rate on or before the invoice date.",
     "SELECT round(sum(i.amt_net * (SELECT f.rate_to_eur FROM fx_rate f WHERE f.cur_cd = i.cur_cd "
     "AND f.rate_dt <= i.inv_dt ORDER BY f.rate_dt DESC LIMIT 1)), 2) FROM inv i "
     "WHERE i.cur_cd = 'USD' AND i.inv_dt BETWEEN '2024-01-01' AND '2024-12-31'"),
    ("challenging", "How many invoices have received no payment at all?", "",
     "SELECT count(*) FROM inv i WHERE NOT EXISTS (SELECT 1 FROM pmt p WHERE p.inv_no = i.inv_no)"),
    ("challenging", "How many invoices were paid in more than one payment?", "",
     "SELECT count(*) FROM (SELECT inv_no FROM pmt GROUP BY inv_no HAVING count(*) > 1) t"),
    ("challenging", "Which product category had the highest number of returned units? Return the category name.", "",
     "SELECT c.cat_nm FROM returns_rma r JOIN itm i ON i.itm_id = r.itm_id JOIN itm_cat c ON c.cat_id = i.cat_id "
     "GROUP BY c.cat_nm ORDER BY sum(r.qty) DESC LIMIT 1"),
    ("challenging", "What is the average number of days between order and delivery for delivered shipments "
     "of the carrier Swiftline Freight? Round to 2 decimals.", "",
     "SELECT round(avg(h.dlv_dt - h.ord_dt), 2) FROM shp_hdr h JOIN carrier c ON c.carrier_cd = h.carrier_cd "
     "JOIN shp_stat s ON s.stat_cd = h.stat_cd WHERE c.carrier_nm = 'Swiftline Freight' AND s.stat_desc = 'Delivered'"),
    ("challenging", "How many products are at or below their reorder point at the site with code W003?", "",
     "SELECT count(*) FROM stk_lvl k JOIN site_mst s ON s.site_id = k.site_id "
     "WHERE s.site_cd = 'W003' AND k.qty_on_hand <= k.reorder_pt"),
    ("challenging", "What is the total gross revenue (sum of quantity x unit price after line discount) of delivered "
     "shipments ordered in 2022? Round to 2 decimals.", "",
     "SELECT round(sum(l.qty * l.unit_px * (1 - l.disc_pct / 100)), 2) FROM shp_ln l JOIN shp_hdr h ON h.shp_id = l.shp_id "
     "WHERE h.stat_cd = 'DLV' AND h.ord_dt BETWEEN '2022-01-01' AND '2022-12-31'"),
    ("challenging", "Which employee drove the vehicle with plate NV-3811-RP on 2022-03-01? Return first and last name.", "",
     "SELECT e.first_nm, e.last_nm FROM driver_asgn d JOIN veh v ON v.veh_id = d.veh_id JOIN emp e ON e.emp_id = d.emp_id "
     "WHERE v.plate_no = 'NV-3811-RP' AND d.from_dt <= '2022-03-01' AND (d.to_dt IS NULL OR d.to_dt >= '2022-03-01')"),
    ("challenging", "How many overtime hours in total were worked in 2024 by employees of the site with code W003?", "",
     "SELECT sum(l.overtime_hrs) FROM shift_log l JOIN emp e ON e.emp_id = l.emp_id JOIN site_mst s ON s.site_id = e.site_id "
     "WHERE s.site_cd = 'W003' AND l.shift_dt BETWEEN '2024-01-01' AND '2024-12-31'"),
    ("challenging", "What was the pick error rate (total pick errors divided by total picks) of site W003 in 2024? "
     "Round to 4 decimals.", "",
     "SELECT round(sum(k.pick_errors)::numeric / sum(k.picks), 4) FROM site_kpi_daily k JOIN site_mst s ON s.site_id = k.site_id "
     "WHERE s.site_cd = 'W003' AND k.kpi_dt BETWEEN '2024-01-01' AND '2024-12-31'"),
    ("challenging", "How many government-segment customers used the public sector Q4 rebate promotion? Count distinct customers.", "",
     "SELECT count(DISTINCT h.cust_no) FROM shp_promo p JOIN shp_hdr h ON h.shp_id = p.shp_id "
     "JOIN cust c ON c.cust_no = h.cust_no WHERE p.promo_cd = 'GOVQ4' AND c.segment_cd = 'GOV'"),
    ("challenging", "List the names of the 5 customers with the highest total net invoiced amount in EUR-denominated "
     "invoices, from highest to lowest.", "",
     "SELECT c.cust_nm FROM inv i JOIN cust c ON c.cust_no = i.cust_no WHERE i.cur_cd = 'EUR' "
     "GROUP BY c.cust_nm ORDER BY sum(i.amt_net) DESC LIMIT 5"),
    ("challenging", "What is the average salary of currently employed drivers (no termination date)? Round to 2 decimals.", "",
     "SELECT round(avg(e.salary), 2) FROM emp e JOIN role_ref r ON r.role_cd = e.role_cd "
     "WHERE r.role_title = 'Driver' AND e.term_dt IS NULL"),
    ("challenging", "For each vehicle type, what is the total maintenance cost in EUR in 2024? "
     "Return vehicle type and total, sorted by vehicle type.", "",
     "SELECT v.veh_type, sum(m.cost_eur) FROM maint_evt m JOIN veh v ON v.veh_id = m.veh_id "
     "WHERE m.evt_dt BETWEEN '2024-01-01' AND '2024-12-31' GROUP BY v.veh_type ORDER BY v.veh_type"),
    ("challenging", "How many shipments that were returned received a feedback score of 1?", "",
     "SELECT count(*) FROM shp_hdr h JOIN cust_feedback f ON f.shp_id = h.shp_id "
     "WHERE h.stat_cd = 'RTN' AND f.score = 1"),
    ("challenging", "Which warehouse (site of type warehouse) shipped the most delivered shipments in 2024 by order date? "
     "Return the site code.", "",
     "SELECT s.site_cd FROM shp_hdr h JOIN site_mst s ON s.site_id = h.orig_site_id "
     "WHERE s.site_typ = 'WH' AND h.stat_cd = 'DLV' AND h.ord_dt BETWEEN '2024-01-01' AND '2024-12-31' "
     "GROUP BY s.site_cd ORDER BY count(*) DESC LIMIT 1"),
    ("challenging", "List the SKUs of discontinued products that still have more than 1500 units on hand at some site, "
     "sorted ascending, without duplicates.", "",
     "SELECT DISTINCT i.sku FROM itm i JOIN stk_lvl k ON k.itm_id = i.itm_id "
     "WHERE i.discontinued_flg = 'Y' AND k.qty_on_hand > 1500 ORDER BY i.sku"),
    ("challenging", "How many shipments were delivered by internal carriers using a truck?", "",
     "SELECT count(*) FROM shp_hdr h JOIN carrier c ON c.carrier_cd = h.carrier_cd JOIN veh v ON v.veh_id = h.veh_id "
     "WHERE c.is_internal AND v.veh_type = 'TRK' AND h.stat_cd = 'DLV'"),
    ("challenging", "List customer number and name of customers in the West region whose credit limit is 100000 "
     "and who placed more than 15 shipments, sorted by customer number.", "",
     "SELECT c.cust_no, c.cust_nm FROM cust c JOIN geo_city g ON g.city_id = c.city_id JOIN rgn r ON r.rgn_cd = g.rgn_cd "
     "JOIN shp_hdr h ON h.cust_no = c.cust_no WHERE r.rgn_nm = 'West' AND c.credit_lim = 100000 "
     "GROUP BY c.cust_no, c.cust_nm HAVING count(*) > 15 ORDER BY c.cust_no"),
    ("challenging", "List all shipment ids ordered in December 2024 that are still new or being picked, sorted ascending.", "",
     "SELECT shp_id FROM shp_hdr WHERE stat_cd IN ('NEW', 'PCK') AND ord_dt BETWEEN '2024-12-01' AND '2024-12-31' ORDER BY shp_id"),
]

# Segundo conjunto, escrito después de mirar la cobertura del primero. Solo sirve
# para confirmar: no se mira para ajustar nada. Ids 9101 en adelante.
TASKS_B = [
    ("simple", "How many suppliers are based in Germany?", "",
     "SELECT count(*) FROM supp WHERE country_iso = 'DE'"),
    ("simple", "What is the unit weight in kg of the product with SKU SKU-12-00912?", "",
     "SELECT unit_wt_kg FROM itm WHERE sku = 'SKU-12-00912'"),
    ("simple", "How many sites are stores?", "",
     "SELECT count(*) FROM site_mst WHERE site_typ = 'STORE'"),
    ("simple", "When was the vehicle with plate NV-8804-QI acquired? Return the date.", "",
     "SELECT acq_dt FROM veh WHERE plate_no = 'NV-8804-QI'"),
    ("simple", "How many payments were made by cheque?", "",
     "SELECT count(*) FROM pmt WHERE method_cd = 'CHK'"),
    ("simple", "What is the credit limit of customer 'Ibarra Market 1500'?", "",
     "SELECT credit_lim FROM cust WHERE cust_nm = 'Ibarra Market 1500'"),
    ("simple", "What is the due date of invoice INV-0001001?", "",
     "SELECT due_dt FROM inv WHERE inv_no = 'INV-0001001'"),
    ("simple", "How many tire maintenance events were recorded?", "",
     "SELECT count(*) FROM maint_evt WHERE maint_typ = 'TIRE'"),
    ("simple", "What is the floor area in square meters of the site Kelhaven Warehouse?", "",
     "SELECT sq_m FROM site_mst WHERE site_nm = 'Kelhaven Warehouse'"),
    ("simple", "What is the population of the city Vasholm?", "",
     "SELECT pop FROM geo_city WHERE city_nm = 'Vasholm'"),
    ("moderate", "How many returned shipments are there?", "",
     "SELECT count(*) FROM shp_hdr h JOIN shp_stat s ON s.stat_cd = h.stat_cd WHERE s.stat_desc = 'Returned'"),
    ("moderate", "How many returns were made because the item was defective?", "",
     "SELECT count(*) FROM returns_rma r JOIN rsn_ref x ON x.reason_cd = r.reason_cd WHERE x.reason_txt = 'Defective'"),
    ("moderate", "How many mechanics are employed at the site with code H020, including former employees?", "",
     "SELECT count(*) FROM emp e JOIN role_ref r ON r.role_cd = e.role_cd JOIN site_mst s ON s.site_id = e.site_id "
     "WHERE r.role_title = 'Mechanic' AND s.site_cd = 'H020'"),
    ("moderate", "How many products does the supplier Northwind supply?", "",
     "SELECT count(*) FROM itm_supp x JOIN supp s ON s.supp_id = x.supp_id WHERE s.supp_nm = 'Northwind'"),
    ("moderate", "What is the name of the parent category of the Beverages category?", "",
     "SELECT p.cat_nm FROM itm_cat c JOIN itm_cat p ON p.cat_id = c.parent_cat_id WHERE c.cat_nm = 'Beverages'"),
    ("moderate", "How many customers are located in the city Kelhaven?", "",
     "SELECT count(*) FROM cust c JOIN geo_city g ON g.city_id = c.city_id WHERE g.city_nm = 'Kelhaven'"),
    ("moderate", "How many invoices does customer 15021 have?", "",
     "SELECT count(*) FROM inv WHERE cust_no = 15021"),
    ("moderate", "What is the total quantity of SKU-09-00088 shipped across all shipment lines?", "",
     "SELECT sum(l.qty) FROM shp_ln l JOIN itm i ON i.itm_id = l.itm_id WHERE i.sku = 'SKU-09-00088'"),
    ("moderate", "How many shipments were sent from the site with code W007?", "",
     "SELECT count(*) FROM shp_hdr h JOIN site_mst s ON s.site_id = h.orig_site_id WHERE s.site_cd = 'W007'"),
    ("moderate", "How many vehicles are based at the site Falmouth Hub?", "",
     "SELECT count(*) FROM veh v JOIN site_mst s ON s.site_id = v.home_site_id WHERE s.site_nm = 'Falmouth Hub'"),
    ("challenging", "Which carrier has the highest share of cancelled shipments among all its shipments? Return the carrier name.", "",
     "SELECT c.carrier_nm FROM shp_hdr h JOIN carrier c ON c.carrier_cd = h.carrier_cd "
     "GROUP BY c.carrier_nm ORDER BY avg((h.stat_cd = 'CNX')::int) DESC LIMIT 1"),
    ("challenging", "What is the average feedback score per customer segment? Return segment code and average rounded "
     "to 2 decimals, sorted by segment code.", "",
     "SELECT c.segment_cd, round(avg(f.score), 2) FROM cust_feedback f JOIN shp_hdr h ON h.shp_id = f.shp_id "
     "JOIN cust c ON c.cust_no = h.cust_no GROUP BY c.segment_cd ORDER BY c.segment_cd"),
    ("challenging", "How many invoices were paid in full later than their due date? An invoice is paid in full when the "
     "sum of its payments reaches the net amount plus tax; use the date of the last payment.", "",
     "SELECT count(*) FROM inv i JOIN (SELECT inv_no, sum(amt) AS paid, max(pmt_dt) AS last_dt FROM pmt GROUP BY inv_no) p "
     "ON p.inv_no = i.inv_no WHERE p.paid >= i.amt_net + i.tax_amt AND p.last_dt > i.due_dt"),
    ("challenging", "Which supplier country supplies the most distinct products? Return the ISO country code.", "",
     "SELECT s.country_iso FROM itm_supp x JOIN supp s ON s.supp_id = x.supp_id "
     "GROUP BY s.country_iso ORDER BY count(DISTINCT x.itm_id) DESC LIMIT 1"),
    ("challenging", "What is the total stock on hand of products in the Snacks category at stores (sites of type store)?", "",
     "SELECT sum(k.qty_on_hand) FROM stk_lvl k JOIN itm i ON i.itm_id = k.itm_id JOIN itm_cat c ON c.cat_id = i.cat_id "
     "JOIN site_mst s ON s.site_id = k.site_id WHERE c.cat_nm = 'Snacks' AND s.site_typ = 'STORE'"),
    ("challenging", "How many distinct customers had at least one shipment returned because it arrived too late?", "",
     "SELECT count(DISTINCT h.cust_no) FROM returns_rma r JOIN rsn_ref x ON x.reason_cd = r.reason_cd "
     "JOIN shp_hdr h ON h.shp_id = r.shp_id WHERE x.reason_txt = 'Arrived too late'"),
    ("challenging", "Which region generated the highest total net invoiced amount in EUR-denominated invoices in 2023, "
     "based on the customer's city? Return the region name.", "",
     "SELECT r.rgn_nm FROM inv i JOIN cust c ON c.cust_no = i.cust_no JOIN geo_city g ON g.city_id = c.city_id "
     "JOIN rgn r ON r.rgn_cd = g.rgn_cd WHERE i.cur_cd = 'EUR' AND i.inv_dt BETWEEN '2023-01-01' AND '2023-12-31' "
     "GROUP BY r.rgn_nm ORDER BY sum(i.amt_net) DESC LIMIT 1"),
    ("challenging", "How many delivered shipments that included at least one product from the Electronics category "
     "or its subcategories were ordered in 2024?", "",
     "SELECT count(DISTINCT h.shp_id) FROM shp_hdr h JOIN shp_ln l ON l.shp_id = h.shp_id JOIN itm i ON i.itm_id = l.itm_id "
     "JOIN itm_cat c ON c.cat_id = i.cat_id WHERE (c.cat_nm = 'Electronics' OR c.parent_cat_id = "
     "(SELECT cat_id FROM itm_cat WHERE cat_nm = 'Electronics')) AND h.stat_cd = 'DLV' "
     "AND h.ord_dt BETWEEN '2024-01-01' AND '2024-12-31'"),
    ("challenging", "What is the average maintenance cost in EUR per vehicle for trucks based at warehouses? "
     "Divide total cost by the number of such trucks, rounded to 2 decimals.", "",
     "SELECT round(sum(m.cost_eur) / (SELECT count(*) FROM veh v2 JOIN site_mst s2 ON s2.site_id = v2.home_site_id "
     "WHERE v2.veh_type = 'TRK' AND s2.site_typ = 'WH'), 2) FROM maint_evt m JOIN veh v ON v.veh_id = m.veh_id "
     "JOIN site_mst s ON s.site_id = v.home_site_id WHERE v.veh_type = 'TRK' AND s.site_typ = 'WH'"),
    ("challenging", "List the first and last names of site managers whose site is in the South region, sorted by last "
     "name then first name.", "",
     "SELECT e.first_nm, e.last_nm FROM emp e JOIN role_ref r ON r.role_cd = e.role_cd JOIN site_mst s ON s.site_id = e.site_id "
     "JOIN geo_city g ON g.city_id = s.city_id JOIN rgn x ON x.rgn_cd = g.rgn_cd "
     "WHERE r.role_title = 'Site Manager' AND x.rgn_nm = 'South' ORDER BY e.last_nm, e.first_nm"),
]


def validate(conn, tasks: list, first_id: int) -> tuple[list[dict], int]:
    out, bad = [], 0
    for i, (difficulty, question, hint, sql) in enumerate(tasks, first_id):
        rows = conn.execute(sql).fetchall()
        ok = rows and not all(all(v is None for v in r) for r in rows)
        tie = ""
        if ok and re.search(r"ORDER BY [^()]*LIMIT \d+$", sql):
            # Empates en el corte: la respuesta no sería única.
            base = sql.rsplit("LIMIT", 1)[0]
            order = base.rsplit("ORDER BY", 1)[1].split(",")[0].replace(" DESC", "").strip()
            n = int(sql.rsplit("LIMIT", 1)[1])
            probe = base.replace("SELECT ", f"SELECT {order} AS _k, ", 1) + f" LIMIT {n + 1}"
            keys = [r[0] for r in conn.execute(probe).fetchall()]
            if len(keys) > n and keys[n - 1] == keys[n]:
                tie = " EMPATE"
        if not ok or tie:
            bad += 1
        print(f"{i:5} {difficulty:11} filas={len(rows):<5} {str(rows[:2])[:70]}{tie}{'' if ok else ' VACÍA'}")
        out.append({"question_id": i, "db_id": "synth", "question": question, "evidence": hint,
                    "SQL": sql, "difficulty": difficulty, "gold_row_count": len(rows)})
    return out, bad


def main() -> None:
    load_env()
    with psycopg.connect(dsn("synth"), autocommit=True) as conn:
        sets = [(OUT, *validate(conn, TASKS, 9001)), (OUT_B, *validate(conn, TASKS_B, 9101))]
    if any(bad for _, _, bad in sets):
        raise SystemExit("Hay tareas no válidas; no se escriben los ficheros.")
    for path, out, _ in sets:
        path.write_text("".join(json.dumps(t, ensure_ascii=False) + "\n" for t in out), encoding="utf-8")
        print(f"{len(out)} tareas en {path}")


if __name__ == "__main__":
    main()

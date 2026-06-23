from flask import Flask, jsonify, send_file, request
from flask_cors import CORS
import mysql.connector
from mysql.connector import Error
from datetime import datetime, timedelta
import pytz
from concurrent.futures import ThreadPoolExecutor, as_completed

app = Flask(__name__)
CORS(app)

IST = pytz.timezone('Asia/Kolkata')

DB_CONFIG = {
    "host": "68.178.155.255",
    "user": "Anika12",
    "password": "Anika12",
    "database": "mqtt",
    "autocommit": True,
    "connect_timeout": 30,
    "connection_timeout": 30,
}

EXCLUDE_TABLES = {
    'power_readings', 'chat_logs', 'device_last_seen', 'door_readings',
    'fire_events', 'iaq_sensor_data', 'meter_readings_summ', 'telemetry',
    'ups_status', 'weight_sensor_data'
}

def get_connection():
    return mysql.connector.connect(**DB_CONFIG)

def get_machine_tables(cursor):
    cursor.execute("SHOW TABLES")
    rows = cursor.fetchall()
    tables = [list(row.values())[0] if isinstance(row, dict) else row[0] for row in rows]
    return [t for t in tables if t not in EXCLUDE_TABLES]

def fetch_single_machine(table_name, today_ist):
    """Fetch one machine's consumption in its own DB connection."""
    try:
        conn = mysql.connector.connect(**DB_CONFIG)
        cursor = conn.cursor(dictionary=True)
        cursor.execute(f"""
            SELECT
                MIN(CAST(kwh AS DECIMAL(20,6))) AS first_kwh,
                MAX(CAST(kwh AS DECIMAL(20,6))) AS last_kwh
            FROM `{table_name}`
            WHERE DATE(updated) = %s
              AND kwh IS NOT NULL AND kwh != ''
        """, (today_ist,))
        row = cursor.fetchone()
        cursor.close()
        conn.close()

        consumption = None
        if row and row['first_kwh'] is not None and row['last_kwh'] is not None:
            consumption = round(abs(float(row['last_kwh']) - float(row['first_kwh'])), 3)
        return {'name': table_name, 'kw': consumption}
    except Exception as e:
        return {'name': table_name, 'kw': None, 'error': str(e)}

def calc_today_consumption(cursor, table):
    cursor.execute(f"SHOW COLUMNS FROM `{table}` LIKE 'kwh'")
    has_kwh = cursor.fetchone()
    if not has_kwh:
        return None
    today_ist = datetime.now(IST).strftime('%Y-%m-%d')
    cursor.execute(f"""
        SELECT
            MIN(CAST(kwh AS DECIMAL(20,6))) as first_kwh,
            MAX(CAST(kwh AS DECIMAL(20,6))) as last_kwh
        FROM `{table}`
        WHERE DATE(updated) = %s
          AND kwh IS NOT NULL AND kwh != ''
    """, (today_ist,))
    row = cursor.fetchone()
    if not row:
        return None
    first_kwh = row['first_kwh'] if isinstance(row, dict) else row[0]
    last_kwh  = row['last_kwh']  if isinstance(row, dict) else row[1]
    if first_kwh is None or last_kwh is None:
        return None
    return round(abs(float(last_kwh) - float(first_kwh)), 3)

# ── SERVE HTML ──
@app.route('/')
def index():
    return send_file('index.html')

# ── MACHINES (parallel) ──
# @app.route('/api/machines', methods=['GET'])
# def get_machines():
#     try:
#         today_ist = datetime.now(IST).strftime('%Y-%m-%d')

#         # Get table list + main meter on one connection
#         conn = get_connection()
#         cursor = conn.cursor(dictionary=True)
#         machine_tables = get_machine_tables(cursor)
#         output_kw = calc_today_consumption(cursor, 'power_readings')
#         cursor.close()
#         conn.close()

#         # Fetch all machines IN PARALLEL — no more sequential loop!
#         machines = []
#         with ThreadPoolExecutor(max_workers=8) as executor:
#             futures = {
#                 executor.submit(fetch_single_machine, t, today_ist): t
#                 for t in machine_tables
#             }
#             results = {}
#             for future in as_completed(futures):
#                 result = future.result()
#                 results[result['name']] = result

#         # Preserve original table order
#         for t in machine_tables:
#             machines.append(results.get(t, {'name': t, 'kw': None}))

#         submeter_total = round(sum(m['kw'] for m in machines if m['kw'] is not None), 3)
#         diff = round(abs((output_kw or 0) - submeter_total), 3)
#         balanced = diff <= 5

#         return jsonify({
#             'output_kw': output_kw,
#             'submeter_total': submeter_total,
#             'diff': diff,
#             'balanced': balanced,
#             'machines': machines
#         })

#     except Error as e:
#         return jsonify({'error': str(e)}), 500

@app.route('/api/machines', methods=['GET'])
def get_machines():
    try:
        today_ist = datetime.now(IST).strftime('%Y-%m-%d')
        conn = get_connection()
        cursor = conn.cursor(dictionary=True)
        
        machine_tables = get_machine_tables(cursor)
        output_kw = calc_today_consumption(cursor, 'power_readings')
        
        # Single connection, loop all machines
        machines = []
        for table in machine_tables:
            cursor.execute(f"""
                SELECT
                    MIN(CAST(kwh AS DECIMAL(20,6))) AS first_kwh,
                    MAX(CAST(kwh AS DECIMAL(20,6))) AS last_kwh
                FROM `{table}`
                WHERE DATE(updated) = %s
                  AND kwh IS NOT NULL AND kwh != ''
            """, (today_ist,))
            row = cursor.fetchone()
            consumption = None
            if row and row['first_kwh'] is not None and row['last_kwh'] is not None:
                consumption = round(abs(float(row['last_kwh']) - float(row['first_kwh'])), 3)
            machines.append({'name': table, 'kw': consumption})
        
        cursor.close()
        conn.close()
        
        submeter_total = round(sum(m['kw'] for m in machines if m['kw'] is not None), 3)
        diff = round(abs((output_kw or 0) - submeter_total), 3)
        balanced = diff <= 5

        return jsonify({
            'output_kw': output_kw,
            'submeter_total': submeter_total,
            'diff': diff,
            'balanced': balanced,
            'machines': machines
        })
    except Error as e:
        return jsonify({'error': str(e)}), 500


@app.route('/api/machine/<table_name>/raw_day', methods=['GET'])
def get_machine_raw_day(table_name):
    date = request.args.get('date', str(datetime.now(IST).date()))
    try:
        conn = get_connection()
        cursor = conn.cursor(dictionary=True)
        cursor.execute(f"""
            SELECT
                CAST(kwh AS DECIMAL(20,6)) as kwh,
                updated,
                DATE_FORMAT(updated, '%%H:%%i') as time_label,
                updated as created_at_ist
            FROM `{table_name}`
            WHERE DATE(updated) = %s
              AND kwh IS NOT NULL AND kwh != ''
            ORDER BY updated ASC
        """, (date,))
        raw_readings = cursor.fetchall()
        for reading in raw_readings:
            reading['created_at'] = reading['created_at_ist']
            reading['time_label'] = reading['created_at_ist'].strftime('%H:%M') if reading['created_at_ist'] else reading['time_label']
        cursor.close()
        conn.close()
        return jsonify({
            'readings': [dict(r) for r in raw_readings],
            'date': date,
            'count': len(raw_readings)
        })
    except Error as e:
        return jsonify({'error': str(e)}), 500


@app.route('/api/machine/<table_name>/range', methods=['GET'])
def get_machine_range(table_name):
    start  = request.args.get('start', str(datetime.now(IST).date()))
    end    = request.args.get('end',   str(datetime.now(IST).date()))
    period = request.args.get('period', 'day')

    try:
        conn = get_connection()
        cursor = conn.cursor(dictionary=True)

        if period == 'day':
            cursor.execute(f"""
                SELECT
                    DATE_FORMAT(updated, '%%H:%%i') AS slot,
                    MAX(CAST(kwh AS DECIMAL(20,6))) - MIN(CAST(kwh AS DECIMAL(20,6))) AS kwh_delta,
                    AVG(CAST(kwh AS DECIMAL(20,6))) AS avg_kwh,
                    MAX(CAST(kwh AS DECIMAL(20,6))) AS max_kwh,
                    MIN(updated) AS ts
                FROM `{table_name}`
                WHERE DATE(updated) = %s
                  AND kwh IS NOT NULL AND kwh != ''
                GROUP BY DATE_FORMAT(updated, '%%Y-%%m-%%d %%H'),
                         FLOOR(MINUTE(updated)/30)
                ORDER BY ts ASC
            """, (start,))
        else:
            cursor.execute(f"""
                SELECT
                    DATE(updated) AS day,
                    MAX(CAST(kwh AS DECIMAL(20,6))) - MIN(CAST(kwh AS DECIMAL(20,6))) AS kwh_consumed,
                    MAX(CAST(kwh AS DECIMAL(20,6))) AS peak_kwh,
                    AVG(CAST(kwh AS DECIMAL(20,6))) AS avg_kwh
                FROM `{table_name}`
                WHERE DATE(updated) BETWEEN %s AND %s
                  AND kwh IS NOT NULL AND kwh != ''
                GROUP BY DATE(updated)
                ORDER BY day ASC
            """, (start, end))

        rows = cursor.fetchall()
        kw_series = []

        if period == 'day':
            cursor.execute(f"""
                SELECT
                    CAST(kwh AS DECIMAL(20,6)) as kwh,
                    updated,
                    updated as created_at_ist
                FROM `{table_name}`
                WHERE DATE(updated) = %s
                  AND kwh IS NOT NULL AND kwh != ''
                ORDER BY updated ASC
            """, (start,))
            raw = cursor.fetchall()

            if len(raw) >= 2:
                raw_dts  = []
                raw_kwhs = []
                for r in raw:
                    t = r['created_at_ist'] if isinstance(r, dict) else r[2]
                    k = float(r['kwh']       if isinstance(r, dict) else r[0])
                    if isinstance(t, str):
                        t = datetime.strptime(t, '%Y-%m-%d %H:%M:%S')
                    if hasattr(t, 'tzinfo') and t.tzinfo is not None:
                        t = t.replace(tzinfo=None)
                    raw_dts.append(t)
                    raw_kwhs.append(k)

                first_dt  = raw_dts[0]
                last_dt   = raw_dts[-1]
                first_kwh = raw_kwhs[0]

                m = first_dt.minute
                next_boundary = first_dt.replace(minute=30, second=0, microsecond=0) if m < 30 \
                    else (first_dt + timedelta(hours=1)).replace(minute=0, second=0, microsecond=0)

                boundaries = [(first_dt, first_kwh)]
                slot = next_boundary
                while slot <= last_dt:
                    boundaries.append((slot, None))
                    slot += timedelta(minutes=30)

                non_null_start = [(raw_dts[j], raw_kwhs[j]) for j in range(len(raw_kwhs)) if raw_kwhs[j] is not None]
                if len(non_null_start) >= 2:
                    first_kw = round(non_null_start[1][1] - non_null_start[0][1], 3)
                    if first_kw < 0:
                        first_kw = 0
                    kw_series.append({'ts': non_null_start[0][0].strftime('%H:%M'), 'kw': first_kw})

                filled = [(first_dt, first_kwh)]
                for i in range(1, len(boundaries)):
                    bdt, _ = boundaries[i]
                    idx = min(range(len(raw_dts)), key=lambda j: abs((raw_dts[j] - bdt).total_seconds()))
                    filled.append((bdt, raw_kwhs[idx]))

                for i in range(1, len(filled)):
                    slot_start_dt = filled[i-1][0]
                    slot_end_dt   = filled[i][0]
                    slot_readings = [(raw_dts[j], raw_kwhs[j]) for j in range(len(raw_dts))
                                     if slot_start_dt <= raw_dts[j] < slot_end_dt and raw_kwhs[j] is not None]
                    if len(slot_readings) >= 2:
                        slot_kwh1 = slot_readings[0][1]
                        slot_kwh2 = slot_readings[-1][1]
                    elif len(slot_readings) == 1:
                        slot_kwh2 = slot_readings[0][1]
                        prev_vals = [raw_kwhs[j] for j in range(len(raw_dts)) if raw_dts[j] < slot_start_dt and raw_kwhs[j] is not None]
                        slot_kwh1 = prev_vals[-1] if prev_vals else slot_kwh2
                    else:
                        prev_vals = [raw_kwhs[j] for j in range(len(raw_dts)) if raw_dts[j] < slot_start_dt and raw_kwhs[j] is not None]
                        next_vals = [raw_kwhs[j] for j in range(len(raw_dts)) if raw_dts[j] >= slot_end_dt and raw_kwhs[j] is not None]
                        if prev_vals and next_vals:
                            slot_kwh1 = prev_vals[-1]
                            slot_kwh2 = next_vals[0]
                        else:
                            continue
                    consumption = round(slot_kwh2 - slot_kwh1, 3)
                    if consumption < 0:
                        consumption = 0
                    kw_series.append({'ts': slot_end_dt.strftime('%H:%M'), 'kw': consumption})

                last_boundary_dt = filled[-1][0]
                if last_dt > last_boundary_dt:
                    after_boundary = [raw_kwhs[j] for j in range(len(raw_dts)) if raw_dts[j] >= last_boundary_dt and raw_kwhs[j] is not None]
                    last_non_null  = next((raw_kwhs[j] for j in range(len(raw_kwhs)-1, -1, -1) if raw_kwhs[j] is not None), None)
                    if last_non_null is not None and after_boundary:
                        end_kw = round(last_non_null - after_boundary[0], 3)
                    else:
                        end_kw = 0
                    if end_kw < 0:
                        end_kw = 0
                    kw_series.append({'ts': last_dt.strftime('%H:%M'), 'kw': end_kw})
        cursor.close()
        conn.close()
        return jsonify({'rows': [dict(r) for r in rows], 'kw_series': kw_series, 'period': period})

    except Error as e:
        return jsonify({'error': str(e)}), 500


@app.route('/api/mainmeter/range', methods=['GET'])
def get_mainmeter_range():
    start  = request.args.get('start', str(datetime.now(IST).date()))
    end    = request.args.get('end',   str(datetime.now(IST).date()))
    period = request.args.get('period', 'day')

    try:
        conn = get_connection()
        cursor = conn.cursor(dictionary=True)

        if period == 'day':
            cursor.execute("""
                SELECT
                    CAST(kwh AS DECIMAL(20,6)) as kwh,
                    updated as created_at_ist
                FROM `power_readings`
                WHERE DATE(updated) = %s
                  AND kwh IS NOT NULL AND kwh != ''
                ORDER BY updated ASC
            """, (start,))
            raw = cursor.fetchall()
            kw_series = []
            if len(raw) >= 2:
                raw_dts, raw_kwhs = [], []
                for r in raw:
                    t = r['created_at_ist'] if isinstance(r, dict) else r[1]
                    k = float(r['kwh']       if isinstance(r, dict) else r[0])
                    if isinstance(t, str):
                        t = datetime.strptime(t, '%Y-%m-%d %H:%M:%S')
                    raw_dts.append(t)
                    raw_kwhs.append(k)
                for i in range(1, len(raw_dts)):
                    kwh1, kwh2 = raw_kwhs[i-1], raw_kwhs[i]
                    if kwh2 >= kwh1:
                        kw_series.append({'ts': raw_dts[i].strftime('%H:%M:%S'), 'kw': round(kwh2 - kwh1, 3)})
            cursor.close()
            conn.close()
            return jsonify({'kw_series': kw_series, 'period': period})

        else:
            cursor.execute("""
                SELECT
                    DATE(updated) AS day,
                    MAX(CAST(kwh AS DECIMAL(20,6))) - MIN(CAST(kwh AS DECIMAL(20,6))) AS kwh_consumed,
                    MAX(CAST(kwh AS DECIMAL(20,6))) AS peak_kwh
                FROM `power_readings`
                WHERE DATE(updated) BETWEEN %s AND %s
                  AND kwh IS NOT NULL AND kwh != ''
                GROUP BY DATE(updated)
                ORDER BY day ASC
            """, (start, end))
            rows = cursor.fetchall()
            cursor.close()
            conn.close()
            return jsonify({'rows': [dict(r) for r in rows], 'period': period})

    except Error as e:
        return jsonify({'error': str(e)}), 500


@app.route('/api/machine/<table_name>/stats', methods=['GET'])
def get_machine_stats(table_name):
    try:
        conn = get_connection()
        cursor = conn.cursor(dictionary=True)
        today = datetime.now(IST).date()
        cursor.execute(f"""
            SELECT
                MAX(CAST(kwh AS DECIMAL(20,6))) - MIN(CAST(kwh AS DECIMAL(20,6))) AS total_kwh_today,
                MIN(updated) AS first_ts,
                MAX(updated) AS last_ts
            FROM `{table_name}`
            WHERE DATE(updated) = %s
              AND kwh IS NOT NULL AND kwh != ''
        """, (today,))
        summary = cursor.fetchone()
        cursor.close()
        conn.close()
        return jsonify({
            'total_kwh_today': float(summary['total_kwh_today']) if summary and summary['total_kwh_today'] else 0,
            'summary': summary
        })
    except Error as e:
        return jsonify({'error': str(e)}), 500


if __name__ == '__main__':
    app.run(debug=True, host='0.0.0.0', port=5002)
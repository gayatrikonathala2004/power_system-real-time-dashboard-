from flask import Flask, jsonify, send_file, request
from flask_cors import CORS
import mysql.connector
from mysql.connector import Error
from datetime import datetime, timedelta
import pytz

app = Flask(__name__)
CORS(app)

# ============================================
# DATABASE CONFIG
# ============================================
def get_db():
    return mysql.connector.connect(
        host="68.178.155.255",
        user="Anika12",
        password="Anika12",
        database="mqtt",
        autocommit=True
    )

# Tables to exclude from machine list
EXCLUDE_TABLES = {
    'power_readings', 'chat_logs', 'device_last_seen', 'door_readings',
    'fire_events', 'iaq_sensor_data', 'meter_readings_summ', 'telemetry',
    'ups_status', 'weight_sensor_data'
}

# ============================================
# SERVE HTML FILE
# ============================================
@app.route('/')
def index():
    return send_file('index.html')

# ============================================
# HELPERS
# ============================================

# Define timezones
IST = pytz.timezone('Asia/Kolkata')
DB_TZ = pytz.timezone('America/New_York')  # or 'US/Eastern' - based on your DB times

def convert_db_to_ist(db_timestamp):
    """Convert database timestamp to IST for display"""
    if db_timestamp is None:
        return None
    
    if isinstance(db_timestamp, str):
        db_timestamp = datetime.strptime(db_timestamp, '%Y-%m-%d %H:%M:%S')
    
    # If naive, assume it's in DB timezone
    if db_timestamp.tzinfo is None:
        db_timestamp = DB_TZ.localize(db_timestamp)
    
    # Convert to IST
    ist_time = db_timestamp.astimezone(IST)
    return ist_time

def get_connection():
    return get_db()

def calc_today_consumption(cursor, table):
    cursor.execute(f"SHOW COLUMNS FROM `{table}` LIKE 'kwh'")
    has_kwh = cursor.fetchone()
    if not has_kwh:
        return None

    today_ist = datetime.now(IST).strftime('%Y-%m-%d')

    cursor.execute(f"""
        SELECT CAST(kwh AS DECIMAL(20,6)) as kwh
        FROM `{table}`
        WHERE DATE(CONVERT_TZ(created_at, 'SYSTEM', '+05:30')) = %s
          AND kwh IS NOT NULL AND kwh != ''
        ORDER BY created_at ASC LIMIT 1
    """, (today_ist,))
    first = cursor.fetchone()

    cursor.execute(f"""
        SELECT CAST(kwh AS DECIMAL(20,6)) as kwh
        FROM `{table}`
        WHERE DATE(CONVERT_TZ(created_at, 'SYSTEM', '+05:30')) = %s
          AND kwh IS NOT NULL AND kwh != ''
        ORDER BY created_at DESC LIMIT 1
    """, (today_ist,))
    latest = cursor.fetchone()

    if not first or not latest:
        return None

    first_kwh  = float(first['kwh']  if isinstance(first,  dict) else first[0])
    latest_kwh = float(latest['kwh'] if isinstance(latest, dict) else latest[0])

    consumption = latest_kwh - first_kwh
    return round(abs(consumption), 3)

def get_machine_tables(cursor):
    """Return only machine tables (ace*, bfw*, haas*), in DB order."""
    cursor.execute("SHOW TABLES")
    rows = cursor.fetchall()
    # Works for both dict cursor and tuple cursor
    tables = [list(row.values())[0] if isinstance(row, dict) else row[0] for row in rows]
    return [t for t in tables if t not in EXCLUDE_TABLES]

def calc_kw(cursor, table):
    """
    Formula: (kwh2 - kwh1) / (created_at2 - created_at1) in hours → kW
    kwh is stored as varchar so we CAST to DECIMAL.
    Returns kW as float, or None if not enough data.
    """
    # First check if this table actually has a kwh column
    cursor.execute(f"SHOW COLUMNS FROM `{table}` LIKE 'kwh'")
    has_kwh = cursor.fetchone()
    if not has_kwh:
        return None

    cursor.execute(f"""
        SELECT CAST(kwh AS DECIMAL(20,6)) as kwh, created_at
        FROM `{table}`
        WHERE kwh IS NOT NULL AND kwh != '' AND kwh != '0'
        ORDER BY created_at DESC LIMIT 2
    """)
    rows = cursor.fetchall()
    if len(rows) < 2:
        return None

    if isinstance(rows[0], dict):
        kwh2, t2 = float(rows[0]['kwh']), rows[0]['created_at']
        kwh1, t1 = float(rows[1]['kwh']), rows[1]['created_at']
    else:
        kwh2, t2 = float(rows[0][0]), rows[0][1]
        kwh1, t1 = float(rows[1][0]), rows[1][1]

    if isinstance(t2, str):
        t2 = datetime.strptime(t2, '%Y-%m-%d %H:%M:%S')
    if isinstance(t1, str):
        t1 = datetime.strptime(t1, '%Y-%m-%d %H:%M:%S')

    delta_h = (t2 - t1).total_seconds() / 3600.0
    if delta_h == 0:
        return None

    kw = (kwh2 - kwh1) / delta_h
    return round(abs(kw), 3)

def get_all_columns(cursor, table):
    cursor.execute(f"SHOW COLUMNS FROM `{table}`")
    rows = cursor.fetchall()
    return [row['Field'] if isinstance(row, dict) else row[0] for row in rows]

# ============================================
# API ROUTES
# ============================================

# @app.route('/api/machines', methods=['GET'])
# def get_machines():
#     try:
#         conn = get_connection()
#         cursor = conn.cursor(dictionary=True)

#         # Check power_readings
#         cursor.execute("SHOW TABLES LIKE 'power_readings'")
#         pr_exists = cursor.fetchone()
#         output_kw = None
#         if pr_exists:
#             output_kw = calc_kw(cursor, 'power_readings')

#         machine_tables = get_machine_tables(cursor)
#         machines = []
#         for t in machine_tables:
#             kw = calc_kw(cursor, t)
#             machines.append({'name': t, 'kw': kw})

#         if output_kw is None:
#             vals = [m['kw'] for m in machines if m['kw'] is not None]
#             output_kw = round(sum(vals), 3) if vals else None

#         cursor.close()
#         conn.close()

#         return jsonify({'output_kw': output_kw, 'machines': machines})

#     except Error as e:
#         return jsonify({'error': str(e)}), 500

@app.route('/api/machines', methods=['GET'])
def get_machines():
    try:
        conn = get_connection()
        cursor = conn.cursor(dictionary=True)

        # Main meter stays unchanged — still uses calc_kw
        cursor.execute("SHOW TABLES LIKE 'power_readings'")
        pr_exists = cursor.fetchone()
        output_kw = None
        if pr_exists:
            output_kw = calc_today_consumption(cursor, 'power_readings')

        machine_tables = get_machine_tables(cursor)
        machines = []
        for t in machine_tables:
            consumption = calc_today_consumption(cursor, t)  # <-- changed
            machines.append({'name': t, 'kw': consumption})  # key stays 'kw' so frontend needs no change

        if output_kw is None:
            vals = [m['kw'] for m in machines if m['kw'] is not None]
            output_kw = round(sum(vals), 3) if vals else None

        cursor.close()
        conn.close()

        return jsonify({'output_kw': output_kw, 'machines': machines})

    except Error as e:
        return jsonify({'error': str(e)}), 500

@app.route('/api/machine/<table_name>/raw_day', methods=['GET'])
def get_machine_raw_day(table_name):
    date = request.args.get('date', str(datetime.now().date()))
    try:
        conn = get_connection()
        cursor = conn.cursor(dictionary=True)
        
        # Convert the requested IST date to DB timezone range
        # When user asks for 2025-09-13 in IST, they want from 
        # IST 00:00 to IST 23:59 on that day
        
        # Calculate DB timezone range for the IST date
        # IST 2025-09-13 00:00:00 = DB 2025-09-12 18:30:00 (5.5 hours behind)
        # IST 2025-09-13 23:59:59 = DB 2025-09-13 18:29:59
        
        cursor.execute(f"""
            SELECT
                CAST(kwh AS DECIMAL(20,6)) as kwh,
                created_at,
                DATE_FORMAT(CONVERT_TZ(created_at, 'SYSTEM', '+05:30'), '%%H:%%i') as time_label,
                CONVERT_TZ(created_at, 'SYSTEM', '+05:30') as created_at_ist
            FROM `{table_name}`
            WHERE DATE(CONVERT_TZ(created_at, 'SYSTEM', '+05:30')) = %s
              AND kwh IS NOT NULL AND kwh != ''
            ORDER BY created_at ASC
        """, (date,))
        
        raw_readings = cursor.fetchall()
        
        # Replace created_at with IST version for frontend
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
    start  = request.args.get('start', str(datetime.now().date()))
    end    = request.args.get('end',   str(datetime.now().date()))
    period = request.args.get('period', 'day')

    try:
        conn = get_connection()
        cursor = conn.cursor(dictionary=True)

        if period == 'day':
            # FIXED: Convert to IST for grouping and display
            cursor.execute(f"""
                SELECT
                    DATE_FORMAT(CONVERT_TZ(created_at, 'SYSTEM', '+05:30'), '%%H:%%i') AS slot,
                    MAX(CAST(kwh AS DECIMAL(20,6))) - MIN(CAST(kwh AS DECIMAL(20,6))) AS kwh_delta,
                    AVG(CAST(kwh AS DECIMAL(20,6))) AS avg_kwh,
                    MAX(CAST(kwh AS DECIMAL(20,6))) AS max_kwh,
                    MIN(CONVERT_TZ(created_at, 'SYSTEM', '+05:30')) AS ts
                FROM `{table_name}`
                WHERE DATE(CONVERT_TZ(created_at, 'SYSTEM', '+05:30')) = %s
                  AND kwh IS NOT NULL AND kwh != ''
                GROUP BY DATE_FORMAT(CONVERT_TZ(created_at, 'SYSTEM', '+05:30'), '%%Y-%%m-%%d %%H'), 
                         FLOOR(MINUTE(CONVERT_TZ(created_at, 'SYSTEM', '+05:30'))/30)
                ORDER BY ts ASC
            """, (start,))
        else:
            # week or month (keep as is, or also convert if needed)
            cursor.execute(f"""
                SELECT
                    DATE(CONVERT_TZ(created_at, 'SYSTEM', '+05:30')) AS day,
                    MAX(CAST(kwh AS DECIMAL(20,6))) - MIN(CAST(kwh AS DECIMAL(20,6))) AS kwh_consumed,
                    MAX(CAST(kwh AS DECIMAL(20,6))) AS peak_kwh,
                    AVG(CAST(kwh AS DECIMAL(20,6))) AS avg_kwh
                FROM `{table_name}`
                WHERE DATE(CONVERT_TZ(created_at, 'SYSTEM', '+05:30')) BETWEEN %s AND %s
                  AND kwh IS NOT NULL AND kwh != ''
                GROUP BY DATE(CONVERT_TZ(created_at, 'SYSTEM', '+05:30'))
                ORDER BY day ASC
            """, (start, end))

        rows = cursor.fetchall()

        # Rolling kW series for day view - FIXED to use IST
        kw_series = []
        if period == 'day':
            cursor.execute(f"""
                SELECT 
                    CAST(kwh AS DECIMAL(20,6)) as kwh, 
                    created_at,
                    CONVERT_TZ(created_at, 'SYSTEM', '+05:30') as created_at_ist
                FROM `{table_name}`
                WHERE DATE(CONVERT_TZ(created_at, 'SYSTEM', '+05:30')) = %s
                AND kwh IS NOT NULL AND kwh != ''
                ORDER BY created_at_ist ASC
            """, (start,))
            raw = cursor.fetchall()

            if len(raw) >= 2:
                def to_dt(t):
                    if isinstance(t, str):
                        return datetime.strptime(t, '%Y-%m-%d %H:%M:%S')
                    return t

                # Use IST times for calculations
                first_dt = raw[0]['created_at_ist']
                if isinstance(first_dt, str):
                    first_dt = datetime.strptime(first_dt, '%Y-%m-%d %H:%M:%S')
                last_dt = raw[-1]['created_at_ist']
                if isinstance(last_dt, str):
                    last_dt = datetime.strptime(last_dt, '%Y-%m-%d %H:%M:%S')
                first_kwh = float(raw[0]['kwh'])

                boundaries = [(first_dt, first_kwh)]
                m = first_dt.minute
                next_boundary = first_dt.replace(minute=30, second=0, microsecond=0) if m < 30 \
                    else (first_dt + timedelta(hours=1)).replace(minute=0, second=0, microsecond=0)

                slot = next_boundary
                while slot <= last_dt:
                    boundaries.append((slot, None))
                    slot += timedelta(minutes=30)

                raw_dts = [r['created_at_ist'] for r in raw]
                raw_dts = [dt if isinstance(dt, datetime) else datetime.strptime(dt, '%Y-%m-%d %H:%M:%S') for dt in raw_dts]
                raw_kwhs = [float(r['kwh']) for r in raw]

                def kwh_at(target_dt):
                    idx = min(range(len(raw_dts)),
                            key=lambda i: abs((raw_dts[i] - target_dt).total_seconds()))
                    return raw_kwhs[idx], raw_dts[idx]

                filled = [(first_dt, first_kwh)]
                for i in range(1, len(boundaries)):
                    bdt, _ = boundaries[i]
                    kwh_val, _ = kwh_at(bdt)
                    filled.append((bdt, kwh_val))

                # MODIFIED: Calculate kW between first and second reading for the first point
                if len(raw) >= 2:
                    t1 = raw_dts[0]
                    t2 = raw_dts[1]
                    kwh1 = raw_kwhs[0]
                    kwh2 = raw_kwhs[1]
                    delta_h = (t2 - t1).total_seconds() / 3600.0
                    if delta_h > 0 and kwh2 >= kwh1:
                        first_kw = round((kwh2 - kwh1) / delta_h, 3)
                    else:
                        first_kw = 0
                    kw_series.append({'ts': t1.strftime('%H:%M'), 'kw': first_kw})
                
                # Continue with remaining boundaries
                for i in range(1, len(filled)):
                    t1, kwh1 = filled[i-1]
                    t2, kwh2 = filled[i]
                    delta_h = (t2 - t1).total_seconds() / 3600.0
                    if delta_h > 0 and kwh2 >= kwh1:
                        kw = round((kwh2 - kwh1) / delta_h, 3)
                        kw_series.append({'ts': t2.strftime('%H:%M'), 'kw': kw})

                # FIXED: Only access raw_dts if it exists (i.e., len(raw) >= 2)
                if len(raw) >= 2:
                    last_raw_dt = raw_dts[-1]
                    last_boundary_dt = filled[-1][0]
                    if last_raw_dt > last_boundary_dt:
                        t1, kwh1 = filled[-1]
                        kwh2 = raw_kwhs[-1]
                        delta_h = (last_raw_dt - t1).total_seconds() / 3600.0
                        if delta_h > 0 and kwh2 >= kwh1:
                            kw = round((kwh2 - kwh1) / delta_h, 3)
                            kw_series.append({'ts': last_raw_dt.strftime('%H:%M'), 'kw': kw})

        cursor.close()
        conn.close()

        return jsonify({'rows': [dict(r) for r in rows], 'kw_series': kw_series, 'period': period})

    except Error as e:
        return jsonify({'error': str(e)}), 500


@app.route('/api/machine/<table_name>/stats', methods=['GET'])
def get_machine_stats(table_name):
    try:
        conn = get_connection()
        cursor = conn.cursor(dictionary=True)
        today = datetime.now().date()

        cursor.execute(f"""
            SELECT
                MAX(CAST(kwh AS DECIMAL(20,6))) - MIN(CAST(kwh AS DECIMAL(20,6))) AS total_kwh_today,
                MIN(created_at) AS first_ts,
                MAX(created_at) AS last_ts
            FROM `{table_name}`
            WHERE DATE(created_at) = %s
              AND kwh IS NOT NULL AND kwh != ''
        """, (today,))
        summary = cursor.fetchone()
        current_kw = calc_kw(cursor, table_name)

        cursor.close()
        conn.close()

        return jsonify({
            'total_kwh_today': float(summary['total_kwh_today']) if summary and summary['total_kwh_today'] else 0,
            'current_kw': current_kw,
            'summary': summary
        })

    except Error as e:
        return jsonify({'error': str(e)}), 500


# ============================================
# RUN
# ============================================
if __name__ == '__main__':
    app.run(debug=True, host='0.0.0.0', port=5000)
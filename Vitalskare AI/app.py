from flask import Flask, render_template, request, jsonify, session, redirect, url_for
from flask_socketio import SocketIO, emit, join_room
from flask_cors import CORS
import sqlite3
import hashlib
import secrets
from datetime import datetime, timedelta
import json
import random
from threading import Thread
from concurrent.futures import ThreadPoolExecutor
import time
import base64
import os
import google.generativeai as genai
from io import BytesIO
import traceback

# Register datetime adapter for SQLite (fixes Python 3.12 deprecation warnings)
# Don't add 'Z' suffix - SQLite needs plain ISO format for datetime comparisons
sqlite3.register_adapter(datetime, lambda dt: dt.isoformat())
sqlite3.register_converter('timestamp', lambda b: datetime.fromisoformat(b.decode()))

app = Flask(__name__)
app.config['SECRET_KEY'] = 'vitalskarai-secret-key-2025'  # Fixed key for session persistence
app.config['UPLOAD_FOLDER'] = 'uploads'
app.config['SESSION_COOKIE_HTTPONLY'] = False  # Allow JS to access session
app.config['SESSION_COOKIE_SAMESITE'] = 'Lax'  # Allow cross-site session access
CORS(app, supports_credentials=True)
socketio = SocketIO(app, cors_allowed_origins="*", manage_session=False)

# Configure Gemini API (replace with your API key)
GEMINI_API_KEY = os.environ.get('GEMINI_API_KEY', 'AIzaSyC-SQdSjEsNc8fjMMcDersCoA8M5J3Qr0I')
genai.configure(api_key=GEMINI_API_KEY)

# ThreadPoolExecutor for background tasks
executor = ThreadPoolExecutor(max_workers=5)


def generate_with_fallback(content, model_names=None):
    """Try a list of model names until one succeeds.

    `content` may be a string or a list (for multimodal calls). Returns
    the response.text on success, or raises the last exception on failure.
    """
    if model_names is None:
        model_names = [
            'gemini-2.5-flash',      # Primary model (user's current model)
            'gemini-1.5-flash',      # Fast, stable fallback
            'gemini-1.5-pro',        # More capable alternative
        ]

    last_exc = None
    for name in model_names:
        try:
            model = genai.GenerativeModel(name)
            resp = model.generate_content(content)
            # Some SDKs return object with .text
            if hasattr(resp, 'text'):
                return resp.text
            # Fallback: try str()
            return str(resp)
        except Exception as e:
            print(f"Model {name} failed: {e}")
            last_exc = e

    # If none succeeded, raise
    raise last_exc


def extract_json_from_text(text: str):
    """Try to extract the first JSON object/array from a piece of text.

    Returns the JSON string if found, otherwise raises ValueError.
    This is tolerant to leading/trailing text around the JSON block.
    """
    if not text or not isinstance(text, str):
        raise ValueError('Empty or non-string text')

    # Find the first JSON opening bracket
    start = None
    for i, ch in enumerate(text):
        if ch in '{[':
            start = i
            open_ch = ch
            break
    if start is None:
        raise ValueError('No JSON object/array start found')

    # Find matching closing bracket
    stack = []
    pairs = {'{': '}', '[': ']'}
    for i in range(start, len(text)):
        ch = text[i]
        if ch in '{[':
            stack.append(ch)
        elif ch in '}]':
            if not stack:
                # unmatched closing; skip
                continue
            last = stack.pop()
            if pairs.get(last) != ch:
                # mismatched brackets - continue scanning
                continue
            if not stack:
                # found matching end
                return text[start:i+1]

    raise ValueError('No complete JSON block found')


def normalize_probability(val):
    """Normalize various probability formats into a float 0.0-1.0 or None.

    Accepts: 'high', '75%', '0.8', '80', 0.8, None etc.
    Returns None when no sensible numeric mapping can be made.
    """
    if val is None:
        return None
    try:
        s = str(val).strip()
    except Exception:
        return None
    if not s:
        return None
    s_low = s.lower()
    # percentage like '75%'
    if s_low.endswith('%'):
        try:
            return float(s_low.strip('%')) / 100.0
        except Exception:
            return None

    # common verbal mappings
    mapping = {
        'very high': 0.95,
        'high': 0.85,
        'medium': 0.5,
        'moderate': 0.5,
        'low': 0.2,
        'very low': 0.1,
        'unlikely': 0.1,
        'likely': 0.75
    }
    if s_low in mapping:
        return mapping[s_low]

    # plain numeric values
    try:
        f = float(s_low)
        # if user provided 0-1, keep; if 1-100, assume percent
        if 0.0 <= f <= 1.0:
            return f
        if 1.0 < f <= 100.0:
            return f / 100.0
    except Exception:
        pass

    return None


def clean_time_to_onset(val):
    """Make time_to_onset human-friendly and avoid empty 'hours' or stray punctuation."""
    if val is None:
        return 'unknown'
    try:
        s = str(val).strip()
    except Exception:
        return 'unknown'
    # remove excessive punctuation
    s = s.replace('?', '').strip()
    if not s:
        return 'unknown'
    s_low = s.lower()
    # keep numeric-containing values (e.g., '2-4 hours', '3 hours')
    if any(ch.isdigit() for ch in s_low):
        return s
    # map common labels
    if s_low in ('immediate', 'now', 'minutes', 'hours', 'days'):
        return s_low
    return s

# Create uploads folder
os.makedirs(app.config['UPLOAD_FOLDER'], exist_ok=True)

# ============= ALERT ROUTING FUNCTIONS =============

def assign_alert_to_doctor(patient_id, alert_id, alert_type):
    """Assign alert to a random available doctor in the same department/specialty."""
    conn = get_db()
    c = conn.cursor()
    
    # Get patient's department and name
    c.execute("SELECT department, name FROM patients WHERE id = ?", (patient_id,))
    patient_row = c.fetchone()
    if not patient_row:
        conn.close()
        return None
    
    patient_dept = patient_row['department']
    patient_name = patient_row['name']
    
    # Get all available doctors in the same department
    c.execute("""
        SELECT id, full_name FROM users 
        WHERE role = 'doctor' AND specialization = ? AND availability = 'available'
        ORDER BY RANDOM() LIMIT 1
    """, (patient_dept,))
    
    doctor_row = c.fetchone()
    
    if not doctor_row:
        # If no doctors available in that dept, get any available doctor
        c.execute("""
            SELECT id, full_name FROM users 
            WHERE role = 'doctor' AND availability = 'available'
            ORDER BY RANDOM() LIMIT 1
        """)
        doctor_row = c.fetchone()
    
    if not doctor_row:
        print(f"âš ï¸  [ALERT NOT ASSIGNED] No available doctors for alert #{alert_id}")
        conn.close()
        return None
    
    doctor_id = doctor_row['id']
    doctor_name = doctor_row['full_name']
    
    # Create routing entry with explicit timestamp
    c.execute("""
        INSERT INTO alert_routing (alert_id, patient_id, assigned_doctor_id, assigned_at, status)
        VALUES (?, ?, ?, ?, ?)
    """, (alert_id, patient_id, doctor_id, datetime.now(), 'pending'))
    
    conn.commit()
    conn.close()
    
    # Print assignment message to terminal
    print(f"""
â•”â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•—
â•‘ ðŸš¨ NEW CRITICAL ALERT ASSIGNED                            â•‘
â• â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•£
â•‘ Alert ID: {alert_id}
â•‘ Alert Type: {alert_type}
â•‘ Patient: {patient_name} (ID: {patient_id})
â•‘ Department: {patient_dept}
â•‘
â•‘ âœ… Assigned To: {doctor_name}
â•‘    Action Required: Acknowledge within 5 minutes
â•‘    or alert will escalate to next doctor
â•‘
â•‘ â° Time: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}
â•šâ•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•
""")
    
    return doctor_id

def escalate_alert(alert_id, alert_routing_id):
    """Escalate unacknowledged alert to next available doctor in same department."""
    conn = get_db()
    c = conn.cursor()
    
    # Get current routing info
    c.execute("""
        SELECT ar.patient_id, ar.assigned_doctor_id, ar.escalation_count, a.alert_type, a.message
        FROM alert_routing ar
        JOIN alerts a ON ar.alert_id = a.id
        WHERE ar.id = ?
    """, (alert_routing_id,))
    
    routing_row = c.fetchone()
    if not routing_row:
        conn.close()
        return False
    
    patient_id = routing_row['patient_id']
    current_doctor_id = routing_row['assigned_doctor_id']
    escalation_count = routing_row['escalation_count']
    alert_type = routing_row['alert_type']
    alert_message = routing_row['message']
    
    # Get current doctor's name
    c.execute("SELECT full_name FROM users WHERE id = ?", (current_doctor_id,))
    current_doctor = c.fetchone()
    current_doctor_name = current_doctor['full_name'] if current_doctor else f"Doctor {current_doctor_id}"
    
    # Get patient's name and department
    c.execute("SELECT name, department FROM patients WHERE id = ?", (patient_id,))
    patient_row = c.fetchone()
    patient_name = patient_row['name'] if patient_row else f"Patient {patient_id}"
    patient_dept = patient_row['department']
    
    # Find next available doctor (excluding current one)
    c.execute("""
        SELECT id, full_name FROM users 
        WHERE role = 'doctor' AND specialization = ? AND id != ?
        AND availability = 'available'
        ORDER BY RANDOM() LIMIT 1
    """, (patient_dept, current_doctor_id))
    
    doctor_row = c.fetchone()
    
    if not doctor_row:
        # If no other doctors available, try any available doctor
        c.execute("""
            SELECT id, full_name FROM users 
            WHERE role = 'doctor' AND id != ? AND availability = 'available'
            ORDER BY RANDOM() LIMIT 1
        """, (current_doctor_id,))
        doctor_row = c.fetchone()
    
    if not doctor_row:
        print(f"âš ï¸  [ESCALATION FAILED] Alert #{alert_id} ({alert_type}) for {patient_name}: No other doctors available!")
        conn.close()
        return False
    
    next_doctor_id = doctor_row['id']
    next_doctor_name = doctor_row['full_name']
    
    # Update routing with escalation - reset status to 'pending' and update assigned_at
    # This allows continuous escalation if the new doctor also doesn't acknowledge
    c.execute("""
        UPDATE alert_routing 
        SET escalated_to_doctor_id = ?, escalation_count = escalation_count + 1, 
            assigned_doctor_id = ?, assigned_at = ?, status = 'pending'
        WHERE id = ?
    """, (next_doctor_id, next_doctor_id, datetime.now(), alert_routing_id))
    
    conn.commit()
    conn.close()
    
    # Print escalation message to terminal
    print(f"""
â•”â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•—
â•‘ ðŸ”„ ALERT ESCALATED - Doctor Did Not Acknowledge           â•‘
â• â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•£
â•‘ Alert ID: {alert_id}
â•‘ Alert Type: {alert_type}
â•‘ Patient: {patient_name} (ID: {patient_id})
â•‘ Message: {alert_message[:50]}...
â•‘
â•‘ âŒ Previous Doctor: {current_doctor_name}
â•‘    Status: Did not acknowledge for 5+ minutes
â•‘
â•‘ âœ… New Doctor Assigned: {next_doctor_name}
â•‘    Escalation #: {escalation_count + 1}
â•‘
â•‘ â° Time: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}
â•šâ•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•
""")
    
    # Notify the new doctor via WebSocket
    socketio.emit('alert_escalated', {
        'alert_id': alert_id,
        'patient_id': patient_id,
        'escalation_count': escalation_count + 1,
        'assigned_to': next_doctor_id,
        'alert_type': alert_type
    }, to=None)
    
    return True

def create_alert_with_routing(patient_id, alert_type, priority, message, conn=None, c=None):
    """
    Create an alert and automatically assign it to a random available doctor 
    in the patient's department for intelligent alert routing.
    Can accept existing connection/cursor to avoid locking issues.
    """
    close_after = False
    if conn is None:
        conn = get_db()
        c = conn.cursor()
        close_after = True
    
    # Create alert
    c.execute("""
        INSERT INTO alerts (patient_id, alert_type, priority, message, created_at, acknowledged)
        VALUES (?, ?, ?, ?, ?, 0)
    """, (patient_id, alert_type, priority, message, datetime.now()))
    
    alert_id = c.lastrowid
    conn.commit()
    
    # If we're using provided connection, don't close it
    if close_after:
        conn.close()
        # Now assign to doctor with fresh connection
        doctor_id = assign_alert_to_doctor(patient_id, alert_id, alert_type)
        
        # Notify assigned doctor via WebSocket
        if doctor_id:
            socketio.emit('new_alert_assigned', {
                'alert_id': alert_id,
                'patient_id': patient_id,
                'alert_type': alert_type,
                'priority': priority,
                'message': message,
                'assigned_to_doctor_id': doctor_id
            }, to=None)
    else:
        # Connection will be closed by caller
        # Just call assign_alert_to_doctor inline
        c.execute("SELECT department FROM patients WHERE id = ?", (patient_id,))
        patient_row = c.fetchone()
        if patient_row:
            patient_dept = patient_row['department']
            c.execute("""
                SELECT id FROM users 
                WHERE role = 'doctor' AND specialization = ? AND availability = 'available'
                ORDER BY RANDOM() LIMIT 1
            """, (patient_dept,))
            
            doctor_row = c.fetchone()
            if not doctor_row:
                c.execute("""
                    SELECT id FROM users 
                    WHERE role = 'doctor' AND availability = 'available'
                    ORDER BY RANDOM() LIMIT 1
                """)
                doctor_row = c.fetchone()
            
            if doctor_row:
                doctor_id = doctor_row['id']
                c.execute("""
                    INSERT INTO alert_routing (alert_id, patient_id, assigned_doctor_id, assigned_at, status)
                    VALUES (?, ?, ?, ?, ?)
                """, (alert_id, patient_id, doctor_id, datetime.now(), 'pending'))
    
    return alert_id

def init_db():
    conn = sqlite3.connect('vitalskarai.db')
    c = conn.cursor()
    
    c.execute('''CREATE TABLE IF NOT EXISTS users (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        username TEXT UNIQUE NOT NULL,
        password TEXT NOT NULL,
        role TEXT NOT NULL,
        full_name TEXT,
        specialization TEXT,
        availability TEXT DEFAULT 'available',
        max_patients INTEGER DEFAULT 10,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )''')
    
    c.execute('''CREATE TABLE IF NOT EXISTS patients (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL,
        age INTEGER,
        gender TEXT,
        blood_group TEXT,
        phone TEXT,
        emergency_contact TEXT,
        medical_history TEXT,
        allergies TEXT,
        chronic_conditions TEXT,
        symptoms TEXT,
        department TEXT,
        assigned_doctor_id INTEGER,
        bed_number TEXT,
        admission_date TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        discharge_date TIMESTAMP,
        status TEXT DEFAULT 'admitted',
        risk_level TEXT DEFAULT 'low',
        stable_since TIMESTAMP,
        discharge_approved INTEGER DEFAULT 0,
        FOREIGN KEY (assigned_doctor_id) REFERENCES users(id)
    )''')
    
    c.execute('''CREATE TABLE IF NOT EXISTS vitals (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        patient_id INTEGER,
        heart_rate INTEGER,
        blood_pressure_sys INTEGER,
        blood_pressure_dia INTEGER,
        oxygen_saturation INTEGER,
        temperature REAL,
        respiratory_rate INTEGER,
        pain_level INTEGER,
        recorded_by INTEGER,
        recorded_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (patient_id) REFERENCES patients(id)
    )''')
    
    c.execute('''CREATE TABLE IF NOT EXISTS alerts (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        patient_id INTEGER,
        alert_type TEXT,
        priority TEXT,
        message TEXT,
        acknowledged INTEGER DEFAULT 0,
        acknowledged_by INTEGER,
        acknowledged_at TIMESTAMP,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (patient_id) REFERENCES patients(id)
    )''')
    
    c.execute('''CREATE TABLE IF NOT EXISTS test_results (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        patient_id INTEGER,
        test_type TEXT,
        test_name TEXT,
        results TEXT,
        ai_analysis TEXT,
        file_path TEXT,
        ordered_by INTEGER,
        completed_by INTEGER,
        status TEXT DEFAULT 'pending',
        urgency TEXT DEFAULT 'routine',
        ordered_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        completed_at TIMESTAMP,
        FOREIGN KEY (patient_id) REFERENCES patients(id)
    )''')
    
    c.execute('''CREATE TABLE IF NOT EXISTS beds (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        bed_number TEXT UNIQUE,
        ward_type TEXT,
        status TEXT DEFAULT 'available',
        patient_id INTEGER,
        FOREIGN KEY (patient_id) REFERENCES patients(id)
    )''')
    
    c.execute('''CREATE TABLE IF NOT EXISTS billing (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        patient_id INTEGER,
        item_type TEXT,
        description TEXT,
        amount REAL,
        quantity INTEGER DEFAULT 1,
        is_suspicious INTEGER DEFAULT 0,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (patient_id) REFERENCES patients(id)
    )''')
    
    c.execute('''CREATE TABLE IF NOT EXISTS predictions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        patient_id INTEGER,
        prediction_type TEXT,
        disease_name TEXT,
        probability REAL,
        time_to_onset TEXT,
        recommendations TEXT,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (patient_id) REFERENCES patients(id)
    )''')
    # Ensure new columns exist for richer AI suggestions
    c.execute("PRAGMA table_info(predictions)")
    existing_cols = [row[1] for row in c.fetchall()]
    if 'triage_action' not in existing_cols:
        try:
            c.execute("ALTER TABLE predictions ADD COLUMN triage_action TEXT")
        except Exception:
            pass
    if 'recommended_tests' not in existing_cols:
        try:
            c.execute("ALTER TABLE predictions ADD COLUMN recommended_tests TEXT")
        except Exception:
            pass
    
    c.execute('''CREATE TABLE IF NOT EXISTS surgeries (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        patient_id INTEGER,
        surgery_type TEXT,
        urgency TEXT,
        surgeon_id INTEGER,
        scheduled_time TIMESTAMP,
        operating_room TEXT,
        status TEXT DEFAULT 'scheduled',
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (patient_id) REFERENCES patients(id)
    )''')
    
    c.execute('''CREATE TABLE IF NOT EXISTS inventory (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        item_name TEXT,
        category TEXT,
        quantity INTEGER,
        reorder_level INTEGER,
        unit_cost REAL,
        last_ordered TIMESTAMP,
        supplier TEXT
    )''')
    
    c.execute('''CREATE TABLE IF NOT EXISTS outbreaks (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        disease_name TEXT,
        patient_count INTEGER,
        detected_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        severity TEXT,
        status TEXT DEFAULT 'active'
    )''')
    
    c.execute('''CREATE TABLE IF NOT EXISTS ai_chat (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        patient_id INTEGER,
        user_id INTEGER,
        message TEXT,
        response TEXT,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (patient_id) REFERENCES patients(id)
    )''')
    
    c.execute('''CREATE TABLE IF NOT EXISTS discharge_requests (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        patient_id INTEGER,
        requested_by TEXT DEFAULT 'AI',
        reason TEXT,
        approved INTEGER DEFAULT 0,
        approved_by INTEGER,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (patient_id) REFERENCES patients(id)
    )''')
    
    # Initialize beds
    c.execute("SELECT COUNT(*) FROM beds")
    if c.fetchone()[0] == 0:
        beds = []
        for i in range(1, 21):
            beds.append((f"ICU-{i}", "ICU", "available", None))
        for i in range(1, 31):
            beds.append((f"GEN-{i}", "General", "available", None))
        c.executemany("INSERT INTO beds (bed_number, ward_type, status, patient_id) VALUES (?, ?, ?, ?)", beds)
    
    # Initialize inventory
    c.execute("SELECT COUNT(*) FROM inventory")
    if c.fetchone()[0] == 0:
        inventory_items = [
            ("Surgical Masks", "PPE", 500, 100, 0.5, None, "MedSupply Co"),
            ("Gloves", "PPE", 1000, 200, 0.2, None, "MedSupply Co"),
            ("Syringes", "Medical Supplies", 300, 50, 0.3, None, "MedEquip Inc"),
            ("IV Bags", "Medical Supplies", 150, 30, 2.5, None, "MedEquip Inc"),
            ("Antibiotics", "Medication", 200, 40, 15.0, None, "PharmaCare"),
            ("Pain Relievers", "Medication", 300, 60, 8.0, None, "PharmaCare"),
        ]
        c.executemany("""INSERT INTO inventory (item_name, category, quantity, reorder_level, 
                        unit_cost, last_ordered, supplier) VALUES (?, ?, ?, ?, ?, ?, ?)""", inventory_items)
    
    c.execute('''CREATE TABLE IF NOT EXISTS protocol_activations (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        patient_id INTEGER,
        protocol_type TEXT,
        activated_by INTEGER,
        activated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        status TEXT DEFAULT 'active',
        notes TEXT,
        FOREIGN KEY (patient_id) REFERENCES patients(id),
        FOREIGN KEY (activated_by) REFERENCES users(id)
    )''')
    
    c.execute('''CREATE TABLE IF NOT EXISTS alert_routing (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        alert_id INTEGER,
        patient_id INTEGER,
        assigned_doctor_id INTEGER,
        assigned_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        acknowledged_at TIMESTAMP,
        escalated_to_doctor_id INTEGER,
        escalation_count INTEGER DEFAULT 0,
        status TEXT DEFAULT 'pending',
        FOREIGN KEY (alert_id) REFERENCES alerts(id),
        FOREIGN KEY (patient_id) REFERENCES patients(id),
        FOREIGN KEY (assigned_doctor_id) REFERENCES users(id),
        FOREIGN KEY (escalated_to_doctor_id) REFERENCES users(id)
    )''')
    
    # Create default admin
    c.execute("SELECT COUNT(*) FROM users WHERE role='admin'")
    if c.fetchone()[0] == 0:
        admin_pass = hashlib.sha256("admin123".encode()).hexdigest()
        c.execute("INSERT INTO users (username, password, role, full_name) VALUES (?, ?, ?, ?)",
                  ("admin", admin_pass, "admin", "System Administrator"))
        
    # Add discharge summaries table
    c.execute('''CREATE TABLE IF NOT EXISTS discharge_summaries (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        patient_id INTEGER,
        patient_name TEXT,
        age INTEGER,
        gender TEXT,
        blood_group TEXT,
        admission_date TEXT,
        discharge_date TEXT,
        length_of_stay TEXT,
        admission_details TEXT,
        hospital_course TEXT,
        diagnoses TEXT,
        procedures_treatments TEXT,
        medications TEXT,
        followup_instructions TEXT,
        discharge_condition TEXT,
        attending_doctor TEXT,
        generated_by INTEGER,
        total_bill REAL,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (patient_id) REFERENCES patients(id),
        FOREIGN KEY (generated_by) REFERENCES users(id)
    )''')

    # Add agent_actions table
    c.execute('''CREATE TABLE IF NOT EXISTS agent_actions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        agent_name TEXT,
        patient_id INTEGER,
        action_type TEXT,
        action_description TEXT,
        auto_executed INTEGER DEFAULT 1,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (patient_id) REFERENCES patients(id)
    )''')
    
    # Medicine Reminders Table
    c.execute("""
    CREATE TABLE IF NOT EXISTS medicines (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    patientid INTEGER,
    name TEXT NOT NULL,
    dosage TEXT NOT NULL,
    frequency INTEGER NOT NULL,
    nextdose TIMESTAMP NOT NULL,
    notes TEXT,
    status TEXT DEFAULT 'pending',
    createdat TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY(patientid) REFERENCES patients(id)
    )""")

# IV Drips Table
    c.execute("""
    CREATE TABLE IF NOT EXISTS ivdrips (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    patientid INTEGER,
    fluidtype TEXT NOT NULL,
    starttime TIMESTAMP NOT NULL,
    driprate REAL NOT NULL,
    totalvolume REAL NOT NULL,
    endtime TIMESTAMP NOT NULL,
    status TEXT DEFAULT 'running',
    createdat TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY(patientid) REFERENCES patients(id)
    )""")

# Vitals Schedule Table
    c.execute("""
        CREATE TABLE IF NOT EXISTS vitalsschedule (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        patientid INTEGER,
    risklevel TEXT NOT NULL,
    frequency INTEGER NOT NULL,
    nextcheck TIMESTAMP NOT NULL,
    createdat TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY(patientid) REFERENCES patients(id)
)""")


    conn.commit()
    conn.close()

init_db()

def get_db():
    conn = sqlite3.connect('vitalskarai.db')
    conn.row_factory = sqlite3.Row
    return conn

def hash_password(password):
    return hashlib.sha256(password.encode()).hexdigest()

def calculate_risk_level(vitals):
    risk_score = 0
    if vitals.get('heart_rate'):
        hr = vitals['heart_rate']
        if hr < 50 or hr > 120:
            risk_score += 3
        elif hr < 60 or hr > 100:
            risk_score += 1
    if vitals.get('blood_pressure_sys'):
        sys = vitals['blood_pressure_sys']
        if sys < 90 or sys > 180:
            risk_score += 3
        elif sys < 100 or sys > 140:
            risk_score += 1
    if vitals.get('oxygen_saturation'):
        spo2 = vitals['oxygen_saturation']
        if spo2 < 90:
            risk_score += 4
        elif spo2 < 95:
            risk_score += 2
    if vitals.get('temperature'):
        temp = vitals['temperature']
        if temp < 95 or temp > 103:
            risk_score += 3
        elif temp < 96 or temp > 100.4:
            risk_score += 1
    if risk_score >= 8:
        return 'critical'
    elif risk_score >= 5:
        return 'high'
    elif risk_score >= 2:
        return 'medium'
    return 'low'

def ai_triage(symptoms):
    symptoms_lower = symptoms.lower()
    if any(word in symptoms_lower for word in ['chest pain', 'heart', 'cardiac', 'palpitation']):
        return 'Cardiology'
    elif any(word in symptoms_lower for word in ['bone', 'fracture', 'joint', 'arthritis']):
        return 'Orthopedics'
    elif any(word in symptoms_lower for word in ['brain', 'stroke', 'seizure', 'paralysis', 'headache']):
        return 'Neurology'
    elif any(word in symptoms_lower for word in ['lung', 'breathing', 'cough', 'pneumonia']):
        return 'Pulmonology'
    elif any(word in symptoms_lower for word in ['stomach', 'abdominal', 'diarrhea', 'nausea']):
        return 'Gastroenterology'
    elif any(word in symptoms_lower for word in ['kidney', 'urine', 'dialysis']):
        return 'Nephrology'
    else:
        return 'General Medicine'


def ai_prediction_agent(patient_id, vitals, symptoms):
    """Generate concise AI predictions for a patient and store them in the predictions table."""
    try:
        import traceback
        print(f"[AI_AGENT] Starting prediction for patient {patient_id}")
        # Build a short, focused prompt asking for 2-3 likely diagnoses, a probability, time-to-onset
        prompt = (
            f"You are a concise clinical AI assistant. Given the patient's symptoms and latest vitals, "
            f"provide up to 3 likely diagnoses or complications, each with a short probability estimate (low/medium/high or %), "
            f"a one-line suggested next step, and an urgency label (routine/urgent/critical).\n\n"
            f"Symptoms: {symptoms}\n"
            f"Latest Vitals: {json.dumps(vitals)}\n\n"
            f"Return the output as JSON array of objects like:"
            f"[{'{'}\"disease_name\": \"...\", \"probability\": \"...\", \"time_to_onset\": \"...\", \"recommendations\": \"...\", \"urgency\": \"...\"{'}'}]")

        try:
            print(f"[AI_AGENT] Sending prompt to model for patient {patient_id} (prompt len={len(prompt)})")
            raw = generate_with_fallback(prompt)
            print(f"[AI_AGENT] Model returned raw output for patient {patient_id} (len={len(raw)})")
            # Try extracting JSON block from raw text when the model returns free-form text
            try:
                json_block = extract_json_from_text(raw)
                preds = json.loads(json_block)
            except Exception as e_json:
                print(f"[AI_AGENT] JSON extraction/parse failed: {e_json}")
                # If parsing fails, set preds to [] so heuristics / fallback run
                preds = []
        except Exception as e:
            print(f"[AI_AGENT] Model or parse error for patient {patient_id}: {e}")
            print(traceback.format_exc())
            # Fallback heuristics
            preds = []
            if vitals.get('oxygen_saturation', 100) < 92:
                preds.append({
                    'disease_name': 'Hypoxemia / Respiratory compromise',
                    'probability': 'high',
                    'time_to_onset': 'immediate',
                    'recommendations': 'Supplemental oxygen and chest imaging',
                    'urgency': 'urgent'
                })
            if vitals.get('temperature', 98.6) > 100.4:
                preds.append({
                    'disease_name': 'Infectious process (possible sepsis)',
                    'probability': 'medium',
                    'time_to_onset': 'hours',
                    'recommendations': 'Obtain blood cultures, start empiric antibiotics as indicated',
                    'urgency': 'urgent'
                })

        # Ensure at least one fallback prediction so UI has something to display
        if not preds:
            default_pred = {
                'disease_name': 'Undifferentiated clinical risk',
                'probability': 'low',
                'time_to_onset': 'hours',
                'recommendations': 'Repeat vitals and reassess; consider basic labs',
                'urgency': 'routine'
            }
            # Use symptom clues to make a slightly more useful fallback
            if 'fever' in symptoms.lower():
                default_pred['disease_name'] = 'Infectious process (non-specific)'
                default_pred['probability'] = 'medium'
                default_pred['recommendations'] = 'Check CBC, blood cultures, start sepsis screening'
                default_pred['urgency'] = 'urgent'
            preds.append(default_pred)

        # Insert parsed predictions into DB
        conn = get_db()
        c = conn.cursor()
        for p in preds[:5]:
            # Extract all fields from AI prediction
            disease = p.get('disease_name') or 'Undifferentiated clinical risk'
            
            # Extract and normalize probability
            probability_raw = p.get('probability')
            probability = normalize_probability(probability_raw)
            
            # Extract and clean time_to_onset
            time_to_onset_raw = p.get('time_to_onset')
            time_to_onset = clean_time_to_onset(time_to_onset_raw)
            
            recommendations = p.get('recommendations') or ''
            triage_action = p.get('triage_action') or p.get('urgency') or 'routine'
            
            # recommended_tests may be returned as list or comma-separated string
            rtests = p.get('recommended_tests')
            if isinstance(rtests, (list, tuple)):
                recommended_tests = ', '.join(rtests)
            else:
                recommended_tests = str(rtests) if rtests is not None else ''

            c.execute(
                """INSERT INTO predictions (patient_id, prediction_type, disease_name, probability, time_to_onset, recommendations, triage_action, recommended_tests)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (patient_id, 'ai_gemini', disease, probability, time_to_onset, recommendations, triage_action, recommended_tests)
            )
        conn.commit()
        conn.close()
    except Exception as e:
        print(f"ai_prediction_agent error for patient {patient_id}: {e}")

# AI AGENTS
@app.route('/api/patients', methods=['GET', 'POST'])
def patients():
    if 'user_id' not in session:
        return jsonify({'error': 'Unauthorized'}), 401

    if request.method == 'POST':
        data = request.json
        department = ai_triage(data.get('symptoms', ''))

        vitals = {
            'heart_rate': data.get('heart_rate', 75),
            'blood_pressure_sys': data.get('blood_pressure_sys', 120),
            'oxygen_saturation': data.get('oxygen_saturation', 98),
            'temperature': data.get('temperature', 98.6),
            'respiratory_rate': data.get('respiratory_rate', 16)
        }
        risk_level = calculate_risk_level(vitals)

        conn = get_db()
        c = conn.cursor()

        bed_number = allocate_bed(risk_level)

        c.execute("""
            INSERT INTO patients (name, age, gender, blood_group, phone, emergency_contact,
                                medical_history, allergies, chronic_conditions, symptoms, 
                                department, bed_number, risk_level, stable_since)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (data['name'], data.get('age'), data.get('gender'), data.get('blood_group'),
              data.get('phone'), data.get('emergency_contact'), data.get('medical_history'),
              data.get('allergies'), data.get('chronic_conditions'), data.get('symptoms'),
              department, bed_number, risk_level, datetime.now()))

        patient_id = c.lastrowid

        if bed_number:
            c.execute("UPDATE beds SET status = 'occupied', patient_id = ? WHERE bed_number = ?",
                     (patient_id, bed_number))

        # Auto-assign doctor
        c.execute("""SELECT id FROM users WHERE role = 'doctor' 
                    AND specialization LIKE ? AND availability = 'available'
                    ORDER BY RANDOM() LIMIT 1""", (f"%{department}%",))
        doctor = c.fetchone()
        if not doctor:
            c.execute("""SELECT id FROM users WHERE role = 'doctor' 
                        AND availability = 'available' ORDER BY RANDOM() LIMIT 1""")
            doctor = c.fetchone()

        if doctor:
            c.execute("UPDATE patients SET assigned_doctor_id = ? WHERE id = ?", 
                     (doctor['id'], patient_id))

        # Add admission billing
        c.execute("""INSERT INTO billing (patient_id, item_type, description, amount)
                    VALUES (?, ?, ?, ?)""",
                  (patient_id, 'Admission', 'Hospital Admission Fee', 500.00))

        if bed_number:
            bed_cost = 1000 if 'ICU' in bed_number else 300
            c.execute("""INSERT INTO billing (patient_id, item_type, description, amount)
                        VALUES (?, ?, ?, ?)""",
                      (patient_id, 'Room', f'Bed {bed_number} - Daily Rate', bed_cost))
            

        conn.commit()
        conn.close()

        socketio.emit('new_patient', {'patient_id': patient_id, 'name': data['name']})

        # Generate AI predictions asynchronously
        try:
            # Use SocketIO's background task helper which integrates with the server
            socketio.start_background_task(ai_prediction_agent, patient_id, vitals, data.get('symptoms', ''))
        except Exception as e:
            print(f"Failed to start prediction background task: {e}")

        return jsonify({'success': True, 'patient_id': patient_id, 'department': department})

    # GET request
    conn = get_db()
    c = conn.cursor()

    if session['role'] == 'doctor':
        c.execute("""
            SELECT p.*, u.full_name as doctor_name 
            FROM patients p
            LEFT JOIN users u ON p.assigned_doctor_id = u.id
            WHERE p.assigned_doctor_id = ? AND p.status = 'admitted'
            ORDER BY p.risk_level DESC, p.admission_date DESC
        """, (session['user_id'],))
    else:
        c.execute("""
            SELECT p.*, u.full_name as doctor_name 
            FROM patients p
            LEFT JOIN users u ON p.assigned_doctor_id = u.id
            WHERE p.status = 'admitted'
            ORDER BY p.risk_level DESC, p.admission_date DESC
        """)

    patients = [dict(row) for row in c.fetchall()]
    conn.close()

    return jsonify(patients)

def calc_next_dose_time(current_time, frequency):
    """Calculate next dose time based on frequency (1-4 times per day)"""
    hours_interval = {1: 24, 2: 12, 3: 8, 4: 6}
    hours = hours_interval.get(frequency, 24)
    return current_time + timedelta(hours=hours)

def calc_iv_endtime(starttime, driprate, totalvolume):
    """
    Calculate IV drip end time
    driprate: drops per minute
    totalvolume: total ml
    Assuming 20 drops = 1 ml (standard drip factor)
    """
    total_drops = totalvolume * 20
    total_minutes = total_drops / driprate
    return starttime + timedelta(minutes=total_minutes)

def get_vitals_frequency(risklevel):
    """Return vitals check frequency based on risk level"""
    frequency_map = {
        'low': 2,      # 2 times per day
        'medium': 4,   # 4 times per day
        'high': 7,     # 7 times per day
        'critical': 12 # 12 times per day (every 2 hours)
    }
    return frequency_map.get(risklevel.lower(), 2)

def calc_next_vitals_time(current_time, risklevel):
    """Calculate next vitals check time based on risk level"""
    frequency = get_vitals_frequency(risklevel)
    hours_interval = 24 / frequency
    return current_time + timedelta(hours=hours_interval)


def code_blue_predictor(patient_id, vitals, conn=None, c=None):
    """Predicts cardiac arrest 30-60 min before"""
    if not vitals:
        return False
        
    risk_factors = 0
    warnings = []

    if vitals.get('heart_rate'):
        hr = vitals['heart_rate']
        if hr < 40 or hr > 140:
            risk_factors += 3
            warnings.append(f"Critical heart rate: {hr} bpm")
        elif hr < 50 or hr > 120:
            risk_factors += 1
            warnings.append(f"Abnormal heart rate: {hr} bpm")

    if vitals.get('blood_pressure_sys'):
        sys = vitals['blood_pressure_sys']
        if sys < 80:
            risk_factors += 3
            warnings.append(f"Critical hypotension: {sys} mmHg")

    if vitals.get('oxygen_saturation'):
        spo2 = vitals['oxygen_saturation']
        if spo2 < 85:
            risk_factors += 4
            warnings.append(f"Critical hypoxia: {spo2}%")

    if risk_factors >= 5:
        try:
            message = f"ðŸš¨ CODE BLUE RISK: Cardiac arrest predicted within 30-60 minutes. {', '.join(warnings)}"
            create_alert_with_routing(patient_id, 'code_blue_prediction', 'critical', message)
            socketio.emit('code_blue_alert', {'patient_id': patient_id, 'warnings': warnings})
            return True
        except Exception as e:
            print(f"âŒ Error in code_blue_predictor: {e}")
            return False
    return False

def allocate_bed(risk_level):
    conn = get_db()
    c = conn.cursor()
    ward_type = 'ICU' if risk_level in ['critical', 'high'] else 'General'
    c.execute("SELECT bed_number FROM beds WHERE status = 'available' AND ward_type = ? LIMIT 1", 
              (ward_type,))
    result = c.fetchone()
    conn.close()
    if result:
        return result['bed_number']
    if ward_type == 'ICU':
        conn = get_db()
        c = conn.cursor()
        c.execute("SELECT bed_number FROM beds WHERE status = 'available' LIMIT 1")
        result = c.fetchone()
        conn.close()
        if result:
            return result['bed_number']
    return None

def auto_order_tests(symptoms, vitals):
    tests = []
    symptoms_lower = symptoms.lower()
    tests.append({'test': 'Complete Blood Count (CBC)', 'urgency': 'routine'})
    tests.append({'test': 'Basic Metabolic Panel', 'urgency': 'routine'})
    
    if 'chest pain' in symptoms_lower or 'heart' in symptoms_lower:
        tests.append({'test': 'Troponin I', 'urgency': 'STAT'})
        tests.append({'test': 'ECG', 'urgency': 'STAT'})
        tests.append({'test': 'Chest X-ray', 'urgency': 'urgent'})
    
    if any(word in symptoms_lower for word in ['headache', 'stroke', 'seizure']):
        tests.append({'test': 'CT Scan Brain', 'urgency': 'STAT'})
    
    if vitals.get('oxygen_saturation', 100) < 95:
        tests.append({'test': 'Chest X-ray', 'urgency': 'urgent'})
        tests.append({'test': 'Arterial Blood Gas', 'urgency': 'urgent'})
    
    if vitals.get('temperature', 98.6) > 100.4:
        tests.append({'test': 'Blood Culture', 'urgency': 'urgent'})
        tests.append({'test': 'Urinalysis', 'urgency': 'routine'})
    
    return tests

@app.route('/api/medicines', methods=['GET'])
def get_medicines():
    """Get all medicines for a patient or all patients"""
    if 'user_id' not in session:
        return jsonify(error="Unauthorized"), 401
    
    patientid = request.args.get('patientid')
    conn = get_db()
    c = conn.cursor()
    
    if patientid:
        c.execute("""
            SELECT m.*, p.name as patientname 
            FROM medicines m 
            JOIN patients p ON m.patientid = p.id 
            WHERE m.patientid = ? 
            ORDER BY m.nextdose ASC
        """, (patientid,))
    else:
        c.execute("""
            SELECT m.*, p.name as patientname 
            FROM medicines m 
            JOIN patients p ON m.patientid = p.id 
            WHERE m.status = 'pending'
            ORDER BY m.nextdose ASC
        """)
    
    medicines = [dict(row) for row in c.fetchall()]
    conn.close()
    return jsonify(medicines)

@app.route('/api/ivdrips', methods=['GET'])
def get_ivdrips():
    """Get all active IV drips"""
    if 'user_id' not in session:
        return jsonify(error="Unauthorized"), 401
    
    patientid = request.args.get('patientid')
    conn = get_db()
    c = conn.cursor()
    
    if patientid:
        c.execute("""
            SELECT i.*, p.name as patientname 
            FROM ivdrips i 
            JOIN patients p ON i.patientid = p.id 
            WHERE i.patientid = ? 
            ORDER BY i.starttime DESC
        """, (patientid,))
    else:
        c.execute("""
            SELECT i.*, p.name as patientname 
            FROM ivdrips i 
            JOIN patients p ON i.patientid = p.id 
            WHERE i.status = 'running'
            ORDER BY i.endtime ASC
        """)
    
    drips = [dict(row) for row in c.fetchall()]
    conn.close()
    return jsonify(drips)

@app.route('/api/ivdrips', methods=['POST'])
def add_ivdrip():
    """Start a new IV drip"""
    if 'user_id' not in session:
        return jsonify(error="Unauthorized"), 401
    
    data = request.json
    required_fields = ['patientid', 'fluidtype', 'driprate', 'totalvolume']
    
    if not all(field in data for field in required_fields):
        return jsonify(error="Missing required fields"), 400
    
    try:
        # Parse start time or use current time
        if 'starttime' in data and data['starttime']:
            starttime = datetime.fromisoformat(data['starttime'].replace('Z', '+00:00'))
        else:
            starttime = datetime.now()
        
        # Calculate end time
        endtime = calc_iv_endtime(
            starttime,
            float(data['driprate']),
            float(data['totalvolume'])
        )
        
        conn = get_db()
        c = conn.cursor()
        
        c.execute("""
            INSERT INTO ivdrips (patientid, fluidtype, starttime, driprate, totalvolume, endtime, status) 
            VALUES (?, ?, ?, ?, ?, ?, 'running')
        """, (
            data['patientid'],
            data['fluidtype'],
            starttime,
            data['driprate'],
            data['totalvolume'],
            endtime
        ))
        
        dripid = c.lastrowid
        conn.commit()
        
        # Create initial alert
        create_alert_with_routing(
            data['patientid'],
            'ivdrip_started',
            'medium',
            f"IV Drip started: {data['fluidtype']} - Expected completion at {endtime.strftime('%H:%M')}",
            conn=conn,
            c=c
        )
        
        conn.close()
        
        # Notify via WebSocket
        socketio.emit('ivdrip_started', {
            'dripid': dripid,
            'patientid': data['patientid'],
            'fluidtype': data['fluidtype'],
            'endtime': endtime.isoformat()
        })
        
        return jsonify(success=True, dripid=dripid, endtime=endtime.isoformat())
    
    except Exception as e:
        print(f"Error starting IV drip: {e}")
        return jsonify(error=str(e)), 500

@app.route('/api/vitals-schedule', methods=['GET'])
def get_vitals_schedule():
    """Get vitals schedule for patients"""
    if 'user_id' not in session:
        return jsonify(error="Unauthorized"), 401
    
    conn = get_db()
    c = conn.cursor()
    
    c.execute("""
        SELECT vs.*, p.name as patientname, p.risk_level 
        FROM vitalsschedule vs 
        JOIN patients p ON vs.patientid = p.id 
        WHERE p.status = 'admitted'
        ORDER BY vs.nextcheck ASC
    """)
    
    schedules = [dict(row) for row in c.fetchall()]
    conn.close()
    return jsonify(schedules)

@app.route('/api/vitals-schedule/initialize', methods=['POST'])
def initialize_vitals_schedule():
    """Initialize vitals schedule for all admitted patients"""
    if 'user_id' not in session or session.get('role') not in ['admin', 'nurse']:
        return jsonify(error="Unauthorized"), 401
    try:
        update_vitals_schedule_after_recording(data['patientid'])
    except:
        pass
    try:
        conn = get_db()
        c = conn.cursor()
        
        # Get all admitted patients
        c.execute("SELECT id, risk_level FROM patients WHERE status = 'admitted'")
        patients = c.fetchall()
        
        now = datetime.now()
        initialized = 0
        
        for patient in patients:
            patientid = patient['id']
            risklevel = patient['risk_level'] or 'low'
            frequency = get_vitals_frequency(risklevel)
            nextcheck = calc_next_vitals_time(now, risklevel)
            
            # Check if schedule exists
            c.execute("SELECT id FROM vitalsschedule WHERE patientid = ?", (patientid,))
            if not c.fetchone():
                c.execute("""
                    INSERT INTO vitalsschedule (patientid, risklevel, frequency, nextcheck) 
                    VALUES (?, ?, ?, ?)
                """, (patientid, risklevel, frequency, nextcheck))
                initialized += 1
        # Update vitals schedule after recording vitals

        conn.commit()
        conn.close()
        
        return jsonify(success=True, initialized=initialized)
    
    except Exception as e:
        print(f"Error initializing vitals schedule: {e}")
        return jsonify(error=str(e)), 500
    
    

def update_vitals_schedule_after_recording(patientid):
    """Update vitals schedule after nurse records vitals"""
    conn = get_db()
    c = conn.cursor()
    
    c.execute("SELECT risk_level FROM patients WHERE id = ?", (patientid,))
    patient = c.fetchone()
    
    if patient:
        risklevel = patient['risk_level'] or 'low'
        frequency = get_vitals_frequency(risklevel)
        now = datetime.now()
        nextcheck = calc_next_vitals_time(now, risklevel)
        
        c.execute("SELECT id FROM vitalsschedule WHERE patientid = ?", (patientid,))
        if c.fetchone():
            c.execute("""
                UPDATE vitalsschedule 
                SET risklevel = ?, frequency = ?, nextcheck = ? 
                WHERE patientid = ?
            """, (risklevel, frequency, nextcheck, patientid))
        else:
            c.execute("""
                INSERT INTO vitalsschedule (patientid, risklevel, frequency, nextcheck) 
                VALUES (?, ?, ?, ?)
            """, (patientid, risklevel, frequency, nextcheck))
        
        conn.commit()
    
    conn.close()

@app.route('/api/vitals-schedule/<int:patientid>/update', methods=['POST'])
def update_vitals_schedule(patientid):
    """Update vitals schedule when vitals are recorded or risk level changes"""
    if 'user_id' not in session:
        return jsonify(error="Unauthorized"), 401
    
    try:
        conn = get_db()
        c = conn.cursor()
        
        # Get patient risk level
        c.execute("SELECT risklevel FROM patients WHERE id = ?", (patientid,))
        patient = c.fetchone()
        
        if not patient:
            conn.close()
            return jsonify(error="Patient not found"), 404
        
        risklevel = patient['risklevel'] or 'low'
        frequency = get_vitals_frequency(risklevel)
        now = datetime.now()
        nextcheck = calc_next_vitals_time(now, risklevel)
        
        # Update or insert schedule
        c.execute("SELECT id FROM vitalsschedule WHERE patientid = ?", (patientid,))
        if c.fetchone():
            c.execute("""
                UPDATE vitalsschedule 
                SET risklevel = ?, frequency = ?, nextcheck = ? 
                WHERE patientid = ?
            """, (risklevel, frequency, nextcheck, patientid))
        else:
            c.execute("""
                INSERT INTO vitalsschedule (patientid, risklevel, frequency, nextcheck) 
                VALUES (?, ?, ?, ?)
            """, (patientid, risklevel, frequency, nextcheck))
        
        conn.commit()
        conn.close()
        
        return jsonify(success=True, nextcheck=nextcheck.isoformat())
    
    except Exception as e:
        print(f"Error updating vitals schedule: {e}")
        return jsonify(error=str(e)), 500

@app.route('/api/ivdrips/<int:dripid>/stop', methods=['POST'])
def stop_ivdrip(dripid):
    """Mark IV drip as stopped/completed"""
    if 'user_id' not in session:
        return jsonify(error="Unauthorized"), 401
    
    try:
        conn = get_db()
        c = conn.cursor()
        
        c.execute("UPDATE ivdrips SET status = 'completed' WHERE id = ?", (dripid,))
        conn.commit()
        conn.close()
        
        socketio.emit('ivdrip_stopped', {'dripid': dripid})
        
        return jsonify(success=True)
    
    except Exception as e:
        print(f"Error stopping IV drip: {e}")
        return jsonify(error=str(e)), 500

@app.route('/api/medicines', methods=['POST'])
def add_medicine():
    """Add a new medicine schedule for a patient"""
    if 'user_id' not in session:
        return jsonify(error="Unauthorized"), 401
    
    data = request.json
    required_fields = ['patientid', 'name', 'dosage', 'frequency']
    
    if not all(field in data for field in required_fields):
        return jsonify(error="Missing required fields"), 400
    
    try:
        now = datetime.now()
        nextdose = calc_next_dose_time(now, int(data['frequency']))
        
        conn = get_db()
        c = conn.cursor()
        
        c.execute("""
            INSERT INTO medicines (patientid, name, dosage, frequency, nextdose, notes, status) 
            VALUES (?, ?, ?, ?, ?, ?, 'pending')
        """, (
            data['patientid'],
            data['name'],
            data['dosage'],
            data['frequency'],
            nextdose,
            data.get('notes', '')
        ))
        
        medicineid = c.lastrowid
        conn.commit()
        
        # Create initial alert
        create_alert_with_routing(
            data['patientid'],
            'medicine_scheduled',
            'medium',
            f"Medicine scheduled: {data['name']} ({data['dosage']}) - Next dose at {nextdose.strftime('%H:%M')}",
            conn=conn,
            c=c
        )
        
        conn.close()
        
        # Notify via WebSocket
        socketio.emit('medicine_added', {
            'medicineid': medicineid,
            'patientid': data['patientid'],
            'name': data['name'],
            'nextdose': nextdose.isoformat()
        })
        
        return jsonify(success=True, medicineid=medicineid, nextdose=nextdose.isoformat())
    
    except Exception as e:
        print(f"Error adding medicine: {e}")
        return jsonify(error=str(e)), 500

@app.route('/api/medicines/<int:medicineid>/give', methods=['POST'])
def give_medicine(medicineid):
    """Mark medicine as given and schedule next dose"""
    if 'user_id' not in session:
        return jsonify(error="Unauthorized"), 401
    
    try:
        conn = get_db()
        c = conn.cursor()
        
        c.execute("SELECT * FROM medicines WHERE id = ?", (medicineid,))
        medicine = dict(c.fetchone())
        
        if not medicine:
            conn.close()
            return jsonify(error="Medicine not found"), 404
        
        now = datetime.now()
        nextdose = calc_next_dose_time(now, medicine['frequency'])
        
        # If medicine has frequency, mark as completed. Otherwise mark as pending
        status = 'completed' if medicine['frequency'] else 'pending'
        
        # Update medicine record
        c.execute("""
            UPDATE medicines 
            SET status = ?, nextdose = ? 
            WHERE id = ?
        """, (status, nextdose, medicineid))
        
        conn.commit()
        conn.close()
        
        # Notify via WebSocket
        socketio.emit('medicine_given', {
            'medicineid': medicineid,
            'patientid': medicine['patientid'],
            'nextdose': nextdose.isoformat()
        })
        
        return jsonify(success=True, nextdose=nextdose.isoformat())
    
    except Exception as e:
        print(f"Error giving medicine: {e}")
        return jsonify(error=str(e)), 500

@app.route('/api/medicines/<int:medicineid>', methods=['DELETE'])
def delete_medicine(medicineid):
    """Stop/delete a medicine schedule"""
    if 'user_id' not in session:
        return jsonify(error="Unauthorized"), 401
    
    conn = get_db()
    c = conn.cursor()
    c.execute("DELETE FROM medicines WHERE id = ?", (medicineid,))
    conn.commit()
    conn.close()
    
    return jsonify(success=True)


@app.route('/api/analyze-image', methods=['POST'])
def analyze_image():
    """Analyze image using Google Gemini Vision AI"""
    try:
        if 'image' not in request.files:
            return jsonify({'success': False, 'error': 'No image provided'}), 400
        
        file = request.files['image']
        if file.filename == '':
            return jsonify({'success': False, 'error': 'No file selected'}), 400
        
        # Read image file
        image_data = file.read()
        
        # Convert to base64
        image_base64 = base64.b64encode(image_data).decode('utf-8')
        
        # Determine MIME type
        filename = file.filename.lower()
        if filename.endswith('.jpg') or filename.endswith('.jpeg'):
            mime_type = 'image/jpeg'
        elif filename.endswith('.png'):
            mime_type = 'image/png'
        elif filename.endswith('.gif'):
            mime_type = 'image/gif'
        elif filename.endswith('.webp'):
            mime_type = 'image/webp'
        else:
            mime_type = 'image/jpeg'  # Default to JPEG
        
        # Call Gemini Vision API
        model = genai.GenerativeModel('gemini-2.5-flash')
        
        prompt = """Analyze this image in detail and provide a comprehensive description. Include:
1. Main objects and subjects visible
2. Scene context and environment
3. Color scheme and lighting
4. Any text or signs visible
5. Actions or activities occurring
6. Estimated distance/spatial relationships if applicable
7. Overall context or situation

Be specific, descriptive, and helpful. Speak as if describing to someone who cannot see the image."""
        
        response = model.generate_content([
            {
                "mime_type": mime_type,
                "data": image_base64
            },
            prompt
        ])
        
        description = response.text if hasattr(response, 'text') else str(response)
        
        return jsonify({
            'success': True,
            'description': description,
            'image_analyzed': True
        })
    
    except Exception as e:
        print(f"Image analysis error: {e}")
        print(traceback.format_exc())
        return jsonify({
            'success': False,
            'error': str(e),
            'description': 'Error analyzing image. Please try again.'
        }), 500


@app.route('/api/voice-command', methods=['POST'])
def voice_command():
    """Process natural language voice commands"""
    if 'user_id' not in session:
        return jsonify({'error': 'Unauthorized'}), 401
    
    data = request.json
    command = data.get('command', '').lower().strip()
    
    conn = get_db()
    c = conn.cursor()
    
    try:
        # Command: Show critical patients
        if any(word in command for word in ['critical', 'emergency', 'urgent']):
            c.execute("""SELECT p.*, u.full_name as doctor_name 
                        FROM patients p
                        LEFT JOIN users u ON p.assigned_doctor_id = u.id
                        WHERE p.status = 'admitted' AND p.risk_level IN ('critical', 'high')
                        ORDER BY p.risk_level DESC
                        LIMIT 10""")
            patients = [dict(row) for row in c.fetchall()]
            
            response = f"Found {len(patients)} critical/high-risk patients:\n"
            for p in patients[:3]:
                response += f"• {p['name']} - {p['risk_level'].upper()} - Bed {p['bed_number'] or 'N/A'}\n"
            
            return jsonify({
                'success': True,
                'response': response,
                'data': patients,
                'action': 'show_patients'
            })
        
        # Command: Show all patients / list patients
        elif any(word in command for word in ['show', 'list', 'all', 'patients']):
            c.execute("""SELECT p.*, u.full_name as doctor_name 
                        FROM patients p
                        LEFT JOIN users u ON p.assigned_doctor_id = u.id
                        WHERE p.status = 'admitted'
                        ORDER BY p.risk_level DESC
                        LIMIT 20""")
            patients = [dict(row) for row in c.fetchall()]
            
            return jsonify({
                'success': True,
                'response': f"Showing {len(patients)} admitted patients. Check the patient list.",
                'data': patients,
                'action': 'show_patients'
            })
        
        # Command: Patient status for specific bed/room
        elif 'room' in command or 'bed' in command:
            # Extract bed number from command
            import re
            bed_match = re.search(r'(icu-?\d+|gen-?\d+|\d+)', command, re.IGNORECASE)
            if bed_match:
                bed_number = bed_match.group(1).upper()
                # Normalize bed number format
                if 'ICU' not in bed_number and 'GEN' not in bed_number:
                    # Try both ICU and GEN
                    c.execute("""SELECT p.*, u.full_name as doctor_name 
                                FROM patients p
                                LEFT JOIN users u ON p.assigned_doctor_id = u.id
                                WHERE p.bed_number LIKE ? AND p.status = 'admitted'
                                LIMIT 1""", (f'%{bed_number}%',))
                else:
                    c.execute("""SELECT p.*, u.full_name as doctor_name 
                                FROM patients p
                                LEFT JOIN users u ON p.assigned_doctor_id = u.id
                                WHERE p.bed_number = ? AND p.status = 'admitted'
                                LIMIT 1""", (bed_number,))
                
                patient = c.fetchone()
                if patient:
                    patient = dict(patient)
                    response = f"Patient in {patient['bed_number']}:\n"
                    response += f"Name: {patient['name']}\n"
                    response += f"Risk Level: {patient['risk_level'].upper()}\n"
                    response += f"Doctor: {patient['doctor_name'] or 'Unassigned'}"
                    
                    return jsonify({
                        'success': True,
                        'response': response,
                        'data': [patient],
                        'action': 'show_patient'
                    })
                else:
                    return jsonify({
                        'success': True,
                        'response': f"No patient found in bed {bed_number}",
                        'data': []
                    })
        
        # Command: Order labs/tests
        elif 'order' in command or 'test' in command or 'lab' in command:
            return jsonify({
                'success': True,
                'response': "To order tests, please select a patient first and use the 'Upload Test' button.",
                'action': 'info'
            })
        
        # Command: Show alerts
        elif 'alert' in command:
            c.execute("""SELECT COUNT(*) as count FROM alerts WHERE acknowledged = 0""")
            alert_count = c.fetchone()['count']
            
            return jsonify({
                'success': True,
                'response': f"There are {alert_count} pending alerts. Check the alerts panel.",
                'action': 'show_alerts'
            })
        
        # Command: Dashboard stats
        elif 'stats' in command or 'dashboard' in command:
            c.execute("""SELECT 
                        COUNT(*) as total,
                        SUM(CASE WHEN risk_level = 'critical' THEN 1 ELSE 0 END) as critical
                        FROM patients WHERE status = 'admitted'""")
            stats = dict(c.fetchone())
            
            return jsonify({
                'success': True,
                'response': f"Hospital Status:\nTotal Patients: {stats['total']}\nCritical: {stats['critical']}",
                'data': stats,
                'action': 'show_stats'
            })
        
        else:
            return jsonify({
                'success': False,
                'response': 'Command not recognized. Try:\n• "show critical patients"\n• "patient status room 302"\n• "show all patients"\n• "show alerts"'
            })
    
    except Exception as e:
        print(f"Voice command error: {e}")
        return jsonify({
            'success': False,
            'response': 'Error processing command. Please try again.'
        })
    finally:
        conn.close()

@app.route('/api/patients/<int:patient_id>/vitals', methods=['POST'])
def record_vitals(patient_id):
    if 'user_id' not in session:
        return jsonify({'error': 'Unauthorized'}), 401
    
    data = request.json
    conn = get_db()
    c = conn.cursor()
    
    # Record vitals
    c.execute("""
        INSERT INTO vitals (patient_id, heart_rate, blood_pressure_sys, blood_pressure_dia,
                          oxygen_saturation, temperature, respiratory_rate, pain_level, recorded_by)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, (patient_id, data.get('heart_rate'), data.get('blood_pressure_sys'),
          data.get('blood_pressure_dia'), data.get('oxygen_saturation'),
          data.get('temperature'), data.get('respiratory_rate'),
          data.get('pain_level'), session['user_id']))
    
    risk_level = calculate_risk_level(data)
    
    # âœ… CREATE MULTIPLE ALERTS - One for each abnormal vital
    
    # 1. OXYGEN SATURATION
    spo2 = data.get('oxygen_saturation', 100)
    if spo2 < 85:
        create_alert_with_routing(patient_id, 'vitals', 'critical', 
                   f'ðŸš¨ CRITICAL: Severe hypoxia - SpO2 {spo2}% (< 85%). Immediate intervention required!', conn, c)
    elif spo2 < 90:
        create_alert_with_routing(patient_id, 'vitals', 'critical', 
                   f'âš ï¸ CRITICAL: Oxygen saturation {spo2}% (< 90%). Administer oxygen immediately!', conn, c)
    elif spo2 < 95:
        create_alert_with_routing(patient_id, 'vitals', 'high', 
                   f'âš ï¸ WARNING: Low oxygen saturation {spo2}% (< 95%). Monitor closely.', conn, c)
    
    # 2. HEART RATE
    if data.get('heart_rate'):
        hr = data['heart_rate']
        if hr < 40:
            c.execute("""INSERT INTO alerts (patient_id, alert_type, priority, message)
                        VALUES (?, ?, ?, ?)""",
                      (patient_id, 'vitals', 'critical', 
                       f'ðŸš¨ CRITICAL: Severe bradycardia - HR {hr} bpm (< 40). Risk of cardiac arrest!'))
        elif hr > 150:
            c.execute("""INSERT INTO alerts (patient_id, alert_type, priority, message)
                        VALUES (?, ?, ?, ?)""",
                      (patient_id, 'vitals', 'critical', 
                       f'ðŸš¨ CRITICAL: Severe tachycardia - HR {hr} bpm (> 150). Check for cardiac issues!'))
        elif hr < 50:
            c.execute("""INSERT INTO alerts (patient_id, alert_type, priority, message)
                        VALUES (?, ?, ?, ?)""",
                      (patient_id, 'vitals', 'high', 
                       f'âš ï¸ WARNING: Bradycardia - HR {hr} bpm (< 50). Monitor cardiac status.'))
        elif hr > 120:
            c.execute("""INSERT INTO alerts (patient_id, alert_type, priority, message)
                        VALUES (?, ?, ?, ?)""",
                      (patient_id, 'vitals', 'high', 
                       f'âš ï¸ WARNING: Tachycardia - HR {hr} bpm (> 120). Investigate cause.'))
        elif hr > 100:
            c.execute("""INSERT INTO alerts (patient_id, alert_type, priority, message)
                        VALUES (?, ?, ?, ?)""",
                      (patient_id, 'vitals', 'medium', 
                       f'â„¹ï¸ NOTICE: Elevated heart rate - HR {hr} bpm (> 100). Continue monitoring.'))
    
    # 3. BLOOD PRESSURE (NEW!)
    if data.get('blood_pressure_sys'):
        sys = data['blood_pressure_sys']
        dia = data.get('blood_pressure_dia', 0)
        
        if sys < 70 or dia < 40:
            c.execute("""INSERT INTO alerts (patient_id, alert_type, priority, message)
                        VALUES (?, ?, ?, ?)""",
                      (patient_id, 'vitals', 'critical', 
                       f'ðŸš¨ CRITICAL: Severe hypotension - BP {sys}/{dia} mmHg. Risk of shock!'))
        elif sys > 180 or dia > 120:
            c.execute("""INSERT INTO alerts (patient_id, alert_type, priority, message)
                        VALUES (?, ?, ?, ?)""",
                      (patient_id, 'vitals', 'critical', 
                       f'ðŸš¨ CRITICAL: Hypertensive crisis - BP {sys}/{dia} mmHg (> 180/120). Risk of stroke!'))
        elif sys < 90 or dia < 60:
            c.execute("""INSERT INTO alerts (patient_id, alert_type, priority, message)
                        VALUES (?, ?, ?, ?)""",
                      (patient_id, 'vitals', 'high', 
                       f'âš ï¸ WARNING: Hypotension - BP {sys}/{dia} mmHg (< 90/60). Monitor for shock.'))
        elif sys > 140 or dia > 90:
            c.execute("""INSERT INTO alerts (patient_id, alert_type, priority, message)
                        VALUES (?, ?, ?, ?)""",
                      (patient_id, 'vitals', 'medium', 
                       f'â„¹ï¸ NOTICE: Elevated BP - {sys}/{dia} mmHg (> 140/90). Monitor blood pressure.'))
    
    # 4. TEMPERATURE
    if data.get('temperature'):
        temp = data['temperature']
        if temp < 95:
            c.execute("""INSERT INTO alerts (patient_id, alert_type, priority, message)
                        VALUES (?, ?, ?, ?)""",
                      (patient_id, 'vitals', 'critical', 
                       f'ðŸš¨ CRITICAL: Hypothermia - Temperature {temp}Â°F (< 95). Risk of organ failure!'))
        elif temp > 104:
            c.execute("""INSERT INTO alerts (patient_id, alert_type, priority, message)
                        VALUES (?, ?, ?, ?)""",
                      (patient_id, 'vitals', 'critical', 
                       f'ðŸš¨ CRITICAL: Severe hyperthermia - Temperature {temp}Â°F (> 104). Risk of brain damage!'))
        elif temp > 103:
            c.execute("""INSERT INTO alerts (patient_id, alert_type, priority, message)
                        VALUES (?, ?, ?, ?)""",
                      (patient_id, 'vitals', 'high', 
                       f'âš ï¸ WARNING: High fever - Temperature {temp}Â°F (> 103). Administer antipyretics.'))
        elif temp > 100.4:
            c.execute("""INSERT INTO alerts (patient_id, alert_type, priority, message)
                        VALUES (?, ?, ?, ?)""",
                      (patient_id, 'vitals', 'medium', 
                       f'â„¹ï¸ NOTICE: Fever detected - Temperature {temp}Â°F (> 100.4). Monitor for infection.'))
        elif temp < 96:
            c.execute("""INSERT INTO alerts (patient_id, alert_type, priority, message)
                        VALUES (?, ?, ?, ?)""",
                      (patient_id, 'vitals', 'medium', 
                       f'â„¹ï¸ NOTICE: Low temperature - {temp}Â°F (< 96). Keep patient warm.'))
    
    # 5. RESPIRATORY RATE (NEW!)
    if data.get('respiratory_rate'):
        rr = data['respiratory_rate']
        if rr < 8:
            c.execute("""INSERT INTO alerts (patient_id, alert_type, priority, message)
                        VALUES (?, ?, ?, ?)""",
                      (patient_id, 'vitals', 'critical', 
                       f'ðŸš¨ CRITICAL: Severe bradypnea - RR {rr}/min (< 8). Risk of respiratory failure!'))
        elif rr > 30:
            c.execute("""INSERT INTO alerts (patient_id, alert_type, priority, message)
                        VALUES (?, ?, ?, ?)""",
                      (patient_id, 'vitals', 'critical', 
                       f'ðŸš¨ CRITICAL: Severe tachypnea - RR {rr}/min (> 30). Check for respiratory distress!'))
        elif rr < 12:
            c.execute("""INSERT INTO alerts (patient_id, alert_type, priority, message)
                        VALUES (?, ?, ?, ?)""",
                      (patient_id, 'vitals', 'high', 
                       f'âš ï¸ WARNING: Low respiratory rate - RR {rr}/min (< 12). Monitor breathing.'))
        elif rr > 20:
            c.execute("""INSERT INTO alerts (patient_id, alert_type, priority, message)
                        VALUES (?, ?, ?, ?)""",
                      (patient_id, 'vitals', 'medium', 
                       f'â„¹ï¸ NOTICE: Elevated respiratory rate - RR {rr}/min (> 20). Investigate cause.'))
    
    # Update patient risk level and stability
    stable = risk_level == 'low' and all([
        60 <= data.get('heart_rate', 0) <= 100,
        90 <= data.get('blood_pressure_sys', 0) <= 140,
        data.get('oxygen_saturation', 0) >= 95,
        96 <= data.get('temperature', 0) <= 100.4
    ])
    
    if stable:
        c.execute("SELECT stable_since FROM patients WHERE id = ?", (patient_id,))
        patient = c.fetchone()
        if not patient['stable_since']:
            c.execute("UPDATE patients SET stable_since = ? WHERE id = ?",
                     (datetime.now(), patient_id))
    else:
        c.execute("UPDATE patients SET stable_since = NULL WHERE id = ?", (patient_id,))
    
    c.execute("UPDATE patients SET risk_level = ? WHERE id = ?", (risk_level, patient_id))
    
    conn.commit()
    conn.close()  # CLOSE CONNECTION BEFORE CALLING ALERT FUNCTIONS
    
    # Run AI prediction agents AFTER closing connection to avoid locking
    # These functions will create their own connections if needed
    code_blue_predictor(patient_id, data, None, None)
    sepsis_early_warning(patient_id, data, None, None)
    fraud_detection_agent(patient_id)
    
    # Fetch latest symptoms for context and run prediction async
    try:
        conn2 = get_db()
        c2 = conn2.cursor()
        c2.execute("SELECT symptoms FROM patients WHERE id = ?", (patient_id,))
        row = c2.fetchone()
        symptoms = row['symptoms'] if row and row['symptoms'] else ''
        conn2.close()
        socketio.start_background_task(ai_prediction_agent, patient_id, data, symptoms)
    except Exception as e:
        print(f"Failed to start prediction background task after vitals: {e}")

    socketio.emit('vitals_update', {'patient_id': patient_id, 'risk_level': risk_level})
    
    return jsonify({'success': True, 'risk_level': risk_level})


@app.route('/api/patients/<int:patient_id>/tests', methods=['POST'])
def upload_test_result(patient_id):
    if 'user_id' not in session:
        return jsonify({'error': 'Unauthorized'}), 401
    
    if 'file' not in request.files:
        return jsonify({'error': 'No file uploaded'}), 400
    
    file = request.files['file']
    test_type = request.form.get('test_type')
    test_name = request.form.get('test_name')
    
    filename = f"{patient_id}_{int(time.time())}_{file.filename}"
    filepath = os.path.join(app.config['UPLOAD_FOLDER'], filename)
    file.save(filepath)
    
    # AI analysis using Gemini
    ai_analysis = analyze_medical_image(filepath, test_type)
    
    conn = get_db()
    c = conn.cursor()
    
    c.execute("""INSERT INTO test_results (patient_id, test_type, test_name, file_path, 
                ai_analysis, status, ordered_by, completed_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
              (patient_id, test_type, test_name, filepath, ai_analysis, 'completed', 
               session['user_id'], datetime.now()))
    
    # Add billing for test
    test_costs = {
        'X-ray': 200,
        'CT Scan': 800,
        'MRI': 1200,
        'Blood Test': 50,
        'ECG': 100
    }
    cost = test_costs.get(test_type, 150)
    c.execute("""INSERT INTO billing (patient_id, item_type, description, amount)
                VALUES (?, ?, ?, ?)""",
              (patient_id, 'Diagnostic Test', test_name, cost))
    
    # Cost optimization
    cost_optimizer_agent(patient_id, test_name)
    
    conn.commit()
    conn.close()
    
    # ðŸ†• Trigger AI prediction update based on new test results
    executor.submit(predict_with_ai, patient_id)
    
    socketio.emit('test_completed', {'patient_id': patient_id, 'test_name': test_name})
    
    return jsonify({'success': True, 'ai_analysis': ai_analysis})

def predict_with_ai(patient_id):
    """
    AI-powered disease prediction based on patient data and test results.
    Triggered after vitals recording or test upload.
    """
    try:
        conn = get_db()
        c = conn.cursor()
        
        # Get patient data
        c.execute("SELECT * FROM patients WHERE id = ?", (patient_id,))
        patient_row = c.fetchone()
        if not patient_row:
            return
        patient = dict(patient_row)
        
        # Get latest vitals
        c.execute("""SELECT * FROM vitals WHERE patient_id = ? 
                     ORDER BY recorded_at DESC LIMIT 1""", (patient_id,))
        vitals_row = c.fetchone()
        if not vitals_row:
            return
        vitals = dict(vitals_row)
        
        # Get recent tests
        c.execute("""SELECT test_type, test_name, ai_analysis FROM test_results 
                     WHERE patient_id = ? AND status = 'completed'
                     ORDER BY completed_at DESC LIMIT 3""", (patient_id,))
        tests = [dict(row) for row in c.fetchall()]
        
        conn.close()
        
        # Build prompt with test results
        test_context = ""
        if tests:
            test_context = "\n\nRecent Diagnostic Tests:\n"
            for test in tests:
                test_context += f"- {test['test_name']} ({test['test_type']}): {test.get('ai_analysis', 'No analysis')[:200]}\n"
        
        prompt = f"""Analyze this patient and predict likely conditions.

Patient: {patient['name']}, Age {patient['age']}, {patient['gender']}
Symptoms: {patient['symptoms']}
Current Vitals: HR {vitals.get('heart_rate')} bpm, SpO2 {vitals.get('oxygen_saturation')}%, BP {vitals.get('blood_pressure_sys')}/{vitals.get('blood_pressure_dia')}, Temp {vitals.get('temperature')}Â°F
{test_context}

Return JSON with array of predictions. Use ONLY these time values: "immediate", "minutes", "hours", "1-2 days", "2-7 days", "1-2 weeks":
[
  {{
    "disease_name": "Specific condition name",
    "probability": "high/medium/low",
    "time_to_onset": "immediate/minutes/hours/1-2 days/2-7 days/1-2 weeks",
    "recommendations": "Short actionable recommendation",
    "urgency": "critical/high/medium/low"
  }}
]

Only include high probability conditions. Be specific with timeframe."""
        
        try:
            model = genai.GenerativeModel('gemini-1.5-flash-latest')
            response = model.generate_content(prompt)
            ai_text = response.text
            
            # Extract JSON from response
            json_str = extract_json_from_text(ai_text)
            predictions = json.loads(json_str)
            
            # Store predictions
            conn = get_db()
            c = conn.cursor()
            
            for pred in predictions[:3]:
                disease = pred.get('disease_name', 'Unknown Condition')
                probability = normalize_probability(pred.get('probability', 'low'))
                time_raw = pred.get('time_to_onset', 'hours')
                
                # Ensure time_to_onset has a sensible value
                time_to_onset = clean_time_to_onset(time_raw) if time_raw else 'hours'
                if time_to_onset == 'unknown':
                    # Map disease to likely timeframe if AI didn't provide good value
                    disease_lower = disease.lower()
                    if any(x in disease_lower for x in ['sepsis', 'stroke', 'infarction', 'cardiac']):
                        time_to_onset = 'immediate'
                    elif any(x in disease_lower for x in ['infection', 'pneumonia', 'fever']):
                        time_to_onset = 'hours'
                    else:
                        time_to_onset = '1-2 days'
                
                recommendations = pred.get('recommendations', 'Monitor and reassess')
                urgency = pred.get('urgency', 'medium')
                
                c.execute("""INSERT INTO predictions 
                            (patient_id, prediction_type, disease_name, probability, 
                             time_to_onset, recommendations, triage_action)
                            VALUES (?, ?, ?, ?, ?, ?, ?)""",
                         (patient_id, 'ai_gemini', disease, probability, 
                          time_to_onset, recommendations, urgency))
            
            conn.commit()
            conn.close()
            
            print(f"âœ… AI predictions generated for patient {patient_id} with timeframes")
            socketio.emit('prediction_update', {'patient_id': patient_id})
            
        except Exception as e:
            print(f"AI parsing error: {e}")
            
    except Exception as e:
        print(f"Error in predict_with_ai for patient {patient_id}: {e}")

@app.route('/api/patients/<int:patient_id>/discharge', methods=['POST'])
def discharge_patient(patient_id):
    if 'user_id' not in session or session['role'] != 'doctor':
        return jsonify({'error': 'Unauthorized'}), 401
    
    conn = get_db()
    c = conn.cursor()
    
    c.execute("SELECT bed_number FROM patients WHERE id = ?", (patient_id,))
    patient = c.fetchone()
    
    c.execute("""UPDATE patients SET status = 'discharged', discharge_date = ?, discharge_approved = 1
                WHERE id = ?""", (datetime.now(), patient_id))
    
    if patient and patient['bed_number']:
        c.execute("UPDATE beds SET status = 'available', patient_id = NULL WHERE bed_number = ?",
                 (patient['bed_number'],))
    
    conn.commit()
    conn.close()
    
    # Generate discharge summary asynchronously
    print(f"🏥 Starting discharge summary generation for patient {patient_id}")
    socketio.start_background_task(generate_discharge_summary, patient_id, session['user_id'])
    
    socketio.emit('patient_discharged', {'patient_id': patient_id})
    
    return jsonify({'success': True, 'generating_summary': True})

@app.route('/api/patients/<int:patient_id>/discharge-request', methods=['POST'])
def request_discharge(patient_id):
    conn = get_db()
    c = conn.cursor()
    
    data = request.json
    reason = data.get('reason', 'Patient stable for 24+ hours')
    
    c.execute("""INSERT INTO discharge_requests (patient_id, reason)
                VALUES (?, ?)""", (patient_id, reason))
    
    c.execute("""INSERT INTO alerts (patient_id, alert_type, priority, message)
                VALUES (?, ?, ?, ?)""",
              (patient_id, 'discharge_request', 'medium',
               f'Discharge request pending approval. Reason: {reason}'))
    
    conn.commit()
    conn.close()
    
    socketio.emit('discharge_request', {'patient_id': patient_id})
    
    return jsonify({'success': True})

@app.route('/api/patients/<int:patient_id>/discharge-request/<int:request_id>/approve', methods=['POST'])
def approve_discharge(patient_id, request_id):
    if 'user_id' not in session or session['role'] != 'doctor':
        return jsonify({'error': 'Unauthorized'}), 401
    
    conn = get_db()
    c = conn.cursor()
    
    c.execute("""UPDATE discharge_requests SET approved = 1, approved_by = ? WHERE id = ?""",
              (session['user_id'], request_id))
    
    conn.commit()
    conn.close()
    
    return discharge_patient(patient_id)

def generate_discharge_summary(patient_id, discharged_by_user_id):
    """AI-powered discharge summary generation"""
    print(f"📝 Generating discharge summary for patient {patient_id}...")
    
    try:
        conn = get_db()
        c = conn.cursor()
        
        # Get comprehensive patient data
        c.execute("""SELECT p.*, u.full_name as doctor_name 
                    FROM patients p
                    LEFT JOIN users u ON p.assigned_doctor_id = u.id
                    WHERE p.id = ?""", (patient_id,))
        patient_row = c.fetchone()
        
        if not patient_row:
            print(f"❌ Patient {patient_id} not found")
            conn.close()
            return
            
        patient = dict(patient_row)
        
        # Get all vitals
        c.execute("""SELECT * FROM vitals WHERE patient_id = ? 
                    ORDER BY recorded_at ASC""", (patient_id,))
        vitals = [dict(row) for row in c.fetchall()]
        
        # Get all test results
        c.execute("""SELECT * FROM test_results WHERE patient_id = ? 
                    ORDER BY ordered_at DESC""", (patient_id,))
        tests = [dict(row) for row in c.fetchall()]
        
        # Get all predictions/diagnoses
        c.execute("""SELECT * FROM predictions WHERE patient_id = ? 
                    ORDER BY created_at DESC""", (patient_id,))
        predictions = [dict(row) for row in c.fetchall()]
        
        # Get billing info
        c.execute("""SELECT SUM(amount) as total FROM billing WHERE patient_id = ?""", (patient_id,))
        billing_row = c.fetchone()
        total_bill = billing_row['total'] if billing_row and billing_row['total'] else 0
        
        # Calculate length of stay
        try:
            admission = datetime.fromisoformat(str(patient['admission_date']).replace('Z', '+00:00').split('.')[0])
        except:
            admission = datetime.now()
            
        try:
            discharge = datetime.fromisoformat(str(patient['discharge_date']).replace('Z', '+00:00').split('.')[0]) if patient.get('discharge_date') else datetime.now()
        except:
            discharge = datetime.now()
            
        length_of_stay = max((discharge - admission).days, 0)
        
        # Build safe vitals summary
        vitals_summary = "Not recorded"
        if vitals:
            try:
                first_vital = vitals[0]
                vitals_summary = f"HR: {first_vital.get('heart_rate', 'N/A')}, BP: {first_vital.get('blood_pressure_sys', 'N/A')}/{first_vital.get('blood_pressure_dia', 'N/A')}, SpO2: {first_vital.get('oxygen_saturation', 'N/A')}%, Temp: {first_vital.get('temperature', 'N/A')}°F"
            except:
                vitals_summary = "Vitals recorded"
        
        # Build safe tests summary
        tests_summary = []
        for t in tests[:5]:
            try:
                test_name = t.get('test_name', 'Unknown Test')
                test_type = t.get('test_type', 'Lab')
                analysis = t.get('ai_analysis', 'Pending')
                if analysis and len(analysis) > 100:
                    analysis = analysis[:100] + "..."
                tests_summary.append(f"- {test_name} ({test_type}): {analysis}")
            except:
                continue
        
        # Build safe predictions summary
        predictions_summary = []
        for p in predictions[:3]:
            try:
                disease = p.get('disease_name', 'Unknown')
                prob = p.get('probability')
                prob_pct = (prob * 100 if prob is not None else 0)
                predictions_summary.append(f"- {disease}: {prob_pct:.0f}% probability")
            except:
                continue
        
        print(f"📊 Patient data collected: {len(vitals)} vitals, {len(tests)} tests, {len(predictions)} predictions")
        
        # Build AI prompt for comprehensive summary
        prompt = f"""Generate a comprehensive discharge summary for this patient. Be thorough but concise.

**Patient Information:**
- Name: {patient.get('name', 'Unknown')}
- Age: {patient.get('age', 'N/A')}, Gender: {patient.get('gender', 'N/A')}
- Admission Date: {admission.strftime('%B %d, %Y')}
- Discharge Date: {discharge.strftime('%B %d, %Y')}
- Length of Stay: {length_of_stay} days
- Presenting Symptoms: {patient.get('symptoms', 'Not documented')}
- Medical History: {patient.get('medical_history') or 'None documented'}
- Allergies: {patient.get('allergies') or 'None'}
- Chronic Conditions: {patient.get('chronic_conditions') or 'None'}

**Vital Signs Summary:**
- {vitals_summary}
- Total Vital Sign Recordings: {len(vitals)}

**Diagnostic Tests Performed:** {len(tests)} tests
{chr(10).join(tests_summary) if tests_summary else '- No tests recorded'}

**AI Predictions & Diagnoses:**
{chr(10).join(predictions_summary) if predictions_summary else '- No predictions available'}

Generate a professional discharge summary with these sections:

1. **Admission Details**: Why patient was admitted, initial assessment (2-3 sentences)
2. **Hospital Course**: Day-by-day summary of treatment, key events (3-4 sentences)
3. **Diagnoses**: Primary and secondary diagnoses with ICD-10 codes if possible
4. **Procedures & Treatments**: All procedures, medications given, interventions performed
5. **Medications at Discharge**: List medications with dosage and frequency (if any were given)
6. **Follow-up Instructions**: 
   - Follow-up appointments needed (timeframe)
   - Activity restrictions
   - Diet recommendations
   - Warning signs to watch for
7. **Discharge Condition**: Patient's condition at discharge, prognosis, expected recovery

Format each section clearly. Be specific and medical but also understandable."""

        print("🤖 Sending request to AI (Gemini)...")
        
        try:
            # FIXED: Use the correct model name - check your app.py for the model you're already using
            # Try these in order until one works:
            try:
                model = genai.GenerativeModel('gemini-2.5-flash')
                response = model.generate_content(prompt)
            except:
                try:
                    model = genai.GenerativeModel('gemini-1.5-latest')
                    response = model.generate_content(prompt)
                except:
                    model = genai.GenerativeModel('gemini-1.5-pro')
                    response = model.generate_content(prompt)
            
            ai_text = response.text
            
            print(f"✅ AI response received: {len(ai_text)} characters")
            
            # Parse sections from AI response
            sections = {
                'admission_details': '',
                'hospital_course': '',
                'diagnoses': '',
                'procedures_treatments': '',
                'medications': '',
                'followup_instructions': '',
                'discharge_condition': ''
            }
            
            current_section = None
            lines = ai_text.split('\n')
            
            for line in lines:
                line_lower = line.lower().strip()
                
                if 'admission details' in line_lower or 'admission:' in line_lower or '1.' in line and 'admission' in line_lower:
                    current_section = 'admission_details'
                    continue
                elif 'hospital course' in line_lower or 'clinical course' in line_lower or '2.' in line and 'hospital' in line_lower:
                    current_section = 'hospital_course'
                    continue
                elif 'diagnoses' in line_lower or 'diagnosis' in line_lower or '3.' in line and 'diagnos' in line_lower:
                    current_section = 'diagnoses'
                    continue
                elif 'procedures' in line_lower or 'treatments' in line_lower or '4.' in line and 'procedure' in line_lower:
                    current_section = 'procedures_treatments'
                    continue
                elif 'medications' in line_lower or 'prescriptions' in line_lower or '5.' in line and 'medication' in line_lower:
                    current_section = 'medications'
                    continue
                elif 'follow' in line_lower or '6.' in line and 'follow' in line_lower:
                    current_section = 'followup_instructions'
                    continue
                elif 'discharge condition' in line_lower or 'condition at discharge' in line_lower or '7.' in line and 'discharge' in line_lower:
                    current_section = 'discharge_condition'
                    continue
                elif current_section and line.strip():
                    # Skip section headers
                    if not any(keyword in line_lower for keyword in ['**', '##', 'section']):
                        sections[current_section] += line + '\n'
            
            # If parsing failed, put everything in hospital course
            if not any(sections.values()):
                sections['hospital_course'] = ai_text
                print("⚠️ AI response parsing incomplete, using full text in hospital course")
            
            # Store summary in database
            conn = get_db()
            c = conn.cursor()
            
            c.execute("""INSERT INTO discharge_summaries 
                        (patient_id, patient_name, age, gender, blood_group,
                         admission_date, discharge_date, length_of_stay,
                         admission_details, hospital_course, diagnoses,
                         procedures_treatments, medications, followup_instructions,
                         discharge_condition, attending_doctor, generated_by,
                         total_bill, created_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                      (patient_id, 
                       patient.get('name', 'Unknown'),
                       patient.get('age'),
                       patient.get('gender'),
                       patient.get('blood_group'),
                       admission.strftime('%B %d, %Y'),
                       discharge.strftime('%B %d, %Y'),
                       f"{length_of_stay} days",
                       sections['admission_details'].strip(),
                       sections['hospital_course'].strip(), 
                       sections['diagnoses'].strip(),
                       sections['procedures_treatments'].strip(),
                       sections['medications'].strip(),
                       sections['followup_instructions'].strip(),
                       sections['discharge_condition'].strip(),
                       patient.get('doctor_name') or 'Attending Physician',
                       discharged_by_user_id,
                       total_bill,
                       datetime.now()))
            
            summary_id = c.lastrowid
            conn.commit()
            conn.close()
            
            print(f"✅ Discharge summary #{summary_id} saved to database for patient {patient_id}")
            
            # Notify via websocket
            socketio.emit('discharge_summary_ready', {
                'patient_id': patient_id,
                'summary_id': summary_id
            })
            
            print(f"📤 WebSocket notification sent for patient {patient_id}")
            
        except Exception as e:
            print(f"❌ AI summary generation error: {e}")
            traceback.print_exc()
            
            # Create a basic summary if AI fails
            conn = get_db()
            c = conn.cursor()
            
            basic_summary = f"""Patient {patient.get('name', 'Unknown')} was admitted on {admission.strftime('%B %d, %Y')} with presenting symptoms: {patient.get('symptoms', 'Not documented')}.

The patient received appropriate medical care and monitoring during their {length_of_stay}-day hospital stay. Vital signs were regularly recorded and assessed.

Patient was discharged on {discharge.strftime('%B %d, %Y')} in stable condition with instructions for follow-up care.

Discharge Instructions:
- Follow up with primary care physician within 1-2 weeks
- Continue any prescribed medications as directed
- Return to emergency department if symptoms worsen
- Rest and gradual return to normal activities

Patient understood all discharge instructions and was discharged home."""
            
            c.execute("""INSERT INTO discharge_summaries 
                        (patient_id, patient_name, age, gender, blood_group,
                         admission_date, discharge_date, length_of_stay,
                         hospital_course, attending_doctor, generated_by, total_bill, created_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                      (patient_id, 
                       patient.get('name', 'Unknown'),
                       patient.get('age'),
                       patient.get('gender'),
                       patient.get('blood_group'),
                       admission.strftime('%B %d, %Y'),
                       discharge.strftime('%B %d, %Y'),
                       f"{length_of_stay} days",
                       basic_summary,
                       patient.get('doctor_name') or 'Attending Physician',
                       discharged_by_user_id,
                       total_bill,
                       datetime.now()))
            
            summary_id = c.lastrowid
            conn.commit()
            conn.close()
            
            socketio.emit('discharge_summary_ready', {
                'patient_id': patient_id,
                'summary_id': summary_id
            })
            
            print(f"✅ Basic discharge summary #{summary_id} created (AI failed)")
            
    except Exception as e:
        print(f"❌ Error generating discharge summary: {e}")
        traceback.print_exc()


@app.route('/api/patients/<int:patient_id>/discharge-summary')
def get_discharge_summary(patient_id):
    """Get the discharge summary for a patient"""
    if 'user_id' not in session:
        return jsonify({'error': 'Unauthorized'}), 401
    
    conn = get_db()
    c = conn.cursor()
    
    c.execute("SELECT * FROM discharge_summaries WHERE patient_id = ? ORDER BY created_at DESC LIMIT 1", 
              (patient_id,))
    summary_row = c.fetchone()
    
    if not summary_row:
        conn.close()
        return jsonify({'error': 'No summary found'}), 404
    
    summary = dict(summary_row)
    conn.close()
    
    return jsonify(summary)

@app.route('/api/patients/<int:patient_id>/discharge-summary/pdf')
def download_discharge_summary_pdf(patient_id):
    """Download discharge summary as PDF"""
    if 'user_id' not in session:
        return jsonify({'error': 'Unauthorized'}), 401
    
    try:
        from reportlab.lib.pagesizes import letter
        from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
        from reportlab.lib.units import inch
        from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle
        from reportlab.lib import colors
        from reportlab.lib.enums import TA_CENTER
        
        conn = get_db()
        c = conn.cursor()
        
        c.execute("SELECT * FROM discharge_summaries WHERE patient_id = ? ORDER BY created_at DESC LIMIT 1", 
                  (patient_id,))
        summary_row = c.fetchone()
        
        if not summary_row:
            conn.close()
            return jsonify({'error': 'No summary found'}), 404
        
        summary = dict(summary_row)
        conn.close()
        
        # Create PDF in memory
        buffer = BytesIO()
        doc = SimpleDocTemplate(buffer, pagesize=letter, topMargin=0.5*inch, bottomMargin=0.5*inch)
        
        elements = []
        styles = getSampleStyleSheet()
        
        title_style = ParagraphStyle(
            'CustomTitle',
            parent=styles['Heading1'],
            fontSize=24,
            textColor=colors.HexColor('#667eea'),
            spaceAfter=30,
            alignment=TA_CENTER
        )
        
        heading_style = ParagraphStyle(
            'CustomHeading',
            parent=styles['Heading2'],
            fontSize=14,
            textColor=colors.HexColor('#667eea'),
            spaceAfter=12,
            spaceBefore=12
        )
        
        # Title
        elements.append(Paragraph("DISCHARGE SUMMARY", title_style))
        elements.append(Spacer(1, 0.2*inch))
        
        # Hospital info
        elements.append(Paragraph("VitalsKare AI Hospital", styles['Normal']))
        elements.append(Paragraph(f"Generated: {datetime.now().strftime('%B %d, %Y at %I:%M %p')}", styles['Normal']))
        elements.append(Spacer(1, 0.3*inch))
        
        # Patient Information
        elements.append(Paragraph("PATIENT INFORMATION", heading_style))
        patient_data = [
            ['Patient Name:', summary['patient_name']],
            ['Age:', str(summary['age']) if summary['age'] else 'N/A'],
            ['Gender:', summary['gender'] or 'N/A'],
            ['Blood Group:', summary['blood_group'] or 'N/A'],
            ['Admission Date:', summary['admission_date']],
            ['Discharge Date:', summary['discharge_date']],
            ['Length of Stay:', summary['length_of_stay']],
        ]
        
        patient_table = Table(patient_data, colWidths=[2*inch, 4*inch])
        patient_table.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (0, -1), colors.HexColor('#f0f0f0')),
            ('TEXTCOLOR', (0, 0), (-1, -1), colors.black),
            ('ALIGN', (0, 0), (-1, -1), 'LEFT'),
            ('FONTNAME', (0, 0), (0, -1), 'Helvetica-Bold'),
            ('FONTSIZE', (0, 0), (-1, -1), 10),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 8),
            ('TOPPADDING', (0, 0), (-1, -1), 8),
            ('GRID', (0, 0), (-1, -1), 1, colors.grey),
        ]))
        elements.append(patient_table)
        elements.append(Spacer(1, 0.2*inch))
        
        # Add sections
        sections = [
            ('ADMISSION DETAILS', 'admission_details'),
            ('HOSPITAL COURSE', 'hospital_course'),
            ('DIAGNOSES', 'diagnoses'),
            ('PROCEDURES & TREATMENTS', 'procedures_treatments'),
            ('MEDICATIONS AT DISCHARGE', 'medications'),
            ('FOLLOW-UP INSTRUCTIONS', 'followup_instructions'),
            ('DISCHARGE CONDITION', 'discharge_condition'),
        ]
        
        for section_title, section_key in sections:
            if summary.get(section_key):
                elements.append(Paragraph(section_title, heading_style))
                content = summary[section_key].replace('\n', '<br/>')
                elements.append(Paragraph(content, styles['Normal']))
                elements.append(Spacer(1, 0.15*inch))
        
        # Signature
        elements.append(Spacer(1, 0.3*inch))
        elements.append(Paragraph("_" * 50, styles['Normal']))
        elements.append(Paragraph(f"Attending Physician: {summary['attending_doctor']}", styles['Normal']))
        elements.append(Paragraph(f"Generated by VitalsKare AI System", styles['Normal']))
        
        doc.build(elements)
        
        pdf = buffer.getvalue()
        buffer.close()
        
        from flask import make_response
        response = make_response(pdf)
        response.headers['Content-Type'] = 'application/pdf'
        response.headers['Content-Disposition'] = f'attachment; filename=discharge_summary_{patient_id}_{datetime.now().strftime("%Y%m%d")}.pdf'
        
        return response
        
    except Exception as e:
        print(f"PDF generation error: {e}")
        traceback.print_exc()
        return jsonify({'error': f'Failed to generate PDF: {str(e)}'}), 500

@app.route('/api/protocols/activate', methods=['POST'])
def activate_protocol():
    if 'user_id' not in session or session['role'] != 'doctor':
        return jsonify({'error': 'Unauthorized'}), 401
    
    data = request.get_json()
    patient_id = data.get('patient_id')
    protocol_type = data.get('protocol_type', 'sepsis')
    
    if not patient_id:
        return jsonify({'error': 'Missing patient_id'}), 400
    
    conn = get_db()
    c = conn.cursor()
    
    auto_actions = 0
    
    if protocol_type == 'sepsis':
        # Auto-action 1: Update patient risk level to critical
        c.execute("UPDATE patients SET risk_level = 'critical' WHERE id = ?", (patient_id,))
        auto_actions += 1
        
        # Auto-action 2: Create urgent sepsis alert with intelligent routing
        conn.commit()
        conn.close()
        alert_id = create_alert_with_routing(patient_id, 'sepsis', 'critical', 
                                             'Autonomous sepsis protocol activated - Immediate action required!')
        conn = get_db()
        c = conn.cursor()
        auto_actions += 1
        
        # Auto-action 3: Order sepsis bundle tests
        test_mapping = {
            'procalcitonin': 'Procalcitonin (Sepsis Marker)',
            'lactate': 'Lactate Level',
            'blood_cultures': 'Blood Cultures',
            'cbc': 'Complete Blood Count (CBC)'
        }
        for test_type, test_name in test_mapping.items():
            c.execute("""
                INSERT INTO test_results (patient_id, test_type, test_name, status, ordered_by, ordered_at)
                VALUES (?, ?, ?, ?, ?, ?)
            """, (patient_id, test_type, test_name, 'pending', session['user_id'], datetime.now()))
        auto_actions += len(test_mapping)
        
        # Auto-action 4: Create protocol log entry
        c.execute("""
            INSERT INTO protocol_activations (patient_id, protocol_type, activated_by, activated_at, status)
            VALUES (?, ?, ?, ?, ?)
        """, (patient_id, 'sepsis', session['user_id'], datetime.now(), 'active'))
        auto_actions += 1
    
    conn.commit()
    conn.close()
    
    # Notify all connected clients about the alert
    socketio.emit('alert_created', {
        'patient_id': patient_id,
        'protocol_type': protocol_type
    }, to=None)
    
    return jsonify({
        'success': True,
        'auto_actions': auto_actions,
        'protocol_type': protocol_type,
        'message': f'Sepsis protocol activated with {auto_actions} autonomous actions'
    }), 200

@app.route('/api/alerts')
def get_alerts():
    if 'user_id' not in session:
        return jsonify({'error': 'Unauthorized'}), 401
    
    conn = get_db()
    c = conn.cursor()

    if session['role'] == 'doctor':
        # Show alerts assigned to this doctor via alert_routing
        c.execute("""
            SELECT a.*, p.name as patient_name, ar.escalation_count, ar.assigned_at
            FROM alerts a
            LEFT JOIN patients p ON a.patient_id = p.id
            LEFT JOIN alert_routing ar ON a.id = ar.alert_id
            WHERE ar.assigned_doctor_id = ? AND a.acknowledged = 0
            ORDER BY 
                CASE a.priority 
                    WHEN 'critical' THEN 1 
                    WHEN 'high' THEN 2 
                    WHEN 'medium' THEN 3 
                    ELSE 4 END,
                a.created_at DESC
        """, (session['user_id'],))
    else:
        # Admins/nurses see all alerts with routing info
        c.execute("""
            SELECT a.*, p.name as patient_name, ar.escalation_count, ar.assigned_at,
                   u.full_name as assigned_doctor_name
            FROM alerts a
            LEFT JOIN patients p ON a.patient_id = p.id
            LEFT JOIN alert_routing ar ON a.id = ar.alert_id
            LEFT JOIN users u ON ar.assigned_doctor_id = u.id
            WHERE a.acknowledged = 0
            ORDER BY 
                CASE a.priority 
                    WHEN 'critical' THEN 1 
                    WHEN 'high' THEN 2 
                    WHEN 'medium' THEN 3 
                    ELSE 4 END,
                a.created_at DESC
        """)

    alerts = [dict(row) for row in c.fetchall()]
    conn.close()

    return jsonify(alerts)

@app.route('/api/alerts/<int:alert_id>/acknowledge', methods=['POST'])
def acknowledge_alert(alert_id):
    if 'user_id' not in session:
        return jsonify({'error': 'Unauthorized'}), 401
    
    conn = get_db()
    c = conn.cursor()
    c.execute("""UPDATE alerts SET acknowledged = 1, acknowledged_by = ?, acknowledged_at = ?
                WHERE id = ?""", (session['user_id'], datetime.now(), alert_id))
    conn.commit()
    conn.close()
    
    return jsonify({'success': True})

@app.route('/api/dashboard/stats')
def dashboard_stats():
    if 'user_id' not in session:
        return jsonify({'error': 'Unauthorized'}), 401
    
    conn = get_db()
    c = conn.cursor()
    
    if session['role'] == 'doctor':
        c.execute("""
            SELECT 
                COUNT(*) as total_patients,
                SUM(CASE WHEN risk_level = 'critical' THEN 1 ELSE 0 END) as critical_patients,
                SUM(CASE WHEN risk_level = 'high' THEN 1 ELSE 0 END) as high_risk_patients
            FROM patients 
            WHERE assigned_doctor_id = ? AND status = 'admitted'
        """, (session['user_id'],))
    else:
        c.execute("""
            SELECT 
                COUNT(*) as total_patients,
                SUM(CASE WHEN risk_level = 'critical' THEN 1 ELSE 0 END) as critical_patients,
                SUM(CASE WHEN risk_level = 'high' THEN 1 ELSE 0 END) as high_risk_patients
            FROM patients 
            WHERE status = 'admitted'
        """)
    
    stats = dict(c.fetchone())
    
    c.execute("SELECT COUNT(*) as pending_alerts FROM alerts WHERE acknowledged = 0")
    stats['pending_alerts'] = c.fetchone()['pending_alerts']
    
    # Additional stats for admin
    if session['role'] == 'admin':
        c.execute("SELECT COUNT(*) as available_beds FROM beds WHERE status = 'available'")
        stats['available_beds'] = c.fetchone()['available_beds']
        
        c.execute("SELECT SUM(quantity) as low_stock FROM inventory WHERE quantity <= reorder_level")
        stats['low_stock_items'] = c.fetchone()['low_stock'] or 0
        
        c.execute("SELECT COUNT(*) as active_outbreaks FROM outbreaks WHERE status = 'active'")
        stats['active_outbreaks'] = c.fetchone()['active_outbreaks']
    
    conn.close()
    return jsonify(stats)

@app.route('/api/patients/<int:patient_id>')
def get_patient_details(patient_id):
    if 'user_id' not in session:
        return jsonify({'error': 'Unauthorized'}), 401
    
    conn = get_db()
    c = conn.cursor()
    
    c.execute("""SELECT p.*, u.full_name as doctor_name 
                FROM patients p
                LEFT JOIN users u ON p.assigned_doctor_id = u.id
                WHERE p.id = ?""", (patient_id,))
    patient = dict(c.fetchone())
    
    c.execute("""SELECT * FROM vitals WHERE patient_id = ? 
                ORDER BY recorded_at DESC LIMIT 10""", (patient_id,))
    patient['vitals'] = [dict(row) for row in c.fetchall()]
    
    c.execute("""SELECT * FROM predictions WHERE patient_id = ? 
                ORDER BY created_at DESC""", (patient_id,))
    patient['predictions'] = [dict(row) for row in c.fetchall()]
    
    c.execute("""SELECT * FROM test_results WHERE patient_id = ? 
                ORDER BY ordered_at DESC""", (patient_id,))
    patient['tests'] = [dict(row) for row in c.fetchall()]
    
    c.execute("""SELECT * FROM billing WHERE patient_id = ? 
                ORDER BY created_at DESC""", (patient_id,))
    patient['billing'] = [dict(row) for row in c.fetchall()]
    
    c.execute("""SELECT SUM(amount) as total FROM billing WHERE patient_id = ?""", (patient_id,))
    patient['total_bill'] = c.fetchone()['total'] or 0
    
    c.execute("""SELECT * FROM discharge_requests WHERE patient_id = ? 
                AND approved = 0 ORDER BY created_at DESC""", (patient_id,))
    patient['discharge_requests'] = [dict(row) for row in c.fetchall()]
    
    conn.close()
    return jsonify(patient)

@app.route('/api/ai-chat', methods=['POST'])
def ai_chat():
    if 'user_id' not in session:
        return jsonify({'error': 'Unauthorized'}), 401
    
    data = request.json
    patient_id = data.get('patient_id')
    message = data.get('message')
    
    # Get comprehensive patient context
    conn = get_db()
    c = conn.cursor()
    
    # Patient info
    c.execute("SELECT * FROM patients WHERE id = ?", (patient_id,))
    patient = dict(c.fetchone())
    
    # Latest vitals
    c.execute("""SELECT * FROM vitals WHERE patient_id = ? 
                 ORDER BY recorded_at DESC LIMIT 5""", (patient_id,))
    vitals_history = [dict(row) for row in c.fetchall()]
    
    # Recent test results
    c.execute("""SELECT test_name, ai_analysis, completed_at 
                 FROM test_results WHERE patient_id = ? 
                 AND status = 'completed'
                 ORDER BY completed_at DESC LIMIT 3""", (patient_id,))
    recent_tests = [dict(row) for row in c.fetchall()]
    
    # Active alerts
    c.execute("""SELECT message FROM alerts 
                 WHERE patient_id = ? AND acknowledged = 0 
                 ORDER BY created_at DESC LIMIT 5""", (patient_id,))
    active_alerts = [row['message'] for row in c.fetchall()]
    
    # AI predictions
    c.execute("""SELECT disease_name, probability, recommendations 
                 FROM predictions WHERE patient_id = ? 
                 ORDER BY created_at DESC LIMIT 3""", (patient_id,))
    predictions = [dict(row) for row in c.fetchall()]
    
    try:
        # Build concise, human-friendly prompt
        prompt = (
            f"You are a concise, human-like medical assistant for clinicians. Reply in plain language: one short summary sentence (or 2), "
            f"then up to 3 brief bullet recommendations with urgency labels (routine/urgent/critical). Do not add long caveats.\n\n"
            f"Patient summary: {patient.get('name','Unknown')}, age {patient.get('age','N/A')}, gender {patient.get('gender','N/A')}. "
            f"Symptoms: {patient.get('symptoms') or 'N/A'}. Recent vitals: {json.dumps(vitals_history[-1] if vitals_history else {})}.\n\n"
            f"Active alerts: {', '.join(active_alerts) if active_alerts else 'none'}. Recent tests: {', '.join([t.get('test_name','') for t in recent_tests]) or 'none'}.\n\n"
            f"Clinician question: {message}\n\n"
            f"Answer format: Short summary (1-2 sentences). Then bullets: action (urgency) - one-line."
        )

        try:
            ai_response = generate_with_fallback(prompt)
            ai_response = ai_response.strip()
        except Exception as e:
            print(f"âŒ AI Chat model error: {e}")
            ai_response = None

        # Keep assistant concise: trim excessive text
        if len(ai_response.splitlines()) > 20:
            ai_response = '\n'.join(ai_response.splitlines()[:20])
        # Add brief disclaimer only when medication is explicitly asked
        if any(word in message.lower() for word in ['medication', 'drug', 'treatment', 'prescribe', 'dose']):
            ai_response += "\n\nâš ï¸ Disclaimer: Verify dosages and interactions before prescribing."
        
    except Exception as e:
        print(f"âŒ AI Chat Error: {e}")
        if ai_response is None:
            # Short user-facing fallback
            ai_response = (
                "Iâ€™m temporarily unable to reach the AI model. "
                "Please check vitals and tests manually or consult senior staff."
            )
        else:
            ai_response = ai_response or "Iâ€™m temporarily unable to provide a response."
    
    # Save chat history
    c.execute("""INSERT INTO ai_chat (patient_id, user_id, message, response)
                VALUES (?, ?, ?, ?)""",
              (patient_id, session['user_id'], message, ai_response))
    conn.commit()
    conn.close()
    
    return jsonify({'response': ai_response})

# ============================================================================
# ðŸ¤– AGENT ACTIONS - Audit Trail
# ============================================================================

def log_agent_action(agent_name, patient_id, action_type, description, auto_executed=True):
    """Log autonomous agent actions for audit trail and transparency"""
    try:
        conn = get_db()
        c = conn.cursor()
        c.execute("""INSERT INTO agent_actions 
                    (agent_name, patient_id, action_type, action_description, auto_executed)
                    VALUES (?, ?, ?, ?, ?)""",
                 (agent_name, patient_id, action_type, description, auto_executed))
        conn.commit()
        conn.close()
        print(f"âœ… Logged: {agent_name} - {description}")
    except Exception as e:
        print(f"âŒ Error logging agent action: {e}")

def medical_alerts_agent():
    """
    Background agent to monitor medicines, IV drips, and vitals schedules
    Runs every 60 seconds
    """
    while True:
        try:
            time.sleep(60)  # Check every minute
            
            conn = get_db()
            c = conn.cursor()
            now = datetime.now()
            
            # ========== MEDICINE ALERTS ==========
            # Find medicines that are due now or overdue
            c.execute("""
                SELECT m.*, p.name as patientname 
                FROM medicines m 
                JOIN patients p ON m.patientid = p.id 
                WHERE m.nextdose <= ? AND m.status = 'pending'
            """, (now,))
            
            due_medicines = c.fetchall()
            
            for med in due_medicines:
                time_diff = (now - datetime.fromisoformat(med['nextdose'])).total_seconds()
                
                # If due within 5 minutes - send reminder
                if time_diff >= -300 and time_diff < 0:
                    create_alert_with_routing(
                        med['patientid'],
                        'medicine_due_soon',
                        'medium',
                        f"Medicine due in 5 min: {med['name']} ({med['dosage']}) for {med['patientname']}",
                        conn=conn,
                        c=c
                    )
                
                # If overdue by 0-15 minutes - urgent reminder
                elif time_diff >= 0 and time_diff < 900:
                    create_alert_with_routing(
                        med['patientid'],
                        'medicine_due',
                        'high',
                        f"Medicine DUE NOW: {med['name']} ({med['dosage']}) for {med['patientname']}",
                        conn=conn,
                        c=c
                    )
                
                # If missed by 15+ minutes - escalate
                elif time_diff >= 900:
                    create_alert_with_routing(
                        med['patientid'],
                        'medicine_missed',
                        'critical',
                        f"⚠️ MISSED MEDICINE: {med['name']} ({med['dosage']}) for {med['patientname']} - Overdue by {int(time_diff/60)} minutes",
                        conn=conn,
                        c=c
                    )
                    
                    # Mark as missed
                    c.execute("UPDATE medicines SET status = 'missed' WHERE id = ?", (med['id'],))
            
            # ========== IV DRIP ALERTS ==========
            # Find running IV drips
            c.execute("""
                SELECT i.*, p.name as patientname 
                FROM ivdrips i 
                JOIN patients p ON i.patientid = p.id 
                WHERE i.status = 'running'
            """)
            
            active_drips = c.fetchall()
            
            for drip in active_drips:
                endtime = datetime.fromisoformat(drip['endtime'])
                time_remaining = (endtime - now).total_seconds()
                
                # 15 minutes before completion
                if 840 < time_remaining <= 900:  # 14-15 min window
                    create_alert_with_routing(
                        drip['patientid'],
                        'ivdrip_near_end',
                        'medium',
                        f"IV Drip ({drip['fluidtype']}) for {drip['patientname']} will complete in 15 minutes",
                        conn=conn,
                        c=c
                    )
                    
                    socketio.emit('ivdrip_near_end', {
                        'dripid': drip['id'],
                        'patientid': drip['patientid'],
                        'fluidtype': drip['fluidtype']
                    })
                
                # Completion alert
                elif time_remaining <= 0:
                    create_alert_with_routing(
                        drip['patientid'],
                        'ivdrip_complete',
                        'high',
                        f"⚠️ IV Drip ({drip['fluidtype']}) for {drip['patientname']} is COMPLETE - Remove immediately",
                        conn=conn,
                        c=c
                    )
                    
                    socketio.emit('ivdrip_complete', {
                        'dripid': drip['id'],
                        'patientid': drip['patientid'],
                        'fluidtype': drip['fluidtype']
                    })
                    
                    # Mark as needs_removal instead of completed (nurse must acknowledge)
                    c.execute("UPDATE ivdrips SET status = 'needs_removal' WHERE id = ?", (drip['id'],))
            
            # ========== VITALS CHECK ALERTS ==========
            # Find patients whose vitals are due
            c.execute("""
                SELECT vs.*, p.name as patientname 
                FROM vitalsschedule vs 
                JOIN patients p ON vs.patientid = p.id 
                WHERE vs.nextcheck <= ? AND p.status = 'admitted'
            """, (now,))
            
            due_vitals = c.fetchall()
            
            for vital_schedule in due_vitals:
                time_diff = (now - datetime.fromisoformat(vital_schedule['nextcheck'])).total_seconds()
                
                # If due now - send reminder
                if time_diff >= 0 and time_diff < 600:  # Within 10 minutes of being due
                    create_alert_with_routing(
                        vital_schedule['patientid'],
                        'vitals_due',
                        'high',
                        f"Vitals check DUE for {vital_schedule['patientname']} (Risk: {vital_schedule['risklevel']})",
                        conn=conn,
                        c=c
                    )
                
                # If missed by 10+ minutes - escalate
                elif time_diff >= 600:
                    create_alert_with_routing(
                        vital_schedule['patientid'],
                        'vitals_missed',
                        'critical',
                        f"⚠️ MISSED VITALS: {vital_schedule['patientname']} (Risk: {vital_schedule['risklevel']}) - Overdue by {int(time_diff/60)} minutes",
                        conn=conn,
                        c=c
                    )
            
            conn.commit()
            conn.close()
            
        except Exception as e:
            print(f"Medical alerts agent error: {e}")
            traceback.print_exc()

@app.route('/api/agent-actions')
def get_agent_actions():
    """Get recent agent actions for display in UI"""
    if 'user_id' not in session:
        return jsonify({'error': 'Unauthorized'}), 401
    
    try:
        conn = get_db()
        c = conn.cursor()
        
        c.execute("""SELECT aa.*, p.name as patient_name 
                    FROM agent_actions aa
                    LEFT JOIN patients p ON aa.patient_id = p.id
                    WHERE DATE(aa.created_at) = DATE('now')
                    ORDER BY aa.created_at DESC
                    LIMIT 100""")
        
        actions = [dict(row) for row in c.fetchall()]
        conn.close()
        
        return jsonify(actions)
    except Exception as e:
        print(f"âŒ Error fetching agent actions: {e}")
        return jsonify([])  # Return empty array on error


@app.route('/admin/run-predictions-missing', methods=['POST'])
def run_predictions_for_missing():
    """Admin endpoint: trigger AI predictions for patients that have no predictions yet.

    Protected: requires admin role in session.
    Returns count of patients scheduled for prediction.
    """
    if 'user_id' not in session or session.get('role') != 'admin':
        return jsonify({'error': 'Unauthorized'}), 401

    conn = get_db()
    c = conn.cursor()
    # find admitted patients without any prediction rows
    c.execute("""
        SELECT p.id FROM patients p
        WHERE p.status = 'admitted' AND NOT EXISTS (
            SELECT 1 FROM predictions pr WHERE pr.patient_id = p.id
        )
        ORDER BY p.admission_date DESC
        LIMIT 200
    """)
    rows = c.fetchall()
    patient_ids = [r['id'] for r in rows]
    conn.close()

    scheduled = 0
    for pid in patient_ids:
        try:
            # fetch latest vitals & symptoms for context
            conn2 = get_db()
            c2 = conn2.cursor()
            c2.execute("SELECT * FROM vitals WHERE patient_id = ? ORDER BY recorded_at DESC LIMIT 1", (pid,))
            vrow = c2.fetchone()
            if vrow:
                vitals = dict(vrow)
            else:
                vitals = {}
            c2.execute("SELECT symptoms FROM patients WHERE id = ?", (pid,))
            prow = c2.fetchone()
            symptoms = prow['symptoms'] if prow and prow['symptoms'] else ''
            conn2.close()

            socketio.start_background_task(ai_prediction_agent, pid, vitals, symptoms)
            scheduled += 1
        except Exception as e:
            print(f"Failed to schedule prediction for patient {pid}: {e}")

    return jsonify({'scheduled': scheduled, 'patient_count': len(patient_ids)})
@app.route('/api/inventory')
def get_inventory():
    if 'user_id' not in session or session['role'] != 'admin':
        return jsonify({'error': 'Unauthorized'}), 401
    
    conn = get_db()
    c = conn.cursor()
    c.execute("SELECT * FROM inventory ORDER BY category, item_name")
    inventory = [dict(row) for row in c.fetchall()]
    conn.close()
    
    return jsonify(inventory)

@app.route('/api/surgeries')
def get_surgeries():
    if 'user_id' not in session:
        return jsonify({'error': 'Unauthorized'}), 401
    
    conn = get_db()
    c = conn.cursor()
    c.execute("""SELECT s.*, p.name as patient_name, u.full_name as surgeon_name
                FROM surgeries s
                JOIN patients p ON s.patient_id = p.id
                LEFT JOIN users u ON s.surgeon_id = u.id
                WHERE s.status = 'scheduled'
                ORDER BY s.scheduled_time""")
    surgeries = [dict(row) for row in c.fetchall()]
    conn.close()
    
    return jsonify(surgeries)

@app.route('/api/outbreaks')
def get_outbreaks():
    if 'user_id' not in session:
        return jsonify({'error': 'Unauthorized'}), 401
    
    conn = get_db()
    c = conn.cursor()
    c.execute("SELECT * FROM outbreaks WHERE status = 'active' ORDER BY detected_at DESC")
    outbreaks = [dict(row) for row in c.fetchall()]
    conn.close()
    
    return jsonify(outbreaks)

@app.route('/api/mass-casualty/status')
def mass_casualty_status():
    if 'user_id' not in session or session['role'] != 'admin':
        return jsonify({'error': 'Unauthorized'}), 401
    
    status = mass_casualty_coordinator()
    return jsonify(status)

# WebSocket events
@socketio.on('connect')
def handle_connect():
    print('Client connected')

@socketio.on('disconnect')
def handle_disconnect():
    print('Client disconnected')

# Background tasks
def background_agents():
    while True:
        time.sleep(3600)  # Run every hour
        try:
            outbreak_detection_agent()
            supply_chain_agent()
        except Exception as e:
            print(f"Background agent error: {e}")

def check_auto_discharge():
    while True:
        time.sleep(3600)
        try:
            conn = get_db()
            c = conn.cursor()
            threshold = datetime.now() - timedelta(hours=24)
            c.execute("""SELECT id, name, assigned_doctor_id FROM patients 
                        WHERE status = 'admitted' AND stable_since IS NOT NULL 
                        AND stable_since < ?""", (threshold,))
            eligible_patients = c.fetchall()
            
            for patient in eligible_patients:
                # Check if request already exists
                c.execute("""SELECT * FROM discharge_requests 
                            WHERE patient_id = ? AND approved = 0""", (patient['id'],))
                if not c.fetchone():
                    c.execute("""INSERT INTO discharge_requests (patient_id, reason)
                                VALUES (?, ?)""",
                              (patient['id'], 'AI: Patient stable for 24+ hours'))
                    c.execute("""INSERT INTO alerts (patient_id, alert_type, priority, message)
                                VALUES (?, ?, ?, ?)""",
                              (patient['id'], 'discharge_suggestion', 'medium',
                               f"AI Recommendation: Patient {patient['name']} stable for 24+ hours. Review for discharge."))
                    socketio.emit('discharge_suggestion', {
                        'patient_id': patient['id'],
                        'patient_name': patient['name']
                    })
            
            conn.commit()
            conn.close()
        except Exception as e:
            print(f"Auto discharge error: {e}")





def stroke_detection_agent(patient_id, symptoms):
    """Rapid stroke identification using FAST protocol"""
    symptoms_lower = symptoms.lower()
    fast_indicators = {
        'F': any(word in symptoms_lower for word in ['face droop', 'facial weakness', 'asymmetric smile']),
        'A': any(word in symptoms_lower for word in ['arm weakness', 'arm drift', 'unable to raise arm']),
        'S': any(word in symptoms_lower for word in ['speech difficulty', 'slurred speech', 'unable to speak']),
        'T': any(word in symptoms_lower for word in ['sudden', 'acute', 'rapid onset'])
    }
    
    stroke_score = sum(fast_indicators.values())
    
    if stroke_score >= 2:
        conn = get_db()
        c = conn.cursor()
        
        # Create critical alert
        c.execute("""INSERT INTO alerts (patient_id, alert_type, priority, message)
                    VALUES (?, ?, ?, ?)""",
                  (patient_id, 'stroke_detection', 'critical',
                   f"STROKE ALERT: FAST score {stroke_score}/4. Immediate CT scan and neurology consult required."))
        
        # Auto-order CT scan
        c.execute("""INSERT INTO test_results (patient_id, test_type, test_name, urgency, ordered_by)
                    VALUES (?, ?, ?, ?, ?)""",
                  (patient_id, 'imaging', 'CT Scan Brain - STAT', 'STAT', 1))
        
        # Add billing for emergency stroke protocol
        c.execute("""INSERT INTO billing (patient_id, item_type, description, amount)
                    VALUES (?, ?, ?, ?)""",
                  (patient_id, 'Emergency Protocol', 'Stroke Response Team Activation', 500.00))
        
        conn.commit()
        conn.close()
        
        socketio.emit('stroke_alert', {'patient_id': patient_id, 'fast_score': stroke_score})
        return True
    return False

def sepsis_early_warning(patient_id, vitals, conn=None, c=None):
    """Uses qSOFA criteria + AI for sepsis detection"""
    if not vitals:
        return
    
    qsofa_score = 0
    indicators = []
    
    # qSOFA Criteria - safely get values with defaults
    rr = vitals.get('respiratory_rate') or 0
    if rr >= 22:
        qsofa_score += 1
        indicators.append("Tachypnea (RR â‰¥22)")
    
    sbp = vitals.get('blood_pressure_sys') or 120
    if sbp <= 100:
        qsofa_score += 1
        indicators.append("Hypotension (SBP â‰¤100)")
    
    # Additional sepsis indicators
    temp = vitals.get('temperature')
    if temp:
        if temp > 101 or temp < 96.8:
            indicators.append(f"Abnormal temperature: {temp}Â°F")
    
    hr = vitals.get('heart_rate') or 0
    if hr > 90:
        indicators.append(f"Tachycardia: {hr} bpm")
    
    if qsofa_score >= 2 or len(indicators) >= 3:
        # Create alert with routing
        alert_message = f"ðŸš¨ SEPSIS ALERT: qSOFA score {qsofa_score}. Indicators: {', '.join(indicators)}. Start sepsis protocol immediately."
        create_alert_with_routing(patient_id, 'sepsis_warning', 'critical', alert_message)
        
        # Auto-order sepsis workup - need our own connection
        test_conn = get_db()
        test_c = test_conn.cursor()
        
        tests = [
            ('Blood Culture', 'STAT'),
            ('Lactate Level', 'STAT'),
            ('Complete Blood Count', 'STAT'),
            ('Procalcitonin', 'urgent')
        ]
        for test_name, urgency in tests:
            test_c.execute("""INSERT INTO test_results (patient_id, test_type, test_name, urgency, ordered_by)
                        VALUES (?, ?, ?, ?, ?)""",
                      (patient_id, 'lab', test_name, urgency, 1))
        
        # Add billing
        test_c.execute("""INSERT INTO billing (patient_id, item_type, description, amount)
                    VALUES (?, ?, ?, ?)""",
                  (patient_id, 'Emergency Protocol', 'Sepsis Bundle Activation', 750.00))
        
        test_conn.commit()
        test_conn.close()
        
        # Log autonomous action
        log_agent_action('MonitoringAgent', patient_id, 'sepsis_detection',
                        f'Auto-detected sepsis risk (qSOFA: {qsofa_score}, Indicators: {len(indicators)}) and ordered STAT labs',
                        auto_executed=True)
        
        socketio.emit('sepsis_alert', {'patient_id': patient_id, 'qsofa_score': qsofa_score})
        return True
    return False

def outbreak_detection_agent():
    """Monitors patterns across all patients for outbreaks"""
    conn = get_db()
    c = conn.cursor()
    
    # Count patients by symptoms/diagnosis in last 7 days
    c.execute("""
        SELECT symptoms, COUNT(*) as count 
        FROM patients 
        WHERE admission_date >= datetime('now', '-7 days')
        AND status = 'admitted'
        GROUP BY symptoms
        HAVING COUNT(*) >= 3
    """)
    
    potential_outbreaks = c.fetchall()
    
    for outbreak in potential_outbreaks:
        symptoms = outbreak['symptoms']
        count = outbreak['count']
        
        # Check if similar outbreak already detected
        c.execute("""SELECT * FROM outbreaks 
                    WHERE disease_name LIKE ? AND status = 'active'""",
                  (f"%{symptoms[:20]}%",))
        
        if not c.fetchone():
            severity = 'high' if count >= 5 else 'medium'
            c.execute("""INSERT INTO outbreaks (disease_name, patient_count, severity)
                        VALUES (?, ?, ?)""",
                      (symptoms[:50], count, severity))
            
            c.execute("""INSERT INTO alerts (patient_id, alert_type, priority, message)
                        VALUES (?, ?, ?, ?)""",
                      (None, 'outbreak', 'high',
                       f"OUTBREAK DETECTED: {count} patients with similar symptoms in past 7 days: {symptoms[:100]}"))
            
            socketio.emit('outbreak_alert', {'disease': symptoms[:50], 'count': count})
    
    conn.commit()
    conn.close()

def surgery_scheduling_agent(patient_id, surgery_type, urgency):
    """Schedules surgeries based on urgency"""
    conn = get_db()
    c = conn.cursor()
    
    # Find available surgeon
    c.execute("""SELECT id FROM users 
                WHERE role = 'doctor' 
                AND specialization LIKE '%Surgery%'
                AND availability = 'available'
                ORDER BY RANDOM() LIMIT 1""")
    surgeon = c.fetchone()
    
    # Determine time slot
    if urgency == 'emergency':
        scheduled_time = datetime.now() + timedelta(hours=1)
        operating_room = 'OR-Emergency'
    elif urgency == 'urgent':
        scheduled_time = datetime.now() + timedelta(hours=6)
        operating_room = f'OR-{random.randint(1, 5)}'
    else:
        scheduled_time = datetime.now() + timedelta(days=1)
        operating_room = f'OR-{random.randint(1, 5)}'
    
    surgeon_id = surgeon['id'] if surgeon else None
    
    c.execute("""INSERT INTO surgeries (patient_id, surgery_type, urgency, surgeon_id, 
                scheduled_time, operating_room)
                VALUES (?, ?, ?, ?, ?, ?)""",
              (patient_id, surgery_type, urgency, surgeon_id, scheduled_time, operating_room))
    
    c.execute("""INSERT INTO alerts (patient_id, alert_type, priority, message)
                VALUES (?, ?, ?, ?)""",
              (patient_id, 'surgery_scheduled', 'medium',
               f"Surgery scheduled: {surgery_type} at {scheduled_time.strftime('%Y-%m-%d %H:%M')} in {operating_room}"))
    
    # Add billing
    surgery_costs = {
        'emergency': 10000,
        'urgent': 7500,
        'elective': 5000
    }
    c.execute("""INSERT INTO billing (patient_id, item_type, description, amount)
                VALUES (?, ?, ?, ?)""",
              (patient_id, 'Surgery', surgery_type, surgery_costs.get(urgency, 5000)))
    
    conn.commit()
    conn.close()
    
    return scheduled_time

def supply_chain_agent():
    """Monitors inventory and auto-orders supplies"""
    conn = get_db()
    c = conn.cursor()
    
    c.execute("""SELECT * FROM inventory WHERE quantity <= reorder_level""")
    low_stock_items = c.fetchall()
    
    for item in low_stock_items:
        order_quantity = item['reorder_level'] * 3
        
        c.execute("""UPDATE inventory 
                    SET quantity = quantity + ?, last_ordered = ?
                    WHERE id = ?""",
                  (order_quantity, datetime.now(), item['id']))
        
        c.execute("""INSERT INTO alerts (patient_id, alert_type, priority, message)
                    VALUES (?, ?, ?, ?)""",
                  (None, 'supply_order', 'low',
                   f"AUTO-ORDERED: {order_quantity} units of {item['item_name']} from {item['supplier']}"))
        
        socketio.emit('supply_alert', {
            'item': item['item_name'],
            'quantity': order_quantity,
            'supplier': item['supplier']
        })
    
    conn.commit()
    conn.close()

def mass_casualty_coordinator():
    """Activates disaster protocols"""
    conn = get_db()
    c = conn.cursor()
    
    # Count available resources
    c.execute("SELECT COUNT(*) as count FROM beds WHERE status = 'available'")
    available_beds = c.fetchone()['count']
    
    c.execute("SELECT COUNT(*) as count FROM users WHERE role = 'doctor' AND availability = 'available'")
    available_doctors = c.fetchone()['count']
    
    c.execute("SELECT SUM(quantity) as total FROM inventory WHERE category = 'Medical Supplies'")
    supplies = c.fetchone()['total'] or 0
    
    status = {
        'available_beds': available_beds,
        'available_doctors': available_doctors,
        'medical_supplies': supplies,
        'status': 'Ready' if available_beds > 10 else 'Limited Capacity'
    }
    
    conn.close()
    return status

def fraud_detection_agent(patient_id):
    """Analyzes billing patterns for fraud"""
    conn = get_db()
    c = conn.cursor()
    
    # Check for duplicate charges in same day
    c.execute("""
        SELECT description, COUNT(*) as count, SUM(amount) as total
        FROM billing
        WHERE patient_id = ? 
        AND DATE(created_at) = DATE('now')
        GROUP BY description
        HAVING COUNT(*) > 2
    """, (patient_id,))
    
    duplicates = c.fetchall()
    
    for dup in duplicates:
        c.execute("""UPDATE billing 
                    SET is_suspicious = 1 
                    WHERE patient_id = ? AND description = ?""",
                  (patient_id, dup['description']))
        
        c.execute("""INSERT INTO alerts (patient_id, alert_type, priority, message)
                    VALUES (?, ?, ?, ?)""",
                  (patient_id, 'billing_fraud', 'medium',
                   f"Suspicious billing: {dup['description']} charged {dup['count']} times today (${dup['total']:.2f})"))
    
    # Check for unusually high charges
    c.execute("""SELECT SUM(amount) as daily_total FROM billing 
                WHERE patient_id = ? AND DATE(created_at) = DATE('now')""",
              (patient_id,))
    daily_total = c.fetchone()['daily_total'] or 0
    
    if daily_total > 50000:
        c.execute("""INSERT INTO alerts (patient_id, alert_type, priority, message)
                    VALUES (?, ?, ?, ?)""",
                  (patient_id, 'billing_fraud', 'high',
                   f"Unusually high daily charges: ${daily_total:.2f}. Review recommended."))
    
    conn.commit()
    conn.close()

def cost_optimizer_agent(patient_id, test_name):
    """Suggests cost-effective alternatives"""
    alternatives = {
        'MRI': {'alternative': 'CT Scan', 'savings': 500, 'note': 'CT scan may be sufficient for initial assessment'},
        'Brand Antibiotic': {'alternative': 'Generic Antibiotic', 'savings': 200, 'note': 'Same efficacy, lower cost'},
        'Private Room': {'alternative': 'Semi-Private Room', 'savings': 150, 'note': 'Per day savings'}
    }
    
    suggestion = None
    for expensive, alt_data in alternatives.items():
        if expensive.lower() in test_name.lower():
            suggestion = alt_data
            break
    
    if suggestion:
        conn = get_db()
        c = conn.cursor()
        c.execute("""INSERT INTO alerts (patient_id, alert_type, priority, message)
                    VALUES (?, ?, ?, ?)""",
                  (patient_id, 'cost_optimization', 'low',
                   f"Cost Saving: Consider {suggestion['alternative']} instead. Potential savings: ${suggestion['savings']}. {suggestion['note']}"))
        conn.commit()
        conn.close()
        return suggestion
    return None

def analyze_medical_image(image_path, test_type):
    """
    Analyzes medical images (X-ray, CT, MRI) and documents (PDF lab reports)
    Uses Gemini 1.5 Pro for maximum accuracy
    """
    try:
        # âœ… USE PRO MODEL FOR MEDICAL ANALYSIS
        model = genai.GenerativeModel('gemini-2.5-flash')
        
        # Enhanced medical prompt
        prompt = f"""You are an expert medical AI radiologist and pathologist. Analyze this {test_type} carefully.

**ANALYSIS REQUIRED:**

1. **FINDINGS**: List all visible abnormalities, measurements, and significant features
2. **INTERPRETATION**: Clinical significance of findings
3. **DIFFERENTIAL DIAGNOSIS**: Top 3 possible conditions (with confidence %)
4. **RECOMMENDATIONS**: 
   - Additional tests needed
   - Immediate actions required
   - Follow-up timeline
5. **URGENCY LEVEL**: 
   - CRITICAL (immediate intervention within 1 hour)
   - URGENT (intervention within 24 hours)
   - ROUTINE (standard follow-up)

**FORMAT**: Use clear medical terminology. Be specific with measurements and locations.

**IMPORTANT**: If image quality is poor or findings are unclear, state limitations."""

        # Determine file type and process accordingly
        file_extension = image_path.lower().split('.')[-1]
        
        if file_extension == 'pdf':
            # âœ… HANDLE PDF DOCUMENTS (Lab reports, test results)
            import PyPDF2
            
            # Try to extract text from PDF first
            try:
                with open(image_path, 'rb') as pdf_file:
                    pdf_reader = PyPDF2.PdfReader(pdf_file)
                    pdf_text = ""
                    for page in pdf_reader.pages:
                        pdf_text += page.extract_text()
                
                # If text extraction successful, use text-based analysis
                if pdf_text.strip():
                    response = model.generate_content([
                        f"{prompt}\n\n**DOCUMENT TEXT:**\n{pdf_text}"
                    ])
                else:
                    # If no text, treat as image
                    raise Exception("No text in PDF, using image mode")
                    
            except:
                # Upload PDF as file for vision analysis
                uploaded_file = genai.upload_file(image_path)
                response = model.generate_content([prompt, uploaded_file])
                
        else:
            # âœ… HANDLE IMAGES (X-ray, CT, MRI, ECG)
            from PIL import Image
            
            image = Image.open(image_path)
            
            # Add image quality check
            width, height = image.size
            if width < 500 or height < 500:
                quality_note = f"\n\n**NOTE**: Image resolution is {width}x{height}px. Higher resolution recommended for detailed analysis."
            else:
                quality_note = ""
            
            response = model.generate_content([prompt + quality_note, image])
        
        # Extract and format response
        analysis = response.text
        
        # Add metadata
        timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        analysis = f"**AI Analysis Report**\n**Generated:** {timestamp}\n**Model:** Gemini 1.5 Pro\n**Test Type:** {test_type}\n\n{analysis}"
        
        return analysis
        
    except Exception as e:
        error_msg = str(e)
        print(f"âŒ Medical image analysis error: {error_msg}")
        
        # Return helpful error message
        return f"""**AI Analysis Unavailable**

**Error**: {error_msg}

**Possible Solutions**:
1. Check if image file is corrupted
2. Verify file format (supported: JPG, PNG, PDF)
3. Ensure image is clear and properly oriented
4. For PDFs, ensure file is not password-protected

**Manual Review Required**: Please have a qualified medical professional review this test."""

# ROUTES

@app.route('/')
def index():
    if 'user_id' not in session:
        return redirect(url_for('login'))
    return render_template('index.html')

@app.route('/login', methods=['GET', 'POST'])
def login():
    if request.method == 'POST':
        data = request.json
        username = data.get('username')
        password = hash_password(data.get('password'))
        
        conn = get_db()
        c = conn.cursor()
        c.execute("SELECT * FROM users WHERE username = ? AND password = ?", (username, password))
        user = c.fetchone()
        conn.close()
        
        if user:
            session['user_id'] = user['id']
            session['username'] = user['username']
            session['role'] = user['role']
            session['full_name'] = user['full_name']
            return jsonify({'success': True, 'role': user['role'], 'full_name': user['full_name']})
        
        return jsonify({'success': False, 'message': 'Invalid credentials'}), 401
    
    return render_template('login.html')

@app.route('/register', methods=['POST'])
def register():
    data = request.json
    username = data.get('username')
    password = hash_password(data.get('password'))
    role = data.get('role')
    full_name = data.get('full_name')
    specialization = data.get('specialization') if role == 'doctor' else None
    
    conn = get_db()
    c = conn.cursor()
    
    try:
        c.execute("""INSERT INTO users (username, password, role, full_name, specialization)
                    VALUES (?, ?, ?, ?, ?)""",
                  (username, password, role, full_name, specialization))
        conn.commit()
        conn.close()
        return jsonify({'success': True})
    except sqlite3.IntegrityError:
        conn.close()
        return jsonify({'success': False, 'message': 'Username already exists'}), 400

@app.route('/logout')
def logout():
    session.clear()
    return redirect(url_for('login'))


def check_alert_escalation():
    """Check every minute for unacknowledged critical alerts and escalate if needed."""
    while True:
        try:
            time.sleep(60)  # Check every 60 seconds (1 minute)
            
            conn = get_db()
            c = conn.cursor()
            
            # Find alerts that are:
            # 1. Critical priority
            # 2. Unacknowledged
            # 3. More than 5 minutes old (300 seconds)
            # 4. Status is 'pending' (allows continuous escalation)
            
            # Use SQLite datetime comparison with localtime for consistency
            c.execute("""
                SELECT ar.id, ar.alert_id, ar.patient_id, ar.assigned_doctor_id
                FROM alert_routing ar
                JOIN alerts a ON ar.alert_id = a.id
                WHERE a.priority = 'critical' 
                AND a.acknowledged = 0
                AND ar.acknowledged_at IS NULL
                AND ar.status = 'pending'
                AND (julianday(datetime('now', 'localtime')) - julianday(ar.assigned_at)) * 24 * 60 >= 1
                LIMIT 10
            """)
            
            escalation_alerts = c.fetchall()
            
            for alert_row in escalation_alerts:
                routing_id = alert_row['id']
                alert_id = alert_row['alert_id']
                escalate_alert(alert_id, routing_id)
                print(f"â° Alert {alert_id} escalated to next doctor after 1 minutes")
            
            conn.close()
            
        except Exception as e:
            print(f"âŒ Error in escalation check: {e}")

# Start background tasks
Thread(target=background_agents, daemon=True).start()
Thread(target=check_auto_discharge, daemon=True).start()
Thread(target=check_alert_escalation, daemon=True).start()

if __name__ == '__main__':
    print("ðŸ¥ VitalsKare AI Starting...")
    print("ðŸ“ Open: http://127.0.0.1:5002")
    print("ðŸ‘¤ Login: admin / admin123")
    # Run without Flask reloader to keep background tasks stable during testing
    socketio.run(app, debug=False, host='127.0.0.1', port=5002)
    socketio.start_background_task(medical_alerts_agent)
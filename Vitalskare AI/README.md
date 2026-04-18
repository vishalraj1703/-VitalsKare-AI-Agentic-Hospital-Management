# VitalsKare AI - Agentic Hospital Management System

## 📋 Table of Contents
- [Project Overview](#project-overview)
- [Problem Statement](#problem-statement)
- [Solution](#solution)
- [Key Features](#key-features)
- [Architecture](#architecture)
- [Technology Stack](#technology-stack)
- [Project Structure](#project-structure)
- [Installation & Setup](#installation--setup)
- [Quick Start](#quick-start)
- [API Endpoints](#api-endpoints)
- [Database Schema](#database-schema)
- [Usage Guide](#usage-guide)
- [Contributing](#contributing)

---

## 🏥 Project Overview

**VitalsKare AI** is an intelligent, AI-powered hospital management system designed for the Mumbai Hacks hackathon. It leverages Google's Gemini AI to provide real-time patient vitals monitoring, automated alert routing, intelligent diagnostic assistance, and comprehensive hospital workflow management.

The system serves three main user roles:
- **Doctors** - Monitor patients, review vitals, and respond to alerts
- **Nurses** - Record patient vitals and manage patient care
- **Administrators** - Oversee hospital operations and resource allocation

---

## ⚠️ Problem Statement

### Challenges in Traditional Hospital Systems:

1. **Manual Vital Monitoring**
   - Paper-based or time-delayed vital recording
   - No real-time alerts for critical readings
   - Delayed response times to patient emergencies

2. **Inefficient Alert Routing**
   - Alerts reach wrong doctors or specialists
   - No intelligent escalation for unacknowledged alerts
   - Critical alerts get lost in manual notification systems

3. **Limited Clinical Intelligence**
   - Doctors lack AI-assisted diagnostic support
   - No pattern recognition in patient data
   - Manual analysis leads to potential errors

4. **Workflow Inefficiency**
   - Scattered patient information across multiple systems
   - Time-consuming manual record-keeping
   - No integrated communication between staff

5. **Poor Patient Risk Assessment**
   - Difficulty identifying high-risk patients early
   - No predictive analysis for patient deterioration
   - Reactive rather than proactive healthcare

---

## ✅ Solution

### VitalsKare AI Addresses These Issues:

1. **Real-Time Vital Monitoring Dashboard**
   - Live vital signs tracking (Heart Rate, Blood Pressure, O2 Saturation, Temperature, etc.)
   - Automatic threshold-based alerts
   - Historical vital trends and analytics

2. **Intelligent Alert Routing System**
   - Automatic assignment of alerts to appropriate doctors by specialization
   - Smart escalation mechanism for unacknowledged alerts
   - Real-time alert status tracking with timestamps

3. **AI-Powered Clinical Intelligence**
   - Google Gemini AI integration for:
     - Medical text analysis
     - Risk assessment and prediction
     - Diagnostic suggestions
     - Treatment recommendations
   - Natural language processing for clinical notes

4. **Integrated Hospital Workflow**
   - Centralized patient management
   - Real-time communication between staff via WebSocket
   - Automated discharge workflows
   - Patient admission and medical history tracking

5. **Advanced Risk Stratification**
   - Automatic patient risk level calculation (Low, Medium, High, Critical)
   - Critical condition escalation
   - Historical stability tracking

---

## 🎯 Key Features

### For Doctors
- ✅ Real-time patient vital monitoring dashboard
- ✅ Alert acknowledgment and management
- ✅ Medical report generation via AI
- ✅ Patient history and medical records access
- ✅ Discharge approval workflows
- ✅ Availability status management

### For Nurses
- ✅ Quick vital sign data entry
- ✅ Patient list with current status
- ✅ Real-time vital monitoring
- ✅ Critical alert notifications
- ✅ Patient admission/discharge management

### General Features
- ✅ Secure user authentication with role-based access
- ✅ Real-time WebSocket communication
- ✅ Medical file uploads (PDF, Images)
- ✅ Automated risk detection and alerts
- ✅ Multi-model AI fallback (Gemini 2.5 Flash → 1.5 Flash → 1.5 Pro)
- ✅ Responsive UI with modern design
- ✅ Comprehensive audit trail
- ✅ Real-time statistics and metrics

---

## 🏗️ Architecture

### System Architecture Flow

```
┌─────────────────────────────────────────────────────────┐
│                   Frontend (Web UI)                      │
│  HTML/CSS/JavaScript with Real-time WebSocket Updates   │
└──────────────────────┬──────────────────────────────────┘
                       │
                       ↓
┌─────────────────────────────────────────────────────────┐
│                  Flask Web Server                        │
│  - HTTP Routes (GET, POST, PUT, DELETE)                │
│  - WebSocket Events (Real-time Communication)          │
│  - Session Management                                  │
│  - CORS Support                                        │
└──────────┬──────────────────────────────┬───────────────┘
           │                              │
           ↓                              ↓
┌──────────────────────┐      ┌───────────────────────┐
│   SQLite Database    │      │  Google Gemini AI     │
│  - Users             │      │  - Medical Analysis   │
│  - Patients          │      │  - Risk Assessment    │
│  - Vitals            │      │  - Recommendations    │
│  - Alerts            │      └───────────────────────┘
│  - Test Results      │
└──────────────────────┘
```

### Alert Flow System

```
Vital Reading Exceeds Threshold
           ↓
AI Analysis via Gemini
           ↓
Alert Created with Risk Level
           ↓
Automatic Alert Routing to Specialist Doctor
           ↓
Real-time Notification to Doctor
           ↓
5 Minute Escalation Check
           ├→ Acknowledged? → Resolved
           └→ Not Acknowledged? → Escalate to Next Available Doctor
```

---

## 🛠️ Technology Stack

| Category | Technology |
|----------|------------|
| **Backend Framework** | Flask 2.3.3, Flask-SocketIO |
| **Real-time Communication** | WebSocket (Socket.IO) |
| **Database** | SQLite |
| **AI/ML** | Google Generative AI (Gemini) |
| **Frontend** | HTML5, CSS3, JavaScript |
| **Security** | Bcrypt, Cryptography |
| **File Processing** | ReportLab, PyPDF2, Pillow |
| **CORS Support** | Flask-CORS |
| **Async Tasks** | ThreadPoolExecutor, Python Threading |
| **Monitoring** | ClamAV (Anti-virus scanning) |
| **Environment Management** | python-dotenv |

---

## 📁 Project Structure

```
vitalskare-ai/
├── app.py                          # Main Flask application
├── requirements.txt                # Python dependencies
├── vitalskarai.db                 # SQLite database (auto-created)
├── uploads/                        # Medical file uploads
├── static/
│   ├── styles.css                 # Global styles
│   └── [other assets]
├── templates/
│   ├── index.html                 # Doctor dashboard
│   ├── login.html                 # Authentication page
│   └── [other templates]
└── README.md                       # This file
```

---

## ⚙️ Installation & Setup

### Prerequisites
- Python 3.8+
- pip (Python package manager)
- Git

### Step 1: Clone the Repository
```bash
git clone <repository-url>
cd vitalskare-ai
```

### Step 2: Create Virtual Environment
```bash
# Windows
python -m venv venv
venv\Scripts\activate

# macOS/Linux
python3 -m venv venv
source venv/bin/activate
```

### Step 3: Install Dependencies
```bash
pip install -r requirements.txt
```

### Step 4: Configure Environment Variables
Create a `.env` file in the project root:
```env
GEMINI_API_KEY=your_google_gemini_api_key_here
FLASK_ENV=development
FLASK_DEBUG=True
```

**Get your Gemini API Key:**
1. Visit [Google AI Studio](https://makersuite.google.com/app/apikey)
2. Create a new API key
3. Copy and paste it in `.env`

### Step 5: Initialize Database
The database will auto-initialize on first run, but you can manually initialize it:
```bash
python
>>> from app import init_db
>>> init_db()
>>> exit()
```

---

## 🚀 Quick Start

### Running the Application
```bash
# Make sure virtual environment is activated
python app.py
```

### Access the Application
- Open browser and navigate to: `http://localhost:5000`
- Default port: **5000**

### Creating Test Users
The system includes database initialization with default tables. Create users via the registration endpoint or manually via:

```python
from app import add_user
add_user('doctor_username', 'password123', 'doctor', 'Dr. John Doe', 'Cardiology')
add_user('nurse_username', 'password456', 'nurse', 'Nurse Jane', 'General')
```

---

## 🔌 API Endpoints

### Authentication Routes
| Method | Endpoint | Description |
|--------|----------|-------------|
| POST | `/login` | User login |
| POST | `/logout` | User logout |
| POST | `/register` | User registration |
| GET | `/auth-status` | Check authentication status |

### Patient Management
| Method | Endpoint | Description |
|--------|----------|-------------|
| GET | `/api/patients` | Get all patients |
| POST | `/api/patients` | Add new patient |
| GET | `/api/patients/<id>` | Get patient details |
| PUT | `/api/patients/<id>` | Update patient info |
| DELETE | `/api/patients/<id>` | Delete patient |
| GET | `/api/patients/<id>/vitals` | Get patient vitals history |

### Vitals Management
| Method | Endpoint | Description |
|--------|----------|-------------|
| POST | `/api/vitals` | Record new vital signs |
| GET | `/api/vitals/<patient_id>` | Get vital history |
| GET | `/api/vitals/<patient_id>/latest` | Get latest vitals |

### Alert System
| Method | Endpoint | Description |
|--------|----------|-------------|
| GET | `/api/alerts` | Get all alerts |
| POST | `/api/alerts/<id>/acknowledge` | Acknowledge alert |
| GET | `/api/alerts/<id>/history` | Get alert history |
| POST | `/api/alerts/<id>/escalate` | Escalate alert |

### Medical Analysis (AI)
| Method | Endpoint | Description |
|--------|----------|-------------|
| POST | `/api/medical-analysis` | Analyze medical data with AI |
| POST | `/api/risk-assessment` | Get AI risk assessment |
| POST | `/api/upload-medical-file` | Upload medical documents |

### Real-time WebSocket Events
```javascript
// Connect to WebSocket
const socket = io();

// Vital Recording Event
socket.emit('record_vital', {
    patient_id: 1,
    heart_rate: 75,
    blood_pressure: '120/80',
    oxygen_saturation: 98,
    temperature: 37.2
});

// Alert Received Event
socket.on('new_alert', (alert_data) => {
    console.log('New alert:', alert_data);
});

// Patient Status Updated
socket.on('patient_updated', (patient_data) => {
    console.log('Patient status updated:', patient_data);
});
```

---

## 🗄️ Database Schema

### Users Table
```sql
CREATE TABLE users (
    id INTEGER PRIMARY KEY,
    username TEXT UNIQUE NOT NULL,
    password TEXT NOT NULL,
    role TEXT NOT NULL,           -- 'doctor', 'nurse', 'admin'
    full_name TEXT,
    specialization TEXT,           -- Medical specialty
    availability TEXT DEFAULT 'available',
    max_patients INTEGER DEFAULT 10,
    created_at TIMESTAMP
)
```

### Patients Table
```sql
CREATE TABLE patients (
    id INTEGER PRIMARY KEY,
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
    admission_date TIMESTAMP,
    discharge_date TIMESTAMP,
    status TEXT,                   -- 'admitted', 'discharged'
    risk_level TEXT,               -- 'low', 'medium', 'high', 'critical'
    stable_since TIMESTAMP,
    discharge_approved INTEGER
)
```

### Vitals Table
```sql
CREATE TABLE vitals (
    id INTEGER PRIMARY KEY,
    patient_id INTEGER,
    heart_rate INTEGER,
    blood_pressure_sys INTEGER,
    blood_pressure_dia INTEGER,
    oxygen_saturation INTEGER,
    temperature REAL,
    respiratory_rate INTEGER,
    pain_level INTEGER,
    recorded_by INTEGER,           -- User ID (Nurse)
    recorded_at TIMESTAMP
)
```

### Alerts Table
```sql
CREATE TABLE alerts (
    id INTEGER PRIMARY KEY,
    patient_id INTEGER,
    alert_type TEXT,               -- Alert category
    priority TEXT,                 -- 'low', 'medium', 'high', 'critical'
    message TEXT,
    acknowledged INTEGER,
    acknowledged_by INTEGER,        -- Doctor ID
    acknowledged_at TIMESTAMP,
    created_at TIMESTAMP
)
```

### Alert Routing Table
```sql
CREATE TABLE alert_routing (
    id INTEGER PRIMARY KEY,
    alert_id INTEGER,
    patient_id INTEGER,
    assigned_doctor_id INTEGER,
    assigned_at TIMESTAMP,
    acknowledged_at TIMESTAMP,
    escalation_count INTEGER DEFAULT 0,
    status TEXT                    -- 'pending', 'acknowledged', 'resolved'
)
```

### Test Results Table
```sql
CREATE TABLE test_results (
    id INTEGER PRIMARY KEY,
    patient_id INTEGER,
    test_name TEXT,
    result_value TEXT,
    normal_range TEXT,
    test_date TIMESTAMP,
    lab_name TEXT
)
```

---

## 📖 Usage Guide

### Scene 1: Doctor Monitoring Patients

1. **Login as Doctor**
   - Navigate to login page
   - Enter doctor credentials
   - Access dashboard with assigned patients

2. **View Patient Vitals**
   - Click on patient name
   - See real-time vital trends
   - Historical data available on charts

3. **Handle Alerts**
   - Alert notification appears in real-time
   - Review alert details
   - Click "Acknowledge Alert"
   - If unacknowledged for 5 minutes, automatic escalation occurs

4. **Patient Discharge**
   - Mark patient as stable
   - Submit discharge approval
   - System confirms and records discharge date

### Scene 2: Nurse Recording Vitals

1. **Login as Nurse**
   - Access nurse dashboard
   - View list of admitted patients

2. **Record Vital Signs**
   - Click "Record Vitals"
   - Enter vital measurements:
     - Heart Rate (bpm)
     - Blood Pressure (sys/dia)
     - Oxygen Saturation (%)
     - Temperature (°C)
     - Respiratory Rate
     - Pain Level (1-10)
   - Submit

3. **Real-time Alert Generation**
   - System automatically analyzes readings
   - If abnormal, generates alert
   - Alert automatically routed to specialist doctor

### Scene 3: AI Medical Analysis

1. **Submit Medical Data for Analysis**
   ```bash
   curl -X POST http://localhost:5000/api/medical-analysis \
     -H "Content-Type: application/json" \
     -d '{
       "patient_id": 1,
       "symptoms": "High fever, chest pain",
       "medical_history": "Diabetes, Hypertension"
     }'
   ```

2. **Receive AI Recommendations**
   - System uses Gemini AI for analysis
   - Returns risk assessment
   - Provides diagnostic suggestions
   - Recommends tests or treatments

---

## 🔒 Security Features

- **Password Hashing**: Bcrypt encryption for secure password storage
- **Session Management**: Secure session handling with HTTPONLY cookies
- **CORS Protection**: Configured CORS for API security
- **File Validation**: ClamAV anti-virus scanning for uploaded files
- **Input Validation**: Sanitization of all user inputs
- **Role-based Access Control**: Feature access limited by user role
- **Environment Variables**: API keys stored securely in `.env`

---

## 📊 Key Functions Explained

### Alert Assignment Function
```python
def assign_alert_to_doctor(patient_id, alert_id, alert_type):
    """
    Intelligently assign critical alerts to available doctors
    based on patient's department/specialization.
    Returns doctor_id if successful assignment.
    """
```

### Alert Escalation Function
```python
def escalate_alert(alert_id, alert_routing_id):
    """
    Escalate unacknowledged alert to next available doctor
    after 5 minutes. Ensures no critical alerts are missed.
    Updates escalation count for tracking.
    """
```

### AI Medical Analysis
```python
def generate_with_fallback(content, model_names=None):
    """
    Generate medical analysis using Gemini AI with fallback models:
    1. Gemini 2.5 Flash (Primary)
    2. Gemini 1.5 Flash (Fallback)
    3. Gemini 1.5 Pro (Ultimate Fallback)
    """
```

---

## 🐛 Troubleshooting

### Issue: "Gemini API Key not found"
**Solution**: Ensure `.env` file contains valid `GEMINI_API_KEY`

### Issue: "Port 5000 already in use"
**Solution**: 
```bash
# Change port in app.py
app.run(host='localhost', port=5001, debug=True)
```

### Issue: "Database locked error"
**Solution**: Delete `vitalskarai.db` and restart (data will reset)

### Issue: WebSocket connection failed
**Solution**: Ensure `python-socketio` and dependencies are installed correctly

---

## 📝 Development Notes

### Adding New AI Features
The system uses a **fallback model system** for reliability:

```python
def generate_with_fallback(content, model_names=None):
    if model_names is None:
        model_names = [
            'gemini-2.5-flash',  # Try primary first
            'gemini-1.5-flash',  # Then fallback
            'gemini-1.5-pro',    # Ultimate fallback
        ]
```

### JSON Extraction from AI Response
```python
def extract_json_from_text(text: str):
    """
    Safely extract JSON from AI-generated text.
    Handles cases where AI includes explanatory text.
    """
```

### Probability Normalization
```python
def normalize_probability(val):
    """
    Converts various probability formats:
    - 'high' → 0.85
    - '75%' → 0.75
    - '0.8' → 0.8
    """
```

---

## 🚀 Future Enhancements

- [ ] Mobile app integration
- [ ] Predictive patient deterioration models
- [ ] Integration with external EHR systems
- [ ] Advanced reporting and analytics dashboards
- [ ] Telemedicine capabilities
- [ ] Machine learning for pattern recognition
- [ ] Multi-language support
- [ ] Video consultation features

---

## 📄 License

This project is created for Mumbai Hacks Hackathon 2025.

---

## 👥 Contributing

We welcome contributions! Please:
1. Fork the repository
2. Create a feature branch
3. Commit your changes
4. Push to the branch
5. Open a Pull Request

---

## 📞 Support & Contact

For issues, questions, or suggestions:
- Create an issue in the GitHub repository
- Contact the development team

---

## 🙏 Acknowledgments

- **Google Cloud** - Gemini AI API
- **Flask Community** - Web framework
- **Socket.IO** - Real-time communication
- **Mumbai Hacks** - Hackathon platform

---

**Last Updated**: March 2025  
**Version**: 1.0.0  
**Status**: Active Development

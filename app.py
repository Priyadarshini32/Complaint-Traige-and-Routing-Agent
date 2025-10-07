# app.py (FINAL CORRECTED VERSION)
import os
import json
import sqlite3
from flask import Flask, render_template, request, jsonify, g
# werkzeug is used for secure_filename, which is only necessary if you want to save files to disk.
# Since you're reading the file content directly, we'll keep the necessary import but remove the unused one.
from werkzeug.utils import secure_filename 
from google import genai
import imaplib
import email
from email.header import decode_header

# --- Configuration ---
app = Flask(__name__)
DATABASE = 'complaints.db' 
MODEL_NAME = "gemini-2.5-flash" 
UPLOAD_FOLDER = 'uploads'
ALLOWED_EXTENSIONS = {'json'}
app.secret_key = os.environ.get('FLASK_SECRET_KEY', 'dev-secret-change-me')

if not os.path.exists(UPLOAD_FOLDER):
    os.makedirs(UPLOAD_FOLDER)

app.config['UPLOAD_FOLDER'] = UPLOAD_FOLDER

try:
    client = genai.Client()
except Exception as e:
    print(f"Error initializing Google AI Client: {e}. Please set the GEMINI_API_KEY environment variable.")
    client = None

# --- SQLite Database Functions ---

def get_db():
    db = getattr(g, '_database', None)
    if db is None:
        db = g._database = sqlite3.connect(DATABASE)
        db.row_factory = sqlite3.Row
    return db

@app.teardown_appcontext
def close_connection(exception):
    db = getattr(g, '_database', None)
    if db is not None:
        db.close()

def init_db():
    with app.app_context():
        db = get_db()
        cursor = db.cursor()
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS complaints (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp DATETIME DEFAULT CURRENT_TIMESTAMP,
                raw_text TEXT NOT NULL,
                channel TEXT,  
                category TEXT,
                severity TEXT,
                routing_team TEXT,
                keywords TEXT,
                summary TEXT,
                sentiment TEXT
            );
        ''')
        db.commit()
        print(f"Database '{DATABASE}' initialized or verified.")

def insert_complaint(raw_text, channel, triage_data):
    """Inserts a new complaint and its triage data into the DB, including channel."""
    db = get_db()
    cursor = db.cursor()
    keywords_str = ", ".join(triage_data.get('keywords', []))
    
    cursor.execute('''
        INSERT INTO complaints (raw_text, channel, category, severity, routing_team, keywords, summary, sentiment) 
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
    ''', (
        raw_text,
        channel,
        triage_data.get('category'),
        triage_data.get('severity'),
        triage_data.get('routing_team'),  # <-- FIX: Changed triage.get to triage_data.get
        keywords_str,
        triage_data.get('summary'),
        triage_data.get('sentiment')
    ))
    db.commit()
    return cursor.lastrowid


# --- Channel-Specific Ingestion Functions (Unchanged) ---
def ingest_web_form(data):
    customer_info = f"Customer: {data.get('customer_name', 'N/A')}, Account: {data.get('account_id', 'N/A')}"
    complaint = data.get('complaint_body', 'No complaint body provided.')
    full_text = f"WEB FORM COMPLAINT.\nMetadata: {customer_info}\n\nIssue:\n{complaint}"
    return full_text

def ingest_email(data):
    subject = data.get('subject', 'No Subject')
    sender = data.get('sender', 'Unknown Sender')
    body = data.get('body', 'No email body provided.')
    full_text = f"EMAIL COMPLAINT.\nSender: {sender}\nSubject: {subject}\n\nBody:\n{body}"
    return full_text

def ingest_chat(data):
    transcript = data.get('transcript', [])
    chat_id = data.get('chat_id', 'N/A')
    chat_log = "\n".join([f"[{m.get('sender', 'Unknown')}]: {m.get('text', '')}" for m in transcript])
    full_text = f"CHAT COMPLAINT (ID: {chat_id}).\n\nTranscript:\n{chat_log}"
    return full_text


# --- Core Triage Function (Severity Rubric Added) ---
def triage_complaint(complaint_text):
    if not client:
        return {"error": "AI client is not configured. Check your GEMINI_API_KEY."}

    schema = {
        "type": "object",
        "properties": {
            "category": {"type": "string", "enum": ["Billing", "Product Defect", "Refund Request", "Technical Issue", "Delivery", "General Inquiry"]},
            "severity": {"type": "string", "enum": ["Urgent", "High", "Medium", "Low"]},
            "routing_team": {"type": "string", "enum": ["Finance", "Engineering", "Logistics", "Customer Success"]},
            "keywords": {"type": "array", "items": {"type": "string"}, "description": "3-5 relevant keywords/topics."},
            "summary": {"type": "string", "description": "A one-sentence summary of the complaint."},
            "sentiment": {"type": "string", "enum": ["Negative", "Neutral", "Positive"], "description": "The overall sentiment of the complaint."}
        },
        "required": ["category", "severity", "routing_team", "summary"]
    }

    # FIX: Added detailed rubric to guide severity classification
    system_prompt = (
        "You are a highly experienced and objective Customer Complaint Triage Agent. "
        "Your primary goal is to determine the correct severity level based on the objective business impact, not just emotional tone. "
        "Use the following definitions STRICTLY:\n\n"
        "1. **Urgent**: System down, massive financial loss, critical SLA breach, safety risk, or absolute inability to use a paid service. Requires immediate (<1 hour) response.\n"
        "2. **High**: Significant impact on customer workflow, clear service disruption (but not total failure), or high-value refund request. Requires same-day response.\n"
        "3. **Medium**: Minor technical bugs, clarification on routine billing discrepancies, or requests for non-urgent follow-up. Standard 24-48 hour response.\n"
        "4. **Low**: General questions, suggestions, or minor cosmetic issues with minimal impact on service access or billing. Standard queue/FAQ response.\n\n"
        "Analyze the entire formatted text and output the structured JSON object adhering to the schema."
    )
    
    try:
        response = client.models.generate_content(
            model=MODEL_NAME,
            contents=[complaint_text], 
            config=genai.types.GenerateContentConfig(
                system_instruction=system_prompt,
                response_mime_type="application/json",
                response_schema=schema,
                temperature=0.1
            )
        )
        triage_data = json.loads(response.text)
        return triage_data

    except Exception as e:
        print(f"Gemini API Error: {e}")
        return {"error": f"Failed to process complaint with AI: {e}"}

# --- Utility Function for File Upload (Unchanged) ---
def allowed_file(filename):
    return '.' in filename and \
           filename.rsplit('.', 1)[1].lower() in ALLOWED_EXTENSIONS

# --- Flask Routes ---

@app.route('/')
def index():
    return render_template('index.html')

def _decode_mime_words(s):
    decoded = decode_header(s)
    parts = []
    for text, enc in decoded:
        if isinstance(text, bytes):
            try:
                parts.append(text.decode(enc or 'utf-8', errors='replace'))
            except Exception:
                parts.append(text.decode('utf-8', errors='replace'))
        else:
            parts.append(text)
    return ''.join(parts)

def fetch_unread_gmail(limit=10):
    """Fetch unread emails from Gmail via IMAP and map to email ingestion dicts.
    Requires env vars: GMAIL_IMAP_USER, GMAIL_IMAP_PASS. Enable IMAP and app password.
    """
    user = os.environ.get('GMAIL_IMAP_USER')
    password = os.environ.get('GMAIL_IMAP_PASS')
    if not user or not password:
        raise RuntimeError("Missing GMAIL_IMAP_USER or GMAIL_IMAP_PASS env vars")

    mails = []
    imap = imaplib.IMAP4_SSL('imap.gmail.com')
    try:
        imap.login(user, password)
        imap.select('INBOX')
        status, data = imap.search(None, 'UNSEEN')
        if status != 'OK':
            return []
        ids = data[0].split()
        ids = ids[-limit:]
        for msg_id in ids:
            status, msg_data = imap.fetch(msg_id, '(RFC822)')
            if status != 'OK' or not msg_data:
                continue
            raw = msg_data[0][1]
            msg = email.message_from_bytes(raw)

            raw_subject = msg.get('Subject', 'No Subject')
            subject = _decode_mime_words(raw_subject)
            raw_from = msg.get('From', 'Unknown Sender')
            sender = _decode_mime_words(raw_from)

            body = ''
            if msg.is_multipart():
                for part in msg.walk():
                    content_type = part.get_content_type()
                    content_disposition = part.get("Content-Disposition", "").lower()
                    if content_type == 'text/plain' and 'attachment' not in content_disposition:
                        try:
                            charset = part.get_content_charset() or 'utf-8'
                            body = part.get_payload(decode=True).decode(charset, errors='replace')
                            break
                        except Exception:
                            continue
            else:
                try:
                    charset = msg.get_content_charset() or 'utf-8'
                    payload = msg.get_payload(decode=True)
                    if isinstance(payload, bytes):
                        body = payload.decode(charset, errors='replace')
                    else:
                        body = payload or ''
                except Exception:
                    body = ''

            mails.append({
                'channel': 'Email',
                'subject': subject,
                'sender': sender,
                'body': body
            })
    finally:
        try:
            imap.close()
            imap.logout()
        except Exception:
            pass
    return mails


@app.route('/api/ingest', methods=['POST'])
def ingest():
    """
    Receives structured JSON data via text area OR a file upload, 
    formats it, sends it to the AI, and saves the result.
    """
    
    # 1. Determine if data came from file upload or text area
    data = None
    if 'file' in request.files and request.files['file'].filename != '':
        # Handle File Upload
        file = request.files['file']
        if not allowed_file(file.filename):
            return jsonify({"error": "File upload failed: Only JSON files are allowed."}), 400
        
        try:
            json_content = file.read().decode('utf-8')
            data = json.loads(json_content)
        except json.JSONDecodeError:
            return jsonify({"error": "File upload failed: Invalid JSON format in the file."}), 400
        except Exception as e:
            return jsonify({"error": f"File processing error: {e}"}), 500
    
    elif request.form.get('json_data'):
        # Handle Text Area Submission
        try:
            data = json.loads(request.form.get('json_data'))
        except json.JSONDecodeError:
            return jsonify({"error": "Text area submission failed: Invalid JSON format."}), 400
    
    if data is None:
         return jsonify({"error": "No data or file provided for ingestion."}), 400

    # 2. Proceed with Triage
    channel = data.get('channel')
    
    if not channel:
        return jsonify({"error": "Ingestion failed: 'channel' field is missing in the data."}), 400

    ingestion_map = {
        "Web Form": ingest_web_form,
        "Email": ingest_email,
        "Chat": ingest_chat,
    }
    
    if channel not in ingestion_map:
        return jsonify({"error": f"Unsupported channel: {channel}"}), 400
        
    try:
        complaint_text = ingestion_map[channel](data)
    except Exception as e:
        return jsonify({"error": f"Data formatting error for {channel}: {e}"}), 400

    # 3. Process and Save
    triage_result = triage_complaint(complaint_text)

    if "error" in triage_result:
        return jsonify(triage_result), 500
        
    try:
        complaint_id = insert_complaint(complaint_text, channel, triage_result) 
        triage_result['database_id'] = complaint_id 
        triage_result['ingestion_channel'] = channel
    except Exception as db_e:
        print(f"Database Error: {db_e}")
        triage_result['db_save_error'] = f"Could not save to DB: {str(db_e)}" 
    
    # 4. Optional: Escalation/Alert Logic
    if triage_result.get('severity') in ['Urgent', 'High']:
        triage_result['action_note'] = f"High-priority alert triggered. Immediate follow-up required."
    
    return jsonify(triage_result)

@app.route('/api/ingest_gmail', methods=['POST'])
def ingest_gmail():
    """Fetch unread Gmail, triage each, store, and return results. Optional body: {"limit": N}"""
    try:
        payload = request.get_json(silent=True) or {}
        limit = int(payload.get('limit', 10))
    except Exception:
        limit = 10

    try:
        emails = fetch_unread_gmail(limit=limit)
    except Exception as e:
        return jsonify({"error": f"Failed to fetch Gmail: {e}"}), 500

    results = []
    for mail in emails:
        try:
            complaint_text = ingest_email(mail)
            triage_result = triage_complaint(complaint_text)
            if "error" in triage_result:
                results.append({"error": triage_result["error"], "subject": mail.get('subject')})
                continue
            complaint_id = insert_complaint(complaint_text, 'Email', triage_result)
            results.append({
                'database_id': complaint_id,
                'ingestion_channel': 'Email',
                'subject': mail.get('subject'),
                'sender': mail.get('sender'),
                'triage': triage_result
            })
        except Exception as e:
            results.append({"error": f"Failed to process email: {e}", "subject": mail.get('subject')})

    return jsonify({
        'count': len(results),
        'results': results
    })


@app.route('/complaints')
def list_complaints():
    """API endpoint to retrieve all triaged complaints from the DB (for verification)."""
    try:
        db = get_db()
        cursor = db.cursor()
        complaints = cursor.execute('SELECT * FROM complaints ORDER BY timestamp DESC').fetchall()
        return jsonify([dict(row) for row in complaints])
    except Exception as e:
        return jsonify({"error": f"Failed to retrieve complaints: {e}"}), 500


if __name__ == '__main__':
    # REMINDER: DELETE the old complaints.db file if the schema needs an update.
    init_db() 
    if not os.path.exists('uploads'):
        os.makedirs('uploads')
    app.run(debug=True)
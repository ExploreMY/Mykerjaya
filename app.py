import json
import os
import re
import sqlite3
from functools import wraps
from flask import Flask, render_template, request, jsonify, redirect, url_for, session, flash
from werkzeug.security import generate_password_hash, check_password_hash
from google import genai
from pypdf import PdfReader
from docx import Document

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY", "tukar-secret-key-ini-di-render").strip()

UPLOAD_FOLDER = "uploads"
os.makedirs(UPLOAD_FOLDER, exist_ok=True)
os.makedirs(app.instance_path, exist_ok=True)
DB_PATH = os.path.join(app.instance_path, "myplagcheck.db")

app.config["UPLOAD_FOLDER"] = UPLOAD_FOLDER

GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-2.5-flash").strip()


def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    with get_db() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                full_name TEXT NOT NULL,
                email TEXT UNIQUE NOT NULL,
                password_hash TEXT NOT NULL,
                fasting_target INTEGER DEFAULT 30,
                fasting_done INTEGER DEFAULT 0,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        conn.commit()


init_db()


def login_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if "user_id" not in session:
            return redirect(url_for("login_page"))
        return f(*args, **kwargs)
    return decorated


def extract_text(file_path: str, filename: str) -> str:
    ext = os.path.splitext(filename.lower())[1]
    if ext == ".txt":
        with open(file_path, "r", encoding="utf-8", errors="ignore") as f:
            return f.read()
    if ext == ".pdf":
        reader = PdfReader(file_path)
        return "\n".join((page.extract_text() or "") for page in reader.pages)
    if ext == ".docx":
        doc = Document(file_path)
        paragraphs = [p.text for p in doc.paragraphs if p.text.strip()]
        return "\n".join(paragraphs)
    with open(file_path, "rb") as f:
        return f.read().decode("utf-8", errors="ignore")


def parse_json_response(raw_text: str) -> dict:
    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw_text.strip(), flags=re.IGNORECASE)
    return json.loads(cleaned)


@app.route("/register", methods=["GET", "POST"])
def register_page():
    if request.method == "POST":
        full_name = request.form.get("full_name", "").strip()
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")

        if not full_name or not email or len(password) < 6:
            flash("Sila isi nama, emel sah, dan kata laluan sekurang-kurangnya 6 aksara.", "error")
            return render_template("auth.html", mode="register")

        pw_hash = generate_password_hash(password)
        try:
            with get_db() as conn:
                cur = conn.execute(
                    "INSERT INTO users (full_name, email, password_hash) VALUES (?, ?, ?)",
                    (full_name, email, pw_hash),
                )
                user_id = cur.lastrowid
                conn.commit()
            session["user_id"] = user_id
            session["user_name"] = full_name
            session["user_email"] = email
            return redirect(url_for("index"))
        except sqlite3.IntegrityError:
            flash("Emel ini sudah berdaftar. Sila log masuk.", "error")

    return render_template("auth.html", mode="register")


@app.route("/login", methods=["GET", "POST"])
def login_page():
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")

        with get_db() as conn:
            user = conn.execute("SELECT * FROM users WHERE email = ?", (email,)).fetchone()

        if user and check_password_hash(user["password_hash"], password):
            session["user_id"] = user["id"]
            session["user_name"] = user["full_name"]
            session["user_email"] = user["email"]
            return redirect(url_for("index"))

        flash("Emel atau kata laluan tidak sah.", "error")

    return render_template("auth.html", mode="login")


@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("login_page"))


@app.route("/")
@login_required
def index():
    with get_db() as conn:
        user = conn.execute(
            "SELECT full_name, email, fasting_target, fasting_done FROM users WHERE id = ?",
            (session["user_id"],),
        ).fetchone()
    return render_template("index.html", user=user)


@app.route("/api/fasting", methods=["POST"])
@login_required
def update_fasting():
    data = request.get_json(silent=True) or {}
    fasting_done = max(0, min(365, int(data.get("fasting_done", 0))))
    fasting_target = max(1, min(365, int(data.get("fasting_target", 30))))

    with get_db() as conn:
        conn.execute(
            "UPDATE users SET fasting_done = ?, fasting_target = ? WHERE id = ?",
            (fasting_done, fasting_target, session["user_id"]),
        )
        conn.commit()

    return jsonify({"ok": True, "fasting_done": fasting_done, "fasting_target": fasting_target})


@app.route("/upload", methods=["POST"])
@login_required
def upload_and_check():
    if "document" not in request.files:
        return jsonify({"error": "Sila pilih fail dokumen terlebih dahulu."}), 400

    file = request.files["document"]
    title = request.form.get("title", file.filename or "Dokumen").strip()

    if not file.filename:
        return jsonify({"error": "Nama fail tidak sah."}), 400

    safe_name = os.path.basename(file.filename)
    file_path = os.path.join(app.config["UPLOAD_FOLDER"], safe_name)
    file.save(file_path)

    extracted_text = extract_text(file_path, safe_name).strip()
    if not extracted_text:
        return jsonify({"error": "Teks tidak dapat diekstrak daripada fail ini."}), 400

    excerpt = extracted_text[:18000]

    if not GEMINI_API_KEY:
        return jsonify({
            "mode": "DEMO (Tiada GEMINI_API_KEY)",
            "submission_id": "demo-ai-001",
            "title": title,
            "filename": safe_name,
            "status": "Menunggu API Key",
            "similarity_estimate": "N/A",
            "ai_risk_estimate": "N/A",
            "message": "Fail berjaya dibaca. Tambah GEMINI_API_KEY dalam Environment Variables untuk analisis AI sebenar.",
            "suggestions": []
        })

    try:
        client = genai.Client(api_key=GEMINI_API_KEY)
        prompt = f"""
Anda ialah pembantu pra-semakan integriti akademik untuk sistem MyPlagCheck.
Analisis teks dokumen berikut (ini bukan semakan pangkalan data tertutup Turnitin).
Pulangkan HANYA JSON sah (tanpa markdown) dengan struktur:
{{
  "similarity_estimate": "anggaran peratusan contoh 0%-100% + label risiko",
  "ai_risk_estimate": "anggaran peratusan contoh 0%-100% + label risiko",
  "summary": "ringkasan 2-3 ayat dalam Bahasa Melayu",
  "structure_notes": "ulasan struktur & keaslian ayat",
  "citation_notes": "ulasan kualiti petikan & parafrasa",
  "suggestions": ["cadangan 1", "cadangan 2", "cadangan 3"]
}}

Tajuk: {title}
Teks:
{excerpt}
"""
        response = client.models.generate_content(
            model=GEMINI_MODEL,
            contents=prompt,
        )
        raw = response.text or "{}"
        try:
            analysis = parse_json_response(raw)
        except Exception:
            analysis = {
                "similarity_estimate": "Rujuk ringkasan",
                "ai_risk_estimate": "Rujuk ringkasan",
                "summary": raw[:1200],
                "structure_notes": "",
                "citation_notes": "",
                "suggestions": []
            }

        return jsonify({
            "mode": f"LIVE GEMINI AI ({GEMINI_MODEL})",
            "submission_id": "ai-check",
            "title": title,
            "filename": safe_name,
            "status": "SELESAI",
            "similarity_estimate": analysis.get("similarity_estimate", "-"),
            "ai_risk_estimate": analysis.get("ai_risk_estimate", "-"),
            "message": analysis.get("summary", "Analisis selesai."),
            "structure_notes": analysis.get("structure_notes", ""),
            "citation_notes": analysis.get("citation_notes", ""),
            "suggestions": analysis.get("suggestions", [])
        })

    except Exception as e:
        return jsonify({"error": f"Ralat Gemini API: {str(e)}"}), 502


if __name__ == "__main__":
    app.run(debug=True, port=5000)

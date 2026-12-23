import json
import os
import re
from flask import Flask, render_template, request, jsonify
from google import genai
from pypdf import PdfReader
from docx import Document

app = Flask(__name__)

UPLOAD_FOLDER = "uploads"
os.makedirs(UPLOAD_FOLDER, exist_ok=True)
app.config["UPLOAD_FOLDER"] = UPLOAD_FOLDER

GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-2.5-flash").strip()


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


@app.route("/")
def index():
    return render_template("index.html")


@app.route("/upload", methods=["POST"])
def upload_and_check():
    if "document" not in request.files:
        return jsonify({"error": "Sila pilih fail resume/dokumen terlebih dahulu."}), 400

    file = request.files["document"]
    title = request.form.get("title", file.filename or "Profil Kerjaya").strip()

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
            "title": title,
            "filename": safe_name,
            "status": "Menunggu API Key",
            "readiness_estimate": "N/A",
            "ats_estimate": "N/A",
            "message": "Fail berjaya dibaca. Tambah GEMINI_API_KEY dalam Environment Variables untuk analisis kerjaya AI sebenar.",
            "roles": [],
            "suggestions": []
        })

    try:
        client = genai.Client(api_key=GEMINI_API_KEY)
        prompt = f"""
Anda ialah penasihat kerjaya untuk portal InfoKerjaya.
Analisis resume/dokumen kerjaya berikut dan pulangkan HANYA JSON sah (tanpa markdown) dengan struktur:
{{
  "readiness_estimate": "contoh 75% - Sedia Temuduga",
  "ats_estimate": "contoh 80% - Baik",
  "summary": "ringkasan 2-3 ayat kekuatan calon dalam Bahasa Melayu",
  "roles": ["jawatan sesuai 1", "jawatan sesuai 2", "jawatan sesuai 3"],
  "suggestions": ["cadangan penambahbaikan 1", "cadangan 2", "cadangan 3"]
}}

Tajuk / Sasaran: {title}
Kandungan Dokumen:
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
                "readiness_estimate": "Rujuk ringkasan",
                "ats_estimate": "Rujuk ringkasan",
                "summary": raw[:1200],
                "roles": [],
                "suggestions": []
            }

        return jsonify({
            "mode": f"LIVE GEMINI AI ({GEMINI_MODEL})",
            "title": title,
            "filename": safe_name,
            "status": "SELESAI",
            "readiness_estimate": analysis.get("readiness_estimate", "-"),
            "ats_estimate": analysis.get("ats_estimate", "-"),
            "message": analysis.get("summary", "Analisis selesai."),
            "roles": analysis.get("roles", []),
            "suggestions": analysis.get("suggestions", [])
        })

    except Exception as e:
        return jsonify({"error": f"Ralat Gemini API: {str(e)}"}), 502


if __name__ == "__main__":
    app.run(debug=True, port=5000)

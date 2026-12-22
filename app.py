import os
import requests
from flask import Flask, render_template, request, jsonify

app = Flask(__name__)

UPLOAD_FOLDER = "uploads"
os.makedirs(UPLOAD_FOLDER, exist_ok=True)
app.config["UPLOAD_FOLDER"] = UPLOAD_FOLDER

TURNITIN_API_URL = os.environ.get("TURNITIN_API_URL", "https://YOUR_TENANT.turnitin.com/api/v1")
TURNITIN_API_KEY = os.environ.get("TURNITIN_API_KEY", "")
INTEGRATION_NAME = "MyPlagCheck"
INTEGRATION_VERSION = "1.0.0"

def get_turnitin_headers(content_type="application/json"):
    return {
        "Authorization": f"Bearer {TURNITIN_API_KEY}",
        "X-Turnitin-Integration-Name": INTEGRATION_NAME,
        "X-Turnitin-Integration-Version": INTEGRATION_VERSION,
        "Content-Type": content_type,
    }

@app.route("/")
def index():
    return render_template("index.html")

@app.route("/upload", methods=["POST"])
def upload_and_check():
    if "document" not in request.files:
        return jsonify({"error": "Sila pilih fail dokumen terlebih dahulu."}), 400

    file = request.files["document"]
    title = request.form.get("title", file.filename)

    if file.filename == "":
        return jsonify({"error": "Nama fail tidak sah."}), 400

    file_path = os.path.join(app.config["UPLOAD_FOLDER"], file.filename)
    file.save(file_path)

    if not TURNITIN_API_KEY:
        return jsonify({
            "mode": "DEMO (Tiada API Key Turnitin dikesan)",
            "submission_id": "demo-12345",
            "title": title,
            "filename": file.filename,
            "status": "Menunggu Konfigurasi API Key",
            "message": "Fail berjaya dimuat naik ke pelayan. Sila masukkan TURNITIN_API_KEY rasmi dalam Environment Variables untuk menghantar fail ke pelayan Turnitin sebenar."
        })

    try:
        submission_payload = {
            "owner": "user_id_anda",
            "title": title,
            "submitter": "user_id_anda",
            "owner_default_permission_set": "INSTRUCTOR",
            "submitter_default_permission_set": "USER",
            "extract_text_only": False
        }
        create_res = requests.post(
            f"{TURNITIN_API_URL}/submissions",
            headers=get_turnitin_headers("application/json"),
            json=submission_payload,
            timeout=30
        )
        create_res.raise_for_status()
        submission_id = create_res.json().get("id")

        with open(file_path, "rb") as f:
            upload_headers = get_turnitin_headers("binary/octet-stream")
            upload_headers["Content-Disposition"] = f'inline; filename="{file.filename}"'
            upload_res = requests.put(
                f"{TURNITIN_API_URL}/submissions/{submission_id}/original",
                headers=upload_headers,
                data=f,
                timeout=60
            )
            upload_res.raise_for_status()

        report_payload = {
            "indexing_settings": {"add_to_index": False},
            "generation_settings": {
                "search_repositories": ["INTERNET", "PUBLICATION", "SUBMITTED_WORK"],
                "auto_exclude_self_matching_scope": "NONE"
            }
        }
        requests.put(
            f"{TURNITIN_API_URL}/submissions/{submission_id}/similarity",
            headers=get_turnitin_headers("application/json"),
            json=report_payload,
            timeout=30
        )

        return jsonify({
            "mode": "LIVE TURNITIN API",
            "submission_id": submission_id,
            "title": title,
            "filename": file.filename,
            "status": "PROCESSING",
            "message": "Dokumen berjaya dihantar ke Turnitin! Laporan plagiat sedang dijana."
        })

    except requests.exceptions.RequestException as e:
        return jsonify({"error": f"Ralat berhubung dengan Turnitin API: {str(e)}"}), 502

if __name__ == "__main__":
    app.run(debug=True, port=5000)

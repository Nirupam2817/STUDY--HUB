
import os
import uuid
import hmac
from datetime import datetime, timezone

import requests
from flask import (
    Flask, render_template, request, redirect,
    url_for, flash, abort, send_file
)
from io import BytesIO

app = Flask(__name__)

app.secret_key = os.environ.get("SECRET_KEY", "study-hub-key")
app.config["MAX_CONTENT_LENGTH"] = 20 * 1024 * 1024

SUPABASE_URL = os.environ.get("SUPABASE_URL", "").rstrip("/")
SUPABASE_KEY = os.environ.get("SUPABASE_KEY", "")
BUCKET = "studyhub-pdfs"

SUBJECTS = [
    "Computer Science",
    "Information Technology",
    "Engineering",
    "Mathematics",
    "Physics",
    "Chemistry",
    "Other"
]

ALLOWED = {
    "pdf", "doc", "docx", "ppt", "pptx", "txt"
}


def supabase_ready():
    return bool(SUPABASE_URL and SUPABASE_KEY)


def supabase_headers():
    return {
        "apikey": SUPABASE_KEY,
        "Authorization": f"Bearer {SUPABASE_KEY}"
    }


def db_url():
    return f"{SUPABASE_URL}/rest/v1/materials"


def storage_url(path):
    return (
        f"{SUPABASE_URL}/storage/v1/object/"
        f"{BUCKET}/{path}"
    )


def allowed_file(filename):
    return (
        "." in filename and
        filename.rsplit(".", 1)[1].lower() in ALLOWED
    )


def get_materials():
    response = requests.get(
        db_url(),
        headers=supabase_headers(),
        params={"select": "*", "order": "id.desc"},
        timeout=30
    )
    response.raise_for_status()
    return response.json()


@app.route("/")
def home():
    if not supabase_ready():
        return "Supabase environment variables are missing.", 500

    try:
        materials = get_materials()

        q = request.args.get("q", "").strip()
        selected_subject = request.args.get("subject", "").strip()

        if selected_subject:
            materials = [
                m for m in materials
                if m.get("subject", "").lower()
                == selected_subject.lower()
            ]

        if q:
            q_lower = q.lower()
            materials = [
                m for m in materials
                if q_lower in m.get("title", "").lower()
                or q_lower in m.get("subject", "").lower()
                or q_lower in m.get("description", "").lower()
                or q_lower in m.get("original_name", "").lower()
            ]

        available_subjects = sorted({
            m.get("subject", "")
            for m in get_materials()
            if m.get("subject", "")
        })

        subjects = sorted(set(SUBJECTS + available_subjects))

        return render_template(
            "index.html",
            materials=materials,
            subjects=subjects,
            count=len(get_materials()),
            q=q,
            selected_subject=selected_subject
        )

    except Exception as e:
        return f"Unable to load Study Hub: {e}", 500


@app.route("/upload", methods=["POST"])
def upload():
    if not supabase_ready():
        return "Supabase is not configured.", 500

    file = request.files.get("file")

    title = request.form.get("title", "").strip()
    subject = request.form.get("subject", "").strip()
    uploaded_by = request.form.get("uploaded_by", "").strip()
    description = request.form.get("description", "").strip()

    if not file or not file.filename:
        flash("Please select a file.")
        return redirect(url_for("home"))

    if not title or not subject:
        flash("Please enter a title and subject.")
        return redirect(url_for("home"))

    if not allowed_file(file.filename):
        flash("File type not supported.")
        return redirect(url_for("home"))

    original_name = file.filename
    extension = original_name.rsplit(".", 1)[1].lower()

    unique_filename = f"{uuid.uuid4().hex}.{extension}"

    file_path = unique_filename

    file_bytes = file.read()

    if not file_bytes:
        flash("The file is empty.")
        return redirect(url_for("home"))

    storage_headers = supabase_headers()
    storage_headers["Content-Type"] = (
        file.mimetype or "application/octet-stream"
    )
    storage_headers["x-upsert"] = "false"

    try:
        upload_response = requests.post(
            storage_url(file_path),
            headers=storage_headers,
            data=file_bytes,
            timeout=120
        )

        upload_response.raise_for_status()

        record = {
            "title": title,
            "subject": subject,
            "description": description,
            "original_name": original_name,
            "filename": file_path,
            "uploaded_by": uploaded_by,
            "uploaded_at": datetime.now(
                timezone.utc
            ).isoformat()
        }

        insert_headers = supabase_headers()
        insert_headers["Content-Type"] = "application/json"
        insert_headers["Prefer"] = "return=representation"

        db_response = requests.post(
            db_url(),
            headers=insert_headers,
            json=record,
            timeout=30
        )

        db_response.raise_for_status()

        flash("Material uploaded successfully!")

    except Exception as e:
        # Remove uploaded file if database insertion fails
        try:
            requests.delete(
                storage_url(file_path),
                headers=supabase_headers(),
                timeout=30
            )
        except Exception:
            pass

        flash(f"Upload failed: {e}")

    return redirect(url_for("home"))


@app.route("/download/<int:item_id>")
def download(item_id):
    if not supabase_ready():
        abort(500)

    try:
        response = requests.get(
            db_url(),
            headers=supabase_headers(),
            params={
                "select": "*",
                "id": f"eq.{item_id}"
            },
            timeout=30
        )

        response.raise_for_status()
        records = response.json()

        if not records:
            abort(404)

        material = records[0]

        path = material.get("filename", "")

        file_response = requests.get(
            storage_url(path),
            headers=supabase_headers(),
            timeout=120
        )

        file_response.raise_for_status()

        return send_file(
            BytesIO(file_response.content),
            download_name=material.get(
                "original_name", "download"
            ),
            as_attachment=True
        )

    except requests.RequestException:
        abort(404)


@app.route("/delete/<int:item_id>", methods=["POST"])
def delete_material(item_id):
    password = request.form.get("password", "")
    expected_password = os.environ.get(
        "DELETE_PASSWORD", ""
    )

    if not expected_password:
        flash("Delete password is not configured.")
        return redirect(url_for("home"))

    if not hmac.compare_digest(
        password, expected_password
    ):
        flash("Incorrect delete password.")
        return redirect(url_for("home"))

    try:
        response = requests.get(
            db_url(),
            headers=supabase_headers(),
            params={
                "select": "*",
                "id": f"eq.{item_id}"
            },
            timeout=30
        )

        response.raise_for_status()
        records = response.json()

        if not records:
            flash("Material not found.")
            return redirect(url_for("home"))

        material = records[0]
        file_path = material.get("filename", "")

        # Delete the file from Storage
        storage_response = requests.delete(
            storage_url(file_path),
            headers=supabase_headers(),
            timeout=30
        )

        storage_response.raise_for_status()

        # Delete the database record
        delete_response = requests.delete(
            db_url(),
            headers=supabase_headers(),
            params={"id": f"eq.{item_id}"},
            timeout=30
        )

        delete_response.raise_for_status()

        flash("Material deleted successfully.")

    except Exception as e:
        flash(f"Deletion failed: {e}")

    return redirect(url_for("home"))


@app.errorhandler(413)
def too_large(e):
    return "File is too large. Maximum size is 20 MB.", 413


@app.errorhandler(404)
def not_found(e):
    return render_template("404.html"), 404


if __name__ == "__main__":
    app.run()

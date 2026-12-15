"""
Smart Online Examination System  -  Flask + SQLite
Run with:  python app.py
"""
import csv
import io
import json
import os
import re
import secrets
import sqlite3
import time
import uuid
from datetime import datetime, timedelta
from functools import wraps

from flask import (Flask, Response, abort, flash, g, jsonify, redirect,
                   render_template, request, send_file, send_from_directory,
                   session, url_for)
from werkzeug.middleware.proxy_fix import ProxyFix
from werkzeug.security import check_password_hash, generate_password_hash

import db
import mailer
from pdf_utils import extract_pdf_text, is_pdf
from question_generator import generate_by_difficulty, generate_questions, relevant_sentences
from wiki_source import fetch_topic_text

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

app = Flask(__name__)
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)   # correct QR links on Render
app.config["SECRET_KEY"] = os.environ.get("SECRET_KEY", "change-this-secret-key")
app.config["DATABASE"] = os.environ.get("EXAM_DB", os.path.join(BASE_DIR, "exam.db"))
app.config["NOTES_FOLDER"] = os.path.join(BASE_DIR, "uploads", "notes")
app.config["MAX_CONTENT_LENGTH"] = 20 * 1024 * 1024  # 20 MB uploads
app.teardown_appcontext(db.close_db)

SUBJECT_RE = re.compile(r"^[A-Z0-9]{4,12}$")
USN_RE = re.compile(r"^[A-Z0-9]{6,15}$")
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
os.makedirs(app.config["NOTES_FOLDER"], exist_ok=True)


# =============================================================== small helpers
def _timezone():
    """Exam times use Indian time by default, even if the server (Render) runs in UTC."""
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo(os.environ.get("TIMEZONE", "Asia/Kolkata"))
    except Exception:                       # tzdata missing: fall back to the computer's time
        return None


def now():
    zone = _timezone()
    return datetime.now(zone).replace(tzinfo=None) if zone else datetime.now()


def stamp():
    return now().strftime("%Y-%m-%d %H:%M:%S")


def parse_dt(value):
    return datetime.strptime(value, "%Y-%m-%dT%H:%M")


@app.template_filter("fmt_dt")
def fmt_dt(value):
    if not value:
        return "-"
    for pattern in ("%Y-%m-%dT%H:%M", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(value, pattern).strftime("%d %b %Y, %I:%M %p")
        except ValueError:
            pass
    return value


def clean_usn(value):
    return re.sub(r"\s+", "", value or "").upper()


def clean_subject(value):
    return re.sub(r"\s+", "", value or "").upper()


def mark_known(response):
    """Remember on this browser that a student account exists (used by the QR page)."""
    response.set_cookie("se_known", "1", max_age=60 * 60 * 24 * 365, httponly=True, samesite="Lax")
    return response


def safe_next(target):
    """Only allow redirects to pages inside this website."""
    if target and target.startswith("/") and not target.startswith("//"):
        return target
    return None


def exam_window(exam):
    start = parse_dt(exam["exam_date"])
    return start, start + timedelta(minutes=exam["duration_min"])


def exam_state(exam):
    """upcoming = before the start time, live = open for students, closed = closed by the admin.

    A student can start at ANY time after the start time (until the admin closes the exam).
    Each student then gets the full duration from the moment they start.
    """
    if exam["closed"]:
        return "closed"
    return "upcoming" if now() < parse_dt(exam["exam_date"]) else "live"


# ===================================================================== login
@app.before_request
def load_logged_in_user():
    g.admin = None
    g.student = None
    if session.get("admin_id"):
        g.admin = db.query_one("SELECT * FROM admins WHERE id=? AND approved=1",
                               (session["admin_id"],))
        if g.admin is None:
            session.pop("admin_id", None)
    if session.get("student_id"):
        g.student = db.query_one("SELECT * FROM students WHERE id=?", (session["student_id"],))
        if g.student is None:
            session.pop("student_id", None)


def admin_required(view):
    @wraps(view)
    def wrapper(*args, **kwargs):
        if g.admin is None:
            flash("Please log in as admin.", "warning")
            return redirect(url_for("admin_login"))
        return view(*args, **kwargs)
    return wrapper


def main_admin_required(view):
    @wraps(view)
    def wrapper(*args, **kwargs):
        if g.admin is None:
            return redirect(url_for("admin_login"))
        if not g.admin["is_main"]:
            flash("Only the Main Admin can do that.", "danger")
            return redirect(url_for("admin_dashboard"))
        return view(*args, **kwargs)
    return wrapper


def subject_admin_required(view):
    """Subject admins create questions and exams. The Main Admin only manages students."""
    @wraps(view)
    def wrapper(*args, **kwargs):
        if g.admin is None:
            flash("Please log in as admin.", "warning")
            return redirect(url_for("admin_login"))
        if g.admin["is_main"]:
            flash("The Main Admin manages students. Subject admins create questions and exams.", "info")
            return redirect(url_for("admin_students"))
        return view(*args, **kwargs)
    return wrapper


def student_required(view):
    @wraps(view)
    def wrapper(*args, **kwargs):
        if g.student is None:
            flash("Please log in as student.", "warning")
            return redirect(url_for("student_login", next=request.full_path.rstrip("?")))
        return view(*args, **kwargs)
    return wrapper


# ================================================================== home pages
@app.route("/")
def index():
    return render_template("index.html")


# ---------------------------------------------------------------- admin auth
@app.route("/admin/register", methods=["GET", "POST"])
def admin_register():
    if request.method == "POST":
        name = request.form.get("name", "").strip()
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        confirm = request.form.get("confirm", "")
        if not name or not EMAIL_RE.match(email):
            flash("Enter a valid name and email.", "danger")
        elif len(password) < 6:
            flash("Password must be at least 6 characters.", "danger")
        elif password != confirm:
            flash("Passwords do not match.", "danger")
        elif db.query_one("SELECT id FROM admins WHERE email=?", (email,)):
            flash("An admin with this email already exists.", "danger")
        else:
            is_first = db.query_one("SELECT COUNT(*) c FROM admins")["c"] == 0
            db.execute(
                "INSERT INTO admins(name,email,password_hash,is_main,approved,created_at) "
                "VALUES(?,?,?,?,?,?)",
                (name, email, generate_password_hash(password), int(is_first), int(is_first), stamp()))
            if is_first:
                flash("Registered! You are the Main Admin. Please log in.", "success")
            else:
                flash("Registered! The Main Admin must approve your account before you can log in.", "info")
            return redirect(url_for("admin_login"))
    return render_template("admin_register.html",
                           first_admin=db.query_one("SELECT COUNT(*) c FROM admins")["c"] == 0)


@app.route("/admin/login", methods=["GET", "POST"])
def admin_login():
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        row = db.query_one("SELECT * FROM admins WHERE email=?", (email,))
        if row is None or not check_password_hash(row["password_hash"], request.form.get("password", "")):
            flash("Wrong email or password.", "danger")
        elif not row["approved"]:
            flash("Your account is waiting for Main Admin approval.", "warning")
        else:
            session.clear()
            session["admin_id"] = row["id"]
            return redirect(url_for("admin_dashboard"))
    return render_template("admin_login.html")


# ------------------------------------------------- forgot password using OTP
OTP_STORE = {}   # temporary: cleared when the server restarts
LAST_SENT = {}


@app.route("/admin/forgot-password", methods=["GET", "POST"])
def admin_forgot_password():
    if request.method == "POST":
        name = request.form.get("name", "").strip()
        email = request.form.get("email", "").strip().lower()

        if time.time() - LAST_SENT.get(email, 0) < 60:
            flash("Please wait 1 minute before requesting another OTP.", "warning")
            return redirect(url_for("admin_forgot_password"))
        LAST_SENT[email] = time.time()

        admin = db.query_one(
            "SELECT id, email FROM admins WHERE LOWER(name)=LOWER(?) AND email=?", (name, email))
        reset_id = secrets.token_urlsafe(16)
        if admin:
            otp = f"{secrets.randbelow(1000000):06d}"
            OTP_STORE[reset_id] = {"admin_id": admin["id"], "otp": otp,
                                   "expires": time.time() + 300, "tries": 0}
            text = f"Your SmartExam OTP is {otp}. It is valid for 5 minutes."
            if mailer.is_configured():
                mailer.send_email(admin["email"], "SmartExam OTP", text)
            else:                                   # email not set up: testing only
                print("OTP (testing only):", otp, flush=True)

        session["reset_id"] = reset_id
        # Same message whether or not the account exists.
        flash("If the details match, an OTP has been sent.", "info")
        return redirect(url_for("admin_verify_otp"))
    return render_template("admin_forgot_password.html")


@app.route("/admin/verify-otp", methods=["GET", "POST"])
def admin_verify_otp():
    reset_id = session.get("reset_id")
    if not reset_id:
        return redirect(url_for("admin_forgot_password"))

    if request.method == "POST":
        data = OTP_STORE.get(reset_id)
        otp = request.form.get("otp", "").strip()
        password = request.form.get("password", "")
        if len(password) < 6:
            flash("Password must be at least 6 characters.", "danger")
        elif password != request.form.get("confirm", ""):
            flash("Passwords do not match.", "danger")
        elif not data or time.time() > data["expires"] or data["tries"] >= 5:
            flash("Invalid or expired OTP. Request a new one.", "danger")
        elif otp != data["otp"]:
            data["tries"] += 1
            flash("Invalid or expired OTP.", "danger")
        else:
            db.execute("UPDATE admins SET password_hash=? WHERE id=?",
                       (generate_password_hash(password), data["admin_id"]))
            OTP_STORE.pop(reset_id, None)
            session.pop("reset_id", None)
            flash("Password changed. You can now log in.", "success")
            return redirect(url_for("admin_login"))
    return render_template("admin_verify_otp.html")


@app.route("/logout")
def logout():
    session.clear()
    flash("Logged out.", "info")
    return redirect(url_for("index"))


# -------------------------------------------------------------- student auth
@app.route("/student/register", methods=["GET", "POST"])
def student_register():
    subject = clean_subject(request.args.get("subject"))
    nxt = safe_next(request.args.get("next")) or ""
    if request.method == "POST":
        usn = clean_usn(request.form.get("usn"))
        name = request.form.get("name", "").strip()
        phone = re.sub(r"\D", "", request.form.get("phone", ""))
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        if not USN_RE.match(usn):
            flash("USN must be 6-15 letters/digits (example: 1XX22IS001).", "danger")
        elif not name:
            flash("Name is required.", "danger")
        elif len(phone) != 10:
            flash("Phone number must be 10 digits.", "danger")
        elif not email.endswith("@gmail.com") or not EMAIL_RE.match(email):
            flash("Please use a Gmail address (name@gmail.com).", "danger")
        elif len(password) < 6:
            flash("Password must be at least 6 characters.", "danger")
        elif db.query_one("SELECT id FROM students WHERE usn=? OR email=?", (usn, email)):
            flash("This USN or Gmail is already registered.", "danger")
        else:
            db.execute("INSERT INTO students(usn,name,phone,email,password_hash,approved,created_at) "
                       "VALUES(?,?,?,?,?,0,?)",
                       (usn, name, phone, email, generate_password_hash(password), stamp()))
            flash("Registration successful. Please log in. You can attend exams after "
                  "the Main Admin approves your account.", "success")
            return mark_known(redirect(url_for("student_login", subject=subject or None,
                                               next=nxt or None)))
    return render_template("student_register.html", subject=subject, nxt=nxt)


@app.route("/student/login", methods=["GET", "POST"])
def student_login():
    nxt = safe_next(request.args.get("next")) or ""
    if request.method == "POST":
        subject = clean_subject(request.form.get("subject"))
        usn = clean_usn(request.form.get("usn"))
        row = db.query_one("SELECT * FROM students WHERE usn=?", (usn,))
        if row is None or not check_password_hash(row["password_hash"], request.form.get("password", "")):
            flash("Wrong USN or password.", "danger")
        else:
            keep = session.get("access", [])          # QR access survives login
            session.clear()
            session["student_id"] = row["id"]
            session["access"] = keep
            target = nxt
            if subject:
                exam = find_exam_by_subject(subject)
                if exam:
                    grant_access(exam["id"])
                    target = url_for("exam_instructions", exam_id=exam["id"])
                else:
                    flash(f"No exam found for subject code {subject}.", "warning")
            return mark_known(redirect(target or url_for("student_dashboard")))
    else:
        subject = clean_subject(request.args.get("subject"))
    return render_template("student_login.html", subject=subject, nxt=nxt)


# ================================================================ admin: home
@app.route("/admin/dashboard")
@admin_required
def admin_dashboard():
    if g.admin["is_main"]:
        return redirect(url_for("admin_students"))
    me = g.admin["id"]
    stats = {
        "questions": db.query_one("SELECT COUNT(*) c FROM questions WHERE created_by=?", (me,))["c"],
        "exams": db.query_one("SELECT COUNT(*) c FROM exams WHERE created_by=?", (me,))["c"],
        "notes": db.query_one("SELECT COUNT(*) c FROM notes WHERE uploaded_by=?", (me,))["c"],
        "subjects": db.query_one("SELECT COUNT(DISTINCT subject_code) c FROM questions "
                                 "WHERE created_by=? AND subject_code!=''", (me,))["c"],
    }
    chart = db.query_all(
        "SELECT e.title, ROUND(AVG(a.percent),1) avg_percent FROM exams e "
        "JOIN attempts a ON a.exam_id=e.id AND a.status='submitted' "
        "WHERE e.created_by=? GROUP BY e.id ORDER BY e.id", (me,))
    return render_template("admin_dashboard.html", stats=stats,
                           chart_labels=[r["title"] for r in chart],
                           chart_values=[r["avg_percent"] for r in chart])


# ============================================================ main admin: students
@app.route("/admin/students")
@main_admin_required
def admin_students():
    status = request.args.get("status", "all")
    search = request.args.get("q", "").strip()
    sql = ("SELECT s.*, (SELECT COUNT(*) FROM attempts a WHERE a.student_id=s.id "
           "AND a.status='submitted') done FROM students s WHERE 1=1")
    args = []
    if status == "waiting":
        sql += " AND s.approved=0"
    elif status == "approved":
        sql += " AND s.approved=1"
    if search:
        sql += " AND (s.usn LIKE ? OR s.name LIKE ? OR s.email LIKE ? OR s.phone LIKE ?)"
        args += [f"%{search}%"] * 4
    return render_template(
        "admin_students.html", students=db.query_all(sql + " ORDER BY s.id DESC", args),
        status=status, search=search,
        waiting=db.query_one("SELECT COUNT(*) c FROM students WHERE approved=0")["c"],
        waiting_admins=db.query_one("SELECT COUNT(*) c FROM admins WHERE approved=0")["c"])


@app.route("/admin/students/<int:student_id>/approve", methods=["POST"])
@main_admin_required
def student_approve(student_id):
    db.execute("UPDATE students SET approved=1 WHERE id=?", (student_id,))
    flash("Student approved. They can now attend exams.", "success")
    return redirect(request.referrer or url_for("admin_students"))


@app.route("/admin/students/<int:student_id>/revoke", methods=["POST"])
@main_admin_required
def student_revoke(student_id):
    db.execute("UPDATE students SET approved=0 WHERE id=?", (student_id,))
    flash("Approval removed. The student cannot attend exams.", "warning")
    return redirect(request.referrer or url_for("admin_students"))


@app.route("/admin/students/<int:student_id>/delete", methods=["POST"])
@main_admin_required
def student_delete(student_id):
    db.execute("DELETE FROM students WHERE id=?", (student_id,))
    flash("Student removed.", "success")
    return redirect(request.referrer or url_for("admin_students"))


@app.route("/admin/students/approve-all", methods=["POST"])
@main_admin_required
def student_approve_all():
    db.execute("UPDATE students SET approved=1 WHERE approved=0")
    flash("All waiting students approved.", "success")
    return redirect(url_for("admin_students"))


# ================================================================ admin: admins
@app.route("/admin/admins")
@main_admin_required
def admin_admins():
    return render_template("admin_admins.html",
                           admins=db.query_all("SELECT * FROM admins ORDER BY id"))


@app.route("/admin/admins/<int:admin_id>/approve", methods=["POST"])
@main_admin_required
def admin_approve(admin_id):
    db.execute("UPDATE admins SET approved=1 WHERE id=?", (admin_id,))
    flash("Admin approved.", "success")
    return redirect(url_for("admin_admins"))


@app.route("/admin/admins/<int:admin_id>/delete", methods=["POST"])
@main_admin_required
def admin_delete(admin_id):
    target = db.query_one("SELECT * FROM admins WHERE id=?", (admin_id,))
    if target is None:
        abort(404)
    if target["is_main"]:
        flash("The Main Admin cannot be deleted.", "danger")
    else:
        db.execute("DELETE FROM admins WHERE id=?", (admin_id,))
        flash("Admin removed.", "success")
    return redirect(url_for("admin_admins"))


@app.route("/admin/admins/<int:admin_id>/reset", methods=["POST"])
@main_admin_required
def admin_reset_password(admin_id):
    new_password = request.form.get("new_password", "")
    if len(new_password) < 6:
        flash("New password must be at least 6 characters.", "danger")
    else:
        db.execute("UPDATE admins SET password_hash=? WHERE id=?",
                   (generate_password_hash(new_password), admin_id))
        flash("Password updated.", "success")
    return redirect(url_for("admin_admins"))


# ================================================================ admin: notes
def save_pdf_upload(file_storage, title):
    """Save a PDF to the private folder and extract its text. Returns (note_id, text)."""
    filename = uuid.uuid4().hex + ".pdf"
    path = os.path.join(app.config["NOTES_FOLDER"], filename)
    file_storage.save(path)
    try:
        text = extract_pdf_text(path)
    except Exception as error:                      # broken / encrypted PDF
        os.remove(path)
        raise ValueError(f"Could not read this PDF: {error}")
    note_id = db.execute(
        "INSERT INTO notes(title,filename,original_name,text,uploaded_by,created_at) "
        "VALUES(?,?,?,?,?,?)",
        (title, filename, file_storage.filename, text, g.admin["id"], stamp()))
    return note_id, text


@app.route("/admin/notes", methods=["GET", "POST"])
@subject_admin_required
def admin_notes():
    if request.method == "POST":
        file = request.files.get("pdf")
        title = request.form.get("title", "").strip()
        if not file or not file.filename.lower().endswith(".pdf") or not is_pdf(file):
            flash("Please choose a valid PDF file.", "danger")
        else:
            try:
                _, text = save_pdf_upload(file, title or file.filename)
                if text.strip():
                    flash(f"Uploaded. Extracted {len(text.split())} words.", "success")
                else:
                    flash("Uploaded, but no text could be extracted (scanned PDF?).", "warning")
            except ValueError as error:
                flash(str(error), "danger")
        return redirect(url_for("admin_notes"))
    notes = db.query_all("SELECT id,title,original_name,created_at,LENGTH(text) chars FROM notes "
                         "WHERE uploaded_by=? ORDER BY id DESC"
                         if False else "SELECT id,title,original_name,created_at,LENGTH(text) chars FROM notes "
                         "WHERE uploaded_by=? ORDER BY id DESC", (g.admin["id"],))
    return render_template("admin_notes.html", notes=notes)


def get_note_or_404(note_id):
    note = db.query_one("SELECT * FROM notes WHERE id=? AND uploaded_by=?",
                        (note_id, g.admin["id"]))
    if note is None:
        abort(404)
    return note


@app.route("/admin/notes/<int:note_id>/view")
@subject_admin_required
def note_view(note_id):
    note = get_note_or_404(note_id)
    return send_from_directory(app.config["NOTES_FOLDER"], note["filename"],
                               mimetype="application/pdf")


@app.route("/admin/notes/<int:note_id>/download")
@subject_admin_required
def note_download(note_id):
    note = get_note_or_404(note_id)
    return send_from_directory(app.config["NOTES_FOLDER"], note["filename"],
                               as_attachment=True, download_name=note["original_name"])


@app.route("/admin/notes/<int:note_id>/delete", methods=["POST"])
@subject_admin_required
def note_delete(note_id):
    note = get_note_or_404(note_id)
    path = os.path.join(app.config["NOTES_FOLDER"], note["filename"])
    if os.path.exists(path):
        os.remove(path)
    db.execute("DELETE FROM notes WHERE id=?", (note_id,))
    flash("Note deleted.", "success")
    return redirect(url_for("admin_notes"))


# ====================================================== admin: auto-generation
@app.route("/admin/generate", methods=["GET", "POST"])
@subject_admin_required
def admin_generate():
    info, warnings = [], []
    if request.method == "POST":
        mode = request.form.get("mode")
        topic = request.form.get("topic", "").strip()
        subject = clean_subject(request.form.get("subject_code"))
        try:
            count = max(1, min(20, int(request.form.get("count", 10))))
            marks = max(1, min(100, int(request.form.get("marks", 1))))
        except ValueError:
            count, marks = 10, 1
        difficulty = request.form.get("difficulty", "Medium")
        if difficulty not in ("Easy", "Medium", "Hard"):
            difficulty = "Medium"

        source_text, source_label = "", ""
        if not topic:
            warnings.append("Please enter a topic.")
        elif not SUBJECT_RE.match(subject):
            warnings.append("Enter a valid subject code (example: BCS101).")
        elif mode == "topic":                                   # Option A
            notes = db.query_all("SELECT title,text FROM notes WHERE uploaded_by=?", (g.admin["id"],))
            if not notes:
                warnings.append("No notes uploaded yet. Upload PDF notes first.")
            else:
                source_text = "\n".join(n["text"] for n in notes)
                matching = [f'{n["title"]} ({len(relevant_sentences(n["text"], topic))} sentences)'
                            for n in notes if relevant_sentences(n["text"], topic)]
                if matching:
                    info.append("Matching notes: " + ", ".join(matching))
            source_label = "topic"
        elif mode == "pdf":                                     # Option B
            file = request.files.get("pdf")
            if not file or not file.filename.lower().endswith(".pdf") or not is_pdf(file):
                warnings.append("Please choose a valid PDF file.")
            else:
                try:
                    if request.form.get("save_note"):
                        _, source_text = save_pdf_upload(file, file.filename)
                    else:
                        temp_path = os.path.join(app.config["NOTES_FOLDER"], "tmp_" + uuid.uuid4().hex)
                        file.save(temp_path)
                        try:
                            source_text = extract_pdf_text(temp_path)
                        finally:
                            os.remove(temp_path)
                except Exception as error:
                    warnings.append(f"Could not read this PDF: {error}")
            source_label = "pdf"
        else:
            warnings.append("Choose Option A or Option B.")

        if source_text or (not warnings and source_label):
            result = generate_questions(source_text, topic, count)
            warnings.extend(result["warnings"])
            for q in result["questions"]:
                insert_question(q["text"], q["options"], q["correct"], marks, difficulty,
                                topic, subject, source_label)
            if result["questions"]:
                flash(f"{len(result['questions'])} question(s) added to subject {subject}.", "success")
                for w in warnings:
                    flash(w, "warning")
                return redirect(url_for("admin_questions", subject=subject))
    return render_template("admin_generate.html", info=info, warnings=warnings,
                           note_count=db.query_one("SELECT COUNT(*) c FROM notes WHERE uploaded_by=?",
                                                  (g.admin["id"],))["c"])


# =============================================== admin: generate from topic only
@app.route("/admin/topic-generate", methods=["GET", "POST"])
@subject_admin_required
def topic_generate():
    warnings = []
    if request.method == "POST":
        topic = request.form.get("topic", "").strip()[:100]
        subject = clean_subject(request.form.get("subject_code"))
        try:
            count = max(1, min(20, int(request.form.get("count", 10))))
            marks = max(1, min(100, int(request.form.get("marks", 1))))
        except ValueError:
            count, marks = 10, 1
        difficulty = request.form.get("difficulty", "Medium")
        if difficulty not in ("Easy", "Medium", "Hard"):
            difficulty = "Medium"
        if not topic:
            warnings.append("Please enter a topic.")
        elif not SUBJECT_RE.match(subject):
            warnings.append("Enter a valid subject code (example: BCS101).")
        else:
            try:
                text, titles = fetch_topic_text(topic)
            except Exception:
                app.logger.exception("Could not fetch topic text")
                warnings.append("Could not reach Wikipedia. Check your internet and try again.")
            else:
                result = generate_by_difficulty(text, topic, difficulty, count)
                for q in result["questions"]:
                    insert_question(q["text"], q["options"], q["correct"], marks, difficulty,
                                    topic, subject, "wikipedia")
                warnings.extend(result["warnings"])
                if result["questions"]:
                    flash(f"{len(result['questions'])} question(s) generated from Wikipedia "
                          f"({', '.join(titles)}) and added to subject {subject}.", "success")
                    for w in warnings:
                        flash(w, "warning")
                    return redirect(url_for("admin_questions", subject=subject))
    return render_template("topic_generate.html", warnings=warnings)


# ================================================================= admin: MCQs
def insert_question(text, options, correct, marks, difficulty, topic, subject, source):
    db.execute(
        "INSERT INTO questions(text,opt_a,opt_b,opt_c,opt_d,correct,marks,difficulty,topic,"
        "subject_code,status,source,created_by,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (text, options[0], options[1], options[2], options[3], correct, marks, difficulty,
         topic, subject, "approved", source, g.admin["id"], stamp()))


def own_question_or_404(qid):
    q = db.query_one("SELECT * FROM questions WHERE id=? AND created_by=?", (qid, g.admin["id"]))
    if q is None:
        abort(404)
    return q


def question_locked(question_id):
    """A question used in an exam that students already attempted must not change."""
    return db.query_one(
        "SELECT 1 FROM exam_questions eq JOIN attempts a ON a.exam_id=eq.exam_id "
        "WHERE eq.question_id=? LIMIT 1", (question_id,)) is not None


def recalc_exam_total(exam_id):
    total = db.query_one(
        "SELECT COALESCE(SUM(q.marks),0) t FROM exam_questions eq "
        "JOIN questions q ON q.id=eq.question_id WHERE eq.exam_id=?", (exam_id,))["t"]
    db.execute("UPDATE exams SET total_marks=? WHERE id=?", (total, exam_id))


@app.route("/admin/questions")
@subject_admin_required
def admin_questions():
    subject = clean_subject(request.args.get("subject"))
    search = request.args.get("q", "").strip()
    sql, args = "SELECT * FROM questions WHERE created_by=?", [g.admin["id"]]
    if subject:
        sql += " AND subject_code=?"
        args.append(subject)
    if search:
        sql += " AND (topic LIKE ? OR text LIKE ?)"
        args += [f"%{search}%", f"%{search}%"]
    questions = db.query_all(sql + " ORDER BY id DESC", args)
    subjects = [r["subject_code"] for r in db.query_all(
        "SELECT DISTINCT subject_code FROM questions WHERE created_by=? AND subject_code!='' "
        "ORDER BY subject_code", (g.admin["id"],))]
    return render_template("admin_questions.html", questions=questions, subject=subject,
                           subjects=subjects, search=search)


def read_question_form():
    """Return (data_dict, error_message)."""
    f = request.form
    data = {
        "text": f.get("text", "").strip(),
        "options": [f.get(k, "").strip() for k in ("opt_a", "opt_b", "opt_c", "opt_d")],
        "correct": f.get("correct", ""),
        "difficulty": f.get("difficulty", "Medium"),
        "topic": f.get("topic", "").strip(),
        "subject_code": clean_subject(f.get("subject_code")),
    }
    try:
        data["marks"] = int(f.get("marks", 1))
    except ValueError:
        data["marks"] = 0
    if not SUBJECT_RE.match(data["subject_code"]):
        return data, "Enter a valid subject code (example: BCS101)."
    if not data["text"]:
        return data, "Question text is required."
    if any(not o for o in data["options"]):
        return data, "All four options are required."
    if len({o.lower() for o in data["options"]}) < 4:
        return data, "The four options must be different."
    if data["correct"] not in ("A", "B", "C", "D"):
        return data, "Select the correct answer."
    if not 1 <= data["marks"] <= 100:
        return data, "Marks must be between 1 and 100."
    if data["difficulty"] not in ("Easy", "Medium", "Hard"):
        return data, "Choose a difficulty."
    return data, None


@app.route("/admin/questions/new", methods=["GET", "POST"])
@subject_admin_required
def question_new():
    if request.method == "POST":
        data, error = read_question_form()
        if error:
            flash(error, "danger")
            return render_template("question_form.html", q=None, form=data)
        insert_question(data["text"], data["options"], data["correct"], data["marks"],
                        data["difficulty"], data["topic"], data["subject_code"], "manual")
        flash("Question added.", "success")
        return redirect(url_for("admin_questions", subject=data["subject_code"]))
    return render_template("question_form.html", q=None, form=None)


@app.route("/admin/questions/<int:qid>/edit", methods=["GET", "POST"])
@subject_admin_required
def question_edit(qid):
    q = own_question_or_404(qid)
    if question_locked(qid):
        flash("This question is used in an exam that students already attempted.", "danger")
        return redirect(url_for("admin_questions"))
    if request.method == "POST":
        data, error = read_question_form()
        if error:
            flash(error, "danger")
            return render_template("question_form.html", q=q, form=data)
        o = data["options"]
        db.execute(
            "UPDATE questions SET text=?,opt_a=?,opt_b=?,opt_c=?,opt_d=?,correct=?,marks=?,"
            "difficulty=?,topic=?,subject_code=? WHERE id=?",
            (data["text"], o[0], o[1], o[2], o[3], data["correct"], data["marks"],
             data["difficulty"], data["topic"], data["subject_code"], qid))
        for row in db.query_all("SELECT exam_id FROM exam_questions WHERE question_id=?", (qid,)):
            recalc_exam_total(row["exam_id"])
        flash("Question updated.", "success")
        return redirect(url_for("admin_questions", subject=data["subject_code"]))
    return render_template("question_form.html", q=q, form=None)


@app.route("/admin/questions/<int:qid>/delete", methods=["POST"])
@subject_admin_required
def question_delete(qid):
    own_question_or_404(qid)
    if question_locked(qid):
        flash("This question is used in an exam that students already attempted.", "danger")
    else:
        exam_ids = [r["exam_id"] for r in
                    db.query_all("SELECT exam_id FROM exam_questions WHERE question_id=?", (qid,))]
        db.execute("DELETE FROM questions WHERE id=?", (qid,))
        for exam_id in exam_ids:
            recalc_exam_total(exam_id)
        flash("Question deleted.", "success")
    return redirect(request.referrer or url_for("admin_questions"))


# ================================================================ admin: exams
@app.route("/admin/exams")
@subject_admin_required
def admin_exams():
    exams = db.query_all(
        "SELECT e.*, (SELECT COUNT(*) FROM exam_questions WHERE exam_id=e.id) qcount "
        "FROM exams e WHERE e.created_by=? ORDER BY e.id DESC", (g.admin["id"],))
    return render_template("admin_exams.html", exams=exams)


def read_exam_form():
    f = request.form
    data = {"title": f.get("title", "").strip(), "exam_date": f.get("exam_date", ""),
            "subject_code": clean_subject(f.get("subject_code")),
            "question_ids": [int(x) for x in f.getlist("question_ids") if x.isdigit()]}
    try:
        data["duration_min"] = int(f.get("duration_min", 0))
        data["pass_percent"] = int(f.get("pass_percent", 40))
        parse_dt(data["exam_date"])
    except ValueError:
        return data, "Enter a valid date/time, duration and pass percentage."
    if not data["title"]:
        return data, "Exam title is required."
    if not SUBJECT_RE.match(data["subject_code"]):
        return data, "Enter a valid subject code (example: BCS101)."
    if db.query_one("SELECT 1 FROM exams WHERE subject_code=? AND created_by!=?",
                    (data["subject_code"], g.admin["id"])):
        return data, "This subject code is already used by another admin's exam."
    if not 1 <= data["duration_min"] <= 600:
        return data, "Duration must be 1-600 minutes."
    if not 0 <= data["pass_percent"] <= 100:
        return data, "Pass percentage must be 0-100."
    ids = sorted(set(data["question_ids"]))
    if not ids:
        return data, "Select at least one question."
    found = db.query_one(
        "SELECT COUNT(*) c FROM questions WHERE created_by=? AND subject_code=? AND id IN (%s)"
        % ",".join("?" * len(ids)), (g.admin["id"], data["subject_code"], *ids))["c"]
    if found != len(ids):
        return data, "Select only your own questions that have this subject code."
    return data, None


def own_questions():
    return db.query_all("SELECT * FROM questions WHERE created_by=? ORDER BY subject_code, topic, id",
                        (g.admin["id"],))


@app.route("/admin/exams/new", methods=["GET", "POST"])
@subject_admin_required
def exam_new():
    if request.method == "POST":
        data, error = read_exam_form()
        if error:
            flash(error, "danger")
            return render_template("exam_form.html", exam=None, form=data,
                                   questions=own_questions(), selected=set(data["question_ids"]))
        exam_id = db.execute(
            "INSERT INTO exams(title,subject_code,exam_date,duration_min,pass_percent,access_code,"
            "created_by,created_at) VALUES(?,?,?,?,?,?,?,?)",
            (data["title"], data["subject_code"], data["exam_date"], data["duration_min"],
             data["pass_percent"],
             "".join(secrets.choice("ABCDEFGHJKLMNPQRSTUVWXYZ23456789") for _ in range(6)),
             g.admin["id"], stamp()))
        for qid in data["question_ids"]:
            db.get_db().execute("INSERT OR IGNORE INTO exam_questions VALUES(?,?)", (exam_id, qid))
        db.get_db().commit()
        recalc_exam_total(exam_id)
        flash("Exam created. Show the QR code below to your students.", "success")
        return redirect(url_for("exam_detail", exam_id=exam_id))
    return render_template("exam_form.html", exam=None, form=None,
                           questions=own_questions(), selected=set())


def get_exam_or_404(exam_id):
    exam = db.query_one("SELECT * FROM exams WHERE id=?", (exam_id,))
    if exam is None:
        abort(404)
    if g.admin is not None and exam["created_by"] != g.admin["id"]:
        abort(404)                                  # admins see only their own exams
    return exam


@app.route("/admin/exams/<int:exam_id>/edit", methods=["GET", "POST"])
@subject_admin_required
def exam_edit(exam_id):
    exam = get_exam_or_404(exam_id)
    if db.query_one("SELECT 1 FROM attempts WHERE exam_id=?", (exam_id,)):
        flash("Students have already started this exam, so it cannot be edited.", "danger")
        return redirect(url_for("exam_detail", exam_id=exam_id))
    if request.method == "POST":
        data, error = read_exam_form()
        if error:
            flash(error, "danger")
            return render_template("exam_form.html", exam=exam, form=data,
                                   questions=own_questions(), selected=set(data["question_ids"]))
        db.execute("UPDATE exams SET title=?,subject_code=?,exam_date=?,duration_min=?,pass_percent=? "
                   "WHERE id=?", (data["title"], data["subject_code"], data["exam_date"],
                                  data["duration_min"], data["pass_percent"], exam_id))
        db.get_db().execute("DELETE FROM exam_questions WHERE exam_id=?", (exam_id,))
        for qid in data["question_ids"]:
            db.get_db().execute("INSERT OR IGNORE INTO exam_questions VALUES(?,?)", (exam_id, qid))
        db.get_db().commit()
        recalc_exam_total(exam_id)
        flash("Exam updated.", "success")
        return redirect(url_for("exam_detail", exam_id=exam_id))
    selected = {r["question_id"] for r in
                db.query_all("SELECT question_id FROM exam_questions WHERE exam_id=?", (exam_id,))}
    return render_template("exam_form.html", exam=exam, form=None,
                           questions=own_questions(), selected=selected)


@app.route("/admin/exams/<int:exam_id>/delete", methods=["POST"])
@subject_admin_required
def exam_delete(exam_id):
    get_exam_or_404(exam_id)
    db.execute("DELETE FROM exams WHERE id=?", (exam_id,))
    flash("Exam deleted.", "success")
    return redirect(url_for("admin_exams"))


@app.route("/admin/exams/<int:exam_id>")
@subject_admin_required
def exam_detail(exam_id):
    exam = get_exam_or_404(exam_id)
    questions = db.query_all(
        "SELECT q.* FROM exam_questions eq JOIN questions q ON q.id=eq.question_id "
        "WHERE eq.exam_id=? ORDER BY q.id", (exam_id,))
    return render_template("exam_detail.html", exam=exam, questions=questions, state=exam_state(exam),
                           entry_url=url_for("exam_entry", exam_id=exam_id, code=exam["access_code"],
                                             _external=True))


@app.route("/admin/exams/<int:exam_id>/toggle-closed", methods=["POST"])
@subject_admin_required
def exam_toggle_closed(exam_id):
    exam = get_exam_or_404(exam_id)
    new_value = 0 if exam["closed"] else 1
    db.execute("UPDATE exams SET closed=? WHERE id=?", (new_value, exam_id))
    flash("Exam closed. Students cannot start it now." if new_value
          else "Exam reopened. Students can start it.", "success")
    return redirect(url_for("exam_detail", exam_id=exam_id))


@app.route("/admin/exams/<int:exam_id>/publish", methods=["POST"])
@subject_admin_required
def exam_publish(exam_id):
    exam = get_exam_or_404(exam_id)
    new_value = 0 if exam["published"] else 1
    db.execute("UPDATE exams SET published=? WHERE id=?", (new_value, exam_id))
    flash("Results are now visible to students." if new_value else "Results hidden from students.",
          "success")
    return redirect(request.referrer or url_for("exam_detail", exam_id=exam_id))


@app.route("/admin/exams/<int:exam_id>/qr.png")
@subject_admin_required
def exam_qr(exam_id):
    exam = get_exam_or_404(exam_id)
    try:
        import qrcode
    except ImportError:
        return Response("qrcode library not installed", status=503)
    url = url_for("exam_entry", exam_id=exam_id, code=exam["access_code"], _external=True)
    image = qrcode.make(url)
    buffer = io.BytesIO()
    image.save(buffer, "PNG")
    buffer.seek(0)
    return send_file(buffer, mimetype="image/png")


# ============================================================= admin: reports
@app.route("/admin/reports")
@subject_admin_required
def admin_reports():
    exams = db.query_all(
        "SELECT e.*, (SELECT COUNT(*) FROM attempts WHERE exam_id=e.id AND status='submitted') done "
        "FROM exams e WHERE e.created_by=? ORDER BY e.id DESC", (g.admin["id"],))
    return render_template("admin_reports.html", exams=exams)


def attendance_rows(exam_id):
    """Every approved student, with their attempt in this exam (if any)."""
    return db.query_all(
        "SELECT s.usn, s.name, a.started_at, a.submitted_at, a.status FROM students s "
        "LEFT JOIN attempts a ON a.student_id=s.id AND a.exam_id=? "
        "WHERE s.approved=1 ORDER BY s.usn", (exam_id,))


def result_rows(exam_id):
    return db.query_all(
        "SELECT s.usn, s.name, a.score, a.total, a.percent, a.result, a.submitted_at "
        "FROM attempts a JOIN students s ON s.id=a.student_id "
        "WHERE a.exam_id=? AND a.status='submitted' ORDER BY s.usn", (exam_id,))


@app.route("/admin/exams/<int:exam_id>/report")
@subject_admin_required
def exam_report(exam_id):
    exam = get_exam_or_404(exam_id)
    attendance = attendance_rows(exam_id)
    results = result_rows(exam_id)
    buckets = [0] * 5                                   # 0-20, 20-40, ... 80-100
    for r in results:
        buckets[min(int(r["percent"] // 20), 4)] += 1
    passed = sum(1 for r in results if r["result"] == "Pass")
    return render_template(
        "exam_report.html", exam=exam, attendance=attendance, results=results,
        present=sum(1 for a in attendance if a["status"]),
        chart={"pass": passed, "fail": len(results) - passed, "buckets": buckets})


def csv_response(filename, header, rows):
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(header)
    writer.writerows(rows)
    return Response(buffer.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": f"attachment; filename={filename}"})


@app.route("/admin/exams/<int:exam_id>/attendance.csv")
@subject_admin_required
def attendance_csv(exam_id):
    get_exam_or_404(exam_id)
    rows = []
    for a in attendance_rows(exam_id):
        status = "Submitted" if a["status"] == "submitted" else (
            "In progress" if a["status"] else "Absent")
        rows.append([a["usn"], a["name"] or "(not registered)", status,
                     a["started_at"] or "", a["submitted_at"] or ""])
    return csv_response(f"attendance_exam_{exam_id}.csv",
                        ["USN", "Name", "Attendance", "Started", "Submitted"], rows)


@app.route("/admin/exams/<int:exam_id>/results.csv")
@subject_admin_required
def results_csv(exam_id):
    get_exam_or_404(exam_id)
    rows = [[r["usn"], r["name"], r["score"], r["total"], r["percent"], r["result"]]
            for r in result_rows(exam_id)]
    return csv_response(f"results_exam_{exam_id}.csv",
                        ["USN", "Name", "Marks", "Total", "Percentage", "Result"], rows)


# ================================================================ student side
def is_eligible(exam_id, student):
    """A student may attend only after the Main Admin approved the account."""
    return bool(student["approved"])


def find_exam_by_subject(code):
    code = clean_subject(code)
    if not code:
        return None
    return db.query_one("SELECT * FROM exams WHERE subject_code=? ORDER BY id DESC", (code,))


def grant_access(exam_id):
    access = session.get("access", [])
    if exam_id not in access:
        access.append(exam_id)
    session["access"] = access


def get_attempt(exam_id, student_id):
    return db.query_one("SELECT * FROM attempts WHERE exam_id=? AND student_id=?",
                        (exam_id, student_id))


@app.route("/student/dashboard")
@student_required
def student_dashboard():
    exams = db.query_all(
        "SELECT e.*, a.status attempt_status FROM exams e "
        "JOIN attempts a ON a.exam_id=e.id AND a.student_id=? ORDER BY a.id DESC", (g.student["id"],))
    exam_rows = [{"exam": e, "state": exam_state(e)} for e in exams]
    history = db.query_all(
        "SELECT e.id, e.title, e.exam_date, e.published, a.status, a.score, a.total, a.percent, a.result "
        "FROM attempts a JOIN exams e ON e.id=a.exam_id WHERE a.student_id=? ORDER BY a.id DESC",
        (g.student["id"],))
    return render_template("student_dashboard.html", exam_rows=exam_rows, history=history)


@app.route("/exam/<int:exam_id>/entry")
def exam_entry(exam_id):
    """The page the QR code opens: login if the browser knows an account, else register."""
    exam = get_exam_or_404(exam_id)
    if request.args.get("code", "").upper() != exam["access_code"]:
        flash("Invalid exam link or code.", "danger")
        return redirect(url_for("student_dashboard") if g.student else url_for("student_login"))
    grant_access(exam_id)
    target = url_for("exam_instructions", exam_id=exam_id)
    if g.student is not None:
        return redirect(target)
    subject = exam["subject_code"] or None
    flash("Please log in to continue to the exam. New student? Use the Register link below.", "info")
    return redirect(url_for("student_login", subject=subject, next=target))


@app.route("/exam/enter-code", methods=["POST"])
@student_required
def exam_enter_code():
    exam = find_exam_by_subject(request.form.get("code"))
    if exam is None:
        flash("No exam found for that subject code.", "danger")
        return redirect(url_for("student_dashboard"))
    grant_access(exam["id"])
    return redirect(url_for("exam_instructions", exam_id=exam["id"]))


def check_student_access(exam):
    """Return an error message if the student may not open this exam, else None."""
    if not g.student["approved"]:
        return "Your account is waiting for Main Admin approval. You can attend after it is approved."
    if exam["id"] not in session.get("access", []):
        return "Enter the subject code (or scan the exam QR code) to open this exam."
    return None


@app.route("/exam/<int:exam_id>/instructions")
@student_required
def exam_instructions(exam_id):
    exam = get_exam_or_404(exam_id)
    error = check_student_access(exam)
    if error:
        flash(error, "danger")
        return redirect(url_for("student_dashboard"))
    qcount = db.query_one("SELECT COUNT(*) c FROM exam_questions WHERE exam_id=?", (exam_id,))["c"]
    return render_template("exam_instructions.html", exam=exam, qcount=qcount,
                           state=exam_state(exam), attempt=get_attempt(exam_id, g.student["id"]),
                           start=exam_window(exam)[0], end=exam_window(exam)[1])


@app.route("/exam/<int:exam_id>/start", methods=["POST"])
@student_required
def exam_start(exam_id):
    exam = get_exam_or_404(exam_id)
    error = check_student_access(exam)
    if error:
        flash(error, "danger")
        return redirect(url_for("student_dashboard"))
    attempt = get_attempt(exam_id, g.student["id"])
    if attempt:
        if attempt["status"] == "submitted":
            flash("You have already submitted this exam.", "info")
            return redirect(url_for("exam_result", exam_id=exam_id))
        return redirect(url_for("exam_take", exam_id=exam_id))
    state = exam_state(exam)
    if state == "upcoming":
        flash("This exam has not started yet.", "warning")
        return redirect(url_for("exam_instructions", exam_id=exam_id))
    if state == "closed":
        flash("This exam has been closed by the admin.", "danger")
        return redirect(url_for("exam_instructions", exam_id=exam_id))
    if db.query_one("SELECT COUNT(*) c FROM exam_questions WHERE exam_id=?", (exam_id,))["c"] == 0:
        flash("This exam has no questions.", "danger")
        return redirect(url_for("student_dashboard"))
    try:
        db.execute("INSERT INTO attempts(exam_id,student_id,started_at) VALUES(?,?,?)",
                   (exam_id, g.student["id"], stamp()))
    except sqlite3.IntegrityError:          # double click: attempt already exists
        pass
    return redirect(url_for("exam_take", exam_id=exam_id))


def seconds_left(attempt, exam):
    started = datetime.strptime(attempt["started_at"], "%Y-%m-%d %H:%M:%S")
    deadline = started + timedelta(minutes=exam["duration_min"])
    return int((deadline - now()).total_seconds())


def finalize_attempt(attempt, exam):
    """Evaluate answers and store the result. Safe to call twice."""
    rows = db.query_all(
        "SELECT q.correct, q.marks, a.selected FROM exam_questions eq "
        "JOIN questions q ON q.id=eq.question_id "
        "LEFT JOIN answers a ON a.question_id=q.id AND a.attempt_id=? WHERE eq.exam_id=?",
        (attempt["id"], exam["id"]))
    total = sum(r["marks"] for r in rows)
    score = sum(r["marks"] for r in rows if r["selected"] == r["correct"])
    percent = round(score * 100.0 / total, 2) if total else 0
    result = "Pass" if percent >= exam["pass_percent"] else "Fail"
    db.execute("UPDATE attempts SET status='submitted', submitted_at=?, score=?, total=?, "
               "percent=?, result=? WHERE id=? AND status='in_progress'",
               (stamp(), score, total, percent, result, attempt["id"]))


@app.route("/exam/<int:exam_id>/take")
@student_required
def exam_take(exam_id):
    exam = get_exam_or_404(exam_id)
    attempt = get_attempt(exam_id, g.student["id"])
    if attempt is None or not is_eligible(exam_id, g.student):
        return redirect(url_for("exam_instructions", exam_id=exam_id))
    if attempt["status"] == "submitted":
        return redirect(url_for("exam_result", exam_id=exam_id))
    remaining = seconds_left(attempt, exam)
    if remaining <= 0:                       # time ran out while away
        finalize_attempt(attempt, exam)
        flash("Time is over. Your exam was submitted automatically.", "info")
        return redirect(url_for("exam_result", exam_id=exam_id))
    rows = db.query_all(
        "SELECT q.id,q.text,q.opt_a,q.opt_b,q.opt_c,q.opt_d,q.marks FROM exam_questions eq "
        "JOIN questions q ON q.id=eq.question_id WHERE eq.exam_id=? ORDER BY q.id", (exam_id,))
    # NOTE: correct answers are NOT sent to the browser.
    questions = [{"id": r["id"], "text": r["text"], "marks": r["marks"],
                  "options": [r["opt_a"], r["opt_b"], r["opt_c"], r["opt_d"]]} for r in rows]
    saved = {str(r["question_id"]): r["selected"] for r in
             db.query_all("SELECT question_id,selected FROM answers WHERE attempt_id=?", (attempt["id"],))}
    return render_template("take_exam.html", exam=exam, remaining=remaining,
                           exam_data={"questions": questions, "saved": saved, "remaining": remaining,
                                      "saveUrl": url_for("exam_save", exam_id=exam_id)})


@app.route("/exam/<int:exam_id>/save", methods=["POST"])
@student_required
def exam_save(exam_id):
    exam = get_exam_or_404(exam_id)
    attempt = get_attempt(exam_id, g.student["id"])
    if attempt is None or attempt["status"] != "in_progress" or seconds_left(attempt, exam) < -15:
        return jsonify(ok=False, message="Exam is not active"), 400
    payload = request.get_json(silent=True) or {}
    qid, selected = payload.get("question_id"), payload.get("selected")
    valid = db.query_one("SELECT 1 FROM exam_questions WHERE exam_id=? AND question_id=?", (exam_id, qid))
    if not valid or selected not in ("A", "B", "C", "D"):
        return jsonify(ok=False, message="Invalid answer"), 400
    db.execute("INSERT INTO answers(attempt_id,question_id,selected) VALUES(?,?,?) "
               "ON CONFLICT(attempt_id,question_id) DO UPDATE SET selected=excluded.selected",
               (attempt["id"], qid, selected))
    return jsonify(ok=True)


@app.route("/exam/<int:exam_id>/submit", methods=["POST"])
@student_required
def exam_submit(exam_id):
    exam = get_exam_or_404(exam_id)
    attempt = get_attempt(exam_id, g.student["id"])
    if attempt is None:
        return redirect(url_for("exam_instructions", exam_id=exam_id))
    if attempt["status"] == "submitted":                 # duplicate submission blocked
        flash("This exam was already submitted.", "info")
        return redirect(url_for("exam_result", exam_id=exam_id))
    if seconds_left(attempt, exam) >= -15:               # still inside the allowed time
        try:
            answers = json.loads(request.form.get("answers", "{}"))
        except ValueError:
            answers = {}
        valid_ids = {r["question_id"] for r in
                     db.query_all("SELECT question_id FROM exam_questions WHERE exam_id=?", (exam_id,))}
        for qid, selected in answers.items():
            if qid.isdigit() and int(qid) in valid_ids and selected in ("A", "B", "C", "D"):
                db.get_db().execute(
                    "INSERT INTO answers(attempt_id,question_id,selected) VALUES(?,?,?) "
                    "ON CONFLICT(attempt_id,question_id) DO UPDATE SET selected=excluded.selected",
                    (attempt["id"], int(qid), selected))
        db.get_db().commit()
    finalize_attempt(attempt, exam)
    flash("Exam submitted successfully.", "success")
    return redirect(url_for("exam_result", exam_id=exam_id))


@app.route("/exam/<int:exam_id>/result")
@student_required
def exam_result(exam_id):
    exam = get_exam_or_404(exam_id)
    attempt = get_attempt(exam_id, g.student["id"])         # only THIS student's attempt
    if attempt is None or attempt["status"] != "submitted":
        flash("No submitted attempt found for this exam.", "warning")
        return redirect(url_for("student_dashboard"))
    return render_template("student_result.html", exam=exam, attempt=attempt)


# ================================================================ error pages
@app.errorhandler(413)
def too_large(error):
    flash("File too large (limit is 20 MB).", "danger")
    return redirect(request.referrer or url_for("index"))


@app.errorhandler(404)
def not_found(error):
    return render_template("error.html", code=404, message="Page not found"), 404


with app.app_context():
    db.init_db()

if __name__ == "__main__":
    # host 0.0.0.0 lets phones on the same Wi-Fi open the QR link
    app.run(host="0.0.0.0", port=5000, debug=True)

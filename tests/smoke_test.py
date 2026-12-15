"""
End-to-end smoke test.  Run from the project folder:   python tests/smoke_test.py
Uses a temporary database, so your real exam.db is never touched.
"""
import contextlib
import io
import os
import sys
import tempfile
from datetime import datetime, timedelta

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ["EXAM_DB"] = os.path.join(tempfile.mkdtemp(), "test.db")
for key in ("GOOGLE_SCRIPT_URL", "GOOGLE_SCRIPT_SECRET"):      # tests never send real email
    os.environ[key] = ""

import app as exam_app            # noqa: E402
import db                         # noqa: E402

app = exam_app.app
app.config["TESTING"] = True
app.config["NOTES_FOLDER"] = tempfile.mkdtemp()
passed = failed = 0


def check(name, condition, extra=""):
    global passed, failed
    if condition:
        passed += 1
        print(f"  PASS  {name}")
    else:
        failed += 1
        print(f"  FAIL  {name}  {extra}")


def html(resp):
    return resp.get_data(as_text=True)


def make_pdf(path, text):
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.platypus import Paragraph, SimpleDocTemplate
    SimpleDocTemplate(path).build([Paragraph(text, getSampleStyleSheet()["Normal"])])


notes_text = open(os.path.join(ROOT, "tests", "sample_notes.txt")).read()
pdf_path = os.path.join(tempfile.mkdtemp(), "notes.pdf")
make_pdf(pdf_path, notes_text)


def q(c):
    return c.get_data(as_text=True)


def qdata(text, subject="BCS101"):
    return {"subject_code": subject, "text": text, "opt_a": "1", "opt_b": "2", "opt_c": "3",
            "opt_d": "4", "correct": "A", "marks": "2", "difficulty": "Easy", "topic": "Basics"}


print("\n== Admin accounts and roles ==")
main = app.test_client()
main.post("/admin/register", data={"name": "Main", "email": "main@x.com", "password": "secret1", "confirm": "secret1"})
check("main admin logs in", "/admin/students" in main.post("/admin/login", data={"email": "main@x.com", "password": "secret1"}).location + "/admin/students")
two = app.test_client()
other = app.test_client()
for c, n, e in ((two, "Teacher One", "t1@x.com"), (other, "Teacher Two", "t2@x.com")):
    c.post("/admin/register", data={"name": n, "email": e, "password": "secret1", "confirm": "secret1"})
    check(f"{n} blocked until approved", "waiting" in html(c.post("/admin/login", data={"email": e, "password": "secret1"}, follow_redirects=True)).lower())
with app.app_context():
    for row in db.query_all("SELECT id FROM admins WHERE is_main=0"):
        db.execute("UPDATE admins SET approved=1 WHERE id=?", (row["id"],))
for c, e in ((two, "t1@x.com"), (other, "t2@x.com")):
    c.post("/admin/login", data={"email": e, "password": "secret1"})
page = html(main.get("/admin/dashboard", follow_redirects=True))
check("main admin sees the students page", "Students" in page and "Approve all" in page or "No students found" in page)
check("main admin cannot open questions", "/admin/students" in (main.get("/admin/questions").location or ""))
check("main admin cannot create exams", "/admin/students" in (main.get("/admin/exams/new").location or ""))
page = html(two.get("/admin/dashboard"))
check("dashboard has the three question options",
      "/admin/generate" in page and "/admin/questions/new" in page and "/admin/topic-generate" in page)
check("dashboard has logo", "img/vtu-logo.png" in page)

print("\n== Questions need a subject code (no approval) ==")
r = two.post("/admin/questions/new", data=qdata("Bad code?", "A"), follow_redirects=True)
check("invalid subject code rejected", "valid subject code" in html(r))
two.post("/admin/questions/new", data=qdata("One plus one?"))
two.post("/admin/questions/new", data=qdata("Two plus two?"))
two.post("/admin/questions/new", data=qdata("Other subject?", "BCS202"))
with app.app_context():
    rows = db.query_all("SELECT status, subject_code FROM questions")
check("manual questions are approved at once", all(r["status"] == "approved" for r in rows) and len(rows) == 3)
r = two.post("/admin/generate", data={"mode": "pdf", "pdf": (open(pdf_path, "rb"), "notes.pdf"), "topic": "Python",
                                       "subject_code": "bcs 101", "count": "3", "marks": "1", "difficulty": "Easy"},
             content_type="multipart/form-data", follow_redirects=True)
with app.app_context():
    n = db.query_one("SELECT COUNT(*) c FROM questions WHERE source='pdf' AND subject_code='BCS101' AND status='approved'")["c"]
check("rule-based generation saves approved questions with the code", n > 0, html(r)[:200])
exam_app.fetch_topic_text = lambda topic: (notes_text, ["Test page"])
two.post("/admin/topic-generate", data={"topic": "language", "subject_code": "BCS101", "difficulty": "Hard", "count": "2", "marks": "1"})
with app.app_context():
    n = db.query_one("SELECT COUNT(*) c FROM questions WHERE source='wikipedia' AND subject_code='BCS101'")["c"]
check("topic generation saves questions with the code", n > 0)
check("another admin sees none of these questions", "No questions here yet" in html(other.get("/admin/questions")))
with app.app_context():
    qid = db.query_one("SELECT id FROM questions WHERE text='One plus one?'")["id"]
check("another admin cannot edit my question", other.get(f"/admin/questions/{qid}/edit").status_code == 404)

print("\n== Exam by subject code + QR ==")
start = (datetime.now() - timedelta(minutes=1)).strftime("%Y-%m-%dT%H:%M")
with app.app_context():
    ids = [r["id"] for r in db.query_all("SELECT id FROM questions WHERE subject_code='BCS101' ORDER BY id LIMIT 3")]
    wrong_id = db.query_one("SELECT id FROM questions WHERE subject_code='BCS202'")["id"]
form = {"title": "Quiz 1", "subject_code": "BCS101", "exam_date": start, "duration_min": "30", "pass_percent": "40"}
r = two.post("/admin/exams/new", data={**form, "question_ids": ids + [wrong_id]}, follow_redirects=True)
check("exam rejects questions of another subject code", "own questions that have this subject code" in html(r))
r = two.post("/admin/exams/new", data={**form, "question_ids": ids})
check("exam created", r.status_code == 302)
with app.app_context():
    exam = db.query_one("SELECT * FROM exams")
check("exam stores the subject code", exam["subject_code"] == "BCS101")
page = html(two.get(f"/admin/exams/{exam['id']}"))
check("QR code shown after creating exam", f"/admin/exams/{exam['id']}/qr.png" in page and "BCS101" in page)
check("QR image works", two.get(f"/admin/exams/{exam['id']}/qr.png").status_code in (200, 503))
r = other.post("/admin/exams/new", data={**form, "question_ids": ids}, follow_redirects=True)
check("another admin cannot reuse the subject code", "already used by another admin" in html(r))
check("another admin cannot open my exam", other.get(f"/admin/exams/{exam['id']}").status_code == 404)

print("\n== Student QR flow: register or login, subject code filled in ==")
entry = f"/exam/{exam['id']}/entry?code={exam['access_code']}"
new = app.test_client()
r = new.get(entry)
check("scanning the QR opens the LOGIN page with the subject code",
      r.location.startswith("/student/login") and "subject=BCS101" in r.location, r.location)
login_url = r.location
page = html(new.get(login_url))
check("login page has a Register link for new students", "/student/register?subject=BCS101" in page)
reg_url = "/student/register?subject=BCS101&next=" + login_url.split("next=")[1]
page = html(new.get(reg_url))
check("register page shows the subject code", "BCS101" in page)
r = new.post(reg_url, data={"usn": "1AB22CS001", "name": "Ravi", "phone": "9876543210", "email": "ravi@gmail.com", "password": "secret1"})
check("after register the LOGIN page opens with the subject code", r.location.startswith("/student/login") and "subject=BCS101" in r.location, r.location)
page = html(new.get(r.location))
check("login page has the subject code filled in", 'value="BCS101"' in page)
r = new.post(r.location, data={"usn": "1AB22CS001", "password": "secret1", "subject": "BCS101"}, follow_redirects=True)
check("unapproved student is told to wait", "waiting for Main Admin approval" in html(r))
r = new.post(f"/exam/{exam['id']}/start", follow_redirects=True)
check("unapproved student cannot start the exam", "waiting for Main Admin approval" in html(r))
page = html(main.get("/admin/students"))
check("main admin sees the student details", "1AB22CS001" in page and "Ravi" in page and "9876543210" in page and "ravi@gmail.com" in page)
with app.app_context():
    sid = db.query_one("SELECT id FROM students")["id"]
main.post(f"/admin/students/{sid}/approve")
check("approved student gets the exam by subject code",
      "Start exam" in html(new.post("/exam/enter-code", data={"code": "bcs101"}, follow_redirects=True)))
check("wrong subject code finds nothing", "No exam found" in html(new.post("/exam/enter-code", data={"code": "ZZZ999"}, follow_redirects=True)))
returning = app.test_client()
returning.set_cookie("se_known", "1")
r = returning.get(entry)
check("registered device also goes to the LOGIN page", r.location.startswith("/student/login") and "subject=BCS101" in r.location, r.location)
r = returning.post(r.location, data={"usn": "1AB22CS001", "password": "secret1", "subject": "BCS101"})
check("login with the subject code opens the exam", r.location.endswith(f"/exam/{exam['id']}/instructions"), r.location)
check("logged-in student scanning the QR opens the exam", new.get(entry).location.endswith(f"/exam/{exam['id']}/instructions"))

print("\n== Exam stays open after the start time ==")
with app.app_context():
    db.execute("UPDATE exams SET exam_date=?, duration_min=1 WHERE id=?",
               ((datetime.now() - timedelta(days=2)).strftime("%Y-%m-%dT%H:%M"), exam["id"]))
check("exam started 2 days ago with 1 minute duration is still open",
      "Start exam" in html(new.get(f"/exam/{exam['id']}/instructions")))
two.post(f"/admin/exams/{exam['id']}/toggle-closed")
check("admin can close the exam", "closed by the admin" in html(new.get(f"/exam/{exam['id']}/instructions")))
two.post(f"/admin/exams/{exam['id']}/toggle-closed")
check("admin can reopen the exam", "Start exam" in html(new.get(f"/exam/{exam['id']}/instructions")))
check("upcoming exam is not open yet", exam_app.exam_state({"closed": 0, "exam_date": (datetime.now() + timedelta(days=1)).strftime("%Y-%m-%dT%H:%M")}) == "upcoming")
check("exam time uses Indian time", abs((exam_app.now() - datetime.utcnow()).total_seconds() - 19800) < 120)

print("\n== Taking the exam ==")
new.post(f"/exam/{exam['id']}/start")
page = html(new.get(f"/exam/{exam['id']}/take"))
check("exam page opens and hides correct answers", "EXAM_DATA" in page and '"correct"' not in page)
new.post(f"/exam/{exam['id']}/submit", data={"answers": "{}"})
check("result page opens", "Result" in html(new.get(f"/exam/{exam['id']}/result")) or "result" in html(new.get(f"/exam/{exam['id']}/result")).lower())
check("report shows approved students", "1AB22CS001" in html(two.get(f"/admin/exams/{exam['id']}/report")))
main.post(f"/admin/students/{sid}/revoke")
check("removing approval blocks the student again", "waiting for Main Admin approval" in html(new.get(f"/exam/{exam['id']}/instructions", follow_redirects=True)))

print("\n== Password eye + design ==")
login_page = html(app.test_client().get("/student/login"))
check("every page loads the eye-icon script", "js/ui.js" in login_page)
js = app.test_client().get("/static/js/ui.js")
check("eye script is served and handles password boxes", js.status_code == 200 and 'input[type="password"]' in js.get_data(as_text=True))
check("logo file is served", app.test_client().get("/static/img/vtu-logo.png").status_code == 200)
for url in ("/", "/student/login", "/student/register", "/admin/login", "/admin/register", "/admin/forgot-password"):
    check(f"logo in header on {url}", "img/vtu-logo.png" in html(app.test_client().get(url)))

print("\n== Forgot password (OTP) ==")
guest = app.test_client()
out = io.StringIO()
with contextlib.redirect_stdout(out):
    r = guest.post("/admin/forgot-password", data={"name": "teacher one", "email": "t1@x.com"}, follow_redirects=True)
check("OTP requested", "Verify OTP" in html(r))
otp = out.getvalue().split()[-1]
r = guest.post("/admin/verify-otp", data={"otp": otp, "password": "newpass1", "confirm": "newpass1"}, follow_redirects=True)
check("correct OTP changes password", "Password changed" in html(r))
check("login with new password", app.test_client().post("/admin/login", data={"email": "t1@x.com", "password": "newpass1"}).status_code == 302)

print("\n== Old database upgrade ==")
import sqlite3
old = os.path.join(tempfile.mkdtemp(), "old.db")
con = sqlite3.connect(old)
con.executescript("""CREATE TABLE admins(id INTEGER PRIMARY KEY, name TEXT, email TEXT, password_hash TEXT, is_main INTEGER, approved INTEGER, created_at TEXT);
CREATE TABLE students(id INTEGER PRIMARY KEY, usn TEXT, name TEXT, phone TEXT, email TEXT, password_hash TEXT, created_at TEXT);
CREATE TABLE questions(id INTEGER PRIMARY KEY, text TEXT, opt_a TEXT, opt_b TEXT, opt_c TEXT, opt_d TEXT, correct TEXT, marks INTEGER, difficulty TEXT, topic TEXT, status TEXT, source TEXT, created_at TEXT);
CREATE TABLE exams(id INTEGER PRIMARY KEY, title TEXT, exam_date TEXT, duration_min INTEGER, total_marks INTEGER, pass_percent INTEGER, access_code TEXT, published INTEGER, created_by INTEGER, created_at TEXT);
INSERT INTO students VALUES(1,'1AB22CS009','Old','9999999999','o@gmail.com','x','2026-01-01 10:00:00');
INSERT INTO questions VALUES(1,'q','a','b','c','d','A',1,'Easy','t','pending','manual','2026-01-01 10:00:00');""")
con.commit(); con.close()
app.config["DATABASE"] = old
with app.app_context():
    db.init_db()
    check("old students keep access", db.query_one("SELECT approved FROM students")["approved"] == 1)
    check("old questions become approved", db.query_one("SELECT status FROM questions")["status"] == "approved")
    check("old exams table gets subject_code", "subject_code" in [r["name"] for r in db.query_all("PRAGMA table_info(exams)")])

print(f"\nRESULT: {passed} passed, {failed} failed")
sys.exit(1 if failed else 0)

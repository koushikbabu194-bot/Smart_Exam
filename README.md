# Smart Online Examination System

Flask + SQLite + Bootstrap exam system with **rule-based (non-AI)** MCQ generation.
No AI assistant, chatbot, AI API, machine learning or external AI service is used anywhere.

## Run it (VS Code + Windows PowerShell)

1. Install **Python 3.10+** from python.org (tick *"Add python.exe to PATH"*).
2. In VS Code: **File → Open Folder…** → choose the `exam_system` folder.
3. Open the terminal: **Terminal → New Terminal** (PowerShell).
4. Run these one by one:

```powershell
python -m venv venv
venv\Scripts\Activate.ps1
pip install -r requirements.txt
python app.py
```

If PowerShell says *"running scripts is disabled"*, run this once and activate again:

```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
```

5. Open **http://127.0.0.1:5000** in your browser.
   The database (`exam.db`) is created automatically on first run.

Stop the server with `Ctrl + C`. (Bootstrap, Chart.js and Three.js load from a CDN, so you need internet for the styling/charts.)

## First-time walkthrough

1. **Admin → Register.** The first admin becomes the **Main Admin**. Later admins must be approved by the Main Admin (*Admins* menu).
2. **Notes** → upload a PDF (text is extracted with PyMuPDF).
3. **Generate** → Option A (topic from your notes) or Option B (upload a PDF + topic). Questions arrive as *pending*; **Edit / Delete / Approve** them in **Questions**.
   You can also add MCQs by hand (*Add question manually*) – those are approved immediately.
4. **Exams → Create exam**: title, date/time, duration, pass %, pick approved questions (total marks = sum of their marks).
5. Open the exam → add eligible students (type USNs or upload a CSV; max **100**; duplicates ignored) and show the **QR code**.
6. **Students** register (USN, name, phone, Gmail, password) and log in. They scan the QR (or type the 6-letter exam code on their dashboard) → *Start exam*.
7. After exams: **Publish results**. Students only see their own result once published.
8. **Reports** → attendance + results tables, charts, CSV downloads.

### Make the QR code work on phones
`localhost` only works on your own PC. To scan with a phone on the same Wi-Fi:
1. Find your PC's IP: `ipconfig` → *IPv4 Address* (e.g. `192.168.1.5`).
2. Open the admin site as `http://192.168.1.5:5000` (not localhost) and then open the exam page – the QR now contains that address.
3. Allow Python through Windows Firewall if asked.

### CSV format for eligible students
```
usn
1AB22IS001
1AB22IS002
```
(A column named `usn`, or just USNs in the first column.)

## Forgot password (admin)
1. On **Admin Login**, click **Forgot password?**
2. Enter the admin name and registered Gmail.
3. Enter the 6-digit OTP from that inbox (valid 5 minutes) and a new password.

### Email setup (free)
1. Paste `google_mail_script.txt` into a project at script.google.com and set your own `SECRET`.
2. Run `authorize` once, then Deploy as a **Web app** (Execute as: Me, Who has access: Anyone).
3. Copy `otp_settings.example.json` to `otp_settings.json` and fill in the URL and secret.
4. Run `python test_email.py`, then `python app.py`.

Until email is set up, the OTP is printed in the terminal. On Render, add `GOOGLE_SCRIPT_URL` and `GOOGLE_SCRIPT_SECRET` under **Environment**. Never put them in GitHub.

## Roles
- **Main Admin**: manages students only. Approves student accounts (and new admin accounts).
- **Admin (subject admin)**: creates questions and exams for their own subject codes. No approval needed.
- **Student**: registers, waits for Main Admin approval, then opens an exam with the **subject code** or the **QR code**.

## Three ways to create questions (every question needs a subject code, e.g. BCS101)
1. **Generate questions (rule-based)** from notes or a PDF.
2. **Add questions manually**.
3. **Type a topic** and choose a difficulty (text from Wikipedia, internet needed).

## Exam QR code
After creating an exam, its page shows a QR code. Scanning it opens the **register** page for a new device, or the **login** page for a device that already has an account. The subject code is filled in automatically.

## Test it
```powershell
pip install reportlab
python tests/smoke_test.py
```
Runs ~75 automated checks against a temporary database (login, PDF, generation, exam flow, timer, results, CSV…).

## Project structure
```
app.py                  all routes (admin + student)
db.py                   SQLite tables and helpers
question_generator.py   rule-based MCQ generator (regex + templates)
pdf_utils.py            PDF text extraction (PyMuPDF)
templates/              HTML pages (Jinja2 + Bootstrap)
static/css, static/js   dark theme, exam page logic, Three.js background
uploads/notes/          private PDFs (served only to logged-in admins)
tests/smoke_test.py     automated checks
```

## How the question generator works (no AI)
1. Split text into sentences, keep those that contain the topic words.
2. Templates: **definition** (`X is …` → "Which of the following best describes X?"), **reverse** ("Which term is described by …?"), **fill-in-the-blank** (hide a key word).
3. Wrong options come from other sentences in the same text.
4. Not enough matching text (fewer than 3 sentences, or no clear "X is …" facts) → a **warning is shown and nothing is invented**.

Quality depends on the notes: clear textbook-style sentences ("A primary key is …") work best. Always review before approving.

## Design decisions / limitations (honest list)
- **Total marks** is calculated automatically from the selected questions (so it can never disagree with the questions) rather than typed in.
- Exam timing: students may *start* between the start time and start + duration; once started, they get the full duration. The countdown is checked on the server, so refreshing doesn't reset it, and late answers are ignored.
- Admin approval: later admin registrations need Main Admin approval (extra safety so strangers can't become admins).
- Security is "good for a college project": hashed passwords, private PDFs, server-side checks, but **no CSRF tokens, no rate limiting, no HTTPS**. Set `SECRET_KEY` as an environment variable before real use and don't run with `debug=True` in production.
- No anti-cheating (tab-switch detection, webcam) – out of scope.
- Questions used in an exam that students have attempted are locked (can't be edited/deleted) to keep results consistent.

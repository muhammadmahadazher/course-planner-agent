<div align="center">

# Course Planner AI Agent

### Autonomous Multi-Tool Google Gemini Agent for Semester Planning & Google Calendar Automation

<p>
  <a href="https://github.com/muhammadmahadazher/course-planner-agent/actions/workflows/ci.yml">
    <img src="https://github.com/muhammadmahadazher/course-planner-agent/actions/workflows/ci.yml/badge.svg" alt="Tests" />
  </a>
  <img src="https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white" alt="Python 3.10+" />
  <img src="https://img.shields.io/badge/Google_Gemini-google--genai-4285F4?logo=googlegemini&logoColor=white" alt="Google Gemini SDK" />
  <img src="https://img.shields.io/badge/Google_Calendar-API_v3-34A853?logo=googlecalendar&logoColor=white" alt="Google Calendar API v3" />
  <img src="https://img.shields.io/badge/FastAPI-Live_SSE-009688?logo=fastapi&logoColor=white" alt="FastAPI" />
  <a href="LICENSE">
    <img src="https://img.shields.io/github/license/muhammadmahadazher/course-planner-agent?color=6366f1" alt="License" />
  </a>
</p>

<p>
  Drop one or multiple course syllabi (<strong>PDF</strong> or <strong>Word</strong>) and watch an autonomous Gemini agent validate files, convert Word to PDF, inspect your live <strong>Google Calendar</strong>, self-correct cross-course conflicts, synthesize proactive <em>"what you should have studied by now"</em> exam-prep checkpoints, schedule automated <strong>Gmail reminders</strong>, and graph its own live API &amp; tool call distribution.
</p>

<p>
  <a href="#-quick-start-3-steps">Quick Start</a> &bull;
  <a href="#-architecture--react-agent-flow">Architecture</a> &bull;
  <a href="#-why-an-ai-agent--plain-function-call">Agent vs. Function</a> &bull;
  <a href="#-project-layout">Project Layout</a> &bull;
  <a href="#-built-in-demo--edge-case-suite">Live Demos</a> &bull;
  <a href="#-google-calendar-oauth-optional">Google Calendar Setup</a>
</p>

</div>

---

## ⚡ Quick Start (3 Steps)

Works on **Windows, macOS, and Linux** with zero frontend build tools and zero Microsoft Word / LibreOffice installation required.

### 1. Clone the repository
```bash
git clone https://github.com/muhammadmahadazher/course-planner-agent.git
cd course-planner-agent
```

### 2. Run the one-click launcher
| Platform | Command |
| :--- | :--- |
| **Windows** | Double-click **`run.bat`** *(or run `.\run.bat` in terminal)* |
| **macOS / Linux** | Run `chmod +x run.sh && ./run.sh` |

> The launcher automatically creates `.venv`, installs all Python dependencies on first run, waits until the server passes `/api/health`, and opens **`http://127.0.0.1:8000`** in your browser.

### 3. Add your free Google AI Studio API Key & start planning
- Grab a free key at **[aistudio.google.com/apikey](https://aistudio.google.com/apikey)**.
- Paste it directly into the top bar of the Web UI *(or place `GEMINI_API_KEY=your_key` inside `.env`)*.
- Pick any **Quick Demo Course** (or drop your own `.pdf` / `.docx` syllabi) and click **Run Course Planner Agent**!

> **Works immediately out of the box:** If you haven't connected Google Calendar yet, the app automatically runs in **Local Sandbox Mode** (complete with seeded busy slots so you can test conflict detection right away). Connect your live Google Calendar anytime in 2 minutes using [SETUP_GOOGLE_CALENDAR.md](SETUP_GOOGLE_CALENDAR.md).

---

## 🧠 Architecture & ReAct Agent Flow

The entire autonomous AI Agent brain lives in **one single readable file — [`agent_core.py`](agent_core.py)** — while supporting integrations (`services/`) and the Web UI (`gui/`) stay cleanly decoupled.

```mermaid
flowchart TD
    User["User Inputs: Course Plan File(s) (.pdf / .docx) + Google Calendar / Sandbox"]
    Agent["agent_core.py — Gemini ReAct Loop (Observe -> Reason -> Act -> Self-Correct)"]

    User --> Agent

    Agent --> Validate["inspect_uploaded_file (Magic Bytes, Size, Encryption)"]
    Validate -->|"Invalid / Spoofed / Encrypted"| Refuse["Early Safe Refusal (0 Events Created)"]
    Validate -->|"Word (.docx / .doc)"| Convert["convert_word_to_pdf (LibreOffice / Pure-Python ReportLab)"]
    Validate -->|"Valid PDF"| Extract["extract_pdf_text (Text + Syllabus Tables)"]
    Convert --> Extract
    Extract -->|"Scanned Image PDF"| OCR["extract_scanned_pdf_with_gemini (Vision OCR)"]
    OCR --> Relevance{"Academic Course Plan?"}
    Extract --> Relevance
    Relevance -->|"No (e.g. Receipt / Recipe)"| Refuse

    Relevance -->|"Yes"| Context["get_current_datetime + get_calendar_status + list_calendar_events"]
    Context --> Analyze["analyze_schedule_and_conflicts (Overlaps, Crunch Days, Missing Prep)"]
    Analyze -->|"Conflicts / Warnings Found"| Agent
    Analyze -->|"Conflict-Free (ok=True)"| Schedule["create_calendar_events_batch (Email + Popup Reminders, Deduplication)"]
    Schedule --> Export["export_schedule_ics (Downloadable .ics with VALARM)"]
    Export --> UI["Web UI: Live Tool Trace + Live Call Distribution Graph + Final Plan + Calendar"]
```

---

## 🤖 Why an AI Agent ≠ Plain Function Call

A regular function follows one hardcoded path. **Course Planner AI** dynamically inspects observations, chooses from **13 composable tools** at runtime, branches conditionally, and iterates until constraints are satisfied:

| Runtime Scenario | Autonomous Tool Sequence Selected by `agent_core.py` |
| :--- | :--- |
| **1. Standard PDF Syllabus** | `inspect_uploaded_file` → `extract_pdf_text` → `get_current_datetime` + `get_calendar_status` → `list_calendar_events` → `analyze_schedule_and_conflicts` → `create_calendar_events_batch` → `export_schedule_ics` |
| **2. Word (`.docx` / `.doc`) Syllabus** | `inspect_uploaded_file` detects Word → **`convert_word_to_pdf`** → `extract_pdf_text` on converted PDF → conflict check → schedule |
| **3. Scanned / Image-Only PDF** | `extract_pdf_text` detects `is_scanned_pdf=true` → **`extract_scanned_pdf_with_gemini`** multimodal OCR fallback → schedule |
| **4. Multi-Course Overlapping Term** | Parallel `inspect_uploaded_file` across N syllabi → converts `.docx` files → `analyze_schedule_and_conflicts` catches cross-course overlaps & same-day exam crunches → **autonomous self-correction turns** until `ok=True` → interleaved master schedule |
| **5. Invalid / Spoofed / Non-Syllabus** | Fails binary magic-byte check (`INVALID_PDF_MAGIC`, `UNSUPPORTED_FORMAT`, `ENCRYPTED_PDF`) or fails academic relevance check (cafe receipt PDF) → **stops safely with 0 calendar events created** |
| **6. Follow-Up Natural Edits** | *"Move Quiz 1 prep earlier"* or *"Clear SE-305 events"* → `list_calendar_events` → `update_calendar_event` / `delete_calendar_event` / `clear_agent_scheduled_events` |

---

## ✨ Key Capabilities

| Feature | What It Does |
| :--- | :--- |
| **Single-File Agent Core** | Entire agent prompt, scenario routing matrix, all 13 Gemini tool schemas, dispatcher, ReAct loop, `503` fallback resilience, and analytics tracker live in [`agent_core.py`](agent_core.py). |
| **Multi-Course Balancing** | Upload 1 or multiple syllabi (mixed `.pdf` + `.docx`) for the same semester or 1-minute sprint; detects cross-course overlaps & same-day exam crunches and interleaves study blocks cleanly. |
| **Proactive Study & Email Reminders** | Raw syllabi never need AI hints — the agent autonomously invents *"what you should have studied by now"* exam-prep checkpoints with chapter checklists and attaches Google Calendar **email + popup reminders** to every event. |
| **Mandatory Word → PDF Pipeline** | Enforced by policy (`extract_pdf_text` refuses unconverted Word files). Uses LibreOffice headless if installed, with a **100% pure-Python fallback** (`python-docx` + `reportlab`) so it works on any machine. |
| **Live API & Tool Distribution Graph** | Native SVG **Live Call Graph** tab streams real-time counts & percentages for Gemini LLM API calls, Calendar API calls, Document tools, Planning tools, Gemini token usage, per-tool avg latency bars, and chronological execution pills. |
| **1-Click Google Sign-In & Sign Out** | Direct browser OAuth2 sign-in plus a real **Sign Out** button that revokes the Google OAuth token (`oauth2.googleapis.com/revoke`) and deletes local `token.json`. |
| **Strict Edge-Case Hardening** | Validates `%PDF-` headers, DOCX `word/document.xml` ZIP signatures, OLE2 `.doc` headers, 0-byte/oversized (>25 MB)/encrypted PDFs, duplicate event SHA-256 fingerprints, and transient API `503`/`429` spikes. |

---

## 📁 Project Layout

```text
course-planner-agent/
├── agent_core.py                # Complete single-file AI Agent (scenarios, 13 tools, ReAct loop, analytics)
├── cli.py                       # CLI launcher (`serve`, `plan`, `generate-demos`)
├── run.bat / run.sh             # One-click portable launchers (Windows / macOS / Linux)
├── services/                    # Supporting integrations & domain logic
│   ├── config.py                # Environment, paths, timezone & OAuth auto-discovery
│   ├── models.py                # Pydantic request & file metadata schemas
│   ├── documents.py             # Magic-byte validation, Word->PDF conversion, PDF/OCR extraction
│   ├── calendar_service.py      # Google Calendar OAuth2 (Sign In + Sign Out), Sandbox, .ics export
│   ├── scheduler.py             # Conflict detection, multi-course crunch analysis, study-prep checks
│   └── demos_generator.py       # Realistic raw demo syllabi & edge-case file generator
├── gui/                         # Lightweight Web UI & FastAPI Server
│   ├── server.py                # REST API, SSE live agent stream, OAuth routes, /api/analytics
│   └── static/                  # Zero-build HTML / CSS / JS (2-input form, Sign Out, SVG Call Graphs)
├── demos/                       # Ready-to-run raw syllabi & edge-case test files
├── tests/                       # Automated pytest suite (13 tests)
├── .github/workflows/ci.yml     # GitHub Actions CI running pytest on every push & PR
└── SETUP_GOOGLE_CALENDAR.md     # 2-minute Google Cloud OAuth setup guide
```

---

## 🎯 Built-In Demo & Edge-Case Suite (`demos/`)

All valid demo syllabi are written like **authentic raw university course plans** (with zero AI or reminder coaching inside):

| File | Purpose |
| :--- | :--- |
| `demos/demo_course_plan_1min.pdf` | Raw `CS-401` Applied AI syllabus compressed into **1 minute** (`T+0:00` – `T+1:00`) for rapid live testing & email reminders |
| `demos/demo_course_plan_1min.docx` | Raw `SE-305` Software Engineering **Word** syllabus over the **same 1-minute window** (triggers Word → PDF + cross-course interleaving) |
| `demos/demo_full_semester_syllabus.pdf` | Realistic 14-week `CS-310` Machine Learning semester syllabus |
| `demos/demo_full_semester_course2.docx` | Overlapping 14-week `DS-220` Database Systems Word syllabus (with intentional same-day finals & midterm crunches) |
| `demos/invalid_not_a_course_plan.pdf` | Valid PDF containing a cafe receipt & banana bread recipe *(proves semantic refusal)* |
| `demos/fake_spoofed_extension.pdf` | Plain text renamed to `.pdf` *(proves `%PDF-` magic-byte rejection)* |
| `demos/unsupported_notes.txt` | Unsupported `.txt` file *(proves extension rejection)* |

### Recommended 2-Minute Presentation Flow
1. Click **`2-Course 1-Min (PDF+Word)`** → click **Run Course Planner Agent**.
2. Watch **Agent Tool Trace** and **Live Call Graph** update live as the agent validates both files, converts `.docx` → `.pdf`, detects cross-course overlaps, self-corrects across turns, schedules all interleaved milestones + proactive study checkpoints with email reminders, and exports `.ics`.
3. Click **`Spoofed .pdf`** or **`Non-Syllabus PDF`** → click **Run Course Planner Agent** to prove safe rejection with `0` events created.

---

## 📅 Google Calendar OAuth & Free Cloud Deploy (Render)

> **Why aren't Google OAuth credentials committed directly in this repo?**
> Google requires an app `client_secret` (`GOCSPX-...`) during OAuth sign-in, and GitHub Push Protection automatically blocks and revokes any secret pushed to a public repository.

You have **three easy ways** to use real Google Calendar with 1-click **Sign in with Google Calendar**:

1. **Instant Offline Testing (Zero Setup):** Runs out of the box in **Local Sandbox Mode** (with seeded busy slots + `.ics` download).
2. **Deploy Free on Render.com (Recommended — Live URL + Local 1-Click Relay):**
   - Includes a ready-to-use **[`render.yaml`](render.yaml)** Blueprint.
   - Connect this repo on [Render.com](https://dashboard.render.com/) (**Free Tier**), add your `GOOGLE_CLIENT_ID` & `GOOGLE_CLIENT_SECRET` safely in Render's encrypted **Environment Variables**, and add these two Redirect URIs in Google Cloud Console:
     - `https://<your-app>.onrender.com/auth/google/callback`
     - `https://<your-app>.onrender.com/oauth/relay/callback`
   - Once live, **anyone** can either:
     - Use the live hosted URL directly with isolated per-browser Google Calendar sessions, **OR**
     - Set `OAUTH_RELAY_URL=https://<your-app>.onrender.com` locally to get **1-click Google Sign-In inside `run.bat`** with zero local `client_secret` (strictly restricted to `http://127.0.0.1` / `localhost` with single-use 90s exchange codes + CSRF nonces).
3. **Self-Hosted Local OAuth:** Follow the 2-minute guide in **[SETUP_GOOGLE_CALENDAR.md](SETUP_GOOGLE_CALENDAR.md)** and drop your `client_secret_*.json` (or `GOOGLE_CLIENT_ID` & `GOOGLE_CLIENT_SECRET` in `.env`) locally.

---

## 💻 Standalone CLI & Automated Tests

```bash
# Run the single-file AI agent directly from the terminal (single or multi-course)
python agent_core.py demos/demo_course_plan_1min.pdf demos/demo_course_plan_1min.docx --one-min --mode sandbox

# Start the Web UI server
python cli.py serve

# Regenerate all demo & edge-case files
python cli.py generate-demos

# Run the full automated test suite
python -m pytest tests -v
```

---

## 🔒 Privacy & Security

- Your `.env` (Gemini API key), `token.json` (Google session token), `client_secret_*.json` / `credentials.json`, and `runtime_data/` stay **100% local on your machine** and are strictly excluded via [`.gitignore`](.gitignore).
- Never commit API keys or OAuth secrets to version control.

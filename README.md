# AI Question Paper Generator

Automated, curriculum-aligned exam paper generation with deterministic assessment rules and AI assistance.

🌐 **Live Demo**: [https://ai-question-paper-generator-71t1.onrender.com](https://ai-question-paper-generator-71t1.onrender.com)

---

## Overview

This project converts course syllabi into balanced, validated examination papers. It features deterministic blueprint validation, local retrieval from a verified question bank, dynamic section configuration, and a hybrid generation engine combining Groq LLM inference with a deterministic template fallback for graceful fallback when the LLM is unavailable.

The user interface is powered by a modern, mobile-friendly **Flask** application backed by **PostgreSQL (Neon)** for durable session and paper persistence. A legacy FastAPI layer is maintained for low-level backend integration tests.

---

## How It Works

1. **Upload Syllabus**: Upload course documents (`.txt`, `.pdf`, `.docx`). The Parser v2 extracts course hierarchy, filters non-content sections, and groups curriculum units and topics.
2. **Choose Units & Topics**: Review the extracted curriculum in an interactive preview, collapse topics, edit titles, and select target units to include.
3. **Configure Blueprint**: Set exam metadata (duration, total marks, instructions) and configure section blueprints (question types, marks, difficulty, Bloom levels, and OR-choice pairs).
4. **Generate, Review & Export**: Assemble questions in non-blocking ~40s chunks. Review generated questions, edit or swap individual items, retry backup questions, and export publication-ready papers to PDF, DOCX, or JSON.

---

## Features

### 1. Syllabus Parser v2
- **Multi-Format Extraction**: Ingests `.pdf`, `.docx`, and `.txt` files up to 10 MB (scanned image-only PDFs without text layers are rejected with a clear notice).
- **Layout & Structure Extraction**: Normalizes headers, footers, and page numbers; detects unit and module boundaries using academic regex patterns.
- **Intelligent Non-Syllabus Pruning**: Automatically filters out evaluation schemes, practical lists, distribution-of-marks tables, and textbook references.
- **Class Grouping**: Detects Class XI/XII sections in combined syllabi and labels units accordingly.
- **Actionable PDF Error Handling**: Detects and displays user-friendly errors for scanned (image-only) PDFs, corrupted documents, and password-protected files.
- **Parse Caching**: Uses SHA-256 content hashing with the `syllabus_parse_cache` database table to avoid redundant parsing of previously uploaded files.
- **Optional AI Parsing**: Opt-in LLM curriculum structuring controlled by `SYLLABUS_AI_PARSE` (default `0`, disabled).
- **Interactive Syllabus Preview**: Edit unit names and topics, toggle collapsible topic lists, and select specific units via checkboxes with "Select All" / "Clear All" helpers.

### 2. Configure & Blueprint Designer
- **Exam Metadata**: Configure institution, session, course code, duration, total marks, and general instructions.
- **Dynamic Section Builder**: Add or remove sections dynamically in the UI without page refreshes or form loss.
- **Cognitive & Quality Controls**: Configure question types (MCQ, Very Short Answer, Short Answer, Descriptive, Numerical, Problem Solving, Case Based, Mixed), marks per question, Bloom's taxonomy distributions, difficulty ratios, and internal choice / OR-pairs.
- **Instant Validation**: Inline server-side validation checks mark parity, section coverage, and unit distribution before generation proceeds.

### 3. Chunked Generation & State Control
- **Request Timeout Protection**: Generation runs in ~40-second wall-clock batches, which keeps each request well within the server timeout on cloud platforms like Render.
- **Real-Time Progress**: Live visual progress bar displaying generated question count and completion percentage.
- **Graceful Cancellation**: Non-blocking **Stop** control checks cancellation flags during waits and sleeps, halting generation within ~2 seconds while preserving questions generated so far.
- **Resume & Start Over**: **Resume** continues assembly from saved questions; **Start over** cleanly resets active generation state.
- **Double-Submit Protection**: Guards prevent duplicate simultaneous generation chunks on rapid button clicks.

### 4. Token-Aware Pacing & Rate Limit Resilience
- **Sliding Window Pacing (`TokenPacer`)**: Process-wide, thread-safe sliding 60-second window enforcing configurable `LLM_TPM_LIMIT` (default: 6,000 TPM) to stay safely under provider caps.
- **Usage Reservation**: Pre-call token reservation (prompt estimate + completion ceiling) corrected by actual API token usage after completion.
- **HTTP 429 Handling**: Parses `Retry-After` headers (capped at 20 s) and retries the call once without tripping the circuit breaker.
- **Circuit Breaker**: Protects downstream stability against repeated 5xx errors or authentication failures.
- **Deterministic Fallback Engine**: If the LLM is unavailable, rate-limited, or outputs invalid formatting, the engine seamlessly generates curriculum-aligned questions using deterministic templates.

### 5. Review Page & Backup Question Retry
- **Generation Source Tagging**: Every question records its origin (`metadata["generation_source"] = "llm" | "fallback"`).
- **Backup Question Notice**: Review banner clearly indicates when backup questions were used.
- **Retry Backup Questions**: Dedicated action regenerates **only** fallback questions, preserving slot section, marks, type, and topic while screening against existing paper duplicates.
- **Per-Question Editing & Replacement**: Edit question text inline or replace with custom questions (locked to slot attributes).
- **Paper Duplicate Screening**: TF-IDF cosine similarity checking prevents duplicate or paraphrased questions across the paper.
- **Save to Bank**: Save individual generated or edited questions to the local question bank.

### 6. Question Bank & Multi-Source Import
- **Browser-Scoped Isolation**: Custom questions and imports are scoped to browser session via persistent `owner_id`.
- **Subject Filtering**: Case-insensitive substring matching during question bank lookups and paper assembly.
- **Batch CSV Import**: Import up to 1,000 questions (max 1 MB CSV) with row-level error reporting.

### 7. Saved Papers Archive & Export
- **Archive Management (`/saved-papers`)**: Save papers to the database, view previous papers, or reload them into an active session.
- **Multi-Format Export**: Clean downloads in **PDF** (formatted via ReportLab), **DOCX** (via python-docx), and **JSON**.
- **Owner Scoping**: Saved papers are protected with strict browser owner verification; foreign IDs return 404.

### 8. Mobile Layout & Accessibility
- **Mobile Layout**: Designed for 375px screens and up, meeting mobile accessibility touch standards (44px tap targets for buttons, inputs, and links).

### 9. About Page (`/about`)
- Static overview detailing platform architecture, 4-step workflow, technology stack, teacher review advisory, and author profile links (`rel="noopener noreferrer" target="_blank"`).

---

## Architecture

```
[ User Browser (Mobile 375px / Desktop) ]
       │  (HTTP / Signed HttpOnly Cookie: Session SID + Owner ID)
       ▼
[ Flask Application (flask_app/) ]
 ├── Database Session Store (workflow_sessions table - 2h TTL, survives redeploys)
 ├── PostgreSQL / SQLite Database (workflow_sessions, syllabus_parse_cache, questions, papers)
 ├── Routes:
 │     /upload                  - Syllabus upload, Parser v2, unit selection
 │     /blueprint               - Blueprint designer & live validation
 │     /questions               - Question bank search, manual add & CSV import
 │     /generate                - Chunked assembly (~40s), progress & cancel
 │     /review                  - Review, edit/replace, retry backup questions, save
 │     /export                  - PDF, DOCX, and JSON exports
 │     /saved-papers            - Persistent paper archive, view, download, reload
 │     /about                   - About page & system architecture
 └── Context Processor & Jinja Templates (Dark theme, responsive layout, 44px targets)
       │  (Direct Python service calls - zero HTTP overhead)
       ▼
[ Core Business Logic & AI (backend/) ]
 ├── Parser v2 (Layout extraction, pruning, hash cache, scanned PDF detection)
 ├── Blueprint Service (Marks parity, Bloom checks, unit-topic round-robin slots)
 ├── Question Bank Retriever (SQLAlchemy scoped queries by owner & subject)
 ├── Hybrid Engine (Question bank lookup -> LLM generation -> deterministic fallback)
 ├── TokenPacer (Process-wide sliding 60s window, 6000 TPM limit, 429 retry-after)
 └── Exporters (ReportLab PDF, python-docx, JSON)
```

---

## Setup & Installation

### 1. Prerequisites
- Python 3.11 or 3.12 (Windows / Linux / macOS)
- Virtual environment (`.venv`)

### 2. Environment Configuration
Create a `.env` file in the project root based on `.env.example`:

```ini
# LLM Provider Configuration
LLM_PROVIDER=groq
LLM_API_KEY=your_groq_api_key_here
LLM_MODEL=openai/gpt-oss-120b
LLM_BASE_URL=https://api.groq.com/openai/v1
LLM_TPM_LIMIT=6000
LLM_MIN_INTERVAL=2.0
LLM_MAX_RETRIES=1
LLM_TIMEOUT=20.0

# Syllabus Parser Options
SYLLABUS_AI_PARSE=0

# Session Storage Configuration (db or file)
SESSION_STORE_BACKEND=db

# Database Configuration (SQLite local, PostgreSQL Neon for production)
DATABASE_URL=sqlite:///./question_paper.db

# Flask Application Secret Key (Required: 64-char hex string)
FLASK_SECRET_KEY=generate_with_python_secrets_token_hex_32

# HTTPS Cookie Security (false for local dev, true in production)
SESSION_COOKIE_SECURE=false
```

To generate a secure `FLASK_SECRET_KEY`:
```powershell
python -c "import secrets; print('FLASK_SECRET_KEY=' + secrets.token_hex(32))"
```

### 3. Install Dependencies
```powershell
pip install -r requirements.txt
```

---

## Running the Application

### Start the Flask Web Application
```powershell
# Using the entrypoint script:
python run_flask.py

# Or using the Flask CLI:
flask --app run_flask run --port 5000
```
Open your browser at `http://127.0.0.1:5000`.

---

## Testing

Make sure your virtual environment (`.venv`) is activated before running pytest from the repository root (e.g. `.\.venv\Scripts\Activate.ps1` on Windows or `source .venv/bin/activate` on Linux/macOS).

The test suite contains **191 automated tests** covering end-to-end workflows, Parser v2 extraction, blueprint validation, token-aware rate limiting, chunked generation, cancellation, backup question retries, and offline mock safety:

```powershell
# Run the complete test suite:
pytest -q

# Run Flask integration & workflow tests:
pytest tests/test_flask_flow.py -q

# Run chunking, token pacing, and rate limit tests:
pytest tests/test_generation_rate_limit_and_chunking.py -q

# Run syllabus parser tests:
pytest tests/test_syllabus_pipeline_v2.py -q
```

### Test Highlights:
- **Offline Guard**: `conftest.py` autouse fixture clears live API keys and intercepts unmocked external LLM HTTP calls with `RuntimeError`.
- **Deterministic Chunking & Pacing**: Tests clock-mocked sliding 60s token windows, pre-call reservation adjustments, and chunk timeouts.
- **Resilient Cancellation**: Verifies cancellation checks within token waits, min-interval sleeps, and retry-after sleeps halt execution within ~2s.
- **Workflow Integrity**: Full multi-unit syllabus uploads, unit filtering, blueprint validation, question bank owner scoping, and CSRF protection.

---

## Deployment (Render)

The application is deployed on [Render](https://render.com/) as a Web Service.

### Render Configuration
- **Runtime**: Python 3
- **Build Command**: `pip install -r requirements.txt`
- **Start Command**:
  ```bash
  gunicorn "run_flask:app" --workers 1 --threads 4 --timeout 90 --bind 0.0.0.0:$PORT
  ```
- **Health Check Path**: `/health`

### Environment Variables on Render
| Variable | Required | Default | Description |
| :--- | :--- | :--- | :--- |
| `FLASK_SECRET_KEY` | **Yes** | — | 64-char hex key for signed cookies |
| `DATABASE_URL` | No | `sqlite:///./question_paper.db` | PostgreSQL connection string (e.g. Neon) |
| `SESSION_STORE_BACKEND` | No | `db` | Session storage engine (`db` for PostgreSQL, `file` for rollback) |
| `SESSION_COOKIE_SECURE` | Recommended | `false` | Sets `Secure` flag on cookies over HTTPS |
| `LLM_PROVIDER` | No | `local` | LLM backend (`groq`, `gemini`, or `local`) |
| `LLM_API_KEY` | If remote | `""` | API Key for LLM service |
| `LLM_MODEL` | If remote | `local-fallback` | Model identifier (e.g. `openai/gpt-oss-120b`) |
| `LLM_BASE_URL` | If remote | `""` | Base URL for OpenAI-compatible endpoint |
| `LLM_TPM_LIMIT` | No | `6000` | Process-wide token budget per 60s sliding window |
| `LLM_MIN_INTERVAL` | No | `2.0` | Minimum delay in seconds between consecutive LLM calls |
| `LLM_MAX_RETRIES` | No | `1` | Maximum retries on HTTP 429 before using fallback |
| `LLM_TIMEOUT` | No | `20.0` | Timeout in seconds for LLM HTTP calls |
| `SYLLABUS_AI_PARSE` | No | `0` | Enable experimental LLM syllabus structuring (`1` = on, `0` = off) |

### Free-Tier Notes & Considerations
1. **Durable Database Sessions**: Sessions are stored in the database (`workflow_sessions` table in PostgreSQL) with a 2-hour TTL. In-progress workflows survive Render container restarts and redeployments (unlike ephemeral file storage).
2. **Groq Free-Tier Rate Limits (8,000 TPM)**: Groq's free tier has an 8,000 tokens-per-minute limit. The app enforces `LLM_TPM_LIMIT=6000` to stay safely below this ceiling. Generating large papers (25+ questions) will pace across several ~40s chunks and may use deterministic backup questions if rate limits are reached; these can be regenerated via "Retry backup questions".
3. **Cold Starts**: Render free-tier instances sleep after 15 minutes of inactivity. Initial requests can take 40–60 seconds while the container boots; the `--timeout 90` flag prevents Gunicorn from killing worker processes during startup.
4. **RAM Constraints (512 MB)**: Because document parsing and ML libraries load in memory, keeping Gunicorn at `--workers 1` is strongly recommended on the 512 MB free tier to prevent Out-Of-Memory (OOM) errors.

---

## Known Limitations

- **Free-Tier LLM Rate Limits**: Due to Groq's 8,000 TPM free-tier limit, large question papers pace across several ~40s chunks and may rely on deterministic backup questions if limits are encountered.
- **Teacher Review Required**: AI-generated questions should always be reviewed and verified by a qualified instructor before examination use.
- **Scanned PDFs Unsupported**: PDF parsing requires selectable text streams; scanned, image-only PDFs without OCR text layers are detected and rejected with an explanatory message.


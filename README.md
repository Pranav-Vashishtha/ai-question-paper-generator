# AI Question Paper Generator

Automated, curriculum-aligned exam paper generation with deterministic assessment rules and AI assistance.

## Overview
This project converts course syllabi into balanced, validated examination papers. It features deterministic validation, local retrieval from a question bank, dynamic blueprint design, and an AI generation engine backed by a local fallback adapter for zero-downtime reliability.

The user interface is powered by a modern, responsive **Flask** application that directly integrates with the core business logic layer. The legacy FastAPI layer is preserved to support the comprehensive backend test suite.

---

## Features
- **Secure Syllabus Upload**: Supports `.txt`, `.pdf`, and `.docx` up to 10 MB with automatic text extraction, unit/topic structuring, and learning objective detection.
- **Configure & Blueprint Designer**: Comprehensive exam metadata configuration (institution, session, exam name, date, duration, instructions, target marks) and section blueprinting (question types, marks per question, Bloom levels, difficulty distributions, and internal choice / OR-pairs).
- **JS-Driven Dynamic Section Control**: Seamless addition/removal of sections without form resets or page refreshes.
- **Server-Side Workflow Enforcement**: Guards prevent skipping ahead (e.g. accessing `/export` or `/review` without prerequisite data redirects with descriptive user alerts).
- **Hybrid Generation Engine**: Prioritizes question bank retrieval, falls back to LLM generation (Groq / Gemini / OpenAI-compatible), and seamlessly switches to local template generation on provider failure.
- **Provider Failure Transparency**: Network timeouts, 401s, or malformed responses are logged in full server-side while displaying a clean warning banner in the UI without exposing sensitive API keys or raw stack traces.
- **Question Bank & Multi-Source Import (Phase F1)**:
  - SQLite database migration adding `subject` and `owner_id` scoping to questions.
  - Case-insensitive substring matching on subject during paper generation and search.
  - Fix for empty-filter search returning all available questions.
  - Manual Question Creation and CSV Batch Import (max 1 MB, up to 1,000 rows) with row-level validation and error reporting.
  - Browser-scoped question bank isolation via long-lived random `owner_id` in signed HttpOnly cookies.
- **Unit Selection After Parsing**:
  - Interactive preview page allowing selective inclusion of syllabus units via checkboxes with "Select All" / "Clear All" helpers.
  - `POST /upload/select-units` validates indexes (deduplicating and sorting), rejecting empty or invalid indices.
  - Downstream artifacts (`blueprint`, `assembled_paper`) are cleared automatically if unit selection changes.
  - Generates a filtered syllabus view passed to blueprint design, slot generation, retrieval, and compliance coverage.
  - Advisory warning on blueprint validation when unit count is smaller than sections count without blocking.
  - Unselected units do not count as missing in compliance checks; missing selected units correctly fail coverage.
  - Saved papers and clean document exports retain and reflect only the selected units.
- **Session Reset / Start New Paper**:
  - `POST /reset` endpoint safely cleans the current session file while strictly validating that the SID is entirely hexadecimal.
  - Preserves persistent browser `owner_id` so archived papers and custom question bank entries are never lost.
  - Prompts with `"Clears current work. Saved papers are kept."` before wiping active workflow state.
- **Review Page Customization & Replacement (Phase F2)**:
  - Per-question actions: **Edit / Replace with my own** and **Save to Bank**.
  - Slot attribute locking: `marks`, `question_type`, `unit`, and `topic` are strictly locked from the stored slot, never trusted from client payloads.
  - Automatic `(marks)` suffix stripping via regex post-processing.
  - Strict duplicate screening against other questions in the paper via TF-IDF cosine similarity (`is_duplicate`).
  - Bloom distribution warning preservation: alterations warn without blocking teacher adjustments.
  - Save to bank with duplicate rejection.
  - UI-only `source: user` badge; exports remain completely clean.
- **Saved Papers Archive (Phase F3)**:
  - **Save Paper**: Direct archiving of the active `assembled_paper` (with all user replacements) to SQLite `papers` table.
  - **Saved Papers Page (`/saved-papers`)**: Browser-scoped archive listing with "Papers are tied to this browser" guidance.
  - View individual saved papers (`/saved-papers/<id>`) with full layout and questions.
  - Reusable downloads for saved papers in **PDF**, **DOCX**, and **JSON** reusing core ReportLab / python-docx exporters.
  - Delete paper (`POST /saved-papers/<id>/delete`) with CSRF protection.
  - Load saved paper back into active session (`POST /saved-papers/<id>/load`) to resume editing and exporting.
  - Strict owner scoping: foreign or invalid IDs return HTTP 404 with zero traceback exposure.
  - Universal CSRF protection enforced across all POST endpoints (`/upload`, `/blueprint/validate`, `/generate`, `/questions/*`, `/review/*`, `/saved-papers/*`).

---

## Architecture

```
[ User Browser ]
       │  (HTTP / Signed Cookie: HttpOnly, SameSite=Lax, Session SID + Owner ID)
       ▼
[ Flask Application (flask_app/) ]
 ├── File-Based Session Store (data/sessions/<sid>.json - atomic, 2h TTL)
 ├── SQLite Database (question_paper.db - Scoped Questions & Saved Papers)
 ├── Routes:
 │     /upload                  - Syllabus upload & parsing (CSRF protected)
 │     /blueprint               - Blueprint designer & validation (CSRF protected)
 │     /questions               - Question bank, search, manual add & CSV import
 │     /generate                - Full pipeline execution (CSRF protected)
 │     /review                  - Review, edit/replace, save to bank, save paper
 │     /export                  - PDF, DOCX, and JSON paper downloads
 │     /saved-papers            - Saved paper archive, view, download, delete, load
 └── Context Processor & Jinja Templates (Dark theme, responsive workflow sidebar)
       │  (Direct Python service calls - zero HTTP overhead)
       ▼
[ Core Business Logic (backend/app/ai/services/ & backend/ai/) ]
 ├── Syllabus Parser (pypdf, python-docx, non-content section ignore filtering)
 ├── Blueprint Engine (marks validation, unit/topic coverage, distribution checking)
 ├── Slot Generator & Paper Assembler (internal choice balancing, duplicate detection)
 ├── Question Bank Retriever (SQLite via SQLAlchemy, owner & subject filtering)
 └── Hybrid Engine & LLM Client (Groq/Gemini with LocalFallback & mark stripping)
```

---

## Setup & Installation

### 1. Prerequisites
- Python 3.11 or 3.12 (Windows / Linux / macOS)
- Virtual environment (`.venv`)

### 2. Environment Configuration
Create a `.env` file in the project root (see `.env.example`):

```ini
# LLM Provider Configuration (e.g. Groq)
LLM_PROVIDER=groq
LLM_API_KEY=your_groq_api_key_here
LLM_MODEL=openai/gpt-oss-120b
LLM_BASE_URL=https://api.groq.com/openai/v1

# Database Configuration
DATABASE_URL=sqlite:///./data/app.db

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
# Using the run script:
python run_flask.py

# Or using the Flask CLI:
flask --app run_flask run --port 5000
```
Open your browser at `http://127.0.0.1:5000`.

---

## Workflow Guide

1. **Syllabus Upload (`/upload`)**: Upload your syllabus (`.txt`, `.pdf`, `.docx`). The parser structures units and topics and ignores non-content sections (distribution of marks, practical lists, references).
2. **Configure & Blueprint (`/blueprint`)**:
   - Fill in exam metadata (Institution, Session, Course Code, Duration, Total Marks).
   - Adjust the Section count using the dynamic section input.
   - Configure question types, marks, Bloom taxonomy, difficulty, and optional OR-pairs.
   - Click **Validate Blueprint** for instant inline validation feedback.
3. **Generate & Review (`/review`)**:
   - Click **Generate, Validate & Assemble Paper**.
   - Questions are retrieved from the question bank or generated via the LLM.
   - Edit or replace any question using **✏ Edit / Replace** (locks marks/type to slot, validates MCQ options, checks paper duplicates, preserves Bloom warnings).
   - Save individual questions to your bank with **💾 Save to Bank**.
   - Save the finalized paper to your archive with **💾 Save Paper**.
4. **Saved Papers (`/saved-papers`)**:
   - Access your browser-archived papers.
   - View, download as PDF/DOCX/JSON, reload into active session, or delete.
5. **Export (`/export`)**:
   - Download the final paper in **PDF**, **DOCX**, or **JSON** format.

---

## Testing

The test suite includes Flask integration tests and backend regression tests:

```powershell
# Run the complete test suite (89 tests):
pytest tests/ backend/tests/ -v

# Run Flask integration & workflow tests:
pytest tests/test_flask_flow.py -v

# Run backend core tests:
pytest backend/tests/ -v
```

### Test Coverage Highlights:
- Application startup, homepage rendering, and cookie security flags (`HttpOnly`, `SameSite=Lax`).
- Server-side step enforcement and redirects.
- Upload validation (missing file, unsupported extensions, empty file, >10MB limit with 413).
- Full end-to-end workflow on sample syllabus (Operating Systems: 3 units, 9 topics).
- Full end-to-end workflow on second syllabus (Data Structures: 4 units, 12 topics).
- LLM provider failure handling under simulated timeouts, 401 Unauthorized, and malformed responses.
- Caplog assertions for server-side error logging.
- Multi-client session isolation.
- Phase F1: Question bank search, subject filtering, manual creation, CSV import, and owner isolation.
- Phase F2: Question replacement, slot attribute locking, duplicate screening, Bloom warning preservation, and review UI user badge.
- Phase F3: Saved papers archiving, owner scoping, 404 on foreign/invalid IDs, clean PDF/DOCX/JSON re-export, and CSRF enforcement across all POST routes.
- Unit Selection & Session Hardening: Unit subset selection, index deduplication/sorting, non-hex SID rejection, coverage calculations over filtered units, small selection advisory warnings, and session reset.

---

## Deployment (Render)

The application is structured for straightforward deployment as a **Web Service** on [Render](https://render.com/).

### Render Web Service Configuration
- **Runtime**: Python 3
- **Build Command**: `pip install -r requirements.txt`
- **Start Command**:
  ```bash
  gunicorn "run_flask:app" --workers 1 --timeout 120 --bind 0.0.0.0:$PORT
  ```
- **Health Check Path**: `/health`

### Environment Variables on Render
| Variable | Required | Description | Example |
| :--- | :--- | :--- | :--- |
| `FLASK_SECRET_KEY` | **Yes** | 64-char random hex key for session signing | `python -c "import secrets; print(secrets.token_hex(32))"` |
| `DATABASE_URL` | No | SQLite default, or Neon external PostgreSQL connection string | `postgresql://user:pass@ep-xyz.neon.tech/dbname` |
| `SESSION_COOKIE_SECURE` | Recommended | Flags cookies with `Secure` flag over Render's HTTPS | `true` |
| `LLM_PROVIDER` | No | Remote LLM provider (`groq`, `gemini`, or `local`) | `groq` |
| `LLM_API_KEY` | If remote | API Key for LLM service | `gsk_...` |
| `LLM_MODEL` | If remote | Model ID for question generation | `openai/gpt-oss-120b` |
| `LLM_BASE_URL` | If remote | Base URL for OpenAI-compatible endpoint | `https://api.groq.com/openai/v1` |
| `LLM_MAX_RETRIES` | No | Maximum retries on HTTP 429 rate limit (default: 1) | `1` |
| `LLM_TIMEOUT` | No | Request timeout in seconds for LLM HTTP calls (default: 20) | `20` |
| `LLM_MIN_INTERVAL` | No | Minimum pacing delay between LLM calls in seconds (recommended `2` on Render; default: 0.5) | `2` |

> **Note on Generation Duration**: Groq free tier permits ~30 requests/minute. Setting `LLM_MIN_INTERVAL=2` on Render enforces courteous request pacing to avoid rate limits, meaning full paper generation takes slightly longer because of pacing between question slots.

### Database & Migration Behavior
- **Automatic Migration & Dialect Conversion**: If using Neon (external PostgreSQL via `DATABASE_URL`), any connection string beginning with `postgres://` is automatically normalized to `postgresql://`.
- **Automatic Seeding**: On a fresh database, tables are created automatically (`init_db`) and default seed questions are populated from `data/sample/question_bank.json`.
- **Idempotent Updates**: Column additions (`subject`, `owner_id`, `fallback_used`) use dialect-agnostic SQLAlchemy inspection and execute cleanly on both SQLite and PostgreSQL.

### Free-Tier Limits & Considerations
1. **Cold Starts / Spin-Down**: Render's free tier spins down web services after 15 minutes of inactivity. Incoming requests can take 40–60 seconds to boot the container; the `--timeout 120` flag prevents Gunicorn worker boot timeouts during cold starts.
2. **Ephemeral Disk**: Local disk storage on the free tier is ephemeral and clears upon container restarts or redeploys. Active working sessions in `data/sessions/` will reset upon redeploy. For permanent persistence, papers should be saved to the database archive via the **Save Paper** button.
3. **RAM Constraints (512 MB)**: Because machine learning and document parsing libraries (`scikit-learn`, `reportlab`, `pypdf`) load in memory, keeping Gunicorn at `--workers 1` is strongly recommended on the 512 MB free tier to prevent Out-Of-Memory (OOM) errors.

---

## Known Limitations / Deferred Items
- **FastAPI Stub (`/api/syllabus/upload`)**: Unused legacy endpoint in the FastAPI router (dead code kept for existing backend tests).
- **Session Duration**: Server-side file sessions expire after 2 hours; active browser papers should be saved to the database archive via "Save Paper" for permanent access.

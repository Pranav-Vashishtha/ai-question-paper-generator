# System Architecture: AI Question Paper Generator

## Layered System Design

The system separates curriculum assessment logic from the presentation and transport layers.

```
┌────────────────────────────────────────────────────────────────────────┐
│                          Web Presentation Layer                        │
│   Flask Application (flask_app/)                                       │
│   - Jinja2 Templates (Dark Theme, Step-based Sidebar, CSRF Tokens)     │
│   - SessionStore (File-based JSON, Atomic os.replace writes, 2h TTL)   │
│   - Dynamic DOM/JS Blueprint Controls, In-place Question Replacement   │
│   - Browser Ownership Cookie (Signed, HttpOnly, SameSite=Lax)          │
│   - Comprehensive CSRF Protection on all state-changing POST routes    │
└───────────────────────────────────┬────────────────────────────────────┘
                                    │ Direct In-Process Python Calls
┌───────────────────────────────────▼────────────────────────────────────┐
│                        Core AI & Business Logic                        │
│   backend/app/ai/services/ & backend/ai/                               │
│   - Syllabus Parser (Multi-format text extraction, ignores non-content)│
│   - Blueprint Engine (Curriculum & math validation, Bloom taxonomy)    │
│   - Paper Assembler & Slot Allocator (Validates marks, types, units)   │
│   - Database Layer & Question Bank (SQLite + SQLAlchemy)               │
│     * Schema: questions (with subject, owner_id) & papers (archive)    │
│     * Subject-aware, owner-scoped keyword/token retrieval              │
│   - Hybrid Engine & Multi-Tier Question Generation                     │
│     * Tier 1: Question Bank Semantic Retrieval (Subject + Topic overlap)│
│     * Tier 2: Remote LLM Generation (Groq / Gemini)                    │
│     * Tier 3: Local Fallback Template Generation (Graceful fallback)   │
└───────────────────────────────────┬────────────────────────────────────┘
                                    │
┌───────────────────────────────────▼────────────────────────────────────┐
│                      Document Generation & Export                      │
│   - ReportLab (Print-formatted academic PDF Engine)                    │
│   - python-docx (Structured DOCX Generator)                            │
│   - JSON Serializer (Schema-validated Output)                          │
│   * Exports remain strictly clean of UI badges/metadata tags           │
└────────────────────────────────────────────────────────────────────────┘
```

## Presentation Layer (Flask)
- Replaced Streamlit UI with a lightweight, secure Flask application (`flask_app/`).
- Routes invoke core service functions directly in-process without HTTP network overhead.
- **Workflow Enforcement**: Direct access to downstream pages without prerequisite state returns a 302 redirect with user-friendly flash notifications.
- **Security & Upload Hardening**:
  - `MAX_CONTENT_LENGTH` strictly limits file uploads to 10 MB (returns clean 413).
  - Uploaded files are handled with `werkzeug.utils.secure_filename` into temporary directories and guaranteed deleted in `finally` blocks.
  - Session IDs are validated as hexadecimal strings (`uuid.uuid4().hex`) to eliminate directory traversal risks.
  - **CSRF Defense**: All POST routes (`/upload`, `/blueprint/validate`, `/generate`, `/questions/add`, `/questions/import`, `/review/replace`, `/review/save-to-bank`, `/review/save-paper`, `/saved-papers/<id>/delete`, `/saved-papers/<id>/load`) require and validate a session-bound CSRF token via form data or `X-CSRF-Token` headers.

## State & Ownership Management
- **Session State**: Session IDs are stored in signed cookies with `HttpOnly` and `SameSite=Lax`. Session payloads are written to `data/sessions/<session_id>.json` using atomic `os.replace` writes for concurrency safety. Stale sessions older than 2 hours are purged automatically.
- **Browser Ownership (`owner_id`)**: A persistent, signed `owner_id` cookie isolates user data across browser sessions.
  - Custom questions created via CSV import, manual entry, or "Save to bank" are tagged with `owner_id`.
  - Saved papers in the SQLite archive are strictly scoped to `owner_id`. Any foreign or invalid ID request returns a clean 404 without tracebacks.

## Question Bank & Retrieval (F1)
- **SQLite Storage**: Backed by `question_paper.db` via SQLAlchemy.
- **Schema Migration**: Added `subject` and `owner_id` columns to `questions` table with idempotent SQLite PRAGMA checks and automatic database backup. Seed questions are tagged with their subjects (`Operating Systems`, `Database Management Systems`).
- **Owner-Scoped Retrieval**: Tier 1 retrieval queries global seeds (`owner_id IS NULL`) plus questions owned by the current browser (`owner_id = :owner_id`), strictly excluding other users' questions.
- **Subject & Topic Matching**: Case-insensitive subject filtering. Topic matching requires substantial keyword/token overlap, ignoring generic terms (`management`, `introduction`, `basics`) to prevent cross-domain pollution.
- **CSV & Manual Import**: Supports batch CSV ingestion (max 1 MB / 1,000 rows) with row-by-row validation (non-empty subject, valid marks, standard Bloom levels, 4 MCQ options with matching answer). Rejections provide line numbers and actionable error reasons.

## Interactive Paper Review & Replacement (F2)
- **Tamper-Proof Slot Replacement**: Questions in generated papers can be replaced in-place. The slot is identified strictly by its integer index in the server-side session paper; marks, type, unit, and topic are locked from the original blueprint slot and cannot be overridden by client input.
- **Paper Validation & Duplication Check**: New questions are screened against duplicate text across the entire paper. After replacement, the paper is re-evaluated by the blueprint validator (`validate_paper_against_blueprint`). Non-fatal distribution warnings (e.g. slight Bloom balance shifts) are preserved as actionable flash banners while keeping the paper valid.
- **UI Tagging vs. Clean Exports**: User-replaced questions display an amber `source: user` badge on the interactive Review page. Document exporters (PDF, DOCX, JSON) omit this metadata, producing clean academic examination papers.

## Saved Papers Archive (F3)
- **Persistent Storage**: Saved papers are committed to the `papers` SQLite table with title, subject, total marks, question count, fallback status, creation timestamp, and complete serialized JSON payload.
- **Authoritative Data Source**: Saves read directly from `session["assembled_paper"]` on the server, guaranteeing that user replacements and edits are accurately captured.
- **Owner Isolation & Clean Downloads**: Access is enforced by `owner_id`. Users can list, view, delete (via CSRF-protected POST), re-export (PDF, DOCX, JSON), or re-load archived papers back into an active session.

## Multi-Tier Generation & Resilience
1. **Tier 1 (Question Bank)**: Pre-screened questions matching subject, topic, marks, question type, and Bloom level.
2. **Tier 2 (Configured LLM)**: Groq (`llama-3.3-70b-versatile`) or Gemini API endpoints generate curriculum-aligned questions with boundary instructions preventing marks text leaks and out-of-syllabus drift.
3. **Tier 3 (Local Fallback Engine)**: On remote API timeout, 4xx/5xx HTTP error, or malformed JSON, full stack diagnostics are logged server-side (`logger.error`), and deterministic local templates fulfill the slot. The user interface displays an informational banner alerting the instructor that fallback generation was utilized.

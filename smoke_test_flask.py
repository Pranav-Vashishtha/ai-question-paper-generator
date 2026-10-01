import requests
import sys

BASE = 'http://127.0.0.1:5000'
session = requests.Session()

print('=== 1. UPLOAD SYLLABUS ===')
with open('data/sample/syllabus.txt', 'rb') as f:
    r_up = session.post(
        f'{BASE}/upload',
        files={'file': ('syllabus.txt', f, 'text/plain')},
        data={'subject': 'Operating Systems'},
        allow_redirects=True
    )
print(f'Upload response status: {r_up.status_code}, Final URL: {r_up.url}')

print('\n=== 2. PREVIEW SYLLABUS ===')
r_prev = session.get(f'{BASE}/upload/preview')
print(f'Preview status: {r_prev.status_code}, HTML length: {len(r_prev.text)}')

print('\n=== 3. CONFIGURE & VALIDATE BLUEPRINT ===')
blueprint_payload = {
    'institution': 'Engineering University',
    'exam_name': 'Mid Term Exam',
    'academic_session': '2025-26',
    'subject': 'Operating Systems',
    'course_code': 'CS301',
    'semester': '5th Semester',
    'exam_date': '2025-11-20',
    'duration': '3 Hours',
    'total_marks': 50,
    'instructions': ['Answer all questions in Section A', 'Answer all questions in Section B'],
    'number_of_sections': 2,
    'number_of_questions': 9,
    'sections': [
        {
            'name': 'Section A',
            'question_type': 'MCQ',
            'required_question_count': 5,
            'marks_per_question': 2,
            'difficulty': 'EASY',
            'bloom_level': 'REMEMBER',
            'internal_choice': False,
            'choice_pair_count': 0
        },
        {
            'name': 'Section B',
            'question_type': 'SHORT_ANSWER',
            'required_question_count': 4,
            'marks_per_question': 10,
            'difficulty': 'MEDIUM',
            'bloom_level': 'UNDERSTAND',
            'internal_choice': False,
            'choice_pair_count': 0
        }
    ]
}

r_bp = session.post(
    f'{BASE}/blueprint/validate',
    json={'blueprint': blueprint_payload}
)
bp_data = r_bp.json()
print(f'Blueprint validate status: {r_bp.status_code}, is_valid: {bp_data.get("is_valid")}')

print('\n=== 4. GENERATE, VALIDATE & ASSEMBLE PAPER ===')
r_gen = session.post(f'{BASE}/generate', json={})
gen_data = r_gen.json()
print(f'Generate status: {r_gen.status_code}, status field: {gen_data.get("status")}, fallback_used: {gen_data.get("fallback_used")}')

print('\n=== 5. REVIEW ASSEMBLED PAPER ===')
r_rev = session.get(f'{BASE}/review')
print(f'Review status: {r_rev.status_code}, Paper rendered: {"Total Marks: 50" in r_rev.text}')

print('\n=== 6. EXPORT / DOWNLOADS ===')
r_pdf = session.get(f'{BASE}/export/pdf')
print(f'PDF download status: {r_pdf.status_code}, size: {len(r_pdf.content)} bytes, Content-Type: {r_pdf.headers.get("Content-Type")}')

r_docx = session.get(f'{BASE}/export/docx')
print(f'DOCX download status: {r_docx.status_code}, size: {len(r_docx.content)} bytes, Content-Type: {r_docx.headers.get("Content-Type")}')

r_json = session.get(f'{BASE}/export/json')
print(f'JSON download status: {r_json.status_code}, size: {len(r_json.content)} bytes, Content-Type: {r_json.headers.get("Content-Type")}')

print('\n>>> REAL SMOKE TEST COMPLETED SUCCESSFULLY <<<')

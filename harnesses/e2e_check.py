"""End-to-end check of Darnahi with synthetic records, on an isolated throwaway instance.

Starts the app with gunicorn (as the launcher does, so the analysis worker runs) on a private port with
its own temporary instance and record folders, never the real data/. It signs in, uploads the samples in
harnesses/samples (PDF, scanned PDF, C-CDA XML, FHIR JSON, handwritten photos, CSV, text, DICOM), waits
for local analysis, checks extraction, search, Ask answers and citations, notes, Chartit, encrypted
sharing, account isolation, path safety and the phone layout. Everything it created is deleted at the end.

    .venv/bin/python harnesses/e2e_check.py [--part records|modules] [--live-share] [--report-dir DIR] [--keep]

Exit status: 0 when every required check passes, 1 when any fails. Warnings (answer quality, optional
tools) do not fail the run. Writes report.json and report.md to the report directory.
"""
import argparse
import html
import io
import json
import os
import re
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path

import httpx
import pyzipper

ROOT = Path(__file__).resolve().parents[1]
SAMPLES = Path(__file__).resolve().parent / 'samples'
PASSWORD = 'synthetic-check-password-1'
ARCHIVE_PASSWORD = 'synthetic-zip-password-9'
EICAR = rb'X5O!P%@AP[4\PZX54(P^)7CC)7}$EICAR-STANDARD-ANTIVIRUS-TEST-FILE!$H+H*'

# What local extraction must find in each sample. Each entry is (required, soft) term lists.
EXPECTED = {
    'lab_results_2026-11-03.pdf': (['Hemoglobin A1c', '7.8', 'LDL cholesterol'], [r'Hemoglobin A1c\s+7\.8']),
    'discharge_summary_scanned.pdf': (['pneumonia', 'Metformin'], ['Penicillin']),
    'continuity_of_care_document.xml': (['Metformin', 'Penicillin', 'Type 2 diabetes'],
                                        [r'Hemoglobin A1c\W+7\.1 %\W+2026-05-20']),
    'blood_pressure_fhir.json': (['Systolic blood pressure', '148'], [r'Systolic blood pressure 148 mmHg']),
    'handwritten_prescription.jpg': (['Amoxicillin'], ['500 mg', 'sinusitis']),
    'handwritten_symptom_log.jpg': (['138/88'], ['rash', 'headache']),
    'glucose_log_2026-11.csv': (['glucose', '162'], []),
    'chest_xray_report_2026-10-28.txt': (['granuloma', 'pneumonia'], []),
    'ct_chest_small.dcm': (['CT'], []),
}
NOISE_KEYWORDS = {'code', 'item', 'entry', 'component', 'codesystem', 'display', 'valuequantity', 'test', 'result'}
EXPECTED_TYPE = {
    'lab_results_2026-11-03.pdf': 'Labs',
    'chest_xray_report_2026-10-28.txt': 'Radiology reports',
    'ct_chest_small.dcm': 'Radiology reports',
}
MAX_PROMPT_WORDS = 200  # about half a page
PHONE_PAGES = ['/', '/summary/', '/ask', '/upload', '/share', '/chart', '/notes/new', '/settings', '/specialties', '/pi',
               '/modules/measurements?kind=bp', '/modules/measurements?kind=glucose', '/modules/ibs?tab=food',
               '/modules/ibs?tab=symptoms', '/modules/ibs?tab=checker', '/modules/anxiety?tab=track',
               '/modules/anxiety?tab=gad7', '/modules/anxiety?tab=tools', '/modules/anxiety?tab=learn',
               '/modules/strep?tab=check', '/modules/strep?tab=track', '/modules/strep?tab=learn',
               '/modules/applehealth?tab=overview', '/modules/applehealth?tab=metrics', '/modules/applehealth?tab=sleep',
               '/modules/applehealth?tab=workouts', '/modules/applehealth?tab=import', '/modules/fitbit?tab=overview',
               '/modules/fitbit?tab=activity', '/modules/fitbit?tab=heart', '/modules/fitbit?tab=sleep',
               '/modules/fitbit?tab=trends', '/modules/fitbit?tab=import', '/modules/immunization', '/specialties/ibs',
               '/chart?edit=1', '/register', '/settings/accounts/new', '/pabv', '/folder', '/page-that-does-not-exist']
# Text below the WCAG AA contrast of 4.5:1 (3:1 for large text), measured on solid backgrounds.
CONTRAST = '''() => {
    const canvas = document.createElement('canvas').getContext('2d', {willReadFrequently: true});
    const rgba = value => { canvas.clearRect(0, 0, 1, 1); canvas.fillStyle = value; canvas.fillRect(0, 0, 1, 1);
                            return [...canvas.getImageData(0, 0, 1, 1).data]; };
    const light = c => { const [r, g, b] = c.map(v => { v /= 255; return v <= .04045 ? v / 12.92 : ((v + .055) / 1.055) ** 2.4; });
                         return .2126 * r + .7152 * g + .0722 * b; };
    const found = [];
    for (const e of document.querySelectorAll('main *, header *, nav *')) {
        if (![...e.childNodes].some(n => n.nodeType === 3 && n.textContent.trim()) || e.closest('svg, [aria-hidden=true], [hidden]')) continue;
        const s = getComputedStyle(e), box = e.getBoundingClientRect();
        if (!box.width || !box.height || s.visibility === 'hidden') continue;
        let back = null;
        for (let p = e; p; p = p.parentElement) {
            const ps = getComputedStyle(p);
            if (ps.backgroundImage !== 'none') { back = null; break; }
            const c = rgba(ps.backgroundColor);
            if (c[3] === 255) { back = c; break; }
            if (c[3]) { back = null; break; }
        }
        if (!back) continue;
        const a = light(rgba(s.color).slice(0, 3)), b = light(back.slice(0, 3));
        const ratio = (Math.max(a, b) + .05) / (Math.min(a, b) + .05), size = parseFloat(s.fontSize);
        if (ratio < (size >= 24 || (size >= 18.66 && s.fontWeight >= 700) ? 3 : 4.5))
            found.push(`${e.textContent.trim().slice(0, 30)} ${ratio.toFixed(1)}:1`);
    }
    return found.slice(0, 5);
}'''


class Report:
    def __init__(self, part='all'):
        self.checks = []
        self.part = part

    def wanted(self, name):
        """Each part runs its own checks plus the sign-in and account setup both need."""
        if self.part == 'records':
            return not name.startswith('modules:')
        if self.part == 'modules':
            return name.startswith(('modules:', 'server:', 'phone:', 'auth: sign in', 'accounts: a second account'))
        return True

    def add(self, name, status, detail='', seconds=0.0):
        self.checks.append({'name': name, 'status': status, 'detail': str(detail)[:2000], 'seconds': round(seconds, 1)})
        print(f'[{status.upper():4}] {name}{" - " + str(detail)[:300] if detail else ""}', flush=True)

    def run(self, name, function, *, soft=False):
        if not self.wanted(name):
            return
        started = time.monotonic()
        try:
            detail = function()
        except Warning as warning:
            self.add(name, 'warn', warning, time.monotonic() - started)
        except AssertionError as error:
            self.add(name, 'warn' if soft else 'fail', error or 'assertion failed', time.monotonic() - started)
        except Exception as error:  # A crash in one check must not hide the others.
            self.add(name, 'warn' if soft else 'fail', f'{type(error).__name__}: {error}\n{traceback.format_exc(limit=3)}',
                     time.monotonic() - started)
        else:
            self.add(name, 'pass', detail or '', time.monotonic() - started)

    def failed(self):
        return [check for check in self.checks if check['status'] == 'fail']


def free_port(preferred):
    with socket.socket() as probe:
        if probe.connect_ex(('127.0.0.1', preferred)):
            return preferred
    with socket.socket() as probe:
        probe.bind(('127.0.0.1', 0))
        return probe.getsockname()[1]


def csrf(html):
    match = re.search(r'name="csrf_token" value="([^"]+)"', html)
    assert match, 'No CSRF token in the page.'
    return match.group(1)


class Instance:
    """An isolated Darnahi server with temporary data, removed on stop()."""

    def __init__(self, port, keep=False):
        self.root = Path(tempfile.mkdtemp(prefix='darnahi-e2e-'))
        self.keep = keep
        self.port = port
        self.base = f'http://127.0.0.1:{port}'
        self.env = {**os.environ, 'DARNAHI_INSTANCE_PATH': str(self.root / 'instance'),
                    'DARNAHI_RECORD_ROOT': str(self.root / 'records'), 'DARNAHI_HTTPS': '0',
                    'TMPDIR': str(self.root / 'tmp'), 'PYTHONDONTWRITEBYTECODE': '1'}
        self.env.pop('DARNAHI_SECRET_KEY', None)
        (self.root / 'tmp').mkdir()
        self.process = None
        self.log = self.root / 'server.log'

    @property
    def database(self):
        return self.root / 'instance' / 'users.db'

    def start(self):
        subprocess.run([sys.executable, '-c', (
            'from darna import app, db, bcrypt, User\n'
            'with app.app_context():\n'
            '    db.create_all()\n'
            f'    db.session.add(User(username="ADMIN", password=bcrypt.generate_password_hash({PASSWORD!r}).decode()))\n'
            '    db.session.commit()\n')], cwd=ROOT, env=self.env, check=True, timeout=120)
        with self.log.open('wb') as log:
            self.process = subprocess.Popen(
                [sys.executable, '-m', 'gunicorn', '--config', str(ROOT / 'darna_gunicorn.py'), '--workers', '1',
                 '--threads', '4', '--timeout', '150', '--bind', f'127.0.0.1:{self.port}', 'darna:app'],
                cwd=ROOT, env=self.env, stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
        deadline = time.monotonic() + 90
        while time.monotonic() < deadline:
            if self.process.poll() is not None:
                raise RuntimeError('The server exited during startup:\n' + self.log.read_text()[-2000:])
            try:
                if httpx.get(self.base + '/login', timeout=2).status_code == 200:
                    return
            except httpx.HTTPError:
                pass
            time.sleep(.5)
        raise RuntimeError('The server did not answer within 90 seconds.')

    def query(self, sql, *args):
        with sqlite3.connect(self.database, timeout=10) as connection:
            return connection.execute(sql, args).fetchall()

    def server_log(self):
        return self.log.read_text(errors='replace') if self.log.exists() else ''

    def stop(self):
        if self.process and self.process.poll() is None:
            os.killpg(self.process.pid, signal.SIGTERM)
            try:
                self.process.wait(timeout=20)
            except subprocess.TimeoutExpired:
                os.killpg(self.process.pid, signal.SIGKILL)
        # Share servers run in their own sessions with archives under our TMPDIR.
        subprocess.run(['pkill', '-f', f'record_sharing {self.root}'], check=False)
        if not self.keep:
            shutil.rmtree(self.root, ignore_errors=True)


class Session:
    def __init__(self, instance, username='ADMIN', password=PASSWORD):
        self.instance = instance
        self.client = httpx.Client(base_url=instance.base, timeout=240, follow_redirects=False)
        self.username, self.password = username, password

    def token(self, path='/'):
        return csrf(self.client.get(path).text)

    def login(self):
        token = csrf(self.client.get('/login').text)
        response = self.client.post('/login', data={'username': self.username, 'password': self.password,
                                                    'csrf_token': token})
        assert response.status_code == 303, f'Sign-in returned {response.status_code}.'

    def post(self, path, data=None, files=None, page=None):
        payload = {'csrf_token': self.token(page or path), **(data or {})}
        return self.client.post(path, data=payload, files=files)


def wait_for_analysis(instance, names, timeout):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        rows = dict(instance.query('SELECT filename, state FROM analysis_job'))
        pending = [name for name in names if rows.get(name) in (None, 'queued', 'running')]
        if not pending:
            return rows
        time.sleep(3)
    raise AssertionError(f'Analysis did not finish within {timeout}s: {pending}')


def prompt_sizes():
    """Local models stay fast with short prompts: identity plus instructions under half a page."""
    import ast
    sys.path.insert(0, str(ROOT))
    import local_assistant

    identity = len(local_assistant.DARNABOT_IDENTITY.split())
    sizes = {'answer_question': identity + len(local_assistant.GENERAL_QUESTION_INSTRUCTIONS.split()) + 60}
    for function in ast.parse((ROOT / 'local_assistant.py').read_text()).body:
        for call in ast.walk(function):
            if isinstance(call, ast.Call) and getattr(call.func, 'id', '') == '_chat' and call.args:
                try:
                    sizes[function.name] = identity + len(ast.literal_eval(call.args[0]).split())
                except ValueError:
                    pass
    large = {name: words for name, words in sizes.items() if words > MAX_PROMPT_WORDS}
    assert not large, f'Prompts over {MAX_PROMPT_WORDS} words: {large}'
    return ', '.join(f'{name} {words}' for name, words in sorted(sizes.items()))


def check_all(instance, report, args):
    admin = Session(instance)
    names = sorted(EXPECTED)

    def bad_login():
        token = csrf(admin.client.get('/login').text)
        response = admin.client.post('/login', data={'username': 'ADMIN', 'password': 'wrong', 'csrf_token': token})
        assert response.status_code == 401, f'Wrong password returned {response.status_code}, expected 401.'
    report.run('auth: wrong password is rejected', bad_login)
    report.run('auth: sign in as ADMIN', admin.login)

    def guarded():
        anonymous = httpx.Client(base_url=instance.base, follow_redirects=False)
        for path in ('/', '/summary/', '/ask', '/share', '/chart', '/folder'):
            response = anonymous.get(path)
            assert response.status_code in (302, 303) and '/login' in response.headers.get('location', ''), \
                f'{path} is reachable without signing in ({response.status_code}).'
    report.run('auth: pages require sign-in', guarded)

    def csrf_required():
        response = admin.client.post('/upload', data={'Type': 'HL_File'},
                                     files={'File': ('x.txt', b'synthetic', 'text/plain')})
        assert response.status_code == 400, f'Upload without a CSRF token returned {response.status_code}.'
    report.run('security: POST without CSRF token is refused', csrf_required)

    def upload_all():
        files = [('File', (name, (SAMPLES / name).read_bytes())) for name in names]
        response = admin.post('/upload', data={'Type': 'HL_File'}, files=files)
        assert response.status_code == 303, f'Upload returned {response.status_code}: {response.text[-600:]}'
        stored = sorted(p.name for p in (instance.root / 'records' / 'Health_files' / 'summary').iterdir()
                        if not p.name.startswith('.'))
        assert stored == names, f'Stored files differ: {stored}'
        return f'{len(names)} files in one request'
    report.run('upload: all sample formats in one request', upload_all)

    def duplicate():
        name = 'chest_xray_report_2026-10-28.txt'
        response = admin.post('/upload', data={'Type': 'HL_File'},
                              files=[('File', (name, (SAMPLES / name).read_bytes()))])
        assert response.status_code == 400 and 'already saved' in response.text, \
            f'Duplicate upload returned {response.status_code}.'
    report.run('upload: duplicate name is refused, original kept', duplicate)

    def malware():
        response = admin.post('/upload', data={'Type': 'HL_File'}, files=[('File', ('eicar_test.txt', EICAR))])
        if response.status_code == 503:
            raise Warning('ClamAV is unavailable, so the malware check could not be tested.')
        assert response.status_code == 400 and 'malware' in response.text, \
            f'EICAR test file returned {response.status_code}.'
        assert not (instance.root / 'records' / 'Health_files' / 'summary' / 'eicar_test.txt').exists()
    report.run('upload: EICAR malware test file is blocked', malware)

    states = {}

    def analysis():
        states.update(wait_for_analysis(instance, names, args.analysis_timeout))
        failed = {name: state for name, state in states.items() if state != 'ready'}
        messages = dict(instance.query("SELECT filename, message FROM analysis_job WHERE state != 'ready'"))
        assert not failed, f'Not ready: {failed} {messages}'
        return f'{len(states)} files ready'
    report.run('analysis: every sample is analyzed by the background worker', analysis)

    rows = {}

    def load_rows():
        for name, chunks, tags in instance.query('SELECT filename, chunks, tags FROM record_analysis'):
            rows[name] = (' '.join(chunk['text'] for chunk in json.loads(chunks)), json.loads(tags))
    report.run('analysis: results are stored', load_rows)

    for name, (required, soft) in EXPECTED.items():
        def extraction(name=name, required=required, soft=soft):
            assert name in rows, 'No analysis row.'
            text = rows[name][0]
            missing = [term for term in required if term.casefold() not in text.casefold()]
            assert not missing, f'Missing {missing} in: {text[:300]!r}'
            weak = [term for term in soft if not re.search(term, text, re.IGNORECASE)]
            if weak:
                raise Warning(f'Soft terms missing {weak} in: {text[:300]!r}')
        report.run(f'extraction: {name}', extraction)

    def tags():
        problems = []
        for name, (_, values) in rows.items():
            fields = {tag.split(': ', 1)[0] for tag in values if ': ' in tag}
            if not {'Summary', 'Date', 'Type'} <= fields:
                problems.append(f'{name} has no model summary/date/type')
            summary = next((tag for tag in values if tag.startswith('Summary: ')), '')
            if len(summary) > 215 and summary[-1] not in '.!?…':
                problems.append(f'{name} summary is cut off: {summary[-40:]!r}')
            noise = NOISE_KEYWORDS.intersection(tag.casefold() for tag in values)
            if noise:
                problems.append(f'{name} has markup keywords {sorted(noise)}')
        assert not problems, '; '.join(problems)
        lab_date = next((tag for tag in rows['lab_results_2026-11-03.pdf'][1] if tag.startswith('Date: ')), '')
        if lab_date != 'Date: 2026-11-03':
            raise Warning(f'Lab report date tag is {lab_date!r}, expected 2026-11-03.')
    report.run('analysis: model tags (summary, date, type) without markup noise', tags)

    def vectors():
        count = instance.query('SELECT COUNT(*) FROM record_vectors')[0][0]
        assert count == len(names), f'{count} of {len(names)} files have embeddings.'
    report.run('analysis: embeddings stored for semantic search', vectors)

    def records_page():
        page = admin.client.get('/summary/').text
        missing = [name for name in names if name not in page]
        assert not missing, f'Records page is missing {missing}'
        section = {}
        for heading in ('Labs', 'Radiology reports', 'Notes', 'Other'):
            section[heading] = page.find(f'>{heading}<')
        wrong = []
        for name, kind in EXPECTED_TYPE.items():
            position = page.find(name)
            heading = max((value, key) for key, value in section.items() if 0 <= value < position)[1] \
                if any(0 <= value < position for value in section.values()) else None
            if heading != kind:
                wrong.append(f'{name} under {heading}, expected {kind}')
        if wrong:
            raise Warning('; '.join(wrong))
    report.run('records: list shows every file grouped by type', records_page)

    def search():
        page = admin.client.get('/summary/', params={'search': 'A1c'}).text
        assert 'lab_results_2026-11-03.pdf' in page, 'Searching A1c does not find the lab report.'
        page = admin.client.get('/summary/', params={'search': 'amoxicillin'}).text
        assert 'handwritten_prescription.jpg' in page, 'Searching amoxicillin does not find the handwritten note.'
    report.run('records: search finds text inside PDFs and handwriting', search)

    def views():
        problems = []
        for name in names:
            response = admin.client.get(f'/summary/{name}')
            if response.status_code != 200:
                problems.append(f'{name} view {response.status_code}')
        for name in ('lab_results_2026-11-03.pdf', 'handwritten_prescription.jpg'):
            response = admin.client.get(f'/summary/{name}', params={'preview': 1})
            if response.status_code != 200 or 'sandbox' not in response.headers.get('content-security-policy', ''):
                problems.append(f'{name} preview {response.status_code}')
        response = admin.client.get('/dicom/slice/ct_chest_small.dcm/0')
        if response.status_code != 200 or not response.content.startswith(b'\x89PNG'):
            problems.append(f'DICOM slice {response.status_code}')
        assert not problems, '; '.join(problems)
    report.run('records: view, preview and DICOM slice render', views)

    def ask(question, attachment=None):
        files = {'attachment': attachment} if attachment else None
        before = instance.query('SELECT COALESCE(MAX(id), 0) FROM assistant_turn')[0][0]
        response = admin.post('/ask', data={'message': question}, files=files)
        assert response.status_code == 303, f'Ask returned {response.status_code}: {response.text[-500:]}'
        turn = instance.query('SELECT id FROM assistant_turn WHERE id > ? ORDER BY id DESC', before)
        assert turn, 'The question was not saved.'
        reply = instance.query('SELECT response FROM assistant_reply WHERE turn_id = ?', turn[0][0])
        sources = [row[0] for row in instance.query(
            'SELECT filename FROM assistant_source WHERE turn_id = ?', turn[0][0])]
        return (reply[0][0] if reply else ''), sources

    def ask_a1c():
        answer, sources = ask('What was my hemoglobin A1c in my lab results?')
        assert '7.8' in answer, f'Answer lacks 7.8: {answer[:400]!r}'
        assert 'lab_results_2026-11-03.pdf' in sources, f'Answer does not cite the lab report: {sources}'
        if '7.1' in answer and '2026-05-20' not in answer and not re.search(r'May\W+(20\W+)?2026', answer):
            raise Warning(f'The older A1c 7.1 % (2026-05-20) is not given its own date: {answer[:400]!r}')
        page = admin.client.get('/ask').text
        assert '**' not in answer and 'aria-label="Sources"' in page, 'The answer shows Markdown or has no sources.'
        return answer[:200]
    report.run('ask: lab value answered from records with citation', ask_a1c)

    def ask_handwriting():
        answer, sources = ask('Search my records for amoxicillin')
        assert 'amoxicillin' in answer.casefold(), f'No amoxicillin in: {answer[:400]!r}'
        assert 'handwritten_prescription.jpg' in sources, f'Handwritten prescription not cited: {sources}'
    report.run('ask: handwritten prescription is searchable', ask_handwriting)

    def ask_allergy():
        answer, sources = ask('What allergies are documented in my records?')
        if 'penicillin' not in answer.casefold():
            raise Warning(f'Allergy answer does not mention penicillin: {answer[:400]!r} sources={sources}')
    report.run('ask: documented allergy is found', ask_allergy, soft=True)

    def ask_insight():
        answer, sources = ask('Do my records show a conflict between my allergies and any prescribed medication?')
        folded = answer.casefold()
        assert 'possible conflict' in folded and 'penicillin' in folded and 'amoxicillin' in folded, \
            f'Penicillin allergy vs amoxicillin prescription not flagged: {answer[:500]!r}'
        assert 'handwritten_prescription.jpg' in sources and 'continuity_of_care_document.xml' in sources, sources
        assert 'lisinopril' not in folded and 'cefpodoxime' not in folded, f'An unrelated medicine was flagged: {answer!r}'
    report.run('insight: penicillin allergy vs amoxicillin prescription', ask_insight)

    def conflict_rules():
        sys.path.insert(0, str(ROOT))
        from darna import cited_numbers
        from local_assistant import end_cleanly, plain_text
        from record_intelligence import readable_dates, share_space
        from medication_safety import find_conflicts
        clear = ('No known drug allergies. Medications: amoxicillin 500 mg', 'NKDA. Rx amoxicillin',
                 'Allergies: penicillin. Avoid amoxicillin.', 'Allergies: penicillin Medications: metformin 500 mg',
                 'Allergies: none. Aspirin 81 mg daily', 'Seasonal allergies. Takes ibuprofen')
        for text in clear:
            assert not find_conflicts([('a', text)]), f'False alarm for {text!r}'
        for text in ('Allergies: penicillin (hives) Medications: amoxicillin 500 mg', 'Sulfa allergy. Discharge: Bactrim DS twice daily',
                     'Allergic to aspirin. Prescribed naproxen 250 mg', 'Allergy: codeine Rx oxycodone 5 mg'):
            assert find_conflicts([('a', text)]), f'Missed a conflict in {text!r}'
        assert cited_numbers('A [1, 2] and B [4]') == {1, 2, 4}, 'Grouped citations are not recognised.'
        assert plain_text('* **7.8 %** on 2026-11-03') == '• 7.8 % on 2026-11-03', 'Markdown is not cleaned.'
        assert end_cleanly('It was 148 in October [1]. It fell to 136 (2026-1') == 'It was 148 in October [1]. …', \
            'A cut-off reply does not end on a whole sentence.'
        assert end_cleanly('Readings fell steadily from 148 to 13') == 'Readings fell steadily from 148 to …', \
            'A cut-off sentence ends in the middle of a value.'
        assert readable_dates('effectiveDateTime: 2026-10-01T08:00:00-05:00 BP') == 'date: 2026-10-01 08:00 BP', \
            'Exported timestamps are not shortened.'
        assert share_space([100, 900, 900], 1500) == [100, 700, 700] and share_space([50, 60], 2400) == [50, 60], \
            'Unused passage space is not shared.'
    report.run('insight: allergy rules, citations and plain text', conflict_rules)

    def ask_trend():
        answer, _ = ask('How did my blood pressure change in my records?')
        if not re.search(r'148|131|126', answer):
            raise Warning(f'Blood pressure trend answer lacks readings: {answer[:500]!r}')
        assert not re.search(r'\dT\d\d:', answer), f'The answer shows a raw timestamp: {answer[:500]!r}'
        if not re.search(r'\b86\b', answer) or not re.search(r'\b82\b', answer):
            raise Warning(f'The answer lost a diastolic reading: {answer[:900]!r}')
    report.run('insight: blood pressure trend across FHIR and handwritten log', ask_trend, soft=True)

    def ask_attachment():
        name = 'handwritten_prescription.jpg'
        answer, _ = ask('Which medication is prescribed in this attached photo?',
                        (name, (SAMPLES / name).read_bytes(), 'image/jpeg'))
        assert 'amoxicillin' in answer.casefold(), f'Attached photo answer lacks amoxicillin: {answer[:400]!r}'
    report.run('ask: attached handwritten photo is read', ask_attachment)

    note_id = []

    def note():
        response = admin.post('/notes/new', data={
            'title': 'Sinus symptoms', 'body': 'Facial pressure and congestion for 5 days. Temp 37.9 C.',
            'date': '2026-12-01', 'time': '09:30', 'category': 'general', 'action': 'save'})
        assert response.status_code == 303, f'Saving a note returned {response.status_code}: {response.text[-400:]}'
        note_id.append(int(response.headers['location'].rstrip('/').rsplit('/', 1)[1]))
        page = admin.client.get(response.headers['location']).text
        assert 'Facial pressure' in page
    report.run('notes: create and view a symptom note', note)

    def chart():
        page = admin.client.get('/chart', params={'edit': 1}).text
        revision = re.search(r'name="chart_revision" value="([^"]*)"', page)
        assert revision, 'Chartit edit form has no revision.'
        response = admin.post('/chart', data={'chart_revision': revision.group(1),
                                              'history_past': 'Type 2 diabetes since 2019. Hypertension.'},
                              page='/chart?edit=1')
        assert response.status_code == 303, f'Saving Chartit returned {response.status_code}: {response.text[-400:]}'
        assert 'Type 2 diabetes since 2019' in admin.client.get('/chart').text
    report.run('chartit: save and show medical history', chart)

    def share_download():
        selection = {'files': ['lab_results_2026-11-03.pdf', 'handwritten_prescription.jpg'],
                     'notes': [str(note_id[0])] if note_id else []}
        review = admin.post('/share', data={**selection, 'action': 'review'})
        assert review.status_code == 200, f'Share review returned {review.status_code}.'
        signature = re.search(r'name="review" value="([0-9a-f]+)"', review.text)
        assert signature, 'Review page has no signature.'
        response = admin.client.post('/share', data={
            **selection, 'action': 'download', 'review': signature.group(1),
            'archive_password': ARCHIVE_PASSWORD, 'csrf_token': csrf(review.text)})
        assert response.status_code == 200 and response.headers.get('content-type') == 'application/zip', \
            f'Download returned {response.status_code} {response.headers.get("content-type")}: {response.text[-300:]}'
        data = response.content
        with pyzipper.AESZipFile(io.BytesIO(data)) as bundle:
            entries = bundle.namelist()
            infos = bundle.infolist()
            assert all(info.flag_bits & 0x1 for info in infos), 'An entry is not encrypted.'
            try:
                bundle.read('Contents.txt')
            except RuntimeError:
                pass
            else:
                raise AssertionError('The archive opened without a password.')
            bundle.setpassword(b'wrong-password')
            try:
                bundle.read('Contents.txt')
            except RuntimeError:
                pass
            else:
                raise AssertionError('The archive opened with a wrong password.')
            bundle.setpassword(ARCHIVE_PASSWORD.encode())
            contents = bundle.read('Contents.txt').decode()
            assert bundle.read('001.pdf') == (SAMPLES / 'lab_results_2026-11-03.pdf').read_bytes()
            assert 'Indexed-records.pdf' in entries, 'No indexed PDF.'
            assert any(entry.startswith('note-') for entry in entries) or not note_id, 'Note missing.'
        return f'{len(data)} bytes, AES entries: {", ".join(entries)}; {contents.splitlines()[0]}'
    report.run('share: encrypted ZIP download (AES, password required)', share_download)

    def share_live():
        selection = {'files': ['chest_xray_report_2026-10-28.txt']}
        review = admin.post('/share', data={**selection, 'action': 'review'})
        signature = re.search(r'name="review" value="([0-9a-f]+)"', review.text).group(1)
        response = admin.client.post('/share', data={
            **selection, 'action': 'create', 'review': signature, 'archive_password': ARCHIVE_PASSWORD,
            'csrf_token': csrf(review.text)}, timeout=120)
        if response.status_code != 200 or 'data-share-link' not in response.text:
            raise Warning(f'No share link ({response.status_code}): {re.sub(r"<[^>]+>", " ", response.text)[-300:]}')
        link = re.search(r'data-share-link[^>]*value="([^"]+)"|value="([^"]+)"[^>]*data-share-link', response.text)
        link = next(filter(None, link.groups()))
        recipient = httpx.Client(timeout=60, follow_redirects=True)
        landing = recipient.get(link)
        assert landing.status_code == 200 and 'Download' in landing.text, f'Share page returned {landing.status_code}.'
        download = recipient.post(link)
        assert download.status_code == 200 and download.content[:2] == b'PK', \
            f'Share download returned {download.status_code}.'
        with pyzipper.AESZipFile(io.BytesIO(download.content)) as bundle:
            bundle.setpassword(ARCHIVE_PASSWORD.encode())
            assert b'granuloma' in bundle.read('001.txt')
        again = recipient.post(link)
        assert again.status_code in (404, 410, 502), f'A second download returned {again.status_code}.'
        return f'one-use link worked, then returned {again.status_code}'
    if args.live_share:
        report.run('share: one-use public link (Gradio tunnel)', share_live, soft=True)

    second = Session(instance, 'synthetic-two', 'synthetic-two-password')

    def accounts():
        response = admin.post('/settings/accounts/new', data={
            'username': second.username, 'password': second.password, 'confirm_password': second.password})
        assert response.status_code == 303, f'Creating an account returned {response.status_code}.'
        second.login()
        for path in ('/summary/lab_results_2026-11-03.pdf', '/summary/lab_results_2026-11-03.pdf?download=1',
                     '/folder/summary/lab_results_2026-11-03.pdf', '/dicom/slice/ct_chest_small.dcm/0'):
            response = second.client.get(path)
            assert response.status_code == 404, f'Second account reached ADMIN file {path} ({response.status_code}).'
        assert 'lab_results' not in second.client.get('/summary/').text
        answer = second.post('/ask', data={'message': 'Search my records for amoxicillin'})
        assert answer.status_code == 303
        reply = instance.query('SELECT r.response FROM assistant_reply r JOIN assistant_turn t ON t.id = r.turn_id '
                               'JOIN user u ON u.id = t.user_id WHERE u.username = ? ORDER BY t.id DESC',
                               second.username)
        assert reply and 'amoxicillin' not in reply[0][0].casefold().replace('search my records for amoxicillin', ''), \
            f'Second account saw ADMIN records: {reply[0][0][:300] if reply else None!r}'
        forbidden = second.client.get('/settings/accounts/new')
        assert forbidden.status_code == 403, f'Non-admin reached account creation ({forbidden.status_code}).'
    report.run('accounts: a second account cannot see ADMIN records', accounts)

    def username_case():
        upper = Session(instance, second.username.upper(), second.password)
        upper.login()
        assert upper.client.get('/').status_code == 200, 'Sign-in with an uppercase username did not open the app.'
        clash = admin.post('/settings/accounts/new', data={
            'username': 'Synthetic-Two', 'password': second.password, 'confirm_password': second.password})
        assert clash.status_code == 409, f'An account differing only by case was allowed ({clash.status_code}).'
        clash = admin.post('/settings/accounts/new', data={
            'username': 'admin', 'password': second.password, 'confirm_password': second.password})
        assert clash.status_code == 409, f'A lowercase admin account was allowed ({clash.status_code}).'
    report.run('accounts: usernames ignore letter case', username_case)

    def measurement_tracker():
        assert 'Measurement tracker' not in admin.client.get('/').text, 'Tracker showed on Home before it was added.'
        enable = admin.post('/execute_script', data={'module': 'Weight_Tracker'}, page='/install?app_name_file=Weight_Tracker')
        assert enable.status_code == 303 and 'Measurement tracker' in admin.client.get('/').text, 'Adding the tracker did not put it on Home.'
        stamp = datetime.now().replace(second=0, microsecond=0)
        for days, systolic, diastolic in ((14, 150, 94), (7, 141, 90), (0, 132, 84)):
            taken = (stamp - timedelta(days=days)).isoformat(timespec='minutes')
            saved = admin.post('/modules/measurements?kind=bp', data={'action': 'add', 'taken': taken,
                                                                        'value': systolic, 'value2': diastolic})
            assert saved.status_code == 303, f'Saving a blood pressure reading returned {saved.status_code}.'
        saved = admin.post('/modules/measurements?kind=glucose', data={'action': 'add', 'taken': stamp.isoformat(timespec='minutes'),
                                                                       'value': '5.5', 'unit': 'mmol/L', 'context': 'fasting'})
        assert saved.status_code == 303, f'Saving glucose returned {saved.status_code}.'
        bad = admin.post('/modules/measurements?kind=bp', data={'action': 'add', 'taken': stamp.isoformat(), 'value': 70, 'value2': 120})
        assert bad.status_code == 400, f'An impossible blood pressure was accepted ({bad.status_code}).'
        page = admin.client.get('/modules/measurements?kind=bp').text
        for text in ('band-normal', '132/84', 'Insights', 'trending down'):
            assert text in page, f'Blood pressure page is missing {text!r}.'
        assert '99 mg/dL' in admin.client.get('/modules/measurements?kind=glucose').text, 'mmol/L was not converted to mg/dL.'
        other = second.client.get('/modules/measurements?kind=bp')
        assert other.status_code == 302, 'Second account opened the tracker without adding it.'
        second.post('/execute_script', data={'module': 'Weight_Tracker'}, page='/install?app_name_file=Weight_Tracker')
        assert '132/84' not in second.client.get('/modules/measurements?kind=bp').text, 'Second account saw ADMIN readings.'
        reading = instance.query("SELECT id FROM measurement WHERE kind = 'bp' LIMIT 1")[0][0]
        stolen = second.post('/modules/measurements?kind=bp', data={'action': 'delete', 'id': reading})
        assert stolen.status_code == 404, f'Second account could delete an ADMIN reading ({stolen.status_code}).'
    report.run('modules: measurement tracker per account', measurement_tracker)

    def darnabot_coach():
        weight = admin.client.get('/modules/measurements?kind=weight').text
        assert '3–4 glasses' in weight and '150 minutes' in weight, 'Weight insights are missing the water or activity tip.'
        plan = admin.post('/modules/measurements?kind=weight', data={
            'action': 'exercise', 'days': ['Monday', 'Thursday', 'Saturday'], 'minutes': '45', 'note': 'sore knees'})
        assert plan.status_code == 200 and 'Your weekly plan' in plan.text, f'Exercise plan returned {plan.status_code}.'
        assert all(day in plan.text for day in ('Monday', 'Thursday', 'Saturday')), 'The plan skipped a chosen day.'
        admin.post('/modules/measurements?kind=glucose', data={'action': 'diabetes', 'diabetic': '1'})
        glucose = admin.client.get('/modules/measurements?kind=glucose').text
        assert 'Know the glycemic index' in glucose and 'Target 90–130' in glucose, 'Diabetes insight or band missing.'
        answer = admin.post('/modules/measurements?kind=glucose', data={'action': 'glycemic', 'question': 'Is white rice high GI?'})
        assert answer.status_code == 200 and '73' in answer.text, 'Darnabot did not use the glycemic index list for white rice.'
        if 'wasn’t available' in plan.text + answer.text:
            raise Warning('The local model was unavailable; Darnabot used the built-in plan and list.')
    report.run('modules: Darnabot exercise plan and glycemic index', darnabot_coach)

    def ibs_tracker():
        enable = admin.post('/execute_script', data={'module': 'Ibs_Module'}, page='/install?app_name_file=Ibs_Module')
        assert enable.status_code == 303 and 'IBS tracker' in admin.client.get('/').text, 'Adding the IBS tracker did not put it on Home.'
        stamp = datetime.now().replace(second=0, microsecond=0)
        for days in (3, 2, 1):
            meal = (stamp - timedelta(days=days)).replace(hour=12).isoformat(timespec='minutes')
            later = (stamp - timedelta(days=days)).replace(hour=18).isoformat(timespec='minutes')
            saved = admin.post('/modules/ibs?tab=food', data={'action': 'food', 'taken': meal, 'meal': 'lunch',
                                                               'food': 'Garlic bread and onion soup'})
            assert saved.status_code == 303, f'Saving a meal returned {saved.status_code}.'
            saved = admin.post('/modules/ibs?tab=symptoms', data={'action': 'symptom', 'taken': later, 'bristol': '6',
                                                                   'symptoms': ['bloating', 'pain'], 'severity': '7'})
            assert saved.status_code == 303, f'Saving symptoms returned {saved.status_code}.'
        empty = admin.post('/modules/ibs?tab=symptoms', data={'action': 'symptom', 'taken': stamp.isoformat(), 'bristol': ''})
        assert empty.status_code == 400, 'An empty symptom entry was accepted.'
        food = admin.client.get('/modules/ibs?tab=food').text
        assert 'High FODMAP: Garlic' in food and 'food-high' in food, 'Meals were not flagged as high FODMAP.'
        symptoms = admin.client.get('/modules/ibs?tab=symptoms').text
        for text in ('band-normal', 'Symptoms followed 3 of 3 meals with garlic', 'leans toward diarrhea'):
            assert text in symptoms, f'Symptoms page is missing {text!r}.'
        answer = admin.post('/modules/ibs?tab=checker', data={'action': 'ask', 'question': 'Can I eat garlic or kale?'})
        assert answer.status_code == 200 and 'Darnabot’s answer' in answer.text, f'Food checker returned {answer.status_code}.'
        assert admin.client.get('/modules/ibs/media/clasp.webp').status_code == 200, 'Exercise image did not load.'
        assert admin.client.get('/modules/ibs/media/fodmap_repo.json').status_code == 404, 'Media route served a non-image file.'
        second.post('/execute_script', data={'module': 'Ibs_Module'}, page='/install?app_name_file=Ibs_Module')
        assert 'Garlic bread' not in second.client.get('/modules/ibs?tab=food').text, 'Second account saw ADMIN meals.'
        entry = instance.query('SELECT id FROM ibs_entry LIMIT 1')[0][0]
        stolen = second.post('/modules/ibs?tab=food', data={'action': 'delete', 'id': entry})
        assert stolen.status_code == 404, f'Second account could delete an ADMIN entry ({stolen.status_code}).'
        if 'wasn’t available' in answer.text:
            raise Warning('The local model was unavailable; the food checker answered from the FODMAP list.')
    report.run('modules: IBS tracker per account', ibs_tracker)

    def anxiety_module():
        enable = admin.post('/execute_script', data={'module': 'Anxiety_Module'}, page='/install?app_name_file=Anxiety_Module')
        assert enable.status_code == 303 and 'Track distress, check in' in admin.client.get('/').text, 'Adding the anxiety module did not put it on Home.'
        stamp = datetime.now().replace(second=0, microsecond=0)
        for days, before, after in ((4, 70, 40), (2, 60, 30), (0, 50, 20)):
            saved = admin.post('/modules/anxiety?tab=track', data={
                'action': 'suds', 'taken': (stamp - timedelta(days=days)).isoformat(timespec='minutes'), 'suds': before,
                'suds_after': after, 'helpers': ['breathing'], 'trigger': 'work email'})
            assert saved.status_code == 303, f'Saving a SUDS entry returned {saved.status_code}.'
        bad = admin.post('/modules/anxiety?tab=track', data={'action': 'suds', 'taken': stamp.isoformat(), 'suds': 55})
        assert bad.status_code == 400, 'A SUDS value off the scale was accepted.'
        track = admin.client.get('/modules/anxiety?tab=track').text
        for text in ('band-normal', 'Breathing helped most', 'work email (3)'):
            assert text in track, f'SUDS page is missing {text!r}.'
        incomplete = admin.post('/modules/anxiety?tab=gad7', data={'action': 'gad7', 'q0': '1'})
        assert incomplete.status_code == 400, 'An incomplete GAD-7 was accepted.'
        scored = admin.post('/modules/anxiety?tab=gad7', data={'action': 'gad7', **{f'q{i}': '2' for i in range(7)}})
        assert scored.status_code == 200 and 'Moderate anxiety' in scored.text and 'clinician' in scored.text, \
            'GAD-7 of 14 was not scored as moderate with a clinician suggestion.'
        crisis = admin.post('/modules/anxiety?tab=tools', data={'action': 'reframe', 'thought': 'I want to hurt myself'})
        assert crisis.status_code == 200 and '988' in crisis.text, 'A self-harm thought did not show crisis help.'
        learn = admin.client.get('/modules/anxiety?tab=learn').text
        assert 'Chapter 3: Build your skill set' in learn and 'IARR' in learn, 'Learning chapters did not load.'
        for name in ('4_step.jpeg', '54321.png', 'anxiety.jpg'):
            assert admin.client.get(f'/modules/anxiety/media/{name}').status_code == 200, f'{name} did not load.'
        assert admin.client.get('/modules/anxiety/media/main.py').status_code == 404, 'Media route served module code.'
        second.post('/execute_script', data={'module': 'Anxiety_Module'}, page='/install?app_name_file=Anxiety_Module')
        assert 'class="entry-food">work email' not in second.client.get('/modules/anxiety?tab=track').text, \
            'Second account saw ADMIN entries.'
        entry = instance.query('SELECT id FROM gad7_result LIMIT 1')[0][0]
        stolen = second.post('/modules/anxiety?tab=gad7', data={'action': 'delete', 'id': entry})
        assert stolen.status_code == 404, f'Second account could delete an ADMIN check-in ({stolen.status_code}).'
        if 'wasn’t available' in scored.text + crisis.text:
            raise Warning('The local model was unavailable; Darnabot used its standard guidance.')
    report.run('modules: anxiety module per account', anxiety_module)

    def strep_module():
        enable = admin.post('/execute_script', data={'module': 'Strep_Module'}, page='/install?app_name_file=Strep_Module')
        assert enable.status_code == 303 and 'Check the chance of strep and keep' in admin.client.get('/').text, \
            'Adding the strep module did not put it on Home.'
        older = admin.post('/modules/strep?tab=check', data={'action': 'check', 'age': '45+', 'criteria': ['fever']})
        assert older.status_code == 200 and 'About 1–2.5% chance' in older.text, 'McIsaac did not subtract a point for age 45+.'
        child = admin.post('/modules/strep?tab=check', data={'action': 'check', 'age': '3-14',
                                                                 'criteria': ['fever', 'exudate', 'nodes', 'no_cough']})
        assert 'About 51–53% chance' in child.text and 'mg/kg' not in child.text, 'High score was wrong or showed doses.'
        urgent = admin.post('/modules/strep?tab=check', data={'action': 'check', 'age': '15-44', 'red_flags': ['drooling']})
        assert 'urgent care now' in urgent.text, 'Warning signs did not show urgent care advice.'
        stamp = datetime.now().replace(second=0, microsecond=0)
        for hours, temp, extra in ((72, '39.0', {'test': 'positive'}), (40, '38.2', {'antibiotic': '1'}), (2, '98.6', {'antibiotic': '1'})):
            saved = admin.post('/modules/strep?tab=track', data={'action': 'log', 'taken': (stamp - timedelta(hours=hours)).isoformat(timespec='minutes'),
                                                                  'temp': temp, 'unit': 'F' if float(temp) > 50 else 'C', **extra})
            assert saved.status_code == 303, f'Saving a diary entry returned {saved.status_code}.'
        bad = admin.post('/modules/strep?tab=track', data={'action': 'log', 'taken': stamp.isoformat(), 'temp': '50', 'unit': 'C'})
        assert bad.status_code == 400, 'An impossible temperature was accepted.'
        diary = admin.client.get('/modules/strep?tab=track').text
        for text in ('band-normal', 'test (', 'of antibiotics', '98.6 °F'):
            assert text in diary, f'Diary page is missing {text!r}.'
        assert admin.client.get('/modules/strep/media/strep_throat.jpg').status_code == 200, 'Strep image did not load.'
        assert 'Chapter 2: Rheumatic fever' in admin.client.get('/modules/strep?tab=learn').text, 'Chapters did not load.'
        second.post('/execute_script', data={'module': 'Strep_Module'}, page='/install?app_name_file=Strep_Module')
        assert '39.0 °C' not in second.client.get('/modules/strep?tab=track').text, 'Second account saw ADMIN diary.'
        entry = instance.query('SELECT id FROM strep_log LIMIT 1')[0][0]
        stolen = second.post('/modules/strep?tab=track', data={'action': 'delete', 'id': entry})
        assert stolen.status_code == 404, f'Second account could delete an ADMIN entry ({stolen.status_code}).'
    report.run('modules: strep throat module per account', strep_module)

    def apple_health_module():
        from apple_health_sample import build

        enable = admin.post('/execute_script', data={'module': 'Applehealth'}, page='/install?app_name_file=Applehealth')
        assert enable.status_code == 303 and 'See steps, heart, sleep, and workouts' in admin.client.get('/').text, \
            'Adding Apple Health did not put it on Home.'
        bad = admin.post('/modules/applehealth?tab=import', data={'action': 'upload'},
                         files={'export': ('notes.txt', b'hello')}, page='/modules/applehealth?tab=import')
        assert bad.status_code == 400, f'A text file was accepted as an export ({bad.status_code}).'
        sample = instance.root / 'export.zip'
        build(sample, days=30)

        def import_sample():
            with sample.open('rb') as handle:
                sent = admin.post('/modules/applehealth?tab=import', data={'action': 'upload', 'routes': '1', 'clinical': '1'},
                                  files={'export': ('export.zip', handle, 'application/zip')}, page='/modules/applehealth?tab=import')
            assert sent.status_code == 303, f'Uploading the export returned {sent.status_code}.'
            deadline = time.monotonic() + 120
            while time.monotonic() < deadline:
                state = instance.query('SELECT state, message FROM apple_health_import')[0]
                if state[0] in ('ready', 'failed'):
                    break
                time.sleep(1)
            assert state[0] == 'ready', f'The import did not finish: {state}'
        import_sample()
        assert not list((instance.root / 'instance' / 'apple_health').glob('*.export')), 'The uploaded export was kept.'
        overview = admin.client.get('/modules/applehealth').text
        assert '8,000' in overview and '97%' in overview, 'Steps were double counted or blood oxygen was wrong.'
        weight = admin.client.get('/modules/applehealth?tab=metrics&metric=BodyMass&range=all').text
        assert '154.3 lb' in weight, 'Weight did not keep the export unit.'
        pressure = admin.client.get('/modules/applehealth?tab=metrics&metric=BloodPressureSystolic').text
        assert '118 mmHg' in pressure, 'Blood pressure inside correlations was not read.'
        sleep = admin.client.get('/modules/applehealth?tab=sleep').text
        assert 'stage-deep' in sleep and '6 h 30 min' in sleep, 'Sleep stages were not charted.'
        workouts = admin.client.get('/modules/applehealth?tab=workouts').text
        assert 'route-thumb' in workouts and 'Running' in workouts, 'The workout route was not linked.'
        workout = re.search(r'workout=(\d+)', workouts).group(1)
        detail = admin.client.get(f'/modules/applehealth?tab=workouts&workout={workout}').text
        assert '3.1 mi' in detail and 'route-map' in detail, 'Workout detail is missing distance or route.'
        clinical = instance.root / 'records' / 'Health_files' / 'summary' / 'apple_health_records'
        files = sorted(path.name for path in clinical.glob('*.txt'))
        assert files == [f'provider_records_{year}.txt' for year in (2019, 2021, 2024, 2025)], f'Provider records: {files}'
        latest = (clinical / 'provider_records_2025.txt').read_text()
        assert 'Hemoglobin A1c 7.2 % (High)' in latest and 'Metformin' in latest, 'Provider records were not readable.'
        assert 'MRN-000-SECRET' not in ''.join(path.read_text() for path in clinical.glob('*.txt')), 'Patient identifiers were copied.'
        names = [f'apple_health_records/{name}' for name in files]
        states = wait_for_analysis(instance, names, 600)
        assert all(states.get(name) == 'ready' for name in names), f'Provider records were not analyzed: {states}'
        assert 'are being analyzed' in admin.client.get('/modules/applehealth?tab=import').text, 'Import page did not report the records.'
        second.post('/execute_script', data={'module': 'Applehealth'}, page='/install?app_name_file=Applehealth')
        assert not (instance.root / 'records' / 'Health_files_synthetic-two').exists() or not list(
            (instance.root / 'records').glob('Health_files_*/summary/apple_health_records/*')), 'Records went to another account.'
        other = second.client.get('/modules/applehealth?tab=metrics&metric=BodyMass').text
        assert '154.3' not in other, 'Second account saw ADMIN Apple Health data.'
        assert second.client.get(f'/modules/applehealth?tab=workouts&workout={workout}').status_code == 404, \
            'Second account could open an ADMIN workout.'
        gone = admin.post('/modules/applehealth?tab=import', data={'action': 'delete'}, page='/modules/applehealth?tab=import')
        assert gone.status_code == 303 and not instance.query('SELECT 1 FROM apple_health_day'), 'Deleting did not remove the data.'
        import_sample()  # leave data in place for the phone layout checks
        assert 'nothing changed since the last import' in admin.client.get('/modules/applehealth?tab=import').text, \
            'Re-importing the same export analyzed the provider records again.'
        sample.unlink()
    report.run('modules: Apple Health import per account', apple_health_module)

    def fitbit_module():
        from fitbit_sample import build

        enable = admin.post('/execute_script', data={'module': 'Fitbit'}, page='/install?app_name_file=Fitbit')
        assert enable.status_code == 303 and 'step heatmaps, sleep patterns' in admin.client.get('/').text, \
            'Adding Fitbit did not put it on Home.'
        bad = admin.post('/modules/fitbit?tab=import', data={'action': 'upload'},
                         files={'export': ('notes.zip', b'not a zip')}, page='/modules/fitbit?tab=import')
        assert bad.status_code == 400, f'A non-zip file was accepted ({bad.status_code}).'
        sample = instance.root / 'takeout.zip'
        build(sample, days=30)
        with sample.open('rb') as handle:
            sent = admin.post('/modules/fitbit?tab=import', data={'action': 'upload'},
                              files={'export': ('takeout-20261217.zip', handle, 'application/zip')}, page='/modules/fitbit?tab=import')
        assert sent.status_code == 303, f'Uploading the Takeout zip returned {sent.status_code}.'
        deadline = time.monotonic() + 120
        while time.monotonic() < deadline:
            state = instance.query('SELECT state, message FROM fitbit_import')[0]
            if state[0] in ('ready', 'failed'):
                break
            time.sleep(1)
        assert state[0] == 'ready', f'The Fitbit import did not finish: {state}'
        sample.unlink()
        assert not list((instance.root / 'instance' / 'fitbit').glob('*.zip')), 'The uploaded zip was kept.'
        overview = admin.client.get('/modules/fitbit').text
        for text in ('8,000 steps', '58 bpm', '42.5 ms', '96.4%', '154.3 lb', '82 points'):
            assert text in overview, f'Overview is missing {text!r}.'
        activity = admin.client.get('/modules/fitbit?tab=activity').text
        assert 'Busiest hour: 7 AM' in activity, 'UTC step times were not shifted to the profile time zone.'
        assert 'heat-5' in activity and 'int-high' in activity and '3.1 mi' in activity, 'Activity charts are incomplete.'
        heart = admin.client.get('/modules/fitbit?tab=heart').text
        assert 'line-heart' in heart and '110 bpm' in heart, 'Heart rate through the day was not charted.'
        sleep = admin.client.get('/modules/fitbit?tab=sleep').text
        assert 'stage-rem' in sleep and '11:00 PM' in sleep and '6 h 30 min' in sleep, 'Sleep timeline is incomplete.'
        assert admin.client.get('/modules/fitbit?tab=heart&day=nonsense').status_code == 404, 'A bad day was accepted.'
        second.post('/execute_script', data={'module': 'Fitbit'}, page='/install?app_name_file=Fitbit')
        assert '154.3' not in second.client.get('/modules/fitbit?tab=trends&metric=BodyMass').text, \
            'Second account saw ADMIN Fitbit data.'
    report.run('modules: Fitbit import per account', fitbit_module)

    def wellness_tracker():
        closed = admin.client.get('/modules/immunization')
        assert closed.status_code == 302, 'The Wellness tracker opened before it was added.'
        enable = admin.post('/execute_script', data={'module': 'Immunization_Tracker'},
                            page='/install?app_name_file=Immunization_Tracker')
        assert enable.status_code == 303 and 'Wellness tracker' in admin.client.get('/').text, \
            'Adding the Wellness tracker did not put it on Home.'
        form = admin.client.get('/chart', params={'edit': 1}).text
        saved = admin.post('/chart', data={
            re.search(r'Date of birth <input name="([^"]+)"', form).group(1): '1960-05-01',
            re.search(r'Biological sex\s*<select name="([^"]+)"', form).group(1): '0',
            'history_past': 'Type 2 diabetes since 2019. Hypertension.',
            'chart_revision': re.search(r'name="chart_revision" value="([^"]*)"', form).group(1)}, page='/chart?edit=1')
        assert saved.status_code == 303, f'Saving age and sex returned {saved.status_code}.'
        page = admin.client.get('/modules/immunization').text
        assert 'Shingles vaccine' in page and 'Breast screening' in page, 'Age and sex did not select recommendations.'
        today = datetime.now().date()
        done = admin.post('/modules/immunization', data={'action': 'done', 'vaccine': 'Influenza vaccine', 'kind': 'immunization',
                                                         'given': today.isoformat(), 'recommendation': 'flu'})
        assert done.status_code == 303, f'Marking a recommendation done returned {done.status_code}.'
        page = admin.client.get('/modules/immunization').text
        assert re.search(r'1 of \d+ recommendations marked done', page), 'The score did not count the entry.'
        future = admin.post('/modules/immunization', data={
            'action': 'done', 'vaccine': 'Tdap vaccine', 'kind': 'immunization', 'recommendation': 'tdap',
            'given': (today + timedelta(days=30)).isoformat()})
        assert future.status_code == 400, f'A future completion date was accepted ({future.status_code}).'
        entry = instance.query('SELECT id FROM immunization ORDER BY id LIMIT 1')[0][0]
        edited = admin.post(f'/modules/immunization/{entry}/edit', data={
            'action': 'save', 'vaccine': 'Influenza vaccine', 'kind': 'immunization', 'recommendation': 'flu',
            'given': today.isoformat(), 'note': 'Synthetic left arm'})
        assert edited.status_code == 303 and 'Synthetic left arm' in admin.client.get('/modules/immunization').text, \
            'Editing an entry did not save the note.'
        answer, _ = ask('Show my immunizations')
        assert 'Influenza vaccine' in answer, f'Darnabot did not list the immunization: {answer[:200]!r}'
        second.post('/execute_script', data={'module': 'Immunization_Tracker'}, page='/install?app_name_file=Immunization_Tracker')
        assert 'Synthetic left arm' not in second.client.get('/modules/immunization').text, 'Second account saw ADMIN entries.'
        stolen = second.client.get(f'/modules/immunization/{entry}/edit')
        assert stolen.status_code == 404, f'Second account opened an ADMIN entry ({stolen.status_code}).'
    report.run('modules: Wellness tracker per account', wellness_tracker)

    def wellness_scores():
        sys.path.insert(0, str(ROOT))
        from wellness import completion_score
        for done, total in ((7, 10), (9, 10), (1, 10), (4, 10)):
            percentage, *_, extra = completion_score(done, total)
            claimed = re.search(r'>(\d+)%', extra or '')
            assert not claimed or percentage > int(claimed.group(1)), f'{percentage}% is labelled {extra!r}.'
    report.run('modules: Wellness score label matches the percentage', wellness_scores)

    def specialty_agents():
        catalog = admin.client.get('/specialties').text
        for agent in ('immunization', 'mental-health', 'ibs'):
            assert f'/specialties/{agent}' in catalog, f'{agent} is missing from the catalog.'
            package = admin.client.get(f'/specialties/{agent}/package')
            assert package.status_code == 200 and {'manifest', 'signature'} == set(package.json()), 'Signed package is incomplete.'
        blocked = admin.post('/specialties/ibs', data={'action': 'review'})
        assert blocked.status_code == 403, f'An agent read notes before it was enabled ({blocked.status_code}).'
        saved = admin.post('/notes/new', data={'title': 'Evening cramps', 'body': 'Cramps two hours after dinner, settled by 21:00.',
                                               'date': '2026-12-02', 'time': '21:00', 'category': 'ibs_notes', 'action': 'save'})
        assert saved.status_code == 303
        assert admin.post('/specialties/ibs', data={'action': 'enable'}).status_code == 303
        review = admin.post('/specialties/ibs', data={'action': 'review'})
        assert review.status_code == 200 and 'Evening cramps' in review.text, 'The IBS agent did not show the IBS note.'
        assert 'Sinus symptoms' not in review.text, 'The IBS agent read a note outside its scope.'
        second.post('/specialties/ibs', data={'action': 'enable'})
        other = second.post('/specialties/ibs', data={'action': 'review'})
        assert other.status_code == 200 and 'Evening cramps' not in other.text, 'Second account saw an ADMIN note.'
        draft = admin.post('/specialties/ibs', data={'action': 'summarize'})
        assert draft.status_code == 200 and 'Evening cramps' in draft.text, f'Visit summary returned {draft.status_code}.'
        assert admin.post('/specialties/ibs', data={'action': 'disable'}).status_code == 303
        assert admin.post('/specialties/ibs', data={'action': 'review'}).status_code == 403, 'A disabled agent still read notes.'
        if 'Darnabot’s draft for your visit' not in draft.text:
            raise Warning('The local model did not write a visit summary.')
    report.run('specialty agents: scope, opt-in, summary and isolation', specialty_agents)

    def note_draft():
        note = {'title': 'Fever diary', 'body': 'Temperature 38.4 C at 08:00 with chills. No cough.', 'date': '2026-12-03',
                'time': '08:00', 'category': 'general'}
        count = instance.query('SELECT COUNT(*) FROM personal_note')[0][0]
        drafted = admin.post('/notes/new', data={**note, 'action': 'draft'})
        assert instance.query('SELECT COUNT(*) FROM personal_note')[0][0] == count, 'Drafting saved a note before review.'
        assert note['body'] in drafted.text, 'Drafting lost the original text.'
        if drafted.status_code == 503:
            raise Warning('The local model could not draft a note.')
        match = re.search(r'<textarea name="draft"[^>]*>(.*?)</textarea>', drafted.text, re.S)
        assert match, 'No draft to review.'
        assert '38.4' in match.group(1), f'The draft changed or dropped the temperature: {match.group(1)[:300]!r}'
        used = admin.post('/notes/new', data={**note, 'action': 'use-draft', 'draft': 'Reviewed synthetic draft.'})
        assert used.status_code == 200 and 'Reviewed synthetic draft.' in used.text, 'Using the draft did not fill the note.'
    report.run('notes: Darnabot draft keeps the facts and waits for review', note_draft)

    def note_edit():
        path = f'/notes/{note_id[0]}'
        saved = admin.post(f'{path}/edit', data={'title': 'Sinus symptoms', 'body': 'Facial pressure, better on day 6.',
                                                 'date': '2026-12-01', 'time': '', 'category': 'general', 'action': 'save'})
        assert saved.status_code == 303 and 'better on day 6' in admin.client.get(path).text, 'Editing a note did not save.'
        assert 'Sinus symptoms' in admin.client.get('/summary/', params={'search': 'better on day 6'}).text, 'Search missed the note.'
        for route in (path, f'{path}/edit'):
            assert second.client.get(route).status_code == 404, f'Second account opened {route}.'
    report.run('notes: edit, search and account isolation', note_edit)

    def chart_medication():
        page = admin.client.get('/chart', params={'edit': 1}).text
        revision = re.search(r'name="chart_revision" value="([^"]*)"', page).group(1)
        added = admin.post('/chart', data={'chart_revision': revision, 'add_medication': 'new',
                                           'history_past': 'Type 2 diabetes since 2019. Hypertension.'}, page='/chart?edit=1')
        assert added.status_code == 303, f'Adding a medication row returned {added.status_code}.'
        page = admin.client.get('/chart', params={'edit': 1}).text
        field = re.search(r'Medication <input name="([^"]+)"', page)
        assert field, 'The new medication row has no name field.'
        stale = admin.post('/chart', data={'chart_revision': revision, 'history_past': 'Overwritten'}, page='/chart?edit=1')
        assert stale.status_code == 409, f'A stale chart edit was accepted ({stale.status_code}).'
        fields = dict(re.findall(r'<input name="([\d-]+)"[^>]*? value="([^"]*)"', page))
        fields.update(re.findall(r'<select name="([\d-]+)">(?:(?!</select>).)*?<option value="(\d+)" selected', page, re.S))
        saved = admin.post('/chart', data={**fields, field.group(1): 'Metformin',
                                           'chart_revision': re.search(r'name="chart_revision" value="([^"]*)"', page).group(1),
                                           'history_past': 'Type 2 diabetes since 2019. Hypertension.'}, page='/chart?edit=1')
        assert saved.status_code == 303 and 'Metformin' in admin.client.get('/chart').text, 'The medication was not saved.'
        before = instance.query('SELECT COALESCE(MAX(id), 0) FROM assistant_turn')[0][0]
        assert admin.post('/ask', data={'topic': 'medications'}).status_code == 303
        reply = instance.query('SELECT response FROM assistant_reply WHERE turn_id > ?', before)
        assert reply and 'Metformin' in reply[0][0], f'The My medications shortcut missed the chart: {reply}'
    report.run('chartit: medications, stale edits and the Ask shortcut', chart_medication)

    def reread():
        name = 'glucose_log_2026-11.csv'
        page = admin.client.get(f'/summary/{name}').text
        again = admin.client.post(f'/summary/{name}/analyze', data={'csrf_token': csrf(page)})
        assert again.status_code == 303, f'Analyzing again returned {again.status_code}.'
        assert wait_for_analysis(instance, [name], 300)[name] == 'ready'
        extra = instance.root / 'records' / 'Health_files' / 'summary' / 'copied_in.txt'
        extra.write_text('Synthetic ferritin 81 ng/mL on 2026-10-01.')
        assert admin.post('/summary/index', page='/summary/').status_code == 303
        assert wait_for_analysis(instance, [extra.name], 300)[extra.name] == 'ready', 'Read new files missed a copied-in file.'
        answer, sources = ask('What was my ferritin result?')
        assert '81' in answer and extra.name in sources, f'The new file was not used: {answer[:200]!r} {sources}'
    report.run('records: analyze again and read new files', reread)

    def delete_items():
        def store():
            return instance.root / 'records' / 'Health_files'
        note = instance.query("SELECT COUNT(*) FROM personal_note")[0][0]
        made = admin.post('/notes/new', data={'title': 'Delete me', 'body': 'Synthetic.', 'date': '2026-12-01', 'time': '10:00',
                                              'category': 'general', 'action': 'save'})
        path = made.headers['location']
        assert 'data-confirm' in admin.client.get(path).text, 'Deleting a note does not ask first.'
        assert second.post(f'{path}/delete', page='/settings').status_code == 404, 'Another account could delete a note.'
        assert admin.client.post(f'{path}/delete').status_code == 400, 'A note was deleted without a CSRF token.'
        assert admin.post(f'{path}/delete', page=path).status_code == 303
        assert instance.query('SELECT COUNT(*) FROM personal_note')[0][0] == note, 'The note is still stored.'
        for child in ('personal_note_time', 'personal_note_category'):
            assert not instance.query(f'SELECT 1 FROM {child} WHERE note_id NOT IN (SELECT id FROM personal_note)'), f'{child} kept a row.'

        name = 'folder_a/delete_me.pdf'
        content = (SAMPLES / 'lab_results_2026-11-03.pdf').read_bytes()
        sent = admin.post('/upload', data={'Type': 'HL_File'}, files=[('Directory', (name, content))])
        assert sent.status_code == 303, f'Uploading into a folder returned {sent.status_code}.'
        wait_for_analysis(instance, [name], 300)
        admin.post('/execute_script', data={'module': 'Immunization_Tracker'}, page='/install?app_name_file=Immunization_Tracker')
        linked = admin.post('/modules/immunization', data={'vaccine': 'Delete test', 'given': '2026-10-01', 'kind': 'wellness', 'attachment': name})
        assert linked.status_code == 303, f'Linking a record returned {linked.status_code}.'
        chart = store() / 'summary' / 'chart.json'
        data = json.loads(chart.read_text())
        data['darnahiHistory']['other'] = {'text': 'kept', 'attachments': [name, 'lab_results_2026-11-03.pdf']}
        chart.write_text(json.dumps(data))
        assert second.post(f'/summary/{name}/delete', page='/settings').status_code == 404, 'Another account could delete a record.'
        assert admin.post(f'/summary/{name}/delete', page=f'/summary/{name}').status_code == 303
        assert not list(store().rglob('delete_me*')) and not (store() / 'summary' / 'folder_a').exists(), 'A copy of the file was left behind.'
        for table in ('record_analysis', 'record_vectors', 'analysis_job'):
            assert not instance.query(f'SELECT 1 FROM {table} WHERE filename = ?', name), f'{table} still holds the deleted file.'
        assert json.loads(chart.read_text())['darnahiHistory']['other'] == {'text': 'kept', 'attachments': ['lab_results_2026-11-03.pdf']}
        entry, attachment = instance.query("SELECT id, attachment FROM immunization WHERE vaccine = 'Delete test'")[0]
        assert attachment is None, 'Wellness still points at the deleted file.'
        assert admin.client.get('/summary/lab_results_2026-11-03.pdf').status_code == 200, 'An unrelated record disappeared.'
        assert admin.post('/summary/chart.json/delete', page='/settings').status_code == 404, 'The chart file could be deleted as a record.'
        assert admin.post(f'/modules/immunization/{entry}/edit', data={'action': 'delete'}, page='/modules/immunization').status_code == 303
        assert not instance.query('SELECT 1 FROM wellness_entry_detail WHERE entry_id = ?', entry), 'Wellness details were kept.'

        sent = admin.post('/upload', data={'Type': 'Other'}, files=[('File', ('other_delete.txt', b'Synthetic.'))])
        assert sent.status_code == 303 and (store() / 'other_delete.txt').is_file()
        assert admin.post('/folder/summary/chart.json/delete', page='/settings').status_code == 404, 'The chart could be deleted from the folder list.'
        assert admin.post('/folder/..%2F..%2Finstance%2Fusers.db/delete', page='/settings').status_code == 404, 'A path outside the account was accepted.'
        assert admin.post('/folder/other_delete.txt/delete', page='/folder').status_code == 303
        assert not (store() / 'other_delete.txt').exists(), 'The other file was kept.'
    report.run('delete: notes, records, Wellness entries and other files', delete_items)

    def delete_medication():
        page = admin.client.get('/chart?edit=1').text
        rows = re.findall(r'name="remove_medication" value="(\d+)"', page)
        assert rows, 'Chartit has no Remove medication button.'
        first = re.search(r'<form method="post" class="stack chart-fields".*?<button[^>]*>([^<]*)<', page, re.S).group(1)
        assert first == 'Save chart', f'Pressing Enter in Chartit would run {first!r}.'
        before = json.loads((instance.root / 'records/Health_files/summary/chart.json').read_text())
        fields = {'chart_revision': re.search(r'name="chart_revision" value="([^"]*)"', page).group(1),
                  **{f'history_{key}': (before['darnahiHistory'].get(key) or {}).get('text', '') for key in ('past', 'surgical', 'other', 'immunization')}}
        assert admin.post('/chart', data={**fields, 'remove_medication': '99'}, page='/chart?edit=1').status_code == 400
        assert admin.post('/chart', data={**fields, 'remove_medication': rows[0]}, page='/chart?edit=1').status_code == 303
        after = json.loads((instance.root / 'records/Health_files/summary/chart.json').read_text())
        assert len(after['items']) == len(before['items']) - 1, 'The medication row was not removed.'
        assert after['darnahiHistory'] == before['darnahiHistory'], 'Removing a medication changed the history.'
        fields['chart_revision'] = re.search(r'name="chart_revision" value="([^"]*)"', admin.client.get('/chart?edit=1').text).group(1)
        assert admin.post('/chart', data={**fields, 'remove_attachment': 'other:lab_results_2026-11-03.pdf'}, page='/chart?edit=1').status_code == 303
        assert not json.loads((instance.root / 'records/Health_files/summary/chart.json').read_text())['darnahiHistory']['other']['attachments']
        assert admin.client.get('/summary/lab_results_2026-11-03.pdf').status_code == 200, 'Removing an attachment deleted the record.'
    report.run('delete: a medication and an attachment in Chartit', delete_medication)

    def backup():
        import csv
        import io
        import pyzipper
        import darna
        with_owner = {table.name for table in darna.db.metadata.sorted_tables if 'user_id' in table.columns}
        unlisted = with_owner - set(darna.BACKUP_TABLES) - darna.BACKUP_SKIPS
        assert not unlisted, f'These tables are neither backed up nor skipped on purpose: {unlisted}'
        folder = instance.root / 'records' / 'Health_files'
        admin.post('/execute_script', data={'module': 'Weight_Tracker'}, page='/install?app_name_file=Weight_Tracker')
        admin.post('/modules/measurements?kind=bp', data={'action': 'add', 'taken': '2026-12-01T08:00', 'value': 131, 'value2': 83})
        for password in ('', 'Backup pässword 1'):
            sent = admin.post('/settings/backup', page='/settings', data={'backup_password': password, 'backup_password_again': password})
            assert sent.status_code == 200 and sent.headers['content-type'] == 'application/zip', f'Backup returned {sent.status_code}.'
            bundle = pyzipper.AESZipFile(io.BytesIO(sent.content))
            if password:
                try:
                    bundle.read('Contents.txt')
                    raise AssertionError('The protected backup opened without its password.')
                except RuntimeError:
                    bundle.setpassword(password.encode())
            assert bundle.testzip() is None, 'The backup ZIP is damaged.'
            names = set(bundle.namelist())
            originals = [p for p in (folder / 'summary').rglob('*') if p.is_file() and not any(
                part.startswith('.') for part in p.relative_to(folder).parts) and p.name != 'chart.json']
            for path in originals:
                entry = 'Records/' + path.relative_to(folder / 'summary').as_posix()
                assert bundle.read(entry) == path.read_bytes(), f'{entry} differs from the original.'
            assert len([n for n in names if n.startswith('Records/')]) == len(originals), 'Records are missing or listed twice.'
            assert bundle.read('Chartit/chart.json') == (folder / 'summary/chart.json').read_bytes() and 'Chartit/chart.txt' in names
            notes = [n for n in names if n.startswith('Notes/')]
            assert len(notes) == instance.query("SELECT COUNT(*) FROM personal_note JOIN user ON user.id = user_id WHERE username = 'ADMIN'")[0][0]
            readings = list(csv.DictReader(io.StringIO(bundle.read('Trackers/Weight, blood pressure and glucose.csv').decode('utf-8-sig'))))
            assert any(row['value'] == '131.0' and row['value2'] == '83.0' for row in readings), readings[:3]
            assert not any('users.db' in n or 'session.key' in n for n in names), 'The backup holds server secrets.'
        other = second.post('/settings/backup', page='/settings')
        assert not [n for n in pyzipper.AESZipFile(io.BytesIO(other.content)).namelist() if n.startswith(('Notes/', 'Records/lab'))], \
            'The second account received ADMIN data.'
        wrong = admin.post('/settings/backup', page='/settings', data={'backup_password': 'a', 'backup_password_again': 'b'})
        assert wrong.status_code == 303 and 'do not match' in admin.client.get('/settings').text, 'A mistyped password was accepted.'
        assert admin.client.post('/settings/backup').status_code == 400, 'A backup started without a CSRF token.'
        return f'{len(originals)} records, {len(sent.content) if sent else 0} bytes'
    report.run('backup: everything entered, once, for this account only', backup)

    def ask_errors():
        empty = admin.post('/ask', data={'message': ''})
        assert empty.status_code == 400, f'An empty question returned {empty.status_code}.'
        bad = admin.post('/ask', data={'message': 'Read this'}, files={'attachment': ('notes.exe', b'MZ', 'application/octet-stream')})
        assert bad.status_code == 400 and 'Attach a PDF' in bad.text and 'Read this' in bad.text, \
            'A wrong attachment type was not explained, or the question was lost.'
        codex = admin.post('/ask', data={'message': 'Hello', 'action': 'codex'})
        assert codex.status_code == 403, f'A cloud answer was possible without opting in ({codex.status_code}).'
    report.run('ask: clear errors and no cloud without opt-in', ask_errors)

    def ask_followup():
        ask('In one sentence, what does the blood test ferritin measure?')
        answer, _ = ask('Is a low value of it linked to tiredness? Answer briefly.')
        if not re.search(r'ferritin|iron', answer, re.I):
            raise Warning(f'The follow-up lost the topic: {answer[:300]!r}')
    report.run('ask: follow-up question keeps the topic', ask_followup, soft=True)

    def ask_clear():
        assert admin.post('/ask', data={'action': 'clear'}).status_code == 303
        owner = "(SELECT id FROM user WHERE username = 'ADMIN')"
        assert not instance.query(f'SELECT 1 FROM assistant_turn WHERE user_id = {owner}'), 'Questions were kept.'
        assert not instance.query(f'SELECT 1 FROM assistant_memory WHERE user_id = {owner}'), 'Memory was kept.'
        for table in ('assistant_reply', 'assistant_source', 'assistant_attachment'):
            left = instance.query(f'SELECT 1 FROM {table} WHERE turn_id NOT IN (SELECT id FROM assistant_turn)')
            assert not left, f'{table} rows were left behind.'
    report.run('ask: Clear conversation removes questions, attachments and memory', ask_clear)

    def settings():
        for theme in ('dark', 'light'):
            admin.post('/settings/theme', data={'theme': theme}, page='/settings')
            assert f'data-theme="{theme}"' in admin.client.get('/').text, f'{theme} mode was not applied.'
        admin.post('/settings/theme', data={'theme': 'system'}, page='/settings')
        assert 'data-theme' not in admin.client.get('/').text, 'System theme was not restored.'
        denied = second.post('/settings/stop-server', page='/settings')
        assert denied.status_code == 403, f'A second account could stop the server ({denied.status_code}).'
        assert admin.client.get('/settings/connection-qr').status_code == 200, 'The connection QR did not load.'
        refused = admin.post('/settings/ollama/model', data={'model': 'not-installed:latest'}, page='/settings')
        assert refused.status_code == 303 and not instance.query('SELECT 1 FROM ollama_preference'), 'An unknown model was saved.'
    report.run('settings: theme, server controls and model choice', settings)

    def new_account(name):
        made = admin.post('/settings/accounts/new', data={'username': name, 'password': f'{name}-password', 'confirm_password': f'{name}-password'})
        assert made.status_code == 303, f'Creating {name} returned {made.status_code}.'
        account = Session(instance, name, f'{name}-password')
        account.login()
        return account

    def take_backup(account, password=''):
        sent = account.post('/settings/backup', page='/settings', data={'backup_password': password, 'backup_password_again': password})
        assert sent.headers['content-type'] == 'application/zip', f'Backup returned {sent.status_code}.'
        return sent.content

    def restore(account, content, **data):
        """Restore a ZIP and return the message shown."""
        sent = account.post('/settings/restore', page='/settings', data=data, files={'backup': ('backup.zip', content, 'application/zip')})
        assert sent.status_code == 303, f'Restoring returned {sent.status_code}.'
        shown = re.findall(r'<p class="notice" role="status">([^<]+)</p>', account.client.get('/settings').text)
        return html.unescape(' '.join(shown))

    def unpacked(content, password=''):
        """Everything in a backup, comparable across accounts: note numbers and the creation time differ."""
        import io
        import pyzipper
        bundle = pyzipper.AESZipFile(io.BytesIO(content))
        bundle.setpassword(password.encode() or None)
        found = {}
        for info in bundle.infolist():
            if info.filename != 'Contents.txt':
                data = bundle.read(info)
                if info.filename.startswith('Trackers/'):
                    data = sorted(data.splitlines())
                elif info.filename == 'Chartit/chart.json':
                    data = json.loads(data)
                found[re.sub(r' \(\d+\)\.txt$', '.txt', info.filename)] = data
        return found

    def same_backup(first, other):
        assert first.keys() == other.keys(), f'Lost or added by restoring: {sorted(first.keys() ^ other.keys())}'
        changed = [name for name in first if first[name] != other[name]]
        assert not changed, f'Changed by restoring: {changed}'

    def rebuilt(content, change):
        """A copy of a backup with some entries replaced, added, or (None) removed."""
        import io
        import zipfile
        source, output = zipfile.ZipFile(io.BytesIO(content)), io.BytesIO()
        with zipfile.ZipFile(output, 'w') as target:
            for name in source.namelist():
                if name not in change:
                    target.writestr(name, source.read(name))
            for name, data in change.items():
                if data is not None:
                    target.writestr(name, data)
        return output.getvalue()

    def restore_roundtrip():
        password = 'Restore pässword 2'
        admin.post('/upload', data={'Type': 'Other'}, files=[('File', ('insurance.txt', b'Synthetic card.'))])
        protected = take_backup(admin, password)
        original = unpacked(protected, password)
        fresh = new_account('synthetic-restore')
        folder = instance.root / 'records' / 'Health_files_synthetic-restore'
        for wrong in ('', 'not the password'):
            message = restore(fresh, protected, restore_password=wrong)
            assert 'password' in message and 'Restored' not in message, f'A wrong password was not explained: {message}'
        message = restore(fresh, protected, restore_password=password)
        assert message.startswith('Restored:') and 'Chartit' in message, message
        same_backup(original, unpacked(take_backup(fresh)))
        names = [name.removeprefix('Records/') for name in original if name.startswith('Records/')]
        states = {}
        for _ in range(200):
            states = dict(instance.query("SELECT filename, state FROM analysis_job JOIN user ON user.id = user_id WHERE username = 'synthetic-restore'"))
            if not {'queued', 'running', 'retry'} & set(states.values()):
                break
            time.sleep(2)
        assert states.get('lab_results_2026-11-03.pdf') == 'ready', f'Restored records were not read: {states}'
        assert 'lab_results_2026-11-03.pdf' in fresh.client.get('/summary/?search=hemoglobin').text, 'A restored record cannot be searched.'
        kept_time = (folder / 'summary/lab_results_2026-11-03.pdf').stat().st_mtime - (
            instance.root / 'records/Health_files/summary/lab_results_2026-11-03.pdf').stat().st_mtime
        assert abs(kept_time) <= 2, 'A restored record lost its original date.'
        again = restore(fresh, protected, restore_password=password)
        assert again.startswith('Nothing new to restore.'), f'Restoring twice added something: {again}'
        same_backup(original, unpacked(take_backup(fresh)))
        assert not list(folder.glob('.restore-*')), 'Restoring left its working folder behind.'
        return message
    report.run('restore: a protected backup rebuilds an empty account exactly', restore_roundtrip)

    def restore_safety():
        plain = take_backup(admin)
        account = new_account('synthetic-safety')
        folder = instance.root / 'records' / 'Health_files_synthetic-safety'
        account.post('/upload', data={'Type': 'HL_File'}, files=[('File', ('chest_xray_report_2026-10-28.txt', b'My own different file.'))])
        form = account.client.get('/chart?edit=1').text
        account.post('/chart', page='/chart?edit=1', data={'history_past': 'My own chart.',
                     'chart_revision': re.search(r'name="chart_revision" value="([^"]*)"', form).group(1)})
        before = unpacked(take_backup(account))
        eicar = b'X5O!P%@AP[4\\PZX54(P^)7CC)7}$' + b'EICAR-STANDARD-ANTIVIRUS-TEST-FILE!$H+H*'
        import io
        import zipfile
        reader = zipfile.ZipFile(io.BytesIO(plain))
        note = next(name for name in reader.namelist() if name.startswith('Notes/'))
        other_zip = io.BytesIO()
        with zipfile.ZipFile(other_zip, 'w') as target:
            target.writestr('photo.txt', 'hello')
        damaged = bytearray(plain)
        start = reader.getinfo('Records/lab_results_2026-11-03.pdf').header_offset + 400
        damaged[start:start + 40] = b'\0' * 40
        for label, content, expected in (
                ('not a ZIP', b'hello', 'not a ZIP'), ('another ZIP', other_zip.getvalue(), 'not a Darnahi backup'),
                ('a damaged ZIP', bytes(damaged), 'damaged'),
                ('a virus', rebuilt(plain, {'Records/new.txt': eicar}), 'malware'),
                ('an edited note', rebuilt(plain, {note: b'broken'}), 'cannot be read as a note'),
                ('a broken chart', rebuilt(plain, {'Chartit/chart.json': b'{"items": 4}'}), 'chart in this backup'),
                ('an edited CSV', rebuilt(plain, {'Trackers/IBS.csv': b'kind,taken,meal,food,bristol,urgency,symptoms,severity,note\r\nfood,2026-12-01 10:00:00,brunch,x,,False,,,\r\n'}), 'Row 2')):
            message = restore(account, content)
            assert expected in message, f'Restoring {label} said: {message}'
            same_backup(before, unpacked(take_backup(account)))
        hostile = rebuilt(plain, {'Records/../../../escaped.txt': b'x', 'Records/.hidden.txt': b'x', 'Other files/summary/sneaky.txt': b'x',
                                  'Records/sub/chart.json': b'{}', 'Records//abs.txt': b'x'})
        message = restore(account, hostile)
        assert 'Could not be restored' in message, f'Unsafe names were not reported: {message}'
        stray = [p for p in instance.root.rglob('*') if p.name in ('escaped.txt', '.hidden.txt', 'sneaky.txt', 'abs.txt')]
        assert not stray, f'A file escaped its folder: {stray}'
        assert (folder / 'summary/chest_xray_report_2026-10-28.txt').read_bytes() == b'My own different file.', 'A file was overwritten.'
        assert 'different file with the same name' in message and 'Your current Chartit was kept' in message, message
        assert 'My own chart.' in account.client.get('/chart').text, 'The chart was replaced without asking.'
        message = restore(account, plain, replace_chart='1')
        assert 'Restored: Chartit' in message, message
        assert 'My own chart.' not in account.client.get('/chart').text
        saved = list(folder.glob('chart-before-restore-*.json'))
        assert len(saved) == 1 and 'My own chart.' in saved[0].read_text(), 'The replaced chart was not kept.'
        assert account.client.post('/settings/restore').status_code == 400, 'A restore started without a CSRF token.'
        for path in PHONE_PAGES:
            assert account.client.get(path, follow_redirects=True).status_code < 500, f'{path} fails after restoring.'
    report.run('restore: bad files change nothing, and existing data is kept', restore_safety)

    def restore_trackers():
        from apple_health_sample import build as build_apple
        from fitbit_sample import build as build_fitbit
        for module, key, build in (('Applehealth', 'apple_health', build_apple), ('Fitbit', 'fitbit', build_fitbit)):
            path = f'/modules/{module.lower()}?tab=import'
            sample = instance.root / f'{key}-restore.zip'
            build(sample, days=20, vary=True)
            with sample.open('rb') as handle:
                admin.post(path, data={'action': 'upload', 'routes': '1'}, files={'export': ('export.zip', handle, 'application/zip')}, page=path)
            deadline = time.monotonic() + 120
            while instance.query(f'SELECT state FROM {key}_import')[0][0] != 'ready':
                assert time.monotonic() < deadline, f'The {module} import did not finish.'
                time.sleep(1)
        content = take_backup(admin)
        original = unpacked(content)
        for name in ('Weight, blood pressure and glucose', 'IBS', 'Anxiety distress ratings', 'Anxiety GAD-7', 'Strep checks', 'Sore-throat diary',
                     'Immunizations and wellness', 'Apple Health by day', 'Apple Health workouts', 'Fitbit by day', 'Fitbit through the day', 'Fitbit sleep'):
            assert f'Trackers/{name}.csv' in original, f'The backup has no {name}.'
        fresh = new_account('synthetic-trackers')
        message = restore(fresh, content)
        assert message.startswith('Restored:') and 'tracker entries' in message, message
        same_backup(original, unpacked(take_backup(fresh)))
        again = restore(fresh, content)
        assert again.startswith('Nothing new to restore.') and 'data was kept' in again, again
        same_backup(original, unpacked(take_backup(fresh)))
        broken = [path for path in PHONE_PAGES if path.startswith('/modules/') and (
            page := fresh.client.get(path)).status_code != 200]
        assert not broken, f'Modules do not open after restoring: {broken}'
        assert 'Your current' not in fresh.client.get('/modules/applehealth').text and 'steps' in fresh.client.get('/modules/fitbit').text
        # Backups made before recommendations were included must still restore.
        import csv
        import zipfile
        name = 'Trackers/Immunizations and wellness.csv'
        rows = list(csv.DictReader(io.StringIO(zipfile.ZipFile(io.BytesIO(content)).read(name).decode('utf-8-sig'), newline='')))
        older = io.StringIO()
        writer = csv.DictWriter(older, [key for key in rows[0] if key != 'recommendation'], extrasaction='ignore')
        writer.writeheader()
        writer.writerows(rows)
        old = new_account('synthetic-older')
        message_old = restore(old, rebuilt(content, {name: older.getvalue().encode('utf-8-sig')}))
        assert message_old.startswith('Restored:'), f'An older backup was refused: {message_old}'
        kept = len(unpacked(take_backup(old))[name])
        assert kept == len(original[name]), f'An older backup restored {kept - 1} of {len(original[name]) - 1} Wellness entries.'
        return message
    report.run('modules: every tracker survives backup and restore', restore_trackers)

    def password_change():
        name, old, new = 'synthetic-three', 'synthetic-three-password', 'synthetic-three-changed'
        admin.post('/settings/accounts/new', data={'username': name, 'password': old, 'confirm_password': old})
        phone, laptop = Session(instance, name, old), Session(instance, name, old)
        phone.login()
        laptop.login()
        wrong = phone.post('/register', data={'username': name, 'current_password': 'nope', 'password': new})
        assert wrong.status_code == 400, f'A wrong current password was accepted ({wrong.status_code}).'
        assert phone.post('/register', data={'username': name, 'current_password': old, 'password': new}).status_code == 303
        assert laptop.client.get('/').status_code in (302, 303), 'Another device stayed signed in after a password change.'
        Session(instance, name, new).login()
        help_text = admin.client.get('/settings/accounts/new').text
        assert 'Capitalization matters' not in help_text, 'Create account says usernames are case sensitive, but they are not.'
    report.run('accounts: changing a password signs out other devices', password_change)

    def traversal():
        for path in ('/summary/..%2f..%2finstance%2fusers.db', '/summary/../instance/users.db',
                     '/folder/..%2f..%2finstance', '/summary/chart.json', '/%2e%2e/%2e%2e/etc/passwd',
                     '/summary/.upload-x', '/custom_static/../users.db'):
            response = admin.client.get(path)
            assert response.status_code in (400, 404), f'{path} returned {response.status_code}.'
    report.run('security: path traversal and private files return 404', traversal)

    def errors_in_log():
        log = instance.server_log()
        tracebacks = [block for block in log.split('\n[') if 'Traceback' in block]
        assert not tracebacks, f'{len(tracebacks)} server tracebacks:\n' + '\n'.join(t[-800:] for t in tracebacks[:3])
    report.run('server: no unhandled exceptions in the log', errors_in_log)

    if args.ui:
        phone_checks(instance, report, args)


def chromium_path():
    candidates = sorted(Path.home().glob('.cache/ms-playwright/chromium-*/chrome-linux*/chrome'),
                        key=lambda path: int(re.search(r'chromium-(\d+)', str(path)).group(1)), reverse=True)
    return str(candidates[0]) if candidates else None


def phone_checks(instance, report, args):
    """Run the layout, dark mode and large text checks in parallel browsers."""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        report.add('phone: layout checks', 'warn', 'Playwright is not installed (pip install -r requirements-dev.txt).')
        return
    shots = args.report_dir / 'phone'
    shots.mkdir(parents=True, exist_ok=True)
    pages = [*PHONE_PAGES, '/summary/lab_results_2026-11-03.pdf', '/summary/handwritten_symptom_log.jpg']
    if args.part != 'all':
        pages = [path for path in pages if path.startswith('/modules/') == (args.part == 'modules')]
    console = []

    def visit(task):
        with sync_playwright() as playwright:
            browse(playwright, *task)

    def browse(playwright, kind, pages):
        browser = playwright.chromium.launch(executable_path=chromium_path())
        context = browser.new_context(viewport={'width': 390, 'height': 844}, device_scale_factor=2,
                                      is_mobile=True, has_touch=True)
        page = context.new_page()
        page.on('console', lambda message: console.append(f'{page.url}: {message.text}')
                if message.type == 'error' else None)
        page.on('pageerror', lambda error: console.append(f'{page.url}: {error}'))
        page.goto(instance.base + '/login')
        page.fill('input[name=username]', 'ADMIN')
        page.fill('input[name=password]', PASSWORD)
        page.press('input[name=password]', 'Enter')
        page.wait_for_load_state('networkidle')
        for path in pages if kind == 'layout' else ():
            def layout(path=path):
                response = page.goto(instance.base + path)
                page.wait_for_load_state('networkidle')
                expected = 404 if 'does-not-exist' in path else 200
                assert response.status == expected, f'{path} returned {response.status}'
                metrics = page.evaluate('''() => {
                    const width = document.documentElement.clientWidth;
                    const wide = [...document.querySelectorAll('body *')].filter(e => {
                        const r = e.getBoundingClientRect(), s = getComputedStyle(e);
                        return r.width > 0 && r.right > width + 1 && s.position !== 'fixed' &&
                               !e.closest('[data-scroll-x], pre, table, .table-scroll');
                    }).slice(0, 4).map(e => e.tagName.toLowerCase() + (e.className ? '.' + String(e.className).split(' ')[0] : ''));
                    const small = [...document.querySelectorAll('a, button, input, select, textarea, summary')]
                        .filter(e => { const r = e.getBoundingClientRect(), s = getComputedStyle(e);
                                       return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' &&
                                              e.type !== 'hidden' && (r.height < 40 || r.width < 40) &&
                                              !['checkbox', 'radio'].includes(e.type) && !e.closest('p, li, td, .visually-hidden'); })
                        .slice(0, 6).map(e => `${e.tagName.toLowerCase()}:${(e.innerText || e.name || e.type || '').trim().slice(0, 24)}(${Math.round(e.getBoundingClientRect().width)}x${Math.round(e.getBoundingClientRect().height)})`);
                    const nav = document.querySelector('nav');
                    const tiny = [...document.querySelectorAll('input, select, textarea')]
                        .filter(e => !['hidden', 'checkbox', 'radio', 'file'].includes(e.type) && e.getBoundingClientRect().height > 0 &&
                                     parseFloat(getComputedStyle(e).fontSize) < 16).length;
                    return {overflow: document.documentElement.scrollWidth - width, wide, small,
                            nav: !!nav, tinyInputs: tiny};
                }''')
                name = re.sub(r'[^a-z0-9]+', '-', path.strip('/').casefold()) or 'home'
                page.screenshot(path=str(shots / f'{name}.png'), full_page=True)
                problems = []
                if metrics['overflow'] > 1:
                    problems.append(f'scrolls sideways by {metrics["overflow"]}px ({metrics["wide"]})')
                if not metrics['nav']:
                    problems.append('no navigation')
                assert not problems, '; '.join(problems)
                notes = []
                if metrics['small']:
                    notes.append(f'small tap targets {metrics["small"]}')
                if metrics['tinyInputs']:
                    notes.append(f'{metrics["tinyInputs"]} inputs under 16px font (iOS zooms on focus)')
                unlabelled = page.evaluate('''() => [...document.querySelectorAll('input, select, textarea')]
                    .filter(e => e.type !== 'hidden' && !e.labels?.length && !e.getAttribute('aria-label') && !e.getAttribute('aria-labelledby'))
                    .map(e => e.name || e.type)''')
                if unlabelled:
                    notes.append(f'inputs without a label {unlabelled}')
                if faint := page.evaluate(CONTRAST):
                    notes.append(f'low contrast {faint}')
                if notes:
                    raise Warning('; '.join(notes))
            report.run(f'phone: {path} fits a 390px screen', layout)

        def comfort(name):
            problems = []
            page.emulate_media(color_scheme='dark' if name == 'dark' else 'light')
            for path in pages:
                page.goto(instance.base + path)
                page.wait_for_load_state('networkidle')
                if name == 'large text':
                    page.add_style_tag(content='html { font-size: 150% !important; }')
                    extra = page.evaluate('document.documentElement.scrollWidth - document.documentElement.clientWidth')
                    if extra > 1:
                        wide = page.evaluate('''() => [...document.querySelectorAll('main *')].filter(e =>
                            e.getBoundingClientRect().right > document.documentElement.clientWidth + 1).slice(0, 4)
                            .map(e => e.tagName.toLowerCase() + '.' + (e.getAttribute('class') || ''))''')
                        problems.append(f'{path} scrolls sideways by {extra}px {wide}')
                elif faint := page.evaluate(CONTRAST):
                    problems.append(f'{path} {faint}')
                if path in ('/', '/ask', '/summary/', '/chart', '/settings', '/modules/measurements?kind=bp'):
                    slug = re.sub(r'[^a-z0-9]+', '-', path.strip('/').casefold()).strip('-') or 'home'
                    page.screenshot(path=str(shots / f'{name.replace(" ", "-")}-{slug}.png'), full_page=True)
            if problems:
                raise Warning('; '.join(problems))
            return f'{len(pages)} pages'
        if kind == 'dark':
            report.run('phone: dark mode text is readable', lambda: comfort('dark'))
        if kind == 'large text':
            report.run('phone: large text does not scroll sideways', lambda: comfort('large text'))

        def interactions():
            page.goto(instance.base + '/modules/immunization')
            page.select_option('[data-tracker-kind]', 'wellness')
            assert page.inner_text('[data-tracker-save]') == 'Save wellness report', 'The Wellness form did not switch type.'
            page.goto(instance.base + '/settings')
            page.click('details.advanced > summary')
            extra = page.evaluate('document.documentElement.scrollWidth - document.documentElement.clientWidth')
            page.screenshot(path=str(shots / 'settings-advanced.png'), full_page=True)
            assert extra <= 1, f'The open Advanced section scrolls sideways by {extra}px.'
        if kind == 'forms':
            report.run('phone: Wellness form and Advanced settings respond', interactions)
        browser.close()

    tasks = [('forms', [])] if args.part != 'records' else []
    for index in range(3):
        tasks += [('layout', pages[index::3]), ('dark', pages[index::3]), ('large text', pages[index::3])]
    with ThreadPoolExecutor(max_workers=5) as pool:
        for future in [pool.submit(visit, task) for task in tasks]:
            future.result()
    # A 404 page logs its own status; every other console message is a fault.
    console[:] = [line for line in console if 'does-not-exist' not in line]
    report.run('phone: no JavaScript errors', lambda: (_ for _ in ()).throw(AssertionError(console[:5]))
               if console else None)


def write_report(report, directory, started):
    counts = {status: sum(check['status'] == status for check in report.checks) for status in ('pass', 'warn', 'fail')}
    summary = {'started': started.isoformat(timespec='seconds'), 'finished': datetime.now().isoformat(timespec='seconds'),
               'counts': counts, 'checks': report.checks}
    (directory / 'report.json').write_text(json.dumps(summary, indent=2))
    lines = [f'# Darnahi end-to-end check, {started:%Y-%m-%d %H:%M}', '',
             f'**{counts["pass"]} passed, {counts["warn"]} warnings, {counts["fail"]} failed**', '']
    for status, title in (('fail', 'Failed'), ('warn', 'Warnings'), ('pass', 'Passed')):
        rows = [check for check in report.checks if check['status'] == status]
        if rows:
            lines += [f'## {title}', '']
            lines += [f'- **{check["name"]}** ({check["seconds"]}s)' +
                      (f'\n  ```\n  {check["detail"][:1200]}\n  ```' if check['detail'] and status != 'pass' else '')
                      for check in rows]
            lines.append('')
    (directory / 'report.md').write_text('\n'.join(lines))
    return counts


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--port', type=int, default=3101)
    parser.add_argument('--report-dir', type=Path)
    parser.add_argument('--analysis-timeout', type=int, default=900)
    parser.add_argument('--live-share', action='store_true', help='Also open a real one-use Gradio share link.')
    parser.add_argument('--no-ui', dest='ui', action='store_false', help='Skip the Playwright phone checks.')
    parser.add_argument('--part', choices=('all', 'records', 'modules'), default='all',
                        help='Run half the checks. Start both halves at once, on different --port values, to finish sooner.')
    parser.add_argument('--keep', action='store_true', help='Keep the temporary instance for debugging.')
    args = parser.parse_args()
    started = datetime.now()
    args.report_dir = (args.report_dir or ROOT / 'harnesses' / 'reports' / f'{started:%Y-%m-%d_%H%M}').resolve()
    args.report_dir.mkdir(parents=True, exist_ok=True)
    report = Report(args.part)
    instance = Instance(free_port(args.port), keep=args.keep)
    report.run('prompts: local model instructions stay under half a page', prompt_sizes)
    try:
        report.run('server: isolated instance starts', instance.start)
        if not report.failed():
            check_all(instance, report, args)
    finally:
        (args.report_dir / 'server.log').write_text(instance.server_log()[-200_000:])
        instance.stop()
        if args.keep:
            print(f'Kept the temporary instance at {instance.root}')
    counts = write_report(report, args.report_dir, started)
    print(f'\n{counts["pass"]} passed, {counts["warn"]} warnings, {counts["fail"]} failed. Report: {args.report_dir}')
    return 1 if counts['fail'] else 0


if __name__ == '__main__':
    sys.exit(main())

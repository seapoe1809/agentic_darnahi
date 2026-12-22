"""End-to-end check of Darnahi with synthetic records, on an isolated throwaway instance.

Starts the app with gunicorn (as the launcher does, so the analysis worker runs) on a private port with
its own temporary instance and record folders, never the real data/. It signs in, uploads the samples in
harnesses/samples (PDF, scanned PDF, C-CDA XML, FHIR JSON, handwritten photos, CSV, text, DICOM), waits
for local analysis, checks extraction, search, Ask answers and citations, notes, Chartit, encrypted
sharing, account isolation, path safety and the phone layout. Everything it created is deleted at the end.

    .venv/bin/python harnesses/e2e_check.py [--live-share] [--report-dir DIR] [--keep]

Exit status: 0 when every required check passes, 1 when any fails. Warnings (answer quality, optional
tools) do not fail the run. Writes report.json and report.md to the report directory.
"""
import argparse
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
               '/modules/fitbit?tab=trends', '/modules/fitbit?tab=import']


class Report:
    def __init__(self):
        self.checks = []

    def add(self, name, status, detail='', seconds=0.0):
        self.checks.append({'name': name, 'status': status, 'detail': str(detail)[:2000], 'seconds': round(seconds, 1)})
        print(f'[{status.upper():4}] {name}{" - " + str(detail)[:300] if detail else ""}', flush=True)

    def run(self, name, function, *, soft=False):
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
        answer, _ = ask('Do my records show a conflict between my allergies and any prescribed medication?')
        folded = answer.casefold()
        if not ('penicillin' in folded and 'amoxicillin' in folded):
            raise Warning(f'Penicillin allergy vs amoxicillin prescription not flagged: {answer[:500]!r}')
    report.run('insight: penicillin allergy vs amoxicillin prescription', ask_insight, soft=True)

    def ask_trend():
        answer, _ = ask('How did my blood pressure change in my records?')
        if not re.search(r'148|131|126', answer):
            raise Warning(f'Blood pressure trend answer lacks readings: {answer[:500]!r}')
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
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        report.add('phone: layout checks', 'warn', 'Playwright is not installed (pip install -r requirements-dev.txt).')
        return
    shots = args.report_dir / 'phone'
    shots.mkdir(parents=True, exist_ok=True)
    pages = [*PHONE_PAGES, '/summary/lab_results_2026-11-03.pdf', '/summary/handwritten_symptom_log.jpg']
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=chromium_path())
        context = browser.new_context(viewport={'width': 390, 'height': 844}, device_scale_factor=2,
                                      is_mobile=True, has_touch=True)
        page = context.new_page()
        console = []
        page.on('console', lambda message: console.append(f'{page.url}: {message.text}')
                if message.type == 'error' else None)
        page.on('pageerror', lambda error: console.append(f'{page.url}: {error}'))
        page.goto(instance.base + '/login')
        page.fill('input[name=username]', 'ADMIN')
        page.fill('input[name=password]', PASSWORD)
        page.press('input[name=password]', 'Enter')
        page.wait_for_load_state('networkidle')
        for path in pages:
            def layout(path=path):
                response = page.goto(instance.base + path)
                page.wait_for_load_state('networkidle')
                assert response.status == 200, f'{path} returned {response.status}'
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
                                              !['checkbox', 'radio'].includes(e.type) && !e.closest('p, li, td'); })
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
                if notes:
                    raise Warning('; '.join(notes))
            report.run(f'phone: {path} fits a 390px screen', layout)
        report.run('phone: no JavaScript errors', lambda: (_ for _ in ()).throw(AssertionError(console[:5]))
                   if console else None)
        browser.close()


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
    parser.add_argument('--keep', action='store_true', help='Keep the temporary instance for debugging.')
    args = parser.parse_args()
    started = datetime.now()
    args.report_dir = (args.report_dir or ROOT / 'harnesses' / 'reports' / f'{started:%Y-%m-%d_%H%M}').resolve()
    args.report_dir.mkdir(parents=True, exist_ok=True)
    report = Report()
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

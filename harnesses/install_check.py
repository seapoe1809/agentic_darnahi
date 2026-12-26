"""Run an installer the way a person would, then use the app it starts. Made for throwaway macOS and Windows machines.

    python harnesses/install_check.py [--expect-models] -- ./mac/install.sh --skip-models
    python harnesses/install_check.py -- powershell -ExecutionPolicy Bypass -File windows/install.ps1

It answers the installer's questions in a real terminal (first-time setup asks for the ADMIN password), waits for
http://localhost:3001, signs in, uploads a synthetic lab report through the virus scanner, opens every module,
downloads a backup, deletes the report and restores it. Never run it where Darnahi already holds data: it refuses to.
"""
import argparse
import io
import os
import re
import subprocess
import sys
import threading
import time
import zipfile
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
PASSWORD = 'Synthetic-install-2026'
BASE = 'http://localhost:3001'
SAMPLE = 'lab_results_2026-11-03.pdf'
MODULES = {'Immunization_Tracker': '/modules/immunization', 'Weight_Tracker': '/modules/measurements?kind=bp',
           'Ibs_Module': '/modules/ibs', 'Anxiety_Module': '/modules/anxiety', 'Strep_Module': '/modules/strep',
           'Applehealth': '/modules/applehealth?tab=import', 'Fitbit': '/modules/fitbit?tab=import'}


def start(command):
    """Start the installer in a terminal. Returns (read, write, exit_code)."""
    if os.name == 'nt':
        from winpty import PtyProcess
        process = PtyProcess.spawn(command, cwd=str(ROOT), dimensions=(40, 200))
        return lambda: process.read(4096), process.write, lambda: None if process.isalive() else process.exitstatus
    import pty
    pid, terminal = pty.fork()
    if pid == 0:
        os.chdir(ROOT)
        os.execvp(command[0], command)
    ended = []

    def code():
        if not ended:
            done, status = os.waitpid(pid, os.WNOHANG)
            if done:
                ended.append(os.waitstatus_to_exitcode(status))
        return ended[0] if ended else None
    return (lambda: os.read(terminal, 4096).decode(errors='replace')), (lambda text: os.write(terminal, text.encode())), code


def answer(read, write):
    """Print the installer's output and answer its prompts."""
    recent = ''
    while True:
        try:
            text = read()
        except (OSError, EOFError):
            return
        if not text:
            return
        print(text, end='', flush=True)
        recent = (recent + text)[-600:]
        for prompt, reply in (('Install the missing tools now? [y/N]', 'y'), ('Choose the ADMIN password (12+ characters):', PASSWORD),
                              ('Confirm the ADMIN password:', PASSWORD)):
            if prompt in recent:
                recent = recent.split(prompt)[-1]
                write(reply + ('\r\n' if os.name == 'nt' else '\n'))


def step(name, passed, detail=''):
    print(f'[{"PASS" if passed else "FAIL"}] {name}' + (f' - {detail}' if detail else ''), flush=True)
    if not passed:
        raise SystemExit(1)


def use_app(expect_models):
    client = httpx.Client(base_url=BASE, timeout=180)

    def token(page):
        return re.search(r'name="csrf_token"[^>]*value="([^"]+)"', client.get(page).text).group(1)

    def post(path, page=None, files=None, **data):
        return client.post(path, data={'csrf_token': token(page or path), **data}, files=files)

    step('sign in', post('/login', username='ADMIN', password=PASSWORD).status_code == 303)
    for module, page in MODULES.items():
        post('/execute_script', f'/install?app_name_file={module}', module=module)
        step(f'module {module}', client.get(page).status_code == 200)
    for page in ('/', '/ask', '/summary/', '/chart?edit=1', '/notes/new', '/share', '/settings', '/specialties', '/settings/connection-qr'):
        step(f'page {page}', client.get(page).status_code == 200)
    contents = (ROOT / 'harnesses/samples' / SAMPLE).read_bytes()
    deadline = time.monotonic() + 420  # The first download of virus definitions can still be running.
    while (sent := post('/upload', Type='HL_File', files=[('File', (SAMPLE, contents))])).status_code == 503:
        if time.monotonic() > deadline:
            break
        time.sleep(10)
    step('upload passes the virus scanner', sent.status_code == 303, re.sub(r'<[^>]+>|\s+', ' ', sent.text)[-300:] if sent.status_code != 303 else '')
    virus = 'X5O!P%@AP[4\\PZX54(P^)7CC)7}$' + 'EICAR-STANDARD-ANTIVIRUS-TEST-FILE!$H+H*'
    blocked = post('/upload', Type='HL_File', files=[('File', ('eicar.txt', virus.encode()))])
    step('virus test file is blocked', blocked.status_code == 400 and 'malware' in blocked.text, str(blocked.status_code))
    found = False
    for _ in range(60):
        if found := SAMPLE in client.get('/summary/?search=hemoglobin').text:
            break
        time.sleep(2)
    step('text is read from the PDF and searchable', found)
    if expect_models:
        reply = post('/ask', message='In one sentence, what does the blood test ferritin measure?')
        page = client.get('/ask').text
        step('Darnabot answers with the local model', reply.status_code == 303 and re.search('iron', page, re.I) is not None)
    saved = post('/settings/backup', '/settings')
    names = zipfile.ZipFile(io.BytesIO(saved.content)).namelist() if saved.status_code == 200 else []
    step('backup holds the record', f'Records/{SAMPLE}' in names, str(saved.status_code))
    post(f'/summary/{SAMPLE}/delete', f'/summary/{SAMPLE}')
    step('deleted record is gone', client.get(f'/summary/{SAMPLE}').status_code == 404)
    post('/settings/restore', '/settings', files=[('backup', ('backup.zip', saved.content))])
    message = re.findall(r'<p class="notice" role="status">([^<]+)', client.get('/settings').text)
    back = client.get(f'/summary/{SAMPLE}?download=1')
    step('backup restores the deleted record', back.status_code == 200 and back.content == contents, ' '.join(message))


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--expect-models', action='store_true', help='Also ask Darnabot a question.')
    parser.add_argument('--timeout', type=int, default=2400)
    parser.add_argument('command', nargs='+')
    args = parser.parse_args()
    if (ROOT / 'data' / 'instance' / 'users.db').exists():
        sys.exit('This copy of Darnahi already holds data. Use a fresh checkout on a throwaway machine.')
    try:
        httpx.get(BASE + '/login', timeout=3)
    except httpx.HTTPError:
        pass
    else:
        sys.exit('Something is already running on port 3001.')
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')  # Windows consoles cannot print every progress symbol.
    os.environ.setdefault('BUILDKIT_PROGRESS', 'plain')
    read, write, code = start(args.command)
    reader = threading.Thread(target=answer, args=(read, write), daemon=True)
    reader.start()
    deadline = time.monotonic() + args.timeout
    while True:
        try:
            if httpx.get(BASE + '/login', timeout=5).status_code == 200:
                break
        except httpx.HTTPError:
            pass
        if (ended := code()) not in (None, 0):
            reader.join(5)
            step('installer finishes', False, f'exit code {ended}')
        if time.monotonic() > deadline:
            step('app answers on port 3001', False, 'timed out')
        time.sleep(2)
    print()
    step('installer starts the app on port 3001', True)
    use_app(args.expect_models)
    print('All install checks passed.')


if __name__ == '__main__':
    main()

"""Check Darnabot against the installed Ollama service using synthetic data."""
import argparse
import json
import os
import re
import secrets
import sys
import tempfile
from html import unescape
from io import BytesIO
from pathlib import Path


MEASUREMENT = '37.2 °C at 08:00'


def assert_measurement(text):
    assert all(value in text for value in ('37.2', '°C', '08:00')), (
        'Ollama changed or omitted the synthetic measurement, unit, or time.'
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', type=Path, nargs='?', default=Path(__file__).resolve().parents[1])
    args = parser.parse_args()
    source = args.source.resolve()
    sys.path.insert(0, str(source))
    with tempfile.TemporaryDirectory(prefix='darnahi-ollama-check-') as temporary:
        root = Path(temporary)
        os.environ.update(
            DARNAHI_INSTANCE_PATH=str(root / 'instance'),
            DARNAHI_RECORD_ROOT=str(root / 'records'),
            DARNAHI_HTTPS='0',
        )
        from darna import (
            AnalysisJob, AssistantReply, AssistantSource, PersonalNote, RecordAnalysis, RecordVectors, User,
            app, bcrypt, db, queue_missing_vectors, run_analysis_job,
        )
        from local_assistant import selected_model

        app.config.update(TESTING=True)

        password = secrets.token_urlsafe(32)
        with app.app_context():
            db.create_all()
            user = User(username='Synthetic', password=bcrypt.generate_password_hash(password).decode())
            db.session.add(user)
            db.session.commit()
            summary = Path(user.get_paths()['summary_dir'])
            assert not summary.exists() and RecordAnalysis.query.count() == 0

        with app.test_client() as client:
            client.get('/login')
            with client.session_transaction() as session:
                token = session['csrf']
            assert client.post('/login', data={
                'username': 'Synthetic', 'password': password, 'csrf_token': token,
            }).status_code == 303, 'Synthetic sign-in failed.'
            client.get('/ask')
            with client.session_transaction() as session:
                token = session['csrf']
            def post(path, data):
                return client.post(path, data={**data, 'csrf_token': token})

            def ask(question):
                result = post('/ask', {'action': 'save', 'message': question})
                assert result.status_code == 303, 'Darnabot did not accept the synthetic question.'
                with client.session_transaction() as session:
                    status = ' '.join(message for _, message in session.get('_flashes', []))
                assert not status, status
                with app.app_context():
                    reply = AssistantReply.query.order_by(AssistantReply.turn_id.desc()).first()
                    assert reply is not None, 'Darnabot saved no reply.'
                    turn_id, answer = reply.turn_id, reply.response
                assert answer in unescape(client.get('/ask').get_data(as_text=True)), 'Darnabot did not display its reply.'
                return turn_id, answer

            _, response = ask('What is the result of two plus two? Answer in one short sentence.')
            assert re.search(r'\b(?:4|four)\b', response, re.IGNORECASE)
            print(f'PASS live Darnabot question and displayed reply using {selected_model()}', flush=True)

            record_question = 'What was my recorded ferritin result?'
            _, response = ask(record_question)
            assert response.startswith('No matching excerpts'), 'An empty library returned record context.'
            print('PASS live Darnabot starts with zero uploaded or indexed records', flush=True)

            condition = 'Fictional history marker'
            medication = 'Synthetic medication blue'
            summary.mkdir(parents=True)
            (summary / 'chart.json').write_text(json.dumps({'items': [
                {'linkId': '/conditions', 'items': [
                    {'questionCode': 'condition', 'value': {'text': condition}},
                ]},
                {'linkId': '/medications', 'items': [
                    {'questionCode': 'med_name', 'value': {'text': medication}},
                    {'questionCode': 'med_strength', 'value': {'text': '12 synthetic units'}},
                ]},
            ]}))
            note = {
                'title': 'Synthetic diary', 'date': '2025-02-12', 'category': 'general',
                'body': f'I recorded {MEASUREMENT}. I did not record any other measurements.',
                'include_chart': '1',
            }
            result = post('/notes/new', {**note, 'action': 'draft'})
            assert result.status_code == 200, 'Ollama did not draft the note.'
            match = re.search(r'<textarea name="draft"[^>]*>(.*?)</textarea>', result.get_data(as_text=True), re.DOTALL)
            assert match, 'No draft review field was rendered.'
            draft = unescape(match.group(1)).strip()
            assert_measurement(draft)
            for fact in ('From Chartit', condition, medication, '12 synthetic units'):
                assert fact in draft, f'Missing Chartit detail in draft: {fact}'
            with app.app_context():
                assert PersonalNote.query.count() == 0, 'Generating the draft wrote a note before approval.'
            reviewed = draft + '\nReviewed synthetic draft.'
            result = post('/notes/new', {**note, 'action': 'use-draft', 'draft': reviewed})
            assert result.status_code == 200 and 'Reviewed synthetic draft.' in result.get_data(as_text=True)
            assert post('/notes/new', {**note, 'action': 'save', 'body': reviewed}).status_code == 303
            with app.app_context():
                assert PersonalNote.query.one().body == reviewed
            print('PASS live Ollama draft preserves the note and includes Chartit history and medications', flush=True)

            filename = 'Fictional-follow-up.txt'
            ferritin = 20 + secrets.randbelow(180)
            contents = f'Fictional follow-up on 2025-02-12. Recorded ferritin result: {ferritin} ng/mL.'.encode()
            result = post('/upload', {'Type': 'HL_File', 'File': (BytesIO(contents), filename)})
            if result.status_code != 303:
                alert = re.search(r'role="alert">(.*?)</p>', result.get_data(as_text=True))
                raise AssertionError(unescape(alert.group(1)) if alert else 'Synthetic record upload failed.')
            print('PASS live upload scanner accepted the clean fictional record', flush=True)
            client.get(result.location)  # Consume the upload confirmation before asking.
            with app.app_context():
                assert run_analysis_job(), 'Synthetic record was not queued for analysis.'
                job = AnalysisJob.query.filter_by(filename=filename).one()
                assert job.state == 'ready', job.message or 'Live Ollama tagging did not complete.'
            turn_id, response = ask(record_question)
            plain_response = response.replace('*', '').replace('`', '')
            assert re.search(rf'\b{ferritin}\s*ng/mL\b', plain_response, re.IGNORECASE), (
                'Darnabot omitted or changed the new upload’s generated result or unit.'
            )
            assert '[1]' in response and not response.startswith('Matching excerpts'), 'The live answer did not cite the record.'
            with app.app_context():
                source = AssistantSource.query.filter_by(turn_id=turn_id).one()
                assert source.filename == filename and RecordAnalysis.query.count() == 1
            print('PASS live RAG answers a natural question using only the newly uploaded record', flush=True)

            (summary / 'Fictional-temperature.txt').write_text(
                'Temperature rose to 39 °C at 08:00. Elevated body temperature with chills and sweating.')
            (summary / 'Fictional-vision.txt').write_text(
                'Routine eye exam. Corrective lenses. Vision prescription unchanged.')
            with app.app_context():
                user = User.query.filter_by(username='Synthetic').one()
                assert queue_missing_vectors(user.id, summary) == 2
                assert run_analysis_job() and run_analysis_job()
                assert AnalysisJob.query.filter_by(state='ready').count() == 3
                assert RecordVectors.query.count() == 3
            _, response = ask('Search my records for fever')
            assert '39 °C' in response
            print('PASS existing file backfill and semantic retrieval without a shared keyword', flush=True)


if __name__ == '__main__':
    main()

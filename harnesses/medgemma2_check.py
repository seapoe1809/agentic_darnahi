"""Exercise installed MedGemma 2 and EmbeddingGemma 2 with fictional inputs."""
import base64
import io
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pymupdf
from PIL import Image

from local_assistant import answer_question, compact_conversation, draft_note, embed_texts, tag_document
from record_intelligence import extract_record


def main():
    from tempfile import TemporaryDirectory

    text = 'Fictional physical therapy report for a shoulder mobility evaluation. Visit date 2025-02-12.'
    tags = tag_document([text])
    assert 'Date: 2025-02-12' in tags and any(tag.startswith('Summary: ') for tag in tags), tags
    assert any(tag.startswith('Type: ') for tag in tags), tags
    embeddings = embed_texts([text])
    assert len(embeddings) == 1 and len(embeddings[0]) >= 16
    print('PASS document date, type, summary, tags, and vector embedding', flush=True)

    note = draft_note('Ankle pain', '2026-12-09', 'General',
                      'Fictional example: twisted ankle stepping off a curb yesterday. Mild swelling. Can walk.')
    assert all(section in note for section in ('Subjective', 'Objective', 'Assessment', 'Plan', 'For information only'))
    print('PASS SOAP assessment and plan', flush=True)

    memory = compact_conversation('', [{'question': 'The fictional visit code is RX-310. Please remember it.'}])
    assert 'RX-310' in memory
    assert 'RX-310' in answer_question('What visit code did I give?', context={'memory': memory})
    print('PASS compacted memory and follow-up', flush=True)

    with TemporaryDirectory(prefix='darnahi-model-check-') as directory:
        source = Path(directory) / 'synthetic.pdf'
        with pymupdf.open() as document:
            document.new_page().insert_text((35, 50), 'The fictional visit code is TL-524.')
            document.save(source)
        chunks, _ = extract_record(source)
    answer = answer_question('What code is in the attachment?',
                             context={'attachment': {'name': source.name, 'excerpts': chunks}})
    assert 'TL-524' in answer, answer
    print('PASS PDF extraction and grounded answer', flush=True)

    with io.BytesIO() as buffer:
        Image.new('RGB', (180, 180), 'red').save(buffer, format='JPEG')
        image = base64.b64encode(buffer.getvalue()).decode()
    answer = answer_question('What color fills this picture?',
                             context={'attachment': {'name': 'synthetic.jpg', 'excerpts': []}}, image=image)
    assert 'red' in answer.lower(), answer
    print('PASS MedGemma image understanding', flush=True)


if __name__ == '__main__':
    main()

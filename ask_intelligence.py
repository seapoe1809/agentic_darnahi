"""Prepare local Ask attachments within the chat model's context budget."""
import base64
import io
import tempfile
from pathlib import Path

from PIL import Image, ImageOps, UnidentifiedImageError

from record_intelligence import AnalysisUnavailable, extract_record, search_terms, terms
from records import MAX_FILE_BYTES, scan_uploads


ASK_IMAGE_TYPES = {'.png', '.jpg', '.jpeg', '.webp'}
ATTACHMENT_REFERENCE = r'\b(?:attach(?:ed|ment)|image|photo|picture|scan|pdf|this (?:file|document|report))\b'


def read_attachment(upload, scanner, ocr):
    name = Path(upload.filename).name[:255]
    suffix = Path(upload.filename).suffix.casefold()
    if suffix not in ASK_IMAGE_TYPES | {'.pdf'}:
        raise ValueError('Attach a PDF, JPEG, PNG, or WebP file.')
    with tempfile.TemporaryDirectory(prefix='darnahi-ask-') as workspace:
        source = Path(workspace) / ('attachment' + suffix)
        with source.open('wb') as target:
            data = upload.stream.read(MAX_FILE_BYTES + 1)
            if not data or len(data) > MAX_FILE_BYTES:
                raise ValueError('Choose a nonempty attachment of 25 MB or less.')
            target.write(data)
        scan_uploads(scanner, [source])

        image_data = None
        if suffix in ASK_IMAGE_TYPES:
            try:
                with Image.open(source, formats=['JPEG', 'PNG', 'WEBP']) as image:
                    if image.width * image.height > 30_000_000:
                        raise ValueError('Choose an image under 30 megapixels.')
                    image = ImageOps.exif_transpose(image)
                    image.thumbnail((1024, 1024))
                    with io.BytesIO() as buffer:
                        image.convert('RGB').save(buffer, format='JPEG', quality=85)
                        image_data = base64.b64encode(buffer.getvalue()).decode()
            except (UnidentifiedImageError, Image.DecompressionBombError, OSError) as issue:
                raise ValueError('Open the image to check that it is a valid JPEG, PNG, or WebP.') from issue
        try:
            chunks, _ = extract_record(source, ocr)
        except AnalysisUnavailable:
            if image_data is None:
                raise
            chunks = []
        return name, chunks, image_data


def attachment_context(name, chunks, question):
    words = search_terms(question)
    scored = sorted(chunks, key=lambda chunk: -len(words.intersection(terms(chunk['text']))))
    excerpts = []
    seen = set()
    budget = 2200
    for chunk in scored:
        key = chunk['page'], chunk['text']
        if key in seen:
            continue
        text = chunk['text'][:min(budget, 730)]
        excerpts.append({'page': chunk['page'], 'text': text})
        seen.add(key)
        budget -= len(text)
        if budget < 200 or len(excerpts) >= 3:
            break
    return {'name': name, 'excerpts': excerpts}

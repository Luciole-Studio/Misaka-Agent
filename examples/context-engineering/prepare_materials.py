"""Derive model-readable pages from the retained original sources; run with the materials directory."""

import argparse
import csv
import json
import os
import re
import subprocess
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from xml.etree import ElementTree

from lxml import html


def clean(value):
    return ' '.join(value.split())


def read_html(path):
    raw = path.read_bytes()
    for encoding in ('utf-8-sig', 'gb18030'):
        try:
            return html.fromstring(raw.decode(encoding))
        except UnicodeDecodeError:
            continue
    raise ValueError(f'Cannot decode {path}')


def extract_html(path, kind):
    doc = read_html(path)
    for element in doc.xpath('//style | //script | //*[contains(concat(" ", normalize-space(@class), " "), " mw-editsection ")]'):
        element.drop_tree()
    if kind == 'wiki':
        body, = doc.xpath('//*[contains(@class,"mw-content-ltr") and contains(@class,"mw-parser-output")]')
        blocks = body.xpath('./p | ./blockquote//p | ./blockquote[not(.//p)] | '
                            './div[contains(@class,"mw-heading")]/*[self::h2 or self::h3 or self::h4]')
        lines = [clean(element.text_content()) for element in blocks]
    elif kind == 'elysee':
        body, = [element for element in doc.xpath('//*[contains(@class,"ck-styled")]')
                 if 'Article 17' in element.text_content()]
        lines = [clean(p.text_content()) for p in body.xpath('.//p | .//h2 | .//h3')]
    else:
        candidates = doc.xpath('//*[@id="UCAP-CONTENT" or @id="txtSize"] | //*[contains(@class,"TRS_Editor")] | //*[contains(@class,"moe-detail-box")] | '
                               '//*[contains(@class,"TRS_UEDITOR")] | //*[@id="content_body"] | '
                               '//*[contains(@class,"pages_content") or contains(@class,"content-area") or contains(@class,"TRS_PreAppend")]')
        if not candidates:
            raise ValueError(f'No article body in {path}')
        body = candidates[0]
        lines = []
        for part in body.xpath('.//p[not(ancestor::table)] | .//tr[not(.//tr)] | .//h1 | .//h2 | .//h3'):
            if part.tag == 'tr':
                lines.append(' | '.join(clean(i.text_content()) for i in part.xpath('./td | ./th')))
            else:
                lines.append(clean(part.text_content()))
        if len(''.join(lines)) < 200:
            lines = [clean(i) for i in body.itertext()]
    lines = [line for line in lines if line]
    if len(''.join(lines)) < 200:
        raise ValueError(f'Empty article body in {path}')
    path.with_suffix('.txt').write_text('\n\n'.join(lines) + '\n', encoding='utf-8')


def extract_government_snapshot(path):
    item = json.loads(path.read_text(encoding='utf-8'))
    content = item['raw_content']
    if path.name == 'policy-2015.source.json':
        title = '# 国务院关于进一步完善城乡义务教育'
        signature = '2015年11月25日'
        start = content.index(title)
        stop = content.index(signature, start) + len(signature)
        content = content[start:stop]
    content = re.sub(r'^# ', '', content.replace('**', '').replace('\\[', '['), flags=re.MULTILINE)
    content = re.sub(r'[\t ]+\n', '\n', content).strip()
    path.with_name(path.name.removesuffix('.source.json') + '.txt').write_text(content + '\n', encoding='utf-8')


def extract_pdf(path):
    result = subprocess.run(['pdftotext', '-layout', '-enc', 'UTF-8', str(path), '-'],
                            capture_output=True, check=True)
    pages = result.stdout.decode('utf-8-sig').replace('\r\n', '\n').replace('\r', '').split('\f')
    if pages and not pages[-1].strip():
        pages.pop()
    if sum(len(p.strip()) for p in pages) < 200:
        raise ValueError(f'No usable text layer in {path}')
    text = '\n\n'.join(f'[PDF page {i}]\n{p.strip()}' for i, p in enumerate(pages, 1))
    path.with_suffix('.txt').write_text(text + '\n', encoding='utf-8')


def extract_newspaper(path):
    """Keep the catalog's block and line ordering; retain its raw ALTO and page facsimile separately."""
    record = json.loads(path.with_suffix('.json').read_text(encoding='utf-8'))
    blocks = ElementTree.parse(path).findall('.//{*}TextBlock')
    title = record['item']['title']
    lines = [title, 'Chronicling America · Image 1 · digitized page OCR', record['resource']['url']]
    for n, block in enumerate(blocks, 1):
        source_lines = []
        for line in block.findall('./{*}TextLine'):
            words = [word.attrib['CONTENT'] for word in line.findall('./{*}String') if 'CONTENT' in word.attrib]
            if words:
                source_lines.append(' '.join(words))
        if source_lines:
            lines.extend(['', f'[OCR block {n}, page 1]', *source_lines])
    if len(lines) < 20:
        raise ValueError(f'No usable OCR lines in {path}')
    path.with_suffix('.txt').write_text('\n'.join(lines) + '\n', encoding='utf-8')


def extract_ocr_pdf(path, staging):
    """The old W5224 PDF embeds mirrored OCR. Read its correctly oriented scanned pages."""
    staging.mkdir(parents=True, exist_ok=True)
    metadata = subprocess.check_output(['pdfinfo', str(path)], text=True, encoding='utf-8', errors='replace')
    total = int(re.search(r'^Pages:\s*(\d+)', metadata, re.MULTILINE)[1])

    def one(page):
        output = staging / f'page-{page:03d}.txt'
        if output.exists():
            return output.read_text(encoding='utf-8')
        raster = subprocess.check_output(['pdftoppm', '-f', str(page), '-l', str(page), '-r', '190',
                                          '-gray', '-singlefile', '-png', str(path)])
        if not raster.startswith(b'\x89PNG'):
            raise ValueError(f'Unable to render {path.name} p{page}')
        proc = subprocess.run(['tesseract', 'stdin', 'stdout', '-l', 'eng', '--psm', '3'], input=raster,
                              env={**os.environ, 'OMP_THREAD_LIMIT':'1'}, capture_output=True, check=True)
        page_text = proc.stdout.decode('utf-8').replace('\r', '').strip()
        output.write_text(page_text, encoding='utf-8')
        return page_text

    with ThreadPoolExecutor(max_workers=3) as pool:
        pages = list(pool.map(one, range(1, total + 1)))
    if 'payroll' not in pages[1].lower() or 'references' not in ' '.join(pages).lower():
        raise ValueError('OCR failed front/body validation')
    path.with_suffix('.txt').write_text('\n\n'.join(f'[PDF page {n}; OCR]\n{t}'
                                          for n, t in enumerate(pages, 1)) + '\n', encoding='utf-8')


def unpack_card(root):
    with zipfile.ZipFile(root / 'njmin.zip') as archive:
        for name in ('public.dat', 'codebook', 'read.me'):
            data = archive.read(name)
            if name == 'public.dat':
                (root / name).write_bytes(data)
            else:
                (root / (name + '.txt')).write_text(data.decode('cp437').replace('\r\n', '\n'), encoding='utf-8')
    codebook = (root / 'codebook.txt').read_text(encoding='utf-8')
    fields = [(key, int(lo) - 1, int(hi)) for key, lo, hi in
              re.findall(r'^([A-Z][A-Z0-9_]*)\s+(\d+)\s+(\d+)\s+\d+\.\d+', codebook, re.MULTILINE)]
    if len(fields) != 46:
        raise ValueError(f'Expected 46 data fields, found {len(fields)}')
    with (root / 'public-table.txt').open('w', encoding='utf-8', newline='') as out:
        writer = csv.writer(out, delimiter='\t', lineterminator='\n')
        writer.writerow([key for key, _, _ in fields])
        for row in (root / 'public.dat').read_text(encoding='ascii').splitlines():
            if row.strip():
                writer.writerow([row[lo:hi].strip() for _, lo, hi in fields])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    parser.add_argument('ids', nargs='*', help='Two-digit task identifiers; omit to derive all available inputs')
    args = parser.parse_args()
    for folder in sorted(args.root.iterdir()):
        if not folder.is_dir() or args.ids and folder.name not in args.ids:
            continue
        if folder.name in {'01', '02', '03', '06', '07'}:
            kind = {'01':'wiki', '02':'wiki', '03':'elysee'}.get(folder.name, 'gov')
            for path in sorted(folder.glob('*.html')):
                if path.name in {'ibsen.html', 'policy-2015-host-mirror.html'}:
                    continue
                extract_html(path, kind)
        for path in sorted(folder.glob('*.source.json')):
            extract_government_snapshot(path)
        if folder.name == '04':
            for path in sorted(folder.glob('*.xml')):
                extract_newspaper(path)
        if folder.name == '05':
            for name in ('cox', 'vivian'):
                extract_pdf(folder / (name + '.pdf'))
        if folder.name == '09':
            for name in ('card-krueger-1994', 'card-krueger-2000'):
                extract_pdf(folder / (name + '.pdf'))
            if (folder / 'neumark-wascher-w5224.pdf').exists():
                extract_ocr_pdf(folder / 'neumark-wascher-w5224.pdf', args.root.parent / 'acquisition' / 'ocr-w5224')
        if folder.name == '08' and (folder / 'njmin.zip').is_file():
            unpack_card(folder)


if __name__ == '__main__':
    main()

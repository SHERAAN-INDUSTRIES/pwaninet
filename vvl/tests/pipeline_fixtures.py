"""Small redistributable fixture generators for VVL pipeline tests.

Every fixture is generated in-memory at test time — nothing binary is
committed. Sizes are deliberately tiny.
"""

import io


def pdf_bytes(*, text=True, pages=1, table=False) -> bytes:
    """Born-digital PDF via reportlab platypus."""
    from reportlab.lib.pagesizes import letter
    from reportlab.lib.units import inch
    from reportlab.platypus import (Paragraph, SimpleDocTemplate, Spacer,
                                    Table, TableStyle)
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.lib import colors

    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=letter)
    styles = getSampleStyleSheet()
    story = []
    for i in range(pages):
        story.append(Paragraph(f'Chapter {i + 1}: Introduction',
                               styles['Heading1']))
        if text:
            story.append(Paragraph(
                'This is a paragraph of born-digital text for pipeline '
                'testing. It contains enough characters to exceed the '
                'OCR threshold comfortably on every page.', styles['BodyText']))
            story.append(Paragraph(
                'Second paragraph with more selectable text content.',
                styles['BodyText']))
        if table and i == 0:
            t = Table([['Name', 'Value'], ['alpha', '1'], ['beta', '2']],
                      colWidths=[2 * inch, 2 * inch])
            t.setStyle(TableStyle([
                ('GRID', (0, 0), (-1, -1), 0.5, colors.black),
                ('BACKGROUND', (0, 0), (-1, 0), colors.lightgrey),
            ]))
            story.append(Spacer(1, 12))
            story.append(t)
        story.append(Spacer(1, 24))
    doc.build(story)
    return buf.getvalue()


def image_only_pdf_bytes(text='HELLO VVL 123') -> bytes:
    """PDF whose only content is a raster image (no text layer)."""
    import pymupdf
    from PIL import Image, ImageDraw

    img = Image.new('RGB', (800, 200), 'white')
    d = ImageDraw.Draw(img)
    d.text((40, 80), text, fill='black')
    png = io.BytesIO()
    img.save(png, format='PNG')

    doc = pymupdf.open()
    page = doc.new_page(width=400, height=200)
    page.insert_image(page.rect, stream=png.getvalue())
    out = io.BytesIO()
    doc.save(out)
    doc.close()
    return out.getvalue()


def png_bytes(text='SCAN ME 42') -> bytes:
    from PIL import Image, ImageDraw
    img = Image.new('RGB', (700, 180), 'white')
    d = ImageDraw.Draw(img)
    d.text((30, 70), text, fill='black')
    buf = io.BytesIO()
    img.save(buf, format='PNG')
    return buf.getvalue()


def docx_bytes() -> bytes:
    import docx
    doc = docx.Document()
    doc.core_properties.title = 'Fixture Docx'
    doc.core_properties.author = 'Test Author'
    doc.add_heading('Docx Heading One', level=1)
    doc.add_paragraph('A paragraph inside the docx fixture document.')
    doc.add_heading('Subsection', level=2)
    doc.add_paragraph('More body text for the second section.')
    t = doc.add_table(rows=2, cols=2)
    t.cell(0, 0).text = 'H1'
    t.cell(0, 1).text = 'H2'
    t.cell(1, 0).text = 'a'
    t.cell(1, 1).text = 'b'
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def pptx_bytes() -> bytes:
    from pptx import Presentation
    from pptx.util import Inches, Pt
    prs = Presentation()
    prs.core_properties.title = 'Fixture Deck'
    slide = prs.slides.add_slide(prs.slide_layouts[1])  # title + body
    slide.shapes.title.text = 'Slide Title'
    slide.placeholders[1].text = 'Bullet one\nBullet two'
    slide2 = prs.slides.add_slide(prs.slide_layouts[1])
    slide2.shapes.title.text = 'Second Slide'
    slide2.placeholders[1].text = 'Content slide text'
    buf = io.BytesIO()
    prs.save(buf)
    return buf.getvalue()


def xlsx_bytes() -> bytes:
    import openpyxl
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = 'Data'
    ws.append(['Name', 'Score'])
    ws.append(['alice', 10])
    ws.append(['bob', 20])
    ws2 = wb.create_sheet('Notes')
    ws2.append(['note'])
    ws2.append(['hello'])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def txt_bytes() -> bytes:
    return (b'Plain text fixture.\n\nSecond paragraph here.\n'
            b'Third paragraph with enough text to matter.\n')


def html_bytes() -> bytes:
    return (b'<html><head><title>Fixture Page</title></head><body>'
            b'<h1>Main Heading</h1><p>First paragraph of html.</p>'
            b'<h2>Sub Heading</h2><p>Second paragraph text.</p>'
            b'<table><tr><th>A</th><th>B</th></tr>'
            b'<tr><td>1</td><td>2</td></tr></table>'
            b'<ul><li>item one</li><li>item two</li></ul>'
            b'</body></html>')


def csv_bytes() -> bytes:
    return b'name,score\nalice,10\nbob,20\ncarol,30\n'


def corrupt_bytes() -> bytes:
    return b'%PDF-1.4\nthis is not a real pdf body \x00\x01\x02 truncated'


def exe_bytes() -> bytes:
    return b'MZ\x90\x00' + b'\x00' * 200

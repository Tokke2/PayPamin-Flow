"""Owned, company-local vector logos for printable ledger headers.

Never links to the selected source file or touches supplier logo mappings.
SVGs are validated before atomic replacement; external resources are forbidden.
"""
from __future__ import annotations

from io import BytesIO
import math
import os
from pathlib import Path
import re
import tempfile
from xml.etree import ElementTree as ET

from i18n import _
from quiet_faults import report_fault

MAX_SVG_BYTES = 5 * 1024 * 1024


def logo_path(svg_dir):
    root = Path(svg_dir)
    folder = root / 'company-profile'
    target = folder / 'ledger-logo.svg'
    if any(path.is_symlink() for path in (root, folder, target)):
        raise ValueError(_('Företagslogotypen får inte vara en symbolisk länk.'))
    return target


def configured_logo(svg_dir):
    target = logo_path(svg_dir)
    return target if target.exists() else None


def _validated(data):
    if len(data) > MAX_SVG_BYTES:
        raise ValueError(_('SVG-filen är för stor (högst 5 MB).'))
    try:
        text = data.decode('utf-8-sig')
        if '\x00' in text or '<!DOCTYPE' in text.upper() or '<!ENTITY' in text.upper():
            raise ValueError(_('SVG får inte innehålla DTD eller entitetsdeklarationer.'))
        root = ET.fromstring(text)
    except (UnicodeError, ET.ParseError) as exc:
        raise ValueError(_('Filen är ingen giltig UTF-8-kodad SVG.')) from exc
    if root.tag not in ('svg','{http://www.w3.org/2000/svg}svg'):
        raise ValueError(_('Filen är ingen giltig SVG.'))
    forbidden = {'script','foreignobject','image','feimage','iframe','object','embed','audio','video'}
    elements = list(root.iter())
    if len(elements) > 20000:
        raise ValueError(_('SVG-filen innehåller för många objekt.'))
    def check_css(value):
        if '\\' in value or '@' in value:
            raise ValueError(_('SVG-logotypen måste vara lokal vektorgrafik utan skript, bilder eller externa resurser.'))
        for url in re.findall(r'url\s*\((.*?)\)',value,re.I):
            if not re.fullmatch(r"[\s'\"]*#[\w.:-]+[\s'\"]*",url):
                raise ValueError(_('SVG-logotypen måste vara lokal vektorgrafik utan skript, bilder eller externa resurser.'))
    for element in elements:
        tag = element.tag.rsplit('}',1)[-1].lower()
        if tag in forbidden:
            raise ValueError(_('SVG-logotypen måste vara lokal vektorgrafik utan skript, bilder eller externa resurser.'))
        if tag=='style':check_css(''.join(element.itertext()))
        for key,value in element.attrib.items():
            attribute = key.rsplit('}',1)[-1].lower()
            # Reject CSS escape tricks and imports, not just obvious http URLs.
            if attribute.startswith('on') or attribute=='base' or '\\' in value or '@' in value or (attribute in ('href','src') and not value.startswith('#')):
                raise ValueError(_('SVG-logotypen måste vara lokal vektorgrafik utan skript, bilder eller externa resurser.'))
            check_css(value)
    sanitized = ET.tostring(root,encoding='utf-8')
    from svglib.svglib import svg2rlg
    drawing = svg2rlg(BytesIO(sanitized))
    if drawing is None or not drawing.contents or not all(math.isfinite(float(v)) and 0 < float(v) <= 10_000_000 for v in (drawing.width,drawing.height)):
        raise ValueError(_('SVG-logotypen saknar giltig grafik eller storlek.'))
    # Catch unsupported drawing/font errors before replacing a working logo.
    from reportlab.graphics import renderPDF
    renderPDF.drawToString(drawing)
    return sanitized,drawing


def read_drawing(path):
    path = Path(path)
    if path.is_symlink() or path.suffix.lower() != '.svg':
        raise ValueError(_('Välj en SVG-fil för företagslogotypen.'))
    with path.open('rb') as handle:
        data = handle.read(MAX_SVG_BYTES+1)
    return _validated(data)[1]


def set_logo(svg_dir, source):
    source = Path(source)
    if source.suffix.lower() != '.svg' or source.is_symlink():
        raise ValueError(_('Välj en SVG-fil för företagslogotypen.'))
    with source.open('rb') as handle:
        data = handle.read(MAX_SVG_BYTES+1)
    sanitized,_drawing = _validated(data)
    target = logo_path(svg_dir)
    target.parent.mkdir(parents=True,exist_ok=True)
    descriptor,name = tempfile.mkstemp(prefix='.ledger-logo-',suffix='.svg',dir=target.parent)
    temporary = Path(name)
    try:
        with os.fdopen(descriptor,'wb') as handle:
            handle.write(sanitized);handle.flush();os.fsync(handle.fileno())
        os.replace(temporary,target)
    finally:
        try:temporary.unlink(missing_ok=True)
        except OSError:report_fault()
    return target


def remove_logo(svg_dir):
    logo_path(svg_dir).unlink(missing_ok=True)

"""Copy today's technical/activity records plus every still-unresolved error."""
from datetime import datetime
from pathlib import Path
import re

from error_log import _record_start, _timestamp
from i18n import _

ACTIVE_LOG_NAMES = ('app.log', 'activity.log', 'errors.log')
_DAILY_FILE = re.compile(r'^(?:legacy-(?:\d+-)?)?(?:app|activity)\.log(?:\.\d+)?$')


def _read_log(path):
    if path.is_symlink():
        raise OSError(_('Loggfilen får inte vara en symbolisk länk: {name}', name=path.name))
    try:
        data = path.read_bytes()
    except FileNotFoundError:
        return None
    try:
        return data.decode('utf-8')
    except UnicodeDecodeError:
        return _('(Ogiltiga UTF-8-tecken visas som ersättningstecken.)') + '\n' + data.decode('utf-8', errors='replace')


def _today_records(text, path, day):
    # Preserve complete multiline records (including tracebacks and CRLF).
    # Legacy un-timestamped preambles use the file's local modification date.
    include = datetime.fromtimestamp(path.stat().st_mtime).date() == day
    selected = []
    for line in text.splitlines(keepends=True):
        start = _record_start(line)
        if start is not None:
            stamp = _timestamp(start[1])
            include = stamp is not None and stamp.astimezone().date() == day
        if include:
            selected.append(line)
    return ''.join(selected)


def diagnostic_log_text(log_dir, *, version, commit='', today=None):
    """Build everything before changing the clipboard; never resolve/delete errors."""
    root = Path(log_dir)
    day = today or datetime.now().astimezone().date()
    if root.is_symlink():
        raise OSError(_('Loggfilen får inte vara en symbolisk länk: {name}', name=root.name))
    parts = [
        f'PayPamin Flow {version}',
        _('Build: {commit}', commit=commit or _('okänd')),
        _('Kopierat: {time}', time=datetime.now().astimezone().isoformat(timespec='seconds')),
        _('Dagens loggar ({date}), inklusive roterade delar, samt alla kvarvarande olösta fel oavsett datum. Äldre vanlig logghistorik och arkiverade åtgärdade fel ingår inte.', date=day.isoformat()),
        _('Text utan tidsstämpel avgränsas efter filens lokala ändringsdatum. Innehållet förkortas inte.'),
        _('Loggar kan innehålla kunduppgifter. Granska texten innan du delar den.'),
    ]
    paths = [root/name for name in ACTIVE_LOG_NAMES[:2]]
    if root.is_dir():
        paths += sorted(p for p in root.iterdir() if _DAILY_FILE.fullmatch(p.name) and p not in paths)
    archive = root/'arkiv'
    dated = archive/day.isoformat()
    if archive.is_symlink() or dated.is_symlink():
        raise OSError(_('Loggfilen får inte vara en symbolisk länk: {name}', name='arkiv'))
    if dated.is_dir():
        paths += sorted(p for p in dated.iterdir() if _DAILY_FILE.fullmatch(p.name))
    paths.append(root/'errors.log')
    for path in paths:
        text = _read_log(path)
        if text is None:
            text = _('(Loggfilen har inte skapats ännu.)')
        elif path.name != 'errors.log':
            text = _today_records(text, path, day) or _('(Inga poster från idag.)')
        label = path.relative_to(root).as_posix()
        if path.name == 'errors.log':
            label += ' — ' + _('Alla kvarvarande olösta fel, oavsett datum')
        parts.append('\n' + '=' * 72 + f'\n{label}\n' + '=' * 72 + '\n' + text)
    return '\n'.join(parts)

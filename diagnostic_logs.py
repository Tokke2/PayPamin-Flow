"""Build a local, unabridged clipboard report from the three active logs."""
from datetime import datetime
from pathlib import Path

from i18n import _

ACTIVE_LOG_NAMES = ('app.log', 'activity.log', 'errors.log')


def diagnostic_log_text(log_dir, *, version, commit=''):
    """Read everything before touching the clipboard; propagate unreadable files."""
    root = Path(log_dir)
    parts = [
        f'PayPamin Flow {version}',
        _('Build: {commit}', commit=commit or _('okänd')),
        _('Kopierat: {time}', time=datetime.now().astimezone().isoformat(timespec='seconds')),
        _('Tre aktiva loggar. Loggarkivet ingår inte. Innehållet är inte förkortat.'),
        _('Loggar kan innehålla kunduppgifter. Granska texten innan du delar den.'),
    ]
    for name in ACTIVE_LOG_NAMES:
        path = root / name
        if path.is_symlink():
            raise OSError(_('Loggfilen får inte vara en symbolisk länk: {name}', name=name))
        try:
            data = path.read_bytes()
        except FileNotFoundError:
            text = _('(Loggfilen har inte skapats ännu.)')
        else:
            try:
                text = data.decode('utf-8')
            except UnicodeDecodeError:
                text = _('(Ogiltiga UTF-8-tecken visas som ersättningstecken.)') + '\n' + data.decode('utf-8', errors='replace')
        parts.append('\n' + '=' * 72 + f'\n{name}\n' + '=' * 72 + '\n' + text)
    return '\n'.join(parts)

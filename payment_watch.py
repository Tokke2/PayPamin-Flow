"""Local twice-daily payment scanning; no timers, GUI or ledger writes here."""
from datetime import datetime, time, timedelta
from pathlib import Path

SCAN_HOURS = (8, 20)
CLOCK_WATCHDOG_MS = 15 * 60 * 1000


def is_payment_filename(path):
    path = Path(path)
    return path.suffix.casefold() == '.pdf' and path.name.casefold().startswith('transaktioner')


def payment_pdfs(folder):
    """Only top-level, regular, non-symlink Transaktioner*.pdf files."""
    folder = Path(folder)
    if folder.is_symlink() or not folder.is_dir():
        raise OSError('Payment folder is missing or is a symbolic link')
    return sorted(p for p in folder.iterdir() if is_payment_filename(p) and not p.is_symlink() and p.is_file())


def latest_slot(now=None):
    """Newest local 08:00/20:00 slot; all missed slots coalesce into one."""
    now = datetime.now() if now is None else now
    if now.hour >= 20:
        day, hour = now.date(), 20
    elif now.hour >= 8:
        day, hour = now.date(), 8
    else:
        day, hour = now.date()-timedelta(days=1), 20
    return f'{day.isoformat()}T{hour:02d}:00'


def due_slot(last_slot, now=None):
    slot = latest_slot(now)
    # Lexical local-clock keys also avoid reruns after DST/clock rollback.
    return slot if not last_slot or str(last_slot) < slot else None


def next_scan_delay_ms(now=None):
    """Use real timestamp deltas across 23/25-hour local DST days."""
    now = datetime.now() if now is None else now
    for hour in SCAN_HOURS:
        target = datetime.combine(now.date(), time(hour), tzinfo=now.tzinfo)
        if target > now:
            break
    else:
        target = datetime.combine(now.date()+timedelta(days=1), time(SCAN_HOURS[0]), tzinfo=now.tzinfo)
    return max(1, round((target.timestamp()-now.timestamp())*1000))


class ReadHistory:
    """Skip unchanged confirmed reads automatically, not cancels or failures.

    Content hashes deduplicate renamed/copied files. A changed template/example
    revision invalidates this read cache. No payment records are booked here.
    """
    def __init__(self, connect):
        self.connect = connect
        with connect() as db:
            db.execute('''CREATE TABLE IF NOT EXISTS payment_read_history (
                digest TEXT NOT NULL, revision TEXT NOT NULL, PRIMARY KEY(digest,revision))''')

    def seen(self, digest, revision):
        with self.connect() as db:
            return db.execute('SELECT 1 FROM payment_read_history WHERE digest=? AND revision=?', (digest,revision)).fetchone() is not None

    def mark_read(self, digest, revision):
        with self.connect() as db:
            db.execute('INSERT OR IGNORE INTO payment_read_history VALUES(?,?)', (digest,revision))
            db.execute('''DELETE FROM payment_read_history WHERE rowid NOT IN
                (SELECT rowid FROM payment_read_history ORDER BY rowid DESC LIMIT 10000)''')

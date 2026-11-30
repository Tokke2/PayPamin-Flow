"""Verified recovery must never clear unrelated or newer incidents."""
import queue
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import error_log
from error_log import (
    capture_error_retry, list_unresolved_errors, recoverable_error_message,
    refresh_error_log, resolve_verified_retry,
)
from test_database import load_headless_app
from update_checker import ReleaseInfo


class VerifiedRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.source = self.root / 'app.log'

    def failure(self, operation, second=0):
        message = recoverable_error_message(operation, 'synthetic failure')
        with self.source.open('a', encoding='utf-8') as handle:
            handle.write(f'2026-11-25 12:00:{second:02d},000 ERROR {message}\n')

    def test_success_resolves_only_snapshot_and_preserves_source(self):
        self.failure('fetch')
        self.failure('install', 1)
        original = self.source.read_bytes()
        snapshot = capture_error_retry(self.root, 'fetch')
        self.assertEqual(len(snapshot.fingerprints), 1)
        result = resolve_verified_retry(self.root, snapshot)
        self.assertEqual(result.resolved_count, 1)
        self.assertIn('synthetic failure', result.archive_path.read_text())
        self.assertEqual(len(list_unresolved_errors(self.root)), 1)
        self.assertEqual(self.source.read_bytes(), original)
        self.assertEqual(resolve_verified_retry(self.root, snapshot).resolved_count, 0)

    def test_later_failure_of_same_operation_is_not_cleared(self):
        self.failure('fetch')
        snapshot = capture_error_retry(self.root, 'fetch')
        self.failure('fetch', 2)
        refresh_error_log(self.root)
        result = resolve_verified_retry(self.root, snapshot)
        self.assertEqual(result.resolved_count, 1)
        remaining = list_unresolved_errors(self.root)
        self.assertEqual(len(remaining), 1)
        self.assertIn('12:00:02', remaining[0].text)

    def test_unverified_or_failed_retry_does_not_resolve_anything(self):
        self.failure('fetch')
        capture_error_retry(self.root, 'fetch')
        self.failure('fetch', 2)
        self.assertEqual(len(list_unresolved_errors(self.root)), 2)

    def test_scope_survives_restart_and_source_archiving(self):
        self.failure('fetch')
        refresh_error_log(self.root)
        self.source.unlink()
        snapshot = capture_error_retry(self.root, 'fetch')
        self.assertEqual(len(snapshot.fingerprints), 1)
        self.assertEqual(resolve_verified_retry(self.root, snapshot).resolved_count, 1)
        self.assertEqual(refresh_error_log(self.root).error_count, 0)

    def test_nested_or_unstructured_tag_does_not_prove_scope(self):
        tag = recoverable_error_message('fetch', 'nested text')
        self.source.write_text(
            f'2026-11-25 12:00:00,000 ERROR Unrelated failure containing {tag}\n'
            f'Traceback: {tag}\n', encoding='utf-8',
        )
        self.assertEqual(capture_error_retry(self.root, 'fetch').fingerprints, ())
        self.assertEqual(refresh_error_log(self.root).error_count, 1)

    def test_invalid_operation_key_is_rejected(self):
        with self.assertRaises(ValueError):
            capture_error_retry(self.root, '  ')
        with self.assertRaises(TypeError):
            resolve_verified_retry(self.root, ('not-a-snapshot',))

    def test_resolution_write_failure_leaves_error_active(self):
        self.failure('fetch')
        snapshot = capture_error_retry(self.root, 'fetch')
        with patch.object(error_log, '_atomic_write', side_effect=OSError('full disk')):
            with self.assertRaises(OSError):
                resolve_verified_retry(self.root, snapshot)
        self.assertEqual(refresh_error_log(self.root).error_count, 1)


class ImmediateThread:
    def __init__(self, target, daemon):
        self.target = target
    def start(self):
        self.target()


class UpdateRecoveryIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.app = load_headless_app(Path(self.temporary.name))
        self.addCleanup(self.cleanup)
        self.fake = SimpleNamespace(
            _update_check_running=False, _update_install_running=False,
            _available_update=None, _set_update_check_busy=Mock(), after=Mock(),
        )

    def cleanup(self):
        for handler in self.app.logger.handlers[:]:
            self.app.logger.removeHandler(handler)
            handler.close()
        self.temporary.cleanup()

    def fail_fetch(self):
        results = queue.Queue()
        results.put(('error', False, RuntimeError('synthetic offline')))
        self.app.ReminderApp._poll_update_check(self.fake, results)
        self.assertEqual(refresh_error_log(self.app.LOG_DIR).error_count, 1)

    def test_fetch_failure_is_active_and_successful_fetch_resolves_it(self):
        self.fail_fetch()
        release = ReleaseInfo('0.7.12', 'v0.7.12', 'https://github.com/Tokke2/PayPamin-Flow/releases')
        with patch.object(self.app.threading, 'Thread', ImmediateThread), patch.object(
            self.app, 'fetch_latest_release', return_value=release,
        ), patch.object(self.app, 'evaluate_release', return_value=release):
            self.app.ReminderApp.check_for_updates(self.fake, manual=False)
        self.assertEqual(refresh_error_log(self.app.LOG_DIR).error_count, 0)
        self.assertTrue(list((self.app.LOG_DIR / 'arkiv' / 'resolved').glob('*/*.log')))

    def test_another_failed_fetch_does_not_mark_previous_failure_resolved(self):
        self.fail_fetch()
        with patch.object(self.app.threading, 'Thread', ImmediateThread), patch.object(
            self.app, 'fetch_latest_release', side_effect=OSError('still offline'),
        ):
            self.app.ReminderApp.check_for_updates(self.fake, manual=False)
        self.assertEqual(refresh_error_log(self.app.LOG_DIR).error_count, 1)

    def test_content_comparison_failure_is_not_cleared_by_fetch_recovery(self):
        self.fail_fetch()
        self.app.logger.error('Unrelated content comparison failure')
        release = ReleaseInfo('0.7.12', 'v0.7.12', 'https://github.com/Tokke2/PayPamin-Flow/releases')
        with patch.object(self.app.threading, 'Thread', ImmediateThread), patch.object(
            self.app, 'fetch_latest_release', return_value=release,
        ), patch.object(self.app, 'evaluate_release', side_effect=ValueError('comparison failed')):
            self.app.ReminderApp.check_for_updates(self.fake, manual=False)
        remaining = list_unresolved_errors(self.app.LOG_DIR)
        self.assertEqual(len(remaining), 2)
        self.assertFalse(any('Recoverable operation failed' in item.text for item in remaining))

    def test_diagnostic_failure_does_not_block_successful_fetch(self):
        release = ReleaseInfo('0.7.12', 'v0.7.12', 'https://github.com/Tokke2/PayPamin-Flow/releases')
        with patch.object(self.app.threading, 'Thread', ImmediateThread), patch.object(
            self.app, 'capture_error_retry', side_effect=OSError('diagnostic disk unavailable'),
        ), patch.object(self.app, 'fetch_latest_release', return_value=release) as fetch, patch.object(
            self.app, 'evaluate_release', return_value=release,
        ):
            self.app.ReminderApp.check_for_updates(self.fake, manual=False)
        fetch.assert_called_once_with()
        self.fake.after.assert_called_once()

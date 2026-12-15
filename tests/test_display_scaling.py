import ast
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from test_database import load_headless_app


class RecordingStyle:
    """Record ttk style options the way the real Style object accepts them."""

    def __init__(self):
        self.configurations = {}
        self.maps = {}

    def configure(self, name, **options):
        self.configurations.setdefault(name, {}).update(options)

    def map(self, name, **options):
        self.maps.setdefault(name, {}).update(options)

    def options(self, name):
        return self.configurations[name]


class FakeFont:
    def __init__(self, size=10):
        self.options = {"size": size, "family": "Test Sans"}

    def cget(self, key):
        return self.options[key]

    def configure(self, **options):
        self.options.update(options)


class FakeFontModule:
    def __init__(self):
        self.fonts = {name: FakeFont() for name in ("TkDefaultFont", "TkTextFont", "TkMenuFont")}

    def nametofont(self, name):
        return self.fonts.setdefault(name, FakeFont())


class DisplayScaleTests(unittest.TestCase):
    """The UI must scale once, from the real display DPI, and never twice."""

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.app = load_headless_app(Path(self.temporary.name))
        self.addCleanup(self.temporary.cleanup)

    def scale_for(self, dpi):
        fake = SimpleNamespace(winfo_fpixels=Mock(return_value=dpi))
        return self.app.ReminderApp._display_scale(fake)

    def test_96_dpi_is_the_design_grid(self):
        self.assertEqual(self.scale_for(96), 1.0)

    def test_windows_scaling_levels_map_to_physical_pixel_factors(self):
        for dpi, expected in ((120, 1.25), (144, 1.5), (168, 1.75), (192, 2.0)):
            with self.subTest(dpi=dpi):
                self.assertEqual(self.scale_for(dpi), expected)

    def test_unmeasurable_or_absurd_dpi_falls_back_to_one(self):
        for dpi in (0, -1, "wide"):
            with self.subTest(dpi=dpi):
                self.assertEqual(self.scale_for(dpi), 1.0)
        fake = SimpleNamespace(winfo_fpixels=Mock(side_effect=RuntimeError("no display")))
        self.assertEqual(self.app.ReminderApp._display_scale(fake), 1.0)
        self.assertEqual(self.scale_for(960), 4.0)

    def test_pixel_helper_scales_design_pixels_by_display_and_text_zoom(self):
        fake = SimpleNamespace(dpi_scale=2.0, ui_font_scale=1.5)
        self.assertEqual(self.app.ReminderApp._px(fake, 40), 120)
        fake = SimpleNamespace(dpi_scale=1.25, ui_font_scale=0.8)
        self.assertEqual(self.app.ReminderApp._px(fake, 40), 40)
        fake = SimpleNamespace()
        self.assertEqual(self.app.ReminderApp._px(fake, 40), 40)
        self.assertEqual(self.app.ReminderApp._px(fake, 0), 1)

    def test_style_apply_receives_the_display_scale_but_points_do_not(self):
        style = RecordingStyle()
        accessible = self.app.AccessibleStyle(style, FakeFontModule(), "Test Sans")
        accessible.apply(1.0, pixel_scale=1.5)
        # A pixel metric follows the display: 12x8 px * 1.5.
        self.assertEqual(style.options("TButton")["padding"], (18, 12))
        # A point size does not: Tk already applies the screen DPI to points.
        self.assertEqual(style.options("TLabel")["font"], ("Test Sans", 10))
        accessible.apply(1.5, pixel_scale=1.0)
        self.assertEqual(style.options("TLabel")["font"], ("Test Sans", 15))


class _FakeFunction:
    """A Win32 entry point that can return a value or raise like ctypes does."""

    def __init__(self, result=None, error=None):
        self.result = result
        self.error = error
        self.calls = []
        self.argtypes = None
        self.restype = None

    def __call__(self, *arguments):
        self.calls.append(arguments)
        if self.error is not None:
            raise self.error
        return self.result


class _FakeCtypes:
    c_void_p = staticmethod(lambda value: ("void_p", value))
    c_bool = bool

    def __init__(self, version_two, per_monitor, system):
        self.windll = SimpleNamespace(
            user32=SimpleNamespace(
                SetProcessDpiAwarenessContext=version_two,
                SetProcessDPIAware=system,
            ),
            shcore=SimpleNamespace(SetProcessDpiAwareness=per_monitor),
        )


class WindowsDpiAwarenessTests(unittest.TestCase):
    """A DPI-unaware process is bitmap-stretched by Windows, which is soft.

    The three Windows APIs are tried in order, and a failure in one of them
    must never stop the next from running: that exact failure left the window
    blurred on a 125 % display.
    """

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.app = load_headless_app(Path(self.temporary.name))
        self.addCleanup(self.temporary.cleanup)

    def windows_platform(self):
        return patch.object(self.app.sys, "platform", "win32")

    def test_a_raising_first_api_still_tries_the_next_one(self):
        version_two = _FakeFunction(error=RuntimeError("bad signature"))
        per_monitor = _FakeFunction(result=0)
        system = _FakeFunction(result=1)
        with self.windows_platform():
            result = self.app.configure_windows_dpi_awareness(
                _FakeCtypes(version_two, per_monitor, system)
            )
        self.assertTrue(result)
        self.assertEqual(len(version_two.calls), 1)
        self.assertEqual(len(per_monitor.calls), 1)
        self.assertEqual(system.calls, [])

    def test_every_api_is_tried_until_one_succeeds(self):
        version_two = _FakeFunction(result=False)
        per_monitor = _FakeFunction(result=1)  # non-zero means "access denied"
        system = _FakeFunction(result=1)
        with self.windows_platform():
            result = self.app.configure_windows_dpi_awareness(
                _FakeCtypes(version_two, per_monitor, system)
            )
        self.assertTrue(result)
        self.assertEqual([len(f.calls) for f in (version_two, per_monitor, system)], [1, 1, 1])

    def test_a_platform_without_the_dpi_apis_reports_failure_instead_of_raising(self):
        failing = _FakeFunction(error=AttributeError("no such function"))
        with self.windows_platform():
            result = self.app.configure_windows_dpi_awareness(
                _FakeCtypes(failing, failing, failing)
            )
        self.assertFalse(result)

    def test_other_platforms_are_left_alone(self):
        unused = _FakeFunction(result=1)
        with patch.object(self.app.sys, "platform", "linux"):
            self.assertFalse(
                self.app.configure_windows_dpi_awareness(_FakeCtypes(unused, unused, unused))
            )
        self.assertEqual(unused.calls, [])

    def test_awareness_is_set_before_the_window_exists(self):
        source = (Path(__file__).resolve().parents[1] / "paypamin_flow.py").read_text(encoding="utf-8")
        body = source.split("def main():", 1)[1]
        self.assertLess(
            body.index("configure_windows_dpi_awareness()"),
            body.index("ReminderApp()"),
        )


class UiLivenessTests(unittest.TestCase):
    """Background work must stop cleanly when the window is closing."""

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.app = load_headless_app(Path(self.temporary.name))
        self.addCleanup(self.temporary.cleanup)

    def test_plain_objects_count_as_alive_so_logic_stays_testable(self):
        self.assertTrue(self.app.ui_is_alive(SimpleNamespace()))

    def test_destroyed_window_is_dead(self):
        self.assertFalse(self.app.ui_is_alive(SimpleNamespace(winfo_exists=lambda: 0)))
        self.assertFalse(self.app.ui_is_alive(SimpleNamespace(winfo_exists=Mock(side_effect=RuntimeError))))

    def test_quitting_application_is_dead_even_before_the_widget_goes(self):
        fake = SimpleNamespace(winfo_exists=lambda: 1, _quitting=True)
        self.assertFalse(self.app.ui_is_alive(fake))

    def test_refresh_skips_a_destroyed_window_instead_of_raising(self):
        class Tree:
            def get_children(self):
                raise AssertionError("a destroyed tree must not be touched")

        fake = SimpleNamespace(winfo_exists=lambda: 0, tree=Tree())
        self.app.ReminderApp.refresh(fake)

    def test_import_scan_is_skipped_when_the_window_is_closing(self):
        fake = SimpleNamespace(winfo_exists=lambda: 0, _import_scan_running=False)
        self.app.ReminderApp.scan_import_folder(fake)
        self.assertFalse(fake._import_scan_running)

    def test_scheduled_scan_stops_rescheduling_after_the_window_closed(self):
        fake = SimpleNamespace(
            winfo_exists=lambda: 0, _quitting=False, _python_addons_ready=False,
            _import_scan_running=False, after=Mock(),
        )
        self.app.ReminderApp._run_scheduled_import_scan(fake)
        fake.after.assert_not_called()


class QuitConfirmationTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.app = load_headless_app(Path(self.temporary.name))
        self.addCleanup(self.temporary.cleanup)

    def test_declining_the_question_keeps_the_app_running(self):
        fake = SimpleNamespace(quit_app=Mock())
        with patch.object(self.app.messagebox, "askyesno", create=True, return_value=False) as ask:
            self.app.ReminderApp.confirm_quit(fake)
        self.assertTrue(ask.called)
        fake.quit_app.assert_not_called()

    def test_confirming_the_question_quits_completely(self):
        fake = SimpleNamespace(quit_app=Mock())
        with patch.object(self.app.messagebox, "askyesno", create=True, return_value=True):
            self.app.ReminderApp.confirm_quit(fake)
        fake.quit_app.assert_called_once_with()

    def test_footer_defaults_follow_the_saved_settings_and_never_drift(self):
        fake = SimpleNamespace()
        values = {"p1_days": "7", "p2_days": "9", "p3_days": "11"}
        with patch.object(self.app, "setting", side_effect=values.get):
            text = self.app.ReminderApp._defaults_summary_text(fake)
        self.assertIn("+7 bankdagar", text)
        self.assertIn("+9 bankdagar", text)
        self.assertIn("+11 bankdagar", text)
        # The footer states the selected fee model, not a stale sentence.
        self.assertIn(self.app.money(self.app.REMINDER_FEE_CAP), text)
        self.assertIn(self.app.money(self.app.LATE_PAYMENT_COMPENSATION), text)
        # The footer states no interest at all.
        self.assertNotIn("ränta", text.casefold())
        self.assertNotIn("interest", text.casefold())
        self.assertNotIn("%", text)
        with patch.object(self.app, "setting", return_value=""):
            fallback = self.app.ReminderApp._defaults_summary_text(fake)
        self.assertIn("+5 bankdagar", fallback)

    def test_the_foot_bar_shows_both_hide_and_quit(self):
        source = (Path(__file__).resolve().parents[1] / "paypamin_flow.py").read_text(encoding="utf-8")
        self.assertIn("self.confirm_quit", source)
        self.assertIn("self.hide_to_tray", source)
        self.assertIn("Avsluta helt", source)
        # Two rows: the defaults summary must never be squeezed by the buttons.
        self.assertIn("_footer_summary=summary", source)


if __name__ == "__main__":
    unittest.main()


class FooterSummaryWrappingTests(unittest.TestCase):
    def test_empty_tk_wraplength_is_never_parsed_and_same_width_is_not_reconfigured(self):
        source = Path(__file__).resolve().parents[1] / 'paypamin_flow.py'
        tree = ast.parse(source.read_text(encoding='utf-8'))
        callback = next(node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef) and node.name == 'wrap_summary')
        summary = Mock()
        summary.cget.return_value = ''  # Tk 9's default, not int-compatible.
        fault = Mock()
        env = dict(summary=summary, summary_wrap={'width': None}, report_fault=fault,
                   tk=SimpleNamespace(TclError=RuntimeError))
        exec(compile(ast.Module(body=[callback], type_ignores=[]), 'footer_wrap', 'exec'), env)
        for width in (800, 800, 100, 100):
            env['wrap_summary'](SimpleNamespace(width=width))
        self.assertEqual([c.kwargs for c in summary.configure.call_args_list], [{'wraplength': 796}, {'wraplength': 240}])
        summary.cget.assert_not_called()
        fault.assert_not_called()

    def test_failed_tk_wrap_is_reported_and_can_retry(self):
        source = Path(__file__).resolve().parents[1] / 'paypamin_flow.py'
        tree = ast.parse(source.read_text(encoding='utf-8'))
        callback = next(node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef) and node.name == 'wrap_summary')
        summary = Mock()
        summary.configure.side_effect = [RuntimeError('destroyed'), None]
        fault = Mock()
        env = dict(summary=summary, summary_wrap={'width': None}, report_fault=fault,
                   tk=SimpleNamespace(TclError=RuntimeError))
        exec(compile(ast.Module(body=[callback], type_ignores=[]), 'footer_wrap', 'exec'), env)
        env['wrap_summary'](SimpleNamespace(width=800))
        env['wrap_summary'](SimpleNamespace(width=800))
        fault.assert_called_once()
        self.assertEqual(summary.configure.call_count, 2)

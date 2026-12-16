"""Whitespace must not cost reachability, callbacks or repeated geometry work."""
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from accessibility import ResponsiveActions, action_rows, layout_spacing, bind_context_menu_keys


class LayoutSpacingTests(unittest.TestCase):
    def test_context_menu_key_binding_never_uses_windows_app_keysym_elsewhere(self):
        for platform in ('linux', 'darwin', 'win32'):
            widget=Mock();callback=Mock()
            bind_context_menu_keys(widget,callback,platform)
            expected=['<Shift-F10>', '<App>'] if platform=='win32' else ['<Shift-F10>']
            self.assertEqual([call.args[0] for call in widget.bind.call_args_list],expected)
            self.assertTrue(all(call.args[1] is callback for call in widget.bind.call_args_list))

    def test_large_work_area_has_more_breathing_room_than_laptop(self):
        roomy = layout_spacing(1920, 1080)
        compact = layout_spacing(1280, 720)
        self.assertFalse(roomy.compact)
        self.assertTrue(compact.compact)
        for metric in ('page', 'section', 'gap', 'row'):
            self.assertGreater(getattr(roomy, metric), getattr(compact, metric))

    def test_narrow_screen_and_text_zoom_select_compact_spacing(self):
        self.assertTrue(layout_spacing(900, 1080).compact)
        self.assertTrue(layout_spacing(1920, 1080, 1.5).compact)

    def test_physical_hidpi_scales_the_same_logical_layout_once(self):
        one = layout_spacing(1920, 1080)
        two = layout_spacing(3840, 2160, 2)
        self.assertEqual(one.compact, two.compact)
        for metric in ('page', 'section', 'gap', 'row'):
            self.assertEqual(getattr(two, metric), getattr(one, metric) * 2)

    def test_toolbar_partition_has_no_cross_row_width_inflation(self):
        self.assertEqual(action_rows((330, 90, 90, 330), 440, gap=10), ((0, 1), (2, 3)))
        # One shared grid would give both columns a 330px minimum (670px).
        for row in action_rows((330, 90, 90, 330), 440, gap=10):
            self.assertLessEqual(sum((330, 90, 90, 330)[i] for i in row) + 10 * (len(row)-1), 440)

    def test_exact_fit_does_not_need_a_trailing_gap(self):
        self.assertEqual(action_rows((100, 100), 210, gap=10), ((0, 1),))
        self.assertEqual(action_rows((100, 100), 209, gap=10), ((0,), (1,)))

    def test_empty_or_tiny_space_never_loses_an_action(self):
        self.assertEqual(action_rows((), 0), ())
        self.assertEqual(action_rows((300, 100, 60), 1), ((0,), (1,), (2,)))


class Widget:
    def __init__(self, master=None, width=100, height=36):
        self.master = master; self.width = width; self.height = height
        self.grids = []; self.removed = 0; self.bindings = {}; self.columns = {}
        self.command = Mock()
        self.lift = Mock()

    def grid(self, **kwargs):
        self.grids.append(kwargs)

    def grid_remove(self):
        self.removed += 1

    def grid_columnconfigure(self, column, **kwargs):
        self.columns[column] = kwargs

    def bind(self, sequence, callback, **kwargs):
        self.bindings[sequence] = callback

    def winfo_width(self):
        return self.width

    def winfo_reqwidth(self):
        return self.width

    def winfo_reqheight(self):
        return self.height


class ResponsiveActionsTests(unittest.TestCase):
    def build(self, width=440):
        bar = Widget(width=width)
        buttons = [Widget(bar, width=w) for w in (330, 90, 90, 330)]
        controller = ResponsiveActions(bar, buttons, Widget, gap=10)
        return bar, buttons, controller

    def test_each_row_has_its_own_geometry_container(self):
        bar, buttons, controller = self.build()
        self.assertEqual(len(controller.hosts), 2)
        self.assertIs(buttons[0].grids[-1]['in_'], buttons[1].grids[-1]['in_'])
        self.assertIsNot(buttons[0].grids[-1]['in_'], buttons[2].grids[-1]['in_'])
        self.assertTrue(all(button.master is bar for button in buttons))
        self.assertIs(bar._responsive_actions, controller)

    def test_repeated_width_and_same_partition_do_no_geometry_work(self):
        bar, buttons, controller = self.build()
        counts = [len(button.grids) for button in buttons]
        lift_counts = [button.lift.call_count for button in buttons]
        self.assertFalse(controller.reflow())
        bar.width = 445
        self.assertFalse(controller.reflow())
        self.assertEqual([len(button.grids) for button in buttons], counts)
        self.assertEqual([button.lift.call_count for button in buttons], lift_counts)

    def test_widening_reuses_buttons_and_hides_surplus_rows(self):
        bar, buttons, controller = self.build()
        bar.width = 1000
        self.assertTrue(controller.reflow())
        self.assertEqual(controller.hosts[1].removed, 1)
        self.assertTrue(all(button.grids[-1]['in_'] is controller.hosts[0] for button in buttons))
        buttons[0].command(); buttons[0].command.assert_called_once()

    def test_button_font_or_icon_size_change_reflows_using_frame_not_button_width(self):
        bar, buttons, controller = self.build()
        buttons[0].width = 400
        event = SimpleNamespace(widget=buttons[0], width=400)
        self.assertTrue(controller.reflow(event))
        self.assertEqual(controller.signature[0], ((0,), (1, 2), (3,)))
        self.assertEqual(bar.width, 440)

    def test_failed_geometry_is_reported_and_does_not_poison_retry(self):
        bar, buttons, controller = self.build()
        bar.width = 1000
        with patch.object(buttons[0], 'grid', side_effect=RuntimeError('destroyed')), patch('accessibility.report_fault') as report:
            self.assertFalse(controller.reflow())
        report.assert_called_once()
        self.assertTrue(controller.reflow())

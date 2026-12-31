import os
import random
import unittest

from labels import Label
from meter import Event
from rates import compact, summarize


class TestRates(unittest.TestCase):
    def test_group_sort_and_cache(self):
        events = [
            Event(155, 'a', 'm', 500, 400, 50),
            Event(169, 'b', 'm', 120, 20, 10),
            Event(132, 'a', 'm', 100, 90, 4),
            Event(168, 'a', 'n', 130, 130, 0),
        ]
        names = {'a': Label('项目', '会话', '子代理')}
        v = summarize(events, names, 180)
        self.assertEqual(v.total, 850)
        self.assertEqual(v.cached, 640)
        self.assertEqual(v.output, 64)
        self.assertEqual(v.new_input, 146)
        self.assertEqual([r.amount for r in v.rows], [600, 130, 120])
        self.assertEqual(v.rows[0].agent, '子代理')
        self.assertEqual(v.rows[0].age, 25)
        v = summarize(events, names, 180, 60, False)
        self.assertEqual([r.amount for r in v.rows], [110, 100])
        self.assertEqual(v.total, 210)
        self.assertEqual(v.new_input, 146)
        self.assertEqual(v.cached, 0)
        self.assertEqual(v.rate, 3.5)

    def test_rolling_windows(self):
        rng = random.Random(42)
        events = [Event(rng.randrange(120, 361)/2, str(i), 'm', 20, 15, 3)
                  for i in range(80)]
        for width in [10, 30, 60]:
            for cache in (True, False):
                v = summarize(events, {}, 175, width, cache)
                expected = [sum(e.total - (0 if cache else e.cached)
                                for e in events if at-width < e.at <= at)/width
                            for at in range(115, 176)]
                self.assertEqual(v.history, expected)
                self.assertEqual(v.history[-1], v.rate)
                self.assertEqual(sum(r.amount for r in v.rows), v.total)
        self.assertEqual(summarize(events, {}, 301).history, [0]*61)

    def test_small_and_large(self):
        self.assertEqual(compact(0), '0')
        self.assertEqual(compact(1/60), '<0.1')
        self.assertEqual(compact(2100), '2.1k')
        self.assertEqual(compact(22000000), '22M')


class TestWindows(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ['QT_QPA_PLATFORM'] = 'offscreen'
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def test_hover_leave_drag_and_menu(self):
        from overlay import MeterWindow
        from PySide6.QtCore import QPoint, Qt, QTimer
        from PySide6.QtTest import QTest
        w = MeterWindow({})
        w.refresh([], {}, 100)
        w.show()
        self.app.processEvents()
        QTest.mouseMove(w, QPoint(35, 20))
        QTest.qWait(245)
        self.assertTrue(w.details.isVisible())
        QTest.mouseMove(w.details, QPoint(35, 20))
        QTest.qWait(340)
        self.assertTrue(w.details.isVisible())
        QTest.mouseMove(w, QPoint(-50, -40))
        QTest.qWait(350)
        self.assertFalse(w.details.isVisible())
        before = w.pos()
        QTest.mousePress(w, Qt.LeftButton, Qt.NoModifier, QPoint(40, 20))
        QTest.mouseMove(w, QPoint(-120, 60))
        QTest.mouseRelease(w, Qt.LeftButton, Qt.NoModifier, QPoint(40, 20))
        self.assertNotEqual(w.pos(), before)
        self.assertEqual(w.settings['position'], [w.x(), w.y()])

        def choose_ten():
            menu = self.app.activePopupWidget()
            QTest.mouseClick(menu, Qt.LeftButton, Qt.NoModifier,
                             menu.actionGeometry(menu.actions()[0]).center())

        guard = QTimer()
        guard.setSingleShot(True)
        guard.timeout.connect(self.app.closeAllWindows)
        guard.start(2000)
        QTimer.singleShot(90, choose_ten)
        QTest.mouseClick(w, Qt.RightButton, Qt.NoModifier, QPoint(40, 20))
        guard.stop()
        self.assertEqual(w.settings['seconds'], 10)
        w.details.hide()
        w.hide()
        w.details.deleteLater()
        w.deleteLater()

    def test_popup_placement_and_scroll(self):
        from overlay import MeterWindow
        w = MeterWindow({})
        w.show()
        a = self.app.primaryScreen().availableGeometry()
        events = [Event(2, str(i), 'm', i, 0, 0) for i in range(1, 20)]
        w.refresh(events, {}, 10)
        for corner in (a.topLeft(), a.topRight(), a.bottomLeft(), a.bottomRight(), a.center()):
            from overlay import bounded
            w.move(bounded(corner, w.size(), a))
            self.app.processEvents()
            w.expand()
            self.assertTrue(a.contains(w.details.geometry()))
            self.assertFalse(w.geometry().intersects(w.details.geometry()))
            w.details.offset = 100
            w.details.place()
            self.assertEqual(w.details.offset, len(events) - w.details.count)
        w.refresh([], {}, 80)
        self.assertEqual(w.details.offset, 0)
        self.assertEqual(w.details.count, 1)
        w.details.hide()
        w.hide()
        w.details.deleteLater()
        w.deleteLater()


if __name__ == '__main__':
    unittest.main()

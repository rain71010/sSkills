"""Small always-on-top Codex rate display. All dimensions are logical pixels."""
import html
from functools import lru_cache
from math import ceil

from PySide6.QtCore import QPoint, QPointF, QRect, QRectF, Qt, QTimer
from PySide6.QtGui import (QBrush, QColor, QCursor, QFont, QFontMetricsF, QLinearGradient,
                           QPainter, QPainterPath, QPen, QPolygonF)
from PySide6.QtWidgets import QApplication, QMenu, QToolTip, QWidget

from rates import compact, group_sources, summarize


INK = '#f6f8fb'
SOFT = '#a6b3c2'
DIM = '#8997aa'
MINT = '#59e5ba'
LAVENDER = '#b7a3ff'
BLUE = '#76b7ff'
AMBER = '#ffbc73'
BG = '#151b24'
EDGE = '#344051'
TRACK = '#2b3542'
LEFT = Qt.AlignLeft | Qt.AlignVCenter
RIGHT = Qt.AlignRight | Qt.AlignVCenter
GROUPS = {'session': '会话', 'project': '项目', 'model': '模型'}


@lru_cache(maxsize=32)
def font(size, weight=400):
    f = QFont()
    f.setFamilies(['Segoe UI', 'Microsoft YaHei UI'])
    f.setPixelSize(size)
    f.setWeight(QFont.Weight(weight))
    return f


def label(p, x, y, w, h, text, size, color=INK, weight=400, align=LEFT):
    f = font(size, weight)
    p.setFont(f)
    p.setPen(QColor(color))
    metrics = QFontMetricsF(f)
    fitted = metrics.elidedText(text, Qt.ElideRight, int(w))
    p.drawText(QRectF(x, y, w, h), align | Qt.TextSingleLine, fitted)
    return metrics.horizontalAdvance(fitted)


def box(p, area, radius, color, stroke=None):
    p.setPen(QPen(QColor(stroke), 1) if stroke else Qt.NoPen)
    p.setBrush(QBrush(QColor(color)))
    p.drawRoundedRect(area, radius, radius)


def dot(p, x, y, r, color):
    p.setBrush(QColor(color))
    p.setPen(Qt.NoPen)
    p.drawEllipse(QPointF(x, y), r, r)


def canvas(widget, radius):
    p = QPainter(widget)
    p.setRenderHint(QPainter.Antialiasing)
    p.setRenderHint(QPainter.TextAntialiasing)
    r = QRectF(widget.rect())
    for i in range(4):
        box(p, r.adjusted(i, i+1, -i, -i), radius+4-i, QColor(0, 3, 11, 7 + 5*i))
    box(p, r.adjusted(4, 3, -4, -5), radius, BG, EDGE)
    return p


def spark(p, area, values, color):
    # Soft corners keep the discrete step changes legible on a very small chart.
    left, base = area.left(), area.bottom()
    top = max(values) or 1
    points = [QPointF(left + i * area.width() / (len(values) - 1),
                      base - area.height() * value / top)
              for i, value in enumerate(values)]
    if not any(values):
        points = [QPointF(left, area.center().y()), QPointF(area.right(), area.center().y())]
    line = QPainterPath(points[0])
    for i in range(1, len(points) - 1):
        line.quadTo(points[i], (points[i] + points[i+1]) * .5)
    line.lineTo(points[-1])
    if any(values):
        fill = QPainterPath(line)
        fill.lineTo(area.right(), base+2)
        fill.lineTo(left, base+2)
        fill.closeSubpath()
        grad = QLinearGradient(0, area.top(), 0, base+2)
        grad.setColorAt(0, QColor(89, 229, 186, 75))
        grad.setColorAt(1, QColor(89, 229, 186, 0))
        p.fillPath(fill, grad)
    p.setPen(QPen(QColor(color), 1.6, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
    p.setBrush(Qt.NoBrush)
    p.drawPath(line)
    dot(p, points[-1].x(), points[-1].y(), 2.4, color)


class Floating(QWidget):
    def __init__(self, title):
        super().__init__(None, Qt.Tool | Qt.FramelessWindowHint |
                         Qt.WindowStaysOnTopHint | Qt.WindowDoesNotAcceptFocus |
                         Qt.NoDropShadowWindowHint)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setWindowTitle(title)
        self.setMouseTracking(True)


class Details(Floating):
    WIDTH = 354
    START = 184
    ROW = 57
    FOOT = 38
    LIMIT = 5

    def __init__(self, owner):
        super().__init__('Codex 用量明细')
        self.owner = owner
        self.offset = 0
        self.hover = -1
        self.count = 1

    def place(self):
        a = self.owner.geometry()
        desktop = self.owner.screen().availableGeometry()
        above = a.top() - desktop.top()
        below = desktop.bottom() - a.bottom()
        down = below >= above
        space = max(above, below)
        overhead = self.START + self.FOOT
        self.count = max(1, min(self.LIMIT, len(self.owner.view.rows),
                                (space - overhead) // self.ROW))
        self.offset = max(0, min(self.offset, len(self.owner.view.rows) - self.count))
        h = overhead + self.ROW * self.count
        x = max(desktop.left(), min(a.center().x() - self.WIDTH//2,
                                    desktop.right() - self.WIDTH + 1))
        y = a.bottom()+1 if down else a.top()-h
        if h > space:  # unusually short work area: open alongside the meter
            x = a.right()+1 if a.center().x() < desktop.center().x() else a.left()-self.WIDTH
            x = max(desktop.left(), min(x, desktop.right() - self.WIDTH + 1))
            y = max(desktop.top(), min(a.center().y() - h//2, desktop.bottom() - h+1))
        self.setGeometry(x, y, self.WIDTH, h)
        self.update()

    def paintEvent(self, event):
        p = canvas(self, 17)
        try:
            self.paint_summary(p)
            self.paint_sources(p)
        finally:
            p.end()

    def paint_summary(self, p):
        v = self.owner.view
        # Pulse mark
        p.setPen(QPen(QColor(MINT), 2, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.setBrush(Qt.NoBrush)
        p.drawPolyline(QPolygonF([QPointF(23, 30), QPointF(27, 30), QPointF(30, 23),
                                  QPointF(34, 36), QPointF(37, 30), QPointF(41, 30)]))
        label(p, 48, 17, 123, 24, 'Codex 用量', 14, INK, 600)
        mode = '含缓存' if v.include_cache else '不含缓存'
        label(p, 165, 17, 166, 24, f'近 {v.seconds} 秒  ·  {mode}', 12, SOFT, align=RIGHT)
        number = f'{v.total:,}' if self.owner.ready else '—'
        width = label(p, 21, 42, 242, 40, number, 29, INK, 600)
        label(p, 29+width, 53, 58, 26, 'tokens', 14, SOFT)
        parts = [('新输入', v.new_input, BLUE), ('缓存命中', v.cached, LAVENDER),
                 ('输出', v.output, MINT)]
        if not v.include_cache:
            parts.pop(1)
        rail = QRectF(23, 90, 308, 6)
        box(p, rail, 3, TRACK)
        if v.total:
            clip = QPainterPath()
            clip.addRoundedRect(rail, 3, 3)
            p.save()
            p.setClipPath(clip)
            x = rail.left()
            for name, value, color in parts:
                w = rail.width() * value / v.total
                if w > 0:
                    p.fillRect(QRectF(x, rail.top(), w, rail.height()), QColor(color))
                x += w
            p.restore()
        for i, (name, value, color) in enumerate(parts):
            x = 23 + i * (110 if len(parts) == 3 else 157)
            dot(p, x+3, 114, 3, color)
            dx = label(p, x+11, 102, 53, 23, name, 11, SOFT)
            label(p, x+16+dx, 102, 60, 23, compact(value), 12, INK, 600)
        p.fillRect(QRectF(23, 136, 308, 1), QColor(TRACK))
        box(p, QRectF(21, 146, 183, 29), 8, '#0e141c')
        for i, (group, name) in enumerate(GROUPS.items()):
            x = 23 + i*60
            selected = group == self.owner.group
            if selected:
                box(p, QRectF(x, 148, 59, 25), 6, '#22423f')
            label(p, x, 147, 59, 26, name, 12, MINT if selected else SOFT,
                  600 if selected else 400, Qt.AlignCenter)
        label(p, 211, 145, 120, 29, f'{len(v.rows)} 项  ·  tok/s', 12, SOFT, align=RIGHT)

    def row_text(self, row):
        group = self.owner.group
        if group == 'model':
            return row.model, '', f'{row.sessions} 个会话'
        project = row.project
        name = ' · '.join(filter(None, [row.agent, row.title]))
        if self.owner.private:
            project = self.owner.alias('项目', row.project)
            name = self.owner.alias('子代理' if row.agent else '会话', row.thread)
        if group == 'project':
            return project, '', f'{row.sessions} 个会话  ·  {row.models} 个模型'
        return project, name, row.model

    def paint_sources(self, p):
        v = self.owner.view
        if not v.rows:
            title = '近期暂无用量' if self.owner.ready else '正在读取本机用量…'
            label(p, 23, self.START+1, 308, 23, title, 13, INK, 500, Qt.AlignCenter)
            label(p, 23, self.START+25, 308, 20, '有新记录时会自动更新', 12, SOFT, align=Qt.AlignCenter)
        for i, row in enumerate(v.rows[self.offset:self.offset+self.count]):
            y = self.START + i*self.ROW
            if self.hover == i:
                box(p, QRectF(13, y, 327, self.ROW-2), 9, '#212c39')
            project, name, info = self.row_text(row)
            dx = label(p, 23, y+4, 109 if name else 212, 23, project, 13, INK, 600)
            if name and name != project:
                label(p, 25+dx, y+4, 214-dx, 23, ' · ' + name, 12, SOFT)
            ago = '刚刚' if row.age < 2 else f'{row.age} 秒前'
            label(p, 23, y+26, 208, 21, f'{info}  ·  {ago}', 11, DIM)
            speed = row.amount / v.seconds
            text = f'{speed:,.1f}'.removesuffix('.0') if speed >= .1 else '<0.1'
            if speed >= 1e6:
                text = compact(speed)
            label(p, 237, y+3, 94, 24, text, 14, INK, 600, RIGHT)
            ratio = row.amount / v.total
            box(p, QRectF(245, y+35, 41, 4), 2, TRACK)
            box(p, QRectF(245, y+35, max(2, 41*ratio), 4), 2, MINT)
            percent = '<1%' if ratio < .01 else f'{ratio:.0%}'
            label(p, 288, y+26, 43, 21, percent, 11, SOFT, align=RIGHT)
        if len(v.rows) > self.count:
            height = self.ROW * self.count - 8
            scale = height / len(v.rows)
            box(p, QRectF(341, self.START + 2 + self.offset*scale, 3,
                          max(6, self.count * scale)), 1.5, '#516073')
        foot = self.height()-self.FOOT
        p.fillRect(QRectF(23, foot, 308, 1), QColor(TRACK))
        if self.owner.warning:
            label(p, 23, foot+1, 308, 30, self.owner.warning, 11, AMBER)
        else:
            hint = '滚轮查看更多' if len(v.rows) > self.count else '每秒更新'
            if self.owner.private:
                hint = '已匿名  ·  ' + hint
            label(p, 23, foot+1, 130, 30, hint, 11, DIM)
            label(p, 154, foot+1, 177, 30, '左键拖动  ·  右键设置', 11, DIM, align=RIGHT)

    def enterEvent(self, event):
        self.owner.hide_timer.stop()

    def leaveEvent(self, event):
        self.hover = -1
        self.update()
        self.owner.hide_timer.start()

    def mouseMoveEvent(self, event):
        self.setCursor(Qt.PointingHandCursor if self.tab(event.position()) else Qt.ArrowCursor)
        i = (int(event.position().y()) - self.START) // self.ROW
        self.hover = i if 0 <= i < self.count else -1
        self.update()

    def event(self, event):
        if event.type() == event.Type.ToolTip:
            rows = self.owner.view.rows
            idx = self.offset + self.hover
            if self.hover >= 0 and idx < len(rows):
                r = rows[idx]
                inputs = r.amount - r.cached - r.output
                cache = f'  ·  缓存 {r.cached:,}' if self.owner.include_cache else ''
                text = '\n'.join(filter(None, [*self.row_text(r),
                                  f'{r.amount:,} tokens  ·  {r.amount/self.owner.view.seconds:,.2f} tok/s',
                                  f'新输入 {inputs:,}{cache}  ·  输出 {r.output:,}']))
                # Force plain text, even if the local title contains markup.
                QToolTip.showText(event.globalPos(), '<div>' + html.escape(text).replace('\n', '<br>') + '</div>',
                                  self, QRect(0, self.START+self.hover*self.ROW, self.width(), self.ROW))
            elif self.owner.warning:
                QToolTip.showText(event.globalPos(), self.owner.warning, self)
            else:
                QToolTip.hideText()
            return True
        return super().event(event)

    def wheelEvent(self, event):
        steps = event.angleDelta().y()
        if steps:
            self.offset -= (1 if steps > 0 else -1) * ceil(abs(steps)/120)
            QToolTip.hideText()
            self.place()
        event.accept()

    def tab(self, point):
        if 146 <= point.y() < 175 and 23 <= point.x() < 203:
            return list(GROUPS)[int((point.x()-23)//60)]

    def mousePressEvent(self, event):
        if event.button() == Qt.RightButton:
            self.owner.show_menu(event.globalPosition().toPoint())
        elif event.button() == Qt.LeftButton and (group := self.tab(event.position())):
            self.owner.configure(group=group)


def bounded(point, size, area):
    return QPoint(max(area.left(), min(point.x(), area.right() - size.width() + 1)),
                  max(area.top(), min(point.y(), area.bottom() - size.height() + 1)))


class MeterWindow(Floating):
    def __init__(self, settings):
        super().__init__('Token 悬浮窗')
        self.settings = settings
        self.resize(160, 46)
        self.setCursor(Qt.OpenHandCursor)
        self.drag = None
        self.ready = False
        self.options_open = False
        self.raw = ([], {}, 0)
        self.warning = ''
        self.control_warning = ''
        self.seconds = {'10': 10, '30': 30, '60': 60}.get(str(settings.get('seconds')), 60)
        self.include_cache = settings.get('cache') is not False
        self.group = str(settings.get('group'))
        if self.group not in GROUPS:
            self.group = 'session'
        self.private = settings.get('private') is True
        self.aliases = {}
        self.next_alias = {}
        self.maintenance = QTimer(self, interval=60_000)
        self.maintenance.timeout.connect(self.prune)
        self.maintenance.start()
        self.view = summarize(*self.raw, self.seconds, self.include_cache)
        self.details = Details(self)
        self.show_timer = QTimer(self, singleShot=True, interval=135)
        self.hide_timer = QTimer(self, singleShot=True, interval=230)
        self.show_timer.timeout.connect(self.expand)
        self.hide_timer.timeout.connect(self.collapse)
        self.restore()
        app = QApplication.instance()
        app.screenRemoved.connect(self.restore)
        for screen in app.screens():
            screen.availableGeometryChanged.connect(self.restore)
        app.screenAdded.connect(lambda s: s.availableGeometryChanged.connect(self.restore))

    def restore(self, *_):
        pos = self.settings.get('position')
        if isinstance(pos, list) and len(pos) == 2 and all(type(v) is int and abs(v)<1e6 for v in pos):
            point = QPoint(*pos)
            screen = QApplication.screenAt(point + self.rect().center())
            if screen:
                self.move(bounded(point, self.size(), screen.availableGeometry()))
                return
        self.home()

    def home(self):
        area = QApplication.primaryScreen().availableGeometry()
        self.move(area.right()-self.width()-20, area.top()+68)
        self.details.hide()

    def remember(self):
        self.settings.update(position=[self.x(), self.y()], cache=self.include_cache,
                             seconds=self.seconds, group=self.group, private=self.private)

    def alias(self, kind, key):
        group = self.aliases.setdefault(kind, {})
        if key not in group:
            index = self.next_alias.get(kind, 1)
            self.next_alias[kind] = index + 1
            group[key] = f'{kind} {index}'
        return group[key]

    def prune(self):
        # Never persist aliases. Keep numbers stable for sources still on screen.
        names = self.raw[1] if self.private else {}
        projects = {label.project for label in names.values()}
        for kind, entries in self.aliases.items():
            current = projects if kind == '项目' else names
            self.aliases[kind] = {k: v for k, v in entries.items() if k in current}
            if not self.aliases[kind]:
                self.next_alias.pop(kind, None)

    def configure(self, *, group=None, seconds=None, cache=None, private=None):
        if group in GROUPS:
            self.group = group
        if seconds in (10, 30, 60):
            self.seconds = seconds
        if isinstance(cache, bool):
            self.include_cache = cache
        if isinstance(private, bool):
            self.private = private
            if not private:
                self.prune()
        QToolTip.hideText()
        self.details.offset = 0
        self.details.hover = -1
        self.remember()
        self.refresh(*self.raw, self.warning)

    def refresh(self, events, labels, now, warning=''):
        self.ready = True
        self.raw = events, labels, now
        self.warning = warning or self.control_warning
        self.view = summarize(*self.raw, self.seconds, self.include_cache)
        self.view.rows[:] = group_sources(self.view.rows, self.group)
        self.setAccessibleName(f'Token 悬浮窗，最近 {self.seconds} 秒，每秒 {self.view.rate:,.1f} 个 Token')
        if self.details.isVisible():
            self.details.place()
        self.update()

    def paintEvent(self, event):
        p = canvas(self, 19)
        try:
            v = self.view
            color = AMBER if self.warning else (MINT if v.total else DIM)
            number = compact(v.rate) if self.ready else '—'
            if self.warning and not v.total:
                number = '!'
            size = 18 if len(number) < 6 else 16
            dx = label(p, 58, 5, 55, 32, number, size, AMBER if self.warning else INK, 600, RIGHT)
            spark(p, QRectF(19, 14, 81-dx, 16), v.history, color)
            label(p, 118, 9, 33, 28, 'tok/s', 11, SOFT, 500)
        finally:
            p.end()

    def expand(self):
        if self.drag is None and not self.options_open:
            self.details.place()
            self.details.show()

    def collapse(self):
        cur = QCursor.pos()
        if self.geometry().contains(cur) or self.details.geometry().contains(cur):
            return
        self.details.hide()
        self.details.offset = 0

    def enterEvent(self, event):
        self.hide_timer.stop()
        if self.drag is None and not self.details.isVisible():
            self.show_timer.start()

    def leaveEvent(self, event):
        self.show_timer.stop()
        self.hide_timer.start()

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.drag = event.globalPosition().toPoint() - self.pos()
            self.setCursor(Qt.ClosedHandCursor)
            self.show_timer.stop()
            self.details.hide()
        elif event.button() == Qt.RightButton:
            self.show_menu(event.globalPosition().toPoint())

    def mouseMoveEvent(self, event):
        if self.drag is None or not event.buttons() & Qt.LeftButton:
            return
        cur = event.globalPosition().toPoint()
        screen = QApplication.screenAt(cur) or self.screen()
        self.move(bounded(cur-self.drag, self.size(), screen.availableGeometry()))

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.LeftButton and self.drag is not None:
            self.drag = None
            self.setCursor(Qt.OpenHandCursor)
            self.remember()
            if self.underMouse():
                self.show_timer.start()

    def show_menu(self, pos):
        self.options_open = True
        self.show_timer.stop()
        self.details.hide()
        QToolTip.hideText()
        menu = QMenu(self)
        menu.setFont(font(13))
        menu.setStyleSheet("""
            QMenu { color: #edf3fc; background: #1a212c; border: 1px solid #3b495c; padding: 5px; }
            QMenu::item { padding: 7px 22px 7px 12px; border-radius: 5px; }
            QMenu::item:selected { background: #334355; }
            QMenu::separator { height: 1px; background: #344051; margin: 4px 8px; }
        """)
        windows = {}
        for seconds in (10, 30, 60):
            mark = '✓' if self.seconds == seconds else '　'
            windows[menu.addAction(f'{mark}   最近 {seconds} 秒平均')] = seconds
        menu.addSeparator()
        cache = menu.addAction(('✓' if self.include_cache else '　') + '   计入缓存命中')
        private = menu.addAction(('✓' if self.private else '　') + '   隐藏项目和会话名称')
        reset = menu.addAction('　   移回右上角')
        menu.addSeparator()
        close = menu.addAction('　   退出悬浮窗')
        choice = menu.exec(pos)
        self.options_open = False
        if choice in windows:
            self.configure(seconds=windows[choice])
        elif choice is cache:
            self.configure(cache=not self.include_cache)
        elif choice is private:
            self.configure(private=not self.private)
        elif choice is reset:
            self.home()
            self.remember()
        elif choice is close:
            QApplication.quit()
        menu.deleteLater()

    def closeEvent(self, event):
        self.details.close()
        QApplication.quit()
        event.accept()

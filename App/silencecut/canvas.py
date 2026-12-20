"""映像と静止画の直接操作。ドラッグ中は原画と背面の2枚だけを再描画する。"""

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QWidget

from . import geometry as geo
from . import masks

CURSORS = {
    "nw": Qt.CursorShape.SizeFDiagCursor,
    "se": Qt.CursorShape.SizeFDiagCursor,
    "ne": Qt.CursorShape.SizeBDiagCursor,
    "sw": Qt.CursorShape.SizeBDiagCursor,
    "n": Qt.CursorShape.SizeVerCursor,
    "s": Qt.CursorShape.SizeVerCursor,
    "w": Qt.CursorShape.SizeHorCursor,
    "e": Qt.CursorShape.SizeHorCursor,
    "move": Qt.CursorShape.SizeAllCursor,
    "draw": Qt.CursorShape.CrossCursor,
    "": Qt.CursorShape.ArrowCursor,
}


def clamp(value, low, high):
    return max(low, min(value, high))


def points(rect):
    return {
        "nw": rect.topLeft(),
        "ne": rect.topRight(),
        "sw": rect.bottomLeft(),
        "se": rect.bottomRight(),
        "n": QPointF(rect.center().x(), rect.top()),
        "s": QPointF(rect.center().x(), rect.bottom()),
        "w": QPointF(rect.left(), rect.center().y()),
        "e": QPointF(rect.right(), rect.center().y()),
    }


class Canvas(QWidget):
    changed = Signal()
    committed = Signal(object)
    zoomed = Signal()

    def __init__(self, asset, spec, visual, back, source):
        super().__init__()
        self.asset, self.spec, self.visual = asset, spec, visual
        self.back, self.source = back, source
        self.sw, self.sh = geo.dimensions(asset)
        self.w, self.h = spec["width"], spec["height"]
        self.cropping = False
        self.masking = False
        self.opacity = 100
        self.mask_template = masks.defaults()
        self.mask_image = None
        self.lock = True
        self.zoom = 1.0
        self.drag = None
        self.setMouseTracking(True)
        self.setMinimumSize(390, 270)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

    def set_zoom(self, value):
        self.zoom = clamp(value, 0.02, 2.0)
        self.zoomed.emit()
        self.update()

    def show_all(self):
        if self.cropping:
            return self.set_zoom(1.0)
        x, y, w, h = geo.destination(self.asset, self.spec, self.visual)
        self.set_zoom(
            1
            / max(
                1,
                1 - 2 * x / self.w,
                1 - 2 * y / self.h,
                2 * (x + w) / self.w - 1,
                2 * (y + h) / self.h - 1,
            )
        )

    def wheelEvent(self, event):
        if not self.drag:
            self.set_zoom(self.zoom * (1.15 if event.angleDelta().y() > 0 else 1 / 1.15))

    def viewport(self):
        w, h = geo.base(self.asset, self.spec)[2:] if self.cropping else (self.w, self.h)
        k = min((self.width() - 60) / w, (self.height() - 60) / h) * self.zoom
        return QRectF((self.width() - w * k) / 2, (self.height() - h * k) / 2, w * k, h * k)

    def source_box(self, visual):
        if self.masking:
            return masks.pixels(visual.get("mask") or self.mask_template, self.sw, self.sh)
        return geo.source_rect(self.asset, visual)

    def selection(self):
        frame = self.viewport()
        if self.cropping:
            x, y, w, h = self.source_box(self.visual)
            kx, ky = frame.width() / self.sw, frame.height() / self.sh
        else:
            x, y, w, h = geo.destination(self.asset, self.spec, self.visual)
            kx, ky = frame.width() / self.w, frame.height() / self.h
        return QRectF(frame.x() + x * kx, frame.y() + y * ky, w * kx, h * ky)

    def paintEvent(self, event):
        with QPainter(self) as p:
            p.fillRect(self.rect(), QColor("#131416"))
            p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            frame, rect = self.viewport(), self.selection()
            src = QRectF(*self.source_box(self.visual))
            ellipse = False
            if self.masking:
                mask = self.visual.get("mask")
                p.fillRect(frame, QColor("#34373c"))
                if not mask:
                    p.drawImage(frame, self.source)
                    return
                ellipse = mask["shape"] == "ellipse"
                if mask["mode"] == "cutout":
                    p.setOpacity(0.25)
                    p.drawImage(frame, self.source)
                    p.setOpacity(1)
                p.drawImage(frame, self.mask_image)
                color = QColor("#5be3db")
            elif self.cropping:
                p.fillRect(frame, QColor("#34373c"))
                p.drawImage(frame, self.source)
                p.fillRect(frame, QColor(0, 0, 0, 152))
                p.fillRect(rect, QColor("#34373c"))
                p.drawImage(rect, self.source, src)
                color = QColor("#ffca66")
            else:
                p.setOpacity(0.22)
                p.drawImage(rect, self.source, src)
                p.setOpacity(1)
                p.drawImage(frame, self.back)
                p.save()
                p.setClipRect(frame)
                p.setOpacity(self.opacity/100)
                p.drawImage(rect, self.source, src)
                p.restore()
                color = QColor("#66beff")
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.setPen(QPen(QColor("#696d74"), 1))
            p.drawRect(frame)
            if self.masking:
                if ellipse:
                    p.setPen(QPen(color, 1, Qt.PenStyle.DashLine))
                    p.drawRect(rect)
            elif self.cropping:
                for frac in (1 / 3, 2 / 3):
                    x = rect.x() + rect.width() * frac
                    y = rect.y() + rect.height() * frac
                    p.setPen(QPen(QColor(255, 255, 255, 160), 1))
                    p.drawLine(QPointF(x, rect.top()), QPointF(x, rect.bottom()))
                    p.drawLine(QPointF(rect.left(), y), QPointF(rect.right(), y))
            elif self.drag:
                p.setPen(QPen(QColor("#5be3db"), 1, Qt.PenStyle.DashLine))
                if abs(rect.center().x() - frame.center().x()) < 0.1:
                    p.drawLine(points(frame)["n"], points(frame)["s"])
                if abs(rect.center().y() - frame.center().y()) < 0.1:
                    p.drawLine(points(frame)["e"], points(frame)["w"])
            draw = p.drawEllipse if ellipse else p.drawRect
            p.setPen(QPen(QColor(0, 0, 0, 165), 3))
            draw(rect)
            p.setPen(QPen(color, 1.6))
            draw(rect)
            p.setBrush(QColor("#f6faff"))
            p.setPen(QPen(QColor("#142335"), 1.4))
            for name, pt in points(rect).items():
                if len(name) == 1 and min(rect.width(), rect.height()) < 33:
                    continue
                p.drawRect(QRectF(pt.x() - 5, pt.y() - 5, 10, 10))
            if min(rect.width(), rect.height()) > 34:
                mid = rect.center()
                p.setPen(QPen(color, 1.5))
                p.setBrush(QColor(8, 16, 28, 165))
                p.drawEllipse(mid, 11, 11)
                p.setPen(QPen(QColor("#ffffff"), 1.5))
                for offset in (QPointF(0, 6), QPointF(6, 0)):
                    p.drawLine(mid - offset, mid + offset)

    def hit(self, pos):
        if self.masking and not self.visual.get("mask"):
            return "draw" if self.viewport().contains(pos) else ""
        rect = self.selection()
        if (pos - rect.center()).manhattanLength() < min(15, max(4, min(rect.width(), rect.height()) / 3)):
            return "move"
        for name, pt in points(rect).items():
            if max(abs(pt.x() - pos.x()), abs(pt.y() - pos.y())) <= 9:
                return name
        if rect.adjusted(-5, -5, 5, 5).contains(pos):
            for name, distance in (
                ("w", rect.left() - pos.x()),
                ("e", rect.right() - pos.x()),
                ("n", rect.top() - pos.y()),
                ("s", rect.bottom() - pos.y()),
            ):
                if abs(distance) < 5:
                    return name
        if self.cropping:
            if self.masking and rect.contains(pos):
                return "move"
            return "draw" if self.viewport().contains(pos) else ""
        return "move" if rect.contains(pos) else ""

    def mousePressEvent(self, event):
        if event.button() != Qt.MouseButton.LeftButton:
            return
        pos = event.position()
        op = self.hit(pos)
        if op:
            self.setFocus()
            self.drag = (op, pos, self.visual)
            self.setCursor(CURSORS[op])

    def mouseMoveEvent(self, event):
        pos = event.position()
        if not self.drag:
            self.setCursor(CURSORS[self.hit(pos)])
            return
        op, start, old = self.drag
        if self.cropping:
            self.visual = self.crop_to(old, op, start, pos)
        else:
            shift = bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
            self.visual = self.transform(old, op, pos - start, self.lock != shift)
        self.changed.emit()
        self.update()

    def mouseReleaseEvent(self, event):
        if self.drag and event.button() == Qt.MouseButton.LeftButton:
            self.mouseMoveEvent(event)
            _, _, old = self.drag
            self.drag = None
            self.committed.emit(old)
            self.update()

    def crop_to(self, old, op, start, pos):
        frame = self.viewport()
        sw, sh = self.sw, self.sh
        kx, ky = sw / frame.width(), sh / frame.height()
        dx, dy = round((pos.x() - start.x()) * kx), round((pos.y() - start.y()) * ky)
        l, t, w, h = self.source_box(old)
        r, b = l + w, t + h
        if op == "draw":
            if not dx or not dy:
                return old
            x = clamp(round((start.x() - frame.x()) * kx), 0, sw)
            y = clamp(round((start.y() - frame.y()) * ky), 0, sh)
            l, r = sorted((x, clamp(x + dx, 0, sw)))
            t, b = sorted((y, clamp(y + dy, 0, sh)))
            if l == r or t == b:
                return old
        elif op == "move":
            l, t = clamp(l + dx, 0, sw - w), clamp(t + dy, 0, sh - h)
            r, b = l + w, t + h
        else:
            if "w" in op:
                l = clamp(l + dx, 0, r - 1)
            if "n" in op:
                t = clamp(t + dy, 0, b - 1)
            if "e" in op:
                r = clamp(r + dx, l + 1, sw)
            if "s" in op:
                b = clamp(b + dy, t + 1, sh)
        if (not self.masking or old.get("mask")) and (l, t, r - l, b - t) == self.source_box(old):
            return old
        if self.masking:
            rect = [l / sw, t / sh, r / sw, b / sh]
            return dict(old, mask=dict(old.get("mask") or self.mask_template, rect=rect))
        return geo.recrop(self.asset, self.spec, old, (l, t, r - l, b - t))

    def transform(self, old, op, delta, lock):
        if delta.isNull():
            return old
        f = self.viewport()
        k = self.w / f.width()
        x, y, w, h = geo.destination(self.asset, self.spec, old)
        cx, cy = x + w / 2, y + h / 2
        if op == "move":
            cx += delta.x() * k
            cy += delta.y() * k
            if abs(cx - self.w / 2) <= 5 * k:
                cx = self.w / 2
            if abs(cy - self.h / 2) <= 5 * k:
                cy = self.h / 2
            return geo.place(self.asset, self.spec, old, cx, cy)
        ax = int("e" in op) - int("w" in op)
        ay = int("s" in op) - int("n" in op)
        dw, dh = delta.x() * ax * k, delta.y() * ay * k
        sx, sy = old["sx"], old["sy"]
        if ax and ay and lock:
            factor = clamp(1 + (w * dw + h * dh) / (w * w + h * h), 1 / min(sx, sy), 800 / max(sx, sy))
            u, v = sx * factor, sy * factor
        else:
            u, v = clamp(sx * (1 + dw / w), 1, 800), clamp(sy * (1 + dh / h), 1, 800)
        return geo.place(
            self.asset,
            self.spec,
            dict(old, sx=clamp(u, 1, 800), sy=clamp(v, 1, 800)),
            cx + ax * w * (u / sx - 1) / 2,
            cy + ay * h * (v / sy - 1) / 2,
        )

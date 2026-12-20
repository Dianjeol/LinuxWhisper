#!/usr/bin/env python3
"""GTK3/Cairo circular halo recording overlay for X11 (mirrors overlay.qml)."""
import collections
import math
import os
import signal
import socket
import sys
import time

import cairo
import gi

gi.require_version("Gtk", "3.0")
from gi.repository import Gdk, GLib, Gtk

OVERLAY_SIZE = 260
CENTER = 130.0
DISC_RADIUS = 112.0
BASE_RADIUS = 62.0
CORE_RADIUS = 30.0
BAR_COUNT = 56
TAU = math.pi * 2.0
FADE_IN_SEC = 0.18
FADE_OUT_SEC = 0.16
BOTTOM_MARGIN = 26


class HaloOverlay:
    def __init__(self, socket_path: str):
        self.mode = "idle"
        self.active = False
        self.closing = False
        self.target_level = 0.0
        self.smooth_level = 0.0
        self.fade_alpha = 0.0
        self.halo_scale = 0.90
        self.elapsed = 0.0
        self.last_tick = time.monotonic()
        self.last_level_at = 0.0
        self.history = collections.deque([0.0] * BAR_COUNT, maxlen=BAR_COUNT)
        self.frame_source = None

        self.window = Gtk.Window(type=Gtk.WindowType.POPUP)
        self.window.set_title("linuxwhisper-recording")
        self.window.set_app_paintable(True)
        self.window.set_decorated(False)
        self.window.set_skip_taskbar_hint(True)
        self.window.set_skip_pager_hint(True)
        self.window.set_keep_above(True)
        self.window.set_accept_focus(False)
        self.window.set_can_focus(False)
        self.window.set_default_size(OVERLAY_SIZE, OVERLAY_SIZE)
        self.window.set_size_request(OVERLAY_SIZE, OVERLAY_SIZE)
        self.window.set_type_hint(Gdk.WindowTypeHint.NOTIFICATION)

        screen = self.window.get_screen()
        visual = screen.get_rgba_visual()
        if visual is not None and screen.is_composited():
            self.window.set_visual(visual)

        self.area = Gtk.DrawingArea()
        self.area.set_size_request(OVERLAY_SIZE, OVERLAY_SIZE)
        self.area.connect("draw", self._on_draw)
        self.window.add(self.area)

        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.connect(socket_path)
        self.sock.setblocking(False)
        self.recv_buf = b""
        GLib.io_add_watch(
            self.sock.fileno(),
            GLib.IO_IN | GLib.IO_HUP | GLib.IO_ERR,
            self._on_socket,
        )

    def _position_window(self):
        display = Gdk.Display.get_default()
        monitor = None
        if display is not None:
            seat = display.get_default_seat()
            pointer = seat.get_pointer() if seat else None
            if pointer is not None:
                _, px, py = pointer.get_position()
                monitor = display.get_monitor_at_point(px, py)
            if monitor is None:
                monitor = display.get_primary_monitor() or display.get_monitor(0)
        if monitor is not None:
            geom = monitor.get_geometry()
            x = geom.x + (geom.width - OVERLAY_SIZE) // 2
            y = geom.y + geom.height - OVERLAY_SIZE - BOTTOM_MARGIN
            self.window.move(x, y)

    def _make_click_through(self):
        gdk_win = self.window.get_window()
        if gdk_win is not None:
            gdk_win.input_shape_combine_region(cairo.Region(), 0, 0)

    def _reset_history(self):
        self.history.clear()
        self.history.extend([0.0] * BAR_COUNT)

    def begin(self, mode: str):
        self.mode = mode
        if not self.active:
            self._reset_history()
            self.smooth_level = 0.0
            self.target_level = 0.0
            self.fade_alpha = 0.0
            self.halo_scale = 0.90
            self.elapsed = 0.0
            self._position_window()
            self.window.show_all()
            self._make_click_through()
        elif self.closing:
            self._reset_history()
            self.smooth_level = 0.0
            self.target_level = 0.0
        self.closing = False
        self.active = True
        self.last_tick = time.monotonic()
        self.last_level_at = self.last_tick
        if self.frame_source is None:
            self.frame_source = GLib.timeout_add(20, self._on_tick)
        self.area.queue_draw()

    def end(self):
        self.target_level = 0.0
        if self.active:
            self.closing = True

    def _on_socket(self, _fd, condition):
        if condition & (GLib.IO_HUP | GLib.IO_ERR):
            Gtk.main_quit()
            return False
        try:
            chunk = self.sock.recv(4096)
        except BlockingIOError:
            return True
        except OSError:
            Gtk.main_quit()
            return False
        if not chunk:
            Gtk.main_quit()
            return False
        self.recv_buf += chunk
        while b"\n" in self.recv_buf:
            raw, self.recv_buf = self.recv_buf.split(b"\n", 1)
            msg = raw.decode("ascii", errors="ignore").strip()
            if msg.startswith("level:"):
                if self.active and not self.closing:
                    try:
                        val = float(msg[6:])
                        self.target_level = max(0.0, min(1.0, val))
                        self.last_level_at = time.monotonic()
                    except ValueError:
                        pass
            elif msg in ("alt", "f4"):
                self.begin(msg)
            else:
                self.end()
        return True

    def _on_tick(self):
        now = time.monotonic()
        dt = max(0.0, min(0.1, now - self.last_tick))
        self.last_tick = now

        if not self.active:
            self.frame_source = None
            return False

        if not self.closing and now - self.last_level_at > 1.5:
            self.target_level = 0.0

        self.elapsed += dt
        if self.closing:
            self.fade_alpha -= dt / FADE_OUT_SEC
            if self.fade_alpha <= 0.0:
                self.fade_alpha = 0.0
                self.halo_scale = 0.90
                self.active = False
                self.closing = False
                self.mode = "idle"
                self.window.hide()
                self.frame_source = None
                return False
        else:
            self.fade_alpha = min(1.0, self.fade_alpha + dt / FADE_IN_SEC)

        tau_level = 0.05 if self.target_level >= self.smooth_level else 0.20
        self.smooth_level += (self.target_level - self.smooth_level) * (1.0 - math.exp(-dt / tau_level))
        self.history.append(self.smooth_level)

        target_scale = 0.90 + 0.10 * self.fade_alpha
        self.halo_scale += (target_scale - self.halo_scale) * (1.0 - math.exp(-dt / 0.09))

        self.area.queue_draw()
        return True

    def _on_draw(self, _widget, cr: cairo.Context):
        cr.set_operator(cairo.OPERATOR_SOURCE)
        cr.set_source_rgba(0, 0, 0, 0)
        cr.paint()
        cr.set_operator(cairo.OPERATOR_OVER)

        if self.fade_alpha <= 0.001:
            return False

        cx = CENTER
        cy = CENTER
        is_edit = self.mode == "f4"

        cr.save()
        cr.translate(cx, cy)
        cr.scale(self.halo_scale, self.halo_scale)
        cr.translate(-cx, -cy)

        # Push group to apply fade_alpha uniformly
        cr.push_group()

        # Soft outer shadow
        shadow = cairo.RadialGradient(cx, cy, DISC_RADIUS * 0.55, cx, cy, DISC_RADIUS + 14.0)
        shadow.add_color_stop_rgba(0.0, 0.0, 0.0, 0.0, 0.42)
        shadow.add_color_stop_rgba(0.80, 0.0, 0.0, 0.0, 0.34)
        shadow.add_color_stop_rgba(1.0, 0.0, 0.0, 0.0, 0.0)
        cr.set_source(shadow)
        cr.arc(cx, cy, DISC_RADIUS + 14.0, 0, TAU)
        cr.fill()

        # Dark glass disc
        glass = cairo.RadialGradient(cx, cy - 34.0, 6.0, cx, cy, DISC_RADIUS)
        glass.add_color_stop_rgba(0.0, 33 / 255, 38 / 255, 48 / 255, 0.90)
        glass.add_color_stop_rgba(0.62, 14 / 255, 17 / 255, 22 / 255, 0.86)
        glass.add_color_stop_rgba(1.0, 5 / 255, 6 / 255, 8 / 255, 0.82)
        cr.set_source(glass)
        cr.arc(cx, cy, DISC_RADIUS, 0, TAU)
        cr.fill()

        # Subtle diagonal sheen
        cr.save()
        cr.arc(cx, cy, DISC_RADIUS, 0, TAU)
        cr.clip()
        shine = cairo.LinearGradient(cx - 100.0, cy - 125.0, cx + 80.0, cy + 80.0)
        shine.add_color_stop_rgba(0.0, 1.0, 1.0, 1.0, 0.075)
        shine.add_color_stop_rgba(0.55, 1.0, 1.0, 1.0, 0.012)
        shine.add_color_stop_rgba(1.0, 1.0, 1.0, 1.0, 0.0)
        cr.set_source(shine)
        cr.rectangle(0, 0, OVERLAY_SIZE, OVERLAY_SIZE)
        cr.fill()
        cr.restore()

        # Disc & inner guide borders
        cr.set_line_width(1.0)
        cr.set_source_rgba(1.0, 1.0, 1.0, 0.11)
        cr.arc(cx, cy, DISC_RADIUS - 0.75, 0, TAU)
        cr.stroke()

        cr.set_line_width(0.8)
        cr.set_source_rgba(1.0, 1.0, 1.0, 0.05)
        cr.arc(cx, cy, BASE_RADIUS - 5.0, 0, TAU)
        cr.stroke()

        # Rotating dashed inner guide ring
        cr.save()
        cr.set_line_width(1.2)
        cr.set_dash([1.0, 6.5], -self.elapsed * 9.0)
        if is_edit:
            cr.set_source_rgba(245 / 255, 178 / 255, 140 / 255, 0.24)
        else:
            cr.set_source_rgba(140 / 255, 209 / 255, 245 / 255, 0.20)
        cr.arc(cx, cy, 54.0, 0, TAU)
        cr.stroke()
        cr.restore()

        # 56 radial equalizer bars with rotating gradient
        bar_alpha = 0.40 + 0.58 * min(1.0, self.smooth_level * 1.8)
        angle_grad = self.elapsed * 0.18
        dx = math.cos(angle_grad) * DISC_RADIUS
        dy = math.sin(angle_grad) * DISC_RADIUS
        grad = cairo.LinearGradient(cx - dx, cy - dy, cx + dx, cy + dy)
        if is_edit:
            grad.add_color_stop_rgba(0.0, 250 / 255, 204 / 255, 120 / 255, bar_alpha)
            grad.add_color_stop_rgba(0.34, 245 / 255, 152 / 255, 118 / 255, bar_alpha)
            grad.add_color_stop_rgba(0.67, 242 / 255, 110 / 255, 138 / 255, bar_alpha)
            grad.add_color_stop_rgba(1.0, 198 / 255, 122 / 255, 250 / 255, bar_alpha)
        else:
            grad.add_color_stop_rgba(0.0, 77 / 255, 237 / 255, 212 / 255, bar_alpha)
            grad.add_color_stop_rgba(0.34, 92 / 255, 168 / 255, 250 / 255, bar_alpha)
            grad.add_color_stop_rgba(0.67, 158 / 255, 122 / 255, 250 / 255, bar_alpha)
            grad.add_color_stop_rgba(1.0, 250 / 255, 107 / 255, 158 / 255, bar_alpha)

        cr.set_line_cap(cairo.LINE_CAP_ROUND)
        cr.set_line_width(2.2)
        cr.set_source(grad)
        cr.new_path()
        hist = self.history
        for i in range(BAR_COUNT):
            value = hist[BAR_COUNT - 1 - i]
            length = 4.0 + 40.0 * (value ** 0.85)
            ang = -math.pi / 2.0 + TAU * i / BAR_COUNT
            cos_a = math.cos(ang)
            sin_a = math.sin(ang)
            cr.move_to(cx + cos_a * BASE_RADIUS, cy + sin_a * BASE_RADIUS)
            cr.line_to(cx + cos_a * (BASE_RADIUS + length), cy + sin_a * (BASE_RADIUS + length))
        cr.stroke()

        # Center pulsing glow
        glow_opacity = 0.40 + 0.55 * min(1.0, self.smooth_level * 1.5)
        glow = cairo.RadialGradient(cx, cy, CORE_RADIUS * 0.45, cx, cy, 50.0)
        if is_edit:
            glow.add_color_stop_rgba(0.0, 248 / 255, 170 / 255, 120 / 255, 0.42 * glow_opacity)
            glow.add_color_stop_rgba(0.55, 248 / 255, 170 / 255, 120 / 255, 0.07 * glow_opacity)
            glow.add_color_stop_rgba(1.0, 248 / 255, 170 / 255, 120 / 255, 0.0)
        else:
            glow.add_color_stop_rgba(0.0, 107 / 255, 224 / 255, 250 / 255, 0.42 * glow_opacity)
            glow.add_color_stop_rgba(0.55, 107 / 255, 224 / 255, 250 / 255, 0.07 * glow_opacity)
            glow.add_color_stop_rgba(1.0, 107 / 255, 224 / 255, 250 / 255, 0.0)
        cr.set_source(glow)
        cr.arc(cx, cy, 50.0, 0, TAU)
        cr.fill()

        # Core button + microphone capsule icon
        core_scale = (CORE_RADIUS + 2.0 * self.smooth_level) / CORE_RADIUS
        cr.save()
        cr.translate(cx, cy)
        cr.scale(core_scale, core_scale)
        cr.translate(-cx, -cy)

        body = cairo.RadialGradient(cx, cy - 9.0, 3.0, cx, cy, CORE_RADIUS)
        body.add_color_stop_rgba(0.0, 41 / 255, 46 / 255, 56 / 255, 1.0)
        body.add_color_stop_rgba(1.0, 11 / 255, 13 / 255, 17 / 255, 1.0)
        cr.set_source(body)
        cr.arc(cx, cy, CORE_RADIUS, 0, TAU)
        cr.fill()

        cr.set_line_width(1.0)
        cr.set_source_rgba(1.0, 1.0, 1.0, 0.16)
        cr.arc(cx, cy, CORE_RADIUS, 0, TAU)
        cr.stroke()

        # Microphone capsule
        cr.set_line_cap(cairo.LINE_CAP_ROUND)
        cr.set_line_join(cairo.LINE_JOIN_ROUND)
        cr.set_line_width(1.9)
        cr.set_source_rgba(237 / 255, 245 / 255, 1.0, 0.94)

        x = cx - 4.5
        y = cy - 15.0
        w = 9.0
        h = 20.0
        r = 4.5
        cr.new_path()
        cr.arc(x + w - r, y + r, r, -math.pi / 2.0, 0)
        cr.arc(x + w - r, y + h - r, r, 0, math.pi / 2.0)
        cr.arc(x + r, y + h - r, r, math.pi / 2.0, math.pi)
        cr.arc(x + r, y + r, r, math.pi, 1.5 * math.pi)
        cr.close_path()
        cr.stroke()

        cr.new_path()
        cr.arc(cx, cy + 1.0, 10.0, 0, math.pi)
        cr.stroke()

        cr.new_path()
        cr.move_to(cx, cy + 11.0)
        cr.line_to(cx, cy + 17.0)
        cr.move_to(cx - 5.0, cy + 17.0)
        cr.line_to(cx + 5.0, cy + 17.0)
        cr.stroke()

        cr.restore()
        cr.pop_group_to_source()
        cr.paint_with_alpha(self.fade_alpha)
        cr.restore()
        return False


def main():
    socket_path = os.environ.get("LINUXWHISPER_OVERLAY_SOCKET")
    if not socket_path:
        sys.exit(1)
    signal.signal(signal.SIGTERM, lambda *_: Gtk.main_quit())
    HaloOverlay(socket_path)
    Gtk.main()


if __name__ == "__main__":
    main()

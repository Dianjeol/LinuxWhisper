"""Clipboard + focused-surface paste for Hyprland/Wayland and X11."""
import asyncio
import json
import os
from pathlib import Path
import re
import shutil
import time

_TERMINAL_CLASSES = {
    "alacritty",
    "foot",
    "ghostty",
    "gnome-terminal",
    "gnome-terminal-server",
    "kitty",
    "konsole",
    "lxterminal",
    "mate-terminal",
    "sakura",
    "st",
    "st-256color",
    "terminator",
    "terminology",
    "tilix",
    "urxvt",
    "wezterm",
    "xfce4-terminal",
    "xterm",
}


class Desktop:
    def __init__(self):
        runtime = os.environ.get("XDG_RUNTIME_DIR")
        signature = os.environ.get("HYPRLAND_INSTANCE_SIGNATURE")
        self.wl_copy = shutil.which("wl-copy")
        if runtime and signature and self.wl_copy:
            self.mode = "hyprland"
            self.socket = Path(runtime) / "hypr" / signature / ".socket.sock"
            return

        self.xclip = shutil.which("xclip")
        self.xdotool = shutil.which("xdotool")
        self.xprop = shutil.which("xprop")
        if os.environ.get("DISPLAY") and self.xclip and self.xdotool:
            self.mode = "x11"
            self.socket = None
            return

        raise RuntimeError(
            "Supported desktop not found: need either Hyprland/Wayland + wl-copy, "
            "or X11 ($DISPLAY) + xclip + xdotool."
        )

    async def _run(self, *args, input_bytes=None, check=True, capture_stdout=True):
        process = await asyncio.create_subprocess_exec(
            *args,
            stdin=asyncio.subprocess.PIPE if input_bytes is not None else asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE if capture_stdout else asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        try:
            stdout, _ = await asyncio.wait_for(process.communicate(input_bytes), timeout=3)
        except BaseException:
            if process.returncode is None:
                process.kill()
            await process.wait()
            raise
        if check and process.returncode:
            raise RuntimeError(f"Command failed ({args[0]}: {process.returncode}).")
        return process.returncode, stdout or b""

    async def request(self, command):
        async def _exchange():
            reader, writer = await asyncio.open_unix_connection(self.socket)
            try:
                writer.write(command.encode())
                await writer.drain()
                return await reader.read()
            finally:
                writer.close()
                await writer.wait_closed()

        response = await asyncio.wait_for(_exchange(), timeout=3)
        return response.decode()

    async def _x11_active_window(self):
        rc, out = await self._run(self.xdotool, "getactivewindow", check=False)
        if rc != 0:
            return ""
        return out.decode("utf-8", errors="ignore").strip()

    async def _x11_is_terminal(self, window_id):
        if not window_id or not self.xprop:
            return False
        rc, out = await self._run(self.xprop, "-id", window_id, "WM_CLASS", check=False)
        if rc != 0:
            return False
        tokens = [t.lower() for t in re.findall(r'"([^"]+)"', out.decode("utf-8", errors="ignore"))]
        return any(t in _TERMINAL_CLASSES or "terminal" in t for t in tokens)

    async def check(self):
        if self.mode == "hyprland":
            await self.request("j/activewindow")
        else:
            await self._run(self.xdotool, "getdisplaygeometry")

    async def selection(self):
        """Snapshot PRIMARY during F4 recording; never overwrite the clipboard."""
        if self.mode == "x11":
            active_task = self._x11_active_window()
            sel_task = self._run(self.xclip, "-o", "-selection", "primary", check=False)
            target, (rc, text) = await asyncio.gather(active_task, sel_task)
            if rc != 0 or not text.strip():
                raise RuntimeError("No text selection available; select text and hold F4 again.")
            if not target:
                raise RuntimeError("F4 requires a focused application window.")
            return text.decode("utf-8"), target

        wl_paste = shutil.which("wl-paste")
        if not wl_paste:
            raise RuntimeError("F4 requires wl-paste from wl-clipboard.")
        active, (rc, text) = await asyncio.gather(
            self.request("j/activewindow"),
            self._run(wl_paste, "--primary", "--no-newline", "--type", "text", check=False),
        )
        if rc or not text.strip():
            raise RuntimeError("No text selection available; select text and hold F4 again.")
        target = json.loads(active).get("address")
        if not target:
            raise RuntimeError("F4 requires a focused application window.")
        return text.decode("utf-8"), target

    async def copy(self, text):
        if self.mode == "x11":
            await self._run(
                self.xclip, "-selection", "clipboard",
                input_bytes=text.encode("utf-8"),
                capture_stdout=False,
            )
            return

        await self._run(
            self.wl_copy, "--type", "text/plain;charset=utf-8",
            input_bytes=text.encode("utf-8"),
            capture_stdout=False,
        )

    async def paste(self, text, target=None):
        if self.mode == "x11":
            window_id, _ = await asyncio.gather(self._x11_active_window(), self.copy(text))
            if target is not None and window_id != target:
                raise RuntimeError("Focus changed; response is only on the clipboard, not pasted.")
            terminal = await self._x11_is_terminal(window_id)
            if terminal:
                await self._run(
                    self.xdotool,
                    "keyup", "ISO_Level3_Shift", "Alt_R",
                    "keydown", "Control_L", "keydown", "Shift_L", "key", "v",
                    "keyup", "Shift_L", "keyup", "Control_L",
                    capture_stdout=False,
                )
            else:
                await self._run(
                    self.xdotool,
                    "keyup", "ISO_Level3_Shift", "Alt_R",
                    "keydown", "Control_L", "key", "v", "keyup", "Control_L",
                    capture_stdout=False,
                )
            return time.monotonic()

        active, _ = await asyncio.gather(self.request("j/activewindow"), self.copy(text))
        window = json.loads(active)
        if target is not None and window.get("address") != target:
            raise RuntimeError("Focus changed; response is only on the clipboard, not pasted.")
        terminal = any(tag.rstrip("*") == "terminal" for tag in window.get("tags", []))
        mods, key = ("SHIFT", "Insert") if terminal else ("CTRL", "V")
        try:
            response = await self.request(
                f'/dispatch hl.dsp.send_key_state({{mods="{mods}",key="{key}",state="down"}})')
            if response.strip() != "ok":
                raise RuntimeError(f"Paste failed: {response.strip()}")
        finally:
            response = await self.request(
                f'/dispatch hl.dsp.send_key_state({{mods="{mods}",key="{key}",state="up"}})')
            if response.strip() != "ok":
                raise RuntimeError(f"Could not release the paste key: {response.strip()}")
        return time.monotonic()

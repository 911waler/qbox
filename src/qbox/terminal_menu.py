"""Keyboard and numeric menus for interactive terminals. Only confirmed answers go to stdout."""

import os
import re
import select
import signal
import sys
import termios
import time
import unicodedata
from contextlib import contextmanager

from .registry import TASKS


PANEL_WIDTH = 88


def _cells(char):
    return 2 if unicodedata.east_asian_width(char) in ("W", "F") else 1


def _fit(text, width):
    """Clip and pad a label in terminal cells, including Chinese wide characters."""
    used = 0
    for index, char in enumerate(text):
        cells = _cells(char)
        if used + cells > width:
            text = text[:index]
            break
        used += cells
    return text + " " * (width - used)


def _clean(text):
    # Dynamic labels can contain user-supplied filenames, never terminal escapes.
    return "".join(c if c.isprintable() else " " for c in str(text))


def enabled(input_fn=input):
    """Keep scripts, redirected streams and injected readers line-oriented."""
    return (input_fn is input and os.environ.get("QBOX_MENU") != "plain"
            and os.environ.get("TERM") not in (None, "", "dumb")
            and all(stream.isatty() for stream in (sys.stdin, sys.stdout, sys.stderr)))


def numbered(labels):
    return [(str(i), label) for i, label in enumerate(labels, 1)]


def choose(title, items, *, input_fn=input, prompt="", default=None, cancel="b",
           checked=None, aliases=None, context=()):
    """Select by the original key. Existing callers own their plain text prompts."""
    if not enabled(input_fn):
        return input_fn(prompt).strip()
    menu = Menu(title, entries=items, default=default, cancel=cancel, checked=checked,
                aliases=aliases, context=context)
    return run(menu)


class Menu:
    def __init__(self, title="", options=(), *, entries=None, default=None, cancel="",
                 checked=None, aliases=None, context=(), timeout=0):
        self.title = _clean(title)
        self.context = [_clean(line) for line in context if str(line).strip()]
        self.cancel = cancel
        self.checked = None if checked is None else list(checked)
        self.aliases = aliases or {}
        self.timeout = timeout
        self.remaining = timeout
        self.groups = {}
        if options or entries is not None:
            pairs = numbered(options) if entries is None else list(entries)
            if not pairs or len({str(key) for key, _ in pairs}) != len(pairs):
                raise ValueError("菜单编号不能为空或重复")
            self.groups[self.title] = [(str(key), _clean(label), "") for key, label in pairs]
        else:
            for task in TASKS:
                self.groups.setdefault(task.category, []).append((str(task.id), task.title, task.slug))
        self.categories = list(self.groups)
        self.locations = {
            number: (page, row)
            for page, group in enumerate(self.groups.values())
            for row, (number, _, _) in enumerate(group)
        }
        self.page, self.row = self.locations.get(default, (0, 0))
        self.digits = ""
        self.retry = False

    @property
    def items(self):
        return self.groups[self.categories[self.page]]

    def press(self, key):
        """Return None to continue, an empty string to cancel, or an exact ID."""
        if key in ("escape", "\x04"):
            return self.cancel
        if key.lower() in ("q", "b", "-") and key.lower() in self.locations:
            return key.lower()
        if key.lower() in ("q", "b"):
            return self.cancel
        if key.lower() in self.aliases:
            key = self.aliases[key.lower()]
        if key in ("\r", "\n"):
            if self.invalid:
                self.retry = True
                return None
            if self.checked is not None:
                # Typed lists replace the old choices, including their order.
                return " ".join(self.digits.split() or self.checked)
            return self.items[self.row][0]
        if self.checked is not None and key in (" ", ","):
            if self.digits:
                if not self.digits.endswith(" "):
                    self.digits += " "
            elif key == " ":
                code = self.items[self.row][0]
                if code in self.checked:
                    self.checked.remove(code)
                else:
                    self.checked.append(code)
            return None
        if key in ("up", "down", "left", "right", "home", "end"):
            self.digits = ""
            if key in ("left", "right"):
                self.page = (self.page + (1 if key == "right" else -1)) % len(self.groups)
                self.row = 0
            elif key in ("home", "end"):
                self.row = 0 if key == "home" else len(self.items) - 1
            elif key == "up" and self.row == 0:
                self.page = (self.page - 1) % len(self.groups)
                self.row = len(self.items) - 1
            elif key == "down" and self.row == len(self.items) - 1:
                self.page = (self.page + 1) % len(self.groups)
                self.row = 0
            else:
                self.row += 1 if key == "down" else -1
        elif key in ("\x7f", "\b"):
            self.digits = self.digits[:-1]
        elif key == "\x15":
            self.digits = ""
        elif key.isascii() and key.isdecimal():
            self.digits = key if self.retry else (self.digits + key)[:128]
        else:
            return None
        self.retry = False
        last = self.digits.rsplit(" ", 1)[-1]
        if last in self.locations:
            self.page, self.row = self.locations[last]
        return None

    def detail(self):
        code, label, _ = self.items[self.row]
        return f"{code}) {label}"

    @property
    def invalid(self):
        codes = self.digits.split()
        return (any(code not in self.locations for code in codes)
                or len(set(codes)) != len(codes)
                or (self.checked == [] and not codes))

    def lines(self, columns, rows):
        """Compose a centered panel. Never write into the terminal's last column."""
        width = min(PANEL_WIDTH, max(1, columns - 2))
        number, _, slug = self.items[self.row]
        invalid = self.invalid
        if width < 34 or rows < 7:
            return [("bar", _fit(f"qbox  {self.digits or number}  Q 退出", width)),
                    ("", _fit("请放大终端，或直接输入编号", width))][:rows]
        main = len(self.groups) > 1
        group = self.categories[self.page]
        if main:
            tabs = "   ".join(f"[{name}]" if name == group else f" {name} " for name in self.categories)
            if sum(map(_cells, tabs)) > width - 4:
                tabs = f"←  {group}  →    {self.page + 1} / {len(self.groups)}"
        else:
            tabs = self.title.strip()
        header = "qbox   Quantum ESPRESSO" if main else "qbox   选择一项"
        if self.checked is not None:
            header = "qbox   空格勾选，可多选"
        right = f"{len(self.locations)} 项"
        lines = [("bar", _fit("  " + header, width - 8) + _fit(right, 8)),
                 ("accent", _fit("  " + tabs, width))]
        roomy = rows >= 12
        if roomy:
            lines.append(("", ""))
        capacity = rows - (8 if roomy else 5)
        info = self.context[:max(0, capacity - min(5, len(self.items)))]
        lines.extend(("dim", _fit("  " + line, width)) for line in info)
        capacity = min(max(map(len, self.groups.values())), capacity - len(info))
        top = max(0, min(self.row - capacity // 2, len(self.items) - capacity))
        for index in range(top, top + capacity):
            if index >= len(self.items):
                lines.append(("", ""))
                continue
            code, title, command = self.items[index]
            active = index == self.row and (not invalid or self.checked is not None)
            marked = active if self.checked is None else code in (self.digits.split() or self.checked)
            mark = (" > " if active else "   ") + ("[x]" if marked else "[ ]")
            text = f"{mark}  {code:>2}  {title}"
            if command and width >= 78:
                text = _fit(text, width - 23) + "  " + command
            lines.append(("focus" if active else "", _fit(text, width)))
        if roomy:
            lines.append(("", ""))
        if self.checked == [] and not self.digits:
            hint = "至少勾选一项，或按 Esc 放弃修改"
        elif invalid:
            fix = "请重新输入" if self.retry else "按退格修改"
            hint = f"编号 {self.digits} 无效，{fix}"
        else:
            position = f"输入 {self.digits}_" if self.digits else f"编号 {number}"
            if main:
                hint = f"{position}    qbox --task {slug}" if width >= 52 else f"{position}   {slug}"
            elif self.checked is not None:
                hint = "已选  " + (self.digits or " ".join(self.checked))
            elif self.remaining:
                hint = f"{position}    {self.remaining} 秒后使用默认项，按键停止计时"
            else:
                hint = f"{position}    Tab 查看原屏幕"
        lines.append(("warn" if invalid else "accent", _fit("  " + hint, width)))
        if roomy and main:
            note = "主要适用于 ibrav=0、长度单位为 angstrom 的文件" if width >= 50 else "适用条件  ibrav=0 / angstrom"
            lines.append(("dim", _fit("  " + note, width)))
        keys = "↑↓ 移动   " + ("←→ 分类   " if main else "") + "数字定位   Enter 确认   Esc/Q 退出"
        if self.checked is not None:
            keys = "↑↓ 移动   空格勾选   或直接输入多个编号   Enter 确认   Esc 取消"
        if width < 62:
            keys = "↑↓ " + ("←→ " if main else "") + "数字  Enter 确认  Q 退出"
        lines.append(("bar", _fit("  " + keys, width)))
        return lines


CANCEL = object()


class Field:
    """A single editable value in the same panel as a numbered menu."""

    timeout = 0

    def __init__(self, title, default="", kind="text", context=""):
        self.title = _clean(title).strip()
        self.context = [_clean(line).strip() for line in context.splitlines() if line.strip()]
        self.default = str(default)
        self.value = self.default
        self.pos = len(self.value)
        self.pristine = True
        self.error = ""
        self.kind = kind

    def press(self, key):
        if key in ("escape", "\x04"):
            return CANCEL
        if key in ("\n", "\r"):
            result = self.value.strip() or self.default
            if self.kind == "prefix":
                if not result:
                    self.error = "请填写计算文件前缀"
                    return None
                if not re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_.-]*", result) or ".." in result:
                    self.error = "前缀只能用字母、数字、_、- 和单个点，不能以点开头"
                    return None
            if self.kind == "positive" and not re.fullmatch(r"0*[1-9][0-9]*", result):
                self.error = "请输入正整数"
                return None
            return result
        if key in ("left", "right"):
            self.pos = min(len(self.value), max(0, self.pos + (1 if key == "right" else -1)))
        elif key in ("home", "\x01"):
            self.pos = 0
        elif key in ("end", "\x05"):
            self.pos = len(self.value)
        elif key in ("\x7f", "\b"):
            if self.pos:
                self.value = self.value[:self.pos - 1] + self.value[self.pos:]
                self.pos -= 1
        elif key == "delete":
            self.value = self.value[:self.pos] + self.value[self.pos + 1:]
        elif key == "\x15":
            self.value, self.pos = "", 0
        elif len(key) == 1 and key.isprintable():
            if self.pristine:
                self.value, self.pos = "", 0
            self.value = self.value[:self.pos] + key + self.value[self.pos:]
            self.pos += 1
        else:
            return None
        self.pristine = False
        self.error = ""
        return None

    def controls(self, width):
        # Keep the insertion point in view for long paths and wide characters.
        left = _clean(self.value[:self.pos])
        right = _clean(self.value[self.pos:])
        available = max(1, width - 7)
        if sum(map(_cells, left)) > available:
            left = "…" + _fit(left[::-1], available - 1).rstrip()[::-1]
        text = "  > " + left + "▏" + right
        if self.default:
            hint = "直接回车使用默认值，输入新值替换" if self.pristine else "默认值  " + _clean(self.default)
        else:
            hint = "输入后按 Enter 确认"
        if width < 65:
            hint = "回车使用默认值" if self.default and self.pristine else "←→ 编辑"
        return [("focus", _fit(text, width)),
                ("warn" if self.error else "dim", _fit("  " + (self.error or hint), width)),
                ("bar", _fit("  Enter 确认   Esc 返回   ←→ 移动   Ctrl+U 清空   Tab 查看原屏幕", width))]

    def lines(self, columns, rows):
        width = min(PANEL_WIDTH, max(1, columns - 2))
        caption = self.title
        wrapped = []
        # Reserve space for the input and resource lines on short terminals.
        title_rows = max(1, rows - 4 - len(self.context))
        while caption and len(wrapped) < title_rows:
            chunk = _fit(caption, max(2, width - 4)).rstrip()
            if not chunk:
                break
            wrapped.append(("accent", _fit("  " + chunk, width)))
            caption = caption[len(chunk):].lstrip()
        lines = [("bar", _fit("  qbox   参数输入", width)), *wrapped]
        controls = self.controls(width)
        if self.context:
            if rows < len(lines) + len(self.context) + len(controls) and not self.error:
                controls.pop(1)
            space = max(0, rows - len(lines) - len(controls))
            for text in self.context[:space]:
                lines.append(("", _fit("  " + text, width)))
        if rows >= 10 and len(lines) + len(controls) < rows:
            lines.append(("", ""))
        return (lines + controls)[:rows]

    def detail(self):
        return "\r\n  ".join([self.title + "  " + _clean(self.value), *self.context])


class TaskMenu(Menu):
    """Keep the selected calculation highlighted while editing its prefix."""

    def __init__(self, default_prefix="", *, batch_pdos=False):
        super().__init__()
        self.default_prefix = default_prefix
        self.batch_pdos = batch_pdos
        self.field = None

    def press(self, key):
        if self.field is not None:
            value = self.field.press(key)
            if value is CANCEL:
                self.field = None
                return None
            if value is not None:
                return self.items[self.row][0] + "\t" + value
            return None
        result = super().press(key)
        if not result:
            return result
        slug = self.items[self.row][2]
        if slug in ("scf", "bands", "ldos", "polarization", "optics") or (
                slug == "pdos" and not self.batch_pdos):
            self.digits = ""
            self.field = Field("计算文件前缀", self.default_prefix, "prefix")
            return None
        return result

    def lines(self, columns, rows):
        if self.field is None:
            return super().lines(columns, rows)
        if rows < 12 or columns < 48:
            return self.field.lines(columns, rows)
        lines = super().lines(columns, rows)
        width = min(PANEL_WIDTH, columns - 2)
        # The main panel reserves a spacer, two hints and a key bar.
        return lines[:-4] + [("accent", _fit("  计算文件前缀", width))] + self.field.controls(width)

    def detail(self):
        return self.field.detail() if self.field else super().detail()


def read_text(prompt, *, input_fn=input, default="", cancel=None):
    """Use the normal line reader for scripts and injected test readers."""
    if not enabled(input_fn):
        return input_fn(prompt)
    result = run(Field(prompt, default))
    if result is CANCEL:
        if cancel is None:
            raise EOFError
        return cancel
    return result


def _read_key():
    # Read exactly one key so the next workflow can consume pasted input.
    key = os.read(0, 1)
    if not key:
        return "escape"
    if key != b"\x1b":
        if key[0] >= 128:
            count = 1 if key[0] < 224 else 2 if key[0] < 240 else 3
            for _ in range(count):
                if not select.select([0], [], [], 0.12)[0]:
                    return "ignore"
                key += os.read(0, 1)
            return key.decode("utf-8", errors="replace")
        return key.decode("ascii")
    if not select.select([0], [], [], 0.12)[0]:
        return "escape"
    if os.read(0, 1) not in (b"[", b"O"):
        return "escape"
    sequence = b""
    while len(sequence) < 16 and select.select([0], [], [], 0.12)[0]:
        char = os.read(0, 1)
        sequence += char
        if b"@" <= char <= b"~":
            break
    return {b"A": "up", b"B": "down", b"C": "right", b"D": "left",
            b"H": "home", b"F": "end", b"3~": "delete", b"5~": "left", b"6~": "right"}.get(sequence, "ignore")


def _display(menu):
    styles = {"": "0", "bar": "1;37;44", "focus": "1;30;46", "accent": "1;36",
              "dim": "2", "warn": "1;33"}
    if os.environ.get("NO_COLOR"):
        styles.update(bar="7", focus="7", accent="1", warn="1")
    previous = []
    size = None
    redraw = True
    deadline = time.monotonic() + menu.timeout if menu.timeout else None
    while True:
        if deadline is not None:
            seconds = int(deadline - time.monotonic() + 1)
            if seconds <= 0:
                return menu.press("\n")
            if seconds != menu.remaining:
                menu.remaining = seconds
                redraw = True
        current = os.get_terminal_size(0)
        if redraw or current != size:
            width, height = current.columns or 80, current.lines or 24
            lines = menu.lines(width, height)
            left = max(2, (width - PANEL_WIDTH) // 2 + 1) if width >= 3 else 1
            top = (height - len(lines)) // 2 + 1
            frame = []
            if current != size:
                frame.append("\x1b[2J")
                previous = []
            for i, (style, text) in enumerate(lines):
                if i >= len(previous) or previous[i] != (style, text):
                    frame.append(f"\x1b[{top+i};{left}H\x1b[{styles[style]}m{text}\x1b[0m\x1b[K")
            sys.stderr.write("".join(frame))
            sys.stderr.flush()
            previous, size, redraw = lines, current, False
        if select.select([0], [], [], 0.25)[0]:
            deadline = None
            menu.remaining = 0
            key = _read_key()
            if key == "\t":
                sys.stderr.write(f"\x1b[0m\x1b[?1049l\x1b[?25h\r\n  {menu.detail()}\r\n  按任意键返回菜单")
                sys.stderr.flush()
                key = _read_key()
                sys.stderr.write("\r\x1b[K\x1b[?1049h\x1b[?25l")
                size = None
                if key not in ("\x03", "\x1a"):
                    continue
            if key in ("\x03", "\x1a"):
                raise KeyboardInterrupt
            result = menu.press(key)
            if result is not None:
                return result
            redraw = True


@contextmanager
def _terminal():
    saved = termios.tcgetattr(0)
    mode = termios.tcgetattr(0)
    mode[3] &= ~(termios.ECHO | termios.ICANON)
    # Keep Ctrl-C delivery to the entire foreground workflow. A detached PTY
    # has no foreground process group, so read its interrupt byte explicitly.
    try:
        foreground = os.tcgetpgrp(0)
    except OSError:
        foreground = 0
    if foreground <= 0:
        mode[3] &= ~termios.ISIG
    mode[6][termios.VMIN], mode[6][termios.VTIME] = 1, 0

    def interrupted(signum, frame):
        raise SystemExit(128 + signum)

    handlers = {}
    try:
        for sig in (signal.SIGHUP, signal.SIGTERM, signal.SIGTSTP):
            handlers[sig] = signal.signal(sig, interrupted)
        termios.tcsetattr(0, termios.TCSANOW, mode)
        sys.stderr.write("\x1b[?1049h\x1b[?25l")
        yield
    finally:
        for sig, handler in handlers.items():
            signal.signal(sig, handler)
        termios.tcsetattr(0, termios.TCSANOW, saved)
        sys.stderr.write("\x1b[0m\x1b[?25h\x1b[?1049l")
        sys.stderr.flush()


def run(menu):
    sys.stdout.flush()
    with _terminal():
        return _display(menu)


def main(args):
    if args and args[0] == "--tasks":
        menu = TaskMenu(args[1], batch_pdos=args[2] == "1")
    elif args and args[0] == "--field":
        menu = Field(*args[1:])
    elif args and args[0] == "--rows":
        _, title, cancel, default, timeout, shortcuts, *rows = args
        entries = []
        for row in rows:
            key, separator, label = row.strip().partition(")")
            if not separator or not (key.isascii() and key.isdigit()):
                raise ValueError("菜单缺少有效编号")
            entries.append((key, label.strip()))
        if cancel and cancel not in dict(entries):
            raise ValueError("菜单缺少返回项")
        aliases = dict(pair.split("=", 1) for pair in shortcuts.split())
        menu = Menu(title, entries=entries, cancel=cancel, default=default, aliases=aliases,
                    timeout=int(timeout) if timeout.isdecimal() else 0)
    else:
        menu = Menu(args[0], args[1:]) if args else Menu()
    try:
        answer = run(menu)
        if answer is CANCEL:
            return 125
        print(answer)
    except KeyboardInterrupt:
        return 130
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))

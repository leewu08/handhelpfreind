"""Handsfriend manual chat helper with optional timed opening messages."""
import json
import re
import ctypes
from ctypes import wintypes
import os
import queue
import shutil
import subprocess
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import ttk, messagebox

from playwright.sync_api import sync_playwright

URL = 'https://handsfriend.com/'
PORT = 9222
BASE = Path(os.getenv('LOCALAPPDATA', str(Path.home()))) / 'HandsfriendHelper'
PROFILE = BASE / 'chrome-profile'
CONFIG = BASE / 'settings_v08.json'
PRESETS_FILE = BASE / 'quick_replies.json'
DEFAULTS = {
    'reconnect_delay': 2,
    'auto_greeting': True,
    'stop_on_reply': True,
    'filter_enabled': False,
    'allowed_ages': ['19세 이하', '20~24세', '25~34세', '35~44세', '45세 이상'],
    'allowed_genders': ['남성', '여성'],
    'private_policy': 'skip',
    'messages': [
        {'text': '안녕하세요', 'delay': 3},
        {'text': '몇 살이신가요?', 'delay': 3},
        {'text': '저는 23살입니다', 'delay': 3},
    ],
}


REPLIES_PER_PAGE = 6


def reply_page_bounds(count, page):
    pages = max(1, (count + REPLIES_PER_PAGE - 1) // REPLIES_PER_PAGE)
    page = max(0, min(page, pages - 1))
    return page, pages, page * REPLIES_PER_PAGE, min(count, (page + 1) * REPLIES_PER_PAGE)


HOTKEY_OPTIONS = ['없음'] + [
    prefix + f'F{i}' for prefix in ('', 'Ctrl+', 'Alt+', 'Shift+', 'Ctrl+Shift+', 'Ctrl+Alt+')
    for i in range(1, 13)
]


def parse_hotkey(value):
    if value not in HOTKEY_OPTIONS or value == '없음':
        return None
    parts = value.split('+')
    flags = {'Alt': 0x0001, 'Ctrl': 0x0002, 'Shift': 0x0004}
    return (0x4000 | sum(flags[x] for x in parts[:-1]), 0x6F + int(parts[-1][1:]))


def load_presets(path=None):
    path = PRESETS_FILE if path is None else path
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
        if isinstance(data, dict) and isinstance(data.get('replies'), list):
            rows = []
            for item in data['replies']:
                if not isinstance(item, dict):
                    continue
                key = item.get('hotkey', '없음')
                rows.append({'text': str(item.get('text', '')),
                             'hotkey': key if key in HOTKEY_OPTIONS else '없음'})
            return bool(data.get('enabled', True)), rows
        if isinstance(data, list):
            return True, [{'text': str(x), 'hotkey': f'F{i+1}' if i < 12 else '없음'}
                          for i, x in enumerate(data)]
    except (OSError, ValueError, TypeError):
        pass
    texts = ['안녕하세요 ㅎㅎ', '뭐하고 계세요?', '반가워요~', '오늘 하루 어땠어요?'] + [''] * 8
    return True, [{'text': text, 'hotkey': f'F{i+1}'} for i, text in enumerate(texts)]


class HotkeyWorker(threading.Thread):
    """Own Win32 hotkeys on a dedicated thread, outside Tk's message pump."""
    def __init__(self, events):
        super().__init__(daemon=True)
        self.events = events
        self.requests = queue.Queue()

    def run(self):
        user32 = ctypes.WinDLL('user32', use_last_error=True)
        user32.RegisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT]
        user32.RegisterHotKey.restype = wintypes.BOOL
        user32.UnregisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int]
        user32.UnregisterHotKey.restype = wintypes.BOOL
        user32.PeekMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND,
                                        wintypes.UINT, wintypes.UINT, wintypes.UINT]
        user32.PeekMessageW.restype = wintypes.BOOL
        msg = wintypes.MSG()
        registered = {}
        generation = 0
        try:
            while True:
                try:
                    command = self.requests.get(timeout=0.025)
                except queue.Empty:
                    command = None
                if command == 'close':
                    break
                if command is not None:
                    generation, entries = command
                    for ident in registered:
                        user32.UnregisterHotKey(None, ident)
                    registered.clear()
                    # Discard messages belonging to the old assignments.
                    while user32.PeekMessageW(ctypes.byref(msg), None, 0x0312, 0x0312, 1):
                        pass
                    errors = {}
                    for idx, key in entries:
                        modifiers, vk = parse_hotkey(key)
                        ident = idx + 1
                        if user32.RegisterHotKey(None, ident, modifiers, vk):
                            registered[ident] = idx
                        else:
                            errors[idx] = ctypes.get_last_error()
                    self.events.put(('registered', generation, list(registered.values()), errors))
                while user32.PeekMessageW(ctypes.byref(msg), None, 0x0312, 0x0312, 1):
                    idx = registered.get(int(msg.wParam))
                    if idx is not None:
                        self.events.put(('pressed', generation, idx))
        finally:
            for ident in registered:
                user32.UnregisterHotKey(None, ident)


def typing_delay(text):
    # Fill first, then wait before clicking Send. Capped to avoid stale sends.
    return min(10.0, max(1.0, 1.0 + len(text) * 0.08))


def chrome_path():
    for p in [
        Path(os.getenv('PROGRAMFILES', 'C:/Program Files')) / 'Google/Chrome/Application/chrome.exe',
        Path(os.getenv('PROGRAMFILES(X86)', 'C:/Program Files (x86)')) / 'Google/Chrome/Application/chrome.exe',
        Path(os.getenv('LOCALAPPDATA', '')) / 'Google/Chrome/Application/chrome.exe',
    ]:
        if p.is_file():
            return str(p)
    return shutil.which('chrome')


def visible(loc):
    try:
        return loc.count() > 0 and loc.first.is_visible() and loc.first.is_enabled()
    except Exception:
        return False


def get_config():
    try:
        obj = json.loads(CONFIG.read_text(encoding='utf-8'))
        if isinstance(obj, dict):
            return {**DEFAULTS, **obj}
    except (OSError, ValueError, TypeError):
        pass
    return DEFAULTS.copy()


class App:
    def __init__(self, root):
        self.root = root
        self.root.title('Handsfriend 연결 도우미 v0.9.5')
        self.root.geometry('760x790')
        self.root.resizable(True, True)
        self.root.minsize(680, 250)
        self.commands = queue.Queue()
        self.thread = None
        self.closed = False
        self.ready = False
        self.auto = False
        self.launching = False
        config = get_config()
        self.status = tk.StringVar(value='Chrome 연결을 눌러주세요')
        self.reconnect = tk.StringVar(value=str(config.get('reconnect_delay', 2)))
        self.greeting = tk.BooleanVar(value=bool(config.get('auto_greeting', True)))
        self.stop_on_reply = tk.BooleanVar(value=bool(config.get('stop_on_reply', True)))
        self.filter_enabled = tk.BooleanVar(value=bool(config.get('filter_enabled', False)))
        self.age_options = ['19세 이하', '20~24세', '25~34세', '35~44세', '45세 이상']
        self.age_vars = {a: tk.BooleanVar(value=a in config.get('allowed_ages', self.age_options)) for a in self.age_options}
        self.gender_vars = {g: tk.BooleanVar(value=g in config.get('allowed_genders', ['남성', '여성'])) for g in ('남성', '여성')}
        self.private_policy = tk.StringVar(value=config.get('private_policy', 'skip'))
        self.rows = []
        enabled, saved_replies = load_presets()
        self.hotkeys_enabled = tk.BooleanVar(value=enabled)
        self.preset_rows = []
        self.applied_replies = []
        self.hotkey_events = queue.Queue()
        self.hotkey_generation = 0
        self.hotkey_worker = None
        self.hotkey_status = tk.StringVar(value='핫키 준비 중')

        top = ttk.Frame(root, padding=12)
        top.pack(fill='x')
        ttk.Label(top, text='Handsfriend · 자동 연결 및 시작 인사', font=('', 14, 'bold')).pack(pady=(0, 8))
        ttk.Label(top, textvariable=self.status, wraplength=520, justify='center').pack(pady=(0, 8))
        buttons = ttk.Frame(top)
        buttons.pack(fill='x')
        self.connect_btn = ttk.Button(buttons, text='1. Chrome 연결', command=self.connect)
        self.connect_btn.pack(side='left', expand=True, fill='x', padx=2)
        self.start_btn = ttk.Button(buttons, text='2. 자동 연결 시작', command=self.start, state='disabled')
        self.start_btn.pack(side='left', expand=True, fill='x', padx=2)
        self.stop_btn = ttk.Button(buttons, text='중지', command=self.stop, state='disabled')
        self.stop_btn.pack(side='left', expand=True, fill='x', padx=2)

        settings = self.collapsible_section(root, '자동화 설정')
        row = ttk.Frame(settings)
        row.pack(fill='x', pady=3)
        ttk.Label(row, text='대화 종료 후 재연결 대기').pack(side='left')
        ttk.Entry(row, textvariable=self.reconnect, width=7).pack(side='left', padx=8)
        ttk.Label(row, text='초').pack(side='left')
        ttk.Checkbutton(settings, text='연결 후 시작 인사 자동 전송', variable=self.greeting).pack(anchor='w', pady=2)
        ttk.Checkbutton(settings, text='상대방이 답장하면 남은 인사 중단', variable=self.stop_on_reply).pack(anchor='w', pady=2)
        ttk.Label(settings, text='각 지연시간은 직전 메시지 전송 후 기준 (첫 줄은 연결 후 기준)', foreground='gray').pack(anchor='w', pady=(4, 0))

        filters = self.collapsible_section(root, '자동 매칭 필터 · 나이 / 성별 / 비공개')
        ttk.Checkbutton(filters, text='자동 매칭 필터 사용', variable=self.filter_enabled).pack(anchor='w')
        ttk.Label(filters, text='허용 연령대 (복수 선택)').pack(anchor='w', pady=(7, 2))
        age_frame = ttk.Frame(filters)
        age_frame.pack(fill='x')
        for i, (age, var) in enumerate(self.age_vars.items()):
            ttk.Checkbutton(age_frame, text=age, variable=var).grid(row=i // 3, column=i % 3, sticky='w', padx=5)
        ttk.Label(filters, text='허용 성별 (복수 선택)').pack(anchor='w', pady=(7, 2))
        gender_frame = ttk.Frame(filters)
        gender_frame.pack(fill='x')
        for gender, var in self.gender_vars.items():
            ttk.Checkbutton(gender_frame, text=gender, variable=var).pack(side='left', padx=5)
        ttk.Label(filters, text='상대 프로필 비공개').pack(anchor='w', pady=(7, 2))
        ttk.Radiobutton(filters, text='자동 스킵', variable=self.private_policy, value='skip').pack(anchor='w')
        ttk.Radiobutton(filters, text='대화 허용', variable=self.private_policy, value='allow').pack(anchor='w')
        ttk.Label(filters, text='프로필 확인 2초 후 판정 · 확인 오류 시 자동 종료하지 않음', foreground='gray').pack(anchor='w')
        ttk.Button(filters, text='필터 설정 저장 / 적용', command=self.save_settings).pack(anchor='e', pady=(5, 0))

        holder = self.collapsible_section(root, '시작 메시지 (순서대로 전송)', expandable=True)
        self.msg_frame = ttk.Frame(holder)
        self.msg_frame.pack(fill='both', expand=True)
        actions = ttk.Frame(holder)
        actions.pack(fill='x', pady=(8, 0))
        ttk.Button(actions, text='+ 메시지 추가', command=lambda: self.add_row('', 3)).pack(side='left')
        ttk.Button(actions, text='설정 저장 / 적용', command=self.save_settings).pack(side='right')
        for m in config.get('messages', DEFAULTS['messages']):
            if isinstance(m, dict):
                self.add_row(str(m.get('text', '')), m.get('delay', 3))
        if not self.rows:
            self.add_row('', 3)
        quick = self.collapsible_section(root, '빠른 답장 · 문구 / 단축키 설정')
        header = ttk.Frame(quick)
        header.pack(fill='x')
        ttk.Checkbutton(header, text='전역 핫키 사용', variable=self.hotkeys_enabled,
                        command=self.toggle_hotkeys).pack(side='left')
        ttk.Label(header, textvariable=self.hotkey_status).pack(side='right')
        self.reply_page = 0
        self.reply_frame = ttk.Frame(quick)
        self.reply_frame.pack(fill='x', pady=5)
        self.reply_page_label = tk.StringVar(value='')
        self.reply_empty_label = ttk.Label(self.reply_frame, text='등록된 답장이 없습니다.')
        actions = ttk.Frame(quick)
        actions.pack(fill='x')
        ttk.Button(actions, text='+ 답장 추가', command=self.add_preset).pack(side='left')
        nav = ttk.Frame(actions)
        nav.pack(side='left', expand=True)
        self.reply_prev = ttk.Button(nav, text='◀ 이전', width=8, command=lambda: self.move_reply_page(-1))
        self.reply_prev.pack(side='left')
        ttk.Label(nav, textvariable=self.reply_page_label, width=22, anchor='center').pack(side='left')
        self.reply_next = ttk.Button(nav, text='다음 ▶', width=8, command=lambda: self.move_reply_page(1))
        self.reply_next.pack(side='left')
        for item in saved_replies:
            self.add_preset(item['text'], item['hotkey'], refresh=False)
        self.show_reply_page(0, resize=False)
        ttk.Button(actions, text='저장 / 핫키 적용', command=self.save_presets).pack(side='right')
        ttk.Label(quick, text='문구는 60자 이내 · 핫키 없음 선택 가능 · 변경 후 저장 / 적용',
                  foreground='gray').pack(anchor='w')
        ttk.Label(quick, text='전역 핫키는 다른 앱에서도 작동합니다. 필요 없으면 꺼주세요.',
                  foreground='gray').pack(anchor='w')
        if os.name == 'nt':
            self.hotkey_worker = HotkeyWorker(self.hotkey_events)
            self.hotkey_worker.start()
        self.apply_hotkeys(saved_replies)
        self.poll_hotkeys()
        ttk.Label(root, text='프로필·CAPTCHA는 직접 완료하세요. 실제 대화와 종료는 직접 진행합니다.\n사이트 이용규칙을 확인하고 과도한 반복 전송은 피하세요.', foreground='gray', justify='center').pack(pady=(0, 12))
        root.protocol('WM_DELETE_WINDOW', self.close)
        root.after_idle(self.fit_window_height)

    def collapsible_section(self, parent, title, expandable=False):
        """A section whose contents can be hidden without losing widget values."""
        outer = ttk.Frame(parent)
        outer.pack(fill='x', padx=12, pady=(0, 8))
        header = ttk.Frame(outer)
        header.pack(fill='x')
        body = ttk.Frame(outer, padding=(10, 8, 10, 8))
        expanded = tk.BooleanVar(value=True)

        def toggle():
            if expanded.get():
                body.pack_forget()
                expanded.set(False)
                toggle_btn.configure(text='▶  ' + title)
                self.root.after_idle(self.fit_window_height)
            else:
                body.pack(fill='x')
                expanded.set(True)
                toggle_btn.configure(text='▼  ' + title)
                self.root.after_idle(self.fit_window_height)

        toggle_btn = ttk.Button(header, text='▼  ' + title, command=toggle)
        toggle_btn.pack(fill='x')
        body.pack(fill='x')
        return body

    def fit_window_height(self):
        """Resize to the visible sections, avoiding an empty expanding center."""
        if self.closed:
            return
        self.root.update_idletasks()
        required = max(250, self.root.winfo_reqheight())
        screen_limit = max(300, self.root.winfo_screenheight() - 100)
        height = min(required, screen_limit)
        self.root.geometry(f'{max(760, self.root.winfo_width())}x{height}')

    def add_preset(self, text='', hotkey='없음', refresh=True):
        frame = ttk.Frame(self.reply_frame)
        row = {'frame': frame, 'text': tk.StringVar(value=text),
               'hotkey': tk.StringVar(value=hotkey), 'state': tk.StringVar(value='미적용')}
        row['number'] = ttk.Label(frame, width=4)
        row['number'].pack(side='left')
        ttk.Entry(frame, textvariable=row['text']).pack(side='left', fill='x', expand=True, padx=3)
        ttk.Combobox(frame, textvariable=row['hotkey'], values=HOTKEY_OPTIONS, width=16,
                     state='readonly').pack(side='left', padx=3)
        ttk.Label(frame, textvariable=row['state'], width=11).pack(side='left')
        ttk.Button(frame, text='전송', width=5,
                   command=lambda: self.send_preset_text(row['text'].get())).pack(side='left', padx=2)
        ttk.Button(frame, text='삭제', width=5,
                   command=lambda: self.remove_preset(row)).pack(side='left', padx=2)
        self.preset_rows.append(row)
        self.renumber_presets()
        if refresh:
            self.show_reply_page((len(self.preset_rows)-1) // REPLIES_PER_PAGE)

    def show_reply_page(self, page, resize=True):
        current, pages, start, end = reply_page_bounds(len(self.preset_rows), page)
        self.reply_page = current
        self.reply_empty_label.pack_forget()
        for row in self.preset_rows:
            row['frame'].pack_forget()
        for row in self.preset_rows[start:end]:
            row['frame'].pack(fill='x', pady=2)
        if not self.preset_rows:
            self.reply_empty_label.pack(anchor='w', pady=6)
        self.reply_page_label.set(f'{current+1} / {pages} 페이지 · 총 {len(self.preset_rows)}개')
        self.reply_prev.configure(state='normal' if current > 0 else 'disabled')
        self.reply_next.configure(state='normal' if current < pages-1 else 'disabled')
        if resize:
            self.root.after_idle(self.fit_window_height)

    def move_reply_page(self, delta):
        self.show_reply_page(self.reply_page + delta)

    def renumber_presets(self):
        for idx, row in enumerate(self.preset_rows, 1):
            row['number'].configure(text=str(idx))

    def remove_preset(self, row):
        self.preset_rows.remove(row)
        row['frame'].destroy()
        self.renumber_presets()
        self.show_reply_page(self.reply_page)
        # Old assignments must not target a deleted or shifted row.
        self.hotkey_generation += 1
        self.applied_replies = []
        if self.hotkey_worker:
            self.hotkey_worker.requests.put((self.hotkey_generation, []))
        self.hotkey_status.set('변경됨 · 저장 / 적용 필요')
        for item in self.preset_rows:
            item['state'].set('미적용')

    def preset_snapshot(self):
        replies = []
        used = set()
        for idx, row in enumerate(self.preset_rows, 1):
            text = row['text'].get().strip()
            key = row['hotkey'].get()
            if len(text) > 60:
                raise ValueError(f'{idx}번 문구는 60자 이하여야 합니다.')
            if key not in HOTKEY_OPTIONS:
                raise ValueError(f'{idx}번 핫키를 확인하세요.')
            if text and key != '없음':
                if key in used:
                    raise ValueError(f'중복 핫키: {key}')
                used.add(key)
            replies.append({'text': text, 'hotkey': key})
        return replies

    def save_presets(self):
        try:
            replies = self.preset_snapshot()
            BASE.mkdir(parents=True, exist_ok=True)
            tmp = PRESETS_FILE.with_suffix('.tmp')
            tmp.write_text(json.dumps({'enabled': self.hotkeys_enabled.get(), 'replies': replies},
                                      ensure_ascii=False, indent=2), encoding='utf-8')
            tmp.replace(PRESETS_FILE)
        except (ValueError, OSError) as exc:
            messagebox.showerror('빠른 답장 설정 오류', str(exc))
            return False
        self.apply_hotkeys(replies)
        self.status.set('빠른 답장 저장 완료')
        return True

    def toggle_hotkeys(self):
        if self.hotkeys_enabled.get():
            if not self.save_presets():
                self.hotkeys_enabled.set(False)
                self.apply_hotkeys([])
        else:
            # Disable immediately, even with invalid unsaved edits.
            self.apply_hotkeys([])
            self.save_presets()

    def apply_hotkeys(self, replies):
        self.hotkey_generation += 1
        self.applied_replies = [dict(item) for item in replies]
        entries = [(i, item['hotkey']) for i, item in enumerate(replies)
                   if item['text'] and item['hotkey'] != '없음' and self.hotkeys_enabled.get()]
        for row in self.preset_rows:
            row['state'].set('대기' if self.hotkeys_enabled.get() else '꺼짐')
        if self.hotkey_worker:
            self.hotkey_status.set('등록 중' if entries else '등록할 핫키 없음')
            self.hotkey_worker.requests.put((self.hotkey_generation, entries))
        else:
            self.hotkey_status.set('Windows에서만 지원')
            for row in self.preset_rows:
                row['state'].set('지원 안 됨')

    def send_preset_text(self, text):
        if not self.ready:
            self.status.set('먼저 Chrome을 연결해 주세요.')
            return
        text = text.strip()
        if not text or len(text) > 60:
            self.status.set('빠른 답장 문구는 1~60자여야 합니다.')
            return
        self.commands.put(('preset', text))
        self.status.set('빠른 답장 요청 · 입력창 확인 중')

    def poll_hotkeys(self):
        if self.closed:
            return
        try:
            while True:
                kind, generation, *data = self.hotkey_events.get_nowait()
                if generation != self.hotkey_generation:
                    continue
                if kind == 'pressed':
                    idx, = data
                    if self.hotkeys_enabled.get() and idx < len(self.applied_replies):
                        self.send_preset_text(self.applied_replies[idx]['text'])
                elif kind == 'registered':
                    ok, errors = data
                    wanted = len(ok) + len(errors)
                    self.hotkey_status.set(f'{len(ok)}/{wanted}개 등록' if self.hotkeys_enabled.get()
                                           else '핫키 꺼짐')
                    for idx, row in enumerate(self.preset_rows):
                        row['state'].set('등록 완료' if idx in ok else
                                         f'실패({errors[idx]})' if idx in errors else '미등록')
        except queue.Empty:
            pass
        self.root.after(50, self.poll_hotkeys)

    def add_row(self, text, delay):
        if len(self.rows) >= 12:
            messagebox.showinfo('안내', '시작 메시지는 최대 12개까지 등록할 수 있습니다.')
            return
        frame = ttk.Frame(self.msg_frame)
        frame.pack(fill='x', pady=4)
        label = ttk.Label(frame, text=f'{len(self.rows)+1}.', width=3)
        label.pack(side='left')
        text_var = tk.StringVar(value=text)
        delay_var = tk.StringVar(value=str(delay))
        ttk.Entry(frame, textvariable=text_var).pack(side='left', fill='x', expand=True, padx=(0, 5))
        ttk.Entry(frame, textvariable=delay_var, width=5).pack(side='left')
        ttk.Label(frame, text='초').pack(side='left', padx=(3, 6))
        ttk.Button(frame, text='삭제', width=5, command=lambda: self.remove_row(frame)).pack(side='left')
        self.rows.append((frame, label, text_var, delay_var))

    def remove_row(self, frame):
        if len(self.rows) <= 1:
            messagebox.showinfo('안내', '메시지 입력칸은 최소 1개 유지됩니다.')
            return
        self.rows = [r for r in self.rows if r[0] is not frame]
        frame.destroy()
        for i, r in enumerate(self.rows, 1):
            r[1].configure(text=f'{i}.')

    def config_snapshot(self):
        try:
            reconnect = float(self.reconnect.get())
            if not 0 <= reconnect <= 300:
                raise ValueError()
            messages = []
            for _, _, text_var, delay_var in self.rows:
                text = text_var.get().strip()
                delay = float(delay_var.get())
                if not 0 <= delay <= 300:
                    raise ValueError()
                if text:
                    messages.append({'text': text, 'delay': delay})
            if self.greeting.get() and not messages:
                raise ValueError()
            return {'reconnect_delay': reconnect, 'auto_greeting': self.greeting.get(),
                    'stop_on_reply': self.stop_on_reply.get(), 'messages': messages,
                    'filter_enabled': self.filter_enabled.get(),
                    'allowed_ages': [a for a, v in self.age_vars.items() if v.get()],
                    'allowed_genders': [g for g, v in self.gender_vars.items() if v.get()],
                    'private_policy': self.private_policy.get()}
        except (ValueError, tk.TclError):
            messagebox.showerror('설정 오류', '대기시간은 0~300초 숫자로 입력하고, 자동 인사 사용 시 메시지를 1개 이상 입력하세요.')
            return None

    def save_settings(self):
        cfg = self.config_snapshot()
        if cfg is None:
            return None
        try:
            BASE.mkdir(parents=True, exist_ok=True)
            CONFIG.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding='utf-8')
        except OSError as exc:
            messagebox.showerror('저장 오류', str(exc))
            return None
        self.commands.put(('config', cfg))
        self.status.set('설정 저장 및 적용 완료 · 다음 연결부터 인사 시퀀스 적용')
        return cfg

    def ui(self, status=None, ready=None, auto=None, launching=None):
        def apply():
            if self.closed:
                return
            if status is not None:
                self.status.set(status)
            if ready is not None:
                self.ready = ready
            if auto is not None:
                self.auto = auto
            if launching is not None:
                self.launching = launching
            self.connect_btn.configure(state='disabled' if self.launching or self.ready else 'normal')
            self.start_btn.configure(state='normal' if self.ready and not self.auto else 'disabled')
            self.stop_btn.configure(state='normal' if self.ready and self.auto else 'disabled')
        if not self.closed:
            try:
                self.root.after(0, apply)
            except RuntimeError:
                pass

    def connect(self):
        if self.thread and self.thread.is_alive():
            return
        if self.save_settings() is None:
            return
        self.launching = True
        self.connect_btn.configure(state='disabled')
        self.status.set('Chrome 연결 중…')
        self.thread = threading.Thread(target=self.worker, daemon=True)
        self.thread.start()

    def start(self):
        if self.ready and not self.auto:
            if self.save_settings() is None:
                return
            self.commands.put('start')
            self.ui('자동 연결 시작 요청됨', auto=True)

    def stop(self):
        if self.ready:
            self.commands.put('stop')
            self.ui('자동 연결 중지됨 · Chrome은 유지', auto=False)

    def close(self):
        self.closed = True
        if self.hotkey_worker:
            self.hotkey_worker.requests.put('close')
            self.hotkey_worker.join(timeout=0.4)
        self.commands.put('quit')
        self.root.destroy()

    def worker(self):
        browser = None
        auto = False
        cfg = get_config()
        phase = 'unknown'  # unknown, finding, chatting, ended
        ended_since = None
        connected_since = None
        next_msg = 0
        next_due = None
        seen_inbound = 0
        active_sequence = []
        active_stop_on_reply = True
        greeting_cancelled = False
        last_click = 0
        last_status = ''
        pending = None  # {'text', 'due', 'kind', 'session'}
        session = 0
        first_due = None
        filter_decision = None
        filter_deadline = None
        active_filter = {}
        try:
            with sync_playwright() as p:
                try:
                    browser = p.chromium.connect_over_cdp(f'http://127.0.0.1:{PORT}', timeout=2500)
                except Exception:
                    chrome = chrome_path()
                    if not chrome:
                        raise RuntimeError('Chrome 설치 경로를 찾지 못했습니다.')
                    PROFILE.mkdir(parents=True, exist_ok=True)
                    subprocess.Popen([chrome, f'--remote-debugging-port={PORT}',
                                      f'--user-data-dir={PROFILE}', '--no-first-run', URL],
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                    for _ in range(25):
                        time.sleep(0.4)
                        try:
                            browser = p.chromium.connect_over_cdp(f'http://127.0.0.1:{PORT}', timeout=1500)
                            break
                        except Exception:
                            pass
                    if browser is None:
                        raise RuntimeError('Chrome 연결 실패: 디버깅 포트 9222를 확인해 주세요.')
                context = browser.contexts[0] if browser.contexts else browser.new_context()
                pages = [pg for pg in context.pages if 'handsfriend.com' in pg.url]
                page = pages[0] if pages else context.new_page()
                if not pages:
                    page.goto(URL, wait_until='domcontentloaded', timeout=30000)
                self.ui('Chrome 연결됨 · 사이트 준비 후 자동 연결 시작', ready=True, launching=False)
                while True:
                    try:
                        while True:
                            cmd = self.commands.get_nowait()
                            if cmd == 'quit':
                                return
                            if isinstance(cmd, tuple) and cmd[0] == 'config':
                                cfg = cmd[1]
                                # New configuration applies to next conversation, not mid-sequence.
                            elif isinstance(cmd, tuple) and cmd[0] == 'preset':
                                text = cmd[1]
                                if phase == 'chatting':
                                    if pending and pending['kind'] == 'preset':
                                        self.ui('이미 빠른 답장이 예약되어 있습니다. 전송 또는 입력 수정 후 다시 시도하세요.')
                                        continue
                                    # Cancel an earlier pending automatic greeting; user request takes priority.
                                    if pending and pending['kind'] == 'greeting':
                                        self.clear_owned_input(page, pending['text'])
                                    pending = None
                                    next_due = None
                                    greeting_cancelled = True
                                    if self.fill_message(page, text):
                                        pending = {'text': text, 'due': time.monotonic() + typing_delay(text),
                                                   'kind': 'preset', 'session': session}
                                        self.ui(f'빠른 답장 입력 완료 · {typing_delay(text):.1f}초 후 자동 전송')
                                    else:
                                        self.ui('입력창이 비어 있고 대화 중일 때만 빠른 답장을 예약할 수 있습니다.')
                                else:
                                    self.ui('상대와 연결된 상태에서만 빠른 답장을 보낼 수 있습니다.')
                            elif cmd == 'stop':
                                auto = False
                                next_due = None
                                greeting_cancelled = True
                                if pending and pending['kind'] == 'greeting':
                                    self.clear_owned_input(page, pending['text'])
                                    pending = None
                                self.ui('자동 연결 중지됨', auto=False)
                            elif cmd == 'start':
                                auto = True
                                # Avoid sending opening lines in the middle of an existing conversation.
                                if phase == 'chatting':
                                    greeting_cancelled = True
                                self.ui('자동 연결 활성화', auto=True)
                    except queue.Empty:
                        pass
                    if page.is_closed():
                        self.ui('탭이 닫혔습니다. 다시 연결해 주세요.', ready=False, auto=False)
                        return
                    # Keep observing connection state even when auto matchmaking is off.
                    # Otherwise quick replies cannot work during manual conversations.
                    if not auto and phase != 'chatting':
                        try:
                            if visible(page.get_by_text('상대와 연결됨', exact=False)):
                                phase = 'chatting'
                                session += 1
                                pending = None
                            else:
                                phase = 'unknown'
                        except Exception:
                            phase = 'unknown'
                    now = time.monotonic()
                    try:
                        if pending:
                            connected_now = visible(page.get_by_text('상대와 연결됨', exact=False))
                            current = self.input_text(page)
                            if not connected_now or current != pending['text'] or pending['session'] != session:
                                pending = None  # Never overwrite manual edits or send to a new partner.
                                self.ui('예약 전송 취소됨 · 입력 변경 또는 연결 종료')
                            elif now >= pending['due']:
                                kind = pending['kind']
                                if self.click_send_if_matching(page, pending['text']):
                                    self.ui('빠른 답장 전송 완료' if kind == 'preset' else '시작 인사 전송 완료')
                                    if kind == 'greeting':
                                        next_msg += 1
                                        next_due = now + float(active_sequence[next_msg]['delay']) if next_msg < len(active_sequence) else None
                                else:
                                    # Background tabs can reject Playwright's actionability checks.
                                    # Retry briefly while the same text and chat session remain valid.
                                    attempts = pending.get('attempts', 0) + 1
                                    if attempts <= 5 and self.input_text(page) == pending['text']:
                                        pending['attempts'] = attempts
                                        pending['due'] = time.monotonic() + 0.8
                                        self.ui(f'전송 버튼 재확인 중 ({attempts}/5)')
                                    else:
                                        if kind == 'greeting':
                                            greeting_cancelled = True
                                            next_due = None
                                        pending = None
                                        self.ui('예약 전송 실패 · 전송 버튼 상태를 확인해 주세요')
                                if pending and pending.get('due', 0) <= now:
                                    pending = None
                        if not auto:
                            # Do not initiate matchmaking; continue to monitor an existing chat.
                            if not visible(page.get_by_text('상대와 연결됨', exact=False)):
                                phase = 'unknown'
                                pending = None
                            time.sleep(0.3)
                            continue
                        setup = page.get_by_role('button', name='설정하고 시작하기', exact=True)
                        if visible(setup):
                            status = '프로필·CAPTCHA를 직접 완료해 주세요'
                        else:
                            dismiss = page.get_by_text('7일간 보지 않기', exact=True)
                            if visible(dismiss):
                                dismiss.first.click(timeout=1500)
                                status = '커뮤니티 안내창 닫음'
                            else:
                                ended = page.get_by_text('대화가 종료됐어요.', exact=False)
                                reconnect = page.get_by_role('button', name='새로운 상대 찾기', exact=True)
                                find = page.get_by_role('button', name='상대 찾기', exact=True)
                                home = page.get_by_role('link', name='1:1 채팅 시작하기', exact=True)
                                # Require explicit connected-state text; never infer from a text input alone.
                                connected = page.get_by_text('상대와 연결됨', exact=False)
                                if visible(ended) and visible(reconnect):
                                    if phase != 'ended':
                                        phase = 'ended'
                                        ended_since = now
                                        connected_since = None
                                        next_due = None
                                        greeting_cancelled = True
                                        pending = None
                                        next_msg = 0
                                    wait = float(cfg['reconnect_delay']) - (now - ended_since)
                                    if wait <= 0 and now - last_click >= 3:
                                        reconnect.first.click(timeout=2000)
                                        last_click = now
                                        phase = 'finding'
                                        status = '새로운 상대 찾기 클릭'
                                    else:
                                        status = f'대화 종료 · 재연결까지 {max(0, wait):.1f}초'
                                elif visible(connected):
                                    if phase != 'chatting':
                                        phase = 'chatting'
                                        session += 1
                                        pending = None
                                        connected_since = now
                                        next_msg = 0
                                        greeting_cancelled = False
                                        active_filter = dict(cfg)
                                        filter_decision = None if active_filter.get('filter_enabled') else 'allow'
                                        filter_deadline = now + 2.0
                                        active_sequence = list(cfg.get('messages', [])) if cfg.get('auto_greeting') else []
                                        active_stop_on_reply = bool(cfg.get('stop_on_reply'))
                                        next_due = now + float(active_sequence[0]['delay']) if active_sequence else None
                                        # Detect incoming chat messages conservatively; site DOM may vary.
                                        seen_inbound = self.inbound_count(page)
                                    if filter_decision is None:
                                        profile = self.read_partner_profile(page)
                                        if profile['state'] == 'public':
                                            age, gender = profile['age'], profile['gender']
                                            if age not in active_filter.get('allowed_ages', []) or gender not in active_filter.get('allowed_genders', []):
                                                filter_decision = 'skip'
                                            else:
                                                filter_decision = 'allow'
                                        elif profile['state'] == 'private' and now >= filter_deadline:
                                            filter_decision = 'skip' if active_filter.get('private_policy') == 'skip' else 'allow'
                                        elif profile['state'] == 'error':
                                            filter_decision = 'error'
                                        elif now >= filter_deadline:
                                            filter_decision = 'skip' if active_filter.get('private_policy') == 'skip' else 'allow'
                                        if filter_decision == 'skip':
                                            greeting_cancelled = True
                                            next_due = None
                                            if self.end_chat_if_safe(page):
                                                status = '필터 불일치 / 비공개 · 대화 종료 후 재매칭'
                                            else:
                                                filter_decision = 'error'
                                                status = '필터 스킵 실패 · 직접 확인 필요'
                                        elif filter_decision == 'error':
                                            greeting_cancelled = True
                                            next_due = None
                                            status = '프로필 확인 오류 · 자동 인사 및 종료 중단'
                                        elif filter_decision is None:
                                            status = '상대 프로필 확인 중'
                                    if filter_decision == 'allow' and active_stop_on_reply and self.inbound_count(page) > seen_inbound:
                                        greeting_cancelled = True
                                        next_due = None
                                        if pending and pending['kind'] == 'greeting':
                                            self.clear_owned_input(page, pending['text'])
                                            pending = None
                                    if filter_decision == 'allow' and not greeting_cancelled and pending is None and next_due is not None and now >= next_due:
                                        if next_msg < len(active_sequence):
                                            sent_text = active_sequence[next_msg]['text']
                                            if self.fill_message(page, sent_text):
                                                pending = {'text': sent_text, 'due': now + typing_delay(sent_text),
                                                           'kind': 'greeting', 'session': session}
                                                next_due = None
                                                status = f'시작 인사 입력됨 · {typing_delay(sent_text):.1f}초 후 전송'
                                            else:
                                                next_due = None
                                                greeting_cancelled = True
                                                status = '메시지 입력칸을 확인할 수 없어 자동 인사를 중단함'
                                        else:
                                            next_due = None
                                            status = '시작 인사 완료 · 직접 대화 중'
                                    elif filter_decision == 'allow':
                                        status = '상대와 연결됨 · 전송 대기 중' if pending else '상대와 연결됨 · 직접 대화 중'
                                elif visible(find):
                                    if phase != 'finding' and now - last_click >= 3:
                                        find.first.click(timeout=2000)
                                        last_click = now
                                        phase = 'finding'
                                        status = '상대 찾기 클릭'
                                    else:
                                        status = '상대 연결 대기 중'
                                elif visible(home):
                                    if now - last_click >= 3:
                                        home.first.click(timeout=2000)
                                        last_click = now
                                        phase = 'finding'
                                        status = '채팅 시작 화면으로 이동'
                                    else:
                                        status = '채팅 시작 화면 대기 중'
                                else:
                                    status = '사이트 화면 확인 중 · 직접 대화는 수동'
                        if status != last_status:
                            self.ui(status)
                            last_status = status
                    except Exception as exc:
                        self.ui('화면 처리 오류: ' + str(exc)[:130])
                    time.sleep(0.35)
        except Exception as exc:
            err = str(exc)
            self.ui('연결 오류: ' + err[:160], ready=False, auto=False, launching=False)
            if not self.closed:
                try:
                    self.root.after(0, lambda: messagebox.showerror('연결 오류', err))
                except RuntimeError:
                    pass
        finally:
            if browser:
                try:
                    browser.close()
                except Exception:
                    pass
            self.ui(ready=False, auto=False, launching=False)

    @staticmethod
    def read_partner_profile(page):
        """Only inspect visible partner-profile text, never infer from own profile."""
        try:
            loc = page.get_by_text(re.compile(r'상대\\s*프로필'), exact=False)
            texts = [loc.nth(i).inner_text(timeout=500) for i in range(min(loc.count(), 5))
                     if loc.nth(i).is_visible()]
            if not texts:
                return {'state': 'private'}
            combined = ' '.join(texts)
            ages = ['19세 이하', '20~24세', '25~34세', '35~44세', '45세 이상']
            age = next((a for a in ages if a.replace(' ', '') in combined.replace(' ', '')), None)
            gender = next((g for g in ('남성', '여성') if g in combined), None)
            if age and gender:
                return {'state': 'public', 'age': age, 'gender': gender}
            return {'state': 'error'}
        except Exception:
            return {'state': 'error'}

    @staticmethod
    def end_chat_if_safe(page):
        """Never click a send button, and never discard a manually typed message."""
        try:
            return bool(page.evaluate("""() => {
                const input = document.querySelector('#chat_field');
                const button = document.querySelector('#send_btn');
                if (!input || !button || input.value.trim()) return false;
                if (button.disabled || button.textContent.trim() !== '종료') return false;
                button.click();
                return true;
            }"""))
        except Exception:
            return False

    @staticmethod
    def inbound_count(page):
        # Site-specific incoming message DOM isn't yet verified. A conservative
        # selector: only count explicitly labelled incoming messages.
        try:
            return page.locator('[data-role="incoming"], [data-sender="other"], .message.incoming').count()
        except Exception:
            return 0

    @staticmethod
    def input_text(page):
        try:
            return page.locator('#chat_field').input_value(timeout=800)
        except Exception:
            return None

    @staticmethod
    def clear_owned_input(page, text):
        try:
            inp = page.locator('#chat_field')
            if inp.input_value(timeout=800) == text:
                inp.fill('', timeout=800)
        except Exception:
            pass

    @staticmethod
    def fill_message(page, text):
        try:
            inp = page.locator('#chat_field')
            if len(text) > 60 or not visible(inp) or inp.input_value(timeout=800):
                return False
            inp.fill(text, timeout=1500)
            return inp.input_value(timeout=800) == text
        except Exception:
            return False

    @staticmethod
    def click_send_if_matching(page, text):
        # Use an atomic DOM-side check/click so the Chrome tab need not be focused.
        # Never click when the button says '종료' (end conversation).
        try:
            return bool(page.evaluate("""expected => {
                const input = document.querySelector('#chat_field');
                const button = document.querySelector('#send_btn');
                if (!input || !button || input.value !== expected) return false;
                if (!document.body.contains(input) || !document.body.contains(button)) return false;
                if (button.disabled || button.textContent.trim() !== '전송') return false;
                button.click();
                return true;
            }""", text))
        except Exception:
            return False

    @staticmethod
    def send_message(page, text):
        # Confirmed from the site's live chat HTML: the same button toggles
        # between "종료" (end chat) and "전송" (send).
        chat_input = page.locator('#chat_field')
        send_btn = page.locator('#send_btn')
        try:
            if not visible(chat_input) or not visible(send_btn):
                return False
            # Never overwrite a message the user is composing.
            if chat_input.input_value(timeout=1500).strip():
                return False
            if len(text) > 60:
                return False  # HTML maxlength=60; avoid silently truncating.
            chat_input.fill(text, timeout=2000)
            # The button is also the END CHAT button when no text is present.
            # Do not click it unless its current label is explicitly "전송".
            if send_btn.inner_text(timeout=1500).strip() != '전송' or not send_btn.is_enabled():
                return False
            send_btn.click(timeout=2000)
            return True
        except Exception:
            return False


if __name__ == '__main__':
    root = tk.Tk()
    App(root)
    root.mainloop()

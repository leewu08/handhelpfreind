"""Handsfriend manual chat helper with optional timed opening messages."""
import json
import math
import io
import wave
import struct
import random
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
from tkinter import ttk, messagebox, filedialog

from playwright.sync_api import sync_playwright

URL = 'https://handsfriend.com/'
PORT = 9222
BASE = Path(os.getenv('LOCALAPPDATA', str(Path.home()))) / 'HandsfriendHelper'
PROFILE = BASE / 'chrome-profile'
CONFIG = BASE / 'settings_v08.json'
PRESETS_FILE = BASE / 'quick_replies.json'
SOUNDS_FILE = BASE / 'sounds.json'
SOUND_DIR = BASE / 'sounds'
LAYOUT_FILE = BASE / 'layout.json'

def load_layout():
    try:
        data = json.loads(LAYOUT_FILE.read_text(encoding='utf-8'))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}

def install_game_wavs():
    SOUND_DIR.mkdir(parents=True, exist_ok=True)
    for name in GAME_TONES:
        path = SOUND_DIR / (name.replace('게임 · ', 'Game_') + '.wav')
        if not path.exists(): path.write_bytes(game_sound(name))

def tone_names():
    return list(TONES) + list(GAME_TONES) + ['WAV: ' + p.name for p in sorted(SOUND_DIR.glob('*.wav'))]
DEFAULTS = {
    'reconnect_delay': 2,
    'filter_skip_delay': 2,
    'auto_greeting': True,
    'stop_on_reply': True,
    'filter_enabled': False,
    'allowed_ages': ['19세 이하', '20~24세', '25~34세', '35~44세', '45세 이상'],
    'allowed_genders': ['남성', '여성'],
    'private_policy': 'skip',
    'exit_keywords_enabled': False,
    'exit_keyword_delay': 2,
    'exit_keywords': '',
    'messages': [
        {'text': '안녕하세요', 'delay': 3},
        {'text': '몇 살이신가요?', 'delay': 3},
        {'text': '저는 23살입니다', 'delay': 3},
    ],
}


HOTKEY_OPTIONS = ['없음'] + [
    prefix + key for prefix in ('', 'Ctrl+', 'Alt+', 'Shift+', 'Ctrl+Shift+', 'Ctrl+Alt+')
    for key in [*(f'F{i}' for i in range(1, 13)), *(f'Num{i}' for i in range(10))]
] + [prefix + str(i) for prefix in ('Ctrl+', 'Alt+', 'Ctrl+Shift+', 'Ctrl+Alt+')
     for i in range(10)]


def parse_hotkey(value):
    if value not in HOTKEY_OPTIONS or value == '없음':
        return None
    parts = value.split('+')
    flags = {'Alt': 0x0001, 'Ctrl': 0x0002, 'Shift': 0x0004}
    key = parts[-1]
    vk = (0x6F + int(key[1:]) if key.startswith('F') else
          0x60 + int(key[3:]) if key.startswith('Num') else 0x30 + int(key))
    return (0x4000 | sum(flags[x] for x in parts[:-1]), vk)


TONES = {'짧은 삑': [(880, 100)], '두 번': [(660, 100), (880, 130)],
         '높은 음': [(1200, 160)], '낮은 음': [(480, 180)], '상승음': [(523,100),(659,100),(784,180)], '하강음': [(784,100),(659,100),(523,180)], '긴 알림': [(880,450)], '세 번': [(880,100)]*3, '벨': [(1047,120),(1319,220)]}
GAME_TONES = {
    '게임 · RPG 메시지': ([659, 988, 1319], .075, 'bell'),
    '게임 · 메뉴 선택': ([880, 1175], .045, 'chip'),
    '게임 · 퀘스트 완료': ([523, 659, 784, 1047], .12, 'bell'),
    '게임 · 취소': ([440, 294], .09, 'chip'),
    '게임 · 경고': ([392, 330, 392], .13, 'chip'),
    '게임 · 스킬 발동': ([330, 660, 990, 1320], .065, 'sweep'),
    '게임 · 레벨업': ([523, 659, 784, 1047, 1319], .11, 'bell'),
    '게임 · SF 알림': ([1200, 850, 1500], .085, 'sweep'),
    '게임 · 아이템 획득': ([784, 1047, 1568], .09, 'bell'),
}

def game_sound(tone):
    notes, duration, style = GAME_TONES[tone]
    rate = 22050
    samples = bytearray()
    for idx, freq in enumerate(notes):
        length = duration * (1.8 if idx == len(notes)-1 else 1)
        for i in range(int(rate * length)):
            t = i / rate
            env = min(1, t / .006) * math.exp(-3.5*t/length) * min(1, (length-t)/.012)
            phase = 2*math.pi*freq*t
            if style == 'bell':
                val = .65*math.sin(phase) + .23*math.sin(phase*2.01) + .12*math.sin(phase*3.02)
            elif style == 'chip':
                val = .7*math.sin(phase) + .2*math.sin(phase*3) + .1*math.sin(phase*5)
            else:
                val = .75*math.sin(phase*(1+.7*t/length)) + .25*math.sin(phase*2)
            samples.extend(struct.pack('<h', int(13000*env*val)))
    out = io.BytesIO()
    with wave.open(out, 'wb') as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(rate)
        wav.writeframes(samples)
    return out.getvalue()

SOUND_DEFAULTS = {'hotkey_enabled': True, 'chat_enabled': True,
                  'hotkey_tone': '짧은 삑', 'chat_tone': '두 번', 'greeting_enabled': True, 'greeting_tone': '높은 음', 'filter_enabled': True, 'filter_tone': '낮은 음', 'keyword_enabled': True, 'keyword_tone': '두 번', 'elapsed_enabled': False, 'elapsed_tone': '벨', 'elapsed_seconds': 60}


def load_sounds(path=None):
    path = SOUNDS_FILE if path is None else path
    cfg = SOUND_DEFAULTS.copy()
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
        if isinstance(data, dict):
            for name in ('hotkey_enabled', 'chat_enabled', 'greeting_enabled', 'filter_enabled', 'keyword_enabled', 'elapsed_enabled'):
                if isinstance(data.get(name), bool):
                    cfg[name] = data[name]
            for name in ('hotkey_tone', 'chat_tone', 'greeting_tone', 'filter_tone', 'keyword_tone', 'elapsed_tone'):
                if data.get(name) in tone_names():
                    cfg[name] = data[name]
            cfg['elapsed_seconds'] = max(1, min(86400, int(data.get('elapsed_seconds', 60))))
    except (OSError, ValueError, TypeError):
        pass
    return cfg


class IncomingTracker:
    """Baseline existing chat; report only subsequent increases for this connection."""
    def __init__(self):
        self.last = None

    def observe(self, connected, count=None):
        if not connected:
            self.last = None
            return False
        if count is None:
            return False
        changed = self.last is not None and count > self.last
        self.last = count
        return changed


class SoundWorker(threading.Thread):
    def __init__(self):
        super().__init__(daemon=True)
        self.requests = queue.Queue(maxsize=8)

    def run(self):
        import winsound
        while True:
            tone = self.requests.get()
            if tone is None:
                return
            try:
                if tone in GAME_TONES:
                    winsound.PlaySound(game_sound(tone), winsound.SND_MEMORY)
                    continue
                if tone.startswith('WAV: '):
                    path = SOUND_DIR / Path(tone[5:]).name
                    winsound.PlaySound(str(path), winsound.SND_FILENAME | winsound.SND_NODEFAULT)
                    continue
                for freq, duration in TONES.get(tone, []):
                    winsound.Beep(freq, duration)
                    time.sleep(0.035)
            except (RuntimeError, OSError):
                pass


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


def varied_delay(base, cfg, key):
    base = float(base)
    error = max(0, float(cfg.get('delay_errors', {}).get(key, 0)))
    if not error: return base
    return random.randint(max(0, round((base-error)*10)), max(0, round((base+error)*10))) / 10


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
        self.root.title('Handsfriend 연결 도우미 v0.9.6')
        self.root.geometry(f'{min(1120, root.winfo_screenwidth()-40)}x{min(790, root.winfo_screenheight()-100)}')
        self.root.resizable(True, True)
        self.root.minsize(min(400, root.winfo_screenwidth()-40), 250)
        self.commands = queue.Queue()
        self.thread = None
        self.closed = False
        self.ready = False
        self.auto = False
        self.launching = False
        config = get_config()
        self.status = tk.StringVar(value='Chrome 연결을 눌러주세요')
        self.filter_skip_delay = tk.StringVar(value=str(config.get('filter_skip_delay', 2)))
        self.reconnect = tk.StringVar(value=str(config.get('reconnect_delay', 2)))
        self.greeting = tk.BooleanVar(value=bool(config.get('auto_greeting', True)))
        self.stop_on_reply = tk.BooleanVar(value=bool(config.get('stop_on_reply', True)))
        self.filter_enabled = tk.BooleanVar(value=bool(config.get('filter_enabled', False)))
        self.filter_block = tk.BooleanVar(value=bool(config.get('filter_block', False)))
        self.age_options = ['19세 이하', '20~24세', '25~34세', '35~44세', '45세 이상']
        self.age_vars = {a: tk.BooleanVar(value=a in config.get('allowed_ages', self.age_options)) for a in self.age_options}
        self.gender_vars = {g: tk.BooleanVar(value=g in config.get('allowed_genders', ['남성', '여성'])) for g in ('남성', '여성')}
        self.exit_keyword_delay = tk.StringVar(value=str(config.get('exit_keyword_delay', 2)))
        self.exit_keywords_enabled = tk.BooleanVar(value=bool(config.get('exit_keywords_enabled', False)))
        self.exit_window_enabled = tk.BooleanVar(value=config.get('exit_window_enabled', True))
        self.exit_window = tk.StringVar(value=str(config.get('exit_window', 60)))
        self.reply_window_enabled = tk.BooleanVar(value=config.get('reply_window_enabled', True))
        self.keyword_reply_window = tk.StringVar(value=str(config.get('keyword_reply_window', 60)))
        self.keyword_reply_enabled = tk.BooleanVar(value=config.get('keyword_reply_enabled', False))
        self.exit_rows = []
        self.exit_actions = {}
        self.count_labels = []
        self.count_path = BASE / 'keyword_counts.json'
        try:
            self.keyword_counts = json.loads(self.count_path.read_text(encoding='utf-8'))
        except Exception:
            self.keyword_counts = {}
        self.keyword_rows = []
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

        self.layout_state = load_layout()
        try:
            install_game_wavs()
        except OSError:
            pass
        sounds = load_sounds()
        self.hotkey_sound = tk.BooleanVar(value=sounds['hotkey_enabled'])
        self.chat_sound = tk.BooleanVar(value=sounds['chat_enabled'])
        self.hotkey_tone = tk.StringVar(value=sounds['hotkey_tone'])
        self.chat_tone = tk.StringVar(value=sounds['chat_tone'])
        self.greeting_sound = tk.BooleanVar(value=sounds['greeting_enabled'])
        self.greeting_tone = tk.StringVar(value=sounds['greeting_tone'])
        self.keyword_sound = tk.BooleanVar(value=sounds['keyword_enabled'])
        self.keyword_tone = tk.StringVar(value=sounds['keyword_tone'])
        self.filter_sound = tk.BooleanVar(value=sounds['filter_enabled'])
        self.filter_tone = tk.StringVar(value=sounds['filter_tone'])
        self.elapsed_sound = tk.BooleanVar(value=sounds['elapsed_enabled'])
        self.elapsed_tone = tk.StringVar(value=sounds['elapsed_tone'])
        self.elapsed_seconds = tk.StringVar(value=str(sounds['elapsed_seconds']))
        self.elapsed_config = (sounds['elapsed_enabled'], sounds['elapsed_seconds'])
        self.tone_boxes = []
        self.sound_events = queue.Queue()
        self.sound_worker = SoundWorker() if os.name == 'nt' else None
        if self.sound_worker:
            self.sound_worker.start()

        # Only the whole window scrolls when its content exceeds the display.
        self.canvas = tk.Canvas(root, highlightthickness=0)
        self.window_scroll = ttk.Scrollbar(root, orient='vertical', command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=self.window_scroll.set)
        self.canvas.pack(side='left', fill='both', expand=True)
        self.content = ttk.Frame(self.canvas)
        self.content_window = self.canvas.create_window((0, 0), window=self.content, anchor='nw')
        self.content.bind('<Configure>', self.update_scroll_region)
        self.canvas.bind('<Configure>', self.resize_content)
        root.bind_all('<MouseWheel>', self.scroll_window, add='+')

        top = ttk.Frame(self.content, padding=(8, 5))
        top.pack(fill='x')
        ttk.Label(top, textvariable=self.status, wraplength=850, justify='left').pack(anchor='w')
        buttons = ttk.Frame(top)
        buttons.pack(fill='x', pady=3)
        self.connect_btn = ttk.Button(buttons, text='Chrome 연결', command=self.connect)
        self.connect_btn.pack(side='left', expand=True, fill='x', padx=2)
        self.start_btn = ttk.Button(buttons, text='자동 연결 시작', command=self.start, state='disabled')
        self.start_btn.pack(side='left', expand=True, fill='x', padx=2)
        self.stop_btn = ttk.Button(buttons, text='중지', command=self.stop, state='disabled')
        self.stop_btn.pack(side='left', expand=True, fill='x', padx=2)
        ttk.Button(buttons, text='자동 인사 재개', command=self.resume_greeting).pack(side='left', expand=True, fill='x', padx=2)

        settings_grid = ttk.Frame(self.content)
        settings_grid.pack(fill='x', padx=6)
        settings_grid.columnconfigure(0, weight=1, uniform='settings')
        settings_grid.columnconfigure(1, weight=1, uniform='settings')
        left = ttk.Frame(settings_grid)
        left.grid(row=0, column=0, sticky='nsew')
        right = ttk.Frame(settings_grid)
        right.grid(row=0, column=1, sticky='nsew')
        settings = self.collapsible_section(left, '자동화 설정')
        row = ttk.Frame(settings)
        row.pack(fill='x')
        ttk.Label(row, text='재연결 대기').pack(side='left')
        ttk.Entry(row, textvariable=self.reconnect, width=5).pack(side='left', padx=4)
        ttk.Label(row, text='초').pack(side='left')
        self.delay_errors = {}
        for key, label in [('greeting','시작 멘트'), ('typing','입력 후 전송'), ('reconnect','재매칭'), ('filter','필터 종료'), ('exit','극혐 종료'), ('reply','자동 답변')]:
            line = ttk.Frame(settings)
            line.pack(fill='x')
            ttk.Label(line, text=label + ' 오차 ±초').pack(side='left')
            var = tk.StringVar(value=str(config.get('delay_errors', {}).get(key, 0)))
            self.delay_errors[key] = var
            ttk.Entry(line, textvariable=var, width=5).pack(side='left')
        flags = ttk.Frame(settings)
        flags.pack(fill='x')
        ttk.Checkbutton(flags, text='자동 인사', variable=self.greeting).pack(side='left')
        ttk.Checkbutton(flags, text='답장 시 인사 중단', variable=self.stop_on_reply).pack(side='left')
        hotkey_line = ttk.Frame(settings)
        hotkey_line.pack(fill='x')
        ttk.Checkbutton(hotkey_line, text='전역 핫키', variable=self.hotkeys_enabled,
                        command=self.toggle_hotkeys).pack(side='left')
        ttk.Label(hotkey_line, textvariable=self.hotkey_status).pack(side='left', padx=5)
        soundbar = ttk.Frame(settings)
        soundbar.pack(fill='x', pady=3)
        for col, (label, enabled_var, tone_var) in enumerate((
            ('핫키 감지음', self.hotkey_sound, self.hotkey_tone),
            ('새 채팅 알림음', self.chat_sound, self.chat_tone),
            ('시작 멘트 종료음', self.greeting_sound, self.greeting_tone),
            ('필터 스킵 알림음', self.filter_sound, self.filter_tone),
            ('극혐 키워드', self.keyword_sound, self.keyword_tone),
            ('대화 경과 알람', self.elapsed_sound, self.elapsed_tone),
        )):
            soundbar.columnconfigure(0, weight=1)
            group = ttk.Frame(soundbar)
            group.grid(row=col, column=0, sticky='ew', padx=2)
            ttk.Checkbutton(group, text=label, variable=enabled_var,
                            command=self.save_sounds).pack(side='left')
            tone_box = ttk.Combobox(group, textvariable=tone_var, values=tone_names(), width=12, state='readonly')
            self.tone_boxes.append(tone_box)
            tone_box.pack(side='left', padx=2)
            tone_box.bind('<<ComboboxSelected>>', lambda e: self.save_sounds())
            ttk.Button(group, text='듣기', width=5,
                       command=lambda v=tone_var: self.play_tone(v.get())).pack(side='left')
        elapsed_line = ttk.Frame(settings)
        elapsed_line.pack(fill='x')
        ttk.Label(elapsed_line, text='경과 알람(초)').pack(side='left')
        elapsed_entry = ttk.Entry(elapsed_line, textvariable=self.elapsed_seconds, width=6)
        elapsed_entry.pack(side='left')
        elapsed_entry.bind('<FocusOut>', lambda e: self.save_sounds())
        elapsed_entry.bind('<Return>', lambda e: self.save_sounds())
        ttk.Button(elapsed_line, text='WAV 추가', command=self.import_sound).pack(side='left')
        ttk.Button(elapsed_line, text='새로고침', command=self.refresh_sounds).pack(side='left')
        self.last_event = tk.StringVar(value='감지 기록 없음')
        ttk.Label(settings, textvariable=self.last_event, foreground='gray').pack(anchor='w')
        ttk.Button(settings, text='설정 저장', command=self.save_settings).pack(anchor='e')

        filters = self.collapsible_section(right, '매칭 필터')
        ttk.Checkbutton(filters, text='필터 사용', variable=self.filter_enabled).pack(anchor='w')
        ttk.Checkbutton(filters, text='조건 불일치 시 자동 차단', variable=self.filter_block).pack(anchor='w')
        age_frame = ttk.Frame(filters)
        age_frame.pack(fill='x')
        for i, (age, var) in enumerate(self.age_vars.items()):
            ttk.Checkbutton(age_frame, text=age, variable=var).grid(row=i // 3, column=i % 3, sticky='w', padx=2)
        gender_frame = ttk.Frame(filters)
        gender_frame.pack(fill='x')
        for gender, var in self.gender_vars.items():
            ttk.Checkbutton(gender_frame, text=gender, variable=var).pack(side='left', padx=2)
        private = ttk.Frame(filters)
        private.pack(fill='x')
        ttk.Label(private, text='비공개:').pack(side='left')
        ttk.Radiobutton(private, text='스킵', variable=self.private_policy, value='skip').pack(side='left')
        ttk.Radiobutton(private, text='허용', variable=self.private_policy, value='allow').pack(side='left')
        ttk.Label(private, text='매칭 후 스킵 대기(초):').pack(side='left', padx=(8, 2))
        ttk.Entry(private, textvariable=self.filter_skip_delay, width=6).pack(side='left')
        ttk.Button(private, text='저장', command=self.save_settings).pack(side='right')

        kw = self.collapsible_section(self.content, '키워드 자동화', initially_open=False)
        ttk.Checkbutton(kw, text='극혐 키워드 종료', variable=self.exit_keywords_enabled).pack(anchor='w')
        delay_line = ttk.Frame(kw)
        delay_line.pack(fill='x')
        ttk.Label(delay_line, text='종료 대기(초)').pack(side='left')
        ttk.Entry(delay_line, textvariable=self.exit_keyword_delay, width=6).pack(side='left')
        ttk.Checkbutton(kw, text='극혐 키워드 알림음', variable=self.keyword_sound, command=self.save_sounds).pack(anchor='w')
        exit_window_line = ttk.Frame(kw)
        exit_window_line.pack(fill='x')
        ttk.Checkbutton(exit_window_line, text='종료 감지 유효시간(초)', variable=self.exit_window_enabled).pack(side='left')
        ttk.Entry(exit_window_line, textvariable=self.exit_window, width=6).pack(side='left')
        self.exit_frame = ttk.Frame(kw)
        self.exit_frame.pack(fill='x')
        ttk.Button(kw, text='+ 종료 키워드', command=lambda: self.add_keyword_row(False)).pack(anchor='w')
        for word in config.get('exit_keyword_groups', [config.get('exit_keywords', '')]):
            if word.strip():
                action = config.get('exit_actions', {}).get(word.strip(), {})
                self.add_keyword_row(False, word.strip(), block=action.get('block', False), report=action.get('report', False))
        ttk.Checkbutton(kw, text='키워드 자동 답변', variable=self.keyword_reply_enabled).pack(anchor='w')
        window_line = ttk.Frame(kw)
        window_line.pack(fill='x')
        ttk.Checkbutton(window_line, text='매칭 후 유효시간(초)', variable=self.reply_window_enabled).pack(side='left')
        ttk.Entry(window_line, textvariable=self.keyword_reply_window, width=6).pack(side='left')
        self.keyword_frame = ttk.Frame(kw)
        self.keyword_frame.pack(fill='x')
        ttk.Label(kw, text='트리거 / 답변 (쉼표 랜덤, > 연속) / 대기 초').pack(anchor='w')
        ttk.Button(kw, text='+ 자동 답변', command=lambda: self.add_keyword_row(True)).pack(anchor='w')
        for rule in config.get('keyword_replies', []):
            self.add_keyword_row(True, rule['keyword'], rule['reply'], rule['delay'], rule.get('alarm', False))
        ttk.Button(kw, text='저장', command=self.save_settings).pack(anchor='e')
        holder = self.collapsible_section(self.content, '시작 메시지 설정', initially_open=False)
        self.msg_frame = ttk.Frame(holder)
        self.msg_frame.pack(fill='both', expand=True)
        actions = ttk.Frame(holder)
        actions.pack(fill='x', pady=(8, 0))
        ttk.Button(actions, text='+ 메시지 추가', command=lambda: self.add_row('', 3)).pack(side='left')
        ttk.Button(actions, text='설정 저장 / 적용', command=self.save_settings).pack(side='right')
        for m in config.get('messages', DEFAULTS['messages']):
            if isinstance(m, dict):
                self.add_row(str(m.get('text', '')), m.get('delay', 3), m.get('alternatives', [m.get('alternative', '')]))
        if not self.rows:
            self.add_row('', 3)
        log_panel = self.collapsible_section(self.content, '트리거 로그', initially_open=False)
        self.trigger_log = tk.Text(log_panel, height=8, width=30, wrap='word', state='disabled')
        self.trigger_log.pack(fill='x', expand=True)
        for tag, color in [('감지','#2563eb'), ('예약','#a16207'), ('전송','#15803d'), ('종료','#dc2626'), ('무시','#64748b')]:
            self.trigger_log.tag_configure(tag, foreground=color)
        ttk.Button(log_panel, text='로그 초기화', command=self.clear_trigger_log).pack(anchor='e')
        quick = self.collapsible_section(self.content, '빠른 답장')
        header = ttk.Frame(quick)
        header.pack(fill='x')
        ttk.Button(header, text='저장 / 적용', command=self.save_presets).pack(side='right')
        ttk.Button(header, text='+ 답장 추가', command=self.add_preset).pack(side='right', padx=3)
        self.reply_compact = False
        self.reply_width_button = ttk.Button(quick, text='◀ 폭 축소', command=self.toggle_reply_width)
        self.reply_width_button.pack(anchor='e')
        self.root.bind('<Configure>', self.auto_reply_width, add='+')
        self.reply_frame = ttk.Frame(quick)
        self.reply_frame.pack(fill='x', pady=3)
        for col in (0, 1):
            self.reply_frame.columnconfigure(col, weight=1, uniform='replies')
        for item in saved_replies:
            self.add_preset(item['text'], item['hotkey'], refresh=False)
        self.layout_replies(resize=False)
        ttk.Label(quick, text='문구 60자 이내 · 변경 후 저장 / 적용 · 빈 문구는 핫키 미등록',
                  foreground='gray').pack(anchor='w')
        if os.name == 'nt':
            self.hotkey_worker = HotkeyWorker(self.hotkey_events)
            self.hotkey_worker.start()
        self.apply_hotkeys(saved_replies)
        self.poll_hotkeys()
        ttk.Label(self.content, text='프로필·CAPTCHA는 직접 완료하세요. 실제 대화와 종료는 직접 진행합니다.\n사이트 이용규칙을 확인하고 과도한 반복 전송은 피하세요.', foreground='gray', justify='center').pack(pady=(0, 12))
        root.protocol('WM_DELETE_WINDOW', self.close)
        root.after_idle(self.fit_window_height)

    def add_keyword_row(self, reply, word='', answer='', delay=2, alarm=False, block=False, report=False):
        rows = self.keyword_rows if reply else self.exit_rows
        frame = ttk.Frame(self.keyword_frame if reply else self.exit_frame)
        frame.pack(fill='x')
        key = tk.StringVar(value=word)
        val = tk.StringVar(value=answer)
        wait = tk.StringVar(value=str(delay))
        alarm_var = tk.BooleanVar(value=alarm)
        row = (key, val, wait, alarm_var)
        rows.append(row)
        ttk.Entry(frame, textvariable=key, width=6 if getattr(self, 'reply_compact', False) else 12).pack(side='left', fill='x', expand=True)
        if reply:
            ttk.Entry(frame, textvariable=val, width=8 if getattr(self, 'reply_compact', False) else 20).pack(side='left', fill='x', expand=True)
            ttk.Entry(frame, textvariable=wait, width=5).pack(side='left')
            ttk.Checkbutton(frame, text='알람', variable=alarm_var).pack(side='left')
        if not reply:
            bv, rv = tk.BooleanVar(value=block), tk.BooleanVar(value=report)
            self.exit_actions[id(key)] = (key, bv, rv)
            ttk.Checkbutton(frame, text='차단', variable=bv).pack(side='left')
            ttk.Checkbutton(frame, text='신고', variable=rv).pack(side='left')
        prefix = 'reply:' if reply else 'exit:'
        count = tk.StringVar()
        def refresh(*args):
            count.set(str(self.keyword_counts.get(prefix + key.get().strip().casefold(), 0)) + '회')
        key.trace_add('write', refresh)
        refresh()
        self.count_labels.append(refresh)
        ttk.Label(frame, textvariable=count).pack(side='left')
        def remove():
            self.count_labels.remove(refresh)
            self.exit_actions.pop(id(key), None)
            rows.remove(row)
            frame.destroy()
            self.root.after_idle(self.fit_window_height)
        ttk.Button(frame, text='−', width=3, command=remove).pack(side='right')
        self.root.after_idle(self.fit_window_height)

    def collapsible_section(self, parent, title, initially_open=True):
        """A section whose contents can be hidden without losing widget values."""
        outer = ttk.Frame(parent)
        outer.pack(fill='x', padx=4, pady=(0, 4))
        header = ttk.Frame(outer)
        header.pack(fill='x')
        body = ttk.Frame(outer, padding=(4, 3, 4, 3))
        initially_open = bool(self.layout_state.get(title, initially_open))
        expanded = tk.BooleanVar(value=initially_open)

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

            self.layout_state[title] = expanded.get()
            try:
                BASE.mkdir(parents=True, exist_ok=True)
                LAYOUT_FILE.write_text(json.dumps(self.layout_state, ensure_ascii=False, indent=2), encoding='utf-8')
            except OSError as exc:
                self.status.set('화면 설정 저장 실패: ' + str(exc))

        toggle_btn = ttk.Button(header, text=('▼  ' if initially_open else '▶  ') + title, command=toggle)
        toggle_btn.pack(fill='x')
        if initially_open:
            body.pack(fill='x')
        return body

    def resize_content(self, event):
        self.canvas.itemconfigure(self.content_window, width=event.width)
        self.update_scroll_region()

    def update_scroll_region(self, event=None):
        self.canvas.configure(scrollregion=self.canvas.bbox('all'))
        overflow = self.content.winfo_reqheight() > self.canvas.winfo_height() + 2
        if overflow and not self.window_scroll.winfo_ismapped():
            self.window_scroll.pack(side='right', fill='y', before=self.canvas)
        elif not overflow and self.window_scroll.winfo_ismapped():
            self.window_scroll.pack_forget()
            self.canvas.yview_moveto(0)

    def scroll_window(self, event):
        if self.content.winfo_reqheight() > self.canvas.winfo_height():
            self.canvas.yview_scroll(-int(event.delta / 120), 'units')

    def fit_window_height(self):
        if self.closed:
            return
        self.root.update_idletasks()
        required = max(250, self.content.winfo_reqheight()+8)
        screen_limit = max(300, self.root.winfo_screenheight() - 100)
        self.root.geometry(f'{self.root.winfo_width()}x{min(required, screen_limit)}')
        self.root.after_idle(self.update_scroll_region)

    def add_preset(self, text='', hotkey='없음', refresh=True):
        frame = ttk.Frame(self.reply_frame)
        row = {'frame': frame, 'text': tk.StringVar(value=text),
               'hotkey': tk.StringVar(value=hotkey), 'state': tk.StringVar(value='–')}
        row['key_widget'] = ttk.Combobox(frame, textvariable=row['hotkey'], values=HOTKEY_OPTIONS, width=12, state='readonly')
        row['entry_widget'] = ttk.Entry(frame, textvariable=row['text'], width=12)
        row['state_widget'] = ttk.Label(frame, textvariable=row['state'], width=4)
        frame.columnconfigure(1, weight=1)
        row['entry_widget'].grid(row=0, column=1, sticky='ew', padx=2)
        row['send_widget'] = ttk.Button(frame, text='전송', width=4,
                   command=lambda: self.send_preset_text(row['text'].get()))
        row['send_widget'].grid(row=0, column=3, padx=1)
        ttk.Button(frame, text='×', width=2,
                   command=lambda: self.remove_preset(row)).grid(row=0, column=4, padx=1)
        self.preset_rows.append(row)
        if refresh:
            self.layout_replies()
            self.root.after_idle(lambda: self.canvas.yview_moveto(1.0))

    def auto_reply_width(self, event):
        if event.widget is not self.root or not hasattr(self, 'preset_rows'):
            return
        compact = event.width < 1050
        columns = 2
        if compact != self.reply_compact or columns != getattr(self, 'reply_columns', 2):
            self.reply_compact = compact
            self.reply_columns = columns
            self.reply_width_button.configure(text='폭 확장 ▶' if compact else '◀ 폭 축소')
            self.layout_replies(resize=False)

    def toggle_reply_width(self):
        self.reply_compact = not self.reply_compact
        self.reply_width_button.configure(text='폭 확장 ▶' if self.reply_compact else '◀ 폭 축소')
        if self.reply_compact:
            self.reply_full_width = self.root.winfo_width()
        width = min(620 if self.reply_compact else getattr(self, 'reply_full_width', 1120), self.root.winfo_screenwidth()-40)
        self.root.minsize(min(520, self.root.winfo_screenwidth()-40), 250)
        self.root.geometry(f'{width}x{self.root.winfo_height()}')
        self.layout_replies()
        for holder in (self.exit_frame, self.keyword_frame):
            for frame in holder.winfo_children():
                entries = [w for w in frame.winfo_children() if isinstance(w, ttk.Entry)]
                for i, entry in enumerate(entries):
                    entry.configure(width=([6, 8, 4] if self.reply_compact else [12, 20, 5])[i])

    def layout_replies(self, resize=True):
        columns = 2
        self.reply_frame.columnconfigure(1, weight=1 if columns == 2 else 0, uniform='replies' if columns == 2 else '')
        for idx, row in enumerate(self.preset_rows):
            if self.reply_compact:
                row['key_widget'].grid_remove()
                row['state_widget'].grid_remove()
                row['entry_widget'].configure(width=1)
            else:
                row['key_widget'].grid(row=0, column=0, padx=(0, 2))
                row['state_widget'].grid(row=0, column=2)
                row['entry_widget'].configure(width=12)
            row['frame'].grid(row=idx//columns, column=idx%columns, sticky='ew', padx=3, pady=2)
        if resize:
            self.root.after_idle(self.fit_window_height)

    def refresh_sounds(self):
        for box in self.tone_boxes: box.configure(values=tone_names())

    def import_sound(self):
        path = filedialog.askopenfilename(filetypes=[('WAV audio', '*.wav')])
        if not path: return
        try:
            SOUND_DIR.mkdir(parents=True, exist_ok=True)
            dest = SOUND_DIR / Path(path).name
            if Path(path).resolve() != dest.resolve(): shutil.copy2(path, dest)
            self.refresh_sounds()
            self.status.set('WAV 추가 완료 · 알림음 목록에서 선택하세요')
        except OSError as exc:
            self.status.set('WAV 추가 실패: ' + str(exc))

    def save_sounds(self):
        try:
            seconds = max(1, min(86400, int(self.elapsed_seconds.get())))
        except ValueError:
            seconds = self.elapsed_config[1]
        self.elapsed_config = (self.elapsed_sound.get(), seconds)
        config = {'elapsed_enabled': self.elapsed_sound.get(), 'elapsed_seconds': seconds, 'elapsed_tone': self.elapsed_tone.get(), 'hotkey_enabled': self.hotkey_sound.get(), 'chat_enabled': self.chat_sound.get(),
                  'hotkey_tone': self.hotkey_tone.get(), 'chat_tone': self.chat_tone.get(),
                   'greeting_enabled': self.greeting_sound.get(), 'greeting_tone': self.greeting_tone.get(),
                   'filter_enabled': self.filter_sound.get(), 'filter_tone': self.filter_tone.get(), 'keyword_enabled': self.keyword_sound.get(), 'keyword_tone': self.keyword_tone.get()}
        try:
            BASE.mkdir(parents=True, exist_ok=True)
            tmp = SOUNDS_FILE.with_suffix('.tmp')
            tmp.write_text(json.dumps(config, ensure_ascii=False, indent=2), encoding='utf-8')
            tmp.replace(SOUNDS_FILE)
        except OSError as exc:
            self.status.set('알림음 설정 저장 실패: ' + str(exc))

    def play_tone(self, tone):
        if self.sound_worker:
            try:
                self.sound_worker.requests.put_nowait(tone)
            except queue.Full:
                pass
        else:
            self.root.bell()

    def remove_preset(self, row):
        self.preset_rows.remove(row)
        row['frame'].destroy()
        self.layout_replies()
        # Old assignments must not target a deleted or shifted row.
        self.hotkey_generation += 1
        self.applied_replies = []
        if self.hotkey_worker:
            self.hotkey_worker.requests.put((self.hotkey_generation, []))
        self.hotkey_status.set('변경됨 · 저장 / 적용 필요')
        for item in self.preset_rows:
            item['state'].set('–')

    def preset_snapshot(self):
        replies = []
        used = set()
        for idx, row in enumerate(self.preset_rows, 1):
            text = row['text'].get().strip()
            key = row['hotkey'].get()
            candidates = [v.strip() for v in text.split(',') if v.strip()]
            if any(len(v) > 60 for v in candidates):
                raise ValueError(f'{idx}번 답장 후보는 각각 60자 이하여야 합니다.')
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
            row['state'].set('…' if self.hotkeys_enabled.get() else '–')
        if self.hotkey_worker:
            self.hotkey_status.set('등록 중' if entries else '등록할 핫키 없음')
            self.hotkey_worker.requests.put((self.hotkey_generation, entries))
        else:
            self.hotkey_status.set('Windows에서만 지원')
            for row in self.preset_rows:
                row['state'].set('–')

    def send_preset_text(self, text):
        if not self.ready:
            self.status.set('먼저 Chrome을 연결해 주세요.')
            return
        candidates = [v.strip() for v in text.split(',') if v.strip()]
        if not candidates or any(len(v) > 60 for v in candidates):
            self.status.set('빠른 답장 후보는 각각 1~60자여야 합니다.')
            return
        text = random.choice(candidates)
        self.commands.put(('preset', text))
        self.status.set('빠른 답장 요청 · 입력창 확인 중')

    def clear_trigger_log(self):
        self.trigger_log.configure(state='normal')
        self.trigger_log.delete('1.0', 'end')
        self.trigger_log.configure(state='disabled')

    def log_trigger(self, tag, message):
        self.sound_events.put(('log', tag, message))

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
                        self.last_event.set(f"{time.strftime('%H:%M:%S')} · 핫키 {self.applied_replies[idx]['hotkey']} 감지")
                        if self.hotkey_sound.get():
                            self.play_tone(self.hotkey_tone.get())
                        self.send_preset_text(self.applied_replies[idx]['text'])
                elif kind == 'registered':
                    ok, errors = data
                    wanted = len(ok) + len(errors)
                    self.hotkey_status.set(f'{len(ok)}/{wanted}개 등록' if self.hotkeys_enabled.get()
                                           else '핫키 꺼짐')
                    for idx, row in enumerate(self.preset_rows):
                        row['state'].set('✓' if idx in ok else '실패' if idx in errors else '–')
        except queue.Empty:
            pass
        try:
            while True:
                event = self.sound_events.get_nowait()
                if isinstance(event, tuple) and event[0] == 'count':
                    _, category, group = event
                    key = category + ':' + group.strip().casefold()
                    self.keyword_counts[key] = self.keyword_counts.get(key, 0) + 1
                    for refresh in self.count_labels: refresh()
                    try:
                        self.count_path.write_text(json.dumps(self.keyword_counts, ensure_ascii=False), encoding='utf-8')
                    except OSError:
                        self.status.set('감지 카운터 저장 실패')
                    continue
                if isinstance(event, tuple) and event[0] == 'log':
                    _, tag, message = event
                    self.trigger_log.configure(state='normal')
                    self.trigger_log.insert('end', f'{time.strftime("%H:%M:%S")} [{tag}] {message}\n', tag)
                    if int(self.trigger_log.index('end-1c').split('.')[0]) > 201:
                        self.trigger_log.delete('1.0', '2.0')
                    self.trigger_log.see('end')
                    self.trigger_log.configure(state='disabled')
                    continue
                if event == 'elapsed':
                    self.last_event.set('대화 경과시간 알람')
                    if self.elapsed_sound.get(): self.play_tone(self.elapsed_tone.get())
                    continue
                if event == 'keyword_reply_alarm':
                    self.last_event.set(f"{time.strftime('%H:%M:%S')} · 자동 답변 키워드 감지")
                    self.play_tone('높은 음')
                    continue
                if event == 'keyword_skip':
                    self.last_event.set(f"{time.strftime('%H:%M:%S')} · 극혐 키워드 감지")
                    if self.keyword_sound.get():
                        self.play_tone(self.keyword_tone.get())
                    continue
                if event == 'filter_skip':
                    self.last_event.set(f"{time.strftime('%H:%M:%S')} · 필터 불일치")
                    if self.filter_sound.get():
                        self.play_tone(self.filter_tone.get())
                    continue
                if event == 'greeting_end':
                    self.last_event.set(f"{time.strftime('%H:%M:%S')} · 시작 멘트 종료")
                    if self.greeting_sound.get():
                        self.play_tone(self.greeting_tone.get())
                    continue
                self.last_event.set(f"{time.strftime('%H:%M:%S')} · 상대 메시지 감지")
                if self.chat_sound.get():
                    self.play_tone(self.chat_tone.get())
        except queue.Empty:
            pass
        self.root.after(50, self.poll_hotkeys)

    def add_row(self, text, delay, alternatives=None):
        if len(self.rows) >= 12:
            messagebox.showinfo('안내', '시작 메시지는 최대 12개까지 등록할 수 있습니다.')
            return
        frame = ttk.Frame(self.msg_frame)
        frame.pack(fill='x', pady=4)
        header = ttk.Frame(frame)
        header.pack(fill='x')
        label = ttk.Label(header, text=f'{len(self.rows)+1}.', width=3)
        label.pack(side='left')
        delay_var = tk.StringVar(value=str(delay))
        ttk.Entry(header, textvariable=delay_var, width=5).pack(side='left')
        ttk.Label(header, text='초 후 후보 중 하나 전송').pack(side='left')
        ttk.Button(header, text='단계 삭제', command=lambda: self.remove_row(frame)).pack(side='right')
        candidates = []
        entries = ttk.Frame(frame)
        entries.pack(fill='x')
        def add_candidate(value=''):
            line = ttk.Frame(entries)
            line.pack(fill='x', pady=1)
            var = tk.StringVar(value=value)
            ttk.Entry(line, textvariable=var).pack(side='left', fill='x', expand=True)
            def remove():
                if len(candidates) > 1:
                    candidates.remove(var)
                    line.destroy()
                    self.root.after_idle(self.fit_window_height)
            ttk.Button(line, text='−', width=3, command=remove).pack(side='right')
            candidates.append(var)
            self.root.after_idle(self.fit_window_height)
        ttk.Button(header, text='+ 후보', command=add_candidate).pack(side='right')
        add_candidate(text)
        for value in alternatives or []:
            if value:
                add_candidate(str(value))
        self.rows.append((frame, label, candidates, delay_var))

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
            for _, _, candidates, delay_var in self.rows:
                values = [v.get().strip() for v in candidates if v.get().strip()]
                delay = float(delay_var.get())
                if not 0 <= delay <= 300:
                    raise ValueError()
                if values:
                    messages.append({'text': values[0], 'alternatives': values[1:], 'delay': delay})
            if self.greeting.get() and not messages:
                raise ValueError()
            skip_delay = float(self.filter_skip_delay.get())
            keyword_delay = float(self.exit_keyword_delay.get())
            reply_window = float(self.keyword_reply_window.get())
            exit_window = float(self.exit_window.get())
            if not 0 <= reply_window <= 3600 or not 0 <= exit_window <= 3600:
                raise ValueError()
            if not 0 <= skip_delay <= 300 or not 0 <= keyword_delay <= 300:
                raise ValueError()
            errors = {k: float(v.get()) for k,v in self.delay_errors.items()}
            if any(not 0 <= v <= 300 for v in errors.values()): raise ValueError()
            return {'exit_actions': {k.get().strip(): {'block': b.get(), 'report': r.get()} for k,b,r in self.exit_actions.values() if k.get().strip()}, 'delay_errors': errors, 'exit_keyword_groups': [k.get().strip() for k,_,_,_ in self.exit_rows if k.get().strip()], 'filter_skip_delay': skip_delay, 'reconnect_delay': reconnect, 'auto_greeting': self.greeting.get(),
                    'stop_on_reply': self.stop_on_reply.get(), 'messages': messages,
                    'filter_enabled': self.filter_enabled.get(), 'filter_block': self.filter_block.get(),
                    'allowed_ages': [a for a, v in self.age_vars.items() if v.get()],
                    'allowed_genders': [g for g, v in self.gender_vars.items() if v.get()],
                    'private_policy': self.private_policy.get(),
                    'exit_keyword_delay': keyword_delay, 'exit_keywords_enabled': self.exit_keywords_enabled.get(), 'exit_keywords': ','.join(k.get().strip() for k, _, _, _ in self.exit_rows if k.get().strip()),
                    'exit_window_enabled': self.exit_window_enabled.get(), 'exit_window': exit_window, 'reply_window_enabled': self.reply_window_enabled.get(), 'keyword_reply_window': reply_window, 'keyword_reply_enabled': self.keyword_reply_enabled.get(),
                    'keyword_replies': [{'keyword': k.get().strip(), 'reply': v.get().strip(), 'delay': max(0, min(300, float(d.get()))), 'alarm': a.get()} for k,v,d,a in self.keyword_rows if k.get().strip() and (v.get().strip() or a.get())]}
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

    def resume_greeting(self):
        if not self.ready:
            self.status.set('먼저 Chrome을 연결해 주세요.')
            return
        self.commands.put('resume_greeting')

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
        if self.sound_worker:
            try:
                self.sound_worker.requests.put_nowait(None)
            except queue.Full:
                pass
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
        incoming_tracker = IncomingTracker()
        active_sequence = []
        greeting_notice = False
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
                                        actual_delay = varied_delay(typing_delay(text), cfg, 'typing')
                                        pending = {'text': text, 'due': time.monotonic() + actual_delay,
                                                   'kind': 'preset', 'session': session}
                                        self.ui(f'빠른 답장 입력 완료 · {actual_delay:.1f}초 후 자동 전송')
                                    else:
                                        self.ui('입력창이 비어 있고 대화 중일 때만 빠른 답장을 예약할 수 있습니다.')
                                else:
                                    self.ui('상대와 연결된 상태에서만 빠른 답장을 보낼 수 있습니다.')
                            elif cmd == 'resume_greeting':
                                if not auto or phase != 'chatting' or filter_decision != 'allow':
                                    self.ui('자동 연결 및 허용된 대화 상태에서만 인사를 재개할 수 있습니다.')
                                elif pending is not None:
                                    self.ui('예약된 메시지 전송 후 재개해 주세요.')
                                elif next_msg >= len(active_sequence):
                                    self.ui('남은 시작 멘트가 없습니다.')
                                else:
                                    seen_inbound = self.inbound_count(page)
                                    greeting_cancelled = False
                                    greeting_notice = True
                                    next_due = time.monotonic() + varied_delay(active_sequence[next_msg]['delay'], cfg, 'greeting')
                                    self.ui('시작 멘트 재개 · 남은 순서부터 전송')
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
                        if greeting_notice:
                            self.sound_events.put('greeting_end')
                            greeting_notice = False
                        self.ui('탭이 닫혔습니다. 다시 연결해 주세요.', ready=False, auto=False)
                        return
                    # Independently observe incoming messages in manual and automatic modes.
                    connected_for_sound = visible(page.get_by_text('상대와 연결됨', exact=False))
                    count_for_sound = self.inbound_count(page, on_error=None) if connected_for_sound else None
                    if incoming_tracker.observe(connected_for_sound, count_for_sound):
                        self.sound_events.put('incoming')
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
                    if greeting_notice and (greeting_cancelled or not connected_for_sound or next_msg >= len(active_sequence)):
                        self.sound_events.put('greeting_end')
                        greeting_notice = False
                    try:
                        if pending:
                            connected_now = visible(page.get_by_text('상대와 연결됨', exact=False))
                            current = self.input_text(page)
                            if not connected_now or current != pending['text'] or pending['session'] != session:
                                if pending['kind'] == 'greeting':
                                    greeting_cancelled = True
                                    next_due = None
                                pending = None  # Never overwrite manual edits or send to a new partner.
                                self.ui('예약 전송 취소됨 · 입력 변경 또는 연결 종료')
                            elif now >= pending['due']:
                                kind = pending['kind']
                                if self.click_send_if_matching(page, pending['text']):
                                    self.ui('빠른 답장 전송 완료' if kind == 'preset' else '시작 인사 전송 완료')
                                    self.log_trigger('전송', pending['text'])
                                    if pending.get('followups') and auto and phase == 'chatting':
                                        remaining = pending['followups']
                                        keyword_queue.insert(0, (varied_delay(typing_delay(remaining[0]), cfg, 'typing'), remaining))
                                        keyword_due = None
                                    if kind == 'greeting':
                                        next_msg += 1
                                        if next_msg >= len(active_sequence) and greeting_notice:
                                            self.sound_events.put('greeting_end')
                                            greeting_notice = False
                                        next_due = now + varied_delay(active_sequence[next_msg]['delay'], cfg, 'greeting') if next_msg < len(active_sequence) else None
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
                                        reconnect_wait = varied_delay(cfg['reconnect_delay'], cfg, 'reconnect')
                                        connected_since = None
                                        next_due = None
                                        greeting_cancelled = True
                                        pending = None
                                        next_msg = 0
                                    if locals().get('post_action'):
                                        try:
                                            if post_stage == 0:
                                                menu = page.get_by_text('상대 차단/신고', exact=True)
                                                if visible(menu):
                                                    menu.first.click(timeout=1500)
                                                    post_stage = 1
                                            elif post_stage == 1:
                                                target = page.locator('#random_chat_report_open' if post_action == 'report' else '#random_chat_exclude_submit')
                                                if visible(target):
                                                    target.first.click(timeout=1500)
                                                    post_stage = 2
                                            elif post_action == 'report':
                                                reason = page.locator('#hf_report_reason')
                                                if post_stage == 2 and visible(reason):
                                                    reason.select_option('sexual_illegal', timeout=1500)
                                                    post_stage = 3
                                                    self.log_trigger('종료', '신고 검토 대기 · 직접 제출 또는 취소 후 자동화 재시작')
                                            elif not visible(page.locator('#random_chat_exclude_submit')):
                                                self.log_trigger('종료', '차단 버튼 클릭 완료 · 메뉴 닫힘')
                                                post_action = ''
                                        except Exception:
                                            pass
                                        if post_action:
                                            self.ui('차단/신고 처리 대기 · 신고는 직접 확인 후 제출')
                                            time.sleep(0.3)
                                            continue
                                    wait = reconnect_wait - (now - ended_since)
                                    if wait <= 0 and now - last_click >= 3:
                                        reconnect.first.click(timeout=2000)
                                        last_click = now
                                        phase = 'finding'
                                        status = '새로운 상대 찾기 클릭'
                                    else:
                                        status = f'대화 종료 · 재연결까지 {max(0, wait):.1f}초'
                                elif visible(connected) or visible(page.locator('.random-chat-peer-profile-copy strong')) or visible(page.locator('button.stage8-random-end-action')):
                                    if phase != 'chatting':
                                        phase = 'chatting'
                                        session += 1
                                        pending = None
                                        connected_since = now
                                        elapsed_notified = False
                                        next_msg = 0
                                        greeting_cancelled = False
                                        active_filter = dict(cfg)
                                        filter_wait = varied_delay(active_filter.get('filter_skip_delay', 2), active_filter, 'filter')
                                        filter_decision = None if active_filter.get('filter_enabled') else 'allow'
                                        filter_deadline = now + 5.0
                                        keyword_seen = set()
                                        count_seen = set()
                                        post_action = ''
                                        post_stage = 0
                                        keyword_replied = set()
                                        keyword_queue = []
                                        keyword_due = None
                                        greeting_remaining = None
                                        self.log_trigger('감지', '새로운 상대 연결')
                                        keyword_skip = False
                                        skip_attempts = 0
                                        skip_retry_at = 0.0
                                        active_sequence = list(cfg.get('messages', [])) if cfg.get('auto_greeting') else []
                                        active_stop_on_reply = bool(cfg.get('stop_on_reply'))
                                        next_due = now + varied_delay(active_sequence[0]['delay'], cfg, 'greeting') if active_sequence else None
                                        # Detect incoming chat messages conservatively; site DOM may vary.
                                        seen_inbound = self.inbound_count(page)
                                    elapsed_enabled, elapsed_seconds = self.elapsed_config
                                    if elapsed_enabled and not elapsed_notified and now - connected_since >= elapsed_seconds:
                                        elapsed_notified = True
                                        self.sound_events.put('elapsed')
                                        self.log_trigger('감지', f'대화 경과 {elapsed_seconds}초 알람')
                                    if filter_decision is None:
                                        profile = self.read_partner_profile(page)
                                        if profile['state'] == 'public':
                                            age, gender = profile['age'], profile['gender']
                                            if age not in active_filter.get('allowed_ages', []) or gender not in active_filter.get('allowed_genders', []):
                                                filter_decision = 'skip'
                                            else:
                                                filter_decision = 'allow'
                                        elif profile['state'] == 'private':
                                            filter_decision = 'skip' if active_filter.get('private_policy') == 'skip' else 'allow'
                                        elif profile['state'] == 'error':
                                            filter_decision = 'error'
                                        elif now >= filter_deadline:
                                            filter_decision = 'skip' if active_filter.get('private_policy') == 'skip' else 'allow'
                                        if filter_decision == 'skip':
                                            if active_filter.get('filter_block', False):
                                                post_action = 'block'
                                                self.log_trigger('예약', '매칭 필터 불일치 · 종료 후 차단')
                                            greeting_cancelled = True
                                            next_due = None
                                            self.sound_events.put('filter_skip')
                                            status = '필터 불일치 · 종료 준비'
                                        elif filter_decision == 'error':
                                            greeting_cancelled = True
                                            next_due = None
                                            status = '프로필 확인 오류 · 자동 인사 및 종료 중단'
                                        elif filter_decision is None:
                                            status = '상대 프로필 확인 중'
                                    try:
                                        count_messages = page.locator('[data-hf-chat-message][data-hf-chat-side="peer"]').evaluate_all("els => els.map(e => [e.id + ':' + e.getAttribute('data-hf-chat-group-time'), e.querySelector('[data-hf-chat-bubble]')?.textContent || ''])")
                                        for ident, body in count_messages:
                                            if ident in count_seen: continue
                                            count_seen.add(ident)
                                            for category, groups in [('exit', active_filter.get('exit_keyword_groups', [active_filter.get('exit_keywords', '')])), ('reply', [r['keyword'] for r in active_filter.get('keyword_replies', [])])]:
                                                for group in set(groups):
                                                    if any(k.strip().casefold() in body.casefold() for k in group.split(',') if k.strip()):
                                                        self.sound_events.put(('count', category, group))
                                    except Exception:
                                        pass
                                    if active_filter.get('exit_keywords_enabled') and not keyword_skip and (not active_filter.get('exit_window_enabled', True) or now - connected_since < float(active_filter.get('exit_window', 60))):
                                        keywords = [k.strip().casefold() for k in active_filter.get('exit_keywords', '').split(',') if k.strip()]
                                        try:
                                            incoming = page.locator('[data-hf-chat-message][data-hf-chat-side="peer"] [data-hf-chat-bubble]').all_text_contents()
                                            if any(k in msg.casefold() for k in keywords for msg in incoming):
                                                self.log_trigger('종료', '극혐 키워드: ' + ', '.join(k for k in keywords if any(k in msg.casefold() for msg in incoming)))
                                                for group, action in active_filter.get('exit_actions', {}).items():
                                                    if any(k.strip().casefold() in msg.casefold() for k in group.split(',') if k.strip() for msg in incoming):
                                                        if action.get('report'): post_action = 'report'
                                                        elif action.get('block') and not post_action: post_action = 'block'
                                                keyword_skip = True
                                                skip_retry_at = now + varied_delay(active_filter.get('exit_keyword_delay', 2), active_filter, 'exit')
                                                self.sound_events.put('keyword_skip')
                                                filter_decision = 'skip'
                                                greeting_cancelled = True
                                                next_due = None
                                                if pending and pending['kind'] == 'greeting':
                                                    self.clear_owned_input(page, pending['text'])
                                                    pending = None
                                        except Exception:
                                            pass
                                    if filter_decision == 'skip' and not keyword_skip and now - connected_since < filter_wait:
                                        status = f'필터 불일치 · 종료까지 {max(0, filter_wait - (now - connected_since)):.1f}초'
                                    elif filter_decision == 'skip' and now >= skip_retry_at and skip_attempts < 5:
                                        skip_attempts += 1
                                        skip_retry_at = now + 1.0
                                        if self.end_chat_if_safe(page):
                                            skip_attempts = 5
                                            self.log_trigger('종료', '대화 종료 확인 클릭 완료')
                                            status = '필터 불일치 · 종료 확인 클릭 완료'
                                        else:
                                            status = '필터 스킵 재시도' if skip_attempts < 5 else '필터 스킵 실패 · 직접 확인 필요'
                                    if active_filter.get('reply_window_enabled', True) and now - connected_since >= float(active_filter.get('keyword_reply_window', 60)):
                                        keyword_queue.clear()
                                        keyword_due = None
                                    if filter_decision == 'allow' and active_filter.get('keyword_reply_enabled') and (not active_filter.get('reply_window_enabled', True) or now - connected_since < float(active_filter.get('keyword_reply_window', 60))):
                                        try:
                                            messages = page.locator('[data-hf-chat-message][data-hf-chat-side="peer"]').evaluate_all("els => els.map(e => [e.id + ':' + e.getAttribute('data-hf-chat-group-time'), e.querySelector('[data-hf-chat-bubble]')?.textContent || ''])")
                                            for ident, body in messages:
                                                if ident in keyword_seen: continue
                                                keyword_seen.add(ident)
                                                for rule in active_filter.get('keyword_replies', []):
                                                    triggers = tuple(sorted(set(k.strip().casefold() for k in rule['keyword'].split(',') if k.strip())))
                                                    key = triggers
                                                    if triggers and any(k in body.casefold() for k in triggers):
                                                        if key not in keyword_replied:
                                                            keyword_replied.add(key)
                                                            self.log_trigger('감지', ', '.join(k for k in triggers if k in body.casefold()))
                                                            if rule.get('alarm'):
                                                                self.sound_events.put('keyword_reply_alarm')
                                                            answers = [[part.strip()[:60] for part in v.split('>') if part.strip()] for v in rule['reply'].split(',') if v.strip()]
                                                            answers = [v for v in answers if v]
                                                            if answers:
                                                                selected = random.choice(answers)
                                                                keyword_queue.append((varied_delay(rule['delay'], active_filter, 'reply'), selected))
                                                                self.log_trigger('예약', ' → '.join(selected))
                                                        else:
                                                            self.log_trigger('무시', '이미 발동: ' + ', '.join(triggers))
                                                        break
                                            if keyword_queue and pending is None and keyword_due is None:
                                                keyword_due = now + keyword_queue[0][0]
                                                self.log_trigger('예약', f'{keyword_queue[0][0]:.1f}초 후 전송')
                                            if keyword_queue and pending is None and keyword_due is not None and now >= keyword_due:
                                                _, sequence = keyword_queue[0]
                                                answer = sequence[0]
                                                if self.fill_message(page, answer):
                                                    keyword_queue.pop(0)
                                                    keyword_due = None
                                                    pending = {'text': answer, 'due': now, 'kind': 'preset', 'session': session, 'followups': sequence[1:]}
                                        except Exception:
                                            pass
                                    if filter_decision == 'allow' and active_sequence and not greeting_cancelled and next_msg == 0 and next_due is not None:
                                        greeting_notice = True
                                    if filter_decision == 'allow' and active_stop_on_reply and self.inbound_count(page) > seen_inbound:
                                        greeting_cancelled = True
                                        next_due = None
                                        if pending and pending['kind'] == 'greeting':
                                            self.clear_owned_input(page, pending['text'])
                                            pending = None
                                    if keyword_queue or (pending and pending['kind'] == 'preset'):
                                        if next_due is not None:
                                            greeting_remaining = max(0, next_due - now)
                                            next_due = None
                                    elif greeting_remaining is not None:
                                        if not greeting_cancelled:
                                            next_due = now + greeting_remaining
                                        greeting_remaining = None
                                    if filter_decision == 'allow' and not greeting_cancelled and not keyword_queue and pending is None and next_due is not None and now >= next_due:
                                        if next_msg < len(active_sequence):
                                            step = active_sequence[next_msg]
                                            sent_text = random.choice([t for t in [step['text'], *step.get('alternatives', [step.get('alternative', '')])] if t])
                                            if self.fill_message(page, sent_text):
                                                actual_delay = varied_delay(typing_delay(sent_text), cfg, 'typing')
                                                pending = {'text': sent_text, 'due': now + actual_delay,
                                                           'kind': 'greeting', 'session': session}
                                                next_due = None
                                                status = f'시작 인사 입력됨 · {actual_delay:.1f}초 후 전송'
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
        """Read only the partner profile value from the actual site DOM."""
        try:
            loc = page.locator('.random-chat-peer-profile-copy strong')
            for i in range(loc.count()):
                node = loc.nth(i)
                if not node.is_visible():
                    continue
                value = node.text_content(timeout=500) or ''
                normalized = re.sub(r'\s+', '', value).replace('～', '~').replace('–', '~')
                ages = ['19세 이하', '20~24세', '25~34세', '35~44세', '45세 이상']
                age = next((a for a in ages if a.replace(' ', '') in normalized), None)
                gender = next((g for g in ('남성', '여성') if g in normalized), None)
                if age and gender:
                    return {'state': 'public', 'age': age, 'gender': gender}
                if not normalized or '비공개' in normalized or '미공개' in normalized:
                    return {'state': 'private'}
                return {'state': 'pending'}
            return {'state': 'private'}
        except Exception:
            return {'state': 'pending'}

    @staticmethod
    def end_chat_if_safe(page):
        """Click only the site's two explicit end-chat controls."""
        try:
            if page.locator('#chat_field').input_value(timeout=500).strip():
                return False
            confirm = page.locator('button.stage8-random-end-confirming:visible')
            if not visible(confirm):
                first = page.locator('button.stage8-random-end-action:not(.stage8-random-end-confirming):visible')
                first.first.click(timeout=1000)
            confirm.first.click(timeout=3000)
            return True
        except Exception:
            return False

    @staticmethod
    def inbound_count(page, on_error=0):
        # Site-specific incoming message DOM isn't yet verified. A conservative
        # selector: only count explicitly labelled incoming messages.
        try:
            return page.locator('[data-hf-chat-message][data-hf-chat-side="peer"], [data-role="incoming"], [data-sender="other"], .message.incoming').count()
        except Exception:
            return on_error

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

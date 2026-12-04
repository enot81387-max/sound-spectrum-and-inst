import os
import sys
import string
import time
import threading
import tkinter as tk
from tkinter import ttk, simpledialog, messagebox, filedialog  # <-- Добавлен filedialog
import pygame

# ---------- Пути ----------
def get_base_dir() -> str:
    """Папка рядом с .exe (или со скриптом)."""
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__))

def get_bundled_dir() -> str:
    """Папка, куда PyInstaller распаковывает вшитые файлы (--add-data)."""
    if hasattr(sys, "_MEIPASS"):
        return sys._MEIPASS
    return get_base_dir()

BASE_DIR = get_base_dir()
DOWNLOAD_DIR = os.path.join(BASE_DIR, "Downloads")
AUDIO_EXT = (".mp3", ".wav", ".ogg", ".flac", ".m4a", ".aac", ".wma", ".opus", ".webm")

# Папки, которые не сканируем (для скорости)
SKIP_DIRS = {
    "windows", "$recycle.bin", "system volume information",
    "node_modules", ".git", "__pycache__", "winsxs", "temp",
}

def iter_drives():
    """Все диски (Windows) или корень / (Linux/macOS)."""
    if sys.platform.startswith("win"):
        for letter in string.ascii_uppercase:
            root = f"{letter}:\\"
            if os.path.exists(root):
                yield root
    else:
        yield "/"

# ---------- Аудио ----------
pygame.mixer.init()

def get_duration(path: str) -> float:
    try:
        from mutagen import File as MFile
        f = MFile(path)
        if f is not None and getattr(f, "info", None) is not None:
            return float(f.info.length)
    except Exception:
        pass
    try:
        return float(pygame.mixer.Sound(path).get_length())
    except Exception:
        return 0.0

def fmt_time(t: float) -> str:
    t = int(max(0, t))
    return f"{t // 60}:{t % 60:02d}"


class App:
    def __init__(self, root: tk.Tk):
        self.root = root
        root.title("Звуки spectrum и раздражение головы")
        root.geometry("720x560")  # Чуть шире, чтобы влезли новые кнопки
        root.minsize(600, 420)

        self.volume = 0.7
        self.current_path = None
        self.duration = 0.0
        self.is_playing = False
        self.is_paused = False
        self.dragging = False
        
        self.custom_scan_dir = None  # Папка, выбранная пользователем вручную

        self._offset = 0.0
        self._start = time.time()

        self._all_files: list[str] = []
        self._filtered: list[str] = []

        self.myinstants_files: list[str] = []
        self.myinstants_scanning = False

        os.makedirs(DOWNLOAD_DIR, exist_ok=True)

        self._build_ui()
        self.refresh()
        self.scan_myinstants()   # авто-поиск myinstants.mp3
        self._tick()

    # ---------------- UI ----------------
    def _build_ui(self):
        # --- строка поиска ---
        top = ttk.Frame(self.root, padding=6)
        top.pack(fill="x")

        ttk.Label(top, text="Поиск:").pack(side="left")
        self.search_var = tk.StringVar()
        self.search_var.trace_add("write", lambda *_: self.apply_filter())
        ttk.Entry(top, textvariable=self.search_var).pack(
            side="left", fill="x", expand=True, padx=4
        )

        # Кнопки в верхней панели
        ttk.Button(top, text="↓", width=3, command=self.on_download).pack(side="left")
        ttk.Button(top, text="📁 Папка", width=9, command=self.select_folder).pack(side="left", padx=(4, 0))
        ttk.Button(top, text="Сброс", width=7, command=self.clear_custom_folder).pack(side="left", padx=(4, 0))
        ttk.Button(top, text="Обн", width=5, command=self.refresh).pack(side="left", padx=(4, 0))

        # --- отдельный ряд: выбор myinstants.mp3 ---
        row2 = ttk.Frame(self.root, padding=(6, 0, 6, 6))
        row2.pack(fill="x")

        ttk.Label(row2, text="myinstants.mp3:").pack(side="left")
        self.my_combo = ttk.Combobox(row2, state="readonly")
        self.my_combo.pack(side="left", fill="x", expand=True, padx=4)
        self.my_combo.bind("<<ComboboxSelected>>", self.on_myinstants_select)
        ttk.Button(row2, text="🔍 Найти", width=9,
                   command=self.scan_myinstants).pack(side="left")

        # --- список ---
        mid = ttk.Frame(self.root, padding=(6, 0))
        mid.pack(fill="both", expand=True)
        sb = ttk.Scrollbar(mid)
        sb.pack(side="right", fill="y")
        self.listbox = tk.Listbox(mid, yscrollcommand=sb.set, activestyle="dotbox")
        self.listbox.pack(side="left", fill="both", expand=True)
        sb.config(command=self.listbox.yview)
        self.listbox.bind("<Double-Button-1>", self.on_select)

        # --- плеер ---
        bottom = ttk.Frame(self.root, padding=6)
        bottom.pack(fill="x")

        self.play_btn = ttk.Button(bottom, text="▶", width=4, command=self.toggle_pause)
        self.play_btn.pack(side="left")
        ttk.Button(bottom, text="■", width=4, command=self.stop).pack(side="left", padx=(4, 0))

        self.seek = ttk.Scale(bottom, from_=0, to=1, orient="horizontal",
                              command=self._on_seek_move)
        self.seek.pack(side="left", fill="x", expand=True, padx=8)
        self.seek.bind("<ButtonPress-1>", self._seek_press)
        self.seek.bind("<ButtonRelease-1>", self._seek_release)

        self.time_lbl = ttk.Label(bottom, text="0:00 / 0:00")
        self.time_lbl.pack(side="left")

        ttk.Label(bottom, text="🔊").pack(side="left", padx=(8, 0))
        self.vol = ttk.Scale(bottom, from_=0, to=100, orient="horizontal",
                             length=90, command=self.on_volume)
        self.vol.set(self.volume * 100)
        self.vol.pack(side="left")

        self.status = tk.StringVar(value=f"Папка: {BASE_DIR}")
        ttk.Label(self.root, textvariable=self.status, anchor="w",
                  relief="sunken", padding=3).pack(fill="x", side="bottom")

    # ---------------- Выбор папки ----------------
    def select_folder(self):
        folder = filedialog.askdirectory(title="Выберите папку с музыкой")
        if folder:
            self.custom_scan_dir = folder
            self.refresh()
            self.set_status(f"Добавлена папка: {folder}")

    def clear_custom_folder(self):
        if self.custom_scan_dir:
            self.custom_scan_dir = None
            self.refresh()
            self.set_status("Поиск сброшен к стандартной папке")

    # ---------------- Локальные файлы ----------------
    def scan(self) -> list[str]:
        found = set()
        
        # 1. Ищем рядом с exe
        for root_dir, _dirs, files in os.walk(BASE_DIR):
            for f in files:
                if f.lower().endswith(AUDIO_EXT):
                    found.add(os.path.join(root_dir, f))
                    
        # 2. Ищем во вшитых файлах
        bundled = get_bundled_dir()
        if bundled != BASE_DIR:
            for root_dir, _dirs, files in os.walk(bundled):
                for f in files:
                    if f.lower().endswith(AUDIO_EXT):
                        found.add(os.path.join(root_dir, f))

        # 3. Ищем в выбранной пользователем папке
        if self.custom_scan_dir and os.path.exists(self.custom_scan_dir):
            for root_dir, _dirs, files in os.walk(self.custom_scan_dir):
                for f in files:
                    if f.lower().endswith(AUDIO_EXT):
                        found.add(os.path.join(root_dir, f))
                        
        return sorted(list(found), key=lambda p: os.path.basename(p).lower())

    def refresh(self):
        self._all_files = self.scan()
        self.apply_filter()
        self.set_status(f"Найдено файлов: {len(self._all_files)}")

    def apply_filter(self):
        q = self.search_var.get().strip().lower()
        if q:
            self._filtered = [p for p in self._all_files
                              if q in os.path.basename(p).lower() or q in p.lower()]
        else:
            self._filtered = list(self._all_files)

        self.listbox.delete(0, "end")
        for p in self._filtered:
            self.listbox.insert("end", self._short_path(p))

    def on_select(self, _evt=None):
        sel = self.listbox.curselection()
        if not sel:
            return
        self.play_path(self._filtered[sel[0]])

    # ---------------- myinstants.mp3 (поиск по всему компьютеру) ----------------
    def scan_myinstants(self):
        if self.myinstants_scanning:
            return
        self.myinstants_scanning = True
        self.set_status("Поиск myinstants.mp3 по всему компьютеру...")
        threading.Thread(target=self._scan_myinstants_worker, daemon=True).start()

    def _scan_myinstants_worker(self):
        target = "myinstants.mp3"
        results = []
        for drive in iter_drives():
            try:
                for root_dir, dirs, files in os.walk(drive, onerror=lambda e: None):
                    dirs[:] = [d for d in dirs if d.lower() not in SKIP_DIRS]
                    for f in files:
                        if f.lower() == target:
                            results.append(os.path.join(root_dir, f))
            except Exception:
                continue
        self.root.after(0, self._on_myinstants_found, results)

    def _on_myinstants_found(self, results):
        self.myinstants_scanning = False
        self.myinstants_files = results
        self.my_combo["values"] = [self._short_path(p) for p in results]
        if results:
            self.my_combo.current(0)
            self.set_status(f"myinstants.mp3 найден: {len(results)} шт.")
        else:
            self.set_status("myinstants.mp3 не найден на компьютере")

    def on_myinstants_select(self, _evt=None):
        idx = self.my_combo.current()
        if idx < 0 or idx >= len(self.myinstants_files):
            return
        self.play_path(self.myinstants_files[idx])

    # ---------------- Воспроизведение ----------------
    def play_path(self, path: str):
        try:
            pygame.mixer.music.load(path)
        except Exception as e:
            messagebox.showerror("Ошибка", f"Не удалось открыть файл:\n{e}")
            return

        pygame.mixer.music.set_volume(self.volume)
        pygame.mixer.music.play()
        self.current_path = path
        self.duration = get_duration(path)
        self.is_playing = True
        self.is_paused = False
        self._offset = 0.0
        self._start = time.time()
        self.seek.config(to=max(0.1, self.duration), value=0)
        self.play_btn.config(text="⏸")
        self.set_status(f"Играет: {os.path.basename(path)}")

    def _current_pos(self) -> float:
        if not self.is_playing:
            return 0.0
        if self.is_paused:
            return self._offset
        return self._offset + (time.time() - self._start)

    def toggle_pause(self):
        if not self.is_playing:
            self.on_select()
            return
        if self.is_paused:
            pygame.mixer.music.unpause()
            self.is_paused = False
            self._start = time.time()
            self.play_btn.config(text="⏸")
        else:
            self._offset = self._current_pos()
            pygame.mixer.music.pause()
            self.is_paused = True
            self.play_btn.config(text="▶")

    def stop(self):
        pygame.mixer.music.stop()
        self.is_playing = False
        self.is_paused = False
        self._offset = 0.0
        self.current_path = None
        self.seek.config(value=0)
        self.time_lbl.config(text="0:00 / 0:00")
        self.play_btn.config(text="▶")
        self.set_status("Остановлено")

    def _seek_press(self, _e):
        self.dragging = True

    def _seek_release(self, _e):
        self.dragging = False
        pos = float(self.seek.get())
        self._offset = pos
        self._start = time.time()
        if self.is_playing:
            was_paused = self.is_paused
            try:
                if was_paused:
                    pygame.mixer.music.unpause()
                pygame.mixer.music.set_pos(pos)
                if was_paused:
                    pygame.mixer.music.pause()
            except Exception:
                pass

    def _on_seek_move(self, val):
        if self.dragging:
            self.time_lbl.config(text=f"{fmt_time(float(val))} / {fmt_time(self.duration)}")

    def on_volume(self, val):
        self.volume = max(0.0, min(1.0, float(val) / 100.0))
        pygame.mixer.music.set_volume(self.volume)

    def _tick(self):
        if self.is_playing and not self.is_paused and not self.dragging:
            pos = self._current_pos()
            if self.duration > 0:
                self.seek.config(value=min(pos, self.duration))
            self.time_lbl.config(text=f"{fmt_time(pos)} / {fmt_time(self.duration)}")

            if self.duration > 0 and pos >= self.duration - 0.2:
                if not pygame.mixer.music.get_busy():
                    self.stop()
            elif not pygame.mixer.music.get_busy() and pos > 0.3:
                self.stop()
        self.root.after(300, self._tick)

    # ---------------- Скачивание ----------------
    def on_download(self):
        url = simpledialog.askstring(
            "Загрузить по ссылке",
            "Вставьте ссылку (YouTube / SoundCloud / прямая ссылка):\n(Для YouTube может потребоваться ffmpeg)",
            parent=self.root,
        )
        if not url or not url.strip():
            return
        self.set_status("Загрузка...")
        threading.Thread(target=self._download_worker, args=(url.strip(),), daemon=True).start()

    def _download_worker(self, url: str):
        try:
            import yt_dlp
        except ImportError:
            self.root.after(0, self.set_status,
                            "yt-dlp не установлен: pip install yt-dlp")
            return

        os.makedirs(DOWNLOAD_DIR, exist_ok=True)

        base_opts = {
            "outtmpl": os.path.join(DOWNLOAD_DIR, "%(title)s.%(ext)s"),
            "format": "bestaudio/best",
            "noplaylist": True,
            "quiet": True,
            "no_warnings": True,
            "progress_hooks": [self._dl_hook],
        }

        opts = dict(base_opts)
        opts["postprocessors"] = [{
            "key": "FFmpegExtractAudio",
            "preferredcodec": "mp3",
            "preferredquality": "192",
        }]

        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                ydl.download([url])
        except Exception:
            try:
                with yt_dlp.YoutubeDL(base_opts) as ydl:
                    ydl.download([url])
            except Exception as e:
                self.root.after(0, self.set_status, f"Ошибка загрузки: {e}")
                return

        self.root.after(0, self.set_status, "Загрузка завершена ✔")
        self.root.after(0, self.refresh)

    def _dl_hook(self, d):
        if d.get("status") == "downloading":
            pct = d.get("_percent_str", "").strip()
            self.root.after(0, self.set_status, f"Загрузка... {pct}")
        elif d.get("status") == "finished":
            self.root.after(0, self.set_status, "Обработка файла...")

    # ---------------- Прочее ----------------
    def _short_path(self, p: str) -> str:
        try:
            rel = os.path.relpath(p, BASE_DIR)
            if not rel.startswith(".."):
                return rel
        except ValueError:
            pass
        return p

    def open_downloads(self):
        os.makedirs(DOWNLOAD_DIR, exist_ok=True)
        try:
            if sys.platform.startswith("win"):
                os.startfile(DOWNLOAD_DIR)
            elif sys.platform == "darwin":
                os.system(f'open "{DOWNLOAD_DIR}"')
            else:
                os.system(f'xdg-open "{DOWNLOAD_DIR}"')
        except Exception as e:
            messagebox.showerror("Ошибка", str(e))

    def set_status(self, text: str):
        self.status.set(text)


if __name__ == "__main__":
    root = tk.Tk()
    App(root)
    root.mainloop()

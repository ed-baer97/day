"""Графический интерфейс (Tkinter/ttk) для локального хранилища токенов LPG Token Vault."""

from __future__ import annotations

import os
import queue
import time
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from typing import Callable

from tools.token_vault import CATEGORIES, CATEGORY_LABELS, __version__
from tools.token_vault.bridge import (
    ApprovalManager,
    ApprovalRequest,
    VaultBridgeServer,
    check_existing_bridge,
)
from tools.token_vault.crypto import VaultCryptoError, dpapi_available, generate_token
from tools.token_vault.store import (
    MIN_MASTER_PASSWORD_LEN,
    SecretRecord,
    VaultLockedError,
    VaultNotFoundError,
    VaultStore,
)

DEFAULT_IDLE_LOCK_MINUTES = 30.0


def idle_lock_seconds_from_env() -> float:
    """Возвращает таймаут автоблокировки GUI в секундах из LPG_VAULT_IDLE_LOCK_MINUTES (0 = выкл)."""
    raw = os.environ.get("LPG_VAULT_IDLE_LOCK_MINUTES", "").strip()
    if not raw:
        return DEFAULT_IDLE_LOCK_MINUTES * 60.0
    try:
        minutes = float(raw)
    except ValueError:
        return DEFAULT_IDLE_LOCK_MINUTES * 60.0
    if minutes <= 0:
        return 0.0
    return minutes * 60.0


_ACTION_LABELS: dict[str, str] = {
    "get": "ЧТЕНИЕ СЕКРЕТА",
    "set": "ЗАПИСЬ / ОБНОВЛЕНИЕ СЕКРЕТА",
    "delete": "УДАЛЕНИЕ СЕКРЕТА",
}

_ACTION_COLORS: dict[str, str] = {
    "get": "#1565C0",
    "set": "#E65100",
    "delete": "#C62828",
}

_SECRET_TEMPLATES: tuple[tuple[str, str, str, str], ...] = (
    ("— Выбрать шаблон проекта —", "other", "", ""),
    ("server/auth_secret", "central_server", "", "Секрет подписи сессий центрального сервера (AUTH_SECRET)"),
    ("server/admin_password", "central_server", "", "Пароль администратора центрального сервера (ADMIN_PASSWORD)"),
    ("server/postgres_password", "central_server", "", "Пароль PostgreSQL (POSTGRES_PASSWORD)"),
    ("server/ingest_token", "central_server", "", "Общий токен приёма телеметрии (INGEST_TOKEN)"),
    ("server/gps_ingest_token", "central_server", "", "Токен приёма GPS-телеметрии (GPS_INGEST_TOKEN)"),
    ("server/edge_release_private_key", "central_server", "", "Приватный ключ Ed25519 подписи OTA-релизов"),
    ("server/edge_release_public_key", "central_server", "", "Публичный ключ Ed25519 проверки OTA-релизов"),
    ("shelly/agzs-01/tank-1", "shelly", "АГЗС-01", "X-Device-Token датчика уровня Shelly Plus Uni"),
    ("station/agzs-01/edge_token", "station_edge", "АГЗС-01", "Токен синхронизации узла station-edge (AGZS_DEVICE_TOKEN)"),
    ("vps/ssh_password", "vps_ssh", "", "Доступ SSH к центральному VPS"),
)


class SecretDialog(tk.Toplevel):
    """Диалог создания или редактирования токена."""

    def __init__(
        self,
        parent: tk.Misc,
        *,
        record: SecretRecord | None = None,
        on_save: Callable[[dict[str, object]], bool],
    ) -> None:
        super().__init__(parent)
        self.title("Редактировать токен" if record else "Новый токен")
        self.resizable(False, False)
        self.transient(parent)
        self.grab_set()
        self._on_save = on_save
        self._is_edit = record is not None

        frame = ttk.Frame(self, padding=14)
        frame.grid(row=0, column=0, sticky="nsew")

        row = 0
        if not self._is_edit:
            ttk.Label(frame, text="Шаблон:").grid(row=row, column=0, sticky="w", pady=4)
            self._tpl_var = tk.StringVar(value=_SECRET_TEMPLATES[0][0])
            tpl_cb = ttk.Combobox(
                frame,
                textvariable=self._tpl_var,
                values=[t[0] for t in _SECRET_TEMPLATES],
                state="readonly",
                width=46,
            )
            tpl_cb.grid(row=row, column=1, columnspan=2, sticky="ew", pady=4)
            tpl_cb.bind("<<ComboboxSelected>>", self._apply_template)
            row += 1

        ttk.Label(frame, text="Имя ключа *:").grid(row=row, column=0, sticky="w", pady=4)
        self._name_var = tk.StringVar(value=record.meta.name if record else "")
        name_entry = ttk.Entry(frame, textvariable=self._name_var, width=48)
        name_entry.grid(row=row, column=1, columnspan=2, sticky="ew", pady=4)
        if self._is_edit:
            name_entry.configure(state="readonly")
        row += 1

        ttk.Label(frame, text="Категория *:").grid(row=row, column=0, sticky="w", pady=4)
        cat_labels = [label for _, label in CATEGORIES]
        initial_cat_label = CATEGORY_LABELS.get(
            record.meta.category if record else "shelly", "Другое"
        )
        self._cat_var = tk.StringVar(value=initial_cat_label)
        ttk.Combobox(
            frame,
            textvariable=self._cat_var,
            values=cat_labels,
            state="readonly",
            width=46,
        ).grid(row=row, column=1, columnspan=2, sticky="ew", pady=4)
        row += 1

        ttk.Label(frame, text="Заправка (АГЗС):").grid(row=row, column=0, sticky="w", pady=4)
        self._station_var = tk.StringVar(value=record.meta.station if record else "")
        ttk.Entry(frame, textvariable=self._station_var, width=48).grid(
            row=row, column=1, columnspan=2, sticky="ew", pady=4
        )
        row += 1

        ttk.Label(frame, text="Описание:").grid(row=row, column=0, sticky="w", pady=4)
        self._desc_var = tk.StringVar(value=record.meta.description if record else "")
        ttk.Entry(frame, textvariable=self._desc_var, width=48).grid(
            row=row, column=1, columnspan=2, sticky="ew", pady=4
        )
        row += 1

        ttk.Label(frame, text="Теги (через запятую):").grid(row=row, column=0, sticky="w", pady=4)
        self._tags_var = tk.StringVar(
            value=", ".join(record.meta.tags) if record else ""
        )
        ttk.Entry(frame, textvariable=self._tags_var, width=48).grid(
            row=row, column=1, columnspan=2, sticky="ew", pady=4
        )
        row += 1

        ttk.Label(frame, text="Значение токена *:").grid(row=row, column=0, sticky="w", pady=4)
        self._val_var = tk.StringVar(value=record.value if record else "")
        self._val_entry = ttk.Entry(frame, textvariable=self._val_var, width=36, show="•")
        self._val_entry.grid(row=row, column=1, sticky="ew", pady=4)

        val_btns = ttk.Frame(frame)
        val_btns.grid(row=row, column=2, sticky="e", padx=(6, 0))
        self._show_val = False
        self._toggle_btn = ttk.Button(
            val_btns, text="Показать", width=10, command=self._toggle_show
        )
        self._toggle_btn.pack(side="left", padx=(0, 4))
        ttk.Button(val_btns, text="Сгенерировать", command=self._gen_token).pack(side="left")
        row += 1

        btn_bar = ttk.Frame(frame)
        btn_bar.grid(row=row, column=0, columnspan=3, sticky="e", pady=(14, 0))
        ttk.Button(btn_bar, text="Отмена", command=self.destroy).pack(side="right", padx=(6, 0))
        ttk.Button(btn_bar, text="Сохранить", command=self._submit).pack(side="right")

        self.bind("<Escape>", lambda _e: self.destroy())
        if not self._is_edit:
            name_entry.focus_set()
        else:
            self._val_entry.focus_set()

    def _apply_template(self, _event: object = None) -> None:
        selected = self._tpl_var.get()
        for name, cat, station, desc in _SECRET_TEMPLATES[1:]:
            if name == selected:
                self._name_var.set(name)
                self._cat_var.set(CATEGORY_LABELS.get(cat, "Другое"))
                self._station_var.set(station)
                self._desc_var.set(desc)
                break

    def _toggle_show(self) -> None:
        self._show_val = not self._show_val
        self._val_entry.configure(show="" if self._show_val else "•")
        self._toggle_btn.configure(text="Скрыть" if self._show_val else "Показать")

    def _gen_token(self) -> None:
        self._val_var.set(generate_token(32))
        if not self._show_val:
            self._toggle_show()

    def _submit(self) -> None:
        name = self._name_var.get().strip()
        value = self._val_var.get()
        if not name or not value:
            messagebox.showwarning("Проверка", "Заполните имя ключа и значение токена.", parent=self)
            return
        label_to_code = {label: code for code, label in CATEGORIES}
        category = label_to_code.get(self._cat_var.get(), "other")
        tags = [t.strip() for t in self._tags_var.get().split(",") if t.strip()]
        if self._on_save(
            {
                "name": name,
                "value": value,
                "category": category,
                "station": self._station_var.get().strip(),
                "description": self._desc_var.get().strip(),
                "tags": tags,
            }
        ):
            self.destroy()


class ApprovalDialog(tk.Toplevel):
    """Всплывающее окно подтверждения доступа ИИ к токену."""

    def __init__(self, parent: tk.Misc, request: ApprovalRequest) -> None:
        super().__init__(parent)
        self.request = request
        self._remaining = int(request.timeout_sec)
        self._resolved = False

        self.title("Запрос доступа ИИ — LPG Token Vault")
        self.resizable(False, False)
        self.attributes("-topmost", True)
        self.protocol("WM_DELETE_WINDOW", lambda: self._decide("deny"))

        frame = ttk.Frame(self, padding=16)
        frame.pack(fill="both", expand=True)

        action_title = _ACTION_LABELS.get(request.action, request.action.upper())
        color = _ACTION_COLORS.get(request.action, "#333333")
        header = tk.Label(
            frame,
            text=f"ИИ запрашивает: {action_title}",
            font=("Segoe UI", 12, "bold"),
            fg=color,
        )
        header.pack(anchor="w", pady=(0, 10))

        info = ttk.Frame(frame)
        info.pack(fill="x", pady=(0, 10))

        reason_display = " ".join((request.reason or "Не указана").splitlines())
        if len(reason_display) > 360:
            reason_display = reason_display[:357] + "..."
        rows = [
            ("Клиент:", request.actor[:64]),
            ("Токен / ключ:", request.secret_name[:128]),
            ("Категория:", CATEGORY_LABELS.get(request.category, request.category or "—")),
            ("Заправка:", (request.station or "—")[:128]),
            ("Причина:", reason_display),
        ]
        for idx, (lbl, val) in enumerate(rows):
            ttk.Label(info, text=lbl, font=("Segoe UI", 9, "bold")).grid(
                row=idx, column=0, sticky="nw", padx=(0, 10), pady=2
            )
            ttk.Label(info, text=val, wraplength=380, justify="left").grid(
                row=idx, column=1, sticky="w", pady=2
            )

        if request.action == "set" and request.value_for_set is not None:
            val_frame = ttk.LabelFrame(frame, text="Записываемое значение", padding=8)
            val_frame.pack(fill="x", pady=(0, 10))
            self._val_hidden = True
            self._val_lbl = ttk.Label(
                val_frame,
                text="•" * min(len(request.value_for_set), 32)
                + f"  ({len(request.value_for_set)} симв.)",
                wraplength=360,
            )
            self._val_lbl.pack(side="left", fill="x", expand=True)
            self._reveal_btn = ttk.Button(
                val_frame, text="Показать", width=10, command=self._toggle_value
            )
            self._reveal_btn.pack(side="right", padx=(8, 0))

        self._timer_lbl = ttk.Label(
            frame,
            text=f"Автоматический отказ через {self._remaining} сек.",
            foreground="#666666",
        )
        self._timer_lbl.pack(anchor="w", pady=(0, 12))

        btns = ttk.Frame(frame)
        btns.pack(fill="x")
        ttk.Button(
            btns, text="Разрешить разово", command=lambda: self._decide("allow_once")
        ).pack(side="left", padx=(0, 6))
        if request.action == "get":
            ttk.Button(
                btns, text="Разрешить на 15 мин", command=lambda: self._decide("allow_session")
            ).pack(side="left", padx=(0, 6))
        ttk.Button(
            btns, text="Отклонить", command=lambda: self._decide("deny")
        ).pack(side="right")

        self._prev_grab = self.grab_current()
        self.grab_set()
        self.bell()
        self.lift()
        self.focus_force()
        self._tick()

    def _toggle_value(self) -> None:
        val = self.request.value_for_set or ""
        self._val_hidden = not self._val_hidden
        if self._val_hidden:
            self._val_lbl.configure(text="•" * min(len(val), 32) + f"  ({len(val)} симв.)")
            self._reveal_btn.configure(text="Показать")
        else:
            self._val_lbl.configure(text=val)
            self._reveal_btn.configure(text="Скрыть")

    def _close_dialog(self) -> None:
        try:
            self.grab_release()
        except tk.TclError:
            pass
        if self._prev_grab is not None:
            try:
                if self._prev_grab.winfo_exists():
                    self._prev_grab.grab_set()
            except tk.TclError:
                pass
        self.destroy()

    def _tick(self) -> None:
        if self._resolved or self.request._event.is_set():
            if not self._resolved:
                self._resolved = True
                self._close_dialog()
            return
        self._remaining -= 1
        if self._remaining <= 0:
            self._decide("timeout")
            return
        self._timer_lbl.configure(text=f"Автоматический отказ через {self._remaining} сек.")
        self.after(1000, self._tick)

    def _decide(self, decision: str) -> None:
        if self._resolved:
            return
        self._resolved = True
        self.request.resolve(decision)  # type: ignore[arg-type]
        self._close_dialog()


class TokenVaultApp:
    """Главное окно приложения LPG Token Vault."""

    def __init__(self, vault_dir: Path | None = None) -> None:
        self.store = VaultStore(vault_dir=vault_dir)
        self.root = tk.Tk()
        self.root.title(f"LPG Token Vault v{__version__}")
        self.root.geometry("980x640")
        self.root.minsize(820, 520)

        style = ttk.Style(self.root)
        for theme in ("vista", "xpnative", "clam"):
            if theme in style.theme_names():
                style.theme_use(theme)
                break

        self._ui_queue: queue.Queue[Callable[[], None]] = queue.Queue()
        self._closing = False
        self._open_dialogs: list[ApprovalDialog] = []
        self._open_secret_dialogs: list[SecretDialog] = []

        self.approvals = ApprovalManager(
            prompt_callback=self._schedule_approval_dialog,
            on_grants_changed=self._schedule_refresh,
            is_unlocked_fn=self.store.is_unlocked,
        )
        self.bridge = VaultBridgeServer(
            self.store,
            self.approvals,
            on_data_changed=self._schedule_refresh,
        )
        self.bridge_port = self.bridge.start()

        self._clipboard_clear_job: str | None = None
        self._last_copied_value: str | None = None
        self._idle_lock_sec: float = idle_lock_seconds_from_env()
        self._last_activity_at: float = time.monotonic()
        self._container = ttk.Frame(self.root)
        self._container.pack(fill="both", expand=True)

        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        for ev_name in ("<Key>", "<Button>", "<Motion>"):
            self.root.bind_all(ev_name, self._on_user_activity, add="+")

        if not self.store.exists():
            self._show_init_screen()
        else:
            self._show_unlock_screen()

        self._drain_ui_queue()
        self._periodic_grants_tick()

    def run(self) -> None:
        self.root.mainloop()

    def _on_close(self) -> None:
        self._closing = True
        if self._clipboard_clear_job is not None:
            self.root.after_cancel(self._clipboard_clear_job)
            self._clipboard_clear_job = None
        if self._last_copied_value is not None:
            self._clear_clipboard_if_same(self._last_copied_value)
        self.approvals.cancel_all_pending("deny")
        self._close_all_approval_dialogs()
        self.bridge.stop()
        self.store.lock()
        self.root.destroy()

    def _clear_container(self) -> None:
        for child in self._container.winfo_children():
            child.destroy()

    def _enqueue_ui(self, fn: Callable[[], None]) -> None:
        if not self._closing:
            self._ui_queue.put(fn)

    def _drain_ui_queue(self) -> None:
        if self._closing:
            return
        while True:
            try:
                fn = self._ui_queue.get_nowait()
            except queue.Empty:
                break
            try:
                fn()
            except tk.TclError:
                pass
        if not self._closing:
            self.root.after(100, self._drain_ui_queue)

    def _schedule_approval_dialog(self, req: ApprovalRequest) -> None:
        self._enqueue_ui(lambda: self._open_approval_dialog(req))

    def _open_approval_dialog(self, req: ApprovalRequest) -> None:
        if self._closing or not self.store.is_unlocked():
            req.resolve("deny")
            return
        self.root.deiconify()
        dlg = ApprovalDialog(self.root, req)
        self._open_dialogs.append(dlg)
        dlg.bind("<Destroy>", lambda e: self._on_dialog_destroyed(dlg, e.widget), add="+")

    def _touch_activity(self) -> None:
        self._last_activity_at = time.monotonic()

    def _on_user_activity(self, _event: object = None) -> None:
        now = time.monotonic()
        if now - self._last_activity_at >= 1.0:
            self._last_activity_at = now

    def _on_dialog_destroyed(self, dlg: ApprovalDialog, widget: object) -> None:
        if widget is dlg and dlg in self._open_dialogs:
            self._open_dialogs.remove(dlg)
            self._touch_activity()

    def _close_all_approval_dialogs(self) -> None:
        for dlg in list(self._open_dialogs):
            try:
                if dlg.winfo_exists():
                    dlg._decide("deny")
            except tk.TclError:
                pass
        self._open_dialogs.clear()

    def _schedule_refresh(self) -> None:
        self._enqueue_ui(self._refresh_all_if_unlocked)

    def _periodic_grants_tick(self) -> None:
        if self._closing:
            return
        if self.store.is_unlocked():
            if (
                self._idle_lock_sec > 0
                and not any(d.winfo_exists() for d in self._open_dialogs)
                and time.monotonic() - self._last_activity_at >= self._idle_lock_sec
            ):
                self._lock_vault(auto=True)
                self.root.after(5000, self._periodic_grants_tick)
                return
            if hasattr(self, "_grants_tree") and self._grants_tree.winfo_exists():
                self._refresh_grants()
        self.root.after(5000, self._periodic_grants_tick)

    # --- Экран первичной инициализации ---

    def _show_init_screen(self) -> None:
        self._clear_container()
        box = ttk.Frame(self._container, padding=30)
        box.place(relx=0.5, rely=0.45, anchor="center")

        ttk.Label(
            box,
            text="Создание хранилища токенов LPG",
            font=("Segoe UI", 15, "bold"),
        ).pack(pady=(0, 8))
        ttk.Label(
            box,
            text=f"Зашифрованная база будет создана в:\n{self.store.db_path}",
            justify="center",
            foreground="#555555",
        ).pack(pady=(0, 18))

        pw1 = tk.StringVar()
        pw2 = tk.StringVar()
        use_dpapi = tk.BooleanVar(value=False)

        form = ttk.Frame(box)
        form.pack(fill="x")
        ttk.Label(form, text=f"Мастер-пароль (мин. {MIN_MASTER_PASSWORD_LEN} символов):").grid(row=0, column=0, sticky="w", pady=4)
        e1 = ttk.Entry(form, textvariable=pw1, show="•", width=34)
        e1.grid(row=0, column=1, padx=(10, 0), pady=4)
        ttk.Label(form, text="Повторите мастер-пароль:").grid(row=1, column=0, sticky="w", pady=4)
        e2 = ttk.Entry(form, textvariable=pw2, show="•", width=34)
        e2.grid(row=1, column=1, padx=(10, 0), pady=4)

        if dpapi_available():
            ttk.Checkbutton(
                box,
                text=(
                    "Разрешить быстрый вход через Windows DPAPI. "
                    "Любая программа этой учётной записи сможет расшифровать сейф без мастер-пароля."
                ),
                variable=use_dpapi,
            ).pack(anchor="w", pady=(10, 14))

        def create() -> None:
            if pw1.get() != pw2.get():
                messagebox.showerror("Ошибка", "Пароли не совпадают.", parent=self.root)
                return
            try:
                self.store.initialize(pw1.get(), enable_dpapi=use_dpapi.get())
            except Exception as exc:
                messagebox.showerror("Ошибка", str(exc), parent=self.root)
                return
            self._show_main_screen()

        ttk.Button(box, text="Создать хранилище", command=create).pack(pady=6)
        e2.bind("<Return>", lambda _e: create())
        e1.focus_set()

    # --- Экран разблокировки ---

    def _show_unlock_screen(self, *, notice: str | None = None) -> None:
        self._clear_container()
        box = ttk.Frame(self._container, padding=30)
        box.place(relx=0.5, rely=0.45, anchor="center")

        ttk.Label(
            box,
            text="LPG Token Vault",
            font=("Segoe UI", 16, "bold"),
        ).pack(pady=(0, 6))
        ttk.Label(
            box,
            text=f"Мост для ИИ слушает 127.0.0.1:{self.bridge_port} (сейф заблокирован)",
            foreground="#555555",
        ).pack(pady=(0, 10 if notice else 18))
        if notice:
            ttk.Label(box, text=notice, foreground="#B26A00").pack(pady=(0, 14))

        if self.store.has_dpapi() and dpapi_available():
            def unlock_dpapi() -> None:
                if self.store.unlock_with_dpapi():
                    self._show_main_screen()
                else:
                    messagebox.showerror(
                        "Ошибка DPAPI",
                        "Не удалось разблокировать через Windows DPAPI. Введите мастер-пароль.",
                        parent=self.root,
                    )

            ttk.Button(
                box,
                text="Войти через Windows DPAPI",
                command=unlock_dpapi,
                width=30,
            ).pack(pady=(0, 14))
            ttk.Separator(box, orient="horizontal").pack(fill="x", pady=(0, 14))

        pw_var = tk.StringVar()
        ttk.Label(box, text="Мастер-пароль:").pack(anchor="w")
        pw_entry = ttk.Entry(box, textvariable=pw_var, show="•", width=34)
        pw_entry.pack(pady=(4, 10))

        def unlock_pw() -> None:
            if self.store.unlock_with_password(pw_var.get()):
                self._show_main_screen()
            else:
                messagebox.showerror("Отказ", "Неверный мастер-пароль.", parent=self.root)
                pw_var.set("")

        ttk.Button(box, text="Разблокировать", command=unlock_pw, width=20).pack()
        pw_entry.bind("<Return>", lambda _e: unlock_pw())
        pw_entry.focus_set()

    # --- Основной интерфейс ---

    def _show_main_screen(self) -> None:
        self._touch_activity()
        self._clear_container()

        # Верхняя панель статуса
        top = ttk.Frame(self._container, padding=(12, 8))
        top.pack(fill="x")
        ttk.Label(top, text="LPG Token Vault", font=("Segoe UI", 12, "bold")).pack(side="left")
        self._status_lbl = ttk.Label(
            top,
            text=f"  •  Сейф открыт  •  MCP-мост: 127.0.0.1:{self.bridge_port}",
            foreground="#2E7D32",
        )
        self._status_lbl.pack(side="left", padx=(8, 0))
        ttk.Button(top, text="Заблокировать", command=self._lock_vault).pack(side="right")

        notebook = ttk.Notebook(self._container)
        notebook.pack(fill="both", expand=True, padx=10, pady=(0, 10))

        self._build_secrets_tab(notebook)
        self._build_audit_tab(notebook)
        self._build_settings_tab(notebook)

        self._refresh_all_if_unlocked()

    def _build_secrets_tab(self, notebook: ttk.Notebook) -> None:
        tab = ttk.Frame(notebook, padding=10)
        notebook.add(tab, text="Токены и секреты")

        # Фильтры
        flt = ttk.Frame(tab)
        flt.pack(fill="x", pady=(0, 8))
        ttk.Label(flt, text="Категория:").pack(side="left")
        self._cat_filter_var = tk.StringVar(value="Все")
        cat_cb = ttk.Combobox(
            flt,
            textvariable=self._cat_filter_var,
            values=["Все", *[label for _, label in CATEGORIES]],
            state="readonly",
            width=24,
        )
        cat_cb.pack(side="left", padx=(6, 14))
        cat_cb.bind("<<ComboboxSelected>>", lambda _e: self._refresh_secrets())

        ttk.Label(flt, text="Поиск:").pack(side="left")
        self._search_var = tk.StringVar()
        search_entry = ttk.Entry(flt, textvariable=self._search_var, width=30)
        search_entry.pack(side="left", padx=(6, 8))
        search_entry.bind("<KeyRelease>", lambda _e: self._refresh_secrets())

        ttk.Button(flt, text="Обновить", command=self._refresh_secrets).pack(side="right")

        # Таблица секретов
        cols = ("name", "category", "station", "description", "updated_at", "updated_by")
        tree_frame = ttk.Frame(tab)
        tree_frame.pack(fill="both", expand=True)

        self._secrets_tree = ttk.Treeview(tree_frame, columns=cols, show="headings", selectmode="browse")
        headings = [
            ("name", "Имя ключа", 220),
            ("category", "Категория", 145),
            ("station", "АГЗС", 100),
            ("description", "Описание", 260),
            ("updated_at", "Обновлён (UTC)", 135),
            ("updated_by", "Кем", 65),
        ]
        for col, title, width in headings:
            self._secrets_tree.heading(col, text=title)
            self._secrets_tree.column(col, width=width, anchor="w")

        vsb = ttk.Scrollbar(tree_frame, orient="vertical", command=self._secrets_tree.yview)
        self._secrets_tree.configure(yscrollcommand=vsb.set)
        self._secrets_tree.pack(side="left", fill="both", expand=True)
        vsb.pack(side="right", fill="y")
        self._secrets_tree.bind("<Double-1>", lambda _e: self._edit_selected())

        # Нижняя панель кнопок
        btns = ttk.Frame(tab)
        btns.pack(fill="x", pady=(10, 0))
        ttk.Button(btns, text="+ Добавить", command=self._add_secret).pack(side="left", padx=(0, 6))
        ttk.Button(btns, text="Изменить", command=self._edit_selected).pack(side="left", padx=(0, 6))
        ttk.Button(btns, text="Копировать значение", command=self._copy_selected).pack(side="left", padx=(0, 6))
        ttk.Button(btns, text="Показать", command=self._reveal_selected).pack(side="left", padx=(0, 6))
        ttk.Button(btns, text="Удалить", command=self._delete_selected).pack(side="left", padx=(0, 6))
        ttk.Button(btns, text="Импорт из .env", command=self._import_env).pack(side="right")

        self._hint_lbl = ttk.Label(tab, text="", foreground="#555555")
        self._hint_lbl.pack(anchor="w", pady=(6, 0))

    def _build_audit_tab(self, notebook: ttk.Notebook) -> None:
        tab = ttk.Frame(notebook, padding=10)
        notebook.add(tab, text="Доступ ИИ и аудит")

        grants_box = ttk.LabelFrame(tab, text="Активные временные разрешения ИИ (15 мин)", padding=8)
        grants_box.pack(fill="x", pady=(0, 10))

        gcols = ("action", "secret", "actor", "remaining")
        self._grants_tree = ttk.Treeview(grants_box, columns=gcols, show="headings", height=4)
        for col, title, width in (
            ("action", "Действие", 110),
            ("secret", "Токен", 320),
            ("actor", "Клиент", 120),
            ("remaining", "Осталось", 120),
        ):
            self._grants_tree.heading(col, text=title)
            self._grants_tree.column(col, width=width, anchor="w")
        self._grants_tree.pack(side="left", fill="x", expand=True)

        gbtns = ttk.Frame(grants_box)
        gbtns.pack(side="right", fill="y", padx=(10, 0))
        ttk.Button(gbtns, text="Отозвать все", command=self._revoke_all_grants).pack(fill="x", pady=(0, 4))
        ttk.Button(gbtns, text="Обновить", command=self._refresh_audit_tab).pack(fill="x")

        audit_box = ttk.LabelFrame(tab, text="Журнал обращений (аудит)", padding=8)
        audit_box.pack(fill="both", expand=True)

        acols = ("ts", "actor", "action", "secret", "reason", "decision")
        self._audit_tree = ttk.Treeview(audit_box, columns=acols, show="headings")
        for col, title, width in (
            ("ts", "Время (UTC)", 145),
            ("actor", "Кто", 75),
            ("action", "Действие", 85),
            ("secret", "Токен", 190),
            ("reason", "Причина", 260),
            ("decision", "Решение", 110),
        ):
            self._audit_tree.heading(col, text=title)
            self._audit_tree.column(col, width=width, anchor="w")

        avsb = ttk.Scrollbar(audit_box, orient="vertical", command=self._audit_tree.yview)
        self._audit_tree.configure(yscrollcommand=avsb.set)
        self._audit_tree.pack(side="left", fill="both", expand=True)
        avsb.pack(side="right", fill="y")

    def _build_settings_tab(self, notebook: ttk.Notebook) -> None:
        tab = ttk.Frame(notebook, padding=14)
        notebook.add(tab, text="Настройки")

        info = ttk.LabelFrame(tab, text="Хранилище", padding=10)
        info.pack(fill="x", pady=(0, 12))
        ttk.Label(info, text=f"База данных: {self.store.db_path}").pack(anchor="w")
        ttk.Label(
            info,
            text=f"Локальный MCP-мост: http://127.0.0.1:{self.bridge_port} (авторизация по bridge.json)",
        ).pack(anchor="w", pady=(4, 0))

        dpapi_box = ttk.LabelFrame(tab, text="Быстрый вход через Windows DPAPI", padding=10)
        dpapi_box.pack(fill="x", pady=(0, 12))
        self._dpapi_status_lbl = ttk.Label(dpapi_box, text="")
        self._dpapi_status_lbl.pack(side="left")
        self._dpapi_btn = ttk.Button(dpapi_box, text="", command=self._toggle_dpapi)
        self._dpapi_btn.pack(side="right")

        pw_box = ttk.LabelFrame(tab, text="Смена мастер-пароля", padding=10)
        pw_box.pack(fill="x", pady=(0, 12))
        old_pw = tk.StringVar()
        new_pw1 = tk.StringVar()
        new_pw2 = tk.StringVar()
        ttk.Label(pw_box, text="Текущий пароль:").grid(row=0, column=0, sticky="w", pady=3)
        ttk.Entry(pw_box, textvariable=old_pw, show="•", width=30).grid(row=0, column=1, padx=8, pady=3)
        ttk.Label(pw_box, text="Новый пароль:").grid(row=1, column=0, sticky="w", pady=3)
        ttk.Entry(pw_box, textvariable=new_pw1, show="•", width=30).grid(row=1, column=1, padx=8, pady=3)
        ttk.Label(pw_box, text="Повторите новый:").grid(row=2, column=0, sticky="w", pady=3)
        ttk.Entry(pw_box, textvariable=new_pw2, show="•", width=30).grid(row=2, column=1, padx=8, pady=3)

        def do_change_pw() -> None:
            if new_pw1.get() != new_pw2.get():
                messagebox.showerror("Ошибка", "Новые пароли не совпадают.", parent=self.root)
                return
            try:
                self.store.change_password(old_pw.get(), new_pw1.get())
            except (VaultCryptoError, ValueError) as exc:
                messagebox.showerror("Ошибка", str(exc), parent=self.root)
                return
            old_pw.set("")
            new_pw1.set("")
            new_pw2.set("")
            messagebox.showinfo("Готово", "Мастер-пароль успешно изменён.", parent=self.root)
            self._refresh_audit_tab()

        ttk.Button(pw_box, text="Сменить пароль", command=do_change_pw).grid(
            row=3, column=1, sticky="w", padx=8, pady=(8, 0)
        )

        maint = ttk.LabelFrame(tab, text="Обслуживание", padding=10)
        maint.pack(fill="x")
        ttk.Button(maint, text="Очистить журнал аудита", command=self._clear_audit).pack(side="left")

    # --- Обновление данных ---

    def _refresh_all_if_unlocked(self) -> None:
        if not self.store.is_unlocked():
            return
        if hasattr(self, "_secrets_tree"):
            self._refresh_secrets()
        if hasattr(self, "_audit_tree"):
            self._refresh_audit_tab()
        if hasattr(self, "_dpapi_status_lbl"):
            self._refresh_dpapi_ui()

    def _refresh_secrets(self) -> None:
        try:
            label_to_code = {label: code for code, label in CATEGORIES}
            cat_label = self._cat_filter_var.get()
            cat_code = None if cat_label == "Все" else label_to_code.get(cat_label)
            items = self.store.list_secrets(
                category=cat_code,
                query=self._search_var.get().strip() or None,
            )
        except VaultLockedError:
            return
        self._secrets_tree.delete(*self._secrets_tree.get_children())
        for m in items:
            self._secrets_tree.insert(
                "",
                "end",
                iid=m.name,
                values=(
                    m.name,
                    CATEGORY_LABELS.get(m.category, m.category),
                    m.station,
                    m.description,
                    m.updated_at.replace("T", " "),
                    m.updated_by,
                ),
            )

    def _refresh_grants(self) -> None:
        self._grants_tree.delete(*self._grants_tree.get_children())
        for g in self.approvals.list_grants():
            mins, secs = divmod(g.remaining_sec, 60)
            self._grants_tree.insert(
                "",
                "end",
                values=(g.action, g.secret_name, g.actor, f"{mins:02d}:{secs:02d}"),
            )

    def _refresh_audit_tab(self) -> None:
        self._refresh_grants()
        self._audit_tree.delete(*self._audit_tree.get_children())
        for e in self.store.list_audit(limit=200):
            self._audit_tree.insert(
                "",
                "end",
                values=(
                    e.ts.replace("T", " "),
                    e.actor,
                    e.action,
                    e.secret_name,
                    e.reason,
                    e.decision,
                ),
            )

    def _refresh_dpapi_ui(self) -> None:
        if not dpapi_available():
            self._dpapi_status_lbl.configure(text="Windows DPAPI недоступен на этой ОС")
            self._dpapi_btn.configure(text="Недоступно", state="disabled")
            return
        if self.store.has_dpapi():
            self._dpapi_status_lbl.configure(text="Статус: ВКЛЮЧЁН (быстрый вход без пароля)")
            self._dpapi_btn.configure(text="Отключить DPAPI", state="normal")
        else:
            self._dpapi_status_lbl.configure(
                text=(
                    "Статус: ОТКЛЮЧЁН. Включение позволит любой программе этой учётной записи "
                    "расшифровать сейф без пароля."
                )
            )
            self._dpapi_btn.configure(text="Включить DPAPI", state="normal")

    # --- Действия пользователя ---

    def _selected_name(self) -> str | None:
        sel = self._secrets_tree.selection()
        return sel[0] if sel else None

    def _add_secret(self) -> None:
        dlg: SecretDialog | None = None

        def on_save(data: dict[str, object]) -> bool:
            parent = dlg if dlg is not None and dlg.winfo_exists() else self.root
            name = str(data["name"])
            try:
                self.store.get_secret_meta(name)
                exists = True
            except VaultNotFoundError:
                exists = False
            except (ValueError, VaultLockedError) as exc:
                messagebox.showerror("Ошибка", str(exc), parent=parent)
                return False

            if exists and not messagebox.askyesno(
                "Перезаписать?",
                f"Токен '{name}' уже существует. Перезаписать его значение?",
                parent=parent,
            ):
                return False

            try:
                self.store.set_secret(
                    name=name,
                    value=str(data["value"]),
                    category=str(data["category"]),
                    station=str(data["station"]),
                    description=str(data["description"]),
                    tags=list(data["tags"]),  # type: ignore[arg-type]
                    updated_by="gui",
                )
                self.approvals.revoke("get", name)
                self.store.log_audit(
                    actor="gui",
                    action="set",
                    secret_name=name,
                    reason="Добавление в GUI",
                    decision="ok",
                )
            except Exception as exc:
                messagebox.showerror("Ошибка", str(exc), parent=parent)
                return False
            self._refresh_all_if_unlocked()
            return True

        dlg = SecretDialog(self.root, on_save=on_save)
        self._register_secret_dialog(dlg)

    def _edit_selected(self) -> None:
        name = self._selected_name()
        if not name:
            return
        try:
            record = self.store.get_secret(name)
        except (VaultNotFoundError, VaultLockedError, VaultCryptoError) as exc:
            messagebox.showwarning("Недоступно", str(exc), parent=self.root)
            self._refresh_all_if_unlocked()
            return

        dlg: SecretDialog | None = None

        def on_save(data: dict[str, object]) -> bool:
            parent = dlg if dlg is not None and dlg.winfo_exists() else self.root
            key_name = str(data["name"])
            try:
                self.store.set_secret(
                    name=key_name,
                    value=str(data["value"]),
                    category=str(data["category"]),
                    station=str(data["station"]),
                    description=str(data["description"]),
                    tags=list(data["tags"]),  # type: ignore[arg-type]
                    updated_by="gui",
                )
                self.approvals.revoke("get", key_name)
                self.store.log_audit(
                    actor="gui",
                    action="set",
                    secret_name=key_name,
                    reason="Редактирование в GUI",
                    decision="ok",
                )
            except Exception as exc:
                messagebox.showerror("Ошибка", str(exc), parent=parent)
                return False
            self._refresh_all_if_unlocked()
            return True

        dlg = SecretDialog(self.root, record=record, on_save=on_save)
        self._register_secret_dialog(dlg)

    def _copy_selected(self) -> None:
        name = self._selected_name()
        if not name:
            return
        try:
            record = self.store.get_secret(name)
        except (VaultNotFoundError, VaultLockedError, VaultCryptoError) as exc:
            messagebox.showwarning("Недоступно", str(exc), parent=self.root)
            self._refresh_all_if_unlocked()
            return
        self.root.clipboard_clear()
        self.root.clipboard_append(record.value)
        self._last_copied_value = record.value
        self.store.log_audit(
            actor="gui", action="get", secret_name=name, reason="Копирование в буфер", decision="ok"
        )
        self._hint_lbl.configure(
            text=f"Скопировано значение '{name}'. Буфер обмена будет очищен через 30 сек."
        )
        if self._clipboard_clear_job is not None:
            self.root.after_cancel(self._clipboard_clear_job)
        self._clipboard_clear_job = self.root.after(30_000, self._clear_clipboard_if_same, record.value)
        self._refresh_audit_tab()

    def _clear_clipboard_if_same(self, expected: str) -> None:
        self._clipboard_clear_job = None
        self._last_copied_value = None
        try:
            if self.root.clipboard_get() == expected:
                self.root.clipboard_clear()
                if hasattr(self, "_hint_lbl") and self._hint_lbl.winfo_exists():
                    self._hint_lbl.configure(text="Буфер обмена автоматически очищен.")
        except tk.TclError:
            pass

    def _reveal_selected(self) -> None:
        name = self._selected_name()
        if not name:
            return
        try:
            record = self.store.get_secret(name)
        except (VaultNotFoundError, VaultLockedError, VaultCryptoError) as exc:
            messagebox.showwarning("Недоступно", str(exc), parent=self.root)
            self._refresh_all_if_unlocked()
            return
        self.store.log_audit(
            actor="gui", action="get", secret_name=name, reason="Просмотр в GUI", decision="ok"
        )
        self._refresh_audit_tab()
        messagebox.showinfo(f"Значение: {name}", record.value, parent=self.root)

    def _delete_selected(self) -> None:
        name = self._selected_name()
        if not name:
            return
        if not messagebox.askyesno(
            "Подтверждение удаления",
            f"Удалить токен '{name}'? Это действие необратимо.",
            parent=self.root,
        ):
            return
        try:
            self.store.delete_secret(name)
        except VaultLockedError as exc:
            messagebox.showwarning("Недоступно", str(exc), parent=self.root)
            return
        self.approvals.revoke("get", name)
        self.store.log_audit(
            actor="gui", action="delete", secret_name=name, reason="Удаление в GUI", decision="ok"
        )
        self._refresh_all_if_unlocked()

    def _import_env(self) -> None:
        path_str = filedialog.askopenfilename(
            parent=self.root,
            title="Выберите .env файл для импорта",
            filetypes=[("Env files", "*.env*"), ("All files", "*.*")],
        )
        if not path_str:
            return
        try:
            imported = self.store.import_dotenv(Path(path_str), updated_by="gui")
        except Exception as exc:
            messagebox.showerror("Ошибка импорта", str(exc), parent=self.root)
            return
        for key_name in imported:
            self.approvals.revoke("get", key_name)
        self.store.log_audit(
            actor="gui",
            action="import_env",
            secret_name=Path(path_str).name,
            decision="ok",
            details=f"imported={len(imported)}",
        )
        self._refresh_all_if_unlocked()
        messagebox.showinfo(
            "Импорт завершён",
            f"Импортировано секретов: {len(imported)}\n(значения 'change-me' и пустые пропущены).",
            parent=self.root,
        )

    def _revoke_all_grants(self) -> None:
        count = self.approvals.revoke_all()
        self.store.log_audit(
            actor="gui",
            action="revoke_grants",
            decision="ok",
            details=f"revoked={count}",
        )
        self._refresh_audit_tab()

    def _toggle_dpapi(self) -> None:
        try:
            if self.store.has_dpapi():
                self.store.disable_dpapi()
            else:
                self.store.enable_dpapi()
        except Exception as exc:
            messagebox.showerror("Ошибка DPAPI", str(exc), parent=self.root)
            return
        self._refresh_dpapi_ui()
        self._refresh_audit_tab()

    def _clear_audit(self) -> None:
        if messagebox.askyesno("Очистка журнала", "Очистить все записи аудита?", parent=self.root):
            self.store.clear_audit()
            self._refresh_audit_tab()

    def _register_secret_dialog(self, dlg: SecretDialog) -> None:
        self._open_secret_dialogs = [d for d in self._open_secret_dialogs if d.winfo_exists()]
        self._open_secret_dialogs.append(dlg)

    def _close_all_secret_dialogs(self) -> None:
        for dlg in list(self._open_secret_dialogs):
            try:
                if dlg.winfo_exists():
                    dlg.destroy()
            except Exception:
                pass
        self._open_secret_dialogs.clear()

    def _lock_vault(self, *, auto: bool = False) -> None:
        if self._clipboard_clear_job is not None:
            self.root.after_cancel(self._clipboard_clear_job)
            self._clipboard_clear_job = None
        if self._last_copied_value is not None:
            self._clear_clipboard_if_same(self._last_copied_value)
        if auto:
            self.store.log_audit(
                actor="gui",
                action="auto_lock",
                reason="Автоблокировка по неактивности",
                decision="ok",
            )
        self.store.lock(actor="gui")
        self.approvals.cancel_all_pending("deny")
        self._close_all_approval_dialogs()
        self._close_all_secret_dialogs()
        self.approvals.revoke_all()
        notice = "Сейф автоматически заблокирован из-за неактивности." if auto else None
        self._show_unlock_screen(notice=notice)


def launch_gui(vault_dir: Path | None = None) -> None:
    existing = check_existing_bridge(vault_dir)
    if existing is not None:
        root = tk.Tk()
        root.withdraw()
        messagebox.showinfo(
            "LPG Token Vault",
            f"Хранилище уже запущено (PID {existing.get('pid')}).",
            parent=root,
        )
        root.destroy()
        return
    app = TokenVaultApp(vault_dir=vault_dir)
    app.run()

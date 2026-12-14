"""Design system, Dark/Light CSS tokens, and reusable UI widgets for NiceGUI."""

from __future__ import annotations

import json
from typing import Any, Callable

import redis.exceptions
from nicegui import ui

# Display all contextual help tooltips above the hovered field/pointer so they never cover UI controls below
ui.tooltip.default_props('anchor="top middle" self="bottom middle" offset=[0,10] delay=200')

APP_CUSTOM_CSS = """
@import url('https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700&family=JetBrains+Mono:wght@400;500&display=swap');

:root {
  --nd-accent: #00a94f;
  --nd-accent-hover: #009142;
  --nd-accent-soft: rgba(0, 169, 79, 0.12);
  --nd-bg: #f4f6f9;
  --nd-surface: #ffffff;
  --nd-surface-alt: #f8fafc;
  --nd-border: #e2e8f0;
  --nd-text: #0f172a;
  --nd-muted: #64748b;
  --nd-header-bg: rgba(255, 255, 255, 0.92);
  --nd-sidebar-bg: #ffffff;
}

body.body--dark {
  --nd-accent: #10b981;
  --nd-accent-hover: #059669;
  --nd-accent-soft: rgba(16, 185, 129, 0.15);
  --nd-bg: #0b0f17;
  --nd-surface: #111827;
  --nd-surface-alt: #172033;
  --nd-border: rgba(148, 163, 184, 0.16);
  --nd-text: #f1f5f9;
  --nd-muted: #94a3b8;
  --nd-header-bg: rgba(15, 23, 42, 0.90);
  --nd-sidebar-bg: #0f172a;
}

html, body {
  height: 100%;
  overflow: hidden;
}

body {
  font-family: 'Inter', -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif !important;
  background-color: var(--nd-bg) !important;
  color: var(--nd-text) !important;
}

.font-mono, code, pre, .nicegui-codemirror {
  font-family: 'JetBrains Mono', ui-monospace, SFMono-Regular, Menlo, monospace !important;
}

.nd-header {
  background: var(--nd-header-bg) !important;
  backdrop-filter: blur(12px);
  border-bottom: 1px solid var(--nd-border) !important;
  color: var(--nd-text) !important;
}

.nd-sidebar {
  background: var(--nd-sidebar-bg) !important;
  border-right: 1px solid var(--nd-border) !important;
}

.q-page {
  height: calc(100vh - 3.5rem) !important;
  min-height: 0 !important;
  max-height: calc(100vh - 3.5rem) !important;
  overflow: hidden !important;
}

.nicegui-content {
  padding: 0 !important;
  gap: 0 !important;
  width: 100% !important;
  height: 100% !important;
  overflow: hidden !important;
}

.nd-workspace-splitter {
  width: 100% !important;
  height: calc(100vh - 3.5rem) !important;
  background: var(--nd-bg) !important;
}

.nd-workspace-splitter > .q-splitter__before {
  height: 100% !important;
  overflow-y: auto !important;
  overflow-x: hidden !important;
  background: var(--nd-surface) !important;
}

.nd-workspace-splitter > .q-splitter__after {
  height: 100% !important;
  overflow-y: auto !important;
  overflow-x: hidden !important;
  background: var(--nd-bg) !important;
}

.nd-workspace-splitter > .q-splitter__separator {
  width: 5px !important;
  background-color: var(--nd-border) !important;
  cursor: col-resize !important;
  transition: background-color 0.14s ease;
}

.nd-workspace-splitter > .q-splitter__separator:hover,
.nd-workspace-splitter > .q-splitter__separator:active {
  background-color: var(--nd-accent) !important;
}

.nd-workspace-splitter.nd-saved-collapsed > .q-splitter__before,
.nd-workspace-splitter.nd-saved-collapsed > .q-splitter__separator {
  display: none !important;
}

.nd-workspace-splitter.nd-saved-collapsed > .q-splitter__after {
  flex: 1 1 100% !important;
  width: 100% !important;
}

.nd-saved-panel {
  width: 100%;
  min-height: 100%;
  background: var(--nd-surface) !important;
  display: flex;
  flex-direction: column;
}

.nd-saved-panel-header {
  position: sticky;
  top: 0;
  z-index: 5;
  background: var(--nd-surface) !important;
  border-bottom: 1px solid var(--nd-border) !important;
}

.nd-saved-item {
  background: var(--nd-surface-alt) !important;
  border: 1px solid var(--nd-border) !important;
  border-radius: 10px !important;
  transition: border-color 0.14s ease, box-shadow 0.14s ease, background-color 0.14s ease;
}

.nd-saved-item:hover {
  border-color: var(--nd-accent) !important;
}

.nd-saved-item-active {
  background: var(--nd-accent-soft) !important;
  border: 1.5px solid var(--nd-accent) !important;
  box-shadow: 0 1px 4px rgba(0, 169, 79, 0.10) !important;
}

.nd-main-editor {
  width: 100%;
  min-width: 0;
  padding: 1.25rem 1.5rem;
  display: flex;
  flex-direction: column;
  gap: 1rem;
}

.nd-card {
  background: var(--nd-surface) !important;
  border: 1px solid var(--nd-border) !important;
  border-radius: 12px !important;
  box-shadow: 0 1px 2px rgba(15, 23, 42, 0.04) !important;
}

.nd-subcard {
  background: var(--nd-surface-alt) !important;
  border: 1px solid var(--nd-border) !important;
  border-radius: 10px !important;
}

.nd-muted {
  color: var(--nd-muted) !important;
}

.nd-section-label {
  font-size: 0.69rem;
  font-weight: 700;
  letter-spacing: 0.08em;
  text-transform: uppercase;
  color: var(--nd-muted);
  padding: 0.5rem 0.75rem 0.25rem 0.75rem;
}

.nd-nav-btn {
  width: 100%;
  border-radius: 8px !important;
  justify-content: flex-start !important;
  font-weight: 500 !important;
  font-size: 0.86rem !important;
  text-transform: none !important;
  padding: 6px 10px !important;
  color: var(--nd-muted) !important;
  transition: all 0.14s ease;
}

.nd-nav-btn .q-btn__content {
  width: 100% !important;
  display: flex !important;
  align-items: center !important;
  justify-content: flex-start !important;
}

.nd-nav-badge {
  margin-left: auto !important;
  font-size: 0.68rem !important;
  font-weight: 700 !important;
  padding: 2px 7px !important;
  border-radius: 9999px !important;
}

@layer theme {
  .nd-badge {
    font-weight: 600 !important;
    padding: 3px 8px !important;
    border-radius: 9999px !important;
    line-height: 1.25 !important;
    letter-spacing: 0.01em !important;
  }

  .nd-type-pill {
    font-size: 0.65rem !important;
    font-weight: 700 !important;
    padding: 2px 7px !important;
    border-radius: 9999px !important;
    line-height: 1.2 !important;
    white-space: nowrap !important;
  }

  /* Green badges: crisp white text on vibrant green in BOTH Light and Dark mode */
  .nd-badge-emerald,
  .q-badge.bg-primary,
  .q-badge.bg-positive {
    background-color: #008a40 !important;
    color: #ffffff !important;
    border: 1px solid #007535 !important;
  }

  body.body--dark .nd-badge-emerald,
  body.body--dark .q-badge.bg-primary,
  body.body--dark .q-badge.bg-positive {
    background-color: #059669 !important;
    color: #ffffff !important;
    border: 1px solid #10b981 !important;
  }

  /* Light Mode high-contrast non-green semantic badges */
  .nd-badge-sky {
    background-color: #e0f2fe !important;
    color: #075985 !important;
    border: 1px solid #7dd3fc !important;
  }

  .nd-badge-amber {
    background-color: #fef3c7 !important;
    color: #92400e !important;
    border: 1px solid #fcd34d !important;
  }

  .nd-badge-red {
    background-color: #fee2e2 !important;
    color: #991b1b !important;
    border: 1px solid #fca5a5 !important;
  }

  .nd-badge-neutral {
    background-color: #e2e8f0 !important;
    color: #334155 !important;
    border: 1px solid #cbd5e1 !important;
  }

  /* Dark Mode high-contrast non-green semantic badges */
  body.body--dark .nd-badge-sky {
    background-color: rgba(14, 165, 233, 0.22) !important;
    color: #7dd3fc !important;
    border: 1px solid rgba(56, 189, 248, 0.45) !important;
  }

  body.body--dark .nd-badge-amber {
    background-color: rgba(245, 158, 11, 0.22) !important;
    color: #fcd34d !important;
    border: 1px solid rgba(251, 191, 36, 0.45) !important;
  }

  body.body--dark .nd-badge-red {
    background-color: rgba(239, 68, 68, 0.22) !important;
    color: #fca5a5 !important;
    border: 1px solid rgba(248, 113, 113, 0.45) !important;
  }

  body.body--dark .nd-badge-neutral {
    background-color: rgba(148, 163, 184, 0.18) !important;
    color: #cbd5e1 !important;
    border: 1px solid rgba(148, 163, 184, 0.36) !important;
  }

  .q-tooltip {
    pointer-events: none !important;
    max-width: 350px !important;
    font-size: 0.75rem !important;
    line-height: 1.4 !important;
    padding: 7px 11px !important;
    border-radius: 8px !important;
    background-color: #0f172a !important;
    color: #f8fafc !important;
    border: 1px solid rgba(148, 163, 184, 0.28) !important;
    box-shadow: 0 10px 25px -5px rgba(0, 0, 0, 0.35) !important;
  }

  body.body--dark .q-tooltip {
    background-color: #1e293b !important;
    color: #f1f5f9 !important;
    border: 1px solid rgba(148, 163, 184, 0.38) !important;
  }
}

.nd-nav-btn:hover {
  background: var(--nd-accent-soft) !important;
  color: var(--nd-text) !important;
}

.nd-nav-btn-active {
  background: var(--nd-accent-soft) !important;
  color: var(--nd-accent) !important;
  font-weight: 600 !important;
  box-shadow: inset 3px 0 0 var(--nd-accent);
}

.nd-status-pill {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 4px 10px;
  border-radius: 9999px;
  font-size: 0.76rem;
  font-weight: 500;
  background: var(--nd-surface-alt);
  border: 1px solid var(--nd-border);
  color: var(--nd-text);
}

.nd-code-box {
  border: 1px solid var(--nd-border);
  border-radius: 10px;
  overflow: hidden;
}

.nd-saved-action-btn {
  width: 24px !important;
  height: 24px !important;
  min-width: 24px !important;
  min-height: 24px !important;
}

.q-field__control {
  border-radius: 8px !important;
}
"""


def inject_theme() -> None:
    """Configure Quasar brand colors and inject Dark/Light CSS tokens."""
    ui.colors(
        primary="#00a94f",
        secondary="#0ea5e9",
        accent="#10b981",
        positive="#10b981",
        negative="#ef4444",
        warning="#f59e0b",
        info="#3b82f6",
    )
    ui.add_head_html(f"<style>{APP_CUSTOM_CSS}</style>")


def cm_theme(is_dark: bool) -> str:
    """Return matching CodeMirror theme name for current dark/light mode."""
    return "githubDark" if is_dark else "githubLight"


def copy_to_clipboard(text: str, label: str = "Copied to clipboard") -> None:
    """Copy *text* to browser clipboard and display a sleek toast."""
    ui.clipboard.write(text)
    ui.notify(label, type="positive", position="bottom-right", timeout=1800)


def download_json_file(filename: str, payload: dict[str, Any]) -> None:
    """Trigger browser download of formatted JSON."""
    raw = json.dumps(payload, indent=2).encode("utf-8")
    ui.download(raw, filename=filename, media_type="application/json")


def nd_badge(text: str, variant: str = "emerald", extra_classes: str = "text-xs") -> ui.badge:
    """Create a high-contrast semantic badge readable in both Light and Dark themes."""
    return ui.badge(text, color=None).classes(f"nd-badge nd-badge-{variant} {extra_classes}".strip())


def set_nd_badge_variant(badge: ui.badge, variant: str) -> None:
    """Switch semantic color variant on an existing ``nd_badge``."""
    for v in ("emerald", "sky", "amber", "red", "neutral"):
        badge.classes(remove=f"nd-badge-{v}")
    badge.classes(add=f"nd-badge-{variant}")


def select_opts_with_value(options: list[str] | None, current_value: str | None) -> tuple[list[str], str | None]:
    """Ensure ``ui.select`` never raises ``ValueError`` when *current_value* is empty or custom-typed."""
    clean_opts = list(dict.fromkeys(str(o) for o in (options or []) if str(o)))
    val = str(current_value or "").strip()
    if not val:
        return clean_opts, None
    if val not in clean_opts:
        clean_opts.append(val)
    return clean_opts, val


def format_ui_error(exc: Exception) -> str:
    """Format validation vs. Redis connectivity errors clearly without misleading prefixes."""
    if isinstance(exc, redis.exceptions.RedisError):
        return f"Redis connectivity error: {exc}"
    raw = str(exc).strip()
    for prefix in ("Declaration validation errors: ", "Validation error: "):
        if raw.startswith(prefix):
            raw = raw[len(prefix) :]
    return f"Validation error: {raw}"


def render_tls_listener_fields(
    listen_dict: dict[str, Any],
    cert_names: list[str],
    key_names: list[str],
    mtls_names: list[str],
    on_change: Callable[[], None],
) -> None:
    """Render a crash-proof TLS termination sub-panel (Cert, Key, Protocols, Ciphers, Client mTLS)."""
    cur_cert = str(listen_dict.get("certificate") or "").strip()
    cur_key = str(listen_dict.get("key") or "").strip()
    cur_mtls = str(listen_dict.get("mtls_profile") or "").strip()
    cur_ciphers = str(listen_dict.get("ciphers") or "")
    raw_protos = listen_dict.get("protocols")
    cur_protos = list(raw_protos) if isinstance(raw_protos, list) else ["TLSv1.2", "TLSv1.3"]
    listen_dict["protocols"] = cur_protos

    cert_opts: dict[str, str] = {"": "(Select TLS Certificate *)"} | {c: c for c in cert_names if c}
    if cur_cert and cur_cert not in cert_opts:
        cert_opts[cur_cert] = cur_cert

    key_opts: dict[str, str] = {"": "(Select TLS Private Key *)"} | {k: k for k in key_names if k}
    if cur_key and cur_key not in key_opts:
        key_opts[cur_key] = cur_key

    mtls_opts: dict[str, str] = {"": "(None)"} | {m: m for m in mtls_names if m}
    if cur_mtls not in mtls_opts:
        cur_mtls = ""
        listen_dict["mtls_profile"] = ""

    proto_choices = list(dict.fromkeys(["TLSv1", "TLSv1.1", "TLSv1.2", "TLSv1.3", *cur_protos]))

    with ui.column().classes("w-full nd-subcard p-3.5 gap-3"):
        with ui.row().classes("w-full items-center justify-between flex-wrap gap-2"):
            ui.label("TLS Termination Settings (Certificate, Key, Protocols & Ciphers)").classes(
                "text-xs font-bold uppercase tracking-wider text-emerald-500"
            )
            if not cert_names or not key_names:
                ui.label("Create certificates & private keys under Profiles → TLS to select them below").classes(
                    "text-[11px] nd-muted"
                )

        with ui.row().classes("w-full gap-3 flex-wrap"):
            ui.select(
                options=cert_opts,
                label="TLS Certificate Name *",
                value=cur_cert,
                on_change=lambda e: (listen_dict.update({"certificate": e.value or ""}), on_change()),
            ).props("outlined dense").classes("flex-1 min-w-[200px]").tooltip(
                "Select a TLS Certificate profile configured under Profiles -> TLS (e.g. edge_tls_cert)."
            )
            ui.select(
                options=key_opts,
                label="TLS Private Key Name *",
                value=cur_key,
                on_change=lambda e: (listen_dict.update({"key": e.value or ""}), on_change()),
            ).props("outlined dense").classes("flex-1 min-w-[200px]").tooltip(
                "Select the matching TLS Private Key profile configured under Profiles -> TLS (e.g. edge_tls_key)."
            )

        with ui.row().classes("w-full gap-3 flex-wrap items-center"):
            ui.select(
                options=proto_choices,
                label="TLS Protocols",
                multiple=True,
                value=cur_protos,
                on_change=lambda e: (listen_dict.update({"protocols": list(e.value or [])}), on_change()),
            ).props("outlined dense use-chips").classes("w-64").tooltip(
                "Enabled SSL/TLS protocol versions (`ssl_protocols`, e.g. TLSv1.2, TLSv1.3)."
            )
            ui.input(
                "SSL Ciphers (optional)",
                placeholder="HIGH:!aNULL:!MD5",
                value=cur_ciphers,
                on_change=lambda e: (listen_dict.update({"ciphers": e.value}), on_change()),
            ).props("outlined dense").classes("flex-1 min-w-[180px]").tooltip(
                "Optional OpenSSL cipher suite string (`ssl_ciphers`, e.g. HIGH:!aNULL:!MD5 or ECDHE-ECDSA-AES128-GCM-SHA256)."
            )
            ui.select(
                options=mtls_opts,
                label="Client mTLS Profile (optional)",
                value=cur_mtls,
                on_change=lambda e: (listen_dict.update({"mtls_profile": e.value or ""}), on_change()),
            ).props("outlined dense").classes("w-56").tooltip(
                "Optional Client mTLS Authentication profile from Redis verifying client certificates on TLS handshake."
            )


def confirm_delete_dialog(
    kind_label: str,
    item_name: str,
    on_confirm: Callable[[], Any],
) -> None:
    """Open a modal confirmation popup before deleting a persisted object from Redis."""
    with ui.dialog() as dialog, ui.card().classes("nd-card w-[420px] max-w-[92vw] p-5 gap-3"):
        with ui.row().classes("w-full items-center gap-2.5"):
            with ui.element("div").classes(
                "w-9 h-9 rounded-lg flex items-center justify-center bg-red-500/15 text-red-500"
            ):
                ui.icon("warning_amber", size="20px")
            with ui.column().classes("gap-0"):
                ui.label("Confirm Deletion").classes("text-base font-bold")
                ui.label("This permanently removes the saved object from Redis.").classes("text-xs nd-muted")

        ui.label(f"Are you sure you want to delete {kind_label} '{item_name}'?").classes(
            "text-sm py-1 break-words"
        )

        def _confirm() -> None:
            dialog.close()
            on_confirm()

        with ui.row().classes("w-full items-center justify-end gap-2 pt-1"):
            ui.button("Cancel", on_click=dialog.close).props("outline dense no-caps").classes("px-3")
            ui.button(
                "Delete",
                icon="delete_forever",
                on_click=_confirm,
            ).props("unelevated dense no-caps color=negative").classes("px-3")

    dialog.open()


def render_saved_redis_sidebar(
    container: Any,
    section_subtitle: str,
    entries: list[dict[str, Any]] | None = None,
    empty_message: str = "No available entries yet.",
    error_message: str | None = None,
    on_add: Callable[[], Any] | None = None,
    add_tooltip: str = "Add new entry",
) -> None:
    """Populate the compact vertical 'Available Entries' column immediately right of the navigation menu."""
    items = entries or []
    container.clear()
    with container:
        with ui.column().classes("w-full nd-saved-panel-header px-3.5 py-2.5 gap-1"):
            with ui.row().classes("w-full items-center justify-between no-wrap gap-2"):
                with ui.row().classes("items-center gap-1.5 no-wrap min-w-0"):
                    ui.icon("storage", size="15px").classes("text-emerald-500 shrink-0")
                    ui.label(f"Available Entries ({len(items)})").classes("text-xs font-bold tracking-tight truncate")
                if callable(on_add):
                    ui.button(
                        "Add",
                        icon="add",
                        on_click=on_add,
                    ).props("unelevated dense no-caps size=sm color=primary").classes("px-2.5 shrink-0").tooltip(
                        add_tooltip
                    )
                else:
                    nd_badge(
                        str(len(items)),
                        variant="emerald" if len(items) > 0 else "neutral",
                        extra_classes="text-[10px] font-mono",
                    )
            ui.label(section_subtitle).classes("text-[11px] nd-muted leading-snug")

        with ui.column().classes("w-full p-2.5 gap-1.5 flex-1"):
            if error_message:
                ui.label(f"Redis unavailable: {error_message}").classes(
                    "w-full text-xs text-red-400 bg-red-500/10 border border-red-500/30 rounded-lg px-3 py-2"
                )
                return

            if not items:
                with ui.column().classes("w-full nd-subcard p-4 items-center text-center gap-1.5 my-1"):
                    ui.icon("inventory_2", size="20px").classes("nd-muted opacity-70")
                    ui.label(empty_message).classes("text-xs nd-muted leading-relaxed")
                return

            for entry in items:
                is_sel = bool(entry.get("is_selected"))
                card_cls = "nd-saved-item nd-saved-item-active" if is_sel else "nd-saved-item"
                title = str(entry.get("title") or "")
                subtitle = str(entry.get("subtitle") or "")
                badges: list[tuple[str, str]] = list(entry.get("badges") or [])
                type_badge = str(entry.get("type_badge") or (badges[0][0] if badges else "")).strip()
                type_variant = str(entry.get("type_variant") or "sky")
                on_select = entry.get("on_select")
                on_edit = entry.get("on_edit") or on_select
                edit_tooltip = str(entry.get("edit_tooltip") or "Load into editor")
                on_clone = entry.get("on_clone")
                copy_ep = str(entry.get("copy_endpoint") or "")
                on_delete = entry.get("on_delete")
                del_kind = str(entry.get("delete_kind_label") or "item")

                with ui.row().classes(
                    f"w-full items-center justify-between no-wrap px-2.5 py-1.5 gap-1.5 {card_cls}"
                ):
                    click_row = ui.row().classes("items-center gap-1.5 no-wrap flex-1 min-w-0 cursor-pointer")
                    if callable(on_select):
                        click_row.on("click", lambda _, cb=on_select: cb())
                    with click_row:
                        if type_badge:
                            nd_badge(type_badge, variant=type_variant, extra_classes="nd-type-pill shrink-0")
                        name_lbl = ui.label(title).classes("text-xs font-semibold truncate flex-1 min-w-0")
                        tip_text = f"{title} — {subtitle}" if subtitle else title
                        if tip_text:
                            name_lbl.tooltip(tip_text)

                    with ui.row().classes("items-center gap-0.5 no-wrap shrink-0"):
                        if copy_ep:
                            ui.button(
                                icon="content_copy",
                                on_click=lambda _, p=copy_ep: copy_to_clipboard(p, f"Copied {p}"),
                            ).props("flat dense round size=xs").classes("nd-saved-action-btn").tooltip(
                                f"Copy REST endpoint: {copy_ep}"
                            )
                        if callable(on_edit):
                            ui.button(
                                icon="edit",
                                on_click=lambda _, cb=on_edit: cb(),
                            ).props("flat dense round size=xs color=primary").classes("nd-saved-action-btn").tooltip(
                                edit_tooltip
                            )
                        if callable(on_clone):
                            ui.button(
                                icon="control_point_duplicate",
                                on_click=lambda _, cb=on_clone: cb(),
                            ).props("flat dense round size=xs").classes("nd-saved-action-btn").tooltip(
                                "Clone deployment"
                            )
                        if callable(on_delete):
                            ui.button(
                                icon="delete_outline",
                                on_click=lambda _, dk=del_kind, nm=title, cb=on_delete: confirm_delete_dialog(
                                    dk,
                                    nm,
                                    cb,
                                ),
                            ).props("flat dense round size=xs color=negative").classes("nd-saved-action-btn").tooltip(
                                "Delete from Redis"
                            )


def page_title_bar(
    title: str,
    subtitle: str,
    icon: str,
    badge_text: str = "API v5.7",
    actions: Callable[[], None] | None = None,
) -> None:
    """Render a consistent top-of-section title banner."""
    with ui.row().classes("w-full items-center justify-between gap-4 mb-4"):
        with ui.row().classes("items-center gap-3"):
            with ui.element("div").classes(
                "w-10 h-10 rounded-xl flex items-center justify-center bg-emerald-500/15 text-emerald-600 dark:text-emerald-400"
            ):
                ui.icon(icon, size="22px")
            with ui.column().classes("gap-0"):
                with ui.row().classes("items-center gap-2"):
                    ui.label(title).classes("text-xl font-bold tracking-tight")
                    nd_badge(badge_text, variant="emerald", extra_classes="text-xs font-mono")
                ui.label(subtitle).classes("text-xs nd-muted")
        if actions:
            with ui.row().classes("items-center gap-2"):
                actions()


class LiveJsonPanel:
    """Sticky side card with CodeMirror JSON preview, validation badge, copy/download, and REST URL."""

    def __init__(
        self,
        title: str,
        is_dark_getter: Callable[[], bool],
        register_editor: Callable[[Any], None],
        height_class: str = "h-[520px]",
    ) -> None:
        self._title = title
        self._is_dark_getter = is_dark_getter
        self._current_json_str = "{}"
        self._endpoint_url = ""

        with ui.card().classes("nd-card w-full p-4 gap-3"):
            with ui.row().classes("w-full items-center justify-between"):
                with ui.row().classes("items-center gap-2"):
                    ui.icon("data_object", size="18px").classes("text-emerald-600 dark:text-emerald-400")
                    ui.label(title).classes("text-sm font-semibold")
                self.status_badge = nd_badge("v5.7 Valid", variant="emerald", extra_classes="text-xs")

            self.endpoint_row = ui.row().classes(
                "w-full items-center justify-between nd-subcard px-3 py-1.5 gap-2"
            )
            with self.endpoint_row:
                self.endpoint_label = ui.label("").classes("text-xs font-mono truncate flex-1")
                ui.button(
                    icon="content_copy",
                    on_click=lambda: copy_to_clipboard(self._endpoint_url, "REST API endpoint copied"),
                ).props("flat dense round size=xs").tooltip("Copy REST API path")
            self.endpoint_row.set_visibility(False)

            self.error_banner = ui.label("").classes(
                "w-full text-xs text-red-400 bg-red-500/10 border border-red-500/30 rounded-lg px-3 py-2"
            )
            self.error_banner.set_visibility(False)

            with ui.element("div").classes(f"w-full {height_class} nd-code-box"):
                self.editor = ui.codemirror(
                    value="{}",
                    language="JSON",
                    theme=cm_theme(is_dark_getter()),
                    line_wrapping=True,
                ).classes("w-full h-full text-xs")
                self.editor.disable()
                register_editor(self.editor)

            with ui.row().classes("w-full items-center justify-end gap-2"):
                ui.button(
                    "Copy JSON",
                    icon="content_copy",
                    on_click=lambda: copy_to_clipboard(self._current_json_str, "Declarative JSON copied"),
                ).props("outline dense no-caps size=sm")
                ui.button(
                    "Download",
                    icon="download",
                    on_click=self._download,
                ).props("unelevated dense no-caps size=sm color=primary")

    def _download(self) -> None:
        try:
            parsed = json.loads(self._current_json_str)
        except Exception:
            parsed = {"raw": self._current_json_str}
        slug = self._title.lower().replace(" ", "_").replace(".", "")
        download_json_file(f"{slug}.json", parsed)

    def update_preview(
        self,
        payload: dict[str, Any] | None = None,
        error: str | None = None,
        endpoint_url: str = "",
    ) -> None:
        self._endpoint_url = endpoint_url
        if endpoint_url:
            self.endpoint_label.set_text(f"GET {endpoint_url}")
            self.endpoint_row.set_visibility(True)
        else:
            self.endpoint_row.set_visibility(False)

        if error:
            self.status_badge.set_text("Validation Issue")
            set_nd_badge_variant(self.status_badge, "red")
            self.error_banner.set_text(error)
            self.error_banner.set_visibility(True)
            if payload is not None:
                self._current_json_str = json.dumps(payload, indent=2)
                self.editor.set_value(self._current_json_str)
        else:
            self.status_badge.set_text("v5.7 Schema Valid")
            set_nd_badge_variant(self.status_badge, "emerald")
            self.error_banner.set_visibility(False)
            self._current_json_str = json.dumps(payload or {}, indent=2)
            self.editor.set_value(self._current_json_str)

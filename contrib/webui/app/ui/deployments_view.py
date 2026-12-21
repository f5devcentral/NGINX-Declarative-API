"""Saved Composers catalog and Full v5.7 Declarative JSON Composer (.output + .declaration)."""

from __future__ import annotations

import asyncio
import json
import socket
import time
from datetime import datetime, timezone
from typing import Any, Callable
from urllib.parse import quote, urlsplit

import httpx
from nicegui import ui

from app.builder import (
    build_and_validate_output,
    compose_full_declaration,
    resolve_deployment_declaration,
)
from app.github_sync import resync_entity_from_github
from app.license_inspector import get_license_record_expiry_status
from app.store import RedisStore, resolve_output_submission_timeout
from app.ui.theme import (
    LiveJsonPanel,
    copy_to_clipboard,
    format_ui_error,
    get_clone_counters,
    nd_badge,
    next_clone_name,
    page_title_bar,
    render_git_origin_banner,
    render_saved_redis_sidebar,
    set_nd_badge_variant,
)

_ORIG_HTTPX_ASYNC_CLIENT = httpx.AsyncClient


def render_deployments_view(
    store: RedisStore,
    selected_deployment_id: str,
    on_edit_deployment: Callable[[dict[str, Any]], None],
    on_data_changed: Callable[[], None],
    is_dark_getter: Callable[[], bool],
    register_editor: Callable[[Any], None],
    saved_container: Any | None = None,
) -> None:
    """Render Redis-persisted Composers sidebar + Full Declarative JSON Composer editor."""
    if saved_container is None:
        saved_container = ui.column().classes("w-full gap-2")

    def _default_composer_state() -> dict[str, str]:
        outputs = store.list_outputs()
        deployments = store.list_deployments()
        return {
            "id": "",
            "name": "",
            "description": "",
            "output_id": outputs[0]["id"] if outputs else "",
            "deployment_id": (
                selected_deployment_id
                if any(d["id"] == selected_deployment_id for d in deployments)
                else (deployments[0]["id"] if deployments else "")
            ),
            "license_id": "",
            "dapi_url": store.settings.dapi_base_url,
            "config_uid": "",
        }

    composer_state: dict[str, str] = _default_composer_state()
    view_mode: dict[str, bool] = {"open": False}
    publish_modal_host = ui.element("div")
    right_pane = ui.column().classes("w-full gap-4")
    shell_refs: dict[str, Any] = {
        "mounted": False,
        "left_col": None,
        "preview": None,
        "actions_row": None,
    }

    def _rebuild_actions() -> None:
        row = shell_refs.get("actions_row")
        if row is None:
            return
        row.clear()
        with row:
            if composer_state.get("id"):
                ui.button(
                    "Save as Copy",
                    icon="content_copy",
                    on_click=lambda: _save_composition(as_copy=True),
                ).props("outline no-caps dense")
            ui.button(
                "Update Composer" if composer_state.get("id") else "Save Composer to Redis",
                icon="save",
                on_click=lambda: _save_composition(as_copy=False),
            ).props("unelevated no-caps color=primary dense").classes("px-3")

    def _render_actions() -> None:
        shell_refs["actions_row"] = ui.row().classes("items-center gap-2")
        _rebuild_actions()

    def _ensure_right_pane() -> bool:
        if not view_mode["open"]:
            right_pane.clear()
            shell_refs.update({"mounted": False, "left_col": None, "preview": None, "actions_row": None})
            return False
        if not shell_refs["mounted"]:
            right_pane.clear()
            with right_pane:
                page_title_bar(
                    title="Full Declaration Composer",
                    subtitle="Combine any persisted Deployment with an Output Profile to generate and save a complete v5.7 declaration.",
                    icon="rocket_launch",
                    actions=_render_actions,
                )
                with ui.row().classes("w-full items-start gap-5 no-wrap max-xl:flex-wrap"):
                    shell_refs["left_col"] = ui.column().classes("flex-1 min-w-[340px] gap-4")
                    with ui.column().classes("w-[400px] 2xl:w-[460px] max-xl:w-full shrink-0"):
                        shell_refs["preview"] = LiveJsonPanel(
                            title="Full v5.7 Declaration JSON",
                            is_dark_getter=is_dark_getter,
                            register_editor=register_editor,
                            height_class="h-[540px]",
                        )
            shell_refs["mounted"] = True
        return True

    def _refresh_composer_preview() -> None:
        if not _ensure_right_pane() or shell_refs["preview"] is None:
            return
        preview: LiveJsonPanel = shell_refs["preview"]
        oid = composer_state["output_id"]
        did = composer_state["deployment_id"]
        if not oid or not did:
            preview.update_preview(
                payload={},
                error="Select both an Output Profile and a Saved Deployment to compose the full v5.7 declarative JSON.",
                endpoint_url="",
            )
            return

        full_ep = f"/api/v1/declarations/full?output_id={oid}&deployment_id={did}"
        lic_id = str(composer_state.get("license_id") or "").strip()
        if lic_id:
            full_ep = f"{full_ep}&license_id={quote(lic_id)}"
        try:
            out_rec = store.get_output(oid)
            dep_rec = store.get_deployment(did)
            if not out_rec or not dep_rec:
                preview.update_preview(
                    payload=None,
                    error="Selected Output Profile or Deployment no longer exists in Redis.",
                    endpoint_url=full_ep,
                )
                return
            lic_dict: dict[str, Any] | None = None
            if lic_id:
                lic_rec = store.resolve_license(lic_id)
                if not lic_rec:
                    preview.update_preview(
                        payload=None,
                        error=f"Selected NGINX License (UUID: {lic_id}) no longer exists in Redis.",
                        endpoint_url=full_ep,
                    )
                    return
                lic_dict = lic_rec.get("data") or {}
            out_dict = build_and_validate_output(out_rec["output"])
            decl_dict = resolve_deployment_declaration(dep_rec, store)
            full_dict = compose_full_declaration(out_dict, decl_dict, license_dict=lic_dict)
            preview.update_preview(payload=full_dict, error=None, endpoint_url=full_ep)
        except Exception as exc:
            preview.update_preview(payload=None, error=str(exc), endpoint_url=full_ep)

    async def _push_to_dapi() -> None:
        oid = composer_state["output_id"]
        did = composer_state["deployment_id"]
        if not oid or not did:
            ui.notify("Select both an Output Profile and a Deployment first.", type="warning")
            return

        out_rec = store.get_output(oid)
        dep_rec = store.get_deployment(did)
        if not out_rec or not dep_rec:
            ui.notify("Missing Output Profile or Deployment.", type="negative")
            return

        lic_id = str(composer_state.get("license_id") or "").strip()
        lic_dict: dict[str, Any] | None = None
        if lic_id:
            lic_rec = store.resolve_license(lic_id)
            if not lic_rec:
                ui.notify(f"Selected NGINX License (UUID: {lic_id}) no longer exists in Redis.", type="negative")
                return
            lic_dict = lic_rec.get("data") or {}

        try:
            full_json = compose_full_declaration(
                build_and_validate_output(out_rec["output"]),
                resolve_deployment_declaration(dep_rec, store),
                license_dict=lic_dict,
            )
        except Exception as exc:
            ui.notify(format_ui_error(exc), type="negative")
            return

        timeout_s = resolve_output_submission_timeout(out_rec)
        raw_base = (composer_state["dapi_url"] or store.settings.dapi_base_url).strip().rstrip("/")
        if not raw_base.lower().startswith(("http://", "https://")):
            raw_base = f"http://{raw_base}"
        cuid = composer_state["config_uid"].strip()
        url = f"{raw_base}/v5.7/config/{cuid}" if cuid else f"{raw_base}/v5.7/config"
        method = "PATCH" if cuid else "POST"

        parsed_url = urlsplit(url)
        scheme = (parsed_url.scheme or "http").lower()
        host = parsed_url.hostname or "localhost"
        port = parsed_url.port or (443 if scheme == "https" else 80)
        path_part = parsed_url.path or "/v5.7/config"
        serialized_body = json.dumps(full_json)
        payload_bytes = len(serialized_body.encode("utf-8"))

        stage_defs = [
            ("dns", "DNS Resolution", f"Resolving hostname '{host}'..."),
            ("connect", "HTTP(S) Connection", f"Opening {scheme.upper()} connection to {host}:{port}..."),
            ("sending", "Sending", f"Transmitting {method} {path_part} ({payload_bytes:,} bytes)..."),
            ("waiting", "Waiting", f"Waiting for NGINX Declarative API response (timeout {int(timeout_s)}s)..."),
            ("receiving", "Receiving", "Reading HTTP status, headers, and response body..."),
            ("results", "Results", "Inspecting Declarative API outcome..."),
        ]
        stage_widgets: dict[str, dict[str, Any]] = {}
        stage_states: dict[str, str] = {k: "pending" for k, _, _ in stage_defs}
        log_lines: list[str] = []

        publish_modal_host.clear()
        with publish_modal_host:
            with ui.dialog().props("persistent").classes("nd-dapi-publish-modal") as pub_dialog, ui.card().classes(
                "nd-card w-[640px] max-w-[94vw] p-5 gap-3.5"
            ):
                with ui.row().classes("w-full items-center justify-between gap-2 no-wrap"):
                    with ui.row().classes("items-center gap-2.5 min-w-0"):
                        with ui.element("div").classes(
                            "w-8 h-8 rounded-lg bg-emerald-500/15 text-emerald-500 flex items-center justify-center shrink-0"
                        ):
                            ui.icon("rocket_launch", size="18px")
                        with ui.column().classes("gap-0 min-w-0"):
                            modal_title = ui.label("Publish to NGINX Declarative API").classes(
                                "text-base font-bold truncate"
                            )
                            ui.label(f"{method} {url}").classes("text-[11px] font-mono nd-muted truncate")
                    modal_status_badge = nd_badge("In Progress", variant="sky", extra_classes="text-xs shrink-0")

                # 6-Stage Pipeline Checklist
                with ui.column().classes("w-full nd-subcard p-3 gap-1.5"):
                    for s_key, s_title, s_desc in stage_defs:
                        with ui.row().classes("w-full items-center justify-between gap-3 no-wrap px-1 py-0.5"):
                            with ui.row().classes("items-center gap-2.5 min-w-0 flex-1 no-wrap"):
                                sp = ui.spinner(size="15px", color="primary").classes("shrink-0")
                                sp.set_visibility(False)
                                ic = ui.icon("radio_button_unchecked", size="16px").classes("nd-muted shrink-0")
                                with ui.column().classes("gap-0 min-w-0 flex-1"):
                                    ui.label(s_title).classes("text-xs font-semibold")
                                    det_lbl = ui.label(s_desc).classes("text-[11px] nd-muted truncate")
                            st_bdg = nd_badge("Waiting", variant="neutral", extra_classes="text-[10px] shrink-0")
                            stage_widgets[s_key] = {
                                "spinner": sp,
                                "icon": ic,
                                "detail": det_lbl,
                                "badge": st_bdg,
                            }

                # Results Box (OK vs Error)
                result_box = ui.column().classes("w-full rounded-xl border px-3.5 py-2.5 gap-1.5 nd-dapi-publish-result")
                result_box.set_visibility(False)
                with result_box:
                    with ui.row().classes("items-center gap-1.5"):
                        result_icon = ui.icon("check_circle", size="16px").classes("text-emerald-500 shrink-0")
                        result_heading = ui.label("Publish Result").classes("text-xs font-bold")
                    result_summary = ui.label("").classes("text-xs leading-relaxed break-words")
                    result_payload_pre = ui.label("").classes(
                        "w-full rounded-lg bg-slate-950/85 text-slate-100 px-3 py-2 text-[11px] font-mono "
                        "whitespace-pre-wrap break-all max-h-40 overflow-y-auto"
                    )

                # Live Execution Logs
                with ui.column().classes("w-full gap-1"):
                    ui.label("Execution Logs").classes("text-[11px] font-bold uppercase tracking-wider nd-muted")
                    log_box = (
                        ui.textarea(value="")
                        .props("outlined dense readonly rows=5")
                        .classes("w-full font-mono text-[11px] nd-dapi-publish-logs")
                    )

                def _close_publish_modal() -> None:
                    pub_dialog.close()
                    publish_modal_host.clear()

                with ui.row().classes("w-full items-center justify-between pt-1"):
                    working_row = ui.row().classes("items-center gap-2")
                    with working_row:
                        ui.spinner(size="14px", color="primary")
                        ui.label("Publishing declaration to NGINX Declarative API...").classes("text-xs nd-muted")

                    footer_actions = ui.row().classes("items-center gap-2 ml-auto")
                    footer_actions.set_visibility(False)
                    with footer_actions:
                        ui.button(
                            "Copy Logs",
                            icon="content_copy",
                            on_click=lambda: copy_to_clipboard("\n".join(log_lines), "Publish logs copied"),
                        ).props("outline dense no-caps size=sm").classes("px-3")
                        ui.button(
                            "Close",
                            icon="close",
                            on_click=_close_publish_modal,
                        ).props("unelevated dense no-caps color=primary").classes(
                            "px-4 nd-dapi-publish-modal-close-btn"
                        )

        pub_dialog.open()

        def _ts() -> str:
            return datetime.now(timezone.utc).strftime("%H:%M:%S")

        def _append_log(tag: str, text: str) -> None:
            log_lines.append(f"[{_ts()}] [{tag}] {text}")
            log_box.value = "\n".join(log_lines)

        def _update_stage(stage_key: str, status: str, detail: str) -> None:
            stage_states[stage_key] = status
            w = stage_widgets.get(stage_key)
            if not w:
                return
            w["detail"].set_text(detail)
            if status == "running":
                w["spinner"].set_visibility(True)
                w["icon"].set_visibility(False)
                w["badge"].set_text("Running")
                set_nd_badge_variant(w["badge"], "sky")
            elif status == "done":
                w["spinner"].set_visibility(False)
                w["icon"].set_visibility(True)
                w["icon"].props("name=check_circle")
                w["icon"].classes(replace="text-emerald-500 shrink-0")
                w["badge"].set_text("Done")
                set_nd_badge_variant(w["badge"], "emerald")
            elif status == "error":
                w["spinner"].set_visibility(False)
                w["icon"].set_visibility(True)
                w["icon"].props("name=cancel")
                w["icon"].classes(replace="text-red-500 shrink-0")
                w["badge"].set_text("Failed")
                set_nd_badge_variant(w["badge"], "red")

        def _show_result_panel(is_ok: bool, heading: str, summary_text: str, payload_text: str) -> None:
            if is_ok:
                result_box.classes(
                    replace="w-full rounded-xl border border-emerald-500/45 bg-emerald-500/10 px-3.5 py-2.5 gap-1.5 nd-dapi-publish-result"
                )
                result_icon.props("name=check_circle")
                result_icon.classes(replace="text-emerald-500 shrink-0")
                result_heading.classes(replace="text-xs font-bold text-emerald-700 dark:text-emerald-300")
                result_summary.classes(replace="text-xs text-emerald-700 dark:text-emerald-300 leading-relaxed break-words")
            else:
                result_box.classes(
                    replace="w-full rounded-xl border border-red-500/50 bg-red-500/10 px-3.5 py-2.5 gap-1.5 nd-dapi-publish-result nd-dapi-publish-result-error"
                )
                result_icon.props("name=error_outline")
                result_icon.classes(replace="text-red-500 shrink-0")
                result_heading.classes(replace="text-xs font-bold text-red-700 dark:text-red-300")
                result_summary.classes(replace="text-xs text-red-700 dark:text-red-300 leading-relaxed break-words")
            result_heading.set_text(heading)
            result_summary.set_text(summary_text)
            result_payload_pre.set_text(payload_text)
            result_payload_pre.set_visibility(bool(payload_text.strip()))
            result_box.set_visibility(True)
            working_row.set_visibility(False)
            footer_actions.set_visibility(True)

        active_stage = "dns"
        t_start = time.perf_counter()
        try:
            # Step 1: DNS Resolution
            active_stage = "dns"
            _update_stage("dns", "running", f"Resolving hostname '{host}'...")
            _append_log("DNS", f"Resolving '{host}' (port {port})...")
            await asyncio.sleep(0)
            addr_infos = await asyncio.to_thread(socket.getaddrinfo, host, port, 0, socket.SOCK_STREAM)
            resolved_ips = list(dict.fromkeys(str(ai[4][0]) for ai in addr_infos if ai and len(ai) >= 5 and ai[4]))
            ip_display = ", ".join(resolved_ips[:3]) if resolved_ips else host
            _update_stage("dns", "done", f"Resolved {host} -> {ip_display}")
            _append_log("DNS", f"Resolved '{host}' -> {ip_display}")

            # Step 2: HTTP(S) Connection
            active_stage = "connect"
            _update_stage("connect", "running", f"Opening {scheme.upper()} connection to {host}:{port}...")
            _append_log("CONNECT", f"Opening {scheme.upper()} connection to {host}:{port}...")
            await asyncio.sleep(0)

            async def _on_httpcore_trace(event_name: str, _info: dict[str, Any]) -> None:
                nonlocal active_stage
                if event_name == "connection.start_tls.started":
                    _append_log("TLS", f"Negotiating TLS handshake with {host}:{port}...")
                elif event_name in ("connection.connect_tcp.complete", "connection.start_tls.complete"):
                    if scheme == "http" or event_name == "connection.start_tls.complete":
                        _update_stage("connect", "done", f"Connected via {scheme.upper()} to {host}:{port}")
                        _append_log("CONNECT", f"Established {scheme.upper()} connection to {host}:{port}")
                elif event_name in ("http11.send_request_headers.started", "http2.send_request_headers.started"):
                    if stage_states["connect"] != "done":
                        _update_stage("connect", "done", f"Connected via {scheme.upper()} to {host}:{port}")
                    active_stage = "sending"
                    _update_stage("sending", "running", f"Sending {method} {path_part} ({payload_bytes:,} bytes)...")
                    _append_log("SEND", f"Transmitting {method} {url} ({payload_bytes:,} bytes)")
                elif event_name in ("http11.receive_response_headers.started", "http2.receive_response_headers.started"):
                    if stage_states["sending"] != "done":
                        _update_stage("sending", "done", f"Sent {method} {path_part} ({payload_bytes:,} bytes)")
                    active_stage = "waiting"
                    _update_stage(
                        "waiting",
                        "running",
                        f"Waiting for NGINX Declarative API response (timeout {int(timeout_s)}s)...",
                    )
                    _append_log("WAIT", f"Waiting for control-plane processing (timeout={int(timeout_s)}s)...")
                elif event_name in ("http11.receive_response_headers.complete", "http2.receive_response_headers.complete"):
                    if stage_states["waiting"] != "done":
                        _update_stage("waiting", "done", "Response headers received from NGINX Declarative API")
                    active_stage = "receiving"
                    _update_stage("receiving", "running", "Receiving HTTP response body...")
                    _append_log("RECEIVE", "Response headers received — reading response body...")
                elif event_name in ("http11.receive_response_body.complete", "http2.receive_response_body.complete"):
                    _update_stage("receiving", "done", "Response payload received")

            async with httpx.AsyncClient(timeout=timeout_s) as client:
                if isinstance(client, _ORIG_HTTPX_ASYNC_CLIENT):
                    resp = await client.request(
                        method,
                        url,
                        json=full_json,
                        extensions={"trace": _on_httpcore_trace},
                    )
                else:
                    _update_stage("connect", "done", f"Connected via {scheme.upper()} to {host}:{port}")
                    _append_log("CONNECT", f"Connected via {scheme.upper()} to {host}:{port}")
                    _update_stage("sending", "done", f"Sent {method} {path_part} ({payload_bytes:,} bytes)")
                    _append_log("SEND", f"Sent {method} {url} ({payload_bytes:,} bytes)")
                    active_stage = "waiting"
                    _update_stage(
                        "waiting",
                        "running",
                        f"Waiting for NGINX Declarative API response (timeout {int(timeout_s)}s)...",
                    )
                    _append_log("WAIT", f"Waiting for control-plane processing (timeout={int(timeout_s)}s)...")
                    await asyncio.sleep(0)
                    resp = await client.request(method, url, json=full_json)

            # Ensure all intermediate stages are finalized (e.g. if pooled connection or MockTransport skipped socket hooks)
            if stage_states["connect"] != "done":
                _update_stage("connect", "done", f"Connected via {scheme.upper()} to {host}:{port}")
            if stage_states["sending"] != "done":
                _update_stage("sending", "done", f"Sent {method} {path_part} ({payload_bytes:,} bytes)")
            if stage_states["waiting"] != "done":
                _update_stage("waiting", "done", f"Response received (HTTP {resp.status_code})")

            raw_resp_text = resp.text or ""
            resp_bytes_len = len(resp.content) if hasattr(resp, "content") and resp.content is not None else len(raw_resp_text.encode("utf-8"))
            elapsed_ms = round((time.perf_counter() - t_start) * 1000, 1)
            _update_stage("receiving", "done", f"Received HTTP {resp.status_code} ({resp_bytes_len:,} bytes in {elapsed_ms}ms)")
            _append_log("RECEIVE", f"Received HTTP {resp.status_code} ({resp_bytes_len:,} bytes) in {elapsed_ms}ms")

            # Step 6: Results
            active_stage = "results"
            formatted_resp = raw_resp_text[:2400]
            try:
                parsed_resp = resp.json()
                formatted_resp = json.dumps(parsed_resp, indent=2)[:2400]
            except Exception:
                pass

            if resp.status_code < 400:
                _update_stage("results", "done", f"OK — HTTP {resp.status_code} ({method} {path_part})")
                _append_log("RESULT", f"OK — {method} {url} succeeded with HTTP {resp.status_code}")
                modal_title.set_text(f"Publish Succeeded (HTTP {resp.status_code})")
                modal_status_badge.set_text(f"OK · HTTP {resp.status_code}")
                set_nd_badge_variant(modal_status_badge, "emerald")
                _show_result_panel(
                    True,
                    f"Results — OK (HTTP {resp.status_code})",
                    f"{method} {url} completed in {elapsed_ms}ms.",
                    formatted_resp,
                )
                with right_pane:
                    ui.notify(f"{method} {url} succeeded (HTTP {resp.status_code})", type="positive")
            else:
                _update_stage("results", "error", f"Error — HTTP {resp.status_code} returned by Declarative API")
                _append_log("RESULT", f"ERROR — {method} {url} returned HTTP {resp.status_code}")
                modal_title.set_text(f"Publish Failed (HTTP {resp.status_code})")
                modal_status_badge.set_text(f"Error · HTTP {resp.status_code}")
                set_nd_badge_variant(modal_status_badge, "red")
                _show_result_panel(
                    False,
                    f"Results — Error Response (HTTP {resp.status_code})",
                    f"NGINX Declarative API returned HTTP {resp.status_code} for {method} {url}.",
                    formatted_resp or f"HTTP {resp.status_code} (empty body)",
                )
                with right_pane:
                    ui.notify(f"DAPI returned HTTP {resp.status_code}: {raw_resp_text[:160]}", type="warning")

        except socket.gaierror as exc:
            err_msg = f"DNS resolution failed for host '{host}': {exc}"
            _update_stage("dns", "error", err_msg)
            _update_stage("results", "error", "Failed during DNS resolution")
            _append_log("ERROR", err_msg)
            modal_title.set_text("Publish Failed — DNS Error")
            modal_status_badge.set_text("DNS Failed")
            set_nd_badge_variant(modal_status_badge, "red")
            _show_result_panel(False, "Results — DNS Resolution Error", err_msg, f"{type(exc).__name__}: {exc}")
            with right_pane:
                ui.notify(err_msg, type="negative")

        except httpx.TimeoutException as exc:
            fail_stage = "connect" if isinstance(exc, httpx.ConnectTimeout) else (
                "sending" if isinstance(exc, httpx.WriteTimeout) else "waiting"
            )
            err_msg = (
                f"Communication timeout after {int(timeout_s)}s waiting for NGINX Declarative API / control plane. "
                "Increase Submission Timeout in the Output Profile if WAF policies are compiling."
            )
            _update_stage(fail_stage, "error", err_msg)
            _update_stage("results", "error", f"Timed out after {int(timeout_s)}s")
            _append_log("ERROR", f"{err_msg} ({type(exc).__name__}: {exc})")
            modal_title.set_text("Publish Failed — Timeout")
            modal_status_badge.set_text("Timed Out")
            set_nd_badge_variant(modal_status_badge, "red")
            _show_result_panel(
                False,
                "Results — Communication Timeout",
                err_msg,
                f"Endpoint: {method} {url}\nTimeout:  {int(timeout_s)}s\nDetail:   {type(exc).__name__}: {exc}",
            )
            with right_pane:
                ui.notify(err_msg, type="negative")

        except Exception as exc:
            fail_stage = active_stage
            if isinstance(exc, httpx.ConnectError):
                fail_stage = "connect"
            elif isinstance(exc, httpx.WriteError):
                fail_stage = "sending"
            elif isinstance(exc, (httpx.ReadError, httpx.RemoteProtocolError)):
                fail_stage = "receiving"
            err_msg = f"Could not reach NGINX Declarative API: {exc}"
            _update_stage(fail_stage, "error", str(exc))
            _update_stage("results", "error", "Publish failed due to connection/protocol error")
            _append_log("ERROR", f"{err_msg} ({type(exc).__name__})")
            modal_title.set_text("Publish Failed")
            modal_status_badge.set_text("Failed")
            set_nd_badge_variant(modal_status_badge, "red")
            _show_result_panel(
                False,
                "Results — Error",
                err_msg,
                f"Stage:    {fail_stage}\nEndpoint: {method} {url}\nDetail:   {type(exc).__name__}: {exc}",
            )
            with right_pane:
                ui.notify(err_msg, type="negative")

    def _on_add() -> None:
        composer_state.clear()
        composer_state.update(_default_composer_state())
        view_mode["open"] = True
        _rebuild_saved_list()
        _rebuild_left()
        _rebuild_actions()
        _refresh_composer_preview()

    def _load_composition(rec: dict[str, Any]) -> None:
        fresh = store.get_composition(rec["id"]) or rec
        composer_state.clear()
        composer_state.update(
            {
                "id": fresh["id"],
                "name": fresh.get("name", ""),
                "description": fresh.get("description", ""),
                "output_id": fresh.get("output_id", ""),
                "deployment_id": fresh.get("deployment_id", ""),
                "license_id": fresh.get("license_id", ""),
                "dapi_url": fresh.get("dapi_url") or store.settings.dapi_base_url,
                "config_uid": fresh.get("config_uid", ""),
            }
        )
        view_mode["open"] = True
        _rebuild_saved_list()
        _rebuild_left()
        _rebuild_actions()
        _refresh_composer_preview()

    def _clone_composition(rec: dict[str, Any]) -> None:
        fresh = store.get_composition(rec["id"]) or rec
        existing_names = [it.get("name", "") for it in store.list_compositions()]
        composer_state.clear()
        composer_state.update(
            {
                "id": "",
                "name": next_clone_name(
                    fresh.get("name", ""),
                    existing_names=existing_names,
                    counters=get_clone_counters(saved_container),
                    counter_key=f"comp:{fresh['id']}",
                ),
                "description": fresh.get("description", ""),
                "output_id": fresh.get("output_id", ""),
                "deployment_id": fresh.get("deployment_id", ""),
                "license_id": fresh.get("license_id", ""),
                "dapi_url": fresh.get("dapi_url") or store.settings.dapi_base_url,
                "config_uid": fresh.get("config_uid", ""),
            }
        )
        view_mode["open"] = True
        _rebuild_saved_list()
        _rebuild_left()
        _rebuild_actions()
        _refresh_composer_preview()

    def _save_composition(as_copy: bool = False) -> None:
        if not str(composer_state["name"]).strip():
            ui.notify("Profile / Composer name is required.", type="negative")
            return
        if not composer_state["output_id"] or not composer_state["deployment_id"]:
            ui.notify("Select both an Output Profile and a Saved Deployment.", type="negative")
            return
        try:
            target_id = None if as_copy else (composer_state["id"] or None)
            target_name = f"{composer_state['name']} (Copy)" if as_copy else composer_state["name"]
            is_update = target_id is not None
            saved = store.save_composition(
                name=target_name,
                output_id=composer_state["output_id"],
                deployment_id=composer_state["deployment_id"],
                description=composer_state["description"],
                dapi_url=composer_state["dapi_url"],
                config_uid=composer_state["config_uid"],
                license_id=composer_state.get("license_id", ""),
                composition_id=target_id,
            )
            composer_state["id"] = saved["id"]
            composer_state["name"] = saved["name"]
            verb = "Updated" if is_update else "Saved"
            ui.notify(f"{verb} Composer '{saved['name']}'", type="positive")
            _rebuild_saved_list()
            _rebuild_left()
            _rebuild_actions()
            _refresh_composer_preview()
            on_data_changed()
        except Exception as exc:
            ui.notify(format_ui_error(exc), type="negative")

    def _delete_composition(cid: str) -> None:
        store.delete_composition(cid)
        if composer_state.get("id") == cid:
            composer_state["id"] = ""
            view_mode["open"] = False
            _ensure_right_pane()
        ui.notify("Composer deleted from Redis.", type="info")
        _rebuild_saved_list()
        if view_mode["open"]:
            _rebuild_left()
            _rebuild_actions()
            _refresh_composer_preview()
        on_data_changed()

    def _bulk_delete_compositions(cids: list[str]) -> None:
        deleted_set = set(cids)
        for cid in cids:
            store.delete_composition(cid)
        if composer_state.get("id") in deleted_set:
            composer_state["id"] = ""
            view_mode["open"] = False
            _ensure_right_pane()
        ui.notify(f"Deleted {len(cids)} Composer(s) from Redis.", type="info")
        _rebuild_saved_list()
        if view_mode["open"]:
            _rebuild_left()
            _rebuild_actions()
            _refresh_composer_preview()
        on_data_changed()

    def _resync_composition(cid: str) -> None:
        try:
            restored = resync_entity_from_github(store, entity_type="composition", entity_id=cid)
            ui.notify(f"Resynced Composer '{restored['name']}' from GitHub.", type="positive")
            if view_mode["open"] and composer_state.get("id") == cid:
                _load_composition(restored)
            else:
                _rebuild_saved_list()
            on_data_changed()
        except Exception as exc:
            ui.notify(format_ui_error(exc), type="negative")

    def _rebuild_saved_list() -> None:
        try:
            items = store.list_compositions()
        except Exception as exc:
            render_saved_redis_sidebar(
                container=saved_container,
                section_subtitle="Full Declaration Composers",
                error_message=str(exc),
                on_add=_on_add,
                add_tooltip="Add a new Composer",
            )
            return

        gh_configured = store.has_github_profiles()
        gh_enabled = store.is_github_enabled()
        out_by_id = {o["id"]: o["name"] for o in store.list_outputs()}
        dep_by_id = {d["id"]: d["name"] for d in store.list_deployments()}
        lic_by_id = {l["id"]: l["name"] for l in store.list_licenses()}
        entries: list[dict[str, Any]] = []
        for comp in items:
            oid = comp.get("output_id", "")
            did = comp.get("deployment_id", "")
            lid = str(comp.get("license_id") or "").strip()
            resolved_out_name = out_by_id.get(oid) or ""
            resolved_dep_name = dep_by_id.get(did) or ""
            resolved_lic_name = lic_by_id.get(lid) or (f"{lid[:8]}…" if lid else "")
            pairing_summary = " → ".join(p for p in (resolved_out_name, resolved_dep_name) if p)
            lic_summary = f"License: {resolved_lic_name}" if resolved_lic_name else ""
            raw_desc = str(comp.get("description") or "").strip()
            sub_txt = " · ".join(p for p in (pairing_summary, lic_summary, raw_desc) if p)
            gs = comp.get("git_sync") if (gh_configured and isinstance(comp.get("git_sync"), dict)) else None
            has_remote_baseline = bool(gs and not gs.get("pending_push") and (gs.get("path") or gs.get("baseline")))
            copy_ep = f"/api/v1/declarations/full?output_id={oid}&deployment_id={did}"
            if lid:
                copy_ep = f"{copy_ep}&license_id={quote(lid)}"
            entries.append(
                {
                    "id": comp["id"],
                    "title": comp["name"],
                    "subtitle": sub_txt,
                    "type_badge": "Full",
                    "type_variant": "sky",
                    "is_selected": view_mode["open"] and comp["id"] == composer_state.get("id"),
                    "is_git_updated": bool(gs and gs.get("updated")),
                    "is_git_pending_push": bool(gs and gs.get("pending_push")),
                    "git_repo_label": f"{gs.get('repo_full_name', 'GitHub')}@{gs.get('branch', 'main')}" if gs else "",
                    "on_resync": (lambda cid_val=comp["id"]: _resync_composition(cid_val))
                    if (gh_enabled and has_remote_baseline)
                    else None,
                    "on_select": lambda r=comp: _load_composition(r),
                    "on_clone": lambda r=comp: _clone_composition(r),
                    "clone_tooltip": "Clone Composer",
                    "copy_endpoint": copy_ep,
                    "delete_kind_label": "Composer",
                    "on_delete": lambda cid_val=comp["id"]: _delete_composition(cid_val),
                }
            )

        render_saved_redis_sidebar(
            container=saved_container,
            section_subtitle="Full Declaration Composers — select or click Add",
            entries=entries,
            empty_message="No composers stored in Redis yet. Click Add above to combine an Output Profile and a Deployment.",
            on_add=_on_add,
            add_tooltip="Add a new Composer",
            on_bulk_delete=_bulk_delete_compositions,
        )

    def _rebuild_left() -> None:
        if not _ensure_right_pane() or shell_refs["left_col"] is None:
            return
        left_col = shell_refs["left_col"]
        left_col.clear()
        curr_outputs = store.list_outputs()
        curr_deps = store.list_deployments()
        curr_licenses = store.list_licenses()

        def _uc_short(uc: str) -> str:
            if uc == "api_gateway":
                return "API GW"
            if uc == "stream":
                return "Stream"
            return "LB/RP"

        out_opts = {
            o["id"]: f"{o['name']} ({o['output'].get('type', 'nms').upper()} · {o['id'][:8]})"
            for o in curr_outputs
        }
        dep_opts = {
            d["id"]: f"{d['name']} ({_uc_short(d.get('use_case', ''))} · {d['id'][:8]})"
            for d in curr_deps
        }
        lic_opts: dict[str, str] = {"": "(None — preserve instance license)"}
        lic_name_to_id: dict[str, str] = {}
        for lic in curr_licenses:
            l_id = lic["id"]
            l_name = lic["name"]
            lic_name_to_id[l_name] = l_id
            l_ep = str((lic.get("data") or {}).get("endpoint") or "product.connect.nginx.com")
            l_jwt = get_license_record_expiry_status(lic)
            if l_jwt and l_jwt.get("valid_jwt") and l_jwt.get("expiration_date"):
                lic_opts[l_id] = f"{l_name} ({l_ep} · {l_id[:8]} · Exp: {l_jwt['expiration_date']})"
            else:
                lic_opts[l_id] = f"{l_name} ({l_ep} · {l_id[:8]})"
        cur_lic_id = str(composer_state.get("license_id") or "").strip()
        if cur_lic_id and cur_lic_id not in lic_opts and cur_lic_id in lic_name_to_id:
            cur_lic_id = lic_name_to_id[cur_lic_id]
            composer_state["license_id"] = cur_lic_id
        if cur_lic_id and cur_lic_id not in lic_opts:
            lic_opts[cur_lic_id] = f"{cur_lic_id[:8]}… (missing in Redis)"
        selected_dep_rec = next((d for d in curr_deps if d["id"] == composer_state["deployment_id"]), None)
        cur_comp_rec = store.get_composition(composer_state["id"]) if composer_state.get("id") else None

        with left_col:
            if cur_comp_rec:
                render_git_origin_banner(
                    cur_comp_rec.get("git_sync"),
                    store.has_github_profiles(),
                    "Full Composer",
                    cur_comp_rec.get("name", ""),
                    lambda cid_val=cur_comp_rec["id"]: _resync_composition(cid_val),
                    can_resync=store.is_github_enabled(),
                )
            with ui.card().classes("nd-card w-full p-5 gap-3"):
                with ui.row().classes("w-full items-center justify-between gap-2 flex-wrap"):
                    ui.label("Full Declarative JSON Composer").classes(
                        "text-sm font-bold uppercase tracking-wider text-emerald-500"
                    )
                    if composer_state.get("id"):
                        with ui.row().classes("items-center gap-1"):
                            nd_badge(
                                f"ID: {composer_state['id']}",
                                variant="emerald",
                                extra_classes="font-mono text-xs",
                            )
                            ui.button(
                                icon="content_copy",
                                on_click=lambda: copy_to_clipboard(composer_state["id"], "Composer ID copied"),
                            ).props(f'flat dense round size=xs data-nd-copy="{composer_state["id"]}"')
                with ui.row().classes("w-full gap-3 flex-wrap"):
                    ui.input(
                        "Profile / Composer Name *",
                        placeholder="e.g. Prod EU Petstore Full Config",
                        value=composer_state["name"],
                        on_change=lambda e: composer_state.update({"name": e.value}),
                    ).props("outlined dense").classes("flex-1 min-w-[200px]").tooltip(
                        "Mandatory name stored in Redis for this Composer configuration."
                    )
                    ui.input(
                        "Description",
                        placeholder="Optional release or target notes",
                        value=composer_state["description"],
                        on_change=lambda e: composer_state.update({"description": e.value}),
                    ).props("outlined dense").classes("flex-1 min-w-[200px]").tooltip(
                        "Optional human-readable notes describing this Output + Deployment pairing."
                    )

                with ui.row().classes("w-full gap-3 flex-wrap items-center"):
                    ui.select(
                        options=out_opts,
                        label="Select Output Profile (Unique ID) *",
                        value=composer_state["output_id"] if composer_state["output_id"] in out_opts else None,
                        on_change=lambda e: (
                            composer_state.update({"output_id": e.value or ""}),
                            _rebuild_left(),
                            _refresh_composer_preview(),
                        ),
                    ).props("outlined dense").classes("flex-1 min-w-[220px]").tooltip(
                        "Choose a persisted Output Profile defining the target NGINX Instance Manager or NGINX One Console control plane."
                    )

                    ui.select(
                        options=dep_opts,
                        label="Select Saved Deployment (Unique ID) *",
                        value=composer_state["deployment_id"] if composer_state["deployment_id"] in dep_opts else None,
                        on_change=lambda e: (
                            composer_state.update({"deployment_id": e.value or ""}),
                            _rebuild_left(),
                            _refresh_composer_preview(),
                        ),
                    ).props("outlined dense").classes("flex-1 min-w-[220px]").tooltip(
                        "Choose a persisted API Gateway, Reverse Proxy / LB, or Stream deployment stored in Redis."
                    )
                    if selected_dep_rec is not None:
                        ui.button(
                            icon="open_in_new",
                            on_click=lambda _, d=selected_dep_rec: on_edit_deployment(d),
                        ).props("outline dense round size=sm color=primary").tooltip(
                            "Open selected Deployment in its visual builder"
                        )

                with ui.row().classes("w-full gap-3 flex-wrap items-center"):
                    ui.select(
                        options=lic_opts,
                        label="Select NGINX License (Unique ID — Redis Only)",
                        value=cur_lic_id if cur_lic_id in lic_opts else "",
                        on_change=lambda e: (
                            composer_state.update({"license_id": str(e.value or "")}),
                            _rebuild_left(),
                            _refresh_composer_preview(),
                        ),
                    ).props("outlined dense").classes("w-full").tooltip(
                        "Optional NGINX Plus license from Redis to inject into the composed payload. Saved Composer JSONs reference the license strictly by UUID so raw JWT tokens never leave Redis."
                    )

                oid = composer_state["output_id"] or "<output_id>"
                did = composer_state["deployment_id"] or "<deployment_id>"
                full_json_path = f"/api/v1/declarations/full?output_id={oid}&deployment_id={did}"
                if cur_lic_id:
                    full_json_path = f"{full_json_path}&license_id={quote(cur_lic_id)}"
                with ui.column().classes("w-full nd-subcard p-3 gap-2"):
                    ui.label("Programmatic REST API Endpoints").classes("text-xs font-semibold nd-muted")
                    _endpoint_copy_row(
                        label="Output Profile JSON",
                        path=f"/api/v1/outputs/{oid}/declaration",
                    )
                    _endpoint_copy_row(
                        label="Deployment JSON",
                        path=f"/api/v1/deployments/{did}/declaration",
                    )
                    _endpoint_copy_row(
                        label="Full v5.7 JSON",
                        path=full_json_path,
                    )
                    if composer_state.get("id"):
                        _endpoint_copy_row(
                            label="Composer Metadata",
                            path=f"/api/v1/compositions/{composer_state['id']}",
                        )
                        _endpoint_copy_row(
                            label="Composer JSON",
                            path=f"/api/v1/compositions/{composer_state['id']}/declaration",
                        )

                with ui.expansion("Submit Directly to NGINX Declarative API (/v5.7/config)", icon="send").classes(
                    "w-full nd-subcard px-2 text-xs"
                ):
                    with ui.row().classes("w-full items-center gap-2 p-2 flex-wrap"):
                        ui.input(
                            "Declarative API Base URL",
                            value=composer_state["dapi_url"],
                            on_change=lambda e: composer_state.update({"dapi_url": e.value}),
                        ).props("outlined dense").classes("flex-1 min-w-[200px]").tooltip(
                            "Base HTTP(S) URL of your running NGINX Declarative API service (e.g. http://localhost:5000 or https://dapi.internal:5000)."
                        )
                        ui.input(
                            "Existing configUid (optional, for PATCH)",
                            value=composer_state["config_uid"],
                            on_change=lambda e: composer_state.update({"config_uid": e.value}),
                        ).props("outlined dense").classes("w-56").tooltip(
                            "Leave empty to create a new deployment via POST /v5.7/config, or enter an existing configUid to update via PATCH /v5.7/config/{configUid}."
                        )
                        ui.button(
                            "Publish",
                            icon="rocket_launch",
                            on_click=_push_to_dapi,
                        ).props("unelevated dense no-caps color=primary").classes("px-3.5 nd-dapi-publish-btn")

                with ui.row().classes("w-full items-center justify-end gap-2 pt-1"):
                    if composer_state.get("id"):
                        ui.button(
                            "Save as Copy",
                            icon="content_copy",
                            on_click=lambda: _save_composition(as_copy=True),
                        ).props("outline no-caps")
                    ui.button(
                        "Update Composer" if composer_state.get("id") else "Save Composer to Redis",
                        icon="save",
                        on_click=lambda: _save_composition(as_copy=False),
                    ).props("unelevated no-caps color=primary").classes("px-4")

    _rebuild_saved_list()


def _endpoint_copy_row(label: str, path: str) -> None:
    with ui.row().classes("w-full items-center justify-between gap-2 text-xs"):
        nd_badge(label, variant="sky", extra_classes="w-32 justify-center text-[10px]")
        ui.label(f"GET {path}").classes("font-mono text-[11px] truncate flex-1")
        ui.button(
            icon="content_copy",
            on_click=lambda _, p=path: copy_to_clipboard(p, f"Copied {p}"),
        ).props(f'flat dense round size=xs data-nd-copy="{path}"')

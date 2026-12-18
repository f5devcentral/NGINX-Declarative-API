"""Saved Composers catalog and Full v5.7 Declarative JSON Composer (.output + .declaration)."""

from __future__ import annotations

from typing import Any, Callable

import httpx
from nicegui import ui

from app.builder import (
    build_and_validate_output,
    compose_full_declaration,
    resolve_deployment_declaration,
)
from app.github_sync import resync_entity_from_github
from app.store import RedisStore, resolve_output_submission_timeout
from app.ui.deployment_graph import collect_composition_invalid_details
from app.ui.theme import (
    LiveJsonPanel,
    copy_to_clipboard,
    format_ui_error,
    get_clone_counters,
    nd_badge,
    next_clone_name,
    page_title_bar,
    render_git_origin_banner,
    render_invalid_diagnostics_banner,
    render_saved_redis_sidebar,
)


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
            "dapi_url": store.settings.dapi_base_url,
            "config_uid": "",
        }

    composer_state: dict[str, str] = _default_composer_state()
    view_mode: dict[str, bool] = {"open": False}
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
            out_dict = build_and_validate_output(out_rec["output"])
            decl_dict = resolve_deployment_declaration(dep_rec, store)
            full_dict = compose_full_declaration(out_dict, decl_dict)
            preview.update_preview(payload=full_dict, error=None, endpoint_url=full_ep)
        except Exception as exc:
            preview.update_preview(payload=None, error=str(exc), endpoint_url=full_ep)

    async def _push_to_dapi() -> None:
        oid = composer_state["output_id"]
        did = composer_state["deployment_id"]
        if not oid or not did:
            ui.notify("Select both an Output Profile and a Deployment first.", type="warning")
            return
        try:
            out_rec = store.get_output(oid)
            dep_rec = store.get_deployment(did)
            if not out_rec or not dep_rec:
                ui.notify("Missing Output Profile or Deployment.", type="negative")
                return
            full_json = compose_full_declaration(
                build_and_validate_output(out_rec["output"]),
                resolve_deployment_declaration(dep_rec, store),
            )
            timeout_s = resolve_output_submission_timeout(out_rec)
            base = composer_state["dapi_url"].rstrip("/")
            cuid = composer_state["config_uid"].strip()
            url = f"{base}/v5.7/config/{cuid}" if cuid else f"{base}/v5.7/config"
            method = "PATCH" if cuid else "POST"

            async with httpx.AsyncClient(timeout=timeout_s) as client:
                resp = await client.request(method, url, json=full_json)
            if resp.status_code < 400:
                ui.notify(f"{method} {url} succeeded (HTTP {resp.status_code})", type="positive")
            else:
                ui.notify(f"DAPI returned HTTP {resp.status_code}: {resp.text[:160]}", type="warning")
        except httpx.TimeoutException:
            ui.notify(
                f"Communication timeout after {int(resolve_output_submission_timeout(out_rec))}s waiting for NGINX Declarative API / control plane. "
                "Increase Submission Timeout in the Output Profile if WAF policies are compiling.",
                type="negative",
            )
        except Exception as exc:
            ui.notify(f"Could not reach NGINX Declarative API: {exc}", type="negative")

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
                show_validity_filter=True,
            )
            return

        gh_configured = store.has_github_profiles()
        gh_enabled = store.is_github_enabled()
        out_by_id = {o["id"]: o["name"] for o in store.list_outputs()}
        dep_by_id = {d["id"]: d["name"] for d in store.list_deployments()}
        entries: list[dict[str, Any]] = []
        for comp in items:
            oid = comp.get("output_id", "")
            did = comp.get("deployment_id", "")
            resolved_out_name = out_by_id.get(oid) or comp.get("output_name") or ""
            resolved_dep_name = dep_by_id.get(did) or comp.get("deployment_name") or ""
            pairing_summary = " → ".join(p for p in (resolved_out_name, resolved_dep_name) if p)
            raw_desc = str(comp.get("description") or "").strip()
            sub_txt = f"{pairing_summary} · {raw_desc}" if (pairing_summary and raw_desc) else (pairing_summary or raw_desc)
            gs = comp.get("git_sync") if (gh_configured and isinstance(comp.get("git_sync"), dict)) else None
            has_remote_baseline = bool(gs and not gs.get("pending_push") and (gs.get("path") or gs.get("baseline")))
            entries.append(
                {
                    "title": comp["name"],
                    "subtitle": sub_txt,
                    "type_badge": "Full",
                    "type_variant": "sky",
                    "is_selected": view_mode["open"] and comp["id"] == composer_state.get("id"),
                    "is_invalid": bool(comp.get("invalid")),
                    "invalid_reasons": list(comp.get("invalid_reasons") or []),
                    "is_git_updated": bool(gs and gs.get("updated")),
                    "is_git_pending_push": bool(gs and gs.get("pending_push")),
                    "git_repo_label": f"{gs.get('repo_full_name', 'GitHub')}@{gs.get('branch', 'main')}" if gs else "",
                    "on_resync": (lambda cid_val=comp["id"]: _resync_composition(cid_val))
                    if (gh_enabled and has_remote_baseline)
                    else None,
                    "on_select": lambda r=comp: _load_composition(r),
                    "on_clone": lambda r=comp: _clone_composition(r),
                    "clone_tooltip": "Clone Composer",
                    "copy_endpoint": f"/api/v1/declarations/full?output_id={oid}&deployment_id={did}",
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
            show_validity_filter=True,
        )

    def _rebuild_left() -> None:
        if not _ensure_right_pane() or shell_refs["left_col"] is None:
            return
        left_col = shell_refs["left_col"]
        left_col.clear()
        curr_outputs = store.list_outputs()
        curr_deps = store.list_deployments()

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
            if cur_comp_rec and cur_comp_rec.get("invalid"):
                render_invalid_diagnostics_banner(
                    "Full Composer",
                    collect_composition_invalid_details(
                        cur_comp_rec,
                        str(composer_state.get("output_id") or ""),
                        str(composer_state.get("deployment_id") or ""),
                        store,
                    ),
                )
            with ui.card().classes("nd-card w-full p-5 gap-3"):
                ui.label("Full Declarative JSON Composer").classes(
                    "text-sm font-bold uppercase tracking-wider text-emerald-500"
                )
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

                oid = composer_state["output_id"] or "<output_id>"
                did = composer_state["deployment_id"] or "<deployment_id>"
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
                        path=f"/api/v1/declarations/full?output_id={oid}&deployment_id={did}",
                    )
                    if composer_state.get("id"):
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
                            "Push to /v5.7/config",
                            icon="rocket_launch",
                            on_click=_push_to_dapi,
                        ).props("unelevated dense no-caps color=primary")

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
        ).props("flat dense round size=xs")

"""Saved Deployments catalog and Full v5.7 Declarative JSON Composer (.output + .declaration)."""

from __future__ import annotations

import json
from typing import Any, Callable

import httpx
from nicegui import ui

from app.builder import (
    build_and_validate_output,
    compose_full_declaration,
    resolve_deployment_declaration,
)
from app.store import RedisStore
from app.ui.theme import (
    LiveJsonPanel,
    confirm_delete_dialog,
    copy_to_clipboard,
    nd_badge,
    page_title_bar,
)


def render_deployments_view(
    store: RedisStore,
    selected_deployment_id: str,
    on_edit_deployment: Callable[[dict[str, Any]], None],
    on_navigate: Callable[[str], None],
    on_data_changed: Callable[[], None],
    is_dark_getter: Callable[[], bool],
    register_editor: Callable[[Any], None],
) -> None:
    """Render persisted Deployments catalog + Full Declarative JSON Composer."""
    outputs = store.list_outputs()
    deployments = store.list_deployments()

    composer_state: dict[str, str] = {
        "output_id": outputs[0]["id"] if outputs else "",
        "deployment_id": (
            selected_deployment_id
            if any(d["id"] == selected_deployment_id for d in deployments)
            else (deployments[0]["id"] if deployments else "")
        ),
        "dapi_url": store.settings.dapi_base_url,
        "config_uid": "",
    }

    page_title_bar(
        title="Saved Deployments & Full Declaration Composer",
        subtitle="Combine any persisted Deployment (.declaration) with an Output Profile (.output) to generate a complete v5.7 ConfigDeclaration.",
        icon="rocket_launch",
        actions=lambda: (
            ui.button(
                "New API Gateway",
                icon="hub",
                on_click=lambda: on_navigate("apigw"),
            ).props("outline no-caps dense"),
            ui.button(
                "New Reverse Proxy / LB",
                icon="alt_route",
                on_click=lambda: on_navigate("rplb"),
            ).props("outline no-caps dense"),
            ui.button(
                "New Stream (TCP/UDP)",
                icon="cable",
                on_click=lambda: on_navigate("stream"),
            ).props("unelevated no-caps color=primary dense"),
        ),
    )

    with ui.row().classes("w-full items-start gap-5 no-wrap max-xl:flex-wrap"):
        left_col = ui.column().classes("flex-1 min-w-[400px] gap-4")
        with ui.column().classes("w-[480px] max-xl:w-full shrink-0"):
            preview = LiveJsonPanel(
                title="Full v5.7 ConfigDeclaration JSON",
                is_dark_getter=is_dark_getter,
                register_editor=register_editor,
                height_class="h-[540px]",
            )

    def _refresh_composer_preview() -> None:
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
                preview.update_preview(payload=None, error="Selected profile or deployment no longer exists.", endpoint_url=full_ep)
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
            base = composer_state["dapi_url"].rstrip("/")
            cuid = composer_state["config_uid"].strip()
            url = f"{base}/v5.7/config/{cuid}" if cuid else f"{base}/v5.7/config"
            method = "PATCH" if cuid else "POST"

            async with httpx.AsyncClient(timeout=20.0) as client:
                resp = await client.request(method, url, json=full_json)
            if resp.status_code < 400:
                ui.notify(f"{method} {url} succeeded (HTTP {resp.status_code})", type="positive")
            else:
                ui.notify(f"DAPI returned HTTP {resp.status_code}: {resp.text[:160]}", type="warning")
        except Exception as exc:
            ui.notify(f"Could not reach NGINX Declarative API: {exc}", type="negative")

    def _delete_deployment(did: str) -> None:
        store.delete_deployment(did)
        if composer_state["deployment_id"] == did:
            remaining = store.list_deployments()
            composer_state["deployment_id"] = remaining[0]["id"] if remaining else ""
        ui.notify("Deployment deleted from Redis.", type="info")
        on_data_changed()
        _rebuild_left()
        _refresh_composer_preview()

    def _clone_deployment(dep: dict[str, Any]) -> None:
        cloned = store.save_deployment(
            name=f"{dep['name']} (Copy)",
            use_case=dep["use_case"],
            declaration=dep["declaration"],
            ui_state=dep.get("ui_state"),
            description=dep.get("description", ""),
        )
        composer_state["deployment_id"] = cloned["id"]
        ui.notify(f"Cloned deployment as '{cloned['name']}'", type="positive")
        on_data_changed()
        _rebuild_left()
        _refresh_composer_preview()

    def _rebuild_left() -> None:
        left_col.clear()
        curr_outputs = store.list_outputs()
        curr_deps = store.list_deployments()

        def _uc_short(uc: str) -> str:
            if uc == "api_gateway":
                return "API GW"
            if uc == "stream":
                return "Stream"
            return "LB/RP"

        def _uc_meta(uc: str) -> tuple[str, str, str, str]:
            if uc == "api_gateway":
                return "hub", "text-emerald-500", "API Gateway", "emerald"
            if uc == "stream":
                return "cable", "text-amber-500", "Stream (TCP / UDP)", "amber"
            return "alt_route", "text-sky-500", "Reverse Proxy / LB", "sky"

        out_opts = {o["id"]: f"{o['name']} ({o['output'].get('type', 'nms').upper()} · {o['id'][:8]})" for o in curr_outputs}
        dep_opts = {
            d["id"]: f"{d['name']} ({_uc_short(d.get('use_case', ''))} · {d['id'][:8]})"
            for d in curr_deps
        }

        with left_col:
            # 1. Persisted Deployments Catalog in Redis (at top of page, matching Profiles & Deployments)
            with ui.card().classes("nd-card w-full p-5 gap-3"):
                with ui.row().classes("w-full items-center justify-between"):
                    ui.label(f"Persisted Deployments in Redis ({len(curr_deps)})").classes("text-sm font-semibold")
                    ui.label("Select to compose below, or click Edit to reopen in builder").classes("text-xs nd-muted")

                if not curr_deps:
                    ui.label(
                        "No deployments saved yet. Build an API Gateway, Reverse Proxy / LB, or Stream (TCP / UDP) deployment from the left menu and save it to Redis."
                    ).classes("text-xs nd-muted py-3")
                else:
                    for dep in curr_deps:
                        is_sel = dep["id"] == composer_state["deployment_id"]
                        ic_name, ic_cls, bdg_label, bdg_var = _uc_meta(dep.get("use_case", "reverse_proxy"))
                        b_cls = "border-emerald-500/60" if is_sel else ""
                        with ui.row().classes(
                            f"w-full items-center justify-between nd-subcard px-3.5 py-2.5 gap-3 {b_cls}"
                        ):
                            with ui.column().classes("gap-0.5 cursor-pointer flex-1").on(
                                "click",
                                lambda _, d=dep: (
                                    composer_state.update({"deployment_id": d["id"]}),
                                    _rebuild_left(),
                                    _refresh_composer_preview(),
                                ),
                            ):
                                with ui.row().classes("items-center gap-2"):
                                    ui.icon(ic_name, size="16px").classes(ic_cls)
                                    ui.label(dep["name"]).classes("text-sm font-semibold")
                                    nd_badge(bdg_label, variant=bdg_var, extra_classes="text-[10px]")
                                desc_str = f"  ·  {dep['description']}" if dep.get("description") else ""
                                ui.label(f"ID: {dep['id']}{desc_str}").classes("text-[11px] font-mono nd-muted")

                            with ui.row().classes("items-center gap-1"):
                                decl_ep = f"/api/v1/deployments/{dep['id']}/declaration"
                                ui.button(
                                    icon="data_object",
                                    on_click=lambda _, p=decl_ep: copy_to_clipboard(p, f"Copied {p}"),
                                ).props("flat dense round size=sm").tooltip(f"Copy .declaration endpoint: {decl_ep}")
                                ui.button(
                                    icon="edit",
                                    on_click=lambda _, d=dep: on_edit_deployment(d),
                                ).props("flat dense round size=sm color=primary").tooltip("Open in visual builder")
                                ui.button(
                                    icon="content_copy",
                                    on_click=lambda _, d=dep: _clone_deployment(d),
                                ).props("flat dense round size=sm").tooltip("Clone deployment")
                                ui.button(
                                    icon="delete_outline",
                                    on_click=lambda _, did_val=dep["id"], nm=dep["name"]: confirm_delete_dialog(
                                        "Deployment",
                                        nm,
                                        lambda: _delete_deployment(did_val),
                                    ),
                                ).props("flat dense round size=sm color=negative").tooltip("Delete from Redis")

            # 2. Full Declarative JSON Composer Card
            with ui.card().classes("nd-card w-full p-5 gap-3"):
                ui.label("Full Declarative JSON Composer (.output + .declaration)").classes(
                    "text-sm font-bold uppercase tracking-wider text-emerald-500"
                )
                with ui.row().classes("w-full gap-3 flex-wrap"):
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
                        "Choose a persisted Output Profile (.output) defining the target NGINX Instance Manager or NGINX One Console control plane."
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
                        "Choose a persisted API Gateway, Reverse Proxy / LB, or Stream deployment (.declaration) stored in Redis."
                    )

                # REST API Endpoints Summary Table
                oid = composer_state["output_id"] or "<output_id>"
                did = composer_state["deployment_id"] or "<deployment_id>"
                with ui.column().classes("w-full nd-subcard p-3 gap-2"):
                    ui.label("Programmatic REST API Endpoints").classes("text-xs font-semibold nd-muted")
                    _endpoint_copy_row(
                        label=".output JSON",
                        path=f"/api/v1/outputs/{oid}/declaration",
                    )
                    _endpoint_copy_row(
                        label=".declaration JSON",
                        path=f"/api/v1/deployments/{did}/declaration",
                    )
                    _endpoint_copy_row(
                        label="Full v5.7 JSON",
                        path=f"/api/v1/declarations/full?output_id={oid}&deployment_id={did}",
                    )

                # Optional Direct Submission to NGINX Declarative API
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

    _rebuild_left()
    _refresh_composer_preview()


def _endpoint_copy_row(label: str, path: str) -> None:
    with ui.row().classes("w-full items-center justify-between gap-2 text-xs"):
        nd_badge(label, variant="sky", extra_classes="w-32 justify-center text-[10px]")
        ui.label(f"GET {path}").classes("font-mono text-[11px] truncate flex-1")
        ui.button(
            icon="content_copy",
            on_click=lambda _, p=path: copy_to_clipboard(p, f"Copied {p}"),
        ).props("flat dense round size=xs")

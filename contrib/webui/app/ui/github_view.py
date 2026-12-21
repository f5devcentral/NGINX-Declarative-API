"""Source of Truth -> GitHub Repository Profiles SPA view (Pull, Commit & Push across multiple repos)."""

from __future__ import annotations

from typing import Any, Callable

from nicegui import ui

from app.github_sync import (
    GitHubSyncError,
    collect_all_redis_entities,
    execute_pull_stepwise_async,
    execute_push_stepwise_async,
    execute_verify_stepwise_async,
    generate_github_commit_message,
    list_push_candidates_for_github_profile,
    normalize_base_path,
)
from app.store import RedisStore
from app.ui.theme import (
    GITHUB_OCTOCAT_SVG,
    copy_to_clipboard,
    format_ui_error,
    get_clone_counters,
    nd_badge,
    next_clone_name,
    page_title_bar,
    render_saved_redis_sidebar,
    set_nd_badge_variant,
)


def _default_github_form() -> dict[str, Any]:
    return {
        "id": "",
        "name": "",
        "description": "",
        "enabled": True,
        "organization": "",
        "repository": "",
        "pat": "",
        "branch": "main",
        "base_path": "",
        "api_base_url": "https://api.github.com",
        "last_pull_at": None,
        "last_push_at": None,
        "last_commit_sha": "",
        "last_sync_summary": "",
        "show_other_local": False,
        "selected_keys": set(),
        "selection_initialized_for": "",
        "last_action_banner": None,
    }


def render_github_view(
    store: RedisStore,
    on_data_changed: Callable[[], None],
    saved_container: Any | None = None,
    auto_open_pending: bool = False,
) -> None:
    """Render the Source of Truth -> GitHub Repository Profiles editor and Pull / Commit & Push controls."""
    if saved_container is None:
        saved_container = ui.column().classes("w-full gap-2")

    form: dict[str, Any] = _default_github_form()
    view_mode: dict[str, bool] = {"open": False}
    confirm_modal_host = ui.element("div")
    modal_host = ui.element("div")
    right_pane = ui.column().classes("w-full gap-4")
    shell_refs: dict[str, Any] = {"mounted": False, "content_col": None}

    def _ensure_right_pane() -> bool:
        if not view_mode["open"]:
            right_pane.clear()
            shell_refs.update({"mounted": False, "content_col": None})
            return False
        if not shell_refs["mounted"]:
            right_pane.clear()
            with right_pane:
                page_title_bar(
                    title="GitHub Source of Truth",
                    subtitle=(
                        "Configure one or more GitHub repository profiles (Organization, Repository, PAT) to pull "
                        "configurations into local Redis and commit & push changes back to GitHub."
                    ),
                    icon="source",
                    icon_svg=GITHUB_OCTOCAT_SVG,
                )
                shell_refs["content_col"] = ui.column().classes("w-full gap-4")
            shell_refs["mounted"] = True
        return True

    def _init_selection_for_profile(profile_id: str) -> None:
        candidates = list_push_candidates_for_github_profile(store, profile_id)
        form["selected_keys"] = {it["key"] for it in candidates["updated"]}
        form["selection_initialized_for"] = profile_id

    def _on_add() -> None:
        form.clear()
        form.update(_default_github_form())
        view_mode["open"] = True
        _rebuild_saved_list()
        _rebuild_content()

    def _load_profile(rec: dict[str, Any]) -> None:
        fresh = store.get_github_profile(rec["id"], mask_secrets=True) or rec
        form.clear()
        form.update(_default_github_form())
        form.update(
            {
                "id": fresh["id"],
                "name": fresh.get("name", ""),
                "description": fresh.get("description", ""),
                "enabled": bool(fresh.get("enabled", True)),
                "organization": fresh.get("organization", ""),
                "repository": fresh.get("repository", ""),
                "pat": fresh.get("pat_masked") or fresh.get("pat", ""),
                "branch": fresh.get("branch", "main"),
                "base_path": fresh.get("base_path", ""),
                "api_base_url": fresh.get("api_base_url", "https://api.github.com"),
                "last_pull_at": fresh.get("last_pull_at"),
                "last_push_at": fresh.get("last_push_at"),
                "last_commit_sha": fresh.get("last_commit_sha") or "",
                "last_sync_summary": fresh.get("last_sync_summary") or "",
            }
        )
        _init_selection_for_profile(fresh["id"])
        view_mode["open"] = True
        _rebuild_saved_list()
        _rebuild_content()

    def _clone_profile(rec: dict[str, Any]) -> None:
        raw_full = store.get_github_profile(rec["id"], mask_secrets=False) or rec
        existing_names = [it.get("name", "") for it in store.list_github_profiles()]
        form.clear()
        form.update(_default_github_form())
        form.update(
            {
                "id": "",
                "name": next_clone_name(
                    raw_full.get("name", ""),
                    existing_names=existing_names,
                    counters=get_clone_counters(saved_container),
                    counter_key=f"gh:{raw_full['id']}",
                ),
                "description": raw_full.get("description", ""),
                "enabled": bool(raw_full.get("enabled", True)),
                "organization": raw_full.get("organization", ""),
                "repository": raw_full.get("repository", ""),
                "pat": raw_full.get("pat", ""),
                "branch": raw_full.get("branch", "main"),
                "base_path": raw_full.get("base_path", ""),
                "api_base_url": raw_full.get("api_base_url", "https://api.github.com"),
            }
        )
        view_mode["open"] = True
        _rebuild_saved_list()
        _rebuild_content()

    def _delete_profile(gid: str) -> None:
        store.delete_github_profile(gid)
        if form.get("id") == gid:
            form["id"] = ""
            view_mode["open"] = False
            _ensure_right_pane()
        ui.notify("GitHub profile deleted from Redis.", type="info")
        _rebuild_saved_list()
        if view_mode["open"]:
            _rebuild_content()
        on_data_changed()

    def _bulk_delete_profiles(gids: list[str]) -> None:
        deleted_set = set(gids)
        for gid in gids:
            store.delete_github_profile(gid)
        if form.get("id") in deleted_set:
            form["id"] = ""
            view_mode["open"] = False
            _ensure_right_pane()
        ui.notify(f"Deleted {len(gids)} GitHub profile(s) from Redis.", type="info")
        _rebuild_saved_list()
        if view_mode["open"]:
            _rebuild_content()
        on_data_changed()

    def _persist_form_to_store(notify_saved: bool = True) -> bool:
        try:
            is_update = bool(form.get("id"))
            saved = store.save_github_profile(
                name=form["name"],
                organization=form["organization"],
                repository=form["repository"],
                pat=form["pat"],
                branch=form["branch"],
                base_path=form["base_path"],
                enabled=bool(form["enabled"]),
                description=form["description"],
                api_base_url=form["api_base_url"],
                profile_id=form["id"] or None,
                mask_secrets=True,
            )
            form["id"] = saved["id"]
            form["name"] = saved["name"]
            form["organization"] = saved["organization"]
            form["repository"] = saved["repository"]
            form["pat"] = saved.get("pat_masked") or saved.get("pat", "")
            form["branch"] = saved["branch"]
            form["base_path"] = saved["base_path"]
            if form["selection_initialized_for"] != saved["id"]:
                _init_selection_for_profile(saved["id"])
            if notify_saved:
                verb = "Updated" if is_update else "Saved"
                ui.notify(f"{verb} GitHub profile '{saved['name']}'", type="positive")
                _rebuild_saved_list()
                _rebuild_content()
                on_data_changed()
            return True
        except Exception as exc:
            ui.notify(format_ui_error(exc), type="negative")
            return False

    def _save_profile() -> None:
        _persist_form_to_store(notify_saved=True)

    async def _verify_connection() -> None:
        clean_base = normalize_base_path(str(form.get("base_path") or ""))
        org_lbl = str(form.get("organization") or "").strip() or "(unset-org)"
        repo_lbl = str(form.get("repository") or "").strip() or "(unset-repo)"
        br_lbl = str(form.get("branch") or "main").strip() or "main"
        repo_target = f"{org_lbl}/{repo_lbl}@{br_lbl}" + (f":/{clean_base}" if clean_base else "")

        verify_modal = _mount_sync_operation_modal(
            initial_title="Verify Repository & PAT",
            repo_target=repo_target,
            working_text="Verifying GitHub repository reachability, PAT permissions, branch, and path...",
            stage_defs=[
                ("connecting", "Connecting", "Opening HTTPS connection to GitHub API"),
                ("authentication", "Authentication", "Validating Personal Access Token and repository permissions"),
                ("checking_branch", "Checking Branch", "Checking target branch and HEAD commit on GitHub"),
                (
                    "checking_path",
                    "Checking Subdirectory & Layout",
                    "Inspecting Git tree and optional repository subdirectory",
                ),
            ],
            modal_cls="nd-github-verify-modal",
            evidence_cls="nd-github-verify-evidence",
            logs_cls="nd-github-verify-logs",
            close_btn_cls="nd-github-verify-modal-close-btn",
            icon_tint_cls="bg-sky-500/15 text-sky-500",
        )

        try:
            info = await execute_verify_stepwise_async(
                store,
                github_profile_id=str(form.get("id") or ""),
                organization=str(form.get("organization") or ""),
                repository=str(form.get("repository") or ""),
                pat=str(form.get("pat") or ""),
                branch=str(form.get("branch") or "main"),
                base_path=str(form.get("base_path") or ""),
                api_base_url=str(form.get("api_base_url") or "https://api.github.com"),
                on_stage=verify_modal["update_stage"],
                on_log=verify_modal["append_log"],
            )
            msg = str(info["summary"])
            advisories = list(info.get("warnings") or [])
            banner_variant = "amber" if advisories else "emerald"
            form["last_action_banner"] = {
                "variant": banner_variant,
                "title": "GitHub Connection Verified",
                "detail": msg,
            }
            verify_modal["mark_succeeded"](
                "GitHub Connection Verified",
                msg,
                warnings=advisories or None,
                warning_heading="Repository Advisory Notes",
                warning_summary="Review the following repository notes:",
            )
            with right_pane:
                ui.notify(msg, type="positive")
            _rebuild_content()
        except Exception as exc:
            err_txt = str(exc)
            form["last_action_banner"] = {"variant": "red", "title": "GitHub Connection Failed", "detail": err_txt}
            verify_modal["mark_failed"]("GitHub Connection Failed", exc)
            with right_pane:
                ui.notify(err_txt, type="negative")
            _rebuild_content()

    def _mount_sync_operation_modal(
        *,
        initial_title: str,
        repo_target: str,
        working_text: str,
        stage_defs: list[tuple[str, str, str]],
        modal_cls: str,
        evidence_cls: str,
        logs_cls: str,
        close_btn_cls: str,
        icon_tint_cls: str = "bg-indigo-500/15 text-indigo-500",
    ) -> dict[str, Any]:
        """Build and open a persistent 4-stage GitHub operation modal with live logs, evidence, and Close button."""
        stage_widgets: dict[str, dict[str, Any]] = {}
        log_lines: list[str] = []

        modal_host.clear()
        with modal_host:
            with ui.dialog().props("persistent").classes(modal_cls) as op_dialog, ui.card().classes(
                "nd-card w-[620px] max-w-[94vw] p-5 gap-3.5"
            ):
                with ui.row().classes("w-full items-center justify-between gap-2 no-wrap"):
                    with ui.row().classes("items-center gap-2.5 min-w-0"):
                        with ui.element("div").classes(
                            f"w-8 h-8 rounded-lg {icon_tint_cls} flex items-center justify-center shrink-0"
                        ):
                            ui.html(GITHUB_OCTOCAT_SVG, sanitize=False)
                        with ui.column().classes("gap-0 min-w-0"):
                            modal_title = ui.label(initial_title).classes("text-base font-bold truncate")
                            ui.label(repo_target).classes("text-[11px] font-mono nd-muted truncate")
                    modal_status_badge = nd_badge("In Progress", variant="sky", extra_classes="text-xs shrink-0")

                # 4-Stage Pipeline Checklist
                with ui.column().classes("w-full nd-subcard p-3 gap-2"):
                    for s_key, s_title, s_desc in stage_defs:
                        with ui.row().classes("w-full items-center justify-between gap-3 no-wrap px-1 py-0.5"):
                            with ui.row().classes("items-center gap-2.5 min-w-0 flex-1 no-wrap"):
                                sp = ui.spinner(size="16px", color="primary").classes("shrink-0")
                                sp.set_visibility(False)
                                ic = ui.icon("radio_button_unchecked", size="17px").classes("nd-muted shrink-0")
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

                # Completion Summary Banner (shown on success)
                success_box = ui.column().classes(
                    "w-full rounded-xl border border-emerald-500/45 bg-emerald-500/10 px-3.5 py-2.5 gap-1"
                )
                success_box.set_visibility(False)
                with success_box:
                    success_title_lbl = ui.label("").classes(
                        "text-xs font-bold text-emerald-700 dark:text-emerald-300"
                    )
                    success_detail_lbl = ui.label("").classes(
                        "text-xs font-mono text-emerald-800 dark:text-emerald-200 whitespace-pre-wrap break-words"
                    )

                # Error & Diagnostic Evidence Panel (shown on failure or skipped-file warnings)
                error_box = ui.column().classes(
                    f"w-full rounded-xl border border-red-500/50 bg-red-500/10 px-3.5 py-2.5 gap-1.5 {evidence_cls}"
                )
                error_box.set_visibility(False)
                with error_box:
                    with ui.row().classes("items-center gap-1.5"):
                        ui.icon("error_outline", size="16px").classes("text-red-500 shrink-0")
                        error_heading_lbl = ui.label("Error & Diagnostic Evidence").classes(
                            "text-xs font-bold text-red-700 dark:text-red-300"
                        )
                    error_summary_lbl = ui.label("").classes(
                        "text-xs text-red-700 dark:text-red-300 leading-relaxed break-words"
                    )
                    evidence_pre = ui.label("").classes(
                        "w-full rounded-lg bg-slate-950/85 text-red-200 px-3 py-2 text-[11px] font-mono "
                        "whitespace-pre-wrap break-all max-h-40 overflow-y-auto"
                    )

                # Live Activity & Execution Logs
                with ui.column().classes("w-full gap-1"):
                    ui.label("Execution Logs").classes("text-[11px] font-bold uppercase tracking-wider nd-muted")
                    log_box = (
                        ui.textarea(value="")
                        .props("outlined dense readonly rows=5")
                        .classes(f"w-full font-mono text-[11px] {logs_cls}")
                    )

                # Modal Footer (running indicator while executing; Close + Copy Logs once complete or errored)
                with ui.row().classes("w-full items-center justify-between pt-1"):
                    working_row = ui.row().classes("items-center gap-2")
                    with working_row:
                        ui.spinner(size="14px", color="primary")
                        ui.label(working_text).classes("text-xs nd-muted")

                    def _close_modal() -> None:
                        op_dialog.close()
                        modal_host.clear()

                    footer_actions = ui.row().classes("items-center gap-2 ml-auto")
                    footer_actions.set_visibility(False)
                    with footer_actions:
                        ui.button(
                            "Copy Logs",
                            icon="content_copy",
                            on_click=lambda: copy_to_clipboard("\n".join(log_lines), "Execution logs copied"),
                        ).props("outline dense no-caps size=sm").classes("px-3")
                        ui.button(
                            "Close",
                            icon="close",
                            on_click=_close_modal,
                        ).props("unelevated dense no-caps color=primary").classes(f"px-4 {close_btn_cls}")

        op_dialog.open()

        def _update_stage_ui(stage_key: str, status: str, detail: str) -> None:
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

        def _append_log_ui(line: str) -> None:
            log_lines.append(line)
            log_box.value = "\n".join(log_lines)

        def _mark_succeeded(
            done_title: str,
            done_summary: str,
            warnings: list[str] | None = None,
            warning_heading: str = "Skipped Files / Validation Warnings",
            warning_summary: str = "",
        ) -> None:
            has_warns = bool(warnings)
            modal_title.set_text(done_title)
            modal_status_badge.set_text("Completed with Warnings" if has_warns else "Completed")
            set_nd_badge_variant(modal_status_badge, "amber" if has_warns else "emerald")
            success_title_lbl.set_text(done_title)
            success_detail_lbl.set_text(done_summary)
            success_box.set_visibility(True)
            if has_warns and warnings:
                error_heading_lbl.set_text(warning_heading)
                error_summary_lbl.set_text(
                    warning_summary or f"{len(warnings)} file(s) could not be imported into Redis:"
                )
                evidence_pre.set_text("\n".join(warnings))
                error_box.set_visibility(True)
            working_row.set_visibility(False)
            footer_actions.set_visibility(True)

        def _mark_failed(fail_title: str, exc: Exception) -> None:
            err_txt = str(exc)
            ev_txt = exc.format_evidence() if isinstance(exc, GitHubSyncError) else err_txt
            modal_title.set_text(fail_title)
            modal_status_badge.set_text("Failed")
            set_nd_badge_variant(modal_status_badge, "red")
            error_heading_lbl.set_text("Error & Diagnostic Evidence")
            error_summary_lbl.set_text(err_txt)
            evidence_pre.set_text(ev_txt)
            error_box.set_visibility(True)
            working_row.set_visibility(False)
            footer_actions.set_visibility(True)

        return {
            "update_stage": _update_stage_ui,
            "append_log": _append_log_ui,
            "mark_succeeded": _mark_succeeded,
            "mark_failed": _mark_failed,
        }

    async def _execute_pull_to_redis() -> None:
        clean_base = normalize_base_path(str(form.get("base_path") or ""))
        repo_target = f"{form.get('organization', '')}/{form.get('repository', '')}@{form.get('branch', 'main')}"
        if clean_base:
            repo_target = f"{repo_target}:/{clean_base}"

        pull_modal = _mount_sync_operation_modal(
            initial_title="Pull from GitHub",
            repo_target=repo_target,
            working_text="Pulling configurations from GitHub into local Redis...",
            stage_defs=[
                ("connecting", "Connecting", "Opening HTTPS connection to GitHub API"),
                ("authentication", "Authentication", "Validating Personal Access Token, permissions, and branch"),
                ("fetching", "Fetching", "Scanning Git tree and downloading configuration JSON files"),
                ("importing", "Importing to Redis", "Validating and persisting pulled objects into local Redis"),
            ],
            modal_cls="nd-github-pull-modal",
            evidence_cls="nd-github-pull-evidence",
            logs_cls="nd-github-pull-logs",
            close_btn_cls="nd-github-pull-modal-close-btn",
            icon_tint_cls="bg-emerald-500/15 text-emerald-500",
        )

        try:
            res = await execute_pull_stepwise_async(
                store,
                form["id"],
                on_stage=pull_modal["update_stage"],
                on_log=pull_modal["append_log"],
            )
            fresh = store.get_github_profile(form["id"], mask_secrets=True) or {}
            form["last_pull_at"] = fresh.get("last_pull_at")
            form["last_commit_sha"] = fresh.get("last_commit_sha") or ""
            form["last_sync_summary"] = fresh.get("last_sync_summary") or ""
            _init_selection_for_profile(form["id"])
            detail_lines = [res["summary"]]
            if res.get("outputs"):
                detail_lines.append(f"Outputs: {', '.join(res['outputs'])}")
            if res.get("profiles"):
                detail_lines.append(f"Profiles: {', '.join(res['profiles'])}")
            if res.get("deployments"):
                detail_lines.append(f"Deployments: {', '.join(res['deployments'])}")
            if res.get("composers"):
                detail_lines.append(f"Full Composers: {', '.join(res['composers'])}")
            if res.get("errors"):
                detail_lines.append(f"Skipped/Errors: {'; '.join(res['errors'])}")
            detail_joined = "\n".join(detail_lines)
            form["last_action_banner"] = {
                "variant": "amber" if res.get("errors") else "emerald",
                "title": "Pull from GitHub Completed",
                "detail": detail_joined,
            }
            pull_modal["mark_succeeded"](
                "Pull from GitHub Completed",
                detail_joined,
                warnings=res.get("errors") or None,
            )
            with right_pane:
                ui.notify(res["summary"], type="positive")
            _rebuild_saved_list()
            _rebuild_content()
            on_data_changed()
        except Exception as exc:
            err_txt = str(exc)
            form["last_action_banner"] = {"variant": "red", "title": "Pull Failed", "detail": err_txt}
            pull_modal["mark_failed"]("Pull Failed", exc)
            with right_pane:
                ui.notify(err_txt, type="negative")
            _rebuild_content()

    def _pull_to_redis() -> None:
        if not form.get("id"):
            return
        if not _persist_form_to_store(notify_saved=False):
            return

        repo_full = f"{form.get('organization', '')}/{form.get('repository', '')}"
        branch_name = str(form.get("branch") or "main")
        clean_base = normalize_base_path(str(form.get("base_path") or ""))

        confirm_modal_host.clear()
        with confirm_modal_host:
            with ui.dialog().props("persistent").classes("nd-github-pull-confirm-modal") as confirm_dlg, ui.card().classes(
                "nd-card w-[480px] max-w-[94vw] p-5 gap-3.5"
            ):
                with ui.row().classes("items-center gap-2.5"):
                    with ui.element("div").classes(
                        "w-8 h-8 rounded-lg bg-emerald-500/15 text-emerald-500 flex items-center justify-center shrink-0"
                    ):
                        ui.html(GITHUB_OCTOCAT_SVG, sanitize=False)
                    with ui.column().classes("gap-0"):
                        ui.label("Confirm Pull from GitHub").classes("text-base font-bold")
                        ui.label(str(form.get("name") or "GitHub Source of Truth")).classes("text-[11px] nd-muted")

                with ui.column().classes("w-full nd-subcard p-3.5 gap-1.5"):
                    with ui.row().classes("w-full items-center justify-between gap-2"):
                        ui.label("GitHub Repository").classes("text-xs nd-muted")
                        ui.label(repo_full).classes("text-xs font-semibold font-mono nd-pull-confirm-repo")
                    with ui.row().classes("w-full items-center justify-between gap-2"):
                        ui.label("Target Branch").classes("text-xs nd-muted")
                        nd_badge(branch_name, variant="sky", extra_classes="font-mono text-[11px]")
                    with ui.row().classes("w-full items-center justify-between gap-2"):
                        ui.label("Subdirectory").classes("text-xs nd-muted")
                        ui.label(f"/{clean_base}" if clean_base else "/ (repository root)").classes(
                            "text-xs font-mono"
                        )

                ui.label(
                    f"Proceeding will synchronize Output Profiles, Profiles, Deployments, and Full Composers from "
                    f"'{repo_full}' ({branch_name}) into local Redis."
                ).classes("text-xs nd-muted leading-relaxed")

                def _cancel_pull() -> None:
                    confirm_dlg.close()
                    confirm_modal_host.clear()

                async def _confirm_pull() -> None:
                    confirm_dlg.close()
                    await _execute_pull_to_redis()
                    confirm_modal_host.clear()

                with ui.row().classes("w-full items-center justify-end gap-2 pt-1"):
                    ui.button("Cancel", on_click=_cancel_pull).props("outline dense no-caps").classes(
                        "px-3 nd-cancel-github-pull-btn"
                    )
                    ui.button(
                        "Confirm Pull",
                        icon="cloud_download",
                        on_click=_confirm_pull,
                    ).props("unelevated dense no-caps color=secondary").classes("px-3.5 nd-confirm-github-pull-btn")

        confirm_dlg.open()

    async def _execute_commit_and_push(selected: list[str], clean_base: str) -> None:
        repo_target = f"{form.get('organization', '')}/{form.get('repository', '')}@{form.get('branch', 'main')}"
        if clean_base:
            repo_target = f"{repo_target}:/{clean_base}"

        push_modal = _mount_sync_operation_modal(
            initial_title="Commit & Push to GitHub",
            repo_target=repo_target,
            working_text="Synchronizing changes with GitHub...",
            stage_defs=[
                ("connecting", "Connecting", "Opening HTTPS connection to GitHub API"),
                ("authentication", "Authentication", "Validating Personal Access Token, permissions, and branch"),
                ("committing", "Committing", "Serializing Redis entries and creating Git tree & commit"),
                ("pushing", "Pushing", "Updating remote branch reference on GitHub"),
            ],
            modal_cls="nd-github-push-modal",
            evidence_cls="nd-github-push-evidence",
            logs_cls="nd-github-push-logs",
            close_btn_cls="nd-github-push-modal-close-btn",
            icon_tint_cls="bg-indigo-500/15 text-indigo-500",
        )

        try:
            res = await execute_push_stepwise_async(
                store,
                form["id"],
                selected_keys=selected,
                on_stage=push_modal["update_stage"],
                on_log=push_modal["append_log"],
            )
            fresh = store.get_github_profile(form["id"], mask_secrets=True) or {}
            form["last_push_at"] = fresh.get("last_push_at")
            form["last_commit_sha"] = fresh.get("last_commit_sha") or ""
            form["last_sync_summary"] = fresh.get("last_sync_summary") or ""
            _init_selection_for_profile(form["id"])
            done_title = f"Committed & Pushed to GitHub ({res['commit_sha'][:8]})"
            form["last_action_banner"] = {
                "variant": "emerald",
                "title": done_title,
                "detail": f"{res['summary']}\n\nCommit Message:\n{res['commit_message']}",
            }
            push_modal["mark_succeeded"](done_title, res["summary"])
            with right_pane:
                ui.notify(res["summary"], type="positive")
            _rebuild_saved_list()
            _rebuild_content()
            on_data_changed()
        except Exception as exc:
            err_txt = str(exc)
            form["last_action_banner"] = {"variant": "red", "title": "Commit & Push Failed", "detail": err_txt}
            push_modal["mark_failed"]("Commit & Push Failed", exc)
            with right_pane:
                ui.notify(err_txt, type="negative")
            _rebuild_content()

    def _commit_and_push() -> None:
        if not form.get("id"):
            return
        if not _persist_form_to_store(notify_saved=False):
            return
        selected = sorted(form.get("selected_keys") or set())
        clean_base = normalize_base_path(str(form.get("base_path") or ""))
        if not selected and not clean_base:
            ui.notify("Select at least one modified or local entry to commit and push.", type="warning")
            return

        by_key = {it["key"]: it for it in collect_all_redis_entities(store)}
        chosen_items = [by_key[k] for k in selected if k in by_key]
        num_outputs = sum(1 for it in chosen_items if it["entity_type"] == "output")
        num_profiles = sum(1 for it in chosen_items if it["entity_type"] == "profile")
        num_deployments = sum(1 for it in chosen_items if it["entity_type"] == "deployment")
        num_composers = sum(1 for it in chosen_items if it["entity_type"] == "composition")
        total_objects = len(chosen_items)

        repo_full = f"{form.get('organization', '')}/{form.get('repository', '')}"
        branch_name = str(form.get("branch") or "main")

        confirm_modal_host.clear()
        with confirm_modal_host:
            with ui.dialog().props("persistent").classes("nd-github-push-confirm-modal") as confirm_dlg, ui.card().classes(
                "nd-card w-[500px] max-w-[94vw] p-5 gap-3.5"
            ):
                with ui.row().classes("items-center gap-2.5"):
                    with ui.element("div").classes(
                        "w-8 h-8 rounded-lg bg-indigo-500/15 text-indigo-500 flex items-center justify-center shrink-0"
                    ):
                        ui.html(GITHUB_OCTOCAT_SVG, sanitize=False)
                    with ui.column().classes("gap-0"):
                        ui.label("Confirm Commit & Push to GitHub").classes("text-base font-bold")
                        ui.label(str(form.get("name") or "GitHub Source of Truth")).classes("text-[11px] nd-muted")

                with ui.column().classes("w-full nd-subcard p-3.5 gap-1.5"):
                    with ui.row().classes("w-full items-center justify-between gap-2"):
                        ui.label("GitHub Repository").classes("text-xs nd-muted")
                        ui.label(repo_full).classes("text-xs font-semibold font-mono nd-push-confirm-repo")
                    with ui.row().classes("w-full items-center justify-between gap-2"):
                        ui.label("Target Branch").classes("text-xs nd-muted")
                        nd_badge(branch_name, variant="sky", extra_classes="font-mono text-[11px]")
                    with ui.row().classes("w-full items-center justify-between gap-2"):
                        ui.label("Subdirectory").classes("text-xs nd-muted")
                        ui.label(f"/{clean_base}" if clean_base else "/ (repository root)").classes(
                            "text-xs font-mono"
                        )

                with ui.column().classes("w-full nd-subcard p-3.5 gap-2 nd-push-confirm-counts"):
                    with ui.row().classes("w-full items-center justify-between"):
                        ui.label("Objects to Commit & Push").classes(
                            "text-[11px] font-bold uppercase tracking-wider text-indigo-500"
                        )
                        nd_badge(f"{total_objects} total", variant="indigo", extra_classes="font-mono text-[10px]")

                    summary_rows = [
                        ("Output Profiles", num_outputs),
                        ("Profiles", num_profiles),
                        ("Deployments", num_deployments),
                        ("Full Composers", num_composers),
                    ]
                    for row_label, row_cnt in summary_rows:
                        with ui.row().classes("w-full items-center justify-between py-0.5"):
                            ui.label(row_label).classes("text-xs font-medium")
                            nd_badge(
                                str(row_cnt),
                                variant="emerald" if row_cnt > 0 else "neutral",
                                extra_classes="font-mono text-[11px]",
                            )

                    if total_objects == 0 and clean_base:
                        ui.label(
                            f"0 configuration objects selected — subdirectory '/{clean_base}' will be initialized on '{repo_full}'."
                        ).classes("text-[11px] nd-muted italic pt-0.5")

                def _cancel_push() -> None:
                    confirm_dlg.close()
                    confirm_modal_host.clear()

                async def _confirm_push() -> None:
                    confirm_dlg.close()
                    await _execute_commit_and_push(selected, clean_base)
                    confirm_modal_host.clear()

                with ui.row().classes("w-full items-center justify-end gap-2 pt-1"):
                    ui.button("Cancel", on_click=_cancel_push).props("outline dense no-caps").classes(
                        "px-3 nd-cancel-github-push-btn"
                    )
                    ui.button(
                        "Confirm Commit & Push",
                        icon="cloud_upload",
                        on_click=_confirm_push,
                    ).props("unelevated dense no-caps color=primary").classes("px-3.5 nd-confirm-github-push-btn")

        confirm_dlg.open()

    def _rebuild_saved_list() -> None:
        try:
            items = store.list_github_profiles(mask_secrets=True)
        except Exception as exc:
            render_saved_redis_sidebar(
                container=saved_container,
                section_subtitle="GitHub Repository Profiles",
                error_message=str(exc),
                on_add=_on_add,
                add_tooltip="Add a new GitHub Repository Profile",
            )
            return

        entries: list[dict[str, Any]] = []
        for item in items:
            is_en = bool(item.get("enabled", True))
            bp_sub = f":/{item['base_path']}" if item.get("base_path") else ""
            repo_sub = (
                f"{item.get('organization', '')}/{item.get('repository', '')}@{item.get('branch', 'main')}{bp_sub}"
                if item.get("organization") and item.get("repository")
                else (item.get("description") or "Disabled")
            )
            entries.append(
                {
                    "id": item["id"],
                    "title": item["name"],
                    "subtitle": repo_sub,
                    "icon_svg": GITHUB_OCTOCAT_SVG,
                    "type_badge": "GitHub" if is_en else "Off",
                    "type_variant": "emerald" if is_en else "neutral",
                    "is_selected": view_mode["open"] and item["id"] == form.get("id"),
                    "on_select": lambda r=item: _load_profile(r),
                    "on_clone": lambda r=item: _clone_profile(r),
                    "clone_tooltip": "Clone GitHub Profile",
                    "copy_endpoint": f"/api/v1/github/profiles/{item['id']}",
                    "delete_kind_label": "GitHub Profile",
                    "on_delete": lambda gid=item["id"]: _delete_profile(gid),
                }
            )

        render_saved_redis_sidebar(
            container=saved_container,
            section_subtitle="GitHub Repository Profiles — select or click Add",
            entries=entries,
            empty_message=(
                "No GitHub repository profiles configured yet. Click Add above to connect a GitHub repository "
                "for pulling, resyncing, and pushing NGINX configurations."
            ),
            on_add=_on_add,
            add_tooltip="Add a new GitHub Repository Profile",
            on_bulk_delete=_bulk_delete_profiles,
        )

    def _rebuild_content() -> None:
        if not _ensure_right_pane() or shell_refs["content_col"] is None:
            return
        col = shell_refs["content_col"]
        col.clear()

        with col:
            banner = form.get("last_action_banner")
            if isinstance(banner, dict):
                b_var = banner.get("variant", "emerald")
                b_cls = (
                    "border-red-500/45 bg-red-500/10 text-red-700 dark:text-red-300"
                    if b_var == "red"
                    else (
                        "border-amber-500/45 bg-amber-500/10 text-amber-700 dark:text-amber-300"
                        if b_var == "amber"
                        else "border-emerald-500/40 bg-emerald-500/10 text-emerald-700 dark:text-emerald-300"
                    )
                )
                with ui.column().classes(f"w-full rounded-xl border px-4 py-3 gap-1 {b_cls} nd-github-result-banner"):
                    with ui.row().classes("w-full items-center justify-between"):
                        ui.label(str(banner.get("title") or "GitHub Status")).classes("text-xs font-bold")
                        ui.button(
                            icon="close",
                            on_click=lambda: (form.update({"last_action_banner": None}), _rebuild_content()),
                        ).props("flat dense round size=xs")
                    ui.label(str(banner.get("detail") or "")).classes("text-xs font-mono whitespace-pre-wrap break-all")

            # Card 1: GitHub Repository Profile Configuration
            with ui.card().classes("nd-card w-full p-5 gap-4"):
                with ui.row().classes("w-full items-center justify-between gap-3 flex-wrap"):
                    with ui.row().classes("items-center gap-2"):
                        ui.label(
                            "Edit GitHub Profile" if form.get("id") else "Create GitHub Profile"
                        ).classes("text-base font-semibold")
                        nd_badge(
                            "Enabled" if form.get("enabled", True) else "Disabled",
                            variant="emerald" if form.get("enabled", True) else "neutral",
                            extra_classes="text-xs",
                        )
                    if form.get("id"):
                        nd_badge(f"ID: {form['id']}", variant="sky", extra_classes="font-mono text-xs")

                with ui.row().classes("w-full items-center justify-between nd-subcard px-3.5 py-2.5"):
                    with ui.column().classes("gap-0"):
                        ui.label("Enable GitHub Support").classes("text-xs font-semibold")
                        ui.label(
                            "Allow pulling objects from this GitHub repository into Redis and committing & pushing updates back."
                        ).classes("text-[11px] nd-muted")
                    ui.switch(
                        value=bool(form.get("enabled", True)),
                        on_change=lambda e: (form.update({"enabled": bool(e.value)}), _rebuild_content()),
                    ).props("color=primary").classes("nd-github-enable-switch")

                with ui.row().classes("w-full gap-3 flex-wrap"):
                    ui.input(
                        "GitHub Profile Name *",
                        placeholder="Production GitOps Repository",
                        value=form["name"],
                        on_change=lambda e: form.update({"name": e.value}),
                    ).props("outlined dense").classes("flex-1 min-w-[220px]")

                    ui.input(
                        "Branch",
                        placeholder="main",
                        value=form["branch"],
                        on_change=lambda e: form.update({"branch": e.value}),
                    ).props("outlined dense").classes("w-44").tooltip("Target Git branch for pull, resync, and push.")

                with ui.row().classes("w-full gap-3 flex-wrap"):
                    ui.input(
                        "GitHub Organization / Owner *",
                        placeholder="f5devcentral",
                        value=form["organization"],
                        on_change=lambda e: form.update({"organization": e.value}),
                    ).props("outlined dense").classes("flex-1 min-w-[200px]").tooltip(
                        "GitHub organization or user account name owning the repository."
                    )

                    ui.input(
                        "Repository Name *",
                        placeholder="nginx-declarative-configs",
                        value=form["repository"],
                        on_change=lambda e: form.update({"repository": e.value}),
                    ).props("outlined dense").classes("flex-1 min-w-[200px]").tooltip(
                        "GitHub repository name where Output Profiles, Profiles, Deployments, and Composers reside."
                    )

                with ui.row().classes("w-full gap-3 flex-wrap"):
                    ui.input(
                        "Personal Access Token (PAT) *",
                        placeholder="ghp_... or github_pat_...",
                        password=True,
                        password_toggle_button=True,
                        value=form["pat"],
                        on_change=lambda e: form.update({"pat": e.value}),
                    ).props("outlined dense").classes("flex-1 min-w-[260px]").tooltip(
                        "GitHub Personal Access Token with Contents Read & Write permissions on the target repository."
                    )

                    ui.input(
                        "Repository Subdirectory (optional)",
                        placeholder="e.g. prod/edge (leave blank for repo root)",
                        value=form["base_path"],
                        on_change=lambda e: form.update({"base_path": e.value}),
                    ).props("outlined dense").classes("w-72").tooltip(
                        "Optional directory prefix inside the repository under which outputs/, profiles/, deployments/, "
                        "and composers/ are stored. Created automatically during the first push if it does not exist yet."
                    )

                ui.input(
                    "Description / Notes",
                    placeholder="Primary production NGINX Declarative Studio Source of Truth",
                    value=form["description"],
                    on_change=lambda e: form.update({"description": e.value}),
                ).props("outlined dense").classes("w-full")

                with ui.row().classes("w-full items-center justify-end gap-2"):
                    ui.button(
                        "Verify Repo & PAT",
                        icon="verified_user",
                        on_click=_verify_connection,
                    ).props("outline dense no-caps color=secondary").classes("px-3 nd-verify-github-btn")
                    ui.button(
                        "Update GitHub Profile" if form.get("id") else "Save GitHub Profile",
                        icon="save",
                        on_click=_save_profile,
                    ).props("unelevated no-caps color=primary").classes("px-4")

            # Card 2: Pull, Commit & Push Operations (available once profile is saved in Redis)
            if form.get("id"):
                candidates = list_push_candidates_for_github_profile(store, form["id"])
                updated_items = candidates["updated"]
                other_items = candidates["other_local"]
                all_by_key = {it["key"]: it for it in (updated_items + other_items)}

                # Keep any newly modified entries for this profile automatically checked
                valid_keys = set(all_by_key.keys())
                form["selected_keys"] = {k for k in form["selected_keys"] if k in valid_keys}

                is_enabled = bool(form.get("enabled", True))
                clean_base_ui = normalize_base_path(str(form.get("base_path") or ""))
                bp_tag = f":/{clean_base_ui}" if clean_base_ui else ""
                repo_tag = f"{form.get('organization', '')}/{form.get('repository', '')}@{form.get('branch', 'main')}{bp_tag}"

                with ui.card().classes("nd-card w-full p-5 gap-4"):
                    with ui.row().classes("w-full items-center justify-between gap-2 flex-wrap"):
                        with ui.row().classes("items-center gap-2"):
                            ui.icon("sync_alt", size="20px").classes("text-emerald-500")
                            ui.label("Synchronize Repository & Local Redis").classes("text-base font-semibold")
                            nd_badge(repo_tag, variant="sky", extra_classes="font-mono text-xs")
                        if form.get("last_commit_sha"):
                            nd_badge(
                                f"HEAD: {str(form['last_commit_sha'])[:8]}",
                                variant="neutral",
                                extra_classes="font-mono text-xs",
                            )

                    if form.get("last_sync_summary"):
                        ui.label(str(form["last_sync_summary"])).classes("text-xs nd-muted font-mono")

                    if not is_enabled:
                        with ui.row().classes(
                            "w-full items-center gap-2 rounded-lg border border-amber-500/40 bg-amber-500/10 px-3.5 py-2.5"
                        ):
                            ui.icon("info", size="16px").classes("text-amber-500")
                            ui.label(
                                "This GitHub profile is currently disabled. Toggle 'Enable GitHub Support' above and update the profile to pull or push."
                            ).classes("text-xs text-amber-700 dark:text-amber-300")

                    # Pull Panel
                    with ui.column().classes("w-full nd-subcard p-4 gap-2.5"):
                        with ui.row().classes("w-full items-center justify-between gap-3 flex-wrap"):
                            with ui.column().classes("gap-0.5"):
                                ui.label("1. Pull from GitHub to Local Redis").classes("text-xs font-bold uppercase tracking-wider text-emerald-500")
                                ui.label(
                                    "Synchronize Output Profiles, Profiles, Deployments, and Full Composers from this GitHub repository into local Redis."
                                ).classes("text-xs nd-muted")
                            pull_btn = ui.button(
                                "Pull from GitHub",
                                icon="cloud_download",
                                on_click=_pull_to_redis,
                            ).props("unelevated no-caps color=secondary").classes("px-4")
                            if not is_enabled:
                                pull_btn.disable()

                    # Commit & Push Panel
                    commit_msg_box: Any = None
                    push_btn: Any = None

                    def _can_push_now() -> bool:
                        return bool(is_enabled and (form["selected_keys"] or normalize_base_path(str(form.get("base_path") or ""))))

                    def _refresh_commit_message_preview() -> None:
                        if commit_msg_box is None:
                            return
                        ordered_selected = [
                            all_by_key[k]
                            for k in [it["key"] for it in (updated_items + other_items)]
                            if k in form["selected_keys"]
                        ]
                        commit_msg_box.value = generate_github_commit_message(
                            ordered_selected,
                            base_path=str(form.get("base_path") or ""),
                        )

                    def _toggle_item_key(item_key: str, checked: bool) -> None:
                        if checked:
                            form["selected_keys"].add(item_key)
                        else:
                            form["selected_keys"].discard(item_key)
                        _refresh_commit_message_preview()
                        if push_btn is not None:
                            if _can_push_now():
                                push_btn.enable()
                            else:
                                push_btn.disable()

                    with ui.column().classes("w-full nd-subcard p-4 gap-3"):
                        with ui.row().classes("w-full items-center justify-between gap-2 flex-wrap"):
                            with ui.column().classes("gap-0.5"):
                                ui.label("2. Commit & Push from Local Redis to GitHub").classes(
                                    "text-xs font-bold uppercase tracking-wider text-indigo-500"
                                )
                                ui.label(
                                    "Push modified entries (or promote any local Redis entries) in a single atomic Git commit with an auto-generated message."
                                ).classes("text-xs nd-muted")
                            with ui.row().classes("items-center gap-1.5"):
                                ui.button(
                                    "Select Updated Only",
                                    on_click=lambda: (
                                        form.update({"selected_keys": {it["key"] for it in updated_items}}),
                                        _rebuild_content(),
                                    ),
                                ).props("outline dense no-caps size=xs")
                                ui.button(
                                    "Select All Local Entries",
                                    on_click=lambda: (
                                        form.update(
                                            {
                                                "selected_keys": {it["key"] for it in (updated_items + other_items)},
                                                "show_other_local": True,
                                            }
                                        ),
                                        _rebuild_content(),
                                    ),
                                ).props("outline dense no-caps size=xs color=primary")

                        # Updated / Pending-Push entries section
                        if updated_items:
                            ui.label(f"Pending Commit & Push ({len(updated_items)})").classes(
                                "text-xs font-semibold text-indigo-500"
                            )
                            with ui.column().classes("w-full gap-1"):
                                for it in updated_items:
                                    is_new_pending = bool((it.get("git_sync") or {}).get("pending_push"))
                                    with ui.row().classes(
                                        "w-full items-center justify-between rounded-lg border border-indigo-500/30 bg-indigo-500/5 px-3 py-1.5"
                                    ):
                                        with ui.row().classes("items-center gap-2"):
                                            ui.checkbox(
                                                value=it["key"] in form["selected_keys"],
                                                on_change=lambda e, k=it["key"]: _toggle_item_key(k, bool(e.value)),
                                            ).props("dense")
                                            nd_badge(it["group_label"], variant="sky", extra_classes="nd-type-pill")
                                            ui.label(it["name"]).classes("text-xs font-semibold")
                                        nd_badge(
                                            "Needs Push" if is_new_pending else "Updated",
                                            variant="indigo",
                                            extra_classes="text-[10px]",
                                        )
                        else:
                            ui.label(
                                "No entries have pending local modifications or unpushed changes."
                            ).classes("text-xs nd-muted italic")

                        # Optional other local entries (new in Redis or pulled from a different GitHub repo)
                        if other_items:
                            with ui.expansion(
                                f"Include Other Local Redis Entries ({len(other_items)}) — new or from another repository",
                                icon="playlist_add",
                                value=bool(form.get("show_other_local")),
                                on_value_change=lambda e: form.update({"show_other_local": bool(e.value)}),
                            ).classes("w-full text-xs border border-slate-400/25 rounded-lg"):
                                with ui.column().classes("w-full p-2.5 gap-1"):
                                    for it in other_items:
                                        gs_other = it.get("git_sync")
                                        origin_txt = (
                                            f"From {gs_other.get('repo_full_name')}"
                                            if isinstance(gs_other, dict) and gs_other.get("repo_full_name")
                                            else "Local Redis"
                                        )
                                        with ui.row().classes(
                                            "w-full items-center justify-between rounded-lg border border-slate-400/20 px-3 py-1"
                                        ):
                                            with ui.row().classes("items-center gap-2"):
                                                ui.checkbox(
                                                    value=it["key"] in form["selected_keys"],
                                                    on_change=lambda e, k=it["key"]: _toggle_item_key(k, bool(e.value)),
                                                ).props("dense")
                                                nd_badge(it["group_label"], variant="neutral", extra_classes="nd-type-pill")
                                                ui.label(it["name"]).classes("text-xs font-semibold")
                                            ui.label(origin_txt).classes("text-[11px] nd-muted font-mono")

                        ordered_initial = [
                            all_by_key[k]
                            for k in [it["key"] for it in (updated_items + other_items)]
                            if k in form["selected_keys"]
                        ]
                        commit_msg_box = ui.textarea(
                            "Auto-Generated Commit Message (lists Output Profiles, Profiles, Deployments & Full Composers)",
                            value=generate_github_commit_message(
                                ordered_initial,
                                base_path=str(form.get("base_path") or ""),
                            ),
                        ).props("outlined dense readonly rows=5").classes("w-full font-mono text-xs nd-github-commit-preview")

                        with ui.row().classes("w-full items-center justify-end"):
                            push_btn = ui.button(
                                "Commit & Push to GitHub",
                                icon="cloud_upload",
                                on_click=_commit_and_push,
                            ).props("unelevated no-caps color=primary").classes("px-4")
                            if not _can_push_now():
                                push_btn.disable()

    _rebuild_saved_list()
    if auto_open_pending:
        enabled_profiles = [gp for gp in store.list_github_profiles(mask_secrets=True) if gp.get("enabled", True)]
        target_gp = next(
            (gp for gp in enabled_profiles if list_push_candidates_for_github_profile(store, gp["id"])["updated"]),
            enabled_profiles[0] if enabled_profiles else None,
        )
        if target_gp is not None:
            _load_profile(target_gp)

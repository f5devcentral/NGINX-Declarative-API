"""Interactive Mermaid-like Deployment Layout Graph with pan, zoom, persistent node drag, splitter, and below-graph editing."""

from __future__ import annotations

import html
from typing import Any, Callable

from nicegui import ui

from app.store import RedisStore, rename_profile_in_ui_state
from app.ui.profiles_view import CATEGORY_META, render_profiles_view
from app.ui.theme import nd_badge, page_title_bar

PROFILE_CATEGORY_BADGE: dict[str, tuple[str, str]] = {
    "authentication": ("Auth", "verified_user"),
    "authorization": ("AuthZ", "admin_panel_settings"),
    "rate_limit": ("Rate Limit", "speed"),
    "resolvers": ("Resolver", "dns"),
    "waf": ("WAF", "shield"),
    "certificates": ("TLS", "lock"),
    "cache": ("Cache", "cached"),
    "logging": ("Log", "subject"),
    "njs": ("njs", "code"),
}

USE_CASE_META: dict[str, tuple[str, str]] = {
    "api_gateway": ("API Gateway", "hub"),
    "reverse_proxy": ("Reverse Proxy / LB", "alt_route"),
    "stream": ("Stream (TCP / UDP)", "cable"),
}


def _resolve_profile_in_store(
    store: RedisStore,
    category: str,
    prof_name: str,
    subtype_hint: str = "",
) -> dict[str, Any] | None:
    clean = (prof_name or "").strip()
    if not clean:
        return None
    if category == "njs":
        rec = store.find_profile_by_name("njs", clean)
        if not rec:
            norm = clean.replace(" ", "_")
            for cand in store.list_profiles("njs"):
                if str(cand.get("name") or "").replace(" ", "_") == norm:
                    return cand
        return rec
    if category == "certificates" and subtype_hint in ("certificate", "key"):
        for cand in store.list_profiles("certificates"):
            c_type = str((cand.get("data") or {}).get("type") or cand.get("subtype") or "certificate").lower()
            if cand.get("name") == clean and c_type == subtype_hint:
                return cand
        return store.find_profile_by_name("certificates", clean)
    if subtype_hint:
        return store.find_profile_by_name(category, clean, subtype=subtype_hint) or store.find_profile_by_name(
            category, clean
        )
    return store.find_profile_by_name(category, clean)


def _canonical_profile_node_id(category: str, subtype: str, name: str) -> str:
    """Build a stable graph node ID independent of internal default subtype aliases."""
    sub = (subtype or "").strip().lower()
    if category == "certificates":
        bucket = "key" if sub == "key" else "certificate"
    elif category == "waf":
        bucket = "log_profile" if sub == "log_profile" else "policy"
    elif category == "authentication":
        bucket = "server" if sub == "server" else "client"
    elif category == "logging":
        bucket = "stream" if sub == "stream" else "http"
    else:
        bucket = "profile"
    return f"prof:{category}:{bucket}:{name}"


def _extract_sot_server_auth_refs(category: str, rec: dict[str, Any] | None) -> list[str]:
    """Return any Source-of-Truth ``authentication`` (server) profile names referenced inside *rec*."""
    if not rec:
        return []
    data = rec.get("data") or {}
    refs: list[str] = []
    if category == "waf":
        if rec.get("subtype") == "log_profile":
            srv_a = str((rec.get("ui_meta") or {}).get("server_auth") or "").strip()
            if srv_a:
                refs.append(srv_a)
        else:
            for ver in data.get("versions") or []:
                for ar in ((ver.get("contents") or {}).get("authentication") or []):
                    p = str(ar.get("profile") or "").strip()
                    if p and p not in refs:
                        refs.append(p)
    elif category == "certificates":
        for ar in ((data.get("contents") or {}).get("authentication") or []):
            p = str(ar.get("profile") or "").strip()
            if p and p not in refs:
                refs.append(p)
    elif category == "njs":
        for ar in ((data.get("file") or {}).get("authentication") or []):
            p = str(ar.get("profile") or "").strip()
            if p and p not in refs:
                refs.append(p)
    return refs


def _origins_summary(origins: list[dict[str, Any]] | None) -> str:
    items = [str(o.get("server") or "").strip() for o in (origins or []) if str(o.get("server") or "").strip()]
    if not items:
        return "0 origins"
    if len(items) == 1:
        return items[0]
    return f"{items[0]} (+{len(items) - 1} more)"


def extract_deployment_graph_model(
    use_case: str,
    deployment_name: str,
    ui_state: dict[str, Any],
    store: RedisStore,
    is_invalid: bool = False,
) -> dict[str, Any]:
    """Build the Deployment Layout DAG: root = Deployment, middle = Listeners/Servers/Routes/Upstreams, leaves = Profiles."""
    uc_label, uc_icon = USE_CASE_META.get(use_case, ("Deployment", "layers"))
    s = ui_state or {}
    dep_desc = str(s.get("deployment_description") or "").strip()
    root_id = "root:deployment"
    root_node: dict[str, Any] = {
        "id": root_id,
        "kind": "deployment",
        "title": (deployment_name or "").strip() or f"Untitled {uc_label}",
        "subtitle": "Invalid — missing references" if is_invalid else uc_label,
        "description": dep_desc,
        "badge": "API GW" if use_case == "api_gateway" else ("Stream" if use_case == "stream" else "LB / RP"),
        "icon": uc_icon,
        "is_invalid": is_invalid,
        "missing": False,
        "layer": 0,
    }

    scope_nodes: dict[str, dict[str, Any]] = {}
    scope_edges: list[dict[str, str]] = []
    profile_nodes: dict[str, dict[str, Any]] = {}
    profile_edges: list[dict[str, str]] = []
    seen_edges: set[tuple[str, str, str]] = set()

    def _ensure_scope(scope_id: str, title: str, subtitle: str, badge: str, icon: str, layer: int) -> str:
        if scope_id not in scope_nodes:
            scope_nodes[scope_id] = {
                "id": scope_id,
                "kind": "scope",
                "title": title,
                "subtitle": subtitle,
                "description": "",
                "badge": badge,
                "icon": icon,
                "is_invalid": False,
                "missing": False,
                "layer": layer,
            }
        else:
            scope_nodes[scope_id]["layer"] = max(int(scope_nodes[scope_id]["layer"]), layer)
        return scope_id

    def _link_scope(parent_id: str, target_id: str, label: str = "") -> None:
        ek = (parent_id, target_id, label)
        if ek not in seen_edges:
            seen_edges.add(ek)
            scope_edges.append(
                {
                    "id": f"e_{len(scope_edges)}",
                    "source": parent_id,
                    "target": target_id,
                    "label": label,
                }
            )

    def _add_scope(
        scope_id: str,
        parent_id: str,
        title: str,
        subtitle: str,
        badge: str,
        icon: str,
        layer: int,
        edge_label: str = "",
    ) -> str:
        _ensure_scope(scope_id, title, subtitle, badge, icon, layer)
        _link_scope(parent_id, scope_id, edge_label)
        return scope_id

    def _add_profile(
        source_id: str,
        category: str,
        prof_name: str,
        edge_label: str,
        subtype_hint: str = "",
        context_label: str = "",
    ) -> None:
        clean_name = (prof_name or "").strip()
        if not clean_name:
            return
        rec = _resolve_profile_in_store(store, category, clean_name, subtype_hint=subtype_hint)
        resolved_sub = str((rec or {}).get("subtype") or subtype_hint or "").strip()
        canonical_name = str((rec or {}).get("name") or clean_name)
        prof_desc = str((rec or {}).get("description") or "").strip()
        pid = _canonical_profile_node_id(category, resolved_sub, canonical_name)

        if pid not in profile_nodes:
            short_cat, cat_icon = PROFILE_CATEGORY_BADGE.get(category, (category, "tune"))
            cat_title = CATEGORY_META.get(category, {}).get("title", category.title())
            if rec is None:
                sub_txt = f"Missing {cat_title.rstrip('s')} in Redis"
            else:
                sub_txt = resolved_sub.replace("_", " ") if resolved_sub else cat_title.rstrip("s")
            profile_nodes[pid] = {
                "id": pid,
                "kind": "profile",
                "title": canonical_name,
                "subtitle": sub_txt,
                "description": prof_desc,
                "badge": short_cat,
                "icon": cat_icon,
                "category": category,
                "subtype": resolved_sub,
                "profile_name": canonical_name,
                "record": rec,
                "missing": rec is None,
                "is_invalid": rec is None,
                "contexts": [],
            }
        if context_label and context_label not in profile_nodes[pid]["contexts"]:
            profile_nodes[pid]["contexts"].append(context_label)

        ek = (source_id, pid, edge_label)
        if ek not in seen_edges:
            seen_edges.add(ek)
            profile_edges.append(
                {
                    "id": f"ep_{len(profile_edges)}",
                    "source": source_id,
                    "target": pid,
                    "label": edge_label,
                }
            )

        for sot_auth_name in _extract_sot_server_auth_refs(category, rec):
            _add_profile(
                source_id,
                "authentication",
                sot_auth_name,
                f"sot auth ({canonical_name})",
                subtype_hint="server",
                context_label=f"SoT auth for {category} '{canonical_name}'",
            )

    if use_case == "api_gateway":
        listen = s.get("listen") or {}
        addr = str(listen.get("address") or "*:8080")
        tls_on = bool(listen.get("tls_enabled"))
        srv_scope = _add_scope(
            "scope:listener",
            root_id,
            f"Listener {addr}",
            "HTTPS / TLS" if tls_on else "HTTP Listener",
            "Server",
            "lock" if tls_on else "dns",
            1,
        )
        if tls_on:
            _add_profile(srv_scope, "certificates", str(listen.get("certificate") or ""), "tls cert", "certificate", f"Listener {addr} TLS certificate")
            _add_profile(srv_scope, "certificates", str(listen.get("key") or ""), "tls key", "key", f"Listener {addr} TLS private key")
            _add_profile(srv_scope, "authentication", str(listen.get("mtls_profile") or ""), "client mtls", "client", f"Listener {addr} mTLS")
        _add_profile(srv_scope, "resolvers", str(s.get("resolver_profile") or ""), "dns resolver", "", "API Gateway DNS resolver")
        swaf = s.get("server_waf") or {}
        if swaf.get("enabled"):
            _add_profile(srv_scope, "waf", str(swaf.get("policy") or ""), "waf policy", "policy", "Server WAF policy")
            if swaf.get("log_enabled"):
                _add_profile(srv_scope, "waf", str(swaf.get("log_profile_name") or ""), "waf log", "log_profile", "Server WAF log profile")
        _add_profile(srv_scope, "logging", str(s.get("server_log_profile") or ""), "server log", "http", "Server HTTP log")
        for hk in (s.get("http_njs") or []):
            _add_profile(srv_scope, "njs", str(hk.get("profile") or ""), f"http {hk.get('type', 'njs')}", "njs", "Global HTTP njs hook")
        for hk in (s.get("server_njs") or []):
            _add_profile(srv_scope, "njs", str(hk.get("profile") or ""), f"srv {hk.get('type', 'njs')}", "njs", "Server njs hook")

        up_obj = s.get("upstream") or {}
        up_name = str(up_obj.get("name") or "backend")
        oas_mode = str(s.get("openapi_source_type") or "inline").upper()
        oas_scope = _add_scope(
            "scope:openapi",
            root_id,
            "OpenAPI Gateway",
            f"{oas_mode} contract",
            "OAS",
            "api",
            1,
        )
        _add_scope(
            f"scope:agw_up:{up_name}",
            oas_scope,
            f"Upstream: {up_name}",
            _origins_summary(up_obj.get("origins")),
            "Upstream",
            "lan",
            2,
            edge_label="proxy_pass",
        )
        if str(s.get("openapi_source_type") or "").lower() == "url":
            _add_profile(oas_scope, "authentication", str(s.get("openapi_server_auth_profile") or ""), "spec sot auth", "server", "OpenAPI remote URL authentication")
        for cp in ((s.get("authentication") or {}).get("client_profiles") or []):
            _add_profile(oas_scope, "authentication", str(cp), "client auth", "client", "API Gateway client authentication")
        for r in (s.get("authorization_rules") or []):
            _add_profile(oas_scope, "authorization", str(r.get("profile") or ""), "jwt rbac", "", "API Gateway authorization rule")
        for r in (s.get("rate_limit_rules") or []):
            _add_profile(oas_scope, "rate_limit", str(r.get("profile") or ""), "rate limit", "", "API Gateway rate limit rule")
        for r in (s.get("cache_rules") or []):
            _add_profile(oas_scope, "cache", str(r.get("profile") or ""), "cache", "", "API Gateway cache rule")
        lwaf = s.get("location_waf") or {}
        if lwaf.get("enabled"):
            _add_profile(oas_scope, "waf", str(lwaf.get("policy") or ""), "waf policy", "policy", "OpenAPI location WAF policy")
            if lwaf.get("log_enabled"):
                _add_profile(oas_scope, "waf", str(lwaf.get("log_profile_name") or ""), "waf log", "log_profile", "OpenAPI location WAF log")
        _add_profile(oas_scope, "logging", str(s.get("apigw_log_profile") or ""), "route log", "http", "OpenAPI route log")
        for hk in (s.get("location_njs") or []):
            _add_profile(oas_scope, "njs", str(hk.get("profile") or ""), str(hk.get("type") or "njs"), "njs", "OpenAPI location njs hook")

    elif use_case == "reverse_proxy":
        for hk in (s.get("http_njs") or []):
            _add_profile(root_id, "njs", str(hk.get("profile") or ""), f"http {hk.get('type', 'njs')}", "njs", "Global HTTP njs hook")

        up_id_by_name: dict[str, str] = {}
        linked_ups: set[str] = set()
        for u_idx, up in enumerate(s.get("http_upstreams") or []):
            u_name = str(up.get("name") or f"upstream_{u_idx + 1}").strip()
            up_id = f"scope:up:{u_name}"
            up_id_by_name[u_name] = up_id
            _ensure_scope(
                up_id,
                f"Upstream: {u_name}",
                _origins_summary(up.get("origins")),
                "Upstream",
                "lan",
                3,
            )
            _add_profile(up_id, "resolvers", str(up.get("resolver") or ""), "dns resolver", "", f"Upstream '{u_name}' resolver")

        for s_idx, srv in enumerate(s.get("http_servers") or []):
            srv_name = str(srv.get("name") or f"server_{s_idx + 1}")
            sl = srv.get("listen") or {}
            s_addr = str(sl.get("address") or "*:80")
            tls_on = bool(sl.get("tls_enabled"))
            srv_scope = _add_scope(
                f"scope:srv:{s_idx}",
                root_id,
                srv_name,
                f"{'HTTPS' if tls_on else 'HTTP'} {s_addr}",
                "Server",
                "lock" if tls_on else "language",
                1,
            )
            _add_profile(srv_scope, "resolvers", str(srv.get("resolver") or ""), "dns resolver", "", f"Server '{srv_name}' resolver")
            if tls_on:
                _add_profile(srv_scope, "certificates", str(sl.get("certificate") or ""), "tls cert", "certificate", f"Server '{srv_name}' TLS certificate")
                _add_profile(srv_scope, "certificates", str(sl.get("key") or ""), "tls key", "key", f"Server '{srv_name}' TLS private key")
                _add_profile(srv_scope, "authentication", str(sl.get("mtls_profile") or ""), "client mtls", "client", f"Server '{srv_name}' mTLS")
            for cp in (srv.get("client_auth_profiles") or []):
                _add_profile(srv_scope, "authentication", str(cp), "client auth", "client", f"Server '{srv_name}' client auth")
            _add_profile(srv_scope, "authorization", str(srv.get("authorization_profile") or ""), "jwt rbac", "", f"Server '{srv_name}' authorization")
            sw = srv.get("waf") or {}
            if sw.get("enabled"):
                _add_profile(srv_scope, "waf", str(sw.get("policy") or ""), "waf policy", "policy", f"Server '{srv_name}' WAF policy")
                if sw.get("log_enabled"):
                    _add_profile(srv_scope, "waf", str(sw.get("log_profile_name") or ""), "waf log", "log_profile", f"Server '{srv_name}' WAF log")
            _add_profile(srv_scope, "logging", str(srv.get("log_profile") or ""), "server log", "http", f"Server '{srv_name}' log")
            for hk in (srv.get("njs") or []):
                _add_profile(srv_scope, "njs", str(hk.get("profile") or ""), str(hk.get("type") or "njs"), "njs", f"Server '{srv_name}' njs hook")

            for l_idx, loc in enumerate(srv.get("locations") or []):
                uri = str(loc.get("uri") or "/")
                target_up = str(loc.get("upstream") or "").strip()
                loc_scope = _add_scope(
                    f"scope:srv:{s_idx}:loc:{l_idx}",
                    srv_scope,
                    f"Location {uri}",
                    target_up or "direct",
                    "Route",
                    "alt_route",
                    2,
                )
                pool_ref = target_up.removeprefix("http://").removeprefix("https://").strip()
                if pool_ref and pool_ref in up_id_by_name:
                    _link_scope(loc_scope, up_id_by_name[pool_ref], "proxy_pass")
                    linked_ups.add(pool_ref)

                _add_profile(loc_scope, "authentication", str(loc.get("server_auth_profile") or ""), "upstream auth", "server", f"Location '{uri}' upstream auth")
                for cp in (loc.get("client_auth_profiles") or []):
                    _add_profile(loc_scope, "authentication", str(cp), "client auth", "client", f"Location '{uri}' client auth")
                _add_profile(loc_scope, "authorization", str(loc.get("authorization_profile") or ""), "jwt rbac", "", f"Location '{uri}' authorization")
                _add_profile(loc_scope, "rate_limit", str(loc.get("rate_limit_profile") or ""), "rate limit", "", f"Location '{uri}' rate limit")
                _add_profile(loc_scope, "cache", str(loc.get("cache_profile") or ""), "cache", "", f"Location '{uri}' cache")
                lw = loc.get("waf") or {}
                if lw.get("enabled"):
                    _add_profile(loc_scope, "waf", str(lw.get("policy") or ""), "waf policy", "policy", f"Location '{uri}' WAF policy")
                    if lw.get("log_enabled"):
                        _add_profile(loc_scope, "waf", str(lw.get("log_profile_name") or ""), "waf log", "log_profile", f"Location '{uri}' WAF log")
                _add_profile(loc_scope, "logging", str(loc.get("log_profile") or ""), "access log", "http", f"Location '{uri}' log")
                for hk in (loc.get("njs") or []):
                    _add_profile(loc_scope, "njs", str(hk.get("profile") or ""), str(hk.get("type") or "njs"), "njs", f"Location '{uri}' njs hook")

        for u_name, up_id in up_id_by_name.items():
            if u_name not in linked_ups:
                scope_nodes[up_id]["layer"] = 1
                _link_scope(root_id, up_id)

    else:  # stream (TCP / UDP)
        l4_up_id_by_name: dict[str, str] = {}
        linked_l4_ups: set[str] = set()
        for u_idx, up in enumerate(s.get("layer4_upstreams") or []):
            u_name = str(up.get("name") or f"stream_pool_{u_idx + 1}").strip()
            up_id = f"scope:l4up:{u_name}"
            l4_up_id_by_name[u_name] = up_id
            _ensure_scope(
                up_id,
                f"Upstream: {u_name}",
                _origins_summary(up.get("origins")),
                "Upstream",
                "lan",
                2,
            )
            _add_profile(up_id, "resolvers", str(up.get("resolver") or ""), "dns resolver", "", f"Stream upstream '{u_name}' resolver")
            if up.get("snippet_mode") == "url":
                _add_profile(up_id, "authentication", str(up.get("snippet_server_auth") or ""), "snippet auth", "server", f"Stream upstream '{u_name}' snippet auth")

        for s_idx, srv in enumerate(s.get("layer4_servers") or []):
            srv_name = str(srv.get("name") or f"listener_{s_idx + 1}")
            sl = srv.get("listen") or {}
            proto = str(sl.get("protocol") or "tcp").upper()
            addr = str(sl.get("address") or "")
            tls_on = bool(sl.get("tls_enabled")) and proto == "TCP"
            target_pool = str(srv.get("upstream") or "").strip()
            srv_scope = _add_scope(
                f"scope:l4srv:{s_idx}",
                root_id,
                srv_name,
                f"{proto} {addr}",
                proto,
                "lock" if tls_on else "cable",
                1,
            )
            if target_pool:
                if target_pool not in l4_up_id_by_name:
                    missing_up_id = f"scope:l4up:{target_pool}"
                    l4_up_id_by_name[target_pool] = missing_up_id
                    _ensure_scope(missing_up_id, f"Upstream: {target_pool}", "pool reference", "Upstream", "lan", 2)
                _link_scope(srv_scope, l4_up_id_by_name[target_pool], "proxy_pass")
                linked_l4_ups.add(target_pool)

            _add_profile(srv_scope, "resolvers", str(srv.get("resolver") or ""), "dns resolver", "", f"Stream listener '{srv_name}' resolver")
            if tls_on:
                _add_profile(srv_scope, "certificates", str(sl.get("certificate") or ""), "tls cert", "certificate", f"Stream listener '{srv_name}' TLS certificate")
                _add_profile(srv_scope, "certificates", str(sl.get("key") or ""), "tls key", "key", f"Stream listener '{srv_name}' TLS key")
                _add_profile(srv_scope, "authentication", str(sl.get("mtls_profile") or ""), "client mtls", "client", f"Stream listener '{srv_name}' mTLS")
            _add_profile(srv_scope, "logging", str(srv.get("log_profile") or ""), "stream log", "stream", f"Stream listener '{srv_name}' log")
            if srv.get("snippet_mode") == "url":
                _add_profile(srv_scope, "authentication", str(srv.get("snippet_server_auth") or ""), "snippet auth", "server", f"Stream listener '{srv_name}' snippet auth")

        for u_name, up_id in l4_up_id_by_name.items():
            if u_name not in linked_l4_ups:
                scope_nodes[up_id]["layer"] = 1
                _link_scope(root_id, up_id)

    kept_scopes = list(scope_nodes.values())
    if kept_scopes:
        present_layers = sorted({int(sc["layer"]) for sc in kept_scopes})
        layer_remap = {old_l: idx + 1 for idx, old_l in enumerate(present_layers)}
        for sc in kept_scopes:
            sc["layer"] = layer_remap[int(sc["layer"])]
        leaf_layer = len(present_layers) + 1
    else:
        leaf_layer = 1

    ordered_profiles = list(profile_nodes.values())
    for pn in ordered_profiles:
        pn["layer"] = leaf_layer

    all_nodes = [root_node, *kept_scopes, *ordered_profiles]
    all_edges = [*scope_edges, *profile_edges]
    return {
        "nodes": all_nodes,
        "edges": all_edges,
        "profiles": ordered_profiles,
        "root": root_node,
    }


def collect_deployment_invalid_details(
    dep_rec: dict[str, Any] | None,
    ui_state: dict[str, Any],
    use_case: str,
    store: RedisStore,
) -> list[str]:
    """Collect persisted invalidation reasons plus live missing-profile diagnostics for an invalid deployment."""
    reasons: list[str] = []
    for r in (dep_rec or {}).get("invalid_reasons") or []:
        if str(r).strip() and str(r).strip() not in reasons:
            reasons.append(str(r).strip())

    model = extract_deployment_graph_model(
        use_case=use_case,
        deployment_name=str((dep_rec or {}).get("name") or ""),
        ui_state=ui_state,
        store=store,
        is_invalid=bool((dep_rec or {}).get("invalid")),
    )
    for prof in model["profiles"]:
        if prof["missing"]:
            cat_title = CATEGORY_META.get(prof["category"], {}).get("title", prof["category"]).rstrip("s")
            where = ", ".join(prof.get("contexts") or [])
            detail = (
                f"Missing {cat_title} '{prof['profile_name']}' in Redis"
                + (f" (referenced by: {where})." if where else ".")
            )
            if detail not in reasons:
                reasons.append(detail)
    return reasons


def collect_composition_invalid_details(
    comp_rec: dict[str, Any] | None,
    output_id: str,
    deployment_id: str,
    store: RedisStore,
    license_name: str = "",
) -> list[str]:
    """Collect persisted invalidation reasons plus live missing Output/Deployment/License diagnostics for a Composer."""
    reasons: list[str] = []
    for r in (comp_rec or {}).get("invalid_reasons") or []:
        if str(r).strip() and str(r).strip() not in reasons:
            reasons.append(str(r).strip())

    oid = (output_id or "").strip()
    did = (deployment_id or "").strip()
    lic_name = (license_name or str((comp_rec or {}).get("license_name") or "")).strip()
    out_rec = store.get_output(oid) if oid else None
    dep_rec = store.get_deployment(did) if did else None
    if not oid or out_rec is None:
        msg = f"Referenced Output Profile (ID: {oid or 'none'}) no longer exists in Redis."
        if msg not in reasons:
            reasons.append(msg)
    if not did or dep_rec is None:
        msg = f"Referenced Deployment (ID: {did or 'none'}) no longer exists in Redis."
        if msg not in reasons:
            reasons.append(msg)
    elif dep_rec.get("invalid"):
        dep_reasons = "; ".join(dep_rec.get("invalid_reasons") or ["missing profile reference"])
        msg = f"Referenced Deployment '{dep_rec.get('name', did)}' is itself invalid ({dep_reasons})."
        if msg not in reasons:
            reasons.append(msg)
    if lic_name and store.find_license_by_name(lic_name) is None:
        if not any(f"NGINX License '{lic_name}'" in r for r in reasons):
            reasons.append(f"Referenced NGINX License '{lic_name}' no longer exists in Redis.")
    return reasons


def _count_adjacent_crossings(
    upper_ids: list[str],
    lower_ids: list[str],
    adj_down: dict[str, list[str]],
) -> int:
    """Count edge crossings between two adjacent ordered layers ``upper_ids -> lower_ids``."""
    lower_pos = {nid: idx for idx, nid in enumerate(lower_ids)}
    pairs: list[tuple[int, int]] = []
    for u_idx, uid in enumerate(upper_ids):
        for vid in adj_down.get(uid, ()):
            if vid in lower_pos:
                pairs.append((u_idx, lower_pos[vid]))
    pairs.sort()
    crossings = 0
    for i in range(len(pairs)):
        v_i = pairs[i][1]
        for j in range(i + 1, len(pairs)):
            if pairs[i][0] < pairs[j][0] and v_i > pairs[j][1]:
                crossings += 1
    return crossings


def _pack_axis_positions(
    group: list[dict[str, Any]],
    desired_centers: dict[str, float],
    size_key: str,
    gap_real: int,
    gap_dummy: int,
    pad: int,
) -> list[float]:
    """Place items along the cross-axis near *desired_centers* while guaranteeing strict non-overlap."""
    if not group:
        return []
    centers: list[float] = []
    for idx, item in enumerate(group):
        ext = float(item[size_key])
        target = float(desired_centers.get(item["id"], pad + ext / 2.0))
        if idx == 0:
            centers.append(max(pad + ext / 2.0, target))
        else:
            prev = group[idx - 1]
            prev_ext = float(prev[size_key])
            sep = (
                gap_dummy
                if (item.get("kind") == "__dummy" or prev.get("kind") == "__dummy")
                else gap_real
            )
            min_c = centers[-1] + prev_ext / 2.0 + sep + ext / 2.0
            centers.append(max(min_c, target))

    # Gentle backward pull toward desired centers where slack exists without violating min separation
    for idx in range(len(group) - 2, -1, -1):
        item = group[idx]
        nxt = group[idx + 1]
        ext = float(item[size_key])
        nxt_ext = float(nxt[size_key])
        sep = (
            gap_dummy
            if (item.get("kind") == "__dummy" or nxt.get("kind") == "__dummy")
            else gap_real
        )
        max_c = centers[idx + 1] - nxt_ext / 2.0 - sep - ext / 2.0
        target = float(desired_centers.get(item["id"], centers[idx]))
        if target > centers[idx]:
            centers[idx] = min(max_c, target)

    return [c - float(group[i][size_key]) / 2.0 for i, c in enumerate(centers)]


def _build_routed_spline(points: list[tuple[float, float]], direction: str) -> str:
    """Build a smooth cubic Bézier SVG path through ``points`` (including optional intermediate waypoints)."""
    if len(points) < 2:
        return ""
    if len(points) == 2:
        (x1, y1), (x2, y2) = points
        if direction == "tb":
            dy = max(36.0, abs(y2 - y1) * 0.46)
            return f"M {x1:.1f} {y1:.1f} C {x1:.1f} {y1 + dy:.1f}, {x2:.1f} {y2 - dy:.1f}, {x2:.1f} {y2:.1f}"
        dx = max(44.0, abs(x2 - x1) * 0.46)
        return f"M {x1:.1f} {y1:.1f} C {x1 + dx:.1f} {y1:.1f}, {x2 - dx:.1f} {y2:.1f}, {x2:.1f} {y2:.1f}"

    segs = [f"M {points[0][0]:.1f} {points[0][1]:.1f}"]
    for i in range(len(points) - 1):
        x1, y1 = points[i]
        x2, y2 = points[i + 1]
        if direction == "tb":
            dy = max(28.0, abs(y2 - y1) * 0.45)
            segs.append(f"C {x1:.1f} {y1 + dy:.1f}, {x2:.1f} {y2 - dy:.1f}, {x2:.1f} {y2:.1f}")
        else:
            dx = max(34.0, abs(x2 - x1) * 0.45)
            segs.append(f"C {x1 + dx:.1f} {y1:.1f}, {x2 - dx:.1f} {y2:.1f}, {x2:.1f} {y2:.1f}")
    return " ".join(segs)


def compute_graph_layout(
    model: dict[str, Any],
    direction: str = "lr",
    custom_positions: dict[str, tuple[int, int]] | None = None,
) -> dict[str, Any]:
    """Sugiyama-style layered DAG layout with dummy routing lanes, multi-pass crossing minimization,
    parent-child coordinate alignment, and non-overlapping edge pill placement."""
    nodes = [dict(n) for n in model["nodes"]]
    edges = [dict(e) for e in model["edges"]]
    node_w = 236
    base_node_h = 66
    desc_node_h = 84
    col_gap = 128 if direction == "lr" else 38
    row_gap = 28 if direction == "lr" else 102
    dummy_lane_h = 22
    dummy_lane_w = 34
    dummy_gap = 14
    pad_x = 32
    pad_y = 30

    for idx, nd in enumerate(nodes):
        nd["w"] = node_w
        nd["h"] = desc_node_h if str(nd.get("description") or "").strip() else base_node_h
        nd["_orig_order"] = idx

    sorted_layer_keys = sorted({int(n["layer"]) for n in nodes})
    layer_rank = {lk: r for r, lk in enumerate(sorted_layer_keys)}
    for nd in nodes:
        nd["_rank"] = layer_rank[int(nd["layer"])]

    real_by_id = {nd["id"]: nd for nd in nodes}
    layers: dict[int, list[dict[str, Any]]] = {r: [] for r in range(len(sorted_layer_keys))}
    for nd in nodes:
        layers[int(nd["_rank"])].append(nd)

    # Insert virtual routing waypoints on multi-layer edges so curves route cleanly around intermediate boxes
    # and Sugiyama crossing reduction optimizes every inter-layer transition.
    adj_down: dict[str, list[str]] = {nd["id"]: [] for nd in nodes}
    adj_up: dict[str, list[str]] = {nd["id"]: [] for nd in nodes}
    edge_waypoints: dict[str, list[dict[str, Any]]] = {}
    dummy_counter = 0

    for e in edges:
        src = real_by_id.get(e["source"])
        dst = real_by_id.get(e["target"])
        if not src or not dst:
            continue
        r1 = int(src["_rank"])
        r2 = int(dst["_rank"])
        if r2 <= r1 + 1:
            adj_down.setdefault(src["id"], []).append(dst["id"])
            adj_up.setdefault(dst["id"], []).append(src["id"])
            edge_waypoints[e["id"]] = []
        else:
            chain: list[dict[str, Any]] = []
            prev_id = src["id"]
            for r_mid in range(r1 + 1, r2):
                dummy_id = f"__dummy:{e['id']}:{dummy_counter}"
                dummy_counter += 1
                dm = {
                    "id": dummy_id,
                    "kind": "__dummy",
                    "title": dst["title"],
                    "_rank": r_mid,
                    "_orig_order": src["_orig_order"] * 100 + dst["_orig_order"],
                    "w": dummy_lane_w if direction == "tb" else node_w,
                    "h": base_node_h if direction == "tb" else dummy_lane_h,
                }
                layers[r_mid].append(dm)
                adj_down[dummy_id] = []
                adj_up[dummy_id] = [prev_id]
                adj_down.setdefault(prev_id, []).append(dummy_id)
                chain.append(dm)
                prev_id = dummy_id
            adj_down.setdefault(prev_id, []).append(dst["id"])
            adj_up.setdefault(dst["id"], []).append(prev_id)
            edge_waypoints[e["id"]] = chain

    num_ranks = len(sorted_layer_keys)
    order_pos: dict[str, float] = {}
    for r in range(num_ranks):
        for idx, item in enumerate(layers[r]):
            order_pos[item["id"]] = float(idx)

    # Multi-pass forward & backward barycenter sweeps + adjacent-pair exchange to minimize edge crossings
    for sweep in range(8):
        if sweep % 2 == 0:
            for r in range(1, num_ranks):
                grp = layers[r]
                grp.sort(
                    key=lambda it: (
                        (
                            sum(order_pos[p] for p in adj_up.get(it["id"], ()) if p in order_pos)
                            / len(adj_up[it["id"]])
                        )
                        if adj_up.get(it["id"])
                        else order_pos.get(it["id"], 0.0),
                        0 if it.get("kind") != "__dummy" else 1,
                        int(it.get("_orig_order", 0)),
                    )
                )
                improved = True
                while improved:
                    improved = False
                    upper_ids = [u["id"] for u in layers[r - 1]]
                    cur_ids = [v["id"] for v in grp]
                    base_c = _count_adjacent_crossings(upper_ids, cur_ids, adj_down)
                    if base_c == 0:
                        break
                    for idx in range(len(grp) - 1):
                        swapped_ids = list(cur_ids)
                        swapped_ids[idx], swapped_ids[idx + 1] = swapped_ids[idx + 1], swapped_ids[idx]
                        new_c = _count_adjacent_crossings(upper_ids, swapped_ids, adj_down)
                        if new_c < base_c:
                            grp[idx], grp[idx + 1] = grp[idx + 1], grp[idx]
                            cur_ids = swapped_ids
                            base_c = new_c
                            improved = True
                for idx, it in enumerate(grp):
                    order_pos[it["id"]] = float(idx)
        else:
            for r in range(num_ranks - 2, -1, -1):
                grp = layers[r]
                grp.sort(
                    key=lambda it: (
                        (
                            sum(order_pos[c] for c in adj_down.get(it["id"], ()) if c in order_pos)
                            / len(adj_down[it["id"]])
                        )
                        if adj_down.get(it["id"])
                        else order_pos.get(it["id"], 0.0),
                        int(it.get("_orig_order", 0)),
                    )
                )
                improved = True
                while improved:
                    improved = False
                    cur_ids = [u["id"] for u in grp]
                    lower_ids = [v["id"] for v in layers[r + 1]]
                    base_c = _count_adjacent_crossings(cur_ids, lower_ids, adj_down)
                    if base_c == 0:
                        break
                    for idx in range(len(grp) - 1):
                        swapped_ids = list(cur_ids)
                        swapped_ids[idx], swapped_ids[idx + 1] = swapped_ids[idx + 1], swapped_ids[idx]
                        new_c = _count_adjacent_crossings(swapped_ids, lower_ids, adj_down)
                        if new_c < base_c:
                            grp[idx], grp[idx + 1] = grp[idx + 1], grp[idx]
                            cur_ids = swapped_ids
                            base_c = new_c
                            improved = True
                for idx, it in enumerate(grp):
                    order_pos[it["id"]] = float(idx)

    # Coordinate assignment: align parents & children along cross-axis with guaranteed non-overlap
    all_items_by_id: dict[str, dict[str, Any]] = {}
    for r in range(num_ranks):
        for it in layers[r]:
            all_items_by_id[it["id"]] = it

    by_id: dict[str, dict[str, Any]] = {}
    if direction == "tb":
        size_key = "w"
        cross_pad = pad_x
        cross_gap = col_gap
        centers_map: dict[str, float] = {}
        for r in range(num_ranks):
            grp = layers[r]
            cur_x = float(cross_pad)
            for idx, it in enumerate(grp):
                if idx > 0:
                    prev = grp[idx - 1]
                    cur_x += dummy_gap if (it["kind"] == "__dummy" or prev["kind"] == "__dummy") else cross_gap
                centers_map[it["id"]] = cur_x + float(it["w"]) / 2.0
                cur_x += float(it["w"])

        for _ in range(3):
            for r in range(1, num_ranks):
                grp = layers[r]
                desired = {
                    it["id"]: (
                        sum(centers_map[p] for p in adj_up.get(it["id"], ()) if p in centers_map)
                        / len(adj_up[it["id"]])
                    )
                    if adj_up.get(it["id"])
                    else centers_map[it["id"]]
                    for it in grp
                }
                starts = _pack_axis_positions(grp, desired, size_key, cross_gap, dummy_gap, cross_pad)
                for it, st_val in zip(grp, starts):
                    centers_map[it["id"]] = st_val + float(it["w"]) / 2.0
            for r in range(num_ranks - 2, -1, -1):
                grp = layers[r]
                desired = {
                    it["id"]: (
                        sum(centers_map[c] for c in adj_down.get(it["id"], ()) if c in centers_map)
                        / len(adj_down[it["id"]])
                    )
                    if adj_down.get(it["id"])
                    else centers_map[it["id"]]
                    for it in grp
                }
                starts = _pack_axis_positions(grp, desired, size_key, cross_gap, dummy_gap, cross_pad)
                for it, st_val in zip(grp, starts):
                    centers_map[it["id"]] = st_val + float(it["w"]) / 2.0

        min_left = min(
            (centers_map[it["id"]] - float(it["w"]) / 2.0 for it in all_items_by_id.values()),
            default=float(pad_x),
        )
        shift_x = float(pad_x) - min_left
        cur_y = pad_y
        max_right = 520
        for r in range(num_ranks):
            grp = layers[r]
            row_max_h = max(
                (int(it["h"]) for it in grp if it["kind"] != "__dummy"),
                default=base_node_h,
            )
            for it in grp:
                it["x"] = int(round(centers_map[it["id"]] - float(it["w"]) / 2.0 + shift_x))
                it["y"] = cur_y
                max_right = max(max_right, int(it["x"]) + int(it["w"]) + pad_x)
                if it["kind"] != "__dummy":
                    by_id[it["id"]] = it
            cur_y += row_max_h + row_gap
        total_w = max(520, max_right)
        total_h = max(240, cur_y - row_gap + pad_y)
    else:
        size_key = "h"
        cross_pad = pad_y
        cross_gap = row_gap
        centers_map = {}
        for r in range(num_ranks):
            grp = layers[r]
            cur_y_f = float(cross_pad)
            for idx, it in enumerate(grp):
                if idx > 0:
                    prev = grp[idx - 1]
                    cur_y_f += dummy_gap if (it["kind"] == "__dummy" or prev["kind"] == "__dummy") else cross_gap
                centers_map[it["id"]] = cur_y_f + float(it["h"]) / 2.0
                cur_y_f += float(it["h"])

        for _ in range(3):
            for r in range(1, num_ranks):
                grp = layers[r]
                desired = {
                    it["id"]: (
                        sum(centers_map[p] for p in adj_up.get(it["id"], ()) if p in centers_map)
                        / len(adj_up[it["id"]])
                    )
                    if adj_up.get(it["id"])
                    else centers_map[it["id"]]
                    for it in grp
                }
                starts = _pack_axis_positions(grp, desired, size_key, cross_gap, dummy_gap, cross_pad)
                for it, st_val in zip(grp, starts):
                    centers_map[it["id"]] = st_val + float(it["h"]) / 2.0
            for r in range(num_ranks - 2, -1, -1):
                grp = layers[r]
                desired = {
                    it["id"]: (
                        sum(centers_map[c] for c in adj_down.get(it["id"], ()) if c in centers_map)
                        / len(adj_down[it["id"]])
                    )
                    if adj_down.get(it["id"])
                    else centers_map[it["id"]]
                    for it in grp
                }
                starts = _pack_axis_positions(grp, desired, size_key, cross_gap, dummy_gap, cross_pad)
                for it, st_val in zip(grp, starts):
                    centers_map[it["id"]] = st_val + float(it["h"]) / 2.0

        min_top = min(
            (centers_map[it["id"]] - float(it["h"]) / 2.0 for it in all_items_by_id.values()),
            default=float(pad_y),
        )
        shift_y = float(pad_y) - min_top
        max_bottom = 240
        for r in range(num_ranks):
            grp = layers[r]
            x = pad_x + r * (node_w + col_gap)
            for it in grp:
                it["x"] = x
                it["y"] = int(round(centers_map[it["id"]] - float(it["h"]) / 2.0 + shift_y))
                max_bottom = max(max_bottom, int(it["y"]) + int(it["h"]) + pad_y)
                if it["kind"] != "__dummy":
                    by_id[it["id"]] = it
        total_w = max(520, num_ranks * node_w + max(0, num_ranks - 1) * col_gap + pad_x * 2)
        total_h = max(240, max_bottom)

    # Apply user-dragged custom coordinates so nodes stay exactly where dragged across clicks & saves
    custom_ids: set[str] = set()
    if custom_positions:
        for nid, coords in custom_positions.items():
            if nid in by_id and isinstance(coords, (tuple, list)) and len(coords) == 2:
                by_id[nid]["x"] = int(coords[0])
                by_id[nid]["y"] = int(coords[1])
                custom_ids.add(nid)
        total_w = max(
            total_w,
            max((int(nd["x"]) + int(nd["w"]) + pad_x for nd in nodes), default=total_w),
        )
        total_h = max(
            total_h,
            max((int(nd["y"]) + int(nd["h"]) + pad_y for nd in nodes), default=total_h),
        )

    for nd in nodes:
        nd.pop("_orig_order", None)
        nd.pop("_rank", None)

    svg_parts: list[str] = [
        f'<svg class="nd-graph-edges-layer" width="{total_w}" height="{total_h}" '
        f'viewBox="0 0 {total_w} {total_h}" xmlns="http://www.w3.org/2000/svg">',
        "<defs>",
        '<marker id="nd-arrow-ok" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="6.5" markerHeight="6.5" orient="auto-start-reverse">'
        '<path d="M 0 1 L 10 5 L 0 9 z" fill="#10b981"/></marker>',
        '<marker id="nd-arrow-scope" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="6.5" markerHeight="6.5" orient="auto-start-reverse">'
        '<path d="M 0 1 L 10 5 L 0 9 z" fill="#0ea5e9"/></marker>',
        '<marker id="nd-arrow-warn" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="6.5" markerHeight="6.5" orient="auto-start-reverse">'
        '<path d="M 0 1 L 10 5 L 0 9 z" fill="#f59e0b"/></marker>',
        "</defs>",
    ]

    placed_pills: list[tuple[float, float, float, float]] = []
    pill_svg_parts: list[str] = []

    for e in edges:
        src = by_id.get(e["source"])
        dst = by_id.get(e["target"])
        if not src or not dst:
            continue
        wps = [] if (e["source"] in custom_ids or e["target"] in custom_ids) else edge_waypoints.get(e["id"], [])
        pts: list[tuple[float, float]] = []
        if direction == "tb":
            pts.append((src["x"] + src["w"] / 2.0, float(src["y"] + src["h"])))
            for dm in wps:
                pts.append((dm["x"] + dm["w"] / 2.0, dm["y"] + dm["h"] / 2.0))
            pts.append((dst["x"] + dst["w"] / 2.0, float(dst["y"])))
        else:
            pts.append((float(src["x"] + src["w"]), src["y"] + src["h"] / 2.0))
            for dm in wps:
                pts.append((dm["x"] + dm["w"] / 2.0, dm["y"] + dm["h"] / 2.0))
            pts.append((float(dst["x"]), dst["y"] + dst["h"] / 2.0))

        d_attr = _build_routed_spline(pts, direction)
        is_missing_edge = bool(dst.get("missing"))
        is_scope_edge = dst.get("kind") == "scope"
        stroke = "#f59e0b" if is_missing_edge else ("#0ea5e9" if is_scope_edge else "#10b981")
        marker = "nd-arrow-warn" if is_missing_edge else ("nd-arrow-scope" if is_scope_edge else "nd-arrow-ok")
        dash = ' stroke-dasharray="5,4"' if is_missing_edge else ""
        eid = html.escape(e["id"], quote=True)
        s_id = html.escape(e["source"], quote=True)
        t_id = html.escape(e["target"], quote=True)
        svg_parts.append(
            f'<path class="nd-graph-edge-path" data-edge-id="{eid}" data-from="{s_id}" data-to="{t_id}" '
            f'd="{d_attr}" fill="none" stroke="{stroke}" stroke-width="1.9" stroke-opacity="0.82"{dash} '
            f'marker-end="url(#{marker})"/>'
        )
        raw_lbl = str(e.get("label") or "").strip()
        if raw_lbl:
            esc_lbl = html.escape(raw_lbl)
            pill_w = max(46.0, float(len(raw_lbl) * 6 + 14))
            pill_h = 18.0
            p_prev_x, p_prev_y = pts[-2]
            p_end_x, p_end_y = pts[-1]
            t_pos = 0.56 if len(pts) == 2 else 0.62
            mx = p_prev_x + (p_end_x - p_prev_x) * t_pos
            my = p_prev_y + (p_end_y - p_prev_y) * t_pos
            for _ in range(6):
                collision = any(
                    abs(mx - ox) < (pill_w + ow) / 2.0 + 4.0 and abs(my - oy) < (pill_h + oh) / 2.0 + 3.0
                    for ox, oy, ow, oh in placed_pills
                )
                if not collision:
                    break
                if direction == "tb":
                    mx += 26.0
                else:
                    my += 20.0
            placed_pills.append((mx, my, pill_w, pill_h))
            pill_svg_parts.append(
                f'<g class="nd-graph-edge-pill" data-edge-id="{eid}" transform="translate({mx:.1f},{my:.1f})">'
                f'<rect x="{-pill_w / 2:.1f}" y="-9" width="{pill_w:.1f}" height="18" rx="9" '
                f'fill="#0f172a" fill-opacity="0.82" stroke="{stroke}" stroke-opacity="0.6" stroke-width="1"/>'
                f'<text x="0" y="3.5" text-anchor="middle" fill="#f8fafc" font-size="9.5" '
                f'font-family="Inter, sans-serif" font-weight="600">{esc_lbl}</text>'
                f"</g>"
            )

    svg_parts.extend(pill_svg_parts)
    svg_parts.append("</svg>")
    return {
        "nodes": nodes,
        "edges": edges,
        "profiles": model["profiles"],
        "width": max(520, total_w),
        "height": max(240, total_h),
        "svg": "".join(svg_parts),
    }


def render_deployment_graph_workspace(
    *,
    container: Any,
    use_case: str,
    deployment_name: str,
    deployment_record: dict[str, Any] | None,
    ui_state: dict[str, Any],
    store: RedisStore,
    graph_state: dict[str, Any],
    on_switch_to_builder: Callable[[], None],
    render_deployment_editor_into: Callable[[Any], None],
    on_data_changed: Callable[[], None],
    on_graph_profile_saved: Callable[[], None],
    is_dark_getter: Callable[[], bool],
    register_editor: Callable[[Any], None],
) -> dict[str, Callable[[], None]]:
    """Render the resizable Mermaid-like Layout Graph on top and the selected node's Edit Panel below."""
    uc_label, uc_icon = USE_CASE_META.get(use_case, ("Deployment", "layers"))
    dep_key = str((deployment_record or {}).get("id") or deployment_name or use_case)
    if graph_state.get("active_dep_key") != dep_key:
        graph_state["active_dep_key"] = dep_key
        graph_state["custom_positions"] = {}
        graph_state["viewport"] = {}
    container.clear()
    node_dom_map: dict[str, Any] = {}
    viewport_holder: dict[str, Any] = {"vp": None, "stage": None, "zoom_label": None}
    initial_split_px = max(240.0, min(880.0, float(graph_state.get("split_px") or 460.0)))

    with container:
        page_title_bar(
            title=f"Deployment Layout: {(deployment_name or '').strip() or uc_label}",
            subtitle=(
                "Interactive Mermaid-style dependency graph — drag the horizontal divider below the graph to resize, "
                "drag nodes to reposition, and click any node to edit it below."
            ),
            icon="account_tree",
            actions=lambda: ui.button(
                "Open Full Builder",
                icon="tune",
                on_click=on_switch_to_builder,
            )
            .props("outline dense no-caps size=sm color=primary")
            .classes("px-3")
            .tooltip("Switch from Layout Graph view to the full-page Deployment Builder."),
        )

        with ui.splitter(
            horizontal=True,
            value=initial_split_px,
            limits=(240, 880),
            on_change=lambda e: graph_state.update({"split_px": float(e.value or 460.0)}),
        ).props("unit=px").classes("w-full nd-graph-splitter") as graph_splitter:
            with graph_splitter.before:
                graph_card = ui.card().classes("nd-card nd-graph-card w-full p-4 gap-2.5")
            with graph_splitter.separator:
                ui.element("div").classes(
                    "w-14 h-1.5 rounded-full bg-slate-400/50 nd-graph-split-grip transition-colors"
                ).tooltip("Drag vertically to resize the graph panel and the lower edit panel.")
            with graph_splitter.after:
                inspector_root = ui.column().classes("w-full gap-3 nd-graph-inspector")

    def _effective_selected_id(nodes_by_id: dict[str, dict[str, Any]]) -> str | None:
        sel = graph_state.get("selected_node")
        if sel and sel in nodes_by_id:
            return str(sel)
        return None

    def _apply_node_selection_styles(selected_id: str | None) -> None:
        for nid, el in node_dom_map.items():
            if nid == selected_id:
                el.classes(add="nd-graph-node-selected")
            else:
                el.classes(remove="nd-graph-node-selected")

    def _select_node(node_id: str) -> None:
        graph_state["selected_node"] = node_id
        _apply_node_selection_styles(node_id)
        _render_inspector()

    def _on_node_moved(e: Any) -> None:
        payload = e.args if isinstance(e.args, dict) else {}
        moved_id = str(payload.get("id") or "").strip()
        if not moved_id:
            return
        direction = str(graph_state.get("direction") or "lr")
        nx = int(round(float(payload.get("x") or 0)))
        ny = int(round(float(payload.get("y") or 0)))
        pos_map = graph_state.setdefault("custom_positions", {}).setdefault(direction, {})
        pos_map[moved_id] = (nx, ny)
        el = node_dom_map.get(moved_id)
        if el is not None:
            # Sync server-side & client-side Vue virtual DOM props/style so subsequent clicks never snap dragged nodes back
            el._props["data-x"] = str(nx)
            el._props["data-y"] = str(ny)
            el._style["left"] = f"{nx}px"
            el._style["top"] = f"{ny}px"
            el.update()

    def _on_viewport_changed(e: Any) -> None:
        payload = e.args if isinstance(e.args, dict) else {}
        if "tx" not in payload or "ty" not in payload:
            return
        direction = str(graph_state.get("direction") or "lr")
        sc = max(0.25, min(2.8, float(payload.get("scale") or 1.0)))
        tx = round(float(payload.get("tx") or 0.0), 2)
        ty = round(float(payload.get("ty") or 0.0), 2)
        graph_state.setdefault("viewport", {})[direction] = {"scale": sc, "tx": tx, "ty": ty}
        vp_el = viewport_holder.get("vp")
        stage_el = viewport_holder.get("stage")
        z_lbl = viewport_holder.get("zoom_label")
        if vp_el is not None:
            vp_el._props["data-init-scale"] = str(sc)
            vp_el._props["data-init-tx"] = str(tx)
            vp_el._props["data-init-ty"] = str(ty)
            vp_el.update()
        if stage_el is not None:
            stage_el._style["transform"] = f"translate({tx}px,{ty}px) scale({sc})"
            stage_el.update()
        if z_lbl is not None:
            z_lbl.set_text(f"{round(sc * 100)}%")

    def _set_direction(new_dir: str) -> None:
        if new_dir in ("lr", "tb") and graph_state.get("direction", "lr") != new_dir:
            graph_state["direction"] = new_dir
            _render_graph_canvas()

    def _render_graph_canvas() -> dict[str, Any]:
        direction = str(graph_state.get("direction") or "lr")
        custom_pos = (graph_state.get("custom_positions") or {}).get(direction) or {}
        fresh_dep = (
            store.get_deployment(str(deployment_record["id"]))
            if (deployment_record and deployment_record.get("id"))
            else deployment_record
        )
        is_inv = bool((fresh_dep or {}).get("invalid"))
        raw_model = extract_deployment_graph_model(
            use_case=use_case,
            deployment_name=deployment_name,
            ui_state=ui_state,
            store=store,
            is_invalid=is_inv,
        )
        laid_out = compute_graph_layout(raw_model, direction=direction, custom_positions=custom_pos)
        nodes_by_id = {n["id"]: n for n in laid_out["nodes"]}
        node_dom_map.clear()
        graph_card.clear()

        with graph_card:
            with ui.row().classes("w-full items-center justify-between gap-2 flex-wrap shrink-0"):
                with ui.row().classes("items-center gap-2 flex-wrap"):
                    ui.icon("account_tree", size="18px").classes("text-emerald-500")
                    ui.label("Deployment Topology & Referenced Profiles").classes("text-sm font-bold")
                    nd_badge(
                        f"{len(laid_out['profiles'])} Profile Leaf"
                        if len(laid_out["profiles"]) == 1
                        else f"{len(laid_out['profiles'])} Profile Leaves",
                        variant="sky" if laid_out["profiles"] else "neutral",
                        extra_classes="text-[11px] font-mono",
                    )
                    missing_cnt = sum(1 for p in laid_out["profiles"] if p["missing"])
                    if missing_cnt > 0 or is_inv:
                        nd_badge(
                            f"{missing_cnt} Missing" if missing_cnt else "Invalid",
                            variant="amber",
                            extra_classes="text-[11px] font-mono",
                        )

                with ui.row().classes("items-center gap-1.5 no-wrap"):
                    with ui.row().classes("items-center gap-1 no-wrap nd-graph-dir-controls"):
                        horiz_props = (
                            "unelevated dense no-caps size=sm color=primary"
                            if direction == "lr"
                            else "outline dense no-caps size=sm"
                        )
                        vert_props = (
                            "unelevated dense no-caps size=sm color=primary"
                            if direction == "tb"
                            else "outline dense no-caps size=sm"
                        )
                        ui.button(
                            "Horizontal",
                            icon="swap_horiz",
                            on_click=lambda: _set_direction("lr"),
                        ).props(horiz_props).classes("px-2").tooltip(
                            "Arrange deployment layout horizontally (left to right)."
                        )
                        ui.button(
                            "Vertical",
                            icon="swap_vert",
                            on_click=lambda: _set_direction("tb"),
                        ).props(vert_props).classes("px-2").tooltip(
                            "Arrange deployment layout vertically (top to bottom)."
                        )
                    saved_vp = (graph_state.get("viewport") or {}).get(direction)
                    if isinstance(saved_vp, dict):
                        init_scale = float(saved_vp["scale"])
                        init_tx = float(saved_vp["tx"])
                        init_ty = float(saved_vp["ty"])
                    else:
                        avail_w = 960.0
                        avail_h = max(180.0, float(graph_state.get("split_px") or 460.0) - 108.0)
                        if laid_out["width"] > avail_w or laid_out["height"] > avail_h:
                            init_scale = round(
                                min(
                                    1.0,
                                    max(
                                        0.35,
                                        min(avail_w / float(laid_out["width"]), avail_h / float(laid_out["height"])),
                                    ),
                                ),
                                3,
                            )
                        else:
                            init_scale = 1.0
                        init_tx = 24.0
                        init_ty = 20.0

                    ui.button(
                        icon="remove",
                        on_click=lambda: (
                            ui.run_javascript(f"window.__ndGraphControl && window.__ndGraphControl('{viewport_holder['vp'].html_id}', 'zoom_out');")
                            if viewport_holder["vp"] is not None
                            else None
                        ),
                    ).props("outline dense round size=xs").tooltip("Zoom out")
                    zoom_lbl = ui.label(f"{round(init_scale * 100)}%").classes(
                        "text-[11px] font-mono w-11 text-center nd-muted nd-graph-zoom-label"
                    )
                    viewport_holder["zoom_label"] = zoom_lbl
                    ui.button(
                        icon="add",
                        on_click=lambda: (
                            ui.run_javascript(f"window.__ndGraphControl && window.__ndGraphControl('{viewport_holder['vp'].html_id}', 'zoom_in');")
                            if viewport_holder["vp"] is not None
                            else None
                        ),
                    ).props("outline dense round size=xs").tooltip("Zoom in")
                    ui.button(
                        icon="center_focus_strong",
                        on_click=lambda: (
                            ui.run_javascript(f"window.__ndGraphControl && window.__ndGraphControl('{viewport_holder['vp'].html_id}', 'fit');")
                            if viewport_holder["vp"] is not None
                            else None
                        ),
                    ).props("outline dense round size=xs").tooltip("Fit & center graph in viewport")

            vp = (
                ui.element("div")
                .classes("nd-graph-viewport")
                .props(
                    f'data-layout-dir="{direction}" '
                    f'data-graph-w="{laid_out["width"]}" '
                    f'data-graph-h="{laid_out["height"]}" '
                    f'data-init-scale="{init_scale}" data-init-tx="{init_tx}" data-init-ty="{init_ty}"'
                )
            )
            vp.on("nd_node_moved", _on_node_moved, js_handler="(e) => emit(e.detail)")
            vp.on("nd_viewport_changed", _on_viewport_changed, js_handler="(e) => emit(e.detail)")
            viewport_holder["vp"] = vp
            with vp:
                stage = (
                    ui.element("div")
                    .classes("nd-graph-stage")
                    .style(
                        f"width:{laid_out['width']}px;height:{laid_out['height']}px;"
                        f"transform:translate({init_tx}px,{init_ty}px) scale({init_scale});"
                    )
                )
                viewport_holder["stage"] = stage
                with stage:
                    ui.html(laid_out["svg"], sanitize=False)
                    sel_now = _effective_selected_id(nodes_by_id)
                    for nd in laid_out["nodes"]:
                        nid = nd["id"]
                        kind = nd["kind"]
                        extra_cls = (
                            "nd-graph-node-root"
                            if kind == "deployment"
                            else ("nd-graph-node-scope" if kind == "scope" else "nd-graph-node-profile")
                        )
                        if nd.get("missing") or (kind == "deployment" and nd.get("is_invalid")):
                            extra_cls += " nd-graph-node-missing"
                        if nid == sel_now:
                            extra_cls += " nd-graph-node-selected"

                        node_el = (
                            ui.element("div")
                            .classes(f"nd-graph-node {extra_cls}")
                            .props(
                                f'data-node-id="{html.escape(nid, quote=True)}" '
                                f'data-node-kind="{kind}" '
                                f'data-x="{nd["x"]}" data-y="{nd["y"]}" '
                                f'data-w="{nd["w"]}" data-h="{nd["h"]}"'
                            )
                            .style(
                                f"left:{nd['x']}px;top:{nd['y']}px;width:{nd['w']}px;min-height:{nd['h']}px;"
                            )
                        )
                        node_el.on("click", lambda _, target_id=nid: _select_node(target_id))
                        node_dom_map[nid] = node_el

                        with node_el:
                            with ui.row().classes("w-full items-center justify-between no-wrap gap-1.5"):
                                with ui.row().classes("items-center gap-1.5 no-wrap min-w-0"):
                                    if nd.get("missing") or (kind == "deployment" and nd.get("is_invalid")):
                                        ui.icon("warning_amber", size="15px").classes("text-amber-500 shrink-0")
                                    else:
                                        icon_col = (
                                            "text-emerald-500"
                                            if kind in ("deployment", "profile")
                                            else "text-sky-500"
                                        )
                                        ui.icon(nd["icon"], size="15px").classes(f"{icon_col} shrink-0")
                                    ui.label(nd["title"]).classes("text-xs font-bold truncate")
                                b_var = (
                                    "amber"
                                    if (nd.get("missing") or (kind == "deployment" and nd.get("is_invalid")))
                                    else ("emerald" if kind == "deployment" else "sky")
                                )
                                nd_badge(nd["badge"], variant=b_var, extra_classes="nd-type-pill shrink-0")
                            ui.label(nd["subtitle"]).classes("text-[11px] nd-muted truncate mt-0.5 w-full")
                            if str(nd.get("description") or "").strip():
                                desc_str = str(nd["description"]).strip()
                                ui.label(desc_str).classes(
                                    "text-[11px] italic nd-muted truncate mt-0.5 w-full nd-graph-node-desc"
                                ).tooltip(desc_str)

            with ui.row().classes("w-full items-center justify-between text-[11px] nd-muted px-1 flex-wrap gap-2 shrink-0"):
                ui.label(
                    "Mouse wheel: zoom in/out · Drag background: pan · Drag any node: reposition · Click any node: open editor below"
                )
                if not laid_out["profiles"]:
                    ui.label("No reusable profiles attached yet — click the Deployment node above to attach profiles.")

        return laid_out

    def _handle_embedded_profile_saved(
        old_node: dict[str, Any],
        saved: dict[str, Any],
    ) -> None:
        cat = str(saved.get("category") or old_node["category"])
        sub = str(saved.get("subtype") or old_node.get("subtype") or "")
        asset_type = str((saved.get("data") or {}).get("type") or sub or "certificate").lower()
        old_name = str(old_node.get("profile_name") or "")
        new_name = str(saved.get("name") or old_name)

        # Keep the open deployment's in-memory ui_state synced if the profile was renamed
        if old_name and new_name and old_name != new_name:
            rename_profile_in_ui_state(ui_state, cat, sub, asset_type, old_name, new_name)
            old_pid = old_node["id"]
            new_pid = _canonical_profile_node_id(cat, sub, new_name)
            for dir_pos in (graph_state.get("custom_positions") or {}).values():
                if isinstance(dir_pos, dict) and old_pid in dir_pos and new_pid not in dir_pos:
                    dir_pos[new_pid] = dir_pos.pop(old_pid)
        else:
            new_pid = _canonical_profile_node_id(cat, sub, new_name)

        graph_state["selected_node"] = new_pid
        on_graph_profile_saved()
        _render_graph_canvas()
        _render_inspector()

    def _render_inspector() -> None:
        fresh_dep = (
            store.get_deployment(str(deployment_record["id"]))
            if (deployment_record and deployment_record.get("id"))
            else deployment_record
        )
        model = extract_deployment_graph_model(
            use_case=use_case,
            deployment_name=deployment_name,
            ui_state=ui_state,
            store=store,
            is_invalid=bool((fresh_dep or {}).get("invalid")),
        )
        nodes_by_id = {n["id"]: n for n in model["nodes"]}
        sel_id = _effective_selected_id(nodes_by_id)
        inspector_root.clear()

        with inspector_root:
            if not sel_id:
                with ui.card().classes("nd-card w-full p-4 items-center text-center gap-1.5"):
                    ui.icon("touch_app", size="22px").classes("text-emerald-500 opacity-85")
                    ui.label(
                        "Select any node in the Deployment Layout Graph above to open its edit panel here while keeping the graph open."
                    ).classes("text-xs nd-muted")
                return

            sel_node = nodes_by_id[sel_id]
            editing_deployment = sel_node["kind"] in ("deployment", "scope")

            with ui.card().classes("nd-card w-full px-4 py-3 gap-2 nd-graph-quick-nav"):
                with ui.row().classes("w-full items-center justify-between gap-2 flex-wrap"):
                    with ui.row().classes("items-center gap-2"):
                        ui.icon("swap_horiz", size="17px").classes("text-emerald-500")
                        ui.label("Quick Navigate Deployment & Included Profiles:").classes("text-xs font-bold")
                    ui.button(
                        "Close Inspector",
                        icon="close",
                        on_click=lambda: (
                            graph_state.update({"selected_node": None}),
                            _apply_node_selection_styles(None),
                            _render_inspector(),
                        ),
                    ).props("flat dense no-caps size=xs").classes("nd-muted")

                with ui.row().classes("w-full items-center gap-1.5 flex-wrap"):
                    dep_btn_props = "unelevated dense no-caps size=sm color=primary" if editing_deployment else "outline dense no-caps size=sm"
                    ui.button(
                        f"Deployment: {model['root']['title']}",
                        icon=uc_icon,
                        on_click=lambda: _select_node("root:deployment"),
                    ).props(dep_btn_props).classes("px-2.5").tooltip("Edit the root Deployment configuration below")

                    for prof in model["profiles"]:
                        p_id = prof["id"]
                        is_curr_prof = sel_id == p_id
                        if is_curr_prof:
                            p_props = "unelevated dense no-caps size=sm color=primary"
                        elif prof["missing"]:
                            p_props = "outline dense no-caps size=sm color=warning"
                        else:
                            p_props = "outline dense no-caps size=sm"
                        p_icon = "warning_amber" if prof["missing"] else prof["icon"]
                        ui.button(
                            f"{prof['badge']}: {prof['title']}",
                            icon=p_icon,
                            on_click=lambda _, target_pid=p_id: _select_node(target_pid),
                        ).props(p_props).classes("px-2.5").tooltip(
                            f"Switch editor below to {prof['badge']} profile '{prof['title']}'"
                        )

            editor_host = ui.column().classes("w-full gap-4")
            with editor_host:
                if editing_deployment:
                    render_deployment_editor_into(editor_host)
                else:
                    cat = str(sel_node["category"])
                    fresh_prof = _resolve_profile_in_store(
                        store,
                        cat,
                        str(sel_node["profile_name"]),
                        subtype_hint=str(sel_node.get("subtype") or ""),
                    )
                    render_profiles_view(
                        category=cat,
                        store=store,
                        on_data_changed=on_data_changed,
                        is_dark_getter=is_dark_getter,
                        register_editor=register_editor,
                        embedded=True,
                        initial_record=fresh_prof,
                        initial_missing_name=str(sel_node["profile_name"]),
                        initial_subtype=str(sel_node.get("subtype") or ""),
                        on_profile_saved=lambda saved, sn=sel_node: _handle_embedded_profile_saved(sn, saved),
                    )

    _render_graph_canvas()
    _render_inspector()
    return {
        "refresh_graph": _render_graph_canvas,
        "refresh_inspector": _render_inspector,
        "simulate_node_move": _on_node_moved,
    }

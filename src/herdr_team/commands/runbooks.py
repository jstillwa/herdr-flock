"""Runbook template management, dry-run preview, launch, and epic extraction (`team runbooks ...`)."""

from __future__ import annotations

import argparse
from contextlib import suppress
from pathlib import Path
from typing import Any

from herdr_team._runbook_ops import (
    launch_runbook,
    preview_runbook,
    save_epic_as_runbook,
)
from herdr_team.commands._common import (
    CliContext,
    CliError,
    _agent_search_dirs,
    _make_hub_client,
    _print_output,
    _runbook_search_dirs,
    _team_search_dirs,
    open_bd_client,
    open_hub_client,
)
from herdr_team.commands._sync import staged_sync_directory, update_sync_manifest
from herdr_team.config import TeamConfig, resolve_token_path
from herdr_team.hub_client import HubClient, HubError
from herdr_team.identity import IdentityContext, discover_identity_context
from herdr_team.runbooks import (
    RUNBOOK_SLUG_RE,
    RunbookTemplate,
    builtin_runbooks_dir,
    delete_runbook_file,
    is_builtin_runbook,
    list_runbooks,
    load_runbook,
    parse_runbook_yaml,
    runbook_from_dict,
    runbook_to_dict,
    runbook_to_yaml,
    save_runbook,
)


def _load_runbook_with_hub_fallback(
    slug: str,
    cfg: TeamConfig,
    *,
    runbook_dirs: list[str | Path] | None = None,
    hub_client: HubClient | None = None,
) -> RunbookTemplate:
    if runbook_dirs is not None:
        return load_runbook(slug, search_dirs=runbook_dirs, include_builtin=True)
    local_dirs = [Path("runbooks"), Path(cfg.runbooks_dir).expanduser()]
    try:
        return load_runbook(slug, search_dirs=local_dirs, include_builtin=False)
    except FileNotFoundError:
        pass
    if hub_client is not None:
        try:
            data = hub_client.get_runbook(slug)
            if isinstance(data, dict):
                return runbook_from_dict(data, source_path=f"hub:{slug}")
        except HubError:
            pass
    return load_runbook(slug, search_dirs=[builtin_runbooks_dir()], include_builtin=True)


def _optional_hub_client(ctx: CliContext) -> tuple[HubClient | None, bool]:
    if ctx.hub_client is not None:
        return ctx.hub_client, False
    token_path = resolve_token_path(ctx.cfg.hub_token_file)
    if ctx.cfg.hub_url and token_path.is_file():
        try:
            return _make_hub_client(ctx.cfg, timeout=5.0), True
        except Exception:
            return None, False
    return None, False


def _format_runbooks_list(items: list[dict[str, Any]]) -> str:
    if not items:
        return "(no runbooks)"
    lines: list[str] = []
    for item in items:
        phases = ">".join(p.get("label") or p.get("id") or "" for p in (item.get("phases") or ()))
        lines.append(
            f"{item['slug']}\t{item.get('team', '-')}\t{item.get('launch_mode', 'wave')}\t"
            f"{len(item.get('beads') or ())} beads\t{phases}\t{item.get('name', '')}"
        )
    return "\n".join(lines)


def _format_preview_text(preview: dict[str, Any]) -> str:
    rb = preview.get("runbook") or {}
    phases = " > ".join(p.get("label") or p.get("id") or "" for p in (preview.get("phases") or ()))
    gates = ", ".join(g.get("name") or "" for g in (preview.get("gates") or ())) or "(none)"
    slots = preview.get("slots") or {}
    wt = preview.get("worktrees") or {}
    lines = [
        f"Runbook: {rb.get('slug', '')} ({rb.get('name', '')}) [mode={preview.get('mode')}, team={preview.get('team', {}).get('slug', '')}]",
        f"Phases: {phases}",
        f"Gates: {gates}",
        f"Epic: {preview.get('epic', {}).get('title', '')}",
        (
            f"Slots: {slots.get('available_slots', 0)}/{slots.get('effective_max_concurrent_runs', 0)} available "
            f"(initial_ready={slots.get('initial_ready_count', 0)}, will_queue={slots.get('will_queue_count', 0)})"
        ),
        (
            f"Worktrees: {'enabled' if wt.get('enabled') else 'disabled'} "
            f"(est={wt.get('estimated_count', 0)}, merge_into={wt.get('merge_into', '')}, "
            f"auto_merge={wt.get('auto_merge', False)})"
        ),
        "Beads:",
    ]
    for b in preview.get("beads") or ():
        deps = f" deps=[{', '.join(b['depends_on'])}]" if b.get("depends_on") else " [ready]"
        lines.append(f"  - {b['id']} ({b.get('phase') or '-'}, agent={b.get('agent') or '-'}){deps}: {b['title']}")
    for w in preview.get("warnings") or ():
        lines.append(f"Warning: {w}")
    for blk in preview.get("blockers") or ():
        lines.append(f"Blocker: {blk}")
    return "\n".join(lines)


def _format_launch_text(res: dict[str, Any]) -> str:
    if res.get("dry_run"):
        return "[DRY RUN]\n" + _format_preview_text(res)
    auto = res.get("automation") or {}
    auto_part = f" automation={auto.get('id')}" if auto.get("id") else ""
    return (
        f"Launched runbook '{res.get('runbook')}' -> epic {res.get('epic_id')} "
        f"({len(res.get('beads') or ())} beads, {len(res.get('dependencies') or ())} deps, mode={res.get('mode')}{auto_part})"
    )


def _cmd_runbooks_list(args: argparse.Namespace, ctx: CliContext) -> int:
    as_json = bool(getattr(args, "json", False))
    rdirs = _runbook_search_dirs(ctx.cfg, ctx.runbook_dirs)
    by_slug = {rb.slug: runbook_to_dict(rb) for rb in list_runbooks(search_dirs=rdirs)}
    eff_hub, own_hub = _optional_hub_client(ctx)
    try:
        if eff_hub is not None and ctx.runbook_dirs is None:
            try:
                for item in eff_hub.list_runbooks(project=getattr(args, "project", None)):
                    if isinstance(item, dict) and item.get("slug"):
                        by_slug[str(item["slug"])] = item
            except HubError:
                pass
    finally:
        if own_hub and eff_hub is not None:
            with suppress(Exception):
                eff_hub.close()
    items = [by_slug[k] for k in sorted(by_slug)]
    if getattr(args, "project", None):
        items = [i for i in items if i.get("project") == args.project]
    _print_output(items, as_json, _format_runbooks_list)
    return 0


def _cmd_runbooks_show(args: argparse.Namespace, ctx: CliContext) -> int:
    as_json = bool(getattr(args, "json", False))
    eff_hub, own_hub = _optional_hub_client(ctx)
    try:
        rb = _load_runbook_with_hub_fallback(
            args.slug,
            ctx.cfg,
            runbook_dirs=ctx.runbook_dirs,
            hub_client=eff_hub,
        )
    except FileNotFoundError as exc:
        raise CliError(str(exc), payload={"error": "runbook_not_found", "slug": args.slug}) from exc
    finally:
        if own_hub and eff_hub is not None:
            with suppress(Exception):
                eff_hub.close()
    payload = runbook_to_dict(rb)
    payload["yaml"] = runbook_to_yaml(rb)
    _print_output(payload, as_json)
    return 0


def _cmd_runbooks_preview(args: argparse.Namespace, ctx: CliContext) -> int:
    as_json = bool(getattr(args, "json", False))
    eff_hub, own_hub = _optional_hub_client(ctx)
    try:
        rb = _load_runbook_with_hub_fallback(
            args.slug,
            ctx.cfg,
            runbook_dirs=ctx.runbook_dirs,
            hub_client=eff_hub,
        )
        res = preview_runbook(
            rb,
            cfg=ctx.cfg,
            title=args.title or "",
            project=args.project,
            repo=args.repo,
            machine=args.machine,
            mode=args.mode,
            merge_into=args.merge_into,
            auto_merge=True if args.auto_merge else (False if args.no_auto_merge else None),
            max_concurrent_runs=args.max_concurrent_runs,
            no_worktree=bool(args.no_worktree),
            hub_client=eff_hub,
            hc_runner=ctx.hc_runner,
            team_dirs=_team_search_dirs(ctx.cfg, ctx.team_dirs),
            agent_dirs=_agent_search_dirs(ctx.cfg, ctx.agent_dirs),
        )
    except (FileNotFoundError, ValueError) as exc:
        raise CliError(
            str(exc), payload={"error": "runbook_preview_failed", "slug": args.slug, "detail": str(exc)}
        ) from exc
    finally:
        if own_hub and eff_hub is not None:
            with suppress(Exception):
                eff_hub.close()
    _print_output(res, as_json, _format_preview_text)
    return 0


def _cmd_runbooks_launch(args: argparse.Namespace, ctx: CliContext) -> int:
    as_json = bool(getattr(args, "json", False))
    auto_merge_arg = True if args.auto_merge else (False if args.no_auto_merge else None)
    if args.dry_run:
        eff_hub, own_hub = _optional_hub_client(ctx)
        try:
            rb = _load_runbook_with_hub_fallback(
                args.slug,
                ctx.cfg,
                runbook_dirs=ctx.runbook_dirs,
                hub_client=eff_hub,
            )
            res = launch_runbook(
                rb,
                cfg=ctx.cfg,
                bd_client=None,
                hub_client=eff_hub,
                hc_runner=ctx.hc_runner,
                cmd_runner=ctx.cmd_runner,
                title=args.title or "",
                project=args.project,
                repo=args.repo,
                machine=args.machine,
                mode=args.mode,
                merge_into=args.merge_into,
                auto_merge=auto_merge_arg,
                max_concurrent_runs=args.max_concurrent_runs,
                no_worktree=bool(args.no_worktree),
                bypass_permissions=bool(args.bypass_permissions),
                no_start=bool(args.no_start),
                dry_run=True,
                team_dirs=_team_search_dirs(ctx.cfg, ctx.team_dirs),
                agent_dirs=_agent_search_dirs(ctx.cfg, ctx.agent_dirs),
            )
        except (FileNotFoundError, ValueError) as exc:
            raise CliError(
                str(exc), payload={"error": "runbook_launch_failed", "slug": args.slug, "detail": str(exc)}
            ) from exc
        finally:
            if own_hub and eff_hub is not None:
                with suppress(Exception):
                    eff_hub.close()
        _print_output(res, as_json, _format_launch_text)
        return 0

    with open_hub_client(ctx.cfg, ctx.hub_client) as eff_hub, open_bd_client(ctx.cfg, ctx.bd_client) as eff_bd:
        try:
            rb = _load_runbook_with_hub_fallback(
                args.slug,
                ctx.cfg,
                runbook_dirs=ctx.runbook_dirs,
                hub_client=eff_hub,
            )
            id_ctx: IdentityContext | None = None
            eff_mode = (args.mode or rb.launch_mode or "wave").strip().lower()
            if eff_mode == "wave" and not args.no_start:
                try:
                    id_ctx = discover_identity_context(hc_runner=ctx.hc_runner)
                except Exception:
                    id_ctx = None
            res = launch_runbook(
                rb,
                cfg=ctx.cfg,
                bd_client=eff_bd,
                hub_client=eff_hub,
                hc_runner=ctx.hc_runner,
                cmd_runner=ctx.cmd_runner,
                title=args.title or "",
                project=args.project,
                repo=args.repo,
                machine=args.machine,
                mode=args.mode,
                merge_into=args.merge_into,
                auto_merge=auto_merge_arg,
                max_concurrent_runs=args.max_concurrent_runs,
                no_worktree=bool(args.no_worktree),
                bypass_permissions=bool(args.bypass_permissions),
                no_start=bool(args.no_start),
                dry_run=False,
                identity_ctx=id_ctx,
                team_dirs=_team_search_dirs(ctx.cfg, ctx.team_dirs),
                agent_dirs=_agent_search_dirs(ctx.cfg, ctx.agent_dirs),
            )
        except (FileNotFoundError, ValueError, RuntimeError) as exc:
            raise CliError(
                str(exc), payload={"error": "runbook_launch_failed", "slug": args.slug, "detail": str(exc)}
            ) from exc
        _print_output(res, as_json, _format_launch_text)
        return 0


def _cmd_runbooks_from_epic(args: argparse.Namespace, ctx: CliContext) -> int:
    as_json = bool(getattr(args, "json", False))
    gates = [g.strip() for g in str(args.gates or "").split(",") if g.strip()] if args.gates else None
    exit_criteria = (
        [c.strip() for c in str(args.exit_criteria or "").split("|") if c.strip()] if args.exit_criteria else None
    )
    dest = Path(args.target_dir).expanduser() if args.target_dir else Path(ctx.cfg.runbooks_dir).expanduser()
    with open_bd_client(ctx.cfg, ctx.bd_client) as eff_bd:
        if args.local_only:
            res = save_epic_as_runbook(
                args.epic_id,
                args.slug,
                cfg=ctx.cfg,
                bd_client=eff_bd,
                hub_client=None,
                name=args.name or "",
                team=args.team or "",
                description=args.description or "",
                gates=gates,
                exit_criteria=exit_criteria,
                target_dir=dest,
                local_only=True,
            )
            update_sync_manifest(
                dest,
                extensions=(".yaml", ".yml"),
                remove=[f"{args.slug}.yaml", f"{args.slug}.yml"],
            )
        else:
            with open_hub_client(ctx.cfg, ctx.hub_client) as eff_hub:
                res = save_epic_as_runbook(
                    args.epic_id,
                    args.slug,
                    cfg=ctx.cfg,
                    bd_client=eff_bd,
                    hub_client=eff_hub,
                    name=args.name or "",
                    team=args.team or "",
                    description=args.description or "",
                    gates=gates,
                    exit_criteria=exit_criteria,
                    target_dir=dest,
                    local_only=False,
                )
                update_sync_manifest(
                    dest,
                    extensions=(".yaml", ".yml"),
                    add=[f"{args.slug}.yaml"],
                    remove=[f"{args.slug}.yml"],
                )
    _print_output(
        res,
        as_json,
        lambda r: (
            f"Saved epic {r['source_epic_id']} as runbook '{r['runbook']['slug']}' to {r['saved']}"
            + (" (synced to hub)" if r.get("hub_synced") else " (local only)")
        ),
    )
    return 0


def _cmd_runbooks_save(args: argparse.Namespace, ctx: CliContext) -> int:
    as_json = bool(getattr(args, "json", False))
    src_path = Path(args.file).expanduser()
    if not src_path.is_file():
        raise CliError(
            f"Runbook YAML file not found: {src_path}", payload={"error": "file_not_found", "path": str(src_path)}
        )
    rb = parse_runbook_yaml(src_path.read_text(encoding="utf-8"), source_path=src_path)
    if args.slug and rb.slug != args.slug:
        raise CliError(
            f"Runbook YAML slug '{rb.slug}' does not match '{args.slug}'",
            payload={"error": "slug_mismatch", "slug": args.slug, "yaml_slug": rb.slug},
        )
    hub_res: dict[str, Any] | None = None
    if not args.local_only:
        with open_hub_client(ctx.cfg, ctx.hub_client) as save_hub:
            hub_res = save_hub.save_runbook(runbook_to_dict(rb))
    dest = Path(args.target_dir).expanduser() if args.target_dir else Path(ctx.cfg.runbooks_dir).expanduser()
    out_path = save_runbook(rb, dest)
    if args.local_only:
        update_sync_manifest(dest, extensions=(".yaml", ".yml"), remove=[f"{rb.slug}.yaml", f"{rb.slug}.yml"])
    else:
        update_sync_manifest(dest, extensions=(".yaml", ".yml"), add=[f"{rb.slug}.yaml"], remove=[f"{rb.slug}.yml"])
    payload: dict[str, Any] = {
        "saved": str(out_path),
        "runbook": runbook_to_dict(rb),
        "hub_synced": not args.local_only,
        **({"hub": hub_res} if hub_res is not None else {}),
    }
    _print_output(payload, as_json, lambda r: f"Saved runbook {r['runbook']['slug']} to {r['saved']}")
    return 0


def sync_runbooks(
    cfg: TeamConfig,
    hub_client: HubClient,
    *,
    dest_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Fetch custom runbooks from team-hub and mirror <slug>.yaml files into local runbooks_dir."""
    target = Path(dest_dir if dest_dir is not None else cfg.runbooks_dir).expanduser()
    items = hub_client.list_runbooks()
    if not isinstance(items, list):
        raise CliError("Hub runbooks response must be a list")

    staged: list[tuple[str, str, str]] = []
    seen_slugs: set[str] = set()
    for idx, item in enumerate(items):
        if not isinstance(item, dict):
            raise CliError(f"Hub runbook entry [{idx}] must be an object")
        if str(item.get("source") or "") == "builtin":
            continue
        rb = runbook_from_dict(item)
        if rb.slug in seen_slugs:
            continue
        seen_slugs.add(rb.slug)
        staged.append((rb.slug, f"{rb.slug}.yaml", runbook_to_yaml(rb)))

    removed = staged_sync_directory(
        target,
        staged,
        extensions=(".yaml", ".yml"),
        legacy_cleanup_filenames=[f"{slug}.yml" for slug in seen_slugs],
    )
    return {
        "synced": sorted(seen_slugs),
        "removed": sorted(removed),
        "runbooks_dir": str(target),
    }


def _cmd_runbooks_sync(args: argparse.Namespace, ctx: CliContext) -> int:
    as_json = bool(getattr(args, "json", False))
    with open_hub_client(ctx.cfg, ctx.hub_client) as eff_hub:
        res = sync_runbooks(ctx.cfg, eff_hub)
        _print_output(res, as_json)
        return 0


def _cmd_runbooks_delete(args: argparse.Namespace, ctx: CliContext) -> int:
    as_json = bool(getattr(args, "json", False))
    if not RUNBOOK_SLUG_RE.fullmatch(args.slug):
        raise ValueError(f"Invalid runbook slug '{args.slug}' (must match ^[a-z0-9-]{{1,32}}$)")
    with open_hub_client(ctx.cfg, ctx.hub_client) as eff_hub:
        try:
            hub_res = eff_hub.delete_runbook(args.slug)
        except HubError as exc:
            if exc.status_code == 400 and "cannot_delete_builtin_runbook" in str(exc):
                raise CliError(
                    f"Cannot delete built-in runbook '{args.slug}'",
                    payload={"error": "cannot_delete_builtin_runbook", "slug": args.slug},
                ) from exc
            if exc.status_code == 404 and is_builtin_runbook(args.slug):
                raise CliError(
                    f"Cannot delete built-in runbook '{args.slug}'",
                    payload={"error": "cannot_delete_builtin_runbook", "slug": args.slug},
                ) from exc
            raise
        local_deleted = delete_runbook_file(args.slug, ctx.cfg.runbooks_dir)
        update_sync_manifest(
            ctx.cfg.runbooks_dir,
            extensions=(".yaml", ".yml"),
            remove=[f"{args.slug}.yaml", f"{args.slug}.yml"],
        )
        _print_output(
            {
                "deleted": True,
                "slug": args.slug,
                "local_deleted": local_deleted,
                "hub": hub_res,
            },
            as_json,
        )
        return 0


def register(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    p_rb = subparsers.add_parser("runbooks", help="Manage, preview, and launch team runbooks and templates")
    rb_sub = p_rb.add_subparsers(dest="runbooks_command", required=True)

    p_list = rb_sub.add_parser("list", help="List built-in and saved runbook templates")
    p_list.add_argument("--project", default=None)
    p_list.add_argument("--json", action="store_true")
    p_list.set_defaults(func=_cmd_runbooks_list)

    p_show = rb_sub.add_parser("show", help="Show a runbook template")
    p_show.add_argument("slug")
    p_show.add_argument("--json", action="store_true")
    p_show.set_defaults(func=_cmd_runbooks_show)

    def _add_launch_flags(parser: argparse.ArgumentParser, *, allow_launch_only: bool) -> None:
        parser.add_argument("slug")
        parser.add_argument("--title", default="")
        parser.add_argument("--project", default=None)
        parser.add_argument("--repo", default=None)
        parser.add_argument("--on", dest="machine", default=None)
        parser.add_argument("--mode", choices=["wave", "lead", "team", "fanout"], default=None)
        parser.add_argument("--merge-into", default=None)
        parser.add_argument("--auto-merge", action="store_true")
        parser.add_argument("--no-auto-merge", action="store_true")
        parser.add_argument("--max-concurrent-runs", type=int, default=None)
        parser.add_argument("--no-worktree", action="store_true")
        if allow_launch_only:
            parser.add_argument("--bypass-permissions", action="store_true")
            parser.add_argument("--no-start", action="store_true")
            parser.add_argument("--dry-run", action="store_true")
        parser.add_argument("--json", action="store_true")

    p_prev = rb_sub.add_parser("preview", help="Dry-run preview of a runbook (agents, machines, slots, worktrees, DAG)")
    _add_launch_flags(p_prev, allow_launch_only=False)
    p_prev.set_defaults(func=_cmd_runbooks_preview)

    p_launch = rb_sub.add_parser("launch", help="Instantiate a runbook epic + bead DAG and start wave/team execution")
    _add_launch_flags(p_launch, allow_launch_only=True)
    p_launch.set_defaults(func=_cmd_runbooks_launch)

    p_from_epic = rb_sub.add_parser(
        "from-epic", help="Save a finished or existing epic and its bead DAG as a runbook template"
    )
    p_from_epic.add_argument("epic_id")
    p_from_epic.add_argument("slug")
    p_from_epic.add_argument("--name", default="")
    p_from_epic.add_argument("--team", default="")
    p_from_epic.add_argument("--description", default="")
    p_from_epic.add_argument("--gates", default="", help="Comma-separated gate names (e.g. review,lint,verify)")
    p_from_epic.add_argument("--exit-criteria", default="", help="Pipe-separated exit criteria")
    p_from_epic.add_argument("--dir", dest="target_dir", default=None)
    p_from_epic.add_argument("--local-only", action="store_true")
    p_from_epic.add_argument("--json", action="store_true")
    p_from_epic.set_defaults(func=_cmd_runbooks_from_epic)

    p_save = rb_sub.add_parser("save", help="Save a runbook YAML file to hub and local runbooks_dir")
    p_save.add_argument("slug")
    p_save.add_argument("--file", required=True)
    p_save.add_argument("--dir", dest="target_dir", default=None)
    p_save.add_argument("--local-only", action="store_true")
    p_save.add_argument("--json", action="store_true")
    p_save.set_defaults(func=_cmd_runbooks_save)

    p_sync = rb_sub.add_parser("sync", help="Sync custom runbooks from team-hub into local runbooks_dir")
    p_sync.add_argument("--json", action="store_true")
    p_sync.set_defaults(func=_cmd_runbooks_sync)

    p_del = rb_sub.add_parser("delete", help="Delete a custom runbook template")
    p_del.add_argument("slug")
    p_del.add_argument("--json", action="store_true")
    p_del.set_defaults(func=_cmd_runbooks_delete)


__all__ = ["register", "sync_runbooks"]

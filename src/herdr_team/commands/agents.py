"""Agent profile management commands (`agents list/show/save/export-roomodes/import-roomodes/sync/delete`)."""

from __future__ import annotations

import argparse
import json
from dataclasses import replace
from pathlib import Path
from typing import Any

from herdr_team.agents import (
    VALID_GROUPS,
    VALID_HARNESSES,
    VALID_KEEP_WORKTREE,
    FileParseError,
    agent_from_dict,
    agent_to_dict,
    agent_to_markdown,
    build_system_prompt,
    delete_agent,
    export_roomodes_yaml,
    list_agents,
    load_agent,
    parse_agent_markdown,
    parse_roomodes_yaml,
    save_agent,
    validate_agent_folder,
    validate_agent_slug,
)
from herdr_team.commands._common import (
    CliContext,
    CliError,
    _agent_search_dirs,
    _print_output,
    open_hub_client,
)
from herdr_team.commands._sync import (
    stage_write_files,
    staged_sync_directory,
    update_sync_manifest,
)
from herdr_team.config import TeamConfig
from herdr_team.hub_client import HubClient


def sync_agents(
    cfg: TeamConfig,
    hub_client: HubClient,
    *,
    dest_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Fetch agents from team-hub and stage-mirror managed <slug>.md files into local agents_dir."""
    target = Path(dest_dir if dest_dir is not None else cfg.agents_dir).expanduser()
    items = hub_client.list_agents()
    if not isinstance(items, list):
        raise CliError("Hub agents response must be a list")

    staged: list[tuple[str, str, str]] = []
    seen_slugs: set[str] = set()
    for idx, item in enumerate(items):
        if not isinstance(item, dict):
            raise CliError(f"Hub agent entry [{idx}] must be an object")
        slug = validate_agent_slug(str(item.get("slug") or ""))
        if slug in seen_slugs:
            raise ValueError(f"Duplicate hub agent slug '{slug}'")
        seen_slugs.add(slug)

        dest_path = target / f"{slug}.md"
        raw_md = item.get("markdown")
        if isinstance(raw_md, str) and raw_md.strip():
            profile = parse_agent_markdown(raw_md, source_path=dest_path)
            if profile.slug != slug:
                raise ValueError(f"Hub agent '{slug}' markdown has mismatched slug '{profile.slug}'")
            content = raw_md
        else:
            profile = agent_from_dict(item, source_path=str(dest_path))
            content = agent_to_markdown(profile)
        staged.append((slug, f"{slug}.md", content))

    removed = staged_sync_directory(
        target,
        staged,
        extensions=(".md",),
    )

    return {
        "synced": sorted(seen_slugs),
        "removed": sorted(removed),
        "agents_dir": str(target),
    }


def _cmd_agents_list(args: argparse.Namespace, ctx: CliContext) -> int:
    as_json = bool(getattr(args, "json", False))
    dirs = _agent_search_dirs(ctx.cfg, ctx.agent_dirs)
    profiles = list_agents(search_dirs=dirs)
    payload = [agent_to_dict(p) for p in profiles]
    _print_output(
        payload,
        as_json,
        lambda items: "\n".join(
            (
                f"{i['slug']}\t{i['harness']}/{i['model']}\t{i['role']}\t[{i['folder']}]"
                if i.get("folder")
                else f"{i['slug']}\t{i['harness']}/{i['model']}\t{i['role']}"
            )
            for i in items
        ),
    )
    return 0


def _cmd_agents_show(args: argparse.Namespace, ctx: CliContext) -> int:
    as_json = bool(getattr(args, "json", False))
    dirs = _agent_search_dirs(ctx.cfg, ctx.agent_dirs)
    profile = load_agent(args.slug, search_dirs=dirs)
    payload = agent_to_dict(profile)
    payload["system_prompt"] = build_system_prompt(profile)
    _print_output(payload, as_json)
    return 0


def _cmd_agents_save(args: argparse.Namespace, ctx: CliContext) -> int:
    as_json = bool(getattr(args, "json", False))
    if args.markdown is not None and args.file is not None:
        raise CliError(
            "Pass either --markdown or --file, not both",
            payload={"error": "conflicting_inputs"},
        )
    if args.markdown is not None:
        profile = parse_agent_markdown(args.markdown, source_path="<markdown>")
        if args.slug and args.slug.strip() != profile.slug:
            raise ValueError(f"Markdown slug '{profile.slug}' does not match --slug '{args.slug}'")
        if args.folder is not None:
            profile = replace(profile, folder=validate_agent_folder(args.folder))
    elif args.file is not None:
        src_file = Path(args.file).expanduser()
        if not src_file.is_file():
            raise FileNotFoundError(f"Agent file not found: {src_file}")
        try:
            raw_file = src_file.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            raise FileParseError(f"{src_file}: failed to read agent file: {exc}", path=src_file) from exc
        profile = parse_agent_markdown(
            raw_file,
            source_path=src_file,
        )
        if args.slug and args.slug.strip() != profile.slug:
            raise ValueError(f"File slug '{profile.slug}' does not match --slug '{args.slug}'")
        if args.folder is not None:
            profile = replace(profile, folder=validate_agent_folder(args.folder))
    else:
        raw_groups: list[Any] = []
        for g in args.groups:
            if g == "edit" and (args.edit_regex or args.edit_desc):
                opts: dict[str, Any] = {}
                if args.edit_regex:
                    opts["fileRegex"] = args.edit_regex
                if args.edit_desc:
                    opts["description"] = args.edit_desc
                raw_groups.append(["edit", opts])
            elif g not in raw_groups:
                raw_groups.append(g)
        if (args.edit_regex or args.edit_desc) and not any(
            entry == "edit" or (isinstance(entry, list) and entry[0] == "edit") for entry in raw_groups
        ):
            opts = {}
            if args.edit_regex:
                opts["fileRegex"] = args.edit_regex
            if args.edit_desc:
                opts["description"] = args.edit_desc
            raw_groups.append(["edit", opts])

        inline_data: dict[str, Any] = {
            "slug": args.slug,
            "name": args.name or args.slug,
            "harness": args.harness,
            "model": args.model,
            "role": args.role,
            "folder": args.folder if args.folder is not None else "",
            "thinking": args.thinking,
            "description": args.description,
            "when_to_use": args.when_to_use,
            "role_definition": args.role_definition,
            "body": args.body,
            "custom_instructions": args.custom_instructions,
            "groups": raw_groups,
            "default_machine": args.default_machine,
            "keep_worktree": args.keep_worktree,
            "max_hops": args.max_hops,
            "bypass_permissions": bool(args.bypass_permissions),
            "enforce_groups": bool(args.enforce_groups),
            "extra_args": list(args.extra_args),
        }
        profile = agent_from_dict(inline_data, source_path="<cli>")

    canonical_md = agent_to_markdown(profile)
    hub_res: dict[str, Any] | None = None
    if not args.local_only:
        with open_hub_client(ctx.cfg, ctx.hub_client) as save_hub:
            hub_res = save_hub.save_agent(profile.slug, markdown=canonical_md)

    dest_dir = Path(ctx.cfg.agents_dir).expanduser()
    out_path = save_agent(profile, dest_dir, raw_markdown=canonical_md)
    if args.local_only:
        update_sync_manifest(dest_dir, extensions=(".md",), remove=[f"{profile.slug}.md"])
    else:
        update_sync_manifest(dest_dir, extensions=(".md",), add=[f"{profile.slug}.md"])
    save_payload: dict[str, Any] = {
        "saved": str(out_path),
        "agent": agent_to_dict(profile),
        "hub_synced": not args.local_only,
    }
    if hub_res is not None:
        save_payload["hub"] = hub_res
    _print_output(
        save_payload,
        as_json,
        lambda r: (
            f"Saved agent {r['agent']['slug']} to {r['saved']}"
            + (" (synced to hub)" if r.get("hub_synced") else " (local only)")
        ),
    )
    return 0


def _cmd_agents_export_roomodes(args: argparse.Namespace, ctx: CliContext) -> int:
    dirs = _agent_search_dirs(ctx.cfg, ctx.agent_dirs)
    profiles = list_agents(search_dirs=dirs)
    rendered = export_roomodes_yaml(profiles)
    if args.output:
        out = Path(args.output).expanduser()
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(rendered, encoding="utf-8")
        print(str(out))
    else:
        print(rendered, end="")
    return 0


def _cmd_agents_import_roomodes(args: argparse.Namespace, ctx: CliContext) -> int:
    src = Path(args.path).expanduser()
    if not src.is_file():
        raise FileNotFoundError(f"Roomodes file not found: {src}")
    try:
        raw_text = src.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise FileParseError(f"{src}: failed to read roomodes file: {exc}", path=src) from exc
    profiles = parse_roomodes_yaml(
        raw_text,
        default_harness=args.harness,
        default_model=args.model,
        source_path=src,
    )
    dest_dir = Path(args.dest or ctx.cfg.agents_dir).expanduser()
    staged_files = [(f"{p.slug}.md", agent_to_markdown(p)) for p in profiles]
    written = stage_write_files(dest_dir, staged_files)
    update_sync_manifest(
        dest_dir,
        extensions=(".md",),
        remove=[f"{p.slug}.md" for p in profiles],
    )
    print(json.dumps({"imported": len(written), "files": written}, indent=2))
    return 0


def _cmd_agents_sync(args: argparse.Namespace, ctx: CliContext) -> int:
    as_json = bool(getattr(args, "json", False))
    with open_hub_client(ctx.cfg, ctx.hub_client) as eff_hub:
        res = sync_agents(ctx.cfg, eff_hub)
        _print_output(res, as_json)
        return 0


def _cmd_agents_delete(args: argparse.Namespace, ctx: CliContext) -> int:
    as_json = bool(getattr(args, "json", False))
    clean_slug = validate_agent_slug(args.slug)
    with open_hub_client(ctx.cfg, ctx.hub_client) as eff_hub:
        hub_res = eff_hub.delete_agent(clean_slug)
        local_deleted = delete_agent(clean_slug, ctx.cfg.agents_dir)
        update_sync_manifest(ctx.cfg.agents_dir, extensions=(".md",), remove=[f"{clean_slug}.md"])
        _print_output(
            {
                "deleted": True,
                "slug": clean_slug,
                "local_deleted": local_deleted,
                "hub": hub_res,
            },
            as_json,
        )
        return 0


def register(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    p_agents = subparsers.add_parser("agents", help="Inspect and convert agent definitions")
    agents_sub = p_agents.add_subparsers(dest="agents_command", required=True)

    p_al = agents_sub.add_parser("list", help="List available agent profiles")
    p_al.add_argument("--json", action="store_true")
    p_al.set_defaults(func=_cmd_agents_list)

    p_as = agents_sub.add_parser("show", help="Show an agent profile and rendered prompt")
    p_as.add_argument("slug")
    p_as.add_argument("--json", action="store_true")
    p_as.set_defaults(func=_cmd_agents_show)

    p_asave = agents_sub.add_parser("save", help="Validate, sync to hub, and save an agent profile")
    p_asave.add_argument("--markdown", default=None)
    p_asave.add_argument("--file", default=None)
    p_asave.add_argument("--slug", default=None)
    p_asave.add_argument("--name", default=None)
    p_asave.add_argument("--harness", choices=sorted(VALID_HARNESSES), default=None)
    p_asave.add_argument("--model", default=None)
    p_asave.add_argument("--role", default=None)
    p_asave.add_argument("--folder", default=None)
    p_asave.add_argument("--thinking", default="")
    p_asave.add_argument("--default-machine", default=None)
    p_asave.add_argument("--keep-worktree", choices=sorted(VALID_KEEP_WORKTREE), default="on_dirty")
    p_asave.add_argument("--max-hops", type=int, default=20)
    p_asave.add_argument("--bypass-permissions", action=argparse.BooleanOptionalAction, default=False)
    p_asave.add_argument("--enforce-groups", action=argparse.BooleanOptionalAction, default=False)
    p_asave.add_argument("--description", default="")
    p_asave.add_argument("--when-to-use", default="")
    p_asave.add_argument("--role-definition", default="")
    p_asave.add_argument("--body", default="")
    p_asave.add_argument("--custom-instructions", default="")
    p_asave.add_argument("--group", action="append", dest="groups", choices=sorted(VALID_GROUPS), default=[])
    p_asave.add_argument("--edit-regex", default="")
    p_asave.add_argument("--edit-desc", default="")
    p_asave.add_argument("--extra-arg", action="append", dest="extra_args", default=[])
    p_asave.add_argument("--local-only", action="store_true")
    p_asave.add_argument("--json", action="store_true")
    p_asave.set_defaults(func=_cmd_agents_save)

    p_aexp = agents_sub.add_parser("export-roomodes", help="Export agents to Roo Code .roomodes YAML")
    p_aexp.add_argument("--output", default=None)
    p_aexp.set_defaults(func=_cmd_agents_export_roomodes)

    p_aimp = agents_sub.add_parser("import-roomodes", help="Import Roo Code .roomodes YAML/JSON to agents/*.md")
    p_aimp.add_argument("path")
    p_aimp.add_argument("--dest", default=None)
    p_aimp.add_argument("--harness", choices=["claude", "codex", "pi", "agy"], default="claude")
    p_aimp.add_argument("--model", default="sonnet")
    p_aimp.set_defaults(func=_cmd_agents_import_roomodes)

    p_async = agents_sub.add_parser("sync", help="Sync agent profiles from team-hub into local agents_dir")
    p_async.add_argument("--json", action="store_true")
    p_async.set_defaults(func=_cmd_agents_sync)

    p_adel = agents_sub.add_parser("delete", help="Delete an agent profile on team-hub and locally")
    p_adel.add_argument("slug")
    p_adel.add_argument("--json", action="store_true")
    p_adel.set_defaults(func=_cmd_agents_delete)

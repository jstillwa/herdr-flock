"""Pure-domain GitHub update checker, ETag cache, and version-status evaluator."""

from __future__ import annotations

import functools
import json
import logging
import re
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlparse

import httpx

from herdr_team import __version__
from herdr_team._config_upgrade import DEFAULT_UPGRADE_REPO, validate_github_repo_slug
from herdr_team._install_meta import compare_versions
from herdr_team.core.atomic_io import atomic_write_text
from herdr_team.core.time import parse_iso, utc_iso

logger = logging.getLogger(__name__)

HttpGetFn = Callable[[str, dict[str, str]], tuple[int, dict[str, str], str]]

GITHUB_API_HOSTS: frozenset[str] = frozenset({"api.github.com", "raw.githubusercontent.com"})
GITHUB_ARCHIVE_HOSTS: frozenset[str] = frozenset(
    {
        "github.com",
        "codeload.github.com",
        "objects.githubusercontent.com",
        "release-assets.githubusercontent.com",
    }
)

_HTTP_TIMEOUT_SEC = 10.0
_MAX_API_BYTES = 1_048_576
_MAX_REDIRECTS = 5
_ERROR_BACKOFF_SEC = 300.0
_MAX_RELEASE_BODY_CHARS = 8192
_MAX_CHANGELOG_CHARS = 8192
_SAFE_REF_RE: re.Pattern[str] = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_GIT_SHA_RE: re.Pattern[str] = re.compile(r"^[0-9a-fA-F]{7,40}$")
_UNRELEASED_HEADING_RE: re.Pattern[str] = re.compile(r"^##\s+\[?Unreleased\]?\b.*$", re.IGNORECASE | re.MULTILINE)
_NEXT_SECTION_RE: re.Pattern[str] = re.compile(r"^##\s+", re.MULTILINE)


def empty_updates_payload(repo: str = DEFAULT_UPGRADE_REPO) -> dict[str, Any]:
    """Return a canonical empty updates cache structure."""
    return {
        "repo": repo,
        "checked_at": "",
        "releases_etag": "",
        "main_etag": "",
        "releases": [],
        "main": {},
        "unreleased_changelog": "",
        "last_error": "",
    }


def _header_ci(headers: Mapping[str, str], key: str) -> str:
    target = key.lower()
    for k, v in headers.items():
        if k.lower() == target:
            return str(v).strip()
    return ""


def _is_safe_ref(raw: str) -> bool:
    return bool(_SAFE_REF_RE.fullmatch(raw)) and ".." not in raw


def _validate_https_host_url(url: str, allowed_hosts: frozenset[str] | set[str]) -> str:
    cleaned = str(url or "").strip()
    parsed = urlparse(cleaned)
    host = (parsed.hostname or "").lower()
    if parsed.scheme != "https" or not host or host not in allowed_hosts:
        raise ValueError(f"Disallowed HTTPS host or scheme in URL: {cleaned!r}")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError(f"Userinfo is not allowed in URL: {cleaned!r}")
    return cleaned


def safe_https_get(
    url: str,
    *,
    allowed_hosts: frozenset[str] | set[str],
    headers: Mapping[str, str] | None = None,
    timeout: float = _HTTP_TIMEOUT_SEC,
    max_bytes: int = _MAX_API_BYTES,
) -> tuple[int, dict[str, str], bytes]:
    """Perform an HTTPS GET validating scheme and hostname on every redirect hop and capping bytes."""
    cur_url = _validate_https_host_url(url, allowed_hosts)
    req_headers = dict(headers or {})
    with httpx.Client(timeout=timeout, follow_redirects=False) as client:
        for hop in range(_MAX_REDIRECTS + 1):
            cur_url = _validate_https_host_url(cur_url, allowed_hosts)
            prev_host = (urlparse(cur_url).hostname or "").lower()
            with client.stream("GET", cur_url, headers=req_headers) as resp:
                if resp.status_code in (301, 302, 303, 307, 308):
                    if hop >= _MAX_REDIRECTS:
                        raise ValueError(f"Too many redirects fetching {url!r}")
                    loc = resp.headers.get("location", "").strip()
                    if not loc:
                        raise ValueError(f"Redirect response missing Location header for {cur_url!r}")
                    next_url = _validate_https_host_url(urljoin(cur_url, loc), allowed_hosts)
                    if (urlparse(next_url).hostname or "").lower() != prev_host:
                        req_headers = {k: v for k, v in req_headers.items() if k.lower() != "if-none-match"}
                    cur_url = next_url
                    continue
                chunks: list[bytes] = []
                total = 0
                for chunk in resp.iter_bytes():
                    total += len(chunk)
                    if total > max_bytes:
                        raise ValueError(f"Response from {cur_url!r} exceeded {max_bytes} bytes")
                    chunks.append(chunk)
                return resp.status_code, dict(resp.headers), b"".join(chunks)
    raise ValueError(f"Too many redirects fetching {url!r}")


def validate_sha256sums_url(url: str, repo: str) -> str:
    """Validate a GitHub Release ``SHA256SUMS.txt`` URL for ``repo``; return ``""`` if invalid."""
    clean_repo = validate_github_repo_slug(repo)
    if not isinstance(url, str):
        return ""
    cleaned = url.strip()
    if not cleaned:
        return ""
    lowered = cleaned.lower()
    if "\\" in cleaned or "%2e" in lowered or "%2f" in lowered:
        return ""
    parsed = urlparse(cleaned)
    if (
        parsed.scheme != "https"
        or (parsed.hostname or "").lower() != "github.com"
        or parsed.port is not None
        or parsed.username is not None
        or parsed.password is not None
        or parsed.params
        or parsed.query
        or parsed.fragment
    ):
        return ""
    owner, name = clean_repo.split("/", 1)
    parts = parsed.path.split("/")
    if len(parts) != 7 or parts[0] != "" or parts[1] != owner or parts[2] != name:
        return ""
    if parts[3] != "releases" or parts[4] != "download" or parts[6] != "SHA256SUMS.txt":
        return ""
    if not _is_safe_ref(parts[5]):
        return ""
    return cleaned


def _validate_repo_html_url(url: str, repo: str) -> str:
    cleaned = str(url or "").strip()
    if not cleaned or "\\" in cleaned or ".." in cleaned:
        return ""
    parsed = urlparse(cleaned)
    if (
        parsed.scheme != "https"
        or (parsed.hostname or "").lower() != "github.com"
        or parsed.username is not None
        or parsed.password is not None
        or not parsed.path.startswith(f"/{repo}/")
    ):
        return ""
    return cleaned


def _validate_repo_tarball_url(url: str, repo: str) -> str:
    cleaned = str(url or "").strip()
    if not cleaned or "\\" in cleaned or ".." in cleaned:
        return ""
    parsed = urlparse(cleaned)
    host = (parsed.hostname or "").lower()
    if parsed.scheme != "https" or parsed.username is not None or parsed.password is not None:
        return ""
    if host == "github.com" and parsed.path.startswith(f"/{repo}/"):
        return cleaned
    if host == "api.github.com" and parsed.path.startswith(f"/repos/{repo}/tarball/"):
        return cleaned
    return ""


def _default_http_get(url: str, headers: dict[str, str]) -> tuple[int, dict[str, str], str]:
    status, resp_headers, raw = safe_https_get(
        url,
        allowed_hosts=GITHUB_API_HOSTS,
        headers=headers,
        timeout=_HTTP_TIMEOUT_SEC,
        max_bytes=_MAX_API_BYTES,
    )
    return status, resp_headers, raw.decode("utf-8", errors="replace")


def load_updates_cache(cache_path: Path | str, repo: str) -> dict[str, Any]:
    """Load a persisted updates cache JSON file for ``repo``, returning an empty payload if missing or corrupt."""
    dest = Path(cache_path)
    base = empty_updates_payload(repo)
    if not dest.is_file():
        return base
    try:
        raw = json.loads(dest.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return base
    if not isinstance(raw, dict) or raw.get("repo") != repo:
        return base
    out = dict(base)
    out["checked_at"] = str(raw.get("checked_at") or "")
    out["releases_etag"] = str(raw.get("releases_etag") or "")
    out["main_etag"] = str(raw.get("main_etag") or "")
    out["releases"] = list(raw["releases"]) if isinstance(raw.get("releases"), list) else []
    out["main"] = dict(raw["main"]) if isinstance(raw.get("main"), dict) else {}
    out["unreleased_changelog"] = str(raw.get("unreleased_changelog") or "")
    out["last_error"] = str(raw.get("last_error") or "")
    if isinstance(raw.get("error_checked_at"), str) and raw["error_checked_at"]:
        out["error_checked_at"] = raw["error_checked_at"]
    return out


def _cache_is_fresh(cached: Mapping[str, Any], *, now: float, interval_hours: int) -> bool:
    last_error = str(cached.get("last_error") or "").strip()
    if last_error:
        err_ts = str(cached.get("error_checked_at") or "").strip()
        if not err_ts:
            return False
        try:
            err_age = now - parse_iso(err_ts).timestamp()
        except ValueError:
            return False
        return 0.0 <= err_age < _ERROR_BACKOFF_SEC
    checked_at = str(cached.get("checked_at") or "").strip()
    if not checked_at:
        return False
    try:
        age = now - parse_iso(checked_at).timestamp()
    except ValueError:
        return False
    return 0.0 <= age < max(1, interval_hours) * 3600.0


def _compare_release_entries(a: Mapping[str, Any], b: Mapping[str, Any]) -> int:
    ver_cmp = compare_versions(str(b.get("tag_name") or ""), str(a.get("tag_name") or ""))
    if ver_cmp != 0:
        return ver_cmp
    pub_a = str(a.get("published_at") or "")
    pub_b = str(b.get("published_at") or "")
    return (pub_b > pub_a) - (pub_b < pub_a)


def _normalize_releases(raw_body: str, repo: str) -> list[dict[str, Any]]:
    parsed = json.loads(raw_body)
    if not isinstance(parsed, list):
        raise ValueError("GitHub releases response is not a JSON array")
    cleaned: list[dict[str, Any]] = []
    for item in parsed:
        if not isinstance(item, dict) or item.get("draft") or item.get("prerelease"):
            continue
        tag_name = str(item.get("tag_name") or "").strip()
        if not _is_safe_ref(tag_name):
            continue
        body = str(item.get("body") or "")
        if len(body) > _MAX_RELEASE_BODY_CHARS:
            body = body[:_MAX_RELEASE_BODY_CHARS].rstrip() + "\n..."
        sha256sums_url = ""
        assets = item.get("assets")
        if isinstance(assets, list):
            sums_assets = [
                asset
                for asset in assets
                if isinstance(asset, dict) and str(asset.get("name") or "").strip() == "SHA256SUMS.txt"
            ]
            if len(sums_assets) > 1:
                raise ValueError(f"Multiple SHA256SUMS.txt assets found for release {tag_name}")
            if sums_assets:
                raw_sums_url = str(sums_assets[0].get("browser_download_url") or "").strip()
                sha256sums_url = validate_sha256sums_url(raw_sums_url, repo)
                if not sha256sums_url:
                    raise ValueError(f"Invalid SHA256SUMS.txt URL for release {tag_name}: {raw_sums_url!r}")
        raw_tarball = str(
            item.get("tarball_url") or f"https://github.com/{repo}/archive/refs/tags/{tag_name}.tar.gz"
        ).strip()
        cleaned.append(
            {
                "tag_name": tag_name,
                "version": tag_name.lstrip("v"),
                "name": str(item.get("name") or tag_name).strip(),
                "published_at": str(item.get("published_at") or "").strip(),
                "html_url": _validate_repo_html_url(str(item.get("html_url") or ""), repo),
                "tarball_url": _validate_repo_tarball_url(raw_tarball, repo),
                "body": body,
                "sha256sums_url": sha256sums_url,
            }
        )
    cleaned.sort(key=functools.cmp_to_key(_compare_release_entries))
    return cleaned


def _normalize_commit_entry(item: Mapping[str, Any]) -> dict[str, str] | None:
    sha = str(item.get("sha") or "").strip()
    if not _GIT_SHA_RE.fullmatch(sha):
        return None
    commit_obj = item.get("commit") if isinstance(item.get("commit"), Mapping) else {}
    author_obj = commit_obj.get("author") if isinstance(commit_obj.get("author"), Mapping) else {}
    raw_msg = str(commit_obj.get("message") or "")
    subject = raw_msg.splitlines()[0].strip() if raw_msg else ""
    return {
        "sha": sha,
        "short_sha": sha[:7],
        "message": subject,
        "author": str(author_obj.get("name") or "").strip(),
        "date": str(author_obj.get("date") or "").strip(),
    }


def _extract_unreleased_changelog(markdown: str) -> str:
    match = _UNRELEASED_HEADING_RE.search(markdown)
    if match is None:
        return ""
    rest = markdown[match.end() :]
    next_sec = _NEXT_SECTION_RE.search(rest)
    section = rest[: next_sec.start()] if next_sec is not None else rest
    cleaned = section.strip()
    if len(cleaned) > _MAX_CHANGELOG_CHARS:
        cleaned = cleaned[:_MAX_CHANGELOG_CHARS].rstrip() + "\n..."
    return cleaned


def _fetch_releases(
    repo: str,
    base_headers: dict[str, str],
    existing: dict[str, Any],
    getter: HttpGetFn,
) -> tuple[list[dict[str, Any]], str, str]:
    headers = dict(base_headers)
    prev_etag = str(existing.get("releases_etag") or "")
    if prev_etag:
        headers["If-None-Match"] = prev_etag
    url = f"https://api.github.com/repos/{repo}/releases?per_page=10"
    try:
        status, resp_headers, body = getter(url, headers)
    except (OSError, httpx.HTTPError, ValueError) as exc:
        return list(existing.get("releases") or []), prev_etag, f"releases fetch failed: {exc}"
    if status == 304:
        return list(existing.get("releases") or []), _header_ci(resp_headers, "ETag") or prev_etag, ""
    if status == 200:
        try:
            releases = _normalize_releases(body, repo)
        except ValueError as exc:
            return list(existing.get("releases") or []), prev_etag, f"releases parse failed: {exc}"
        return releases, _header_ci(resp_headers, "ETag") or prev_etag, ""
    return list(existing.get("releases") or []), prev_etag, f"releases HTTP {status}"


def _fetch_main_head(
    repo: str,
    base_headers: dict[str, str],
    existing: dict[str, Any],
    getter: HttpGetFn,
) -> tuple[dict[str, Any], str, bool, bool, str]:
    prev_main = dict(existing.get("main") or {})
    prev_etag = str(existing.get("main_etag") or "")
    headers = dict(base_headers)
    if prev_etag:
        headers["If-None-Match"] = prev_etag
    url = f"https://api.github.com/repos/{repo}/commits/main"
    try:
        status, resp_headers, body = getter(url, headers)
    except (OSError, httpx.HTTPError, ValueError) as exc:
        return prev_main, prev_etag, False, False, f"main commit fetch failed: {exc}"
    if status == 304:
        return prev_main, _header_ci(resp_headers, "ETag") or prev_etag, False, True, ""
    if status == 200:
        try:
            parsed = json.loads(body)
            if not isinstance(parsed, dict):
                raise ValueError("main commit response is not a JSON object")
            entry = _normalize_commit_entry(parsed)
            if entry is None:
                raise ValueError("main commit response missing valid sha")
        except ValueError as exc:
            return prev_main, prev_etag, False, False, f"main commit parse failed: {exc}"
        changed = entry["sha"] != str(prev_main.get("sha") or "")
        raw_html = str(parsed.get("html_url") or f"https://github.com/{repo}/commit/{entry['sha']}").strip()
        main_obj: dict[str, Any] = {
            "sha": entry["sha"],
            "short_sha": entry["short_sha"],
            "message": entry["message"],
            "date": entry["date"],
            "html_url": _validate_repo_html_url(raw_html, repo),
            "commits": list(prev_main.get("commits") or []),
        }
        return main_obj, _header_ci(resp_headers, "ETag") or prev_etag, changed, False, ""
    return prev_main, prev_etag, False, False, f"main commit HTTP {status}"


def _fetch_main_details(
    repo: str,
    base_headers: dict[str, str],
    main_obj: dict[str, Any],
    prev_unreleased: str,
    getter: HttpGetFn,
) -> tuple[dict[str, Any], str]:
    commits = list(main_obj.get("commits") or [])
    try:
        status, _, body = getter(
            f"https://api.github.com/repos/{repo}/commits?sha=main&per_page=20", dict(base_headers)
        )
        if status == 200:
            parsed = json.loads(body)
            if isinstance(parsed, list):
                normalized = [
                    c for item in parsed if isinstance(item, Mapping) and (c := _normalize_commit_entry(item))
                ]
                if normalized:
                    commits = normalized
    except (OSError, httpx.HTTPError, ValueError) as exc:
        logger.debug("Optional main commit list fetch failed for %s: %s", repo, exc)

    unreleased = prev_unreleased
    try:
        c_status, _, c_body = getter(
            f"https://raw.githubusercontent.com/{repo}/main/CHANGELOG.md",
            {"User-Agent": base_headers["User-Agent"]},
        )
        if c_status == 200:
            unreleased = _extract_unreleased_changelog(c_body)
    except (OSError, httpx.HTTPError, ValueError) as exc:
        logger.debug("Optional CHANGELOG.md fetch failed for %s: %s", repo, exc)

    updated_main = dict(main_obj)
    updated_main["commits"] = commits
    return updated_main, unreleased


def fetch_github_updates(
    *,
    repo: str,
    cache_path: Path | str,
    force: bool = False,
    interval_hours: int = 6,
    http_get: HttpGetFn | None = None,
    now_ts: float | None = None,
    persist_cache: bool = True,
) -> dict[str, Any]:
    """Fetch and cache GitHub releases and ``main`` commit metadata using conditional ETags."""
    clean_repo = validate_github_repo_slug(repo)
    dest = Path(cache_path)
    now = float(time.time() if now_ts is None else now_ts)
    existing = load_updates_cache(dest, clean_repo)

    if not force and _cache_is_fresh(existing, now=now, interval_hours=interval_hours):
        return existing

    getter = http_get or _default_http_get
    base_headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": f"herdr-flock/{__version__}",
    }

    releases, releases_etag, rel_err = _fetch_releases(clean_repo, base_headers, existing, getter)
    main_obj, main_etag, main_changed, main_not_modified, main_err = _fetch_main_head(
        clean_repo,
        base_headers,
        existing,
        getter,
    )

    unreleased = str(existing.get("unreleased_changelog") or "")
    if not main_err and not main_not_modified and (main_changed or force or not main_obj.get("commits")):
        main_obj, unreleased = _fetch_main_details(clean_repo, base_headers, main_obj, unreleased, getter)

    errors = [err for err in (rel_err, main_err) if err]
    checked_at = str(existing.get("checked_at") or "") if errors else utc_iso(now)

    payload: dict[str, Any] = {
        "repo": clean_repo,
        "checked_at": checked_at,
        "releases_etag": releases_etag,
        "main_etag": main_etag,
        "releases": releases,
        "main": main_obj,
        "unreleased_changelog": unreleased,
        "last_error": "; ".join(errors),
    }
    if errors:
        payload["error_checked_at"] = utc_iso(now)
    if persist_cache:
        atomic_write_text(dest, json.dumps(payload, indent=2) + "\n", mode=0o600)
    return payload


def _sha_matches(installed_sha: str, target_sha: str) -> bool:
    a = installed_sha.strip().lower()
    b = target_sha.strip().lower()
    if not a or not b:
        return False
    if a == b:
        return True
    if len(a) >= 7 and b.startswith(a):
        return True
    return len(b) >= 7 and a.startswith(b)


def _empty_status(channel: str, unreleased: str) -> dict[str, Any]:
    return {
        "channel": channel,
        "update_available": False,
        "target_id": "",
        "target_label": "",
        "client_behind": False,
        "mod_behind": False,
        "cli_behind": False,
        "hub_behind": False,
        "skew_only": False,
        "skipped": False,
        "changelog": [],
        "unreleased_changelog": unreleased,
    }


def _evaluate_releases_channel(
    cached: Mapping[str, Any],
    cli: Mapping[str, Any],
    mod: Mapping[str, Any],
    hub: Mapping[str, Any],
    skipped_norm: str,
) -> dict[str, Any]:
    releases = [
        dict(r)
        for r in (cached.get("releases") or [])
        if isinstance(r, Mapping) and str(r.get("tag_name") or "").strip()
    ]
    unreleased = str(cached.get("unreleased_changelog") or "")
    if not releases:
        return _empty_status("releases", unreleased)

    latest = releases[0]
    target_id = str(latest["tag_name"]).strip()
    target_label = str(latest.get("name") or target_id).strip()

    cli_ver = str(cli.get("version") or "").strip()
    mod_installed = bool(mod.get("installed", True)) if mod else False
    mod_ver = str(mod.get("version") or "").strip() if mod_installed else ""
    hub_ver = str(hub.get("version") or "").strip()

    cli_behind = bool(cli_ver) and compare_versions(cli_ver, target_id) < 0
    mod_behind = bool(mod_ver) and compare_versions(mod_ver, target_id) < 0
    client_behind = cli_behind or mod_behind
    hub_behind = bool(hub_ver) and compare_versions(hub_ver, target_id) < 0
    update_available = client_behind or hub_behind
    skew_only = bool(hub_ver) and (client_behind != hub_behind)
    skipped = bool(target_id and skipped_norm and skipped_norm == target_id)

    known_versions = [v for v in (cli_ver, mod_ver, hub_ver) if v]
    if known_versions:
        oldest = known_versions[0]
        for ver in known_versions[1:]:
            if compare_versions(ver, oldest) < 0:
                oldest = ver
        changelog = [r for r in releases if compare_versions(oldest, str(r["tag_name"])) < 0]
    else:
        changelog = [latest]

    return {
        "channel": "releases",
        "update_available": update_available,
        "target_id": target_id,
        "target_label": target_label,
        "client_behind": client_behind,
        "mod_behind": mod_behind,
        "cli_behind": cli_behind,
        "hub_behind": hub_behind,
        "skew_only": skew_only,
        "skipped": skipped,
        "changelog": changelog,
        "unreleased_changelog": unreleased,
    }


def _evaluate_main_channel(
    cached: Mapping[str, Any],
    cli: Mapping[str, Any],
    mod: Mapping[str, Any],
    hub: Mapping[str, Any],
    skipped_norm: str,
) -> dict[str, Any]:
    main_info = cached.get("main") if isinstance(cached.get("main"), Mapping) else {}
    head_sha = str(main_info.get("sha") or "").strip()
    short_sha = str(main_info.get("short_sha") or head_sha[:7]).strip()
    unreleased = str(cached.get("unreleased_changelog") or "")
    if not head_sha:
        return _empty_status("main", unreleased)

    cli_sha = str(cli.get("git_sha") or "").strip()
    cli_known = bool(cli_sha or str(cli.get("version") or "").strip())
    mod_installed = bool(mod.get("installed", True)) if mod else False
    mod_sha = str(mod.get("git_sha") or "").strip() if mod_installed else ""
    mod_known = mod_installed and bool(mod_sha or str(mod.get("version") or "").strip())
    hub_sha = str(hub.get("git_sha") or "").strip()
    hub_known = bool(hub_sha or str(hub.get("version") or "").strip())

    cli_behind = cli_known and not _sha_matches(cli_sha, head_sha)
    mod_behind = mod_known and not _sha_matches(mod_sha, head_sha)
    client_behind = cli_behind or mod_behind
    hub_behind = hub_known and not _sha_matches(hub_sha, head_sha)
    update_available = client_behind or hub_behind
    skew_only = hub_known and (client_behind != hub_behind)
    skipped = bool(skipped_norm and (_sha_matches(skipped_norm, head_sha) or skipped_norm == short_sha))

    raw_commits = [
        {
            "sha": str(c.get("sha") or "").strip(),
            "short_sha": str(c.get("short_sha") or str(c.get("sha") or "")[:7]).strip(),
            "message": str(c.get("message") or "").strip(),
            "author": str(c.get("author") or "").strip(),
            "date": str(c.get("date") or "").strip(),
        }
        for c in (main_info.get("commits") or [])
        if isinstance(c, Mapping) and str(c.get("sha") or "").strip()
    ]

    installed_shas = [sha for known, sha in ((cli_known, cli_sha), (mod_known, mod_sha), (hub_known, hub_sha)) if known]
    if not raw_commits or not update_available:
        changelog: list[dict[str, str]] = []
    else:
        matched_indices: list[int] = []
        any_missing = False
        for sha in installed_shas:
            if not sha:
                any_missing = True
                continue
            found_idx = next((idx for idx, c in enumerate(raw_commits) if _sha_matches(sha, c["sha"])), None)
            if found_idx is None:
                any_missing = True
            else:
                matched_indices.append(found_idx)
        changelog = raw_commits if any_missing or not matched_indices else raw_commits[: max(matched_indices)]

    return {
        "channel": "main",
        "update_available": update_available,
        "target_id": short_sha,
        "target_label": f"main ({short_sha})",
        "client_behind": client_behind,
        "mod_behind": mod_behind,
        "cli_behind": cli_behind,
        "hub_behind": hub_behind,
        "skew_only": skew_only,
        "skipped": skipped,
        "changelog": changelog,
        "unreleased_changelog": unreleased,
    }


def evaluate_update_status(
    *,
    cached: Mapping[str, Any],
    channel: str,
    cli_info: Mapping[str, Any] | None = None,
    mod_info: Mapping[str, Any] | None = None,
    hub_info: Mapping[str, Any] | None = None,
    skipped_id: str = "",
) -> dict[str, Any]:
    """Evaluate client/hub update availability and build the changelog for ``channel``."""
    eff_channel = "main" if str(channel or "").strip().lower() == "main" else "releases"
    cli = cli_info or {}
    mod = mod_info or {}
    hub = hub_info or {}
    skipped_norm = str(skipped_id or "").strip()
    if eff_channel == "main":
        return _evaluate_main_channel(cached, cli, mod, hub, skipped_norm)
    return _evaluate_releases_channel(cached, cli, mod, hub, skipped_norm)


__all__ = [
    "GITHUB_API_HOSTS",
    "GITHUB_ARCHIVE_HOSTS",
    "empty_updates_payload",
    "evaluate_update_status",
    "fetch_github_updates",
    "load_updates_cache",
    "safe_https_get",
    "validate_sha256sums_url",
]

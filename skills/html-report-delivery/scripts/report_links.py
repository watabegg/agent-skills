#!/usr/bin/env python3
"""Return a report's canonical path and an existing private Tailscale Serve URL."""
import argparse
import html
import json
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
from urllib.parse import quote


def probe(args):
    try:
        result = subprocess.run(args, capture_output=True, text=True, timeout=5)
        if result.returncode:
            return None, f"{' '.join(args[:3])}: exit {result.returncode}"
        data = json.loads(result.stdout)
        if not isinstance(data, dict):
            return None, "Tailscale returned an unexpected JSON value"
        return data, None
    except (OSError, subprocess.TimeoutExpired, ValueError) as exc:
        return None, f"Tailscale status unavailable ({type(exc).__name__})"


def serve_url(path, status, serve):
    """Match actual file/directory handlers; never infer an unconfigured mount."""
    if status.get("BackendState") != "Running":
        return None, "Tailscale is not Running"
    candidates = []
    public = serve.get("AllowFunnel", {})
    for listener, web in serve.get("Web", {}).items():
        host, separator, port = listener.rpartition(":")
        if not separator or not port.isdigit() or not host or any(c in host for c in '/?#@'):
            continue
        if public.get(listener):
            continue
        if not serve.get("TCP", {}).get(port, {}).get("HTTPS"):
            continue
        authority = host if port == "443" else listener
        for mount, handler in web.get("Handlers", {}).items():
            target = handler.get("Path")
            if not target or not mount.startswith("/"):
                continue
            root = Path(target).resolve()
            if root.is_file():
                if path != root:
                    continue
                route = mount
            elif root.is_dir():
                try:
                    relative = path.relative_to(root)
                except ValueError:
                    continue
                # Serve redirects explicit index.html requests relative to the
                # mount, so link to its containing directory instead.
                if relative.name == "index.html":
                    parent = relative.parent.as_posix()
                    suffix = "" if parent == "." else parent + "/"
                    route = mount.rstrip("/") + "/" + suffix
                    candidates.append((len(root.parts), "https://" + authority + quote(route, safe="/")))
                    continue
                route = mount.rstrip("/") + "/" + relative.as_posix()
            else:
                continue
            candidates.append((len(root.parts), "https://" + authority + quote(route, safe="/")))
    if candidates:
        return max(candidates)[1], None
    return None, "No private HTTPS Serve file/directory handler maps this report"


def bundle_ignore(directory, names):
    ignored = []
    for name in names:
        if name == ".git" or name == ".env" or name.startswith(".env."):
            ignored.append(name)
        elif (Path(directory) / name).is_symlink():
            raise ValueError("Bundle contains a symlink; prepare a self-contained report bundle first")
    return ignored


def stage_bundle(source, root, reports):
    root = root.expanduser().resolve(strict=True)
    reports = reports.expanduser().resolve()
    if not root.is_dir() or root == Path(root.anchor) or root == Path.home().resolve() or (root / ".git").exists():
        raise ValueError("--bundle-root must be a dedicated report directory, not a repository or home")
    relative = source.relative_to(root)
    if any(part == ".env" or part.startswith(".env.") for part in relative.parts):
        raise ValueError("Environment files are not report artifacts")
    if reports == root or root in reports.parents:
        raise ValueError("Reports destination must not be inside the source bundle")
    reports.mkdir(parents=True, exist_ok=True)
    bundles = reports / "bundles"
    if root == bundles or root in bundles.parents:
        raise ValueError("Snapshot destination must not be inside the source bundle")
    bundles.mkdir(exist_ok=True)
    for _ in range(10):
        short_id = "r-" + secrets.token_hex(3)
        destination = bundles / short_id
        alias = reports / (short_id + ".html")
        if alias.exists() or alias.is_symlink():
            continue
        try:
            destination.mkdir()
        except FileExistsError:
            continue
        break
    else:
        raise ValueError("Could not allocate a short report path")
    try:
        shutil.copytree(root, destination, dirs_exist_ok=True, ignore=bundle_ignore)
        target_path = Path("bundles") / short_id / relative
        target = target_path.parent.as_posix() + "/" if relative.name == "index.html" else target_path.as_posix()
        target = quote(target, safe="/")
        escaped = html.escape(target, quote=True)
        with alias.open("x", encoding="utf-8") as file:
            file.write('<!doctype html><meta charset="utf-8">'
                       f'<meta http-equiv="refresh" content="0;url={escaped}">'
                       f'<a href="{escaped}">Open report</a>\n')
    except BaseException:
        shutil.rmtree(destination)
        raise
    return alias


def describe(source, served, status, serve, error=None):
    url, reason = (None, error) if error else serve_url(served, status, serve)
    lines = []
    if url:
        lines.append(f"[レポートを開く]({url})")
    lines.extend(["ローカルフルパス：", str(source)])
    if served != source:
        lines.extend(["閲覧用コピー：", str(served)])
    if not url:
        lines.append("Tailscale URLなし：" + reason)
    return {"local_path": str(source), "served_path": str(served),
            "tailscale_url": url, "unavailable_reason": reason,
            "markdown": "\n\n".join(lines)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path)
    parser.add_argument("--bundle-root", type=Path, help="Explicitly snapshot a dedicated report bundle")
    parser.add_argument("--reports-dir", type=Path, default=Path.home() / "reports")
    parser.add_argument("--format", choices=("json", "markdown"), default="json")
    args = parser.parse_args()
    try:
        source = args.report.expanduser().resolve(strict=True)
        if not source.is_file() or source.suffix.lower() not in (".html", ".htm"):
            raise ValueError("Report must be an existing HTML file")
        if any(ord(c) < 32 or ord(c) == 127 for c in str(source)):
            raise ValueError("Report path contains a control character")
        served = stage_bundle(source, args.bundle_root, args.reports_dir) if args.bundle_root else source
        status, error = probe(["tailscale", "status", "--json"])
        if not error:
            serve, error = probe(["tailscale", "serve", "status", "--json"])
        else:
            serve = None
        result = describe(source, served, status, serve, error)
    except (OSError, ValueError) as exc:
        parser.exit(2, f"report-links: {exc}\n")
    print(result["markdown"] if args.format == "markdown" else json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

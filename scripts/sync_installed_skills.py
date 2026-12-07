#!/usr/bin/env python3
"""Skill sync."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
SKILLS = (
    "tex-course-report",
    "create-implementation-plan",
    "agy-writer",
    "ealps-moodle-operator",
    "prepare-invoice-email",
    "prepare-pr",
    "semantic-commit-ja",
    "shinshu-portal-auth",
    "sync-teams-attendance",
    "web-perf",
    "bass-tab-from-photos",
    "japanese-explanation",
    "html-report-delivery",
)
REMOVED_SKILLS = ("luna-impl", "pencil-pencli")
STATE_FILE = ".agent-skills-sync.json"
IGNORE = shutil.ignore_patterns("__pycache__", "*.pyc", ".DS_Store", STATE_FILE)


def digest(root):
    return {str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in root.rglob("*") if p.is_file() and "__pycache__" not in p.parts
            and p.suffix != ".pyc" and p.name not in (".DS_Store", STATE_FILE)}


def read_state(path):
    return json.loads(path.read_text()) if path.exists() else {"skills": {}}


def write_state(path, state):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as stream:
            temporary = Path(stream.name)
            json.dump(state, stream, sort_keys=True, indent=2)
            stream.write("\n")
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def sync_status(target, source_digest, recorded):
    if not target.exists():
        return "missing"
    target_digest = digest(target)
    if target_digest == source_digest:
        return "in_sync"
    if recorded is not None and target_digest == recorded:
        return "repo_updated"
    return "target_drifted"


def sync_plan(target, source_digest):
    state_path = target.parent / STATE_FILE
    state = read_state(state_path)
    status = sync_status(target, source_digest, state["skills"].get(target.name))
    return target, status


def apply_skill(source, target, source_digest, status):
    if status != "in_sync" or target.is_symlink():
        replace_skill(source, target)
    if digest(target) != source_digest:
        raise RuntimeError(f"Installed verification failed: {target.name}")
    state_path = target.parent / STATE_FILE
    state = read_state(state_path)
    state["skills"][target.name] = source_digest
    write_state(state_path, state)


def remove_path(path):
    if path.is_symlink() or path.is_file():
        path.unlink()
    elif path.exists():
        shutil.rmtree(path)


def ensure_link(link, target):
    if link.is_symlink() and link.readlink() == target:
        return False
    link.parent.mkdir(parents=True, exist_ok=True)
    remove_path(link)
    link.symlink_to(target)
    return True


def replace_skill(source, target):
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".skill-install-", dir=target.parent) as temp:
        staging = Path(temp) / "new"
        backup = Path(temp) / "old"
        shutil.copytree(source, staging, ignore=IGNORE)
        if digest(source) != digest(staging):
            raise RuntimeError(f"Staging verification failed: {source.name}")
        had_target = target.exists() or target.is_symlink()
        if had_target:
            target.rename(backup)
        try:
            staging.rename(target)
        except BaseException:
            if had_target:
                backup.rename(target)
            raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--codex-home", type=Path, default=Path.home() / ".codex")
    parser.add_argument("--shared-skills", type=Path, default=Path.home() / ".agents/skills")
    parser.add_argument("--claude-home", type=Path, default=Path.home() / ".claude")
    parser.add_argument("--agy-skills-dir", type=Path, default=Path.home() / ".gemini/skills")
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--only", nargs="+", choices=SKILLS)
    parser.add_argument("--host-tools", action="store_true")
    parser.add_argument("--bin-dir", type=Path, default=Path.home() / ".local/bin")
    parser.add_argument("--codex-hooks-dir", type=Path)
    parser.add_argument("--writer-runtime", action="store_true")
    parser.add_argument("--writer-workspace", type=Path)
    parser.add_argument("--writer-bin-dir", type=Path)
    parser.add_argument("--agy-config", type=Path)
    args = parser.parse_args()
    if args.writer_runtime and "agy-writer" not in (args.only or SKILLS):
        parser.error("--writer-runtime requires agy-writer in the selected skills")
    rows = []
    for name in args.only or SKILLS:
        source = ROOT / "skills" / name
        if not (source / "SKILL.md").is_file():
            raise RuntimeError(f"Missing source skill: {name}")
        target = (args.shared_skills if name == "semantic-commit-ja" else args.codex_home / "skills").resolve() / name
        link = args.claude_home / "skills" / name
        source_digest = digest(source)
        targets = [sync_plan(target, source_digest)]
        status = targets[0][1]
        row = {"skill": name, "source": str(source), "target": str(target), "claude": str(link), "status": status}
        if name == "html-report-delivery":
            agy_target = args.agy_skills_dir.resolve() / name
            targets.append(sync_plan(agy_target, source_digest))
            row["agy"] = str(agy_target)
            row["agy_status"] = targets[-1][1]
        if args.apply:
            for destination, target_status in targets:
                if target_status == "target_drifted" and not args.force:
                    raise RuntimeError(f"Target drifted for {name}; backport or pass --force")
            for destination, target_status in targets:
                apply_skill(source, destination, source_digest, target_status)
            ensure_link(link, target)
            if link.resolve() != target.resolve():
                raise RuntimeError(f"Installed verification failed: {name}")
        rows.append(row)
    removed = []
    if args.only is None:
        parents = dict.fromkeys(((args.codex_home / "skills").resolve(),
                                 args.shared_skills.resolve(), args.claude_home / "skills"))
        for parent in parents:
            for name in REMOVED_SKILLS:
                path = parent / name
                if path.exists() or path.is_symlink():
                    removed.append(str(path))
                    if args.apply:
                        remove_path(path)
            if args.apply:
                state_path = parent / STATE_FILE
                if state_path.exists():
                    state = read_state(state_path)
                    if any(name in state["skills"] for name in REMOVED_SKILLS):
                        for name in REMOVED_SKILLS:
                            state["skills"].pop(name, None)
                        write_state(state_path, state)
    result = {"applied": args.apply, "skills": rows, "removed": removed}
    if args.host_tools:
        hooks_dir = args.codex_hooks_dir if args.codex_hooks_dir is not None else args.codex_home / "hooks"
        links = {args.bin_dir / "agent-go-build": (ROOT / "scripts/agent-go-build").resolve(),
                 hooks_dir / "rtk_codex_hook.py": (ROOT / "scripts/rtk_codex_hook.py").resolve()}
        result["host_tools"] = {"applied": args.apply, "links": {str(dst): str(src) for dst, src in links.items()}}
        if args.apply:
            result["host_tools"]["changed"] = [str(dst) for dst, src in links.items() if ensure_link(dst, src)]
    if args.writer_runtime:
        installed = (args.codex_home / "skills").resolve() / "agy-writer"
        runner = installed if args.apply else ROOT / "skills/agy-writer"
        command = [sys.executable, str(runner / "scripts/install_runtime.py"), "--skill", str(installed)]
        if not args.apply:
            command.extend(["--source", str(runner)])
        for flag, value in [("--workspace", args.writer_workspace), ("--bin-dir", args.writer_bin_dir), ("--agy-config", args.agy_config)]:
            if value is not None:
                command.extend([flag, str(value)])
        if args.apply:
            command.append("--apply")
        output = subprocess.run(command, capture_output=True, text=True, check=True)
        result["writer_runtime"] = json.loads(output.stdout)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

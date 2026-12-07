import importlib.util
import fcntl
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
EVIDENCE = ROOT / "skills/ealps-moodle-operator/scripts/summarize_ealps_evidence.py"
spec = importlib.util.spec_from_file_location("rtk_adapter", ROOT / "scripts/rtk_codex_hook.py")
rtk_adapter = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rtk_adapter)
spec = importlib.util.spec_from_file_location("sync_skills", ROOT / "scripts/sync_installed_skills.py")
sync_skills = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sync_skills)


class EvidenceTests(unittest.TestCase):
    def call(self, path, *flags):
        p = subprocess.run(["python3", str(EVIDENCE), str(path), *flags], cwd="/tmp", text=True, capture_output=True)
        return p.returncode, json.loads(p.stdout)

    def test_missing_empty_and_invalid_are_distinct(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            code, data = self.call(root / "missing", "--verify")
            self.assertEqual((code, data["status"], data["reason"]), (2, "needs_input", "missing_input"))
            self.assertEqual(self.call(root, "--verify")[1]["reason"], "empty_evidence")
            (root / "bad.json").write_text("[1, 2]")
            code, data = self.call(root, "--verify")
            self.assertEqual((code, data["status"]), (1, "failed"))

    def test_completed_summary_is_not_all_submitted(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            for name, text in [("submitted", "提出ステータス 評定のために提出済み"), ("draft", "提出ステータス 下書き（未提出）")]:
                (root / f"{name}.json").write_text(json.dumps({"finalUrl": "https://example.invalid/mod/assign/view.php?id=1", "text": text}))
            code, result = self.call(root, "--verify")
            self.assertEqual((code, result["status"]), (0, "completed"))
            self.assertEqual(sorted(row["ok"] for row in result["rows"]), [False, True])
            states = {row["file"]: row["state"] for row in result["rows"]}
            self.assertEqual(states, {"submitted.json": "submitted", "draft.json": "draft"})
            self.assertIsInstance(self.call(root, "--json")[1], list)


class RtkAdapterTests(unittest.TestCase):
    def test_only_command_rewrite_is_returned(self):
        payload = {"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": "git status", "workdir": "/tmp"}}
        backend = {"hookSpecificOutput": {"hookEventName": "PreToolUse", "updatedInput": {"command": "rtk git status"}, "additionalContext": "unneeded text"}}
        result = rtk_adapter.adapt(payload, backend)["hookSpecificOutput"]
        self.assertEqual(result["permissionDecision"], "allow")
        self.assertEqual(result["updatedInput"], {"command": "rtk git status"})
        self.assertNotIn("additionalContext", result)
        backend["hookSpecificOutput"]["permissionDecision"] = "deny"
        self.assertIsNone(rtk_adapter.adapt(payload, backend))
        payload["tool_name"] = "apply_patch"
        self.assertIsNone(rtk_adapter.adapt(payload, backend))

    def test_offline_real_rtk_does_not_execute_input(self):
        for command in ["git status --short", "rtk git status --short", "python3 -c 'print(1)'", "git diff --stat", "cat <<'EOF'\n$HOME\nEOF", "git status --short | head -3", "GIT_OPTIONAL_LOCKS=0 git status --short", "git status --short && git diff --stat"]:
            payload = {"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": command}}
            p = subprocess.run(["python3", str(ROOT / "scripts/rtk_codex_hook.py")], input=json.dumps(payload), text=True, capture_output=True)
            self.assertEqual(p.returncode, 0, p.stderr)
            if p.stdout:
                output = json.loads(p.stdout)["hookSpecificOutput"]
                self.assertEqual(output["permissionDecision"], "allow")
                rewritten = output["updatedInput"]["command"]
                self.assertIn("rtk", rewritten)
                self.assertNotEqual(rewritten, command)
                syntax = subprocess.run(["bash", "-n"], input=rewritten, text=True, capture_output=True)
                self.assertEqual(syntax.returncode, 0, syntax.stderr)


class SyncSkillsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.repo = self.root / "repo"
        self.codex = self.root / "codex"
        self.claude = self.root / "claude"
        self.shared = self.root / "shared"
        self.agy = self.root / "agy"
        self.bin = self.root / "bin"
        self.home = self.root / "home"
        self.home.mkdir()
        for name in sync_skills.SKILLS:
            source = self.repo / "skills" / name
            source.mkdir(parents=True)
            (source / "SKILL.md").write_text(name)
            (source / "payload.py").write_text("value = 1\n")
        scripts = self.repo / "scripts"
        scripts.mkdir()
        for name in ("agent-go-build", "rtk_codex_hook.py"):
            (scripts / name).symlink_to(ROOT / "scripts" / name)
        self.flags = ["--codex-home", str(self.codex), "--claude-home", str(self.claude),
                      "--shared-skills", str(self.shared), "--agy-skills-dir", str(self.agy)]

    def invoke(self, *flags, defaults=False, check=True):
        loader = (
            "import importlib.util,sys; from pathlib import Path; "
            "spec=importlib.util.spec_from_file_location('sync_skills',sys.argv.pop(1)); "
            "module=importlib.util.module_from_spec(spec); spec.loader.exec_module(module); "
            "module.ROOT=Path(sys.argv.pop(1)); module.main()"
        )
        environment = dict(os.environ, HOME=str(self.home), CODEX_HOME=str(self.root / "profile"),
                           PYTHONDONTWRITEBYTECODE="1")
        result = subprocess.run(
            [sys.executable, "-c", loader, str(ROOT / "scripts/sync_installed_skills.py"),
             str(self.repo), *([] if defaults else self.flags), *flags],
            env=environment, capture_output=True, text=True,
        )
        if check:
            self.assertEqual(result.returncode, 0, result.stderr)
            return json.loads(result.stdout)
        return result

    def state(self, parent):
        return json.loads((parent / sync_skills.STATE_FILE).read_text())["skills"]

    def test_codex_home_environment_is_ignored(self):
        result = self.invoke("--only", "agy-writer", defaults=True)
        self.assertEqual(result["skills"][0]["target"], str(self.home / ".codex/skills/agy-writer"))
        self.assertFalse((self.home / ".codex").exists())
        self.assertFalse((self.root / "profile").exists())

    def test_canonical_target_and_in_sync_link_repair(self):
        canonical = self.root / "canonical"
        canonical.mkdir()
        self.codex.mkdir()
        (self.codex / "skills").symlink_to(canonical, target_is_directory=True)
        first = self.invoke("--only", "agy-writer", "--apply")
        target = canonical / "agy-writer"
        link = self.claude / "skills/agy-writer"
        self.assertEqual(first["skills"][0]["target"], str(target))
        self.assertEqual(link.readlink(), target)
        link.unlink()
        profile = self.root / "auth-profile"
        profile.mkdir()
        (profile / "skills").symlink_to(canonical, target_is_directory=True)
        link.symlink_to(profile / "skills/agy-writer")
        result = self.invoke("--only", "agy-writer", "--apply")
        self.assertEqual(result["skills"][0]["status"], "in_sync")
        self.assertEqual(link.readlink(), target)
        link.unlink()
        link.symlink_to(self.root / "missing/agy-writer")
        self.invoke("--only", "agy-writer", "--apply")
        self.assertEqual(link.readlink(), target)

    def test_baseline_repo_update_drift_and_force(self):
        name = "agy-writer"
        target = self.codex / "skills" / name
        source = self.repo / "skills" / name
        self.assertEqual(self.invoke("--only", name)["skills"][0]["status"], "missing")
        self.assertFalse(self.codex.exists())
        installed = self.invoke("--only", name, "--apply")
        self.assertEqual(installed["skills"][0]["status"], "missing")
        self.assertEqual(self.state(target.parent)[name], sync_skills.digest(source))
        self.assertFalse((target / sync_skills.STATE_FILE).exists())
        (source / "payload.py").write_text("value = 2\n")
        self.assertEqual(self.invoke("--only", name)["skills"][0]["status"], "repo_updated")
        updated = self.invoke("--only", name, "--apply")
        self.assertEqual(updated["skills"][0]["status"], "repo_updated")
        self.assertEqual((target / "payload.py").read_text(), "value = 2\n")
        (target / "payload.py").write_text("value = 3\n")
        before = (target.parent / sync_skills.STATE_FILE).read_bytes()
        self.assertEqual(self.invoke("--only", name)["skills"][0]["status"], "target_drifted")
        rejected = self.invoke("--only", name, "--apply", check=False)
        self.assertNotEqual(rejected.returncode, 0)
        self.assertIn(f"Target drifted for {name}; backport or pass --force", rejected.stderr)
        self.assertEqual((target / "payload.py").read_text(), "value = 3\n")
        self.assertEqual((target.parent / sync_skills.STATE_FILE).read_bytes(), before)
        forced = self.invoke("--only", name, "--apply", "--force")
        self.assertEqual(forced["skills"][0]["status"], "target_drifted")
        self.assertEqual(sync_skills.digest(target), sync_skills.digest(source))
        self.assertEqual(self.state(target.parent)[name], sync_skills.digest(source))

    def test_existing_target_without_baseline_is_protected_or_seeded(self):
        name = "agy-writer"
        target = self.codex / "skills" / name
        source = self.repo / "skills" / name
        sync_skills.replace_skill(source, target)
        self.assertFalse((target.parent / sync_skills.STATE_FILE).exists())
        result = self.invoke("--only", name, "--apply")
        self.assertEqual(result["skills"][0]["status"], "in_sync")
        self.assertEqual(self.state(target.parent)[name], sync_skills.digest(source))
        (target.parent / sync_skills.STATE_FILE).unlink()
        (target / "payload.py").write_text("value = 9\n")
        result = self.invoke("--only", name, "--apply", check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual((target / "payload.py").read_text(), "value = 9\n")
        self.assertFalse((target.parent / sync_skills.STATE_FILE).exists())

    def test_skill_symlinks_become_directories_without_touching_referent(self):
        name = "agy-writer"
        target = self.codex / "skills" / name
        target.parent.mkdir(parents=True)
        referent = self.repo / "skills" / name
        target.symlink_to(referent)
        result = self.invoke("--only", name, "--apply")
        self.assertEqual(result["skills"][0]["status"], "in_sync")
        self.assertFalse(target.is_symlink())
        self.assertTrue((referent / "SKILL.md").is_file())
        sync_skills.remove_path(target)
        target.symlink_to(self.root / "missing")
        result = self.invoke("--only", name, "--apply")
        self.assertEqual(result["skills"][0]["status"], "missing")
        self.assertFalse(target.is_symlink())

    def test_replace_skill_rolls_back_symlink_on_swap_failure(self):
        source = self.repo / "skills/agy-writer"
        target = self.root / "target"
        target.symlink_to(source)
        rename = Path.rename

        def fail_staging(path, destination):
            if path.name == "new":
                raise OSError("swap_failed")
            return rename(path, destination)

        with mock.patch.object(Path, "rename", fail_staging):
            with self.assertRaisesRegex(OSError, "swap_failed"):
                sync_skills.replace_skill(source, target)
        self.assertEqual(target.readlink(), source)
        self.assertEqual(list(self.root.glob(".skill-install-*")), [])

    def test_html_companion_has_independent_drift_protection(self):
        name = "html-report-delivery"
        self.invoke("--only", name, "--apply")
        source = self.repo / "skills" / name
        target = self.codex / "skills" / name
        companion = self.agy / name
        self.assertEqual(self.state(self.agy)[name], sync_skills.digest(source))
        (source / "payload.py").write_text("value = 2\n")
        result = self.invoke("--only", name, "--apply")
        self.assertEqual(result["skills"][0]["agy_status"], "repo_updated")
        self.assertEqual(sync_skills.digest(companion), sync_skills.digest(source))
        (self.agy / sync_skills.STATE_FILE).unlink()
        self.invoke("--only", name, "--apply")
        self.assertEqual(self.state(self.agy)[name], sync_skills.digest(source))
        (companion / "payload.py").write_text("value = 9\n")
        (source / "payload.py").write_text("value = 4\n")
        result = self.invoke("--only", name, "--apply", check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual((companion / "payload.py").read_text(), "value = 9\n")
        self.assertEqual((target / "payload.py").read_text(), "value = 2\n")
        self.invoke("--only", name, "--apply", "--force")
        self.assertEqual(sync_skills.digest(companion), sync_skills.digest(source))

    def test_removed_skills_cleanup_is_full_sync_only(self):
        parents = [self.codex / "skills", self.shared, self.claude / "skills"]
        expected = []
        for index, parent in enumerate(parents):
            parent.mkdir(parents=True)
            for offset, name in enumerate(sync_skills.REMOVED_SKILLS):
                path = parent / name
                if (index + offset) % 3 == 0:
                    path.mkdir()
                    (path / "payload.py").write_text("value = 1\n")
                elif (index + offset) % 3 == 1:
                    path.symlink_to(self.root / "missing")
                else:
                    path.write_text("legacy")
                expected.append(str(path))
            (parent / sync_skills.STATE_FILE).write_text(json.dumps({"skills": {
                name: {} for name in (*sync_skills.REMOVED_SKILLS, "unrelated")}}))
        self.agy.mkdir()
        for name in sync_skills.REMOVED_SKILLS:
            (self.agy / name).mkdir()
        separate = self.codex / "skills/herdr-dev-loop"
        separate.mkdir()
        preview = self.invoke()
        self.assertCountEqual(preview["removed"], expected)
        self.assertTrue(all(Path(path).exists() or Path(path).is_symlink() for path in expected))
        self.assertEqual(self.invoke("--only", "agy-writer", "--apply")["removed"], [])
        result = self.invoke("--apply")
        self.assertCountEqual(result["removed"], expected)
        self.assertTrue(all(not Path(path).exists() and not Path(path).is_symlink() for path in expected))
        for parent in parents:
            self.assertTrue(all(name not in self.state(parent) for name in sync_skills.REMOVED_SKILLS))
            self.assertIn("unrelated", self.state(parent))
        self.assertTrue(all((self.agy / name).is_dir() for name in sync_skills.REMOVED_SKILLS))
        self.assertTrue(separate.is_dir())
        self.assertEqual(self.invoke()["removed"], [])

    def test_host_tools_preview_apply_and_idempotence(self):
        for custom_hooks in (False, True):
            with self.subTest(custom_hooks=custom_hooks):
                hooks = self.root / "custom-hooks" if custom_hooks else self.codex / "hooks"
                flags = ["--only", "agy-writer", "--host-tools", "--bin-dir", str(self.bin)]
                if custom_hooks:
                    flags.extend(["--codex-hooks-dir", str(hooks)])
                destinations = {self.bin / "agent-go-build": ROOT / "scripts/agent-go-build",
                                hooks / "rtk_codex_hook.py": ROOT / "scripts/rtk_codex_hook.py"}
                for path in destinations:
                    path.parent.mkdir(parents=True, exist_ok=True)
                    if path.is_symlink():
                        path.unlink()
                        path.symlink_to(self.root / "outdated")
                    else:
                        path.write_text("copied")
                preview = self.invoke(*flags)["host_tools"]
                self.assertFalse(preview["applied"])
                self.assertEqual(preview["links"], {str(dst): str(src.resolve()) for dst, src in destinations.items()})
                self.assertFalse((self.codex / "skills").exists() and not custom_hooks)
                for path in destinations:
                    if path.is_symlink():
                        self.assertEqual(path.readlink(), self.root / "outdated")
                    else:
                        self.assertEqual(path.read_text(), "copied")
                applied = self.invoke(*flags, "--apply")["host_tools"]
                self.assertTrue(applied["applied"])
                self.assertCountEqual(applied["changed"], [str(path) for path in destinations])
                for dst, src in destinations.items():
                    self.assertEqual(dst.readlink(), src.resolve())
                self.assertEqual(self.invoke(*flags, "--apply")["host_tools"]["changed"], [])


class AgentGoBuildTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        fake_bin = self.root / "bin"
        fake_bin.mkdir()
        fake_go = fake_bin / "go"
        fake_go.write_text("#!/bin/sh\nprintf '%s\\n' \"${GOTOOLCHAIN-unset}\" \"$@\"\n")
        fake_go.chmod(0o755)
        self.env = dict(os.environ, PATH=str(fake_bin) + os.pathsep + os.environ["PATH"],
                        XDG_RUNTIME_DIR=str(self.root), GOTOOLCHAIN="auto")
        self.wrapper = ROOT / "scripts/agent-go-build"
        self.lock = self.root / f"agent-go-build-{os.getuid()}.lock"

    def invoke(self, wait=None):
        environment = self.env.copy()
        if wait is not None:
            environment["AGENT_GO_BUILD_WAIT_SECONDS"] = str(wait)
        else:
            environment.pop("AGENT_GO_BUILD_WAIT_SECONDS", None)
        return subprocess.run([str(self.wrapper), "./..."], env=environment, capture_output=True,
                              text=True, timeout=10)

    def test_toolchain_environment_and_executable_mode(self):
        self.assertEqual(self.wrapper.stat().st_mode & 0o777, 0o755)
        result = self.invoke()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines(), ["auto", "build", "-p=1", "./..."])
        self.env.pop("GOTOOLCHAIN")
        self.assertEqual(self.invoke().stdout.splitlines()[0], "unset")

    def test_zero_wait_returns_75_when_locked(self):
        with self.lock.open("w") as stream:
            fcntl.flock(stream, fcntl.LOCK_EX)
            result = self.invoke(wait=0)
        self.assertEqual(result.returncode, 75, result.stderr)
        self.assertEqual(result.stdout, "")

    def test_waits_for_short_lock_holder(self):
        holder_code = (
            "import fcntl,sys,time; stream=open(sys.argv[1],'w'); "
            "fcntl.flock(stream,fcntl.LOCK_EX); print('locked',flush=True); time.sleep(0.3)"
        )
        with subprocess.Popen([sys.executable, "-c", holder_code, str(self.lock)],
                              stdout=subprocess.PIPE, text=True) as holder:
            self.assertEqual(holder.stdout.readline().strip(), "locked")
            start = time.monotonic()
            result = self.invoke(wait=3)
            elapsed = time.monotonic() - start
            holder.wait(timeout=5)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertGreaterEqual(elapsed, 0.2)
        self.assertEqual(result.stdout.splitlines()[0], "auto")


if __name__ == "__main__":
    unittest.main()

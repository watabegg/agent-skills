"""Offline transport and document-integrity checks; no model or network calls."""

import importlib.util
import contextlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

SCRIPT = Path(__file__).with_name("write_ja.py")
SPEC = importlib.util.spec_from_file_location("write_ja", SCRIPT)
writer = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(writer)


class WriterTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.packet = self.root / "packet.md"
        self.packet.write_text("A nullable reference is planned; its storage mechanism is undecided.\n", encoding="utf-8")
        self.profile = self.root / "style.md"
        self.profile.write_text("普通の言葉で書く。", encoding="utf-8")
        self.output = self.root / "draft.md"
        self.fake = self.root / "fake-writer"
        self.fake.write_text("#!/usr/bin/env python3\n"
                             "import json, os, pathlib, sys\n"
                             "pathlib.Path(os.environ['TEST_ARGS']).write_text(json.dumps(sys.argv[1:]))\n"
                             "print(os.environ['TEST_RESPONSE'])\n"
                             "raise SystemExit(int(os.environ.get('TEST_EXIT', '0')))\n", encoding="utf-8")
        self.fake.chmod(0o700)
        bin_dir = self.root / "bin"
        bin_dir.mkdir()
        (bin_dir / "python3").symlink_to(sys.executable)
        self.env = dict(os.environ, PATH=str(bin_dir), XDG_STATE_HOME=str(self.root / "state"),
                        TEST_ARGS=str(self.root / "args.json"))

    def run_cli(self, operation, arguments, body, *, provider_status="SUCCESS", exit_code=0):
        response = {"status": provider_status, "response": body, "conversation_id": "offline-fixture"}
        env = dict(self.env, TEST_RESPONSE=json.dumps(response), TEST_EXIT=str(exit_code))
        result = subprocess.run([sys.executable, str(SCRIPT), operation, "--writer", str(self.fake),
                                 "--profile", str(self.profile), *arguments], env=env,
                                capture_output=True, text=True, check=False)
        self.assertEqual(result.stderr, "")
        return result.returncode, json.loads(result.stdout)

    def draft(self, text="開始\r\n外部キー列を追加する。\r\n末尾\r\n"):
        return self.run_cli("draft", ["--packet", str(self.packet), "--out", str(self.output)], text)

    def finding_file(self):
        path = self.root / "findings.json"
        path.write_text(json.dumps([{"before": "外部キー列を追加する。", "evidence": "Storage mechanism is undecided.",
                                     "issue": "A foreign-key constraint has been added without a decision."}]), encoding="utf-8")
        return path

    def draft_with(self, extra=(), text="Generated document"):
        return self.run_cli("draft", ["--packet", str(self.packet), "--out", str(self.output), *extra], text)

    def assert_preflight_failure(self, extra=(), error=None):
        self.output.write_text("EXISTING")
        (self.root / "args.json").unlink(missing_ok=True)
        code, result = self.draft_with(extra)
        self.assertEqual((code, result["status"]), (1, "failed"))
        self.assertEqual(self.output.read_text(), "EXISTING")
        self.assertFalse((self.root / "args.json").exists())
        if error:
            self.assertIn(error, result["error"])
        return result

    def test_new_cli_defaults_and_repeated_options_for_both_modes(self):
        for mode in ("draft", "chapters"):
            with self.subTest(mode=mode):
                base = [mode, "--packet", "packet.md", "--out", "out.md"]
                args = writer.make_parser().parse_args(base)
                self.assertEqual((args.spec, args.repo, args.git_diff), (None, None, None))
                self.assertEqual((args.excerpt, args.diff_paths, args.max_evidence_lines,
                                  args.allow_prose_packet, args.final_deliverable), ([], [], 400, False, False))
                args = writer.make_parser().parse_args(base + ["--spec", "spec.md", "--repo", "/tmp",
                    "--excerpt", "a.py:1-2", "--excerpt", "Makefile", "--git-diff", "WORKTREE",
                    "--diff-path", "a.py", "--diff-path", "Makefile", "--max-evidence-lines", "1000",
                    "--allow-prose-packet", "--final-deliverable"])
                self.assertEqual((args.spec, args.repo), (Path("spec.md"), Path("/tmp")))
                self.assertEqual(args.excerpt, ["a.py:1-2", "Makefile"])
                self.assertEqual(args.diff_paths, ["a.py", "Makefile"])
                self.assertTrue(args.allow_prose_packet)
                self.assertTrue(args.final_deliverable)

    def test_spec_extraction_ignores_fences_and_preserves_untagged_packet(self):
        for fence in ("```", "~~~~"):
            packet = f"Facts\r\n{fence}xml\r\n<writing_spec>example</writing_spec>\r\n{fence}\r\n"
            self.assertEqual(writer.extract_writing_spec(packet), (packet, ""))
            material, spec = writer.extract_writing_spec(
                "<writing_spec>first</writing_spec>\n" + packet + "<writing_spec>second</writing_spec>")
            self.assertEqual(material, "\n" + packet)
            self.assertEqual(spec, "first\n\nsecond")
        for packet in ("Facts\n<writing_spec>unclosed", "Facts<writing_spec> \n</writing_spec>",
                       "<writing_spec>only spec</writing_spec>",
                       "Facts<writing_spec>nested<writing_spec>x</writing_spec></writing_spec>"):
            with self.subTest(packet=packet), self.assertRaises(ValueError):
                writer.extract_writing_spec(packet)

    def test_spec_and_evidence_framing_and_audit_files(self):
        raw = "<writing_spec>環境変数は本文に記載しない</writing_spec>\nFACTS\n"
        self.packet.write_text(raw)
        spec = self.root / "spec.md"
        spec.write_text("FORMAT_ONLY")
        source = self.root / "source.py"
        source.write_text("first\nstate = 'ready'\nthird\n")
        code, result = self.draft_with(["--spec", str(spec), "--repo", str(self.root),
                                        "--excerpt", "source.py:2-3"])
        self.assertEqual(code, 0)
        run = Path(result["run_dir"])
        self.assertEqual((run / "packet_raw.md").read_text(), raw)
        self.assertEqual((run / "packet.md").read_text(), "\nFACTS\n")
        self.assertEqual((run / "spec.md").read_text(), "FORMAT_ONLY\n\n環境変数は本文に記載しない")
        evidence = "--- source.py:2-3 ---\n2: state = 'ready'\n3: third"
        self.assertEqual((run / "evidence.md").read_text(), evidence)
        prompt = json.loads((self.root / "args.json").read_text())[-1]
        framed = (writer.SPEC_HEADER + (run / "spec.md").read_text() + "\n</writing_spec>"
                  + "\n\n原資料:\n\nFACTS\n" + writer.EVIDENCE_HEADER + evidence + "\n</code_evidence>")
        self.assertIn(framed, prompt)

    def test_spec_only_file_keeps_packet_bytes_and_no_raw_copy(self):
        spec = self.root / "spec.md"
        spec.write_text("SPEC")
        code, result = self.draft_with(["--spec", str(spec)])
        self.assertEqual(code, 0)
        run = Path(result["run_dir"])
        self.assertEqual((run / "packet.md").read_bytes(), self.packet.read_bytes())
        self.assertFalse((run / "packet_raw.md").exists())

    def test_preflight_meta_patterns_and_invalid_inline_spec_preserve_output(self):
        for material in ("実URLの値記載禁止", "環境変数は文書へ載せない", "envは本文には記載しない",
                         "秘密情報の記載禁止", "設定値を本文に記載しない", "現依頼は設計までであり実装しない",
                         "今回の依頼は調査まで。", "追加調査は必要最小限"):
            with self.subTest(material=material):
                self.packet.write_text(material)
                self.assert_preflight_failure(error="--spec")
        for material in ("facts<writing_spec>", "facts<writing_spec> </writing_spec>",
                         "<writing_spec>spec only</writing_spec>"):
            self.packet.write_text(material)
            self.assert_preflight_failure(error="writing_spec")

    def test_polite_draft_detection_exemptions_and_explicit_bypass(self):
        prose = [f"この処理の状態と条件を具体的に説明する文章その{i}です。" for i in range(6)]
        self.packet.write_text("\n".join(prose))
        self.assert_preflight_failure(error="--allow-prose-packet")
        code, _ = self.draft_with(["--allow-prose-packet"])
        self.assertEqual(code, 0)
        self.packet.write_text("環境変数は本文に記載しない")
        self.assertEqual(self.draft_with(["--allow-prose-packet"])[0], 0)
        for fence in ("```", "~~~"):
            material = ("# 環境変数は本文に記載しない\n| envは記載禁止 |\n"
                        "> 実URLは本文に載せない\n" + "\n".join("> " + line for line in prose)
                        + f"\n{fence}text\n追加調査は最小限\n" + "\n".join(prose) + f"\n{fence}")
            writer.validate_packet(material)
        for prefix in ("", "- ", "* ", "1. "):
            with self.subTest(prefix=prefix), self.assertRaisesRegex(ValueError, "terse fact notes"):
                writer.validate_packet("\n".join(prefix + line for line in prose))
        writer.validate_packet("\n".join(prose[:4] + ["fact"] * 2))
        writer.validate_packet("\n".join(prose[:5] + ["fact"] * 7))
        writer.validate_packet("\n".join(prose[:5]))
        with self.assertRaises(ValueError):
            writer.validate_packet("\n".join(prose[:5] + ["fact"] * 6))
        with self.assertRaises(ValueError):
            writer.validate_packet("\n".join(line + "後続の説明" for line in prose))
        with self.assertRaisesRegex(ValueError, "--spec"):
            writer.validate_packet("|環境変数は本文に記載しない")

    def test_excerpt_labels_colon_paths_ranges_and_cwd_default(self):
        run = self.root / "run"
        run.mkdir()
        for name in ("source.py", "part:source.py", "C:source.py", "literal.py:bad-range"):
            source = self.root / name
            source.write_text("one\ntwo\nthree\n")
            # The colon filename itself needs a readable suffix.
            if name.endswith("bad-range"):
                with self.assertRaisesRegex(ValueError, "Unsafe"):
                    writer.read_excerpt(name, self.root, True, self.output, run)
                continue
            evidence, count = writer.read_excerpt(name + ":2-3", self.root, True, self.output, run)
            self.assertEqual((evidence, count), (f"--- {name}:2-3 ---\n2: two\n3: three", 2))
            clamped, clamped_count = writer.read_excerpt(name + ":2-99", self.root, True, self.output, run)
            self.assertEqual((clamped, clamped_count), (f"--- {name}:2-3 ---\n2: two\n3: three", 2))
        with patch.object(writer.Path, "cwd", return_value=self.root):
            args = writer.make_parser().parse_args(["draft", "--packet", str(self.packet),
                "--out", str(self.output), "--excerpt", "source.py"])
            _, _, evidence = writer.prepare_packet(args, run, self.output)
        self.assertEqual(evidence, "--- source.py:1-3 ---\n1: one\n2: two\n3: three")
        outside = self.root / "outside.py"
        outside.write_text("outside")
        subdir = self.root / "subdir"
        subdir.mkdir()
        evidence, _ = writer.read_excerpt(str(outside), subdir, True, self.output, run)
        self.assertTrue(evidence.startswith(f"--- {outside}:1-1 ---"))

    def test_excerpt_and_repository_failures_never_invoke_writer(self):
        source = self.root / "source.py"
        source.write_text("one\ntwo\n")
        sensitive = self.root / "credentials.json"
        sensitive.write_text("PRIVATE")
        link = self.root / "linked.py"
        link.symlink_to(sensitive)
        directory = self.root / "directory.py"
        directory.mkdir()
        binary = self.root / "binary.py"
        binary.write_bytes(b"\xff\x00")
        nul = self.root / "nul.py"
        nul.write_bytes(b"a\x00b")
        empty = self.root / "empty.py"
        empty.write_text(" \n")
        unreadable = self.root / "source.png"
        unreadable.write_text("not allowed")
        for value in ("source.py:0-1", "source.py:2-1", "source.py:3-4", "source.py:1-x",
                      "source.py:1", "missing.py", "directory.py", "credentials.json", "linked.py",
                      "binary.py", "nul.py", "empty.py", "source.png", str(self.output)):
            with self.subTest(value=value):
                self.assert_preflight_failure(["--repo", str(self.root), "--excerpt", value])
        for repo in (self.root / "missing", source, Path("/etc"), self.root / ".ssh"):
            with self.subTest(repo=repo):
                self.assert_preflight_failure(["--repo", str(repo)], "--repo")
        for value in ("0", "-1", "1001"):
            self.assert_preflight_failure(["--max-evidence-lines", value], "--max-evidence-lines")
        self.assert_preflight_failure(["--spec", str(self.output)], "--spec")
        for value in ("", "-option"):
            self.assert_preflight_failure(["--diff-path=" + value], "--diff-path")

    def test_run_inputs_and_sensitive_paths_fail_closed_without_reading(self):
        run = self.root / "run"
        run.mkdir()
        source = run / "source.py"
        source.write_text("source")
        spec = run / "spec-input.md"
        spec.write_text("spec")
        for extra in (["--excerpt", str(source)], ["--spec", str(spec)]):
            args = writer.make_parser().parse_args(["draft", "--packet", str(self.packet),
                "--out", str(self.output), *extra])
            self.output.write_text("EXISTING")
            with patch.object(writer, "generate") as generate, self.assertRaises(ValueError):
                writer.execute(args, run, {})
            generate.assert_not_called()
            self.assertEqual(self.output.read_text(), "EXISTING")
        for path in (self.root / ".ssh" / "file.py", self.root / "credentials.json",
                     self.root / ".env", Path("/etc/example.py")):
            self.assertFalse(writer.safe_evidence_path(path))
        self.assertTrue(writer.safe_evidence_path(self.root / "Makefile"))
        self.assertTrue(writer.safe_evidence_path(self.root / "source.PY"))
        with patch.object(writer, "safe_home_read", return_value=True):
            self.assertTrue(writer.safe_evidence_path(writer.HOME_ROOT / "source.py"))

    def test_output_in_run_is_preserved_before_saving_attachments(self):
        run = self.root / "run"
        run.mkdir()
        spec = self.root / "spec.md"
        spec.write_text("SPEC")
        self.packet.write_text("<writing_spec>INLINE</writing_spec>FACTS")
        for name in ("packet.md", "packet_raw.md", "spec.md", "evidence.md"):
            output = run / name
            output.write_text("EXISTING")
            args = writer.make_parser().parse_args(["draft", "--packet", str(self.packet),
                "--spec", str(spec), "--out", str(output)])
            with patch.object(writer, "generate") as generate, self.assertRaises(ValueError):
                writer.execute(args, run, {})
            generate.assert_not_called()
            self.assertEqual(output.read_text(), "EXISTING")

    def test_combined_evidence_line_and_character_budgets(self):
        source = self.root / "source.py"
        source.write_text("one\ntwo\n")
        extra = ["--repo", str(self.root), "--excerpt", "source.py", "--excerpt", "source.py"]
        self.assert_preflight_failure(extra + ["--max-evidence-lines", "3"], "budget")
        self.assertEqual(self.draft_with(extra + ["--max-evidence-lines", "4"])[0], 0)
        source.write_text("x" * 121)
        self.assert_preflight_failure(["--excerpt", str(source), "--max-evidence-lines", "1"], "budget")
        source.write_text("x\n" * 1000)
        self.assertEqual(self.draft_with(["--excerpt", str(source), "--max-evidence-lines", "1000"])[0], 0)
        self.assert_preflight_failure(["--excerpt", str(source)], "budget")

    def test_git_commands_filter_sensitive_escaping_and_duplicate_paths(self):
        cases = {
            "WORKTREE": (["diff", "--name-only", "-z", "HEAD"],
                         ["diff", "--no-ext-diff", "--no-textconv", "--unified=3", "HEAD"]),
            "STAGED": (["diff", "--name-only", "-z", "--cached"],
                       ["diff", "--no-ext-diff", "--no-textconv", "--unified=3", "--cached"]),
            "base..tip": (["diff", "--name-only", "-z", "base..tip"],
                          ["diff", "--no-ext-diff", "--no-textconv", "--unified=3", "base..tip"]),
            "tip": (["show", "--pretty=format:", "--name-only", "-z", "tip"],
                    ["show", "--format=medium", "--stat", "--patch", "--no-ext-diff", "--no-textconv", "--unified=3", "tip"]),
        }
        changed = "source.py\0credentials.json\0../escape.py\0source.png\0source.py\0Makefile\0"
        for rev, (names, command) in cases.items():
            with self.subTest(rev=rev), patch.object(writer.subprocess, "run", side_effect=[
                subprocess.CompletedProcess([], 0, changed, ""),
                subprocess.CompletedProcess([], 0, "@@ patch @@\n+line\n \t\n\n", "")]) as git:
                evidence, count = writer.read_git_diff(self.root, rev, ["source.py"])
                self.assertEqual((evidence, count), (f"--- git-diff ({rev}) ---\n@@ patch @@\n+line", 2))
                self.assertEqual(git.call_args_list[0].args[0],
                                 ["git", "-C", str(self.root), *names, "--", "source.py"])
                self.assertEqual(git.call_args_list[1].args[0],
                                 ["git", "-C", str(self.root), *command, "--", "source.py", "Makefile"])
                self.assertEqual(git.call_args.kwargs["env"]["GIT_LITERAL_PATHSPECS"], "1")
        with patch.object(writer.subprocess, "run") as git:
            for rev, paths in (("-bad", []), ("", []), ("HEAD", [""]), ("HEAD", ["-bad"]),
                               ("HEAD", ["../escape.py"]), ("HEAD", ["credentials.json"]),
                               ("HEAD", [str(self.root.parent / "escape.py")])):
                with self.subTest(rev=rev, paths=paths), self.assertRaises(ValueError):
                    writer.read_git_diff(self.root, rev, paths)
            git.assert_not_called()

    def init_git_fixture(self):
        git = shutil.which("git")
        self.assertIsNotNone(git)
        (self.root / "bin" / "git").symlink_to(git)
        self.env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
        def command(*args):
            return subprocess.run([git, "-C", str(self.root), *args], env=self.env,
                                  capture_output=True, text=True, check=True).stdout.strip()
        command("init", "-q")
        source = self.root / "source.py"
        source.write_text("old_value = 1\n")
        # Only this fixture file is staged; generated files stay untracked.
        command("add", "source.py")
        command("-c", "user.name=Offline Test", "-c", "user.email=offline@example.invalid",
                "-c", "core.hooksPath=/dev/null", "commit", "-qm", "base")
        base = command("rev-parse", "HEAD")
        source.write_text("new_value = 2\n")
        command("add", "source.py")
        command("-c", "user.name=Offline Test", "-c", "user.email=offline@example.invalid",
                "-c", "core.hooksPath=/dev/null", "commit", "-qm", "change")
        return command, source, base

    def test_real_offline_git_diff_modes_and_combined_budget(self):
        command, source, base = self.init_git_fixture()
        source.write_text("staged_value = 3\n")
        command("add", "source.py")
        source.write_text("worktree_value = 4\n")
        for rev, expected in (("WORKTREE", "+worktree_value = 4"), ("STAGED", "+staged_value = 3"),
                              (base + "..HEAD", "+new_value = 2"), ("HEAD", "+new_value = 2")):
            with self.subTest(rev=rev):
                code, result = self.draft_with(["--repo", str(self.root), "--git-diff", rev,
                                                "--diff-path", "source.py"])
                self.assertEqual(code, 0, result)
                evidence = (Path(result["run_dir"]) / "evidence.md").read_text()
                self.assertIn(expected, evidence)
                self.assertIn(evidence, json.loads((self.root / "args.json").read_text())[-1])
        _, result = self.draft_with(["--repo", str(self.root), "--git-diff", "WORKTREE"])
        count = len((Path(result["run_dir"]) / "evidence.md").read_text().splitlines()) - 1
        self.assert_preflight_failure(["--repo", str(self.root), "--git-diff", "WORKTREE",
                                      "--excerpt", "source.py", "--max-evidence-lines", str(count)], "budget")

    def test_git_diff_never_runs_textconv_or_leaks_external_contents(self):
        command, source, base = self.init_git_fixture()
        external = tempfile.TemporaryDirectory()
        self.addCleanup(external.cleanup)
        external_root = Path(external.name)
        secret = external_root / "private.txt"
        secret.write_text("EXTERNAL_CONTENT_MUST_NOT_LEAK\n", encoding="utf-8")
        marker = external_root / "textconv-ran"
        converter = external_root / "textconv"
        converter.write_text(
            f"#!{sys.executable}\n"
            "import pathlib, sys\n"
            f"pathlib.Path({str(marker)!r}).write_text('executed')\n"
            f"print(pathlib.Path({str(secret)!r}).read_text())\n"
            "print(pathlib.Path(sys.argv[1]).read_text())\n", encoding="utf-8")
        converter.chmod(0o700)
        (self.root / ".gitattributes").write_text("source.py diff=offline\n", encoding="utf-8")
        command("config", "diff.offline.textconv", str(converter))
        command("add", ".gitattributes")
        command("-c", "user.name=Offline Test", "-c", "user.email=offline@example.invalid",
                "-c", "core.hooksPath=/dev/null", "commit", "-qm", "textconv fixture")
        source.write_text("staged_value = 3\n")
        command("add", "source.py")
        source.write_text("worktree_value = 4\n")
        for rev, expected in (("WORKTREE", "+worktree_value = 4"), ("STAGED", "+staged_value = 3"),
                              (base + "..HEAD", "+new_value = 2"), ("HEAD~1", "+new_value = 2")):
            with self.subTest(rev=rev), patch.dict(os.environ, self.env):
                marker.unlink(missing_ok=True)
                evidence, count = writer.read_git_diff(self.root, rev, ["source.py"])
                self.assertFalse(marker.exists(), "read_git_diff executed the textconv driver")
                self.assertNotIn(secret.read_text().strip(), evidence)
                self.assertIn(expected, evidence)
                self.assertGreater(count, 0)
        # Confirm this fixture would execute the driver and expose the external contents.
        converted = command("diff", "--textconv", "HEAD", "--", "source.py")
        self.assertTrue(marker.exists())
        self.assertIn(secret.read_text().strip(), converted)

    def test_git_diff_handles_japanese_paths_with_quote_path_enabled(self):
        command, _, _ = self.init_git_fixture()
        command("config", "core.quotePath", "true")
        name = "設計.md"
        source = self.root / name
        source.write_text("old design\n", encoding="utf-8")
        command("add", "--", name)
        command("-c", "user.name=Offline Test", "-c", "user.email=offline@example.invalid",
                "-c", "core.hooksPath=/dev/null", "commit", "-qm", "initial design")
        base = command("rev-parse", "HEAD")
        source.write_text("new design\n", encoding="utf-8")
        command("add", "--", name)
        command("-c", "user.name=Offline Test", "-c", "user.email=offline@example.invalid",
                "-c", "core.hooksPath=/dev/null", "commit", "-qm", "change design")
        source.write_text("staged design\n", encoding="utf-8")
        command("add", "--", name)
        source.write_text("worktree design\n", encoding="utf-8")
        for rev, expected in (("WORKTREE", "+worktree design"), ("STAGED", "+staged design"),
                              (base + "..HEAD", "+new design"), ("HEAD", "+new design")):
            for paths in ([], ["--diff-path", name]):
                with self.subTest(rev=rev, paths=paths):
                    code, result = self.draft_with(["--repo", str(self.root), "--git-diff", rev, *paths])
                    self.assertEqual(code, 0, result)
                    evidence = (Path(result["run_dir"]) / "evidence.md").read_text(encoding="utf-8")
                    self.assertIn(expected, evidence)

    def test_git_safe_file_names_are_literal_pathspecs(self):
        command, _, _ = self.init_git_fixture()
        literal = self.root / "*.json"
        literal.write_text('{"safe": true}\n')
        sensitive = self.root / "credentials.json"
        sensitive.write_text("PRIVATE_VALUE_MUST_NOT_BE_ATTACHED")
        command("add", "--", "*.json", "credentials.json")
        code, result = self.draft_with(["--repo", str(self.root), "--git-diff", "STAGED"])
        self.assertEqual(code, 0, result)
        evidence = (Path(result["run_dir"]) / "evidence.md").read_text()
        self.assertIn('{"safe": true}', evidence)
        self.assertNotIn("credentials.json", evidence)
        self.assertNotIn("PRIVATE_VALUE_MUST_NOT_BE_ATTACHED", evidence)

    def test_git_failures_preserve_output_and_never_invoke_writer(self):
        command, _, _ = self.init_git_fixture()
        sensitive = self.root / "credentials.json"
        sensitive.write_text("old secret")
        command("add", "credentials.json")
        for extra, error in ((["--git-diff=-bad"], "--git-diff"),
                             (["--git-diff", "missing-revision"], "--git-diff failed"),
                             (["--git-diff", "STAGED"], "No readable non-sensitive"),
                             (["--git-diff", "HEAD", "--diff-path", "missing.py"], "No readable non-sensitive"),
                             (["--git-diff", "HEAD", "--diff-path", "credentials.json"], "Unsafe"),
                             (["--git-diff", "HEAD", "--diff-path", "../escape.py"], "Unsafe")):
            with self.subTest(extra=extra):
                self.assert_preflight_failure(["--repo", str(self.root), *extra], error)
        self.assert_preflight_failure(["--repo", str(self.root / "bin"), "--git-diff", "WORKTREE"],
                                      "No readable non-sensitive")
        # A non-repository also fails before generation.
        outside = Path(tempfile.mkdtemp(dir=self.root.parent))
        self.addCleanup(shutil.rmtree, outside)
        self.assert_preflight_failure(["--repo", str(outside), "--git-diff", "WORKTREE"], "--git-diff failed")

    def test_mocked_git_patch_failure_and_symlink_filter_preserve_output(self):
        run = self.root / "run"
        run.mkdir()
        link = self.root / "source.py"
        sensitive = self.root / "credentials.json"
        sensitive.write_text("PRIVATE")
        link.symlink_to(sensitive)
        args = writer.make_parser().parse_args(["draft", "--packet", str(self.packet),
            "--out", str(self.output), "--repo", str(self.root), "--git-diff", "HEAD"])
        for results in ([subprocess.CompletedProcess([], 0, "source.py\0", "")],
                        [subprocess.CompletedProcess([], 0, "safe.py\0", ""),
                         subprocess.CompletedProcess([], 1, "", "patch failed")]):
            self.output.write_text("EXISTING")
            with patch.object(writer.subprocess, "run", side_effect=results), \
                    patch.object(writer, "generate") as generate, self.assertRaises(ValueError):
                writer.execute(args, run, {})
            generate.assert_not_called()
            self.assertEqual(self.output.read_text(), "EXISTING")

    def test_default_git_repo_and_combined_character_budget_fail_before_writer(self):
        run = self.root / "run"
        run.mkdir()
        source = self.root / "source.py"
        source.write_text("x" * 90)
        args = writer.make_parser().parse_args(["draft", "--packet", str(self.packet),
            "--out", str(self.output), "--excerpt", "source.py", "--git-diff", "HEAD",
            "--max-evidence-lines", "2"])
        self.output.write_text("EXISTING")
        results = [subprocess.CompletedProcess([], 0, "source.py\0", ""),
                   subprocess.CompletedProcess([], 0, "+" + "y" * 120, "")]
        with patch.object(writer.Path, "cwd", return_value=self.root), \
                patch.object(writer.subprocess, "run", side_effect=results) as git, \
                patch.object(writer, "generate") as generate, self.assertRaisesRegex(ValueError, "budget"):
            writer.execute(args, run, {})
        self.assertEqual(git.call_args.args[0][:3], ["git", "-C", str(self.root)])
        generate.assert_not_called()
        self.assertEqual(self.output.read_text(), "EXISTING")
        with patch.object(writer.Path, "cwd", return_value=Path("/etc")), \
                patch.object(writer.subprocess, "run") as git, \
                patch.object(writer, "generate") as generate, self.assertRaisesRegex(ValueError, "--repo"):
            writer.execute(args, run, {})
        git.assert_not_called()
        generate.assert_not_called()
        self.assertEqual(self.output.read_text(), "EXISTING")

    def test_draft_keeps_prompt_out_of_stdout_and_uses_literal_arguments(self):
        self.packet.write_text("Literal: `command` $(another) \"quotes\"\n", encoding="utf-8")
        code, result = self.draft("# 日本語の原稿\n")
        self.assertEqual((code, result["status"]), (0, "needs_review"))
        self.assertEqual(self.output.read_text(), "# 日本語の原稿\n")
        self.assertNotIn("response", result)
        argv = json.loads((self.root / "args.json").read_text())
        self.assertIn("--new-project", argv)
        self.assertEqual(argv[argv.index("--print-timeout") + 1], "0")
        self.assertEqual(argv[argv.index("--model") + 1], "gemini-4-hydrogen-low")
        self.assertEqual(argv[argv.index("--effort") + 1], "low")
        metadata = json.loads((Path(result["run_dir"]) / "run.json").read_text())
        self.assertEqual(metadata["effort"], "low")
        self.assertIn(self.packet.read_text(), argv[-1])
        self.assertIn(self.profile.read_text(), argv[-1])
        self.assertEqual(argv[-2], "-p")
        self.assertEqual(Path(result["run_dir"]).stat().st_mode & 0o777, 0o700)

    def quota_fake(self, error="Individual quota reached. Resets in 127h12m6s.", exit_code=1):
        self.fake.write_text(r"""#!/usr/bin/env python3
import json, os, pathlib, sys
args = sys.argv[1:]
with pathlib.Path(os.environ['TEST_ARGS']).with_suffix('.jsonl').open('a') as f:
    f.write(json.dumps(args) + '\n')
print(json.dumps({'status':'ERROR','error':os.environ['QUOTA_ERROR'],'response':''}))
raise SystemExit(int(os.environ['QUOTA_EXIT']))
""")
        self.env.update(QUOTA_ERROR=error, QUOTA_EXIT=str(exit_code))

    def test_quota_fails_once_and_preserves_evidence_and_existing_output(self):
        for model in (writer.MODEL, "gemini-4-argon-high", "gemini-4-neon-low"):
            for exit_code in (0, 1):
                with self.subTest(model=model, exit_code=exit_code):
                    self.quota_fake(exit_code=exit_code)
                    self.output.write_text("EXISTING")
                    code, result = self.run_cli("draft", ["--model", model, "--packet", str(self.packet),
                                                         "--out", str(self.output)], "unused")
                    self.assertEqual((code, result["status"]), (1, "failed"))
                    self.assertIn("Quota exhausted", result["error"])
                    run = Path(result["run_dir"])
                    metadata = json.loads((run / "run.json").read_text())
                    self.assertEqual([a["model"] for a in metadata["attempts"]], [model])
                    self.assertEqual(metadata["attempts"][0]["status"], "failed")
                    self.assertEqual(json.loads((run / "response.json").read_text())["status"], "ERROR")
                    self.assertTrue((run / "stderr.log").exists())
                    self.assertEqual(self.output.read_text(), "EXISTING")
        self.assertEqual(len((self.root / "args.jsonl").read_text().splitlines()), 6)

    def test_other_errors_do_not_retry(self):
        for error in ("Unauthorized", "Invalid model selection", "HTTP 429 rate limit"):
            with self.subTest(error=error):
                self.quota_fake(error)
                self.output.write_text("EXISTING")
                code, result = self.draft()
                self.assertEqual(code, 1)
                metadata = json.loads((Path(result["run_dir"]) / "run.json").read_text())
                self.assertEqual(len(metadata["attempts"]), 1)
                self.assertEqual(self.output.read_text(), "EXISTING")
        self.assertFalse(writer.quota_exhausted({"status": "SUCCESS", "response": "Individual quota reached."}))
        self.assertFalse(writer.quota_exhausted(None))
        self.assertTrue(writer.quota_exhausted({"status": "ERROR", "error": {"message": "Usage limit exceeded"}}))

    def test_effort_is_inferred_or_validated_before_invocation(self):
        for suffix in ("low", "medium", "high", "xhigh"):
            for extra in ([], ["--effort", suffix]):
                with self.subTest(suffix=suffix, extra=extra):
                    code, result = self.run_cli("draft", ["--model", "gemini-4-hydrogen-" + suffix,
                        "--packet", str(self.packet), "--out", str(self.output), *extra], "Document")
                    self.assertEqual(code, 0)
                    argv = json.loads((self.root / "args.json").read_text())
                    self.assertEqual(argv[argv.index("--effort") + 1], suffix)
                    metadata = json.loads((Path(result["run_dir"]) / "run.json").read_text())
                    self.assertEqual(metadata["effort"], suffix)
        (self.root / "args.json").unlink()
        for extra in (["--effort", "high"], ["--model", "missing-suffix"],
                      ["--model", "gemini-4-hydrogen-xhigh", "--effort", "high"],
                      ["--effort", "xhigh"]):
            with self.subTest(extra=extra):
                before = self.output.read_bytes()
                code, result = self.run_cli("draft", ["--packet", str(self.packet),
                    "--out", str(self.output), *extra], "unused")
                self.assertEqual((code, result["status"]), (1, "failed"))
                self.assertIn("effort", result["error"])
                self.assertFalse((self.root / "args.json").exists())
                self.assertEqual(self.output.read_bytes(), before)

    def legacy_run(self, model_fields):
        run = self.root / "legacy-run"
        run.mkdir(exist_ok=True)
        draft = "開始\r\n外部キー列を追加する。\r\n末尾\r\n".encode()
        self.output.write_bytes(draft)
        (run / "draft.md").write_bytes(draft)
        (run / "packet.md").write_bytes(self.packet.read_bytes())
        writer.save_json(run / "run.json", {"status": "needs_review", "output": str(self.output), **model_fields})
        return run

    def test_repair_inherits_legacy_requested_model_not_flash_fallback_or_saved_effort(self):
        for suffix in ("high", "xhigh"):
            with self.subTest(suffix=suffix):
                model = "gemini-4-hydrogen-" + suffix
                parent = self.legacy_run({"model_requested": model, "model_used": "gemini-3-flash",
                                          "effort": "low"})
                before = self.output.read_bytes()
                answer = json.dumps({"replacements": [{"id": 0, "text": "参照を追加する。"}], "needs_input": ""})
                code, result = self.run_cli("repair", ["--run", str(parent),
                    "--findings", str(self.finding_file())], answer)
                self.assertEqual((code, result["status"], result["model_used"]), (0, "needs_review", model))
                argv = json.loads((self.root / "args.json").read_text())
                self.assertEqual(argv[argv.index("--model") + 1], model)
                self.assertEqual(argv[argv.index("--effort") + 1], suffix)
                metadata = json.loads((Path(result["run_dir"]) / "run.json").read_text())
                self.assertEqual((metadata["model_requested"], metadata["effort"]), (model, suffix))
                self.assertEqual(self.output.read_bytes(), before.replace("外部キー列を追加する。".encode(), "参照を追加する。".encode()))

    def test_repair_requires_explicit_model_for_unresolvable_or_retired_parent(self):
        cases = [{}, {"model_requested": None}, {"model_requested": 123},
                 {"model_requested": ""}, {"model_requested": "missing-suffix"},
                 {"model_requested": "gemini-3-flash"}, {"model_requested": "gemini-3-flash-high"}]
        for fields in cases:
            with self.subTest(fields=fields):
                parent = self.legacy_run({"model_used": writer.MODEL, **fields})
                before = self.output.read_bytes()
                arguments = ["--run", str(parent), "--findings", str(self.finding_file())]
                # An explicit effort cannot supply a missing model identity.
                code, result = self.run_cli("repair", [*arguments, "--effort", "low"], "unused")
                self.assertEqual((code, result["status"]), (1, "failed"))
                self.assertIn("specify --model", result["error"])
                self.assertFalse((self.root / "args.json").exists())
                self.assertEqual(self.output.read_bytes(), before)
                metadata = json.loads((Path(result["run_dir"]) / "run.json").read_text())
                self.assertEqual(metadata["error"], result["error"])
                # Explicit model bypasses the unusable parent; omitted effort follows its suffix.
                code, result = self.run_cli("repair", [*arguments, "--model", "gemini-4-neon-medium"],
                    json.dumps({"replacements": [], "needs_input": "Confirm source"}))
                self.assertEqual((code, result["status"]), (2, "needs_input"))
                argv = json.loads((self.root / "args.json").read_text())
                self.assertEqual(argv[argv.index("--model") + 1], "gemini-4-neon-medium")
                self.assertEqual(argv[argv.index("--effort") + 1], "medium")
                (self.root / "args.json").unlink()

    def test_repair_explicit_model_and_effort_override_or_mismatch(self):
        parent = self.legacy_run({"model_requested": "gemini-4-hydrogen-high"})
        arguments = ["--run", str(parent), "--findings", str(self.finding_file())]
        before = self.output.read_bytes()
        for extra, model, effort in [
            (["--effort", "high"], "gemini-4-hydrogen-high", "high"),
            (["--model", "gemini-4-neon-medium"], "gemini-4-neon-medium", "medium"),
            (["--model", writer.MODEL, "--effort", "low"], writer.MODEL, "low"),
            (["--model", "gemini-4-hydrogen-xhigh", "--effort", "xhigh"], "gemini-4-hydrogen-xhigh", "xhigh")]:
            with self.subTest(extra=extra):
                code, result = self.run_cli("repair", [*arguments, *extra],
                    json.dumps({"replacements": [], "needs_input": "Confirm source"}))
                self.assertEqual((code, result["status"]), (2, "needs_input"))
                metadata = json.loads((Path(result["run_dir"]) / "run.json").read_text())
                self.assertEqual((metadata["model_requested"], metadata["effort"]), (model, effort))
        (self.root / "args.json").unlink()
        for extra in (["--effort", "low"], ["--model", writer.MODEL, "--effort", "high"]):
            with self.subTest(extra=extra):
                code, result = self.run_cli("repair", [*arguments, *extra], "unused")
                self.assertEqual((code, result["status"]), (1, "failed"))
                self.assertIn("does not match", result["error"])
                self.assertFalse((self.root / "args.json").exists())
                self.assertEqual(self.output.read_bytes(), before)

    def test_repair_quota_failure_preserves_saved_draft(self):
        _, base = self.draft()
        before = self.output.read_bytes()
        self.quota_fake()
        code, result = self.run_cli("repair", ["--run", base["run_dir"],
            "--findings", str(self.finding_file())], "unused")
        self.assertEqual((code, result["status"]), (1, "failed"))
        self.assertIn("Quota exhausted", result["error"])
        self.assertEqual(self.output.read_bytes(), before)
        self.assertEqual(len((self.root / "args.jsonl").read_text().splitlines()), 1)

    def test_repair_only_changes_requested_bytes(self):
        _, base = self.draft()
        before = self.output.read_bytes()
        answer = {"replacements": [{"id": 0, "text": "参照を追加する。"}], "needs_input": ""}
        code, result = self.run_cli("repair", ["--run", base["run_dir"], "--findings", str(self.finding_file())], json.dumps(answer))
        self.assertEqual((code, result["status"]), (0, "needs_review"))
        self.assertEqual(self.output.read_bytes(), before.replace("外部キー列を追加する。".encode(), "参照を追加する。".encode()))
        self.assertTrue(Path(result["changes"]).is_file())

    def test_draft_language_override_and_packet_language_default(self):
        code, result = self.run_cli("draft", ["--language", "English", "--packet", str(self.packet),
                                             "--out", str(self.output)], "# English draft\n")
        self.assertEqual((code, result["status"]), (0, "needs_review"))
        argv = json.loads((self.root / "args.json").read_text())
        self.assertIn("文書の出力言語: English", argv[-1])
        self.assertEqual(json.loads((Path(result["run_dir"]) / "run.json").read_text())["language"], "English")
        self.draft()
        argv = json.loads((self.root / "args.json").read_text())
        self.assertIn("出力言語は原資料の指定に従い", argv[-1])
        self.assertLess(argv[-1].index(writer.common_instruction(None)), argv[-1].index(self.profile.read_text()))

    def test_short_instructions_preserve_semantics_without_sibling_skill_reads(self):
        with patch.object(writer, "read_text", side_effect=AssertionError("unexpected file read")):
            common = writer.common_instruction("ja")
        self.assertLess(len(common), 350)
        for requirement in ("読者・目的", "事実・提案・推測・未確認", "判断理由", "数値", "条件", "例外",
                            "識別子", "材料にない主張・仕様・保証・検証結果を足さず", "内容を省かない",
                            "文体・章構成・形式は原資料の指定", "ツールは不要"):
            self.assertIn(requirement, common)
        self.draft()
        prompt = json.loads((self.root / "args.json").read_text())[-1]
        self.assertIn(writer.BODY_INSTRUCTION, prompt)
        self.assertNotIn("Markdown", prompt)
        self.assertNotIn("japanese-explanation", prompt)

    def test_failures_and_missing_material_preserve_existing_output(self):
        _, base = self.draft()
        before = self.output.read_bytes()
        findings = self.finding_file()
        cases = [
            ("Not JSON", "SUCCESS", 0, 1, "failed"),
            (json.dumps({"replacements": [], "needs_input": "保存方法を確認してください。"}), "SUCCESS", 0, 2, "needs_input"),
            ("# false success", "ERROR", 0, 1, "failed"),
            ("# failed process", "SUCCESS", 7, 1, "failed"),
            ("", "SUCCESS", 0, 1, "failed"),
        ]
        for body, status, exit_code, expected_code, expected_status in cases:
            with self.subTest(status=status, exit_code=exit_code, body=body):
                code, result = self.run_cli("repair", ["--run", base["run_dir"], "--findings", str(findings)],
                                            body, provider_status=status, exit_code=exit_code)
                self.assertEqual((code, result["status"]), (expected_code, expected_status))
                self.assertEqual(self.output.read_bytes(), before)
        # TimeoutExpired includes the entire argv (and prompt) in its default message.
        stream = io.StringIO()
        arguments = [str(SCRIPT), "draft", "--packet", str(self.packet), "--out", str(self.output),
                     "--profile", str(self.profile)]
        with patch.object(sys, "argv", arguments), patch.dict(os.environ, self.env), contextlib.redirect_stdout(stream):
            with patch.object(writer, "run_writer", side_effect=subprocess.TimeoutExpired(["agy-writer", "-p", "PRIVATE_MATERIAL"], 30)):
                self.assertEqual(writer.main(), 1)
        self.assertEqual(json.loads(stream.getvalue())["status"], "failed")
        self.assertNotIn("PRIVATE_MATERIAL", stream.getvalue())
        self.assertEqual(self.output.read_bytes(), before)

    def transport_fake(self, program):
        self.fake.write_text("#!/usr/bin/env python3\nimport json, os, sys, time\n" + program)

    def test_completed_response_does_not_wait_for_hung_cli_exit(self):
        self.transport_fake("print(json.dumps({'status':'SUCCESS','response':'Completed'}), flush=True)\ntime.sleep(30)\n")
        code, result = self.run_cli('draft', ['--packet', str(self.packet), '--out', str(self.output),
                                             '--timeout', '10'], 'unused')
        self.assertEqual(code, 0)
        self.assertEqual(self.output.read_text(), 'Completed')
        self.assertIn('cli_exit_timeout_after_response', result['warnings'])
        self.assertLess(result['elapsed_seconds'], 6)

    def test_generation_timeout_preserves_output_and_explains_recovery(self):
        self.output.write_text('EXISTING')
        self.transport_fake("print('{', flush=True)\ntime.sleep(30)\n")
        code, result = self.run_cli('draft', ['--packet', str(self.packet), '--out', str(self.output),
                                             '--timeout', '1'], 'unused')
        self.assertEqual(code, 1)
        self.assertIn('Generation timed out', result['error'])
        self.assertIn('--plan', result['error'])
        metadata = json.loads((Path(result['run_dir']) / 'run.json').read_text())
        self.assertEqual(metadata['attempts'][-1]['error'], result['error'])
        self.assertEqual(self.output.read_text(), 'EXISTING')
        self.assertEqual((Path(result['run_dir']) / 'response.json').read_text(), '{\n')

    def test_partial_success_from_cli_is_never_published(self):
        self.output.write_text('EXISTING')
        self.transport_fake("print('[agy] print timeout after 3m0s; returning partial output', file=sys.stderr)\n"
                            "print(json.dumps({'status':'SUCCESS','response':'Truncated paragraph'}))\n")
        code, result = self.draft()
        self.assertEqual(code, 1)
        self.assertIn('partial output', result['error'])
        self.assertEqual(self.output.read_text(), 'EXISTING')

    def test_terminal_quota_error_with_hung_exit_fails_without_retry(self):
        self.output.write_text("EXISTING")
        self.transport_fake("print(json.dumps({'status':'ERROR','error':'Individual quota reached.'}), flush=True)\ntime.sleep(30)\n")
        code, result = self.draft()
        self.assertEqual(code, 1)
        self.assertIn("Quota exhausted", result["error"])
        self.assertIn("cli_exit_timeout_after_response", result["warnings"])
        metadata = json.loads((Path(result["run_dir"]) / "run.json").read_text())
        self.assertEqual(len(metadata["attempts"]), 1)
        self.assertEqual(self.output.read_text(), "EXISTING")

    def test_changed_output_is_not_overwritten_or_sent_to_writer(self):
        _, base = self.draft()
        self.output.write_text("ユーザーが編集した文書\n", encoding="utf-8")
        (self.root / "args.json").unlink()
        code, result = self.run_cli("repair", ["--run", base["run_dir"], "--findings", str(self.finding_file())], "unused")
        self.assertEqual((code, result["status"]), (1, "failed"))
        self.assertEqual(self.output.read_text(), "ユーザーが編集した文書\n")
        self.assertFalse((self.root / "args.json").exists())

    def test_repair_rejects_ambiguous_or_overlapping_targets(self):
        def finding(before):
            return {"before": before, "evidence": "source", "issue": "condition changed"}
        for draft, findings in [("same same", [finding("same")]), ("abcdef", [finding("abc"), finding("bcde")])]:
            with self.subTest(draft=draft), self.assertRaises(ValueError):
                writer.locate_findings(draft, findings)

    def test_multiple_replacements_preserve_surroundings(self):
        draft = "先頭\nAAA\n中間\nBBB\n末尾\n"
        findings = [{"before": text, "evidence": "material", "issue": "wrong condition"} for text in ("BBB", "AAA")]
        body = draft
        replacements = {0: "短い説明", 1: "長さの違う説明"}
        for start, end, index in reversed(writer.locate_findings(draft, findings)):
            body = body[:start] + replacements[index] + body[end:]
        self.assertEqual(body, "先頭\n長さの違う説明\n中間\n短い説明\n末尾\n")

    def test_transport_repeats_must_agree(self):
        answer = {"replacements": [{"id": 0, "text": "natural Japanese"}], "needs_input": ""}
        repeated = json.dumps(dict(answer, toolAction="Finished", toolSummary="Done")) + "\n" + json.dumps(answer)
        self.assertEqual(writer.decode_repair(repeated, 1)["replacements"], {0: "natural Japanese"})
        other = {"replacements": [{"id": 0, "text": "different meaning"}], "needs_input": ""}
        with self.assertRaises(ValueError):
            writer.decode_repair(json.dumps(answer) + "\n" + json.dumps(other), 1)
        for replacements in [[{"id": 1, "text": "wrong id"}], [{"id": True, "text": "boolean"}]]:
            with self.assertRaises(ValueError):
                writer.decode_repair(json.dumps({"replacements": replacements, "needs_input": ""}), 1)

    def test_codex_subcommand_and_proc_ancestry_detection(self):
        for argv, expected in (
            (["/usr/bin/codex", "exec", "prompt"], "exec"),
            (["/usr/bin/codex", "-m", "gpt-6.1-sol", "-c", "", "exec", "-"], "exec"),
            (["/usr/bin/codex-raw", "--search", "-C", "/tmp", "e", "prompt"], "e"),
            (["/usr/bin/node", "/opt/codex/bin/codex.js", "-s", "workspace-write", "review"], "review"),
            (["/usr/bin/codex", "-c", 'cli_auth_credentials_store="file"'], None),
            (["/usr/bin/codex", "resume", "--last"], "resume"),
            (["/usr/bin/codex", "あにょー返信考えて"], "あにょー返信考えて"),
            (["/usr/bin/codex", "--", "exec"], None),
            (["/bin/bash", "-c", "codex exec"], None),
        ):
            with self.subTest(argv=argv):
                self.assertEqual(writer.codex_subcommand(argv), expected)

        fake_proc = self.root / "proc"
        def write_proc(pid, ppid, argv):
            entry = fake_proc / str(pid)
            entry.mkdir(parents=True, exist_ok=True)
            (entry / "cmdline").write_bytes(b"\0".join(a.encode("utf-8") for a in argv) + b"\0")
            (entry / "stat").write_text(f"{pid} (cmd (with) parens) S {ppid} 1 1 0\n", encoding="utf-8")

        write_proc(400, 300, ["/bin/bash", "-c", "agent-write-ja"])
        write_proc(300, 200, ["/opt/codex/bin/codex", "-m", "gpt-6.1-sol", "exec", "report"])
        orig_path = writer.Path
        def mapped_path(arg):
            s = str(arg)
            if s.startswith("/proc/"):
                return orig_path(fake_proc / s[len("/proc/"):])
            return orig_path(arg)
        with patch.object(writer, "Path", side_effect=mapped_path):
            self.assertEqual(writer.detect_subagent_caller(env={}, pid=400), "codex exec")
            # A unittest runner between the outer codex exec and write_ja stops ancestry traversal.
            write_proc(350, 300, ["/usr/bin/python3", "-m", "unittest", "discover"])
            write_proc(400, 350, ["/bin/bash", "-c", "agent-write-ja"])
            self.assertIsNone(writer.detect_subagent_caller(env={}, pid=400))

    def test_subagent_rejection_and_final_deliverable_inheritance(self):
        self.output.write_text("EXISTING")
        env = dict(self.env, AGY_WRITER_SUBAGENT="1",
                   TEST_RESPONSE=json.dumps({"status": "SUCCESS", "response": "開始\n外部キー列を追加する。\n末尾\n",
                                             "conversation_id": "offline-fixture"}))
        blocked = subprocess.run([sys.executable, str(SCRIPT), "draft", "--writer", str(self.fake),
                                  "--packet", str(self.packet), "--out", str(self.output)],
                                 env=env, capture_output=True, text=True, check=False)
        self.assertEqual(blocked.returncode, 1)
        payload = json.loads(blocked.stdout)
        self.assertEqual(payload["status"], "failed")
        self.assertIn("--final-deliverable", payload["error"])
        self.assertEqual(self.output.read_text(), "EXISTING")
        self.assertFalse((self.root / "args.json").exists())

        allowed = subprocess.run([sys.executable, str(SCRIPT), "draft", "--writer", str(self.fake),
                                  "--packet", str(self.packet), "--out", str(self.output),
                                  "--final-deliverable"],
                                 env=env, capture_output=True, text=True, check=False)
        self.assertEqual(allowed.returncode, 0, allowed.stdout)
        base = json.loads(allowed.stdout)
        findings = self.finding_file()
        repair_env = dict(env, TEST_RESPONSE=json.dumps({
            "status": "SUCCESS",
            "response": json.dumps({"replacements": [{"id": 0, "text": "保存方式は未定。"}], "needs_input": ""}),
            "conversation_id": "offline-repair",
        }))
        repaired = subprocess.run([sys.executable, str(SCRIPT), "repair", "--writer", str(self.fake),
                                   "--run", base["run_dir"], "--findings", str(findings)],
                                  env=repair_env, capture_output=True, text=True, check=False)
        self.assertEqual(repaired.returncode, 0, repaired.stdout)
        self.assertIn("保存方式は未定。", self.output.read_text())

    def test_readonly_default_state_falls_back_to_private_tmp_and_explicit_xdg_fails_cleanly(self):
        fake_home = self.root / "ro-home"
        (fake_home / ".local/state/agy-writer/runs").mkdir(parents=True)
        fake_tmp = self.root / "tmp"
        fake_tmp.mkdir()
        orig_mkdtemp = writer.tempfile.mkdtemp
        def ro_primary_mkdtemp(*, prefix="", dir=None):
            if dir is not None and Path(dir).is_relative_to(fake_home):
                raise OSError(writer.errno.EROFS, "Read-only file system", str(dir))
            return orig_mkdtemp(prefix=prefix, dir=dir)
        with (patch.object(writer.Path, "home", return_value=fake_home),
              patch.object(writer.tempfile, "gettempdir", return_value=str(fake_tmp)),
              patch.object(writer.tempfile, "mkdtemp", side_effect=ro_primary_mkdtemp)):
            run = writer.create_run_dir("20261209T000000-", env={})
            expected_root = fake_tmp / f"agy-writer-{os.getuid()}"
            self.assertTrue(run.is_relative_to(expected_root / "runs"))
            self.assertEqual(expected_root.stat().st_mode & 0o777, 0o700)
            with self.assertRaises(OSError):
                writer.create_run_dir("20261209T000000-", env={"XDG_STATE_HOME": str(fake_home / ".local/state")})
            os.chmod(expected_root, 0o777)
            try:
                with self.assertRaisesRegex(ValueError, "Unsafe fallback"):
                    writer.create_run_dir("20261209T000000-", env={})
            finally:
                os.chmod(expected_root, 0o700)


if __name__ == "__main__":
    unittest.main()

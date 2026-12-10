"""Offline public-CLI checks for chapter isolation, assembly and safe repair."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SCRIPT = Path(__file__).with_name("write_ja.py")
FAKE = """#!/usr/bin/env python3
import json, os, pathlib, sys, time
prompt = sys.argv[-1]
phase = 'repair' if '\"replacements\"' in prompt else 'write'
tag = 'A' if 'A_ONLY' in prompt else ('B' if 'B_ONLY' in prompt else 'single')
event = {'argv':sys.argv[1:], 'phase':phase, 'tag':tag}
pathlib.Path(os.environ['EVENTS'], str(os.getpid())+'.json').write_text(json.dumps(event))
if os.environ.get('QUOTA_ERROR'):
    print(json.dumps({'status':'ERROR','error':'Individual quota reached.','response':''}))
    raise SystemExit(1)
if tag == 'B':
    time.sleep(0.03)
if os.environ.get('MODIFY_OUTPUT'):
    pathlib.Path(os.environ['MODIFY_OUTPUT']).write_text('USER EDIT')
if os.environ.get('FAIL_TAG') == tag and phase == 'write':
    raise SystemExit(9)
if phase == 'repair':
    body = json.dumps({'replacements':[{'id':0,'text':'fixed A'}],'needs_input':''})
else:
    body = '## '+tag+'\\r\\n\\r\\n'+'initial '+tag+'\\r\\n'
print(json.dumps({'status':'SUCCESS','response':body,'conversation_id':str(os.getpid())}))
"""


class ChapterTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="writer chapters ")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.events = self.root / "events"
        self.events.mkdir()
        self.packet = self.root / "packet.md"
        fence = chr(96) * 3
        self.packet.write_text("# Packet\nPREFACE_SHARED\n\n## Reader\nREADER_SHARED\n\n"
                               "## Alpha\nA_ONLY\n" + fence + "\n## Example heading\n" + fence +
                               "\n\n## Beta\nB_ONLY\n", encoding="utf-8")
        self.plan = self.root / "plan.json"
        self.definition = {"title": "Document", "shared": ["Reader"], "chapters": [
            {"title": "Second first", "sections": ["Beta"]},
            {"title": "First second", "sections": ["Alpha"], "target_chars": 1000}]}
        self.plan.write_text(json.dumps(self.definition))
        self.output = self.root / "literal $(text) draft.md"
        self.fake = self.root / "fake-writer"
        self.fake.write_text(FAKE, encoding="utf-8")
        self.fake.chmod(0o700)
        bin_dir = self.root / "bin"
        bin_dir.mkdir()
        (bin_dir / "python3").symlink_to(sys.executable)
        self.env = dict(os.environ, PATH=str(bin_dir), XDG_STATE_HOME=str(self.root / "state"), EVENTS=str(self.events))

    def invoke(self, *, plan=True, extra=(), environment=None, operation="chapters"):
        args = [sys.executable, str(SCRIPT), operation, "--writer", str(self.fake)]
        if operation == "chapters":
            args += ["--packet", str(self.packet), "--out", str(self.output)]
            if plan:
                args += ["--plan", str(self.plan)]
        result = subprocess.run(args + list(extra), env=dict(self.env, **(environment or {})),
                                capture_output=True, text=True, check=False)
        self.assertEqual(result.stderr, "")
        return result.returncode, json.loads(result.stdout)

    def calls(self):
        return [json.loads(p.read_text()) for p in self.events.glob("*.json")]

    def test_chapters_and_chained_repairs_inherit_spec_and_evidence(self):
        original = self.packet.read_text()
        raw = "<writing_spec>INLINE_SPEC_ONLY</writing_spec>\n" + original
        self.packet.write_text(raw)
        spec = self.root / "spec.md"
        spec.write_text("FILE_SPEC_ONLY")
        source = self.root / "source.py"
        source.write_text("state = 'ready'\n")
        code, base = self.invoke(extra=["--spec", str(spec), "--repo", str(self.root),
                                        "--excerpt", "source.py:1-99"],
                                 environment={"AGY_WRITER_SUBAGENT": "1"})
        self.assertEqual((code, base["status"]), (1, "failed"))
        self.assertEqual(self.calls(), [])
        code, base = self.invoke(extra=["--spec", str(spec), "--repo", str(self.root),
                                        "--excerpt", "source.py:1-99", "--final-deliverable"],
                                 environment={"AGY_WRITER_SUBAGENT": "1"})
        self.assertEqual(code, 0, base)
        run = Path(base["run_dir"])
        expected_spec = "FILE_SPEC_ONLY\n\nINLINE_SPEC_ONLY"
        expected_evidence = "--- source.py:1-1 ---\n1: state = 'ready'"
        self.assertEqual((run / "packet_raw.md").read_text(), raw)
        material = (run / "packet.md").read_text()
        self.assertEqual(material, "\n" + original)
        for call in self.calls():
            prompt = call["argv"][-1]
            self.assertLess(prompt.index("<writing_spec>"), prompt.index("原資料:"))
            self.assertIn(expected_spec + "\n</writing_spec>", prompt)
            self.assertIn(expected_evidence + "\n</code_evidence>", prompt)
            self.assertNotIn("INLINE_SPEC_ONLY", prompt.split("原資料:", 1)[1].split("<code_evidence>")[0])
        findings = self.root / "findings.json"
        # The live inputs can change; repair must retain the captured attachments.
        self.packet.write_text("CHANGED_PACKET")
        spec.write_text("CHANGED_SPEC")
        source.unlink()
        for before in ("initial A", "fixed A"):
            findings.write_text(json.dumps([{"before": before, "evidence": "Original condition",
                                             "issue": "Condition changed"}]))
            code, result = self.invoke(operation="repair", extra=["--run", str(run), "--findings", str(findings)],
                                       environment={"AGY_WRITER_SUBAGENT": "1"})
            self.assertEqual((code, result["status"]), (0, "needs_review"))
            run = Path(result["run_dir"])
            self.assertEqual((run / "packet.md").read_text(), material)
            self.assertEqual((run / "spec.md").read_text(), expected_spec)
            self.assertEqual((run / "evidence.md").read_text(), expected_evidence)
            prompt = (run / "prompt.md").read_text()
            self.assertIn(expected_spec + "\n</writing_spec>\n\n原資料:\n" + material, prompt)
            self.assertIn(expected_evidence + "\n</code_evidence>", prompt)
            self.assertNotIn("<writing_spec>", prompt.split("原資料:", 1)[1])

    def test_chapter_preflight_and_attachment_errors_never_spawn_writers(self):
        original = self.packet.read_text()
        source = self.root / "source.py"
        source.write_text("one\ntwo\n")
        sensitive = self.root / "credentials.json"
        sensitive.write_text("PRIVATE")
        binary = self.root / "binary.py"
        binary.write_bytes(b"\xff")
        link = self.root / "linked.py"
        link.symlink_to(sensitive)
        cases = [
            ("追加調査は必要最小限\n" + original, []),
            ("<writing_spec>unclosed\n" + original, []),
            ("<writing_spec></writing_spec>\n" + original, []),
            ("<writing_spec>spec only</writing_spec>", []),
            ("\n".join(f"この処理の状態と条件を具体的に説明する文章その{i}です。" for i in range(6)), []),
            (original, ["--spec", str(self.output)]),
            (original, ["--repo", str(self.root / "missing")]),
            (original, ["--excerpt", str(source) + ":0-1"]),
            (original, ["--excerpt", str(source) + ":3-4"]),
            (original, ["--excerpt", str(source) + ":1-x"]),
            (original, ["--excerpt", str(self.root / "missing.py")]),
            (original, ["--excerpt", str(sensitive)]),
            (original, ["--excerpt", str(link)]),
            (original, ["--excerpt", str(binary)]),
            (original, ["--excerpt", str(self.output)]),
            (original, ["--excerpt", str(source), "--max-evidence-lines", "1"]),
            (original, ["--max-evidence-lines", "0"]),
            (original, ["--max-evidence-lines", "1001"]),
            (original, ["--git-diff=-option"]),
            (original, ["--diff-path="]),
            (original, ["--diff-path=-option"]),
            (original, ["--git-diff", "HEAD", "--repo", str(self.root), "--diff-path", "credentials.json"]),
            (original, ["--git-diff", "HEAD", "--repo", str(self.root), "--diff-path", "../escape.py"]),
        ]
        self.output.write_text("EXISTING")
        for packet, extra in cases:
            with self.subTest(packet=packet[:50], extra=extra):
                self.packet.write_text(packet)
                code, result = self.invoke(extra=extra)
                self.assertEqual((code, result["status"]), (1, "failed"))
                self.assertEqual(self.output.read_text(), "EXISTING")
                self.assertEqual(self.calls(), [])
        source.write_text("x" * 121)
        self.packet.write_text(original)
        code, result = self.invoke(extra=["--excerpt", str(source), "--max-evidence-lines", "1"])
        self.assertEqual((code, result["status"]), (1, "failed"))
        self.assertIn("budget", result["error"])
        self.assertEqual(self.output.read_text(), "EXISTING")
        self.assertEqual(self.calls(), [])

    def test_chapter_prose_bypass_and_quoted_material(self):
        prose = "\n".join(f"この処理の状態と条件を具体的に説明する文章その{i}です。" for i in range(6))
        self.packet.write_text(prose)
        code, result = self.invoke(plan=False, extra=["--allow-prose-packet"])
        self.assertEqual((code, result["status"]), (0, "needs_review"))
        self.packet.write_text("\n".join("> " + line for line in prose.splitlines()))
        self.assertEqual(self.invoke(plan=False)[0], 0)

    def test_chapter_git_evidence_and_failures_use_no_live_services(self):
        git = self.root / "bin" / "git"
        git.write_text("#!/usr/bin/env python3\n"
                       "import os, sys\n"
                       "if '--name-only' in sys.argv:\n"
                       "    val = os.environ.get('GIT_NAMES', 'source.py')\n"
                       "    sys.stdout.write(val + ('\\0' if val else ''))\n"
                       "else:\n"
                       "    print('@@ patch @@\\n+state = 1')\n"
                       "    raise SystemExit(int(os.environ.get('GIT_PATCH_EXIT', '0')))\n")
        git.chmod(0o700)
        extra = ["--repo", str(self.root), "--git-diff", "WORKTREE"]
        code, base = self.invoke(extra=extra)
        self.assertEqual((code, base["status"]), (0, "needs_review"))
        evidence = (Path(base["run_dir"]) / "evidence.md").read_text()
        self.assertEqual(evidence, "--- git-diff (WORKTREE) ---\n@@ patch @@\n+state = 1")
        for call in self.calls():
            self.assertIn(evidence + "\n</code_evidence>", call["argv"][-1])
        for event in self.events.glob("*.json"):
            event.unlink()
        source = self.root / "source.py"
        source.write_text("one\n")
        self.output.write_text("EXISTING")
        for more, env, error in (([], {"GIT_NAMES": "credentials.json"}, "No readable non-sensitive"),
                                 ([], {"GIT_NAMES": "../escape.py"}, "No readable non-sensitive"),
                                 ([], {"GIT_NAMES": "source.png"}, "No readable non-sensitive"),
                                 ([], {"GIT_PATCH_EXIT": "1"}, "--git-diff failed"),
                                 (["--excerpt", "source.py", "--max-evidence-lines", "2"], {}, "budget")):
            with self.subTest(more=more, env=env):
                code, result = self.invoke(extra=extra + more, environment=env)
                self.assertEqual((code, result["status"]), (1, "failed"))
                self.assertIn(error, result["error"])
                self.assertEqual(self.output.read_text(), "EXISTING")
                self.assertEqual(self.calls(), [])

    def test_chapter_quota_fails_without_retry_or_replacing_output(self):
        self.output.write_text("EXISTING")
        code, result = self.invoke(environment={"QUOTA_ERROR": "1"})
        self.assertEqual((code, result["status"]), (1, "failed"))
        self.assertEqual(len(self.calls()), 2)
        self.assertIn("Quota exhausted", result["error"])
        self.assertEqual(self.output.read_text(), "EXISTING")
        run = Path(result["run_dir"])
        for phase_run in run.glob("chapter-*/write/run.json"):
            self.assertEqual(len(json.loads(phase_run.read_text())["attempts"]), 1)
            self.assertTrue(phase_run.with_name("response.json").exists())

    def test_single_writer_per_chapter_preserve_order_and_isolate_material(self):
        code, result = self.invoke()
        self.assertEqual((code, result["status"], result["chapters"], result["review_mode"]),
                         (0, "needs_review", 2, "continue"))
        final = self.output.read_bytes()
        self.assertLess(final.index(b"initial B"), final.index(b"initial A"))
        self.assertFalse(list(Path(result["run_dir"]).glob("chapter-*/edit")))
        calls = self.calls()
        self.assertEqual(len(calls), 2)
        self.assertEqual(sorted((x["tag"], x["phase"]) for x in calls),
                         [("A", "write"), ("B", "write")])
        for call in calls:
            argv = call["argv"]
            self.assertIn("--new-project", argv)
            self.assertIn("PREFACE_SHARED", argv[-1])
            self.assertIn("READER_SHARED", argv[-1])
            self.assertNotIn("B_ONLY" if call["tag"] == "A" else "A_ONLY", argv[-1])
            self.assertEqual(argv[argv.index("--effort") + 1], "low")
        run = Path(result["run_dir"])
        self.assertEqual((run / "packet.md").read_bytes(), self.packet.read_bytes())
        self.assertEqual((run / "draft.md").read_bytes(), final)
        self.assertEqual(run.stat().st_mode & 0o777, 0o700)
        record = json.loads((run / "run.json").read_text())
        self.assertEqual([x["title_hint"] for x in record["chapter_results"]],
                         ["Second first", "First second"])
        self.assertNotIn("chapter_results", result)

    def test_invalid_plan_does_not_invoke_models_or_change_existing_output(self):
        cases = [
            {"title": "Doc", "chapters": [{"title": "A", "sections": ["Alpha"]}]},
            {"title": "Doc", "shared": ["Reader"], "chapters": [
                {"title": "A", "sections": ["Alpha", "Beta"]},
                {"title": "B", "sections": ["Beta"]}]},
            {"title": "Doc", "shared": ["Reader"], "chapters": [{"title": "A", "sections": ["Missing"]}]},
            {"title": "Doc", "chapters": []},
        ]
        self.output.write_text("EXISTING")
        for plan in cases:
            with self.subTest(plan=plan):
                self.plan.write_text(json.dumps(plan))
                code, result = self.invoke()
                self.assertEqual((code, result["status"]), (1, "failed"))
                self.assertEqual(self.output.read_text(), "EXISTING")
                self.assertEqual(self.calls(), [])

    def test_failed_chapter_does_not_publish_successful_siblings(self):
        self.output.write_text("EXISTING")
        code, result = self.invoke(environment={"FAIL_TAG": "B"})
        self.assertEqual((code, result["status"]), (1, "failed"))
        self.assertEqual(self.output.read_text(), "EXISTING")
        self.assertIn("write failed", result["error"])
        self.assertIn("exited with 9", result["error"])
        run = Path(result["run_dir"])
        self.assertTrue((run / "chapter-02/write/draft.md").exists())
        self.assertFalse((run / "draft.md").exists())

    def test_user_edit_during_generation_is_preserved(self):
        self.output.write_text("EXISTING")
        code, result = self.invoke(environment={"MODIFY_OUTPUT": str(self.output)})
        self.assertEqual((code, result["status"]), (1, "failed"))
        self.assertEqual(self.output.read_text(), "USER EDIT")
        self.assertIn("Output changed", result["error"])
        self.assertEqual(len(list(Path(result["run_dir"]).glob("chapter-*/write/draft.md"))), 2)

    def test_one_chapter_without_plan_accepts_an_unstructured_short_packet(self):
        self.packet.write_text("A short PR description with fixed facts.")
        code, result = self.invoke(plan=False)
        self.assertEqual((code, result["status"], result["chapters"]), (0, "needs_review", 1))
        self.assertEqual(len(self.calls()), 1)
        self.assertIn(b"initial single", self.output.read_bytes())

    def test_output_language_reaches_every_writer_and_later_repair(self):
        _, base = self.invoke(extra=["--language", "en"])
        for call in self.calls():
            prompt = call["argv"][-1]
            self.assertIn("文書の出力言語: en", prompt)
            self.assertNotIn("章題も自然な日本語", prompt)
        run = Path(base["run_dir"])
        self.assertEqual(json.loads((run / "run.json").read_text())["language"], "en")
        findings = self.root / "findings.json"
        findings.write_text(json.dumps([{"before": "initial A", "evidence": "Original condition",
                                        "issue": "Condition changed"}]))
        code, result = self.invoke(operation="repair", extra=["--run", base["run_dir"], "--findings", str(findings)])
        self.assertEqual((code, result["status"]), (0, "needs_review"))
        prompt = next(x for x in self.calls() if x["phase"] == "repair")["argv"][-1]
        self.assertIn("文書の出力言語: en", prompt)
        self.assertEqual(json.loads((Path(result["run_dir"]) / "run.json").read_text())["language"], "en")

    def test_short_instructions_and_explicit_profile_reach_writing_and_repair(self):
        profile = self.root / "profile.md"
        profile.write_text("REQUEST_SPECIFIC_STYLE")
        _, base = self.invoke(extra=["--language", "ja", "--profile", str(profile)])
        findings = self.root / "findings.json"
        findings.write_text(json.dumps([{"before": "initial A", "evidence": "Original condition",
                                        "issue": "Condition changed"}]))
        code, _ = self.invoke(operation="repair", extra=["--run", base["run_dir"],
            "--findings", str(findings), "--profile", str(profile)])
        self.assertEqual(code, 0)
        for call in self.calls():
            prompt = call["argv"][-1]
            self.assertIn("事実・提案・推測・未確認事項を区別", prompt)
            self.assertIn("REQUEST_SPECIFIC_STYLE", prompt)
            self.assertNotIn("japanese-explanation", prompt)

    def test_chapter_model_override_infers_effort_and_records_it(self):
        code, result = self.invoke(plan=False, extra=["--model", "gemini-4-hydrogen-medium"])
        self.assertEqual(code, 0)
        self.assertEqual(result["models_used"], ["gemini-4-hydrogen-medium"])
        call, = self.calls()
        self.assertEqual(call["argv"][call["argv"].index("--effort") + 1], "medium")
        run = Path(result["run_dir"])
        for path in (run / "run.json", run / "chapter-01/write/run.json"):
            self.assertEqual(json.loads(path.read_text())["effort"], "medium")

    def test_repair_inherits_model_from_assembled_chapters_run(self):
        model = "gemini-4-hydrogen-medium"
        code, base = self.invoke(extra=["--model", model])
        self.assertEqual(code, 0)
        before = self.output.read_bytes()
        findings = self.root / "findings.json"
        findings.write_text(json.dumps([{"before": "initial A", "evidence": "Original condition",
                                        "issue": "Condition changed"}]))
        code, result = self.invoke(operation="repair", extra=["--run", base["run_dir"], "--findings", str(findings)])
        self.assertEqual((code, result["status"], result["model_used"]), (0, "needs_review", model))
        call, = [c for c in self.calls() if c["phase"] == "repair"]
        argv = call["argv"]
        self.assertEqual(argv[argv.index("--model") + 1], model)
        self.assertEqual(argv[argv.index("--effort") + 1], "medium")
        metadata = json.loads((Path(result["run_dir"]) / "run.json").read_text())
        self.assertEqual((metadata["model_requested"], metadata["effort"]), (model, "medium"))
        self.assertEqual(self.output.read_bytes(), before.replace(b"initial A", b"fixed A"))

    def test_effort_mismatch_fails_before_chapter_calls(self):
        self.output.write_text("EXISTING")
        code, result = self.invoke(extra=["--effort", "high"])
        self.assertEqual((code, result["status"]), (1, "failed"))
        self.assertIn("does not match", result["error"])
        self.assertEqual(self.calls(), [])
        self.assertEqual(self.output.read_text(), "EXISTING")

    def test_invalid_language_does_not_invoke_models_or_replace_output(self):
        self.output.write_text("EXISTING")
        for language in ["", "en\nja"]:
            with self.subTest(language=language):
                code, result = self.invoke(extra=["--language", language])
                self.assertEqual((code, result["status"]), (1, "failed"))
                self.assertEqual(self.calls(), [])
                self.assertEqual(self.output.read_text(), "EXISTING")

    def test_parent_run_supports_targeted_repair_with_full_source_and_unchanged_bytes(self):
        _, base = self.invoke()
        before = self.output.read_bytes()
        findings = self.root / "findings.json"
        findings.write_text(json.dumps([{"before": "initial A", "evidence": "Original condition",
                                        "issue": "Condition changed"}]))
        code, result = self.invoke(operation="repair", extra=["--run", base["run_dir"], "--findings", str(findings)])
        self.assertEqual((code, result["status"], result["review_mode"]), (0, "needs_review", "continue"))
        self.assertEqual(self.output.read_bytes(), before.replace(b"initial A", b"fixed A"))
        prompt = next(x for x in self.calls() if x["phase"] == "repair")["argv"][-1]
        self.assertIn(self.packet.read_text(), prompt)
        self.assertTrue(Path(result["changes"]).is_file())

    def test_input_paths_are_not_output_destinations(self):
        before = self.plan.read_bytes()
        self.output = self.plan
        code, result = self.invoke()
        self.assertEqual((code, result["status"]), (1, "failed"))
        self.assertEqual(self.plan.read_bytes(), before)
        self.assertEqual(self.calls(), [])

    def test_ambiguous_packet_headings_fail_before_model_calls(self):
        self.packet.write_text("## Alpha\nOne\n## Alpha\nTwo\n")
        code, result = self.invoke()
        self.assertEqual((code, result["status"]), (1, "failed"))
        self.assertIn("unique", result["error"])
        self.assertEqual(self.calls(), [])


if __name__ == "__main__":
    unittest.main()

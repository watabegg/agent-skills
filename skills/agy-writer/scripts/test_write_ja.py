"""Offline transport and document-integrity checks; no model or network calls."""

import importlib.util
import contextlib
import io
import json
import os
from pathlib import Path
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


if __name__ == "__main__":
    unittest.main()

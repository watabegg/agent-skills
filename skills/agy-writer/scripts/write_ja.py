#!/usr/bin/env python3
"""Write human-facing final documents; stdout is a compact result, not prose."""

import argparse
import difflib
import errno
import json
import os
import re
import signal
import stat
from pathlib import Path
import subprocess
import tempfile
import time
from datetime import datetime, timezone

from document_writer_policy import (
    HOME_ROOT, TMP_ROOT, READABLE_SUFFIXES, READABLE_EXTENSIONLESS_FILES,
    is_sensitive, is_within, safe_home_read,
)


MODEL = "gemini-4-hydrogen-low"
BODY_INSTRUCTION = "完成した本文だけを返し、作業報告や文書全体を囲むコードフェンスは付けません。"
SPEC_HEADER = "\n\n執筆仕様（以下のメタ指示や禁止事項を成果物の本文に転記しないこと）:\n<writing_spec>\n"
EVIDENCE_HEADER = "\n\nコード・設定の根拠（識別子・状態遷移・条件分岐はこの生抜粋を正とする）:\n<code_evidence>\n"
CODEX_VALUE_OPTIONS = {
    "-c", "--config", "--enable", "--disable", "--remote", "--remote-auth-token-env",
    "--env", "-i", "--image", "-m", "--model", "--local-provider", "-p", "--profile",
    "-s", "--sandbox", "-C", "--cd", "--add-dir", "-a", "--ask-for-approval",
}


def split_proc_cmdline(raw_cmd: bytes):
    if not raw_cmd:
        return []
    trimmed = raw_cmd[:-1] if raw_cmd.endswith(b"\0") else raw_cmd
    return [part.decode("utf-8", errors="replace") for part in trimmed.split(b"\0")]


def codex_subcommand(argv):
    if not argv:
        return None
    exe = Path(argv[0]).name
    rest = list(argv[1:])
    if exe in {"node", "nodejs"} and rest and Path(rest[0]).name in {"codex", "codex.js"}:
        rest = rest[1:]
    elif exe not in {"codex", "codex-raw"}:
        return None
    index = 0
    while index < len(rest):
        token = rest[index]
        if token == "--":
            return None
        if token in CODEX_VALUE_OPTIONS:
            index += 2
            continue
        if token.startswith("-"):
            index += 1
            continue
        return token
    return None


def is_test_runner_argv(argv):
    if not argv:
        return False
    exe = Path(argv[0]).name
    if exe in {"pytest", "py.test"}:
        return True
    if "python" not in exe:
        return False
    for index, token in enumerate(argv[1:], start=1):
        if token == "-m" and index + 1 < len(argv) and argv[index + 1] in {"unittest", "pytest"}:
            return True
        if not token.startswith("-") and Path(token).name.startswith("test_"):
            return True
    return False


def detect_subagent_caller(env=os.environ, pid=None):
    flag = env.get("AGY_WRITER_SUBAGENT", "").strip().lower()
    if flag in {"1", "true", "yes"}:
        return "AGY_WRITER_SUBAGENT"
    if flag in {"0", "false", "no"}:
        return None
    current = os.getppid() if pid is None else pid
    visited = set()
    for _ in range(32):
        if not current or current <= 1 or current in visited:
            break
        visited.add(current)
        try:
            raw_cmd = Path(f"/proc/{current}/cmdline").read_bytes()
            stat_text = Path(f"/proc/{current}/stat").read_text(encoding="utf-8", errors="replace")
        except OSError:
            break
        argv = split_proc_cmdline(raw_cmd)
        if is_test_runner_argv(argv):
            break
        subcommand = codex_subcommand(argv)
        if subcommand in {"exec", "e", "review"}:
            return f"codex {subcommand}"
        try:
            current = int(stat_text.rsplit(")", 1)[1].split()[1])
        except (IndexError, ValueError):
            break
    return None


def validate_caller(*, allow_subagent=False, env=os.environ):
    if allow_subagent:
        return
    detected = detect_subagent_caller(env=env)
    if detected:
        raise ValueError(
            f"Delegated non-interactive worker detected ({detected}): do not use agy-writer for "
            "orchestrator replies or intermediate lane reports; write them directly and concisely, "
            "or pass --final-deliverable only when explicitly asked to write a final human-facing document")


def unfenced_lines(text):
    fence = None
    for line in text.splitlines(keepends=True):
        marker = re.match(r"^ {0,3}(`{3,}|~{3,})", line)
        if fence:
            closing = re.match(r"^ {0,3}(" + re.escape(fence[0]) + r"+)[ \t]*\r?\n?$", line)
            if closing and len(closing[1]) >= fence[1]:
                fence = None
            yield line, False
        elif marker:
            fence = (marker[1][0], len(marker[1]))
            yield line, False
        else:
            yield line, True


def extract_writing_spec(packet):
    visible = "".join(line if outside else " " * len(line)
                      for line, outside in unfenced_lines(packet))
    specs, material, end, opening = [], [], 0, None
    for tag in re.finditer(r"</?writing_spec>", visible):
        if tag[0] == "<writing_spec>":
            if opening is not None:
                raise ValueError("Nested <writing_spec> blocks are invalid")
            material.append(packet[end:tag.start()])
            opening = tag.end()
        elif opening is not None:
            spec = packet[opening:tag.start()].strip()
            if not spec:
                raise ValueError("Empty <writing_spec> block")
            specs.append(spec)
            end, opening = tag.end(), None
    if opening is not None:
        raise ValueError("Unclosed <writing_spec> block")
    material.append(packet[end:])
    material = "".join(material)
    if not material.strip():
        raise ValueError("Packet material is empty after <writing_spec> extraction")
    return material, "\n\n".join(specs)


def validate_packet(material, *, allow_prose=False):
    if allow_prose:
        return
    prohibitions = (
        r"(?:実URL|環境変数|env|秘密情報|設定値)[^。\n]{0,30}(?:値記載禁止|記載禁止|(?:文書|本文)(?:へ|に)(?:は)?(?:載せない|記載しない))",
        r"(?:現依頼|今回の依頼)は[^。\n]{0,45}まで(?:であり|とする|。|$)",
        r"追加調査(?:は)?(?:必要)?最小限",
    )
    content, polite = [], []
    for line, outside in unfenced_lines(material):
        line = line.strip()
        if (not outside or not line or line.startswith((">", "#"))
                or (line.startswith("|") and line.endswith("|"))):
            continue
        if any(re.search(pattern, line) for pattern in prohibitions):
            raise ValueError("Move writer instructions to --spec or <writing_spec>")
        content.append(line)
        text = re.sub(r"^(?:[-*]\s+|\d+\.\s+)", "", line)
        if len(text) >= 18 and (re.search(r"(?:です|ます|でした|ました|ません|ください)(?:。|$)", text)
                                or re.search(r"(?:です|ます|でした|ました|ません)。.+", text)):
            polite.append(line)
    if len(content) >= 6 and len(polite) >= 5 and len(polite) / len(content) >= 0.45:
        raise ValueError("Pass terse fact notes, > verbatim user quotes, and --excerpt/--git-diff "
                         "instead of a caller-written prose draft; use --allow-prose-packet when revising existing prose")


def safe_evidence_path(path: Path) -> bool:
    path = path.resolve()
    return ((safe_home_read(path) or (is_within(path, TMP_ROOT) and not is_sensitive(path)))
            and (path.suffix.lower() in READABLE_SUFFIXES or path.name in READABLE_EXTENSIONLESS_FILES))


def read_excerpt(value, repo, explicit_repo, output, run):
    raw, start, end = value, 1, None
    prefix, colon, suffix = value.rpartition(":")
    if colon and re.fullmatch(r"\d+-\d+", suffix):
        raw = prefix
        start, end = map(int, suffix.split("-"))
    path = (repo / Path(raw).expanduser()).resolve()
    if not path.is_file():
        if colon and end is None:
            raise ValueError(f"Invalid excerpt path or line range: {value}")
        raise ValueError(f"Excerpt must be an existing regular file: {raw}")
    if not safe_evidence_path(path) or path == output or is_within(path, run):
        raise ValueError(f"Unsafe excerpt path: {raw}")
    try:
        text = read_text(path)
    except UnicodeError as error:
        raise ValueError(f"Excerpt must be UTF-8 text: {raw}") from error
    if "\x00" in text:
        raise ValueError(f"Excerpt must be UTF-8 text, not binary: {raw}")
    lines = text.splitlines()
    end = len(lines) if end is None else end
    if not (1 <= start <= end and start <= len(lines)):
        raise ValueError(f"Invalid excerpt line range: {value} (file has {len(lines)} lines)")
    end = min(end, len(lines))
    label = path.relative_to(repo).as_posix() if explicit_repo and is_within(path, repo) else raw
    return (f"--- {label}:{start}-{end} ---\n"
            + "\n".join(f"{i}: {lines[i - 1]}" for i in range(start, end + 1)), end - start + 1)


def read_git_diff(repo, revspec, diff_paths):
    if not revspec or revspec.startswith("-"):
        raise ValueError("--git-diff must be a non-empty revision not starting with '-'")
    for raw in diff_paths:
        path = (repo / Path(raw).expanduser()).resolve()
        if not raw or raw.startswith("-") or not is_within(path, repo) or is_sensitive(path):
            raise ValueError(f"Unsafe --diff-path: {raw}")
    if revspec == "WORKTREE":
        names = ["diff", "--name-only", "-z", "HEAD"]
        patch = ["diff", "--no-ext-diff", "--no-textconv", "--unified=3", "HEAD"]
    elif revspec == "STAGED":
        names = ["diff", "--name-only", "-z", "--cached"]
        patch = ["diff", "--no-ext-diff", "--no-textconv", "--unified=3", "--cached"]
    elif ".." in revspec:
        names = ["diff", "--name-only", "-z", revspec]
        patch = ["diff", "--no-ext-diff", "--no-textconv", "--unified=3", revspec]
    else:
        names = ["show", "--pretty=format:", "--name-only", "-z", revspec]
        patch = ["show", "--format=medium", "--stat", "--patch", "--no-ext-diff", "--no-textconv", "--unified=3", revspec]

    def git(arguments):
        result = subprocess.run(["git", "-C", str(repo), *arguments], capture_output=True,
                                text=True, check=False,
                                env=dict(os.environ, GIT_LITERAL_PATHSPECS="1"))
        if result.returncode != 0:
            raise ValueError(f"--git-diff failed: {result.stderr.strip()}")
        return result.stdout

    changed = git(names + (["--", *diff_paths] if diff_paths else []))
    safe_files = []
    for rel in changed.split("\0"):
        if not rel:
            continue
        path = (repo / rel).resolve(strict=False)
        if (is_within(path, repo) and not is_sensitive(path)
                and (Path(rel).suffix.lower() in READABLE_SUFFIXES
                     or Path(rel).name in READABLE_EXTENSIONLESS_FILES) and rel not in safe_files):
            safe_files.append(rel)
    if not safe_files:
        raise ValueError("No readable non-sensitive files matched --git-diff")
    lines = git(patch + ["--", *safe_files]).splitlines()
    while lines and not lines[-1].strip():
        lines.pop()
    return f"--- git-diff ({revspec}) ---\n" + "\n".join(lines), len(lines)


def prepare_packet(args, run, output):
    raw = read_text(args.packet)
    material, inline_spec = extract_writing_spec(raw)
    validate_packet(material, allow_prose=args.allow_prose_packet)
    if not 1 <= args.max_evidence_lines <= 1000:
        raise ValueError("--max-evidence-lines must be between 1 and 1000")
    if any(not path or path.startswith("-") for path in args.diff_paths):
        raise ValueError("--diff-path must be non-empty and not start with '-'")
    repo = (args.repo or Path.cwd()).expanduser().resolve()
    if args.repo is not None or args.git_diff is not None:
        if (not repo.is_dir() or not (is_within(repo, HOME_ROOT) or is_within(repo, TMP_ROOT))
                or is_sensitive(repo)):
            raise ValueError("--repo must be an existing non-sensitive directory inside home or /tmp")
    spec_parts = []
    if args.spec is not None:
        path = args.spec.expanduser().resolve()
        if path == output or is_within(path, run):
            raise ValueError("--spec must differ from output and be outside the run directory")
        spec_parts.append(read_text(path))
    if inline_spec:
        spec_parts.append(inline_spec)
    spec_text = "\n\n".join(spec_parts)
    pieces, total_lines = [], 0
    for value in args.excerpt:
        evidence, count = read_excerpt(value, repo, args.repo is not None, output, run)
        pieces.append(evidence)
        total_lines += count
    if args.git_diff is not None:
        evidence, count = read_git_diff(repo, args.git_diff, args.diff_paths)
        pieces.append(evidence)
        total_lines += count
    evidence_text = "\n\n".join(pieces)
    if total_lines > args.max_evidence_lines or len(evidence_text) > args.max_evidence_lines * 120:
        raise ValueError("Evidence exceeds --max-evidence-lines combined line or character budget")
    (run / "packet.md").write_text(material, encoding="utf-8")
    if inline_spec:
        (run / "packet_raw.md").write_text(raw, encoding="utf-8")
    save_attachments(run, spec_text, evidence_text)
    return material, spec_text, evidence_text


def save_attachments(run, spec_text, evidence_text):
    for name, text in (("spec.md", spec_text), ("evidence.md", evidence_text)):
        if text:
            (run / name).write_text(text, encoding="utf-8")


def source_prompt(material, spec_text, evidence_text):
    prompt = SPEC_HEADER + spec_text.strip() + "\n</writing_spec>" if spec_text else ""
    prompt += "\n\n原資料:\n" + material
    if evidence_text:
        prompt += EVIDENCE_HEADER + evidence_text.strip() + "\n</code_evidence>"
    return prompt


def model_effort(model, effort=None):
    suffix = model.rsplit("-", 1)[-1]
    if suffix not in {"low", "medium", "high", "xhigh"}:
        raise ValueError("Model ID must end in -low, -medium, -high or -xhigh to determine effort")
    if effort is not None and effort != suffix:
        raise ValueError(f"--effort {effort} does not match model ID {model} (effort {suffix})")
    return suffix


def read_text(path):
    text = path.read_bytes().decode("utf-8")
    if not text.strip():
        raise ValueError(f"Empty input: {path}")
    return text


def save_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def atomic_write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(text.encode("utf-8"))
        if path.exists():
            os.chmod(temporary, path.stat().st_mode & 0o777)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def locate_findings(draft, findings):
    if not isinstance(findings, list) or not findings:
        raise ValueError("findings must be a non-empty JSON array")
    spans = []
    for index, finding in enumerate(findings):
        if not isinstance(finding, dict) or set(finding) != {"before", "evidence", "issue"}:
            raise ValueError(f"Finding {index}: require before, evidence, issue")
        if any(not isinstance(v, str) or not v.strip() for v in finding.values()):
            raise ValueError(f"Finding {index}: fields must be non-empty strings")
        before = finding["before"]
        start = draft.find(before)
        if start < 0 or draft.find(before, start + 1) >= 0:
            raise ValueError(f"Finding {index}: before must occur exactly once")
        spans.append((start, start + len(before), index))
    spans.sort()
    if any(left[1] > right[0] for left, right in zip(spans, spans[1:])):
        raise ValueError("Finding passages must not overlap")
    return spans


def decode_repair(body, count):
    """Accept one answer, including identical repeats from the CLI's finish events."""
    decoder = json.JSONDecoder()
    remaining = body.strip()
    if remaining.startswith("```json\n") and remaining.endswith("```"):
        remaining = remaining[8:-3].strip()
    elif remaining.startswith("```\n") and remaining.endswith("```"):
        remaining = remaining[4:-3].strip()
    answers = []
    while remaining:
        item, end = decoder.raw_decode(remaining)
        remaining = remaining[end:].strip()
        if not isinstance(item, dict):
            raise ValueError("Repair response must contain a JSON object")
        # Some agy versions append transport metadata to an otherwise identical answer.
        item = {key: value for key, value in item.items() if key not in {"toolAction", "toolSummary"}}
        if set(item) != {"replacements", "needs_input"} or not isinstance(item["needs_input"], str):
            raise ValueError("Invalid repair response fields")
        if not isinstance(item["replacements"], list):
            raise ValueError("replacements must be an array")
        answers.append(item)
    if not answers or any(answer != answers[0] for answer in answers[1:]):
        raise ValueError("Missing or conflicting repair answers; inspect response.json")
    answer = answers[0]
    if answer["needs_input"].strip():
        if answer["replacements"]:
            raise ValueError("needs_input response must not also provide replacements")
        return answer
    replacements = answer["replacements"]
    if len(replacements) != count:
        raise ValueError("Repair response has an unexpected number of replacements")
    indexed = {}
    for replacement in replacements:
        if not isinstance(replacement, dict) or set(replacement) != {"id", "text"}:
            raise ValueError("Each replacement must have id and text")
        index = replacement["id"]
        if type(index) is not int or index in indexed or not isinstance(replacement["text"], str):
            raise ValueError("Invalid or duplicate replacement id/text")
        indexed[index] = replacement["text"]
    if set(indexed) != set(range(count)):
        raise ValueError("Repair response has unexpected replacement ids")
    return {"replacements": indexed, "needs_input": ""}


def make_parser():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="operation", required=True)
    for operation in ("chapters", "draft", "repair"):
        command = commands.add_parser(operation)
        command.add_argument("--model", default=None if operation == "repair" else MODEL,
                             help="repair inherits the parent run's model_requested when omitted")
        command.add_argument("--effort", choices=("low", "medium", "high", "xhigh"), help="must match model ID suffix; inferred when omitted")
        command.add_argument("--timeout", type=int, default=1200, help="generation seconds; default 1200; incomplete output is never published")
        command.add_argument("--writer", default="agy-writer", help="writer executable, without shell arguments")
        command.add_argument("--profile", type=Path, help="optional extra style instructions for this request")
        command.add_argument("--language", help="output language name/code; follows packet instructions by default")
        command.add_argument("--final-deliverable", action="store_true", default=False,
                             help="authorize a delegated non-interactive worker to write a final human-facing document")
        if operation in {"chapters", "draft"}:
            command.add_argument("--packet", type=Path, required=True)
            command.add_argument("--out", type=Path, required=True)
            command.add_argument("--spec", type=Path, default=None)
            command.add_argument("--repo", type=Path, default=None)
            command.add_argument("--excerpt", action="append", default=[])
            command.add_argument("--git-diff", dest="git_diff", default=None)
            command.add_argument("--diff-path", dest="diff_paths", action="append", default=[])
            command.add_argument("--max-evidence-lines", type=int, default=400)
            command.add_argument("--allow-prose-packet", action="store_true", default=False)
            if operation == "chapters":
                command.add_argument("--plan", type=Path, help="chapter groups referring to the packet's level-two headings")
                command.add_argument("--jobs", type=int, default=3, help="concurrent chapters; default 3")
        else:
            command.add_argument("--run", type=Path, required=True)
            command.add_argument("--findings", type=Path, required=True)
    return parser


def language_instruction(language):
    if language is None:
        return "出力言語は原資料の指定に従い、指定がなければ日本語にしてください。"
    if not isinstance(language, str) or not language.strip() or "\n" in language or "\r" in language:
        raise ValueError("Output language must be a non-empty single line")
    return f"文書の出力言語: {language.strip()}。本文と見出しをこの言語で書いてください。"


def common_instruction(language):
    return (language_instruction(language)
            + "読者・目的は原資料の指定に従ってください。事実・提案・推測・未確認事項を区別し、"
            "判断理由、数値、条件、例外、識別子を保持してください。材料にない主張・仕様・保証・検証結果を足さず、"
            "比較表でも未指定の想定を補わず、内容を省かないでください。文体・章構成・形式は原資料の指定に従い、"
            "誰が何をするかが分かる自然な文章にしてください。ツールは不要です。")


def quota_exhausted(response):
    """Match provider errors, never document text or arbitrary stderr."""
    if not isinstance(response, dict) or response.get("status") != "ERROR":
        return False
    error = response.get("error")
    if isinstance(error, dict):
        error = error.get("message")
    return isinstance(error, str) and bool(re.search(
        r"\b(?:individual\s+)?quota\s+(?:reached|exceeded|exhausted)\b|"
        r"\busage\s+limit(?:s)?\s+(?:reached|exceeded|exhausted)\b",
        error, re.IGNORECASE))


def read_response(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (ValueError, UnicodeError):
        return None


def run_writer(command, run, timeout):
    """Bound generation and reap a CLI that hangs after its terminal JSON result.

    Disable agy's partial-success timeout. Only a terminal JSON result can start
    the short exit grace period; the caller still validates status and body.
    """
    response_path = run / "response.json"
    started = time.monotonic()
    completed_at = None
    with response_path.open("wb") as stdout, (run / "stderr.log").open("wb") as stderr:
        process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=stdout, stderr=stderr,
                                   start_new_session=True)
        try:
            while process.poll() is None:
                now = time.monotonic()
                response = read_response(response_path)
                terminal = isinstance(response, dict) and response.get("status") in {"SUCCESS", "ERROR"}
                if terminal and completed_at is None:
                    completed_at = now
                elif not terminal:
                    completed_at = None
                if completed_at is not None and now - completed_at >= 2:
                    return None, "cli_exit_timeout_after_response"
                if now - started >= timeout:
                    if terminal:
                        return None, "cli_exit_timeout_after_response"
                    raise ValueError(
                        f"Generation timed out after {timeout}s; saved response is incomplete. "
                        "Increase --timeout (default 1200), or split the packet with --plan; "
                        "existing output was preserved.")
                time.sleep(0.1)
            return process.returncode, None
        finally:
            # This session belongs exclusively to this invocation, including children.
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.wait()


def generate(args, run, record, prompt):
    """Use one fresh conversation; preserve evidence on every failure."""
    started = time.monotonic()
    effort = model_effort(args.model, args.effort)
    attempt = {"model": args.model, "effort": effort, "status": "running",
               "response": "response.json", "stderr": "stderr.log"}
    record.update(status="running", model_requested=args.model, effort=effort, attempts=[attempt])
    record.setdefault("started_at", datetime.now(timezone.utc).isoformat())
    (run / "prompt.md").write_text(prompt, encoding="utf-8")
    save_json(run / "run.json", record)
    command = [args.writer, "--new-project", "--model", args.model, "--effort", effort,
               "--output-format", "json", "--print-timeout", "0", "-p", prompt]
    try:
        returncode, warning = run_writer(command, run, args.timeout)
        attempt["returncode"] = returncode
        if warning:
            attempt["warning"] = warning
            record.setdefault("warnings", []).append(warning)
        response = read_response(run / "response.json")
        if quota_exhausted(response):
            raise ValueError(f"Quota exhausted for {args.model}; no automatic retry. "
                             "Inspect response.json and stderr.log; existing output was preserved.")
        if "print timeout" in (run / "stderr.log").read_text(encoding="utf-8", errors="replace").lower():
            raise ValueError("CLI returned partial output after print timeout; document was not published")
        if returncode:
            raise ValueError(f"agy-writer exited with {returncode}; inspect stderr.log and response.json")
        if not isinstance(response, dict) or response.get("status") != "SUCCESS":
            raise ValueError("Provider did not report SUCCESS; inspect response.json for the provider error")
        body = response.get("response")
        if not isinstance(body, str) or not body.strip():
            raise ValueError("agy-writer returned no document")
        attempt["status"] = "generated"
        record.update(status="generated", model_used=args.model,
                      conversation_id=response.get("conversation_id"), usage=response.get("usage"))
        return body
    except (OSError, ValueError, subprocess.TimeoutExpired) as error:
        message = "agy-writer timed out" if isinstance(error, subprocess.TimeoutExpired) else str(error)
        attempt.update(status="failed", error=message)
        record.update(status="failed", error=message)
        raise
    finally:
        attempt["elapsed_seconds"] = round(time.monotonic() - started, 3)
        record.update(elapsed_seconds=attempt["elapsed_seconds"],
                      finished_at=datetime.now(timezone.utc).isoformat())
        save_json(run / "run.json", record)


def execute(args, run, record):
    allow_subagent = bool(getattr(args, "final_deliverable", False))
    base = None
    if args.operation == "repair":
        run_json = args.run / "run.json"
        if run_json.is_file():
            base = json.loads(run_json.read_text(encoding="utf-8"))
            if isinstance(base, dict) and base.get("final_deliverable"):
                allow_subagent = True
    validate_caller(allow_subagent=allow_subagent)
    if allow_subagent:
        record["final_deliverable"] = True
    if args.operation == "repair":
        if base is None:
            base = json.loads((args.run / "run.json").read_text(encoding="utf-8"))
        if not isinstance(base, dict) or base.get("status") != "needs_review":
            raise ValueError("The base run did not produce a draft")
        if args.model is None:
            model = base.get("model_requested")
            if not isinstance(model, str) or not model or "flash" in model.lower():
                raise ValueError("Cannot inherit parent model_requested (missing, invalid or retired Flash); "
                                 "specify --model with a supported model ID")
            try:
                model_effort(model)
            except ValueError as error:
                raise ValueError(f"Cannot inherit parent model_requested: {error}; specify --model") from error
            args.model = model
    args.effort = model_effort(args.model, args.effort)
    if args.timeout <= 0:
        raise ValueError("timeout must be positive")
    if args.operation == "chapters":
        from write_chapters import execute_chapters
        return execute_chapters(args, run, record, generate)
    spans = []
    if args.operation == "draft":
        output = args.out.expanduser().resolve()
        if output == args.packet.resolve():
            raise ValueError("Output must differ from packet")
        if is_within(output, run):
            raise ValueError("Output must be outside the run directory")
        packet, spec_text, evidence_text = prepare_packet(args, run, output)
        previous = output.read_bytes() if output.exists() else None
        draft = ""
        findings = []
    else:
        if not isinstance(base.get("output"), str) or not base["output"]:
            raise ValueError("The base run has no output path")
        packet = read_text(args.run / "packet.md")
        spec_text = read_text(args.run / "spec.md") if (args.run / "spec.md").exists() else ""
        evidence_text = read_text(args.run / "evidence.md") if (args.run / "evidence.md").exists() else ""
        save_attachments(run, spec_text, evidence_text)
        draft = read_text(args.run / "draft.md")
        output = Path(base["output"])
        previous = output.read_bytes()
        if previous != draft.encode("utf-8"):
            raise ValueError("Output changed since the base run; do not repair an obsolete draft")
        findings = json.loads(args.findings.read_text(encoding="utf-8"))
        spans = locate_findings(draft, findings)
        save_json(run / "findings.json", findings)
        (run / "before.md").write_bytes(previous)
    if output.is_relative_to(run):
        raise ValueError("Output must be outside the run directory")
    record["output"] = str(output)
    language = args.language if args.language is not None else (base.get("language") if args.operation == "repair" else None)
    record["language"] = language
    (run / "packet.md").write_bytes(packet.encode("utf-8"))
    prompt = common_instruction(language)
    if args.profile:
        prompt += "\n今回の追加の文体設定:\n" + read_text(args.profile)
    prompt += source_prompt(packet, spec_text, evidence_text)
    if args.operation == "draft":
        prompt += "\n\n" + BODY_INSTRUCTION
    else:
        prompt += "\n\n修正対象の原稿:\n" + draft
        prompt += "\n\n意味の指摘（配列の先頭を id=0 とする）:\n" + json.dumps(findings, ensure_ascii=False)
        prompt += """\n\n指摘された意味だけを直し、周囲の文体と構成を保ってください。置き換え後の文章はあなたが書いてください。
出力は次の JSON オブジェクト一つだけです。id は指摘の配列位置、text は before 全体の置き換えです。
{"replacements":[{"id":0,"text":"置き換える本文"}],"needs_input":""}
すべての id を一度ずつ含めます。原資料だけで修正できない場合は replacements を空配列にし、needs_input に不足を記載してください。
説明、コードフェンス、完了通知、JSON の繰り返しは不要です。"""
    body = generate(args, run, record, prompt)
    if args.operation == "repair":
        answer = decode_repair(body, len(findings))
        if answer["needs_input"]:
            record.update(status="needs_input", reason=answer["needs_input"])
            return 2
        save_json(run / "replacements.json", answer["replacements"])
        body = draft
        for start, end, index in reversed(spans):
            body = body[:start] + answer["replacements"][index] + body[end:]
        changes = "".join(difflib.unified_diff(draft.splitlines(keepends=True), body.splitlines(keepends=True),
                                               fromfile="before.md", tofile="draft.md"))
        (run / "changes.diff").write_text(changes, encoding="utf-8")
        record["changes"] = str(run / "changes.diff")
    if not body.strip():
        raise ValueError("Result would be an empty document")
    # Another writer may have edited the same destination while Gemini was running.
    current = output.read_bytes() if output.exists() else None
    if current != previous:
        raise ValueError("Output changed while Gemini was running; generated response is saved")
    (run / "draft.md").write_bytes(body.encode("utf-8"))
    atomic_write(output, body)
    record["status"] = "needs_review"
    return 0


def ensure_private_dir(path: Path):
    path.mkdir(mode=0o700, exist_ok=True)
    info = os.lstat(path)
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or (info.st_mode & 0o077):
        raise ValueError(f"Unsafe fallback state directory: {path}")


def create_run_dir(prefix, env=os.environ):
    explicit = env.get("XDG_STATE_HOME")
    primary = Path(explicit if explicit else Path.home() / ".local/state") / "agy-writer/runs"
    try:
        primary.mkdir(parents=True, exist_ok=True)
        return Path(tempfile.mkdtemp(prefix=prefix, dir=primary))
    except OSError as error:
        if explicit or error.errno not in {errno.EROFS, errno.EACCES, errno.EPERM}:
            raise
    fallback_root = Path(tempfile.gettempdir()) / f"agy-writer-{os.getuid()}"
    ensure_private_dir(fallback_root)
    runs = fallback_root / "runs"
    ensure_private_dir(runs)
    return Path(tempfile.mkdtemp(prefix=prefix, dir=runs))


def main():
    args = make_parser().parse_args()
    started = time.monotonic()
    prefix = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S-")
    try:
        run = create_run_dir(prefix)
    except (OSError, ValueError) as error:
        result = {"status": "failed", "operation": args.operation, "review_mode": "continue",
                  "elapsed_seconds": round(time.monotonic() - started, 3), "error": str(error)}
        print(json.dumps(result, ensure_ascii=False))
        return 1
    record = {"operation": args.operation, "run_dir": str(run), "status": "failed", "review_mode": "continue",
              "started_at": datetime.now(timezone.utc).isoformat()}
    try:
        code = execute(args, run, record)
    except subprocess.TimeoutExpired:
        record.update(status="failed", error="agy-writer timed out; inspect the saved response and stderr.log")
        code = 1
    except (OSError, ValueError) as error:
        record.update(status="failed", error=str(error))
        code = 1
    record["finished_at"] = datetime.now(timezone.utc).isoformat()
    record["elapsed_seconds"] = round(time.monotonic() - started, 3)
    save_json(run / "run.json", record)
    fields = ("status", "operation", "output", "run_dir", "chapters", "review_mode", "elapsed_seconds", "changes", "reason", "error", "model_used", "models_used", "warnings")
    print(json.dumps({key: record[key] for key in fields if key in record}, ensure_ascii=False))
    return code


if __name__ == "__main__":
    raise SystemExit(main())

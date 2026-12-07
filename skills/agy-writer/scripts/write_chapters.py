"""Chapter drafting; the caller retains the Codex meaning review."""
from concurrent.futures import ThreadPoolExecutor
import json
import re
import subprocess
import time

from write_ja import (atomic_write, read_text, save_json, common_instruction, BODY_INSTRUCTION,
                      prepare_packet, source_prompt)


def sections(packet):
    """Split H2 sections, keeping fenced examples and the shared preamble intact."""
    preamble, current, chunks = [], [], {}
    name = None
    fence = None
    for line in packet.splitlines(keepends=True):
        marker = re.match(r"^ {0,3}(\x60{3,}|~{3,})", line)
        if fence:
            match = re.match(r"^ {0,3}(" + re.escape(fence[0]) + r"+)[ \t]*\r?\n?$", line)
            if match and len(match[1]) >= fence[1]:
                fence = None
        elif marker:
            fence = (marker[1][0], len(marker[1]))
        else:
            heading = re.match(r"^ {0,3}##[ \t]+(.*?)[ \t]*\r?\n?$", line)
            if heading:
                if name is None:
                    preamble = current
                else:
                    chunks[name] = "".join(current)
                name = re.sub(r"[ \t]+#+[ \t]*$", "", heading[1]).strip()
                if not name or name in chunks:
                    raise ValueError("Chapter plans require unique, non-empty level-two headings")
                current = [line]
                continue
        current.append(line)
    if name is None:
        raise ValueError("A chapter plan requires level-two headings in the packet")
    chunks[name] = "".join(current)
    return "".join(preamble), chunks


def prepare(packet, plan):
    if plan is None:
        return None, [{"title": None, "sections": [], "material": packet, "shared": ""}]
    if not isinstance(plan, dict) or set(plan) - {"title", "shared", "chapters"}:
        raise ValueError("Plan fields: title, optional shared, chapters")
    title, shared, chapters = plan.get("title"), plan.get("shared", []), plan.get("chapters")
    if not isinstance(title, str) or not title.strip() or "\n" in title or "\r" in title:
        raise ValueError("Plan title must be a non-empty single line")
    if not isinstance(chapters, list) or not chapters:
        raise ValueError("Plan chapters must be a non-empty array")
    preamble, chunks = sections(packet)
    assigned = set()

    def select(names):
        if not isinstance(names, list) or any(not isinstance(n, str) for n in names):
            raise ValueError("Section selections must be arrays of heading names")
        material = []
        for name in names:
            if name not in chunks:
                raise ValueError(f"Unknown packet heading: {name}")
            if name in assigned:
                raise ValueError(f"Packet heading assigned more than once: {name}")
            assigned.add(name)
            material.append(chunks[name])
        return "\n".join(material)

    common = preamble + "\n" + select(shared)
    tasks = []
    for chapter in chapters:
        if not isinstance(chapter, dict) or set(chapter) - {"title", "sections", "target_chars"}:
            raise ValueError("Chapter fields: title, sections, optional target_chars")
        hint, names, target = chapter.get("title"), chapter.get("sections"), chapter.get("target_chars")
        if not isinstance(hint, str) or not hint.strip() or "\n" in hint or "\r" in hint:
            raise ValueError("Chapter title must be a non-empty single line")
        if not names:
            raise ValueError("Each chapter must select at least one packet section")
        if target is not None and (type(target) is not int or target <= 0):
            raise ValueError("target_chars must be a positive integer")
        tasks.append({"title": hint, "sections": names, "material": select(names),
                      "shared": common, "target_chars": target})
    missing = set(chunks) - assigned
    if missing:
        raise ValueError("Unassigned packet headings: " + ", ".join(sorted(missing)))
    return title.strip(), tasks


def execute_chapters(args, run, record, generate):
    if args.jobs <= 0:
        raise ValueError("jobs must be positive")
    output = args.out.expanduser().resolve()
    inputs = [args.packet, args.plan, args.profile, args.spec]
    if output.is_relative_to(run) or any(output == p.expanduser().resolve() for p in inputs if p):
        raise ValueError("Output must differ from inputs and be outside the run directory")
    packet, spec_text, evidence_text = prepare_packet(args, run, output)
    plan = json.loads(read_text(args.plan)) if args.plan else None
    title, tasks = prepare(packet, plan)
    profile = read_text(args.profile) if args.profile else ""
    previous = output.read_bytes() if output.exists() else None
    (run / "packet.md").write_bytes(packet.encode("utf-8"))
    if plan is not None:
        save_json(run / "plan.json", plan)
    record.update(output=str(output), status="running", chapters=len(tasks), review_mode="continue",
                  model_requested=args.model, effort=args.effort, language=args.language)
    common = common_instruction(args.language)
    save_json(run / "run.json", record)

    def chapter(index, task):
        folder = run / f"chapter-{index + 1:02d}"
        folder.mkdir(mode=0o700)
        evidence = "共通の背景・制約:\n" + task["shared"] + "\n\nこの章で説明する材料:\n" + task["material"]
        (folder / "packet.md").write_bytes(evidence.encode("utf-8"))
        layout = ("文書全体の本文を書いてください。" if task["title"] is None else
                  f"文書「{title}」の一章を書いてください。章題の案: {task['title']}。\n"
                  "先頭は ## の章見出しとし、章内の見出しには ### 以下を使ってください。章題も指定された出力言語として自然に整えてかまいません。")
        target = task.get("target_chars")
        length = (f"\nこの章は {target} 字程度を目安にします。" if target else "")
        prompt = common + "\n" + layout + length
        if task["title"] is not None:
            prompt += "\n共通の背景は文脈として使い、この章の材料を説明してください。他の章の説明を繰り返さないでください。"
        if profile:
            prompt += "\n今回の追加の文体設定:\n" + profile
        prompt += source_prompt(evidence, spec_text, evidence_text) + "\n\n" + BODY_INSTRUCTION
        destination = folder / "write"
        destination.mkdir(mode=0o700)
        phase_record = {"operation": "write", "run_dir": str(destination)}
        started = time.monotonic()
        try:
            body = generate(args, destination, phase_record, prompt)
        except (OSError, ValueError, subprocess.TimeoutExpired) as error:
            raise ValueError(f"Chapter {index + 1} write failed: {phase_record.get('error', str(error))}; inspect {destination}") from error
        (destination / "draft.md").write_bytes(body.encode("utf-8"))
        result = {"title_hint": task["title"], "sections": task["sections"], "target_chars": target,
                  "write": {"run_dir": str(destination), "characters": len(body),
                            "model_used": phase_record["model_used"],
                            "warnings": phase_record.get("warnings", []),
                            "elapsed_seconds": round(time.monotonic() - started, 3)}}
        save_json(folder / "chapter.json", result)
        return body, result

    # Each writer is isolated; preserve plan order despite completion order.
    with ThreadPoolExecutor(max_workers=min(args.jobs, len(tasks))) as pool:
        futures = [pool.submit(chapter, i, task) for i, task in enumerate(tasks)]
        results = [future.result() for future in futures]
    body = "\n\n".join(text.strip() for text, _ in results) + "\n"
    if title:
        body = f"# {title}\n\n" + body
    if (output.read_bytes() if output.exists() else None) != previous:
        raise ValueError("Output changed while Gemini was running; chapter results are saved")
    (run / "draft.md").write_bytes(body.encode("utf-8"))
    atomic_write(output, body)
    record.update(status="needs_review", chapter_results=[result for _, result in results],
                  warnings=[warning for _, result in results for warning in result["write"]["warnings"]],
                  models_used=sorted({result["write"]["model_used"] for _, result in results}))
    return 0

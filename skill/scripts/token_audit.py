#!/usr/bin/env python3
"""Auditoria somente-leitura de tokens em transcripts do Antigravity CLI."""
import argparse
import glob
import json
import os
import re
import sys

BRAIN = os.path.expanduser("~/.gemini/antigravity-cli/brain")

PHASES = ("pre_plan", "slice", "validation", "other")
SLICE_MARKERS = ("herdr-dispatch", "queue.py")
VALIDATION_MARKERS = (
    "git diff", "git status", "git log", "git show",
    "pytest", "unittest", "npm test", "install.sh --check",
    "mypy", "ruff", "flake8", "eslint", "token_audit.py",
)
TEXT_SLICE_MARKERS = SLICE_MARKERS + ("slice t", "fatia t", "despacho", "executor")
TEXT_VALIDATION_MARKERS = VALIDATION_MARKERS + ("validação", "validacao", "revisão", "revisao")
CMD_PREFIX = r"(?:^|[;&|]\s*)(?:env\s+)?(?:[A-Za-z_][\w.-]*=\S+\s+)*"
DISPATCH_RE = re.compile(CMD_PREFIX + r"(?:\S*/)?herdr-dispatch\b", re.MULTILINE)
QUEUE_RE = re.compile(
    CMD_PREFIX
    + r"(?:python3?\s+)?"
    + r"(?:\"[^\"]*queue\.py\"|'[^']*queue\.py'|\S*queue\.py"
    + r"|\"\$\{?[A-Za-z_]\w*\}?\"|\$\{?[A-Za-z_]\w*\}?)"
    + r"\s+(?:--\w+(?:=\S+|\s+\S+)?\s+)*"
    + r"(init|start|prompt|validating|record|done|fail|status|compacted|approve|add|show)\b",
    re.MULTILINE,
)
QUEUE_START_CMDS = {"start", "prompt", "validating", "record", "done", "fail", "approve"}


def latest_transcript():
    pat = os.path.join(BRAIN, "*", ".system_generated", "logs", "transcript_full.jsonl")
    files = glob.glob(pat)
    if not files:
        sys.exit(f"Nenhum transcript encontrado em {BRAIN}")
    return max(files, key=os.path.getmtime)


def event_text(ev):
    parts = [ev[k] for k in ("content", "thinking") if isinstance(ev.get(k), str)]
    if ev.get("tool_calls"):
        parts.append(json.dumps(ev["tool_calls"], ensure_ascii=False))
    return "\n".join(parts)


def load(path):
    with open(path, encoding="utf-8") as fh:
        evs = [json.loads(line) for line in fh if line.strip()]
    pending, cats = [], []
    for ev in evs:
        if ev.get("type") == "PLANNER_RESPONSE":
            pending = [t.get("name", "tool") for t in ev.get("tool_calls") or []]
        if ev.get("type") == "GENERIC" and pending:
            cats.append(pending.pop(0))
        else:
            cats.append(ev.get("type", "?"))
    return evs, cats


def preview(text, width=60):
    return " ".join(text.split())[:width]


def tool_command(tc):
    args = tc.get("args") or tc.get("arguments") or tc.get("input") or {}
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except json.JSONDecodeError:
            return ""
    if not isinstance(args, dict):
        return ""
    for key in ("CommandLine", "command", "command_line", "cmd", "Command"):
        value = args.get(key)
        if isinstance(value, str):
            return value
    return ""


def is_start_command(cmd):
    if DISPATCH_RE.search(cmd):
        return True
    for match in QUEUE_RE.finditer(cmd):
        if match.group(1) in QUEUE_START_CMDS:
            return True
    return False


def queue_subcommand(cmd):
    for match in QUEUE_RE.finditer(cmd):
        return match.group(1)
    return None


def command_phase(cmd):
    low = cmd.lower()
    if DISPATCH_RE.search(cmd) or queue_subcommand(cmd):
        return "slice"
    if any(m in low for m in VALIDATION_MARKERS):
        return "validation"
    return None


def text_phase(text, started):
    if not started:
        return "pre_plan"
    low = text.lower()
    if any(m in low for m in TEXT_SLICE_MARKERS):
        return "slice"
    if any(m in low for m in TEXT_VALIDATION_MARKERS):
        return "validation"
    return "other"


def classify_phases(evs):
    phases = []
    pending = []
    started = False
    for ev in evs:
        typ = ev.get("type")
        if typ == "PLANNER_RESPONSE":
            calls = ev.get("tool_calls") or []
            pending = []
            ev_phase = None
            if not started and any(
                is_start_command(tool_command(tc)) for tc in calls
            ):
                started = True
            for tc in calls:
                cmd = tool_command(tc)
                if not started:
                    ph = "pre_plan"
                else:
                    ph = command_phase(cmd) or "other"
                pending.append(ph)
                if ph == "slice":
                    ev_phase = "slice"
                elif ph == "validation" and ev_phase is None:
                    ev_phase = "validation"
            if not started:
                phases.append("pre_plan")
            elif ev_phase:
                phases.append(ev_phase)
            elif calls:
                phases.append("other")
            else:
                phases.append(text_phase(event_text(ev), started))
        elif typ == "GENERIC" and pending:
            phases.append(pending.pop(0))
        else:
            phases.append("pre_plan" if not started else "other")
    return phases


def weighted_cost(ev, weights):
    return (
        int(ev.get("input_tokens") or 0) * weights["input"]
        + int(ev.get("cache_read_tokens") or 0) * weights["cache_read"]
        + int(ev.get("output_tokens") or 0) * weights["output"]
    )


def parse_args(argv=None):
    parser = argparse.ArgumentParser(
        description="Auditoria somente-leitura de tokens em transcripts do Antigravity CLI."
    )
    parser.add_argument("transcript", nargs="?", help="transcript_full.jsonl")
    parser.add_argument("--weight-input", type=float, default=1.0)
    parser.add_argument("--weight-cache-read", type=float, default=0.1)
    parser.add_argument("--weight-output", type=float, default=4.0)
    args = parser.parse_args(argv)
    args.weights = {
        "input": args.weight_input,
        "cache_read": args.weight_cache_read,
        "output": args.weight_output,
    }
    return args


def main():
    args = parse_args()
    path = args.transcript or latest_transcript()
    evs, cats = load(path)
    phases = classify_phases(evs)
    texts = [event_text(ev) for ev in evs]
    toks = [len(t) // 4 for t in texts]
    n = len(evs)

    segs, cur = [], []
    for i, ev in enumerate(evs):
        if ev.get("type") == "CHECKPOINT" and cur:
            segs.append(cur)
            cur = []
        cur.append(i)
    if cur:
        segs.append(cur)

    acc, rem = [0] * n, [0] * n
    for seg in segs:
        pr = [i for i in seg if evs[i].get("type") == "PLANNER_RESPONSE"]
        p = 0
        for i in seg:
            while p < len(pr) and pr[p] <= i:
                p += 1
            rem[i] = len(pr) - p
            acc[i] = toks[i] * rem[i]

    real = {k: sum(int(ev.get(k) or 0) for ev in evs
                   if ev.get("type") in ("PLANNER_RESPONSE", "CHECKPOINT"))
            for k in ("input_tokens", "cache_read_tokens", "output_tokens")}
    print(f"Transcript: {path}")
    print(f"Eventos: {n} | Estimativa direta: ~{sum(toks):,} tokens (chars//4)")
    print("Tokens reais (apenas Planejador; PLANNER_RESPONSE+CHECKPOINT): "
          f"input={real['input_tokens']:,} cache_read={real['cache_read_tokens']:,} "
          f"output={real['output_tokens']:,}")

    by = {}
    for cat, tok in zip(cats, toks):
        rec = by.setdefault(cat, [0, 0])
        rec[0] += tok
        rec[1] += 1
    print("\n== Breakdown por categoria ==")
    print(f"{'categoria':<18} {'~tokens':>10} {'eventos':>8} {'~KB':>8}")
    for cat, (tok, cnt) in sorted(by.items(), key=lambda x: -x[1][0]):
        print(f"{cat:<18} {tok:>10,} {cnt:>8} {tok * 4 / 1024:>8.1f}")

    fby = {ph: [0, 0, 0.0] for ph in PHASES}
    for ev, ph, tok in zip(evs, phases, toks):
        rec = fby[ph]
        rec[0] += tok
        rec[1] += 1
        rec[2] += weighted_cost(ev, args.weights)
    print("\n== Breakdown por fase ==")
    print(f"{'fase':<12} {'~tokens':>10} {'eventos':>8} {'custo_rel':>12}")
    for ph in PHASES:
        tok, cnt, cost = fby[ph]
        print(f"{ph:<12} {tok:>10,} {cnt:>8} {cost:>12,.1f}")

    print("\n== Top 10 eventos (tokens diretos) ==")
    for r, i in enumerate(sorted(range(n), key=lambda i: -toks[i])[:10], 1):
        print(f"{r:>2}. step={evs[i].get('step_index', i)} [{cats[i]}] "
              f"~{toks[i]:,} tok | {preview(texts[i])}")

    print("\n== Top 5 vilões acumulados (tokens x turnos restantes) ==")
    for r, i in enumerate(sorted(range(n), key=lambda i: -acc[i])[:5], 1):
        print(f"{r:>2}. step={evs[i].get('step_index', i)} [{cats[i]}] "
              f"impacto={acc[i]:,} (~{toks[i]:,} x {rem[i]} turnos) | {preview(texts[i])}")

    print("\n== Recomendações ==")
    tips = []
    last_seg = sum(toks[i] for i in segs[-1]) if segs else 0
    if last_seg > 25000:
        tips.append(f"Contexto atual ~{last_seg:,} tok sem novo /compact (>25k); rode /compact.")
    big = [(i, len(texts[i].splitlines())) for i in range(n)
           if cats[i] == "read_file" and len(texts[i].splitlines()) > 300]
    for i, lines in sorted(big, key=lambda x: -toks[x[0]])[:3]:
        tips.append(f"Leitura grande: step={evs[i].get('step_index', i)} ~{toks[i]:,} tok "
                    f"({lines} linhas) | {preview(texts[i], 50)}")
    if not tips:
        tips.append("Nenhum alerta: contexto sob controle.")
    for tip in tips:
        print(f"- {tip}")


if __name__ == "__main__":
    main()

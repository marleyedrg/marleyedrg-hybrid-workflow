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
    + r"(?:(?:\S*/)?python3?(?:\s+-\S+)*\s+)?"
    + r"(?:"
    + r"\"[^\"]*(?:queue\.py|\$\{?[A-Za-z_]\w*\}?)[^\"]*\""
    + r"|'[^']*(?:queue\.py|\$\{?[A-Za-z_]\w*\}?)[^']*'"
    + r"|\S*queue\.py"
    + r"|\$\{?[A-Za-z_]\w*\}?(?:/\S*)?"
    + r")"
    + r"\s+(?:[^\s;&|]+\s+)*?"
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


def tool_args(tc):
    args = tc.get("args") or tc.get("arguments") or tc.get("input") or {}
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except json.JSONDecodeError:
            return {}
    return args if isinstance(args, dict) else {}


def tool_command(tc):
    args = tool_args(tc)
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


QUEUE_ID_RE = re.compile(r"--id(?:=|\s+)(?:\"([^\"]+)\"|'([^']+)'|([^\s]+))")
CMD_SEP_RE = re.compile(r"\s*(?:&&|\|\||;|\|)\s*")
PATH_KEYS = (
    "Path", "path", "file_path", "FilePath", "TargetFile", "target_file",
    "AbsolutePath", "absolute_path", "filename", "file",
)


def iter_queue_commands(cmd):
    for match in QUEUE_RE.finditer(cmd):
        sub = match.group(1)
        rest = cmd[match.end():]
        rest = CMD_SEP_RE.split(rest, 1)[0]
        id_match = QUEUE_ID_RE.search(rest)
        qid = None
        if id_match:
            qid = next((g for g in id_match.groups() if g is not None), None)
            if qid is not None:
                qid = qid.strip("\"'")
        yield sub, qid, "--retry" in rest


def tool_path(tc):
    args = tool_args(tc)
    for key in PATH_KEYS:
        value = args.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def is_plan_write_tc(tc):
    name = (tc.get("name") or "").lower()
    if not any(w in name for w in ("write", "edit", "create", "replace", "patch")):
        return False
    path = tool_path(tc).replace("\\", "/").lower()
    if path and ("plan" in path or "plano" in path):
        return True
    args = tool_args(tc)
    for key in ("Content", "content", "new_string", "new_str"):
        content = args.get(key)
        if isinstance(content, str) and "### Slice" in content:
            return True
    return False


def classify_by_phase(evs):
    phases = []
    pending = []
    flow_started = False
    state = "pre_plan"
    active_slice = None
    for ev in evs:
        typ = ev.get("type")
        if typ == "PLANNER_RESPONSE":
            calls = ev.get("tool_calls") or []
            plan_write = any(is_plan_write_tc(tc) for tc in calls)
            new_state = state
            for tc in calls:
                cmd = tool_command(tc)
                if not cmd:
                    continue
                for sub, qid, _retry in iter_queue_commands(cmd):
                    if sub == "init":
                        flow_started = True
                    elif sub == "start":
                        flow_started = True
                        if qid:
                            active_slice = qid
                        new_state = f"slice:{active_slice or '?'}"
                    elif sub == "validating":
                        flow_started = True
                        new_state = "validation"
                    elif sub == "done":
                        flow_started = True
                        active_slice = None
                        new_state = "post"
                if DISPATCH_RE.search(cmd):
                    flow_started = True
                    if not new_state.startswith("slice:"):
                        new_state = "validation"
            state = new_state
            ev_phase = "plan_write" if plan_write else state
            if not flow_started and not plan_write and not calls:
                ev_phase = "pre_plan"
            phases.append(ev_phase)
            pending = [ev_phase] * len(calls)
        elif typ == "GENERIC" and pending:
            phases.append(pending.pop(0))
        else:
            phases.append(state if flow_started else "pre_plan")
    return phases


def count_large_reads(evs):
    count = 0
    pending = []

    def range_from_args(args):
        def first(keys):
            for key in keys:
                value = args.get(key)
                if value is not None and value != "":
                    try:
                        return int(value)
                    except (TypeError, ValueError):
                        return None
            return None

        start = first(("StartLine", "start_line", "startLine", "start", "Start"))
        end = first(("EndLine", "end_line", "endLine", "end", "End"))
        limit = first(("Limit", "limit", "Count", "count", "num_lines"))
        return start, end, limit

    for ev in evs:
        typ = ev.get("type")
        if typ == "PLANNER_RESPONSE":
            pending = []
            for tc in ev.get("tool_calls") or []:
                name = (tc.get("name") or "").lower()
                if name != "read_file":
                    pending.append({"name": name, "counted": True})
                    continue
                args = tool_args(tc)
                start, end, limit = range_from_args(args)
                has_range = start is not None or end is not None or limit is not None
                if has_range:
                    a = start if start is not None else 1
                    if end is not None:
                        span = end - a + 1
                    elif limit is not None:
                        span = limit
                    else:
                        span = 0
                    if span > 150:
                        count += 1
                    pending.append({"name": name, "counted": True})
                else:
                    pending.append({"name": name, "counted": False})
        elif typ == "GENERIC" and pending:
            call = pending.pop(0)
            if call.get("name") == "read_file" and not call.get("counted"):
                content = ev.get("content")
                if not isinstance(content, str):
                    content = ev.get("output") if isinstance(ev.get("output"), str) else ""
                if len(content.splitlines()) > 150:
                    count += 1
    return count


def count_full_git_diffs(evs):
    count = 0
    for ev in evs:
        if ev.get("type") != "PLANNER_RESPONSE":
            continue
        for tc in ev.get("tool_calls") or []:
            cmd = tool_command(tc)
            if not cmd:
                continue
            for segment in CMD_SEP_RE.split(cmd):
                if "--stat" in segment:
                    continue
                count += len(re.findall(r"\bgit\s+diff\b", segment))
    return count


def scan_queue_usage(evs):
    attempts = {}
    done_ids = set()
    done_count = 0
    for ev in evs:
        if ev.get("type") != "PLANNER_RESPONSE":
            continue
        for tc in ev.get("tool_calls") or []:
            cmd = tool_command(tc)
            if not cmd:
                continue
            for sub, qid, _retry in iter_queue_commands(cmd):
                if sub == "start":
                    key = qid or "?"
                    attempts[key] = attempts.get(key, 0) + 1
                elif sub == "done":
                    done_count += 1
                    if qid:
                        done_ids.add(qid)
    n_done = len(done_ids) if done_ids else done_count
    return attempts, n_done


def by_phase_order(phase):
    if phase == "pre_plan":
        return (0, 0, "")
    if phase == "plan_write":
        return (1, 0, "")
    if phase.startswith("slice:"):
        return (2, 0, phase)
    if phase == "validation":
        return (3, 0, "")
    if phase == "post":
        return (4, 0, "")
    return (5, 0, phase)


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


def print_by_phase(evs, cats, weights, accepted):
    phases = classify_by_phase(evs)
    total_weighted = sum(weighted_cost(ev, weights) for ev in evs)

    print("\n== Pesos usados ==")
    print(
        f"input={weights['input']:g}, cache_read={weights['cache_read']:g}, "
        f"output={weights['output']:g} (substitua pelos preços do provedor)"
    )

    grid = {}
    for ev, ph, cat in zip(evs, phases, cats):
        rec = grid.setdefault((ph, cat), [0.0, 0])
        rec[0] += weighted_cost(ev, weights)
        rec[1] += 1

    print("\n== Breakdown por fase x categoria ==")
    print(f"{'fase':<14} {'categoria':<18} {'custo_ponderado':>16} {'percentual':>11}")
    items = sorted(
        grid.items(), key=lambda item: (by_phase_order(item[0][0]), -item[1][0])
    )
    phases_with_cost = {ph for (ph, _cat), (cost, _cnt) in items if cost != 0.0}
    for (ph, cat), (cost, cnt) in items:
        if cost == 0.0 and ph in phases_with_cost:
            continue
        pct = (cost / total_weighted * 100.0) if total_weighted else 0.0
        print(f"{ph:<14} {cat:<18} {cost:>16,.1f} {pct:>10.1f}%")
    print(f"Total ponderado: {total_weighted:,.1f}")

    large_reads = count_large_reads(evs)
    full_diffs = count_full_git_diffs(evs)
    attempts, n_done = scan_queue_usage(evs)
    attempts_str = (
        ", ".join(f"{sid}={n}" for sid, n in sorted(attempts.items()))
        if attempts else "nenhuma"
    )
    divisor = max(n_done, accepted or 1)
    cost_per_accepted = total_weighted / divisor
    print("\n== Indicadores extras ==")
    print(f"Leituras de arquivo inteiro com >150 linhas: {large_reads}")
    print(f"git diff sem --stat lidos: {full_diffs}")
    print(f"Tentativas por fatia: {attempts_str}")
    print(f"n_done: {n_done} | accepted: {accepted if accepted is not None else '-'}")
    print(f"custo_por_aceito: {cost_per_accepted:,.1f}")


def parse_args(argv=None):
    parser = argparse.ArgumentParser(
        description="Auditoria somente-leitura de tokens em transcripts do Antigravity CLI."
    )
    parser.add_argument("transcript", nargs="?", help="transcript_full.jsonl")
    parser.add_argument(
        "--weight-input", "--w-input", dest="w_input", type=float, default=None,
        help="Peso de input tokens (padrão 1.0).",
    )
    parser.add_argument(
        "--weight-cache-read", "--w-cache", dest="w_cache", type=float, default=None,
        help="Peso de cache_read tokens (padrão 0.1).",
    )
    parser.add_argument(
        "--weight-output", "--w-output", dest="w_output", type=float, default=None,
        help="Peso de output tokens (padrão 4.0 sem --by-phase, 5.0 com --by-phase).",
    )
    parser.add_argument(
        "--by-phase", action="store_true",
        help="Relatório por fase x categoria com custo ponderado e indicadores extras.",
    )
    parser.add_argument(
        "--accepted", type=int, default=None,
        help="Número de itens aceitos para custo_por_aceito (opcional).",
    )
    parser.add_argument(
        "--since-last-compact", action="store_true",
        help="Considera apenas eventos a partir do último CHECKPOINT.",
    )
    args = parser.parse_args(argv)
    default_output = 5.0 if args.by_phase else 4.0
    args.weights = {
        "input": args.w_input if args.w_input is not None else 1.0,
        "cache_read": args.w_cache if args.w_cache is not None else 0.1,
        "output": args.w_output if args.w_output is not None else default_output,
    }
    return args


def main():
    args = parse_args()
    path = args.transcript or latest_transcript()
    evs, cats = load(path)
    if args.since_last_compact:
        last_checkpoint = None
        for i, (ev, cat) in enumerate(zip(evs, cats)):
            if ev.get("type") == "CHECKPOINT" or cat == "CHECKPOINT":
                last_checkpoint = i
        if last_checkpoint is not None:
            evs, cats = evs[last_checkpoint:], cats[last_checkpoint:]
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

    if args.by_phase:
        print_by_phase(evs, cats, args.weights, args.accepted)
    else:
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

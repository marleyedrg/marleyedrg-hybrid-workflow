#!/usr/bin/env python3
"""Auditoria somente-leitura de tokens em transcripts do Antigravity CLI."""
import glob
import json
import os
import sys

BRAIN = os.path.expanduser("~/.gemini/antigravity-cli/brain")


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


def main():
    path = sys.argv[1] if len(sys.argv) > 1 else latest_transcript()
    evs, cats = load(path)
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

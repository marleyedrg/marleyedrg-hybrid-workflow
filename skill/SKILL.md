---
name: hybrid-workflow
description: >-
  Runbook declarativo do Hybrid Workflow: despacho via herdr-dispatch, fila em
  lote com queue.py e checkpoint /compact. Use para 4+ arquivos, 2+ módulos
  independentes, varreduras, refactors ou features em fatias.
---

# Hybrid Workflow

Fonte única de verdade para Planejador + Executor (qualquer IA).

> **Resumo operacional v1.5:** carregue `SKILL.core.md` (≤15 linhas) por padrão; este arquivo é a referência completa, consultada sob demanda.

## 1. Despacho (`herdr-dispatch --wait --close`)

Sintaxe: `herdr-dispatch --wait --close [--worker <perfil>] [--risk <low|medium|high>] [--timeout <sec>] <target_dir> "<prompt>"`

- `--worker`: `deepseek` (padrão), `claude`, `codex`, `aider` ou custom (`HYBRID_WORKER_CMD`); padrão do usuário em `~/.config/hybrid-workflow/env`.
- `--risk <low|medium|high>`: escolhe o worker por `HYBRID_WORKER_LOW/MEDIUM/HIGH` quando `--worker` não é passado (precedência: `--worker` > `HYBRID_WORKER_<RISK>` > `HYBRID_WORKER` > `deepseek`).
- `--timeout <sec>`: teto de espera (padrão 300s); só em fatias pesadas.
- `--close`: obrigatório por padrão para fechar o pane ao concluir (omitir apenas se precisar inspecionar o pane aberto).
- Prompt ultra-enxuto: caminho do plano + seção/fatia + 1 restrição não-óbvia; nunca repetir o que já está no plano.
- `--risk high` no fluxo pequeno (1–3 arquivos) exige `ok` explícito do usuário antes de despachar.
- Antes de concluir: revisar `git diff` e rodar os critérios de aceite localmente; falha = máx. 2 tentativas, depois replanejar.
- `Accept` = comando executável; saída mínima no sucesso e completa em falha.
- **Outline (>150 linhas):** para qualquer arquivo >150 linhas, extrair assinaturas/símbolos e ler só as faixas necessárias.
- **100% Executor escreve/muta:** toda escrita e comando mutador (incluindo rollback `git reset --hard <baseline>`) é do Executor, nunca do Planejador.
- **Commits:** sem trailers de atribuição automáticos; preservar `user.name`/`user.email` do Git.

## 2. Fila em Lote (`scripts/queue.py`)

- **Gatilho:** 4+ arquivos ou 2+ módulos independentes.
- **Plano único fora do repo, imutável:** `## Slice t1..tN`, `## Invariantes Críticas`; estado único em `<scratch>/hybrid-queue.json` (injetado pelo `hook_guard.py`) — nunca `## Estado da Fila` no Markdown, zero `edit_file` no plano entre fatias.
- **Template Spec-First compacto (compatível com `queue.py init --from-plan`)** — concentre tokens em assinaturas, tipos, invariantes e bordas (sem seção final duplicada de aceites):
  ```markdown
  ### Slice t1 — <Título curto>
  - **Risk:** `low` | **Files:** `a.py, b.py` | **Deps:** `-` | **Contracts:** `-`
  - **Accept:** `pytest tests/test_a.py -q`
  - **Spec:** assinaturas exatas, tipos, regras de borda (zero prosa redundante).
  ```
- **Fluxo (v1.5):** `init --from-plan <plan.md>` (uma chamada; valida IDs/risk/files/Accept e teto de 3 arquivos/fatia) `→ start --id <id> [--baseline <sha>] → prompt --id <id> → validating --id <id> → record --id <id> [--contract ...] [--deviation ...] [--none] → done --id <id> [--commit <sha>] | fail --id <id> --reason "..."`; `approve` para `--risk high`, `status [--json]`, `compacted`; `add` só para ajustes manuais.
- **Baseline:** `start --baseline <sha>` exige árvore limpa (`git status --porcelain`); árvore suja ou SHA inválido sai com código 2 (sem stash automático). Fatia com baseline exige `record` ou `--none` antes de `done`; `fail` imprime `rollback (Executor): git reset --hard <baseline>` (o Planejador não executa).
- **Marcha:** `serial` (padrão) ou `worktree` (teto 3 simultâneas, apenas itens sem arquivos/contratos em comum).
- **`--risk` (na dúvida, sobe um nível):** `high` = auth/permissoes, dinheiro/faturamento, schema/migracao de banco, segredos/seguranca, delecao irreversivel ou scripts de infra/instalacao; `medium` = logica de negocio core, contratos de API, concorrencia/estado compartilhado ou refactor com multiplos chamadores; `low` = docs, testes isolados, UI/estilo simples ou arquivos novos sem efeito colateral.
- **Gate de validacao:** `low` = diff + checks locais; `medium`/`high` = revisao adversarial (plano x git diff) com evidencia `arquivo:linha` e veredito `GO` (`done`), `RESHAPE` (`fail`) ou `KILL` (replan).

## 3. Checkpoint 0 e `/compact`

- **Checkpoint 0 (condicional em plano de fila, 4+ arquivos):** ao entregar o plano, exigir aprovação via **`/compact aprovado`** antes de `t1` **apenas quando o planejamento foi pesado** (>10k–12k tokens ou múltiplas leituras de código/skills) — descarta da janela o prompt `/plan`, as leituras exploratórias e o payload do `write_file` (o plano permanece salvo em disco para `t1..tN`). Em planos leves, aprovar direto sem `/compact` para não desperdiçar output de sumarização.
- **Entre fatias:** ao fechar `tN`, validar localmente, registrar via `queue.py validating`/`record`/`done` e encerrar o turno pedindo `/compact` antes de `tN+1` (sem editar o plano). Rodar `queue.py compacted` após o compact quando `slices_since_compact >= 2` ou antes da próxima fatia `--risk high`.
- Na retomada, ler apenas: `queue.py status` + `## Slice tN+1` (estado também é injetado pelo `hook_guard.py`).
- Nunca reler arquivos/diffs de fatias `done`.
- Validacao com saida minima no sucesso (ex.: `git diff --stat`, `pytest -q`) e erro completo em falha; usar subagente leve apenas para localizar arquivos, mantendo leitura direta de codigo critico no Planejador.

## 4. Contrato dos Scripts e Comandos Rápidos

- **Não leia o código-fonte de `queue.py`, `token_audit.py` ou `herdr-dispatch`; use os comandos abaixo.**
- `token_audit.py [<transcript_full.jsonl>]`: saída = tokens reais do Planejador, breakdown por categoria, top 10 diretos e top 5 acumulados (sem argumento, usa o transcript mais recente).

```bash
SKILL_DIR="$HOME/.agents/skills/hybrid-workflow"
STATE="<scratch>/hybrid-queue.json"
PLAN="<plano>.md"

python3 "$SKILL_DIR/scripts/queue.py" --state "$STATE" init --max-worktrees 3 --from-plan "$PLAN"
python3 "$SKILL_DIR/scripts/queue.py" --state "$STATE" start --id t1 --mode serial [--baseline <sha>]
python3 "$SKILL_DIR/scripts/queue.py" --state "$STATE" prompt --id t1 [--report <path>]
python3 "$SKILL_DIR/scripts/queue.py" --state "$STATE" validating --id t1
python3 "$SKILL_DIR/scripts/queue.py" --state "$STATE" record --id t1 [--contract "..."] [--deviation "..."] [--none]
python3 "$SKILL_DIR/scripts/queue.py" --state "$STATE" done --id t1 [--commit <sha>]
python3 "$SKILL_DIR/scripts/queue.py" --state "$STATE" fail --id t1 --reason "..."
python3 "$SKILL_DIR/scripts/queue.py" --state "$STATE" status [--json]
python3 "$SKILL_DIR/scripts/queue.py" --state "$STATE" compacted
python3 "$SKILL_DIR/scripts/token_audit.py" [<transcript_full.jsonl>]
```

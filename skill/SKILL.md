---
name: hybrid-workflow
description: >-
  Runbook declarativo do Hybrid Workflow: despacho via herdr-dispatch, fila em
  lote com queue.py e checkpoint /compact. Use para 4+ arquivos, 2+ módulos
  independentes, varreduras, refactors ou features em fatias.
---

# Hybrid Workflow

Fonte única de verdade para Planejador + Executor (qualquer IA).

## 1. Despacho (`herdr-dispatch --wait --close`)

Sintaxe: `herdr-dispatch --wait --close [--worker <perfil>] [--risk <low|medium|high>] [--timeout <sec>] <target_dir> "<prompt>"`

- `--worker`: `deepseek` (padrão), `claude`, `codex`, `aider` ou custom (`HYBRID_WORKER_CMD`); padrão do usuário em `~/.config/hybrid-workflow/env`.
- `--risk <low|medium|high>`: escolhe o worker por `HYBRID_WORKER_LOW/MEDIUM/HIGH` quando `--worker` não é passado (precedência: `--worker` > `HYBRID_WORKER_<RISK>` > `HYBRID_WORKER` > `deepseek`).
- `--timeout <sec>`: teto de espera (padrão 300s); só em fatias pesadas.
- `--close`: obrigatório por padrão para fechar o pane ao concluir (omitir apenas se precisar inspecionar o pane aberto).
- Prompt ultra-enxuto: caminho do plano + seção/fatia + 1 restrição não-óbvia; nunca repetir o que já está no plano.
- Antes de concluir: revisar `git diff` e rodar os critérios de aceite localmente; falha = máx. 2 tentativas, depois replanejar.

## 2. Fila em Lote (`scripts/queue.py`)

- **Gatilho:** 4+ arquivos ou 2+ módulos independentes.
- **Plano único fora do repo:** `## Estado da Fila`, `## Slice t1..tN`, `## Invariantes Críticas`; estado JSON em `<scratch>/hybrid-queue.json` (nunca dentro do repo).
- **Fluxo:** `init → add → start → validating → done | fail` (com `approve` para `--risk high`).
- **Marcha:** `serial` (padrão) ou `worktree` (teto 3 simultâneas, apenas itens sem arquivos/contratos em comum).
- **`--risk` (na dúvida, sobe um nível):** `high` = auth/permissoes, dinheiro/faturamento, schema/migracao de banco, segredos/seguranca, delecao irreversivel ou scripts de infra/instalacao; `medium` = logica de negocio core, contratos de API, concorrencia/estado compartilhado ou refactor com multiplos chamadores; `low` = docs, testes isolados, UI/estilo simples ou arquivos novos sem efeito colateral.
- **Gate de validacao:** `low` = diff + checks locais; `medium`/`high` = revisao adversarial (plano x git diff) com evidencia `arquivo:linha` e veredito `GO` (`done`), `RESHAPE` (`fail`) ou `KILL` (replan).

## 3. Checkpoint `/compact`

- Ao fechar `tN`: validar localmente, atualizar `## Estado da Fila`, encerrar o turno pedindo `/compact` antes de `tN+1`.
- Na retomada, ler apenas: `queue.py status` + `## Estado da Fila` + `## Slice tN+1`.
- Nunca reler arquivos/diffs de fatias `done`.
- Validacao com saida minima no sucesso (ex.: `git diff --stat`, `pytest -q`) e erro completo em falha; usar subagente leve apenas para localizar arquivos, mantendo leitura direta de codigo critico no Planejador.

## 4. Comandos Rápidos

```bash
SKILL_DIR="$HOME/.agents/skills/hybrid-workflow"
STATE="<scratch>/hybrid-queue.json"

python3 "$SKILL_DIR/scripts/queue.py" --state "$STATE" init --max-worktrees 3
python3 "$SKILL_DIR/scripts/queue.py" --state "$STATE" add --id t1 --title "..." --files a,b --acceptance "cmd" --risk low
python3 "$SKILL_DIR/scripts/queue.py" --state "$STATE" start --id t1 --mode serial
python3 "$SKILL_DIR/scripts/queue.py" --state "$STATE" validating --id t1
python3 "$SKILL_DIR/scripts/queue.py" --state "$STATE" done --id t1
python3 "$SKILL_DIR/scripts/queue.py" --state "$STATE" fail --id t1 --reason "..."
python3 "$SKILL_DIR/scripts/queue.py" --state "$STATE" status
python3 "$SKILL_DIR/scripts/queue.py" --state "$STATE" prompt --id t1 [--report <path>]
python3 "$SKILL_DIR/scripts/token_audit.py"
```

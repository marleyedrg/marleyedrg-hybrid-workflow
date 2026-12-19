---
name: hybrid-workflow
description: >-
  Runbook declarativo do Hybrid Workflow: despacho via herdr-dispatch, fila em
  lote com queue.py e checkpoint /compact. Use para 4+ arquivos, 2+ módulos
  independentes, varreduras, refactors ou features em fatias.
---

# Hybrid Workflow

Fonte única de verdade para Planejador + Executor (qualquer IA).

> **Resumo operacional v1.5+:** carregue `SKILL.core.md` (≤18 linhas) por padrão; este arquivo é a referência completa, consultada sob demanda.

## 1. Despacho (`herdr-dispatch --wait --close`)

Sintaxe: `herdr-dispatch --wait --close [--worker <perfil>] [--risk <low|medium|high>] [--timeout <sec>] <target_dir> "<prompt>"`

- `--worker`: `deepseek` (padrão), `claude`, `codex`, `aider` ou custom (`HYBRID_WORKER_CMD`); padrão do usuário em `~/.config/hybrid-workflow/env`.
- `--risk <low|medium|high>`: escolhe o worker por `HYBRID_WORKER_LOW/MEDIUM/HIGH` quando `--worker` não é passado (precedência: `--worker` > `HYBRID_WORKER_<RISK>` > `HYBRID_WORKER` > `deepseek`).
- `--timeout <sec>`: teto de espera (padrão 300s); só em fatias pesadas.
- `--close`: obrigatório por padrão para fechar o pane ao concluir (omitir apenas se precisar inspecionar o pane aberto).
- Prompt ultra-enxuto: caminho do plano + seção/fatia + 1 restrição não-óbvia; nunca repetir o que já está no plano.
- `--risk high` no fluxo pequeno (1–3 arquivos) exige `ok` explícito do usuário antes de despachar.
- Antes de concluir: revisar `git diff` e rodar os critérios de aceite localmente; falha = máx. 2 tentativas (`queue.py start --retry`), depois `replan` (revisão tNr2) ou devolver ao usuário.
- `Accept` = comando executável; saída mínima no sucesso e completa em falha.
- **Validação por script:** `scope_check.py` (escopo, integridade de testes, skip/xfail e `--red` em `medium`/`high`); em `medium`/`high`, gate adversarial obrigatório (`GO`/`RESHAPE`/`KILL`).
- **Outline (>150 linhas):** para qualquer arquivo >150 linhas, extrair assinaturas/símbolos e ler só as faixas necessárias.
- **100% Executor escreve/muta:** toda escrita (código e testes) e comando mutador (incluindo rollback `git reset --hard <baseline>`) é do Executor, nunca do Planejador. Rollback com baseline é impresso pelo `queue.py` e executado somente pelo Executor na branch de trabalho.
- **Commits:** sem trailers de atribuição automáticos; preservar `user.name`/`user.email` do Git.
- **Modo experimental `ef`:** Executor-primeiro em tarefa pequena `low` (seção 5).

## 2. Fila em Lote (`scripts/queue.py`)

- **Gatilho:** 4+ arquivos ou 2+ módulos independentes.
- **Plano único fora do repo, imutável:** `## Slice t1..tN`, `## Invariantes Críticas`; estado único em `<scratch>/hybrid-queue.json` (injetado pelo `hook_guard.py`) — nunca `## Estado da Fila` no Markdown, zero `edit_file` no plano entre fatias.
- **Template Spec-First compacto (compatível com `queue.py init --from-plan`)** — concentre tokens em assinaturas, tipos, invariantes, bordas e `Casos:` (sem seção final duplicada de aceites):
  ```markdown
  ### Slice t1 — <Título curto>
  - **Risk:** `low` | **Files:** `a.py, b.py` | **Deps:** `-` | **Contracts:** `-`
  - **Accept:** `pytest tests/test_a.py -q`
  - **Casos:** caso 1; caso 2 (itens verificáveis, um por linha ou lista)
  - **Spec:** assinaturas exatas, tipos, regras de borda (zero prosa redundante).
  ```
- **Fluxo (v1.5+):** `init --from-plan <plan.md>` (uma chamada; valida IDs/risk/files/Accept e teto de 3 arquivos/fatia) `→ start --id <id> [--baseline <sha>] [--retry] → show --id <id> --prompt [--plan <p>] [--constraint <t>] [--report <p>] → validating --id <id> → record --id <id> [--contract ...] [--deviation ...] [--none] → done --id <id> [--commit <sha>] | fail --id <id> --reason "..."`; `approve` para `--risk high`, `replan --id <id>`, `status [--json]`, `compacted`; `add` só para ajustes manuais. `prompt` continua como alias retrocompatível de `show --prompt`.
- **`show --prompt`:** imprime bloco da fatia (com `Casos:`), `actual_contracts` das `Deps` e as regras de escopo/teste: pode ler outros arquivos; só edita os de `Files`; testes para cada item de `Casos:`; em teste existente só adicionar linhas; sem skip/xfail; rodar `Accept`; terminar com `RELATÓRIO` ≤10 linhas (`STATUS`, `FILES`, `DEVIATIONS`, `TESTS`, `TESTS_ADDED`, `NOTES`).
- **Baseline:** `start --baseline <sha>` exige árvore limpa (`git status --porcelain`); árvore suja ou SHA inválido sai com código 2 (sem stash automático). Fatia com baseline exige `record` ou `--none` antes de `done`; `done --commit <sha>` grava o commit. `fail`/`start --retry` imprimem `rollback (Executor): git reset --hard <baseline> (somente na branch de trabalho)` sem executar git; o Executor aplica.
- **Retry:** `start --retry` não exige árvore limpa nem status `na_fila` se já houve baseline/tentativa; incrementa `attempts`; na 3ª tentativa sai com código 2 (`máx. 2 tentativas: replaneje a fatia (revisão tNr2) ou devolva ao usuário`).
- **Scope check:** `scope_check.py --repo <path> --baseline <sha> --files <a,b,c> [--ignore <glob,...>] [--tests <glob,...>] [--red "<comando>"] [--json]` — código 0 se passa, 2 se falha; verifica `fora_do_escopo`, `teste_enfraquecido`, `skip_adicionado` e `vermelho` (teste deve falhar no baseline; worktree temporário é sempre removido; árvore do usuário intocada). `--red` exigido em `medium`/`high`.
- **Marcha:** `serial` (padrão) ou `worktree`/`parallel` (teto 3 simultâneas, apenas itens sem arquivos/contratos em comum).
- **`--risk` (na dúvida, sobe um nível):** `high` = auth/permissoes, dinheiro/faturamento, schema/migracao de banco, segredos/seguranca, delecao irreversivel ou scripts de infra/instalacao; `medium` = logica de negocio core, contratos de API, concorrencia/estado compartilhado ou refactor com multiplos chamadores; `low` = docs, testes isolados, UI/estilo simples ou arquivos novos sem efeito colateral.
- **Gate de validacao:** `low` = diff + checks locais; `medium`/`high` = revisao adversarial (plano x git diff) com evidencia `arquivo:linha` e veredito `GO` (`done`), `RESHAPE` (`fail`) ou `KILL` (replan).

## 3. Checkpoint 0 e `/compact`

- **Checkpoint 0 (condicional em plano de fila, 4+ arquivos):** ao entregar o plano, exigir aprovação via **`/compact aprovado`** antes de `t1` **apenas quando o planejamento foi pesado** (>10k–12k tokens ou múltiplas leituras de código/skills) — descarta da janela o prompt `/plan`, as leituras exploratórias e o payload do `write_file` (o plano permanece salvo em disco para `t1..tN`). Em planos leves, aprovar direto sem `/compact` para não desperdiçar output de sumarização.
- **Entre fatias:** ao fechar `tN`, validar localmente, registrar via `queue.py validating`/`record`/`done` e encerrar o turno pedindo `/compact` antes de `tN+1` (sem editar o plano). Rodar `queue.py compacted` após o compact quando `slices_since_compact >= 2` ou antes da próxima fatia `--risk high`.
- Na retomada, ler apenas: `queue.py status` + `## Slice tN+1` (estado também é injetado pelo `hook_guard.py`).
- Nunca reler arquivos/diffs de fatias `done`.
- Validacao com saida minima no sucesso (ex.: `git diff --stat`, `pytest -q`) e erro completo em falha; usar subagente leve apenas para localizar arquivos, mantendo leitura direta de codigo critico no Planejador.

## 4. Contrato dos Scripts e Comandos Rápidos

- **Não leia o código-fonte de `queue.py`, `scope_check.py`, `token_audit.py` ou `herdr-dispatch`; use os comandos abaixo.**
- `token_audit.py [<transcript_full.jsonl>]`: saída = tokens reais do Planejador, breakdown por categoria, top 10 diretos e top 5 acumulados; `--by-phase` adiciona custo ponderado por fase (pesos padrão `1/0.1/5` são placeholders — substitua pelos preços do provedor) e indicadores extras. Sem argumento, usa o transcript mais recente.
- `scope_check.py`: valida escopo/testes/vermelho após a fatia; nunca toca a árvore do usuário (usa git worktree temporário em `--red`).

```bash
SKILL_DIR="$HOME/.agents/skills/hybrid-workflow"
STATE="<scratch>/hybrid-queue.json"
PLAN="<plano>.md"

python3 "$SKILL_DIR/scripts/queue.py" --state "$STATE" init --max-worktrees 3 --from-plan "$PLAN"
python3 "$SKILL_DIR/scripts/queue.py" --state "$STATE" start --id t1 --mode serial [--baseline <sha>]
python3 "$SKILL_DIR/scripts/queue.py" --state "$STATE" start --id t1 --retry [--baseline <sha>]
python3 "$SKILL_DIR/scripts/queue.py" --state "$STATE" show --id t1 --prompt [--plan "$PLAN"] [--constraint "..."] [--report <path>]
python3 "$SKILL_DIR/scripts/queue.py" --state "$STATE" validating --id t1
python3 "$SKILL_DIR/scripts/queue.py" --state "$STATE" record --id t1 [--contract "..."] [--deviation "..."] [--none]
python3 "$SKILL_DIR/scripts/queue.py" --state "$STATE" done --id t1 [--commit <sha>]
python3 "$SKILL_DIR/scripts/queue.py" --state "$STATE" fail --id t1 --reason "..."
python3 "$SKILL_DIR/scripts/queue.py" --state "$STATE" replan --id t1
python3 "$SKILL_DIR/scripts/queue.py" --state "$STATE" status [--json]
python3 "$SKILL_DIR/scripts/queue.py" --state "$STATE" compacted
python3 "$SKILL_DIR/scripts/scope_check.py" --repo <path> --baseline <sha> --files <a,b> [--ignore <glob>] [--tests <glob>] [--red "<cmd>"]
python3 "$SKILL_DIR/scripts/token_audit.py" [<transcript_full.jsonl>] [--by-phase]
```

## 5. Modo experimental `ef` (Executor-primeiro)

- **Escopo:** apenas tarefa pequena (`low`), 1–3 arquivos e risco `low`. Em `medium`/`high` ou plano de fila, usar o modo `normal`.
- **Registro:** anotar `modo: ef` ou `modo: normal` no fechamento (relatório/`.trail/`) para permitir a comparação da Fase 2.
- **Fluxo `ef`:** o Planejador entrega ao Executor somente o objetivo curto + arquivos permitidos + `Accept` verificável e deixa o Executor explorar e implementar primeiro; o Planejador valida depois (`git diff`, `Accept`, `scope_check.py` em escopo/testes).
- **Falha:** se a validação falhar, 1 retry guiado (apontar o erro concreto e a correção mínima). Se falhar de novo, devolver ao usuário — não insistir nem trocar para modo normal no meio da mesma tarefa.
- **Modo `normal`:** Planejador planeja com detalhe (contratos/casos) e o Executor só executa o plano.
- **Delegação de skills (`~/.agents/skills/<nome>/SKILL.md`):** em tarefa delegada (especialmente `ef`), quando uma skill disponível em `~/.agents/skills/<nome>/SKILL.md` se aplica, o Planejador não precisa lê-la: basta indicar o caminho no prompt do despacho e exigir que o Executor leia, siga a skill e rode seus scripts de verificação no `Accept`. Exemplo:
  ```text
  Objetivo: <curto>. Files: <a, b>. Skill: leia e siga ~/.agents/skills/<nome>/SKILL.md.
  Accept: <script de verificação da skill> && <check do projeto>
  ```

## 6. Protocolo A/B da Fase 2 e Gates de decisão

- **Objetivo:** comparar `modo: ef` vs `modo: normal` em tarefas pequenas `low` (mesmo tipo/tamanho) para decidir se `ef` vira padrão.
- **Coleta:** para cada tarefa, registrar `modo`, sucesso na 1ª tentativa, nº de retries, `tokens reais` (`token_audit.py`), `Accept`/`scope_check.py` verdes e nº de devoluções ao usuário; mínimo de 5 tarefas por braço antes de decidir.
- **Gate 1 — Segurança:** `ef` só é elegível se nenhuma tarefa `ef` falhar em `Accept`, escopo ou integridade de testes já na 1ª validação do Planejador.
- **Gate 2 — Eficiência:** `ef` promove a padrão se sucesso na 1ª tentativa ≥ `normal` e o custo total (tokens + retries) for menor; empate mantém `ef` experimental.
- **Gate 3 — Retrabalho:** se `ef` exigir mais de 1 retry ou mais devoluções ao usuário que `normal`, manter experimental; se piorar em 2 medições consecutivas, descartar `ef`.
- **Decisão:** promover (`ef` padrão em `low`), manter experimental (mais dados) ou descartar; registrar a decisão e os números no `.trail/`.

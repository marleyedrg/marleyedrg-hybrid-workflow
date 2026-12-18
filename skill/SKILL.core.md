# Hybrid Workflow — Core (v1.5)

- **Fila (`queue.py`):** `init --from-plan <plano>` → `start --id <id> [--baseline <sha>]` → `prompt --id <id>` → `validating --id <id>` → `record --id <id> [--contract ...] [--deviation ...] [--none]` → `done --id <id> [--commit <sha>]` | `fail --id <id> --reason "..."`; `status [--json]`, `compacted`, `approve --id <id>`.
- **Baseline:** `start --baseline <sha>` exige árvore limpa (`git status --porcelain`); árvore suja ou SHA inválido = código 2 (sem stash automático).
- **Escrita/rollback:** 100% Executor escreve e executa comandos mutadores; no `fail` com baseline, o rollback `git reset --hard <baseline>` é instrução do Executor, nunca do Planejador.
- **Record antes de `done`:** fatia com baseline exige `record` (contratos reais/desvios) ou `--none` antes de `done`; `done` grava o commit.
- **Outline (>150 linhas):** para qualquer arquivo >150 linhas, extrair assinaturas/símbolos e ler só as faixas necessárias (nunca o arquivo inteiro).
- **Accept:** cada fatia tem `Accept` = comando executável; rodar antes de `done`, com saída mínima no sucesso e completa em falha.
- **Compact:** rodar `compacted` e pedir `/compact` após `done` quando `slices_since_compact >= 2` ou antes da próxima fatia `--risk high`.
- **Risco:** `--risk high` no fluxo pequeno exige `ok` explícito do usuário antes do despacho.
- **Detalhes completos:** `skill/SKILL.md` (sob demanda).

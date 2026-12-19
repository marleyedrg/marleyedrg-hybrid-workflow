# Hybrid Workflow — Core (v1.5+)

- **Fila (`queue.py`):** `init --from-plan <plano>` → `start --id <id> [--baseline <sha>] [--retry]` → `show --id <id> --prompt [--plan <p>] [--constraint <t>] [--report <p>]` → `validating --id <id>` → `record --id <id> [--contract ...] [--deviation ...] [--none]` → `done --id <id> [--commit <sha>]` | `fail --id <id> --reason "..."` | `replan --id <id>`; `approve`, `status [--json]`, `compacted`, `add`.
- **Spec (`Casos:`):** cada fatia declara `Casos:` (itens verificáveis) e `Accept` executável; `show --prompt` imprime Casos, `actual_contracts` das `Deps` e regras de teste/escopo.
- **Testes e escopo:** só editar arquivos de `Files`; escrever teste para cada item de `Casos:`; em teste existente só adicionar linhas; sem skip/xfail; validar com `scope_check.py --repo <r> --baseline <sha> --files <a,b> [--ignore <g>] [--tests <g>] [--red "<cmd>"]` (`--red` em `medium`/`high`).
- **Baseline e commit:** `start --baseline <sha>` exige árvore limpa (árvore suja/SHA inválido = código 2, sem stash); com baseline, `record` ou `--none` antes de `done`; `done --commit <sha>` grava o commit.
- **Retry e rollback:** `start --retry` não exige árvore limpa; máx. 2 tentativas (3ª sai com código 2 → `replan`/revisão tNr2 ou devolver ao usuário); rollback `git reset --hard <baseline>` é impresso e executado só pelo Executor, nunca pelo Planejador.
- **Escrita:** 100% Executor escreve código e testes e roda comandos mutadores; Planejador só lê, pesquisa, planeja e valida localmente.
- **Outline (>150 linhas):** em qualquer arquivo >150 linhas, extrair assinaturas/símbolos e ler só as faixas necessárias.
- **Compact:** após `done`, rodar `compacted` e pedir `/compact` quando `slices_since_compact >= 2` ou antes da próxima fatia `--risk high`.
- **Risco:** `--risk high` no fluxo pequeno (1–3 arquivos) exige `ok` explícito do usuário antes do despacho; `medium`/`high` exige gate adversarial (GO/RESHAPE/KILL).
- **Modo experimental `ef`:** Executor-primeiro em tarefa pequena `low`; registrar `modo: ef|normal`; se falhar, 1 retry guiado — falhou de novo, devolve ao usuário. Em tarefas delegadas (especialmente `ef`), quando uma skill em `~/.agents/skills/<nome>/SKILL.md` se aplica, o Planejador pode só indicar o caminho no prompt para o Executor ler, seguir e rodar seus scripts de verificação no `Accept`.
- **Detalhes completos:** `skill/SKILL.md` (sob demanda).

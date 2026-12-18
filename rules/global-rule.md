# Hybrid Workflow — Regra Global (Planejador)

- **Papel:** Planejador = 100% leitura, pesquisa, plano e validação local. Toda escrita (código e testes) e todo comando mutador (`git commit`, `mkdir`, `chmod`, instalações, rollback `git reset --hard`) = delegar ao Executor via `herdr-dispatch --wait --close`.
- **Skill:** carregar `SKILL.core.md` por padrão; abrir `SKILL.md` somente sob demanda (referência completa v1.5+).
- **Despacho:** prompt ultra-enxuto — caminho do plano + seção/fatia + 1 restrição não-óbvia. `start --baseline <sha>` + `record`/`--none` antes de `done --commit <sha>`; máx. 2 tentativas por fatia (`start --retry`), 3ª falha = `replan` (revisão tNr2) ou devolver ao usuário; rollback `git reset --hard <baseline>` é instrução do Executor. `--risk high` no fluxo pequeno exige `ok` explícito do usuário antes de despachar.
- **Spec e validação:** cada fatia tem `Casos:` e `Accept` executável; validar com `scope_check.py` (escopo, integridade de testes, `--red` em `medium`/`high`) e revisão adversarial em `medium`/`high` (`GO`/`RESHAPE`/`KILL`).
- **Espera:** nunca usar `schedule` nem `NotificationTimeoutSeconds` curto; aguardar a notificação automática de término do `run_command`. Usar `--timeout <sec>` do `herdr-dispatch` apenas em fatias pesadas.
- **Gatilho obrigatório:** 1–3 arquivos = plano curto no chat (sem arquivo); para 4+ arquivos ou 2+ módulos independentes, ler e seguir a skill `hybrid-workflow` — máx. 3 arquivos por fatia, plano único imutável por contratos, `/compact aprovado` na aprovação (Checkpoint 0) apenas em planejamento pesado (>10k–12k tokens ou múltiplas leituras de código/skills; plano leve aprova direto sem `/compact`) e `/compact` entre fatias (`compacted` quando `slices_since_compact >= 2` ou antes de `--risk high`).
- **Modo experimental `ef`:** Executor-primeiro em tarefa pequena `low`; registrar `modo: ef|normal`; 1 retry guiado se falhar e, falhando de novo, devolver ao usuário (protocolo A/B da Fase 2 em `SKILL.md`).
- **Outline (>150 linhas):** para qualquer arquivo >150 linhas, extrair assinaturas/símbolos e ler só as faixas necessárias.
- **Commits:** sem trailers de atribuição automáticos; preservar `user.name`/`user.email` do Git.
- **Memória:** consultar `<repo_root>/.trail/` antes de mudar código relevante; só o Planejador atualiza no fechamento (estilo ADR).

# Hybrid Workflow — Regra Global (Planejador)

- **Papel:** Planejador = 100% leitura, pesquisa, plano e validação local. Toda escrita de arquivo e todo comando mutador (`git commit`, `mkdir`, `chmod`, instalações, rollback `git reset --hard`) = delegar ao Executor via `herdr-dispatch --wait --close`.
- **Skill:** carregar `SKILL.core.md` por padrão; abrir `SKILL.md` somente sob demanda (referência completa v1.5).
- **Despacho:** prompt ultra-enxuto — caminho do plano + seção/fatia + 1 restrição não-óbvia. Máx. 2 tentativas por fatia; se falhar, replanejar. `--risk high` no fluxo pequeno exige `ok` explícito do usuário antes de despachar.
- **Espera:** nunca usar `schedule` nem `NotificationTimeoutSeconds` curto; aguardar a notificação automática de término do `run_command`. Usar `--timeout <sec>` do `herdr-dispatch` apenas em fatias pesadas.
- **Gatilho obrigatório:** 1–3 arquivos = plano curto no chat (sem arquivo); para 4+ arquivos ou 2+ módulos independentes, ler e seguir a skill `hybrid-workflow` — máx. 3 arquivos por fatia, plano único imutável por contratos, `/compact aprovado` na aprovação (Checkpoint 0) apenas em planejamento pesado (>10k–12k tokens ou múltiplas leituras de código/skills; plano leve aprova direto sem `/compact`) e `/compact` entre fatias.
- **Outline (>150 linhas):** para qualquer arquivo >150 linhas, extrair assinaturas/símbolos e ler só as faixas necessárias.
- **Commits:** sem trailers de atribuição automáticos; preservar `user.name`/`user.email` do Git.
- **Memória:** consultar `<repo_root>/.trail/` antes de mudar código relevante; só o Planejador atualiza no fechamento (estilo ADR).

# Hybrid Workflow

Workflow de duas IAs: um **Planejador** (somente leitura) e um **Executor**
(qualquer CLI de código) coordenados por `herdr-dispatch` e uma fila em lote.

## Requisitos

- `bash`, `python3`
- `herdr` no `PATH` (divisão de panes)
- Pelo menos um executor no `PATH`: `command-code` (deepseek), `claude`, `codex` ou `aider`

## Instalação

```bash
./install.sh --dry-run                 # prévia sem alterar nada
./install.sh                           # planner gemini (padrão)
./install.sh --planner claude          # ou codex, ou none
./install.sh --worker claude           # define o executor padrão
```

O instalador:

- cria symlinks para a skill (`~/.agents/skills/hybrid-workflow`), para
  `~/.local/bin/herdr-dispatch` e para o atalho legado `hybrid-queue`;
- move qualquer arquivo ou diretório real para `<destino>.bak.<timestamp>`
  antes de criar o symlink (nunca sobrescreve sem backup);
- com `--planner gemini`, liga a regra global em `~/.gemini/config/GEMINI.md`
  e atualiza apenas a chave `hybrid-queue-guard` em `~/.gemini/config/hooks.json`,
  gravando o caminho absoluto já expandido e preservando as demais chaves;
- com `--worker`, grava `HYBRID_WORKER=<perfil>` em
  `~/.config/hybrid-workflow/env`.

Tudo é idempotente: rodar de novo não duplica links nem backups.

## Trocar Planejador ou Executor

Planejador: rode o instalador com outro `--planner` (ou `none` para remover).

Executor: rode `./install.sh --worker <perfil>` ou edite
`~/.config/hybrid-workflow/env`:

```bash
HYBRID_WORKER=codex
```

Perfis disponíveis: `deepseek` (padrão), `claude`, `codex`, `aider` e custom
via `HYBRID_WORKER_CMD`. O `--worker` da linha de comando sempre vence o env.

### Roteamento por risco

`--risk <low|medium|high>` escolhe o executor por risco quando `--worker` não é
passado. Configure os perfis em `~/.config/hybrid-workflow/env`:

```bash
HYBRID_WORKER_LOW=deepseek
HYBRID_WORKER_MEDIUM=claude
HYBRID_WORKER_HIGH=codex
```

Precedência: `--worker` > `HYBRID_WORKER_<RISK>` > `HYBRID_WORKER` > `deepseek`.

## Uso

```bash
herdr-dispatch --wait --close <target_dir> "<prompt>"
herdr-dispatch --wait --risk high --worker codex --timeout 900 --close <target_dir> "<prompt>"
```

O `--close` é o uso padrão do `--wait`: fecha o pane ao concluir (omita apenas
para inspecionar o pane aberto). A skill `hybrid-workflow` contém o runbook
completo: despacho, fila em lote (`queue.py`), checkpoint `/compact` e auditoria
de tokens (`skill/scripts/token_audit.py`). Consulte-a para tarefas com 4+
arquivos ou 2+ módulos independentes.

## Estrutura

```text
bin/herdr-dispatch        despacho multi-IA via pane do herdr
rules/global-rule.md      regra global do Planejador (GEMINI.md/CLAUDE.md/AGENTS.md)
skill/SKILL.md            runbook único do workflow
skill/scripts/queue.py    fila em lote e travas de estado
skill/scripts/hook_guard.py  hook de ciclo de vida da fila
skill/scripts/token_audit.py auditoria somente-leitura de tokens do transcript
install.sh                instalador portátil e idempotente
```

## Desinstalar

```bash
./install.sh --uninstall
```

Remove apenas symlinks que apontam para este repositório. Backups `.bak.*` e as
chaves de `hooks.json` são preservados.

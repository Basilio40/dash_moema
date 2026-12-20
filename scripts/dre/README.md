# scripts/dre — DRE gerado a partir do Google Drive em runtime

`gerar.py` baixa as planilhas de duas pastas públicas do Drive e gera
`dashboard.json` + `dre-details.json` no servidor (quem chama é
`src/lib/dados-drive.ts`). É o caminho principal do `/dre`: sem commit, push
ou agenda — o workflow `importar-drive` do repo de dados fica como plano B.

| Arquivo                    | Origem                                                                                            |
| -------------------------- | ------------------------------------------------------------------------------------------------- |
| `transform_dre.py`         | **cópia byte a byte** de `arquivos_ita/scripts/transform_dre.py` (última mudança: e273254)         |
| `importar_google_drive.py` | **cópia byte a byte** de `arquivos_ita/scripts/importar_google_drive.py` (f007756)                 |
| `gerar.py`                 | daqui: repete as etapas 1 e 2 de `arquivos_ita/scripts/gerar_app_json.py`                         |

**Por que cópia:** em produção o app roda sozinho na Railway, sem o repo de
dados por perto. O wrapper `scripts/transform_dre.py` (só dev) continua
lendo o script de `../arquivos_ita/`. A fonte da verdade do cálculo **continua
sendo o repo de dados** — mudança de regra de negócio vai lá primeiro e depois
se copia para cá.

Conferir se as cópias estão em dia (na raiz deste projeto, com `../arquivos_ita`
sendo um clone atualizado do repo de dados):

```bash
cmp ../arquivos_ita/scripts/transform_dre.py scripts/dre/transform_dre.py
cmp ../arquivos_ita/scripts/importar_google_drive.py scripts/dre/importar_google_drive.py
```

## Testar à mão

```bash
python scripts/dre/gerar.py --trabalho "$TMP/italinea-dados" --saida "$TMP/italinea-saida" --forcar
```

Saída: `exit 0` (as duas pastas importadas, ou nada mudou no Drive), `exit 3`
(uma falhou; os JSON saem com o último espelho bom dela) ou `exit 1` (sem DRE
algum). A última linha do stdout é um `RESUMO {...}` em JSON. Sem `--forcar`,
o gerador confere antes a listagem das pastas e não baixa nada se ela for
igual à da última rodada (`RESUMO {"sem_mudanca": true}`).

## Requisitos

- Python 3 no servidor (`requirements.txt` → `openpyxl`), incluído no build
  pelo `nixpacks.toml` (e pelo `Dockerfile`, caso o builder mude).
- As duas pastas do Drive compartilhadas como **"Qualquer pessoa com o link" →
  Leitor**. Se o Google barrar a listagem anônima, a variável `GDRIVE_API_KEY`
  (chave da Drive API) faz o importador passar a usar a API oficial.

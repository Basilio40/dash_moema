# Deploy na Railway

Este projeto é um app **TanStack Start (SSR)** buildado pelo **Vite + Nitro**. Ele foi
configurado para rodar como um servidor **Node.js** na Railway (preset `node-server`
do Nitro), em vez do padrão Cloudflare.

## Pré-requisitos

- Conta na [Railway](https://railway.app)
- Repositório conectado: `https://github.com/Basilio40/dash_moema.git`
- Node.js **>= 22.12** localmente (apenas se quiser rodar/compilar fora da Railway)

## O que foi ajustado para a Railway

| Arquivo          | Mudança                                                                  |
| ---------------- | ------------------------------------------------------------------------ |
| `vite.config.ts` | `nitro: { preset: "node-server" }` — gera um servidor Node standalone    |
| `package.json`   | Script `start: node .output/server/index.mjs` + `engines.node >= 22.12`  |
| `railway.json`   | Comandos de build/start e healthcheck                                    |
| `Dockerfile`     | Build multi-estágio com Node 22 LTS (ambiente previsível e reproduzível) |
| `nixpacks.toml`  | Soma o Python ao build do Nixpacks (o app gera o DRE em runtime)          |
| `requirements.txt` | `openpyxl`, para o Python abrir as planilhas                             |
| `.dockerignore`  | Evita copiar `node_modules`, `.git`, saídas de build, etc.               |

> O `node-server` do Nitro já escuta em `0.0.0.0` e lê a variável `PORT`
> automaticamente — exatamente o que a Railway exige.

## Como fazer o deploy

### Opção 1 — Railway CLI

```bash
# 1. Instale a CLI
npm i -g @railway/cli

# 2. Faça login
railway login

# 3. Crie/link o projeto
railway link

# 4. Deploy
railway up
```

A Railway detecta o `Dockerfile` e faz o build automaticamente.

### Opção 2 — Pelo dashboard

1. Acesse [railway.app/new](https://railway.app/new)
2. **Deploy from GitHub repo** → selecione `Basilio40/dash_moema`
3. A Railway detecta o `Dockerfile` (ou `railway.json`) e inicia o build
4. Aguarde o healthcheck em `/` passar (timeout de 180s)

## Variáveis de ambiente

A Railway injeta `PORT` automaticamente. Nenhuma variável é obrigatória para subir.

Opcionais (todas do caminho de dados — adicione em **Service → Variables**):

| Variável             | Para quê                                                                                       |
| -------------------- | ---------------------------------------------------------------------------------------------- |
| `GDRIVE_API_KEY`     | Chave da Drive API. Só entra se o Google passar a barrar a listagem anônima das pastas.         |
| `DADOS_DRIVE_TTL_MIN` | Minutos até conferir de novo o Google Drive (padrão: 15).                                       |
| `DADOS_DRIVE`        | `off` desliga a leitura do Drive: o dashboard volta ao repositório de dados, sem rollback.       |
| `DADOS_DRIVE_PYTHON` | Executável Python, se o nome no container não for `python3`.                                    |
| `DADOS_TOKEN`        | Só se o repo de dados voltar a ser privado (PAT com *Contents: Read-only*).                      |
| `DADOS_RAW_BASE`     | Override da URL base do repo de dados (raro).                                                   |

## DRE a partir do Google Drive (em runtime)

O `/dre` não depende de commit nem de push. No servidor, `src/lib/dados-drive.ts`
roda `scripts/dre/gerar.py`, que baixa as planilhas de duas pastas públicas do
Drive e gera `dashboard.json` + `dre-details.json` com **o mesmo Python que o CI
do repo de dados usa** (`scripts/dre/` guarda cópias byte a byte — ver o
`scripts/dre/README.md`). As regras:

- **Ninguém espera a geração.** Com dado em cache, a página responde na hora e a
  regeneração roda em segundo plano quando vence o prazo. Só a primeira
  requisição depois de cada subida espera (teto de 25 s; estourou, segue sem o
  Drive). Medido daqui: ~16 s a frio (download + cálculo) e ~3 s quando nada
  mudou no Drive.
- **Só baixa de novo se o Drive mudou.** A cada rodada confere a listagem das
  pastas (nome, id e data de modificação de cada arquivo) antes de baixar.
- **O botão "Atualizar dados"** força uma rodada completa (baixa tudo de novo).
- **Se o Drive falhar**, o dashboard fica com o que já estava e, sem cache,
  cai no repo de dados no GitHub (plano B, mantido pelo workflow
  `importar-drive` do `arquivos_ita`) e por último no JSON estático do build.
  Nos logs: `[dados-drive]`.
- Só o DRE e a carteira vêm do Drive. Comissões, projeção e fluxo de caixa
  continuam saindo do repo de dados.

## Comandos úteis (referência)

| Comando           | Descrição                                          |
| ----------------- | -------------------------------------------------- |
| `bun run dev`     | Ambiente de desenvolvimento                        |
| `bun run build`   | Build de produção (gera `.output/`)                |
| `bun run start`   | Inicia o servidor Node de produção (após o build)  |

## Solução de problemas

- **Build falha com erro de versão do Node**: o `Dockerfile` usa Node 22 LTS, que
  satisfaz o requisito do Vite 8 (`>= 20.19` ou `>= 22.12`). Se usar Nixpacks
  (sem Docker), garanta `engines.node >= 22.12` no `package.json` — já configurado.
- **Container reinicia (healthcheck falha)**: verifique os logs em
  **Service → Deploy Logs**. O healthcheck aponta para `/`, que deve retornar 200.
- **Porta não responde**: o Nitro lê `PORT` do ambiente. Confirme que a Railway
  não está sobrescrevendo com um valor inesperado.
- **`[dados-drive] Python não pôde ser iniciado`** nos logs: o container subiu sem
  Python. O `nixpacks.toml` precisa estar na raiz do repo e o builder do serviço
  tem de ser Nixpacks (ou o `Dockerfile`, que já instala o Python). Enquanto não
  corrige, o dashboard segue no repo de dados.
- **`[dados-drive] falha ao gerar a partir do Drive`** nos logs: leia a última linha
  da mensagem. `HTTP 404` na listagem → alguma pasta deixou de ser "Qualquer
  pessoa com o link"; `API key not valid` → cadastre uma chave certa em
  `GDRIVE_API_KEY` (ou remova a variável).
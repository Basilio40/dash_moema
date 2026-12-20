/**
 * DRE lido direto do Google Drive e gerado aqui no servidor.
 *
 * scripts/dre/gerar.py baixa as planilhas de duas pastas públicas do Drive e
 * roda o MESMO Python que o CI do repo de dados usa (mesmo transform_dre.py,
 * mesmos argumentos), produzindo dashboard.json e dre-details.json em runtime.
 * Com isso o /dre não depende de commit, push nem de agenda: quando o Drive
 * muda, o dashboard muda.
 *
 * Nunca no caminho de quem espera: com dado em cache, a requisição é
 * respondida na hora e a regeneração roda em segundo plano quando vence o
 * prazo. Só a primeira geração depois de cada subida do servidor é aguardada
 * — por uma única requisição, com teto de tempo; estourou, segue sem o Drive.
 *
 * Degradação: se o Drive falhar, quem chama recebe null e segue para o
 * caminho anterior (repo de dados no GitHub → JSON estático do build). Um
 * dado já em cache nunca é trocado por um mais velho.
 *
 * Variáveis de ambiente (Railway → Service → Variables):
 *  - GDRIVE_API_KEY       → opcional; chave da Drive API, para o caso de o
 *                           Google barrar a listagem anônima.
 *  - DADOS_DRIVE_TTL_MIN  → minutos até conferir de novo o Drive (padrão 15).
 *  - DADOS_DRIVE          → "off" desliga a leitura do Drive e volta ao
 *                           caminho anterior sem precisar de rollback.
 *  - DADOS_DRIVE_PYTHON   → executável Python (padrão: python3; "python" no Windows).
 */
import { createServerFn } from "@tanstack/react-start";
import { spawn } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import type dashboardFallback from "@/data/dashboard.json";
import type dreDetailsFallback from "@/data/dre-details.json";

export type Dashboard = typeof dashboardFallback;
export type DreDetails = typeof dreDetailsFallback;
export type DadosDre = { dashboard: Dashboard; dreDetails: DreDetails };

type ResultadoGerador = { codigo: number; stdout: string; stderr: string };
type Resumo = { periodo?: string; meses?: number; falhas?: string[]; sem_mudanca?: boolean };
type Estado = {
  emCache: DadosDre | null;
  proximaTentativaEm: number;
  emAndamento: Promise<DadosDre | null> | null;
  /** Só a primeira geração do processo é aguardada por uma requisição (lerDreDoDrive). */
  primeiraGeracaoEsperada: boolean;
};

declare global {
  var __italineaDadosDrive: Estado | undefined;
}

const LIGADO = process.env.DADOS_DRIVE !== "off";
const TTL_MS = Number(process.env.DADOS_DRIVE_TTL_MIN ?? "15") * 60_000;
/** Depois de uma falha, espera isto antes de tentar o Drive de novo. */
const RETESTE_MS = 5 * 60_000;
/** Quanto a primeira geração pode segurar a requisição antes de seguir sem o Drive. */
const ESPERA_MAXIMA_MS = 25_000;
/** O gerador é morto depois disto: cada pedido ao Drive tem timeout e retries
 *  próprios; o pior caso (as duas pastas fora do ar) fica pouco acima de 100 s. */
const LIMITE_GERADOR_MS = 150_000;
const MARCA_RESUMO = "RESUMO ";

/**
 * O estado mora em globalThis de propósito. O bundler gera duas cópias deste
 * módulo no servidor — a que renderiza as páginas e a que atende o clique no
 * botão — e variáveis de módulo não seriam compartilhadas entre elas.
 */
const estado: Estado = (globalThis.__italineaDadosDrive ??= {
  emCache: null,
  proximaTentativaEm: 0,
  emAndamento: null,
  primeiraGeracaoEsperada: false,
});

// --- validações mínimas de shape: barram JSON vazio/corrompido sem quebrar ---

const ehObjeto = (v: unknown): v is Record<string, unknown> => typeof v === "object" && v !== null;

export const dashboardValido = (v: unknown): v is Dashboard =>
  ehObjeto(v) && "dreMonth" in v && "dreGroups" in v;

export const listaValida = (v: unknown) => Array.isArray(v) && v.length > 0;

/** comissoes.json e projecao-contratos.json são objetos com a lista "series"
 *  (mesma regra do CI do repo de dados). */
export const comSeriesValido = (v: unknown) => ehObjeto(v) && Array.isArray(v.series);

// --- execução do gerador ---

function ligado(): boolean {
  // Em dev os JSON locais acabaram de ser regenerados pelo refresh-data
  // (Python + planilhas) — o Drive só entra em produção.
  return !import.meta.env.DEV && LIGADO;
}

function raizDoProjeto(): string {
  // Em produção o servidor sobe da raiz do app (cwd); em dev o bundle fica
  // duas pastas abaixo dela.
  const candidatos = [
    process.cwd(),
    path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..", ".."),
  ];
  return (
    candidatos.find((dir) => fs.existsSync(path.join(dir, "scripts", "dre", "gerar.py"))) ??
    process.cwd()
  );
}

/** Espelho das planilhas entre uma regeneração e outra (o SO apaga no reinício). */
function pastaDeTrabalho(): string {
  return path.join(os.tmpdir(), "italinea-dados");
}

function executarPython(args: string[]): Promise<ResultadoGerador> {
  const python =
    process.env.DADOS_DRIVE_PYTHON || (process.platform === "win32" ? "python" : "python3");
  return new Promise((resolver, rejeitar) => {
    let stdout = "";
    let stderr = "";
    const filho = spawn(python, args, {
      cwd: raizDoProjeto(),
      env: process.env,
      stdio: ["ignore", "pipe", "pipe"],
    });
    // Guarda só o fim da saída: num erro, o que explica é a última linha.
    const acumular = (pedaco: Buffer, ateAgora: string) =>
      (ateAgora + pedaco.toString("utf8")).slice(-8000);
    filho.stdout.on("data", (pedaco: Buffer) => (stdout = acumular(pedaco, stdout)));
    filho.stderr.on("data", (pedaco: Buffer) => (stderr = acumular(pedaco, stderr)));
    const cronometro = setTimeout(() => {
      // Mata o gerador e, se nem assim ele se calar, devolve a falha: uma
      // promessa presa deixaria a regeneração travada para sempre.
      filho.kill("SIGKILL");
      setTimeout(() => resolver({ codigo: -1, stdout, stderr }), 5_000);
    }, LIMITE_GERADOR_MS);
    filho.on("error", (erro) => {
      clearTimeout(cronometro);
      rejeitar(new Error(`Python não pôde ser iniciado (${python}): ${erro.message}`));
    });
    filho.on("close", (codigo) => {
      clearTimeout(cronometro);
      resolver({ codigo: codigo ?? -1, stdout, stderr });
    });
  });
}

function lerResumo(stdout: string): Resumo | null {
  const linha = stdout
    .split("\n")
    .reverse()
    .find((l) => l.startsWith(MARCA_RESUMO));
  if (!linha) return null;
  try {
    return JSON.parse(linha.slice(MARCA_RESUMO.length)) as Resumo;
  } catch {
    return null;
  }
}

/** As últimas linhas não vazias — num erro do gerador, é ali que está o motivo. */
function ultimoTrecho(texto: string): string {
  return texto
    .trim()
    .split("\n")
    .filter((linha) => linha.trim())
    .slice(-3)
    .join("\n")
    .slice(-1500);
}

/**
 * Roda o gerador uma vez. Devolve os JSON novos, ou null quando o Drive não
 * mudou desde a última rodada (aí o cache em mãos continua valendo).
 */
async function gerar(forcar: boolean): Promise<DadosDre | null> {
  const pastaSaida = fs.mkdtempSync(path.join(os.tmpdir(), "italinea-dre-"));
  const inicio = Date.now();
  try {
    const args = [
      "scripts/dre/gerar.py",
      "--trabalho",
      pastaDeTrabalho(),
      "--saida",
      pastaSaida,
      ...(forcar ? ["--forcar"] : []),
    ];
    const resultado = await executarPython(args);
    if (resultado.codigo === -1) {
      throw new Error(`o gerador não terminou em ${LIMITE_GERADOR_MS / 1000} s e foi encerrado`);
    }
    // 0 = gerado com as duas pastas; 3 = gerado, mas uma pasta falhou
    // (ficou o último espelho bom dela). Qualquer outra coisa é falha.
    if (resultado.codigo !== 0 && resultado.codigo !== 3) {
      throw new Error(ultimoTrecho(resultado.stderr) || `gerar.py saiu com ${resultado.codigo}`);
    }
    if (resultado.codigo === 3) {
      console.warn(
        `[dados-drive] pasta do Drive com falha; gerado com o último espelho bom dela:\n${ultimoTrecho(resultado.stderr)}`,
      );
    }
    const resumo = lerResumo(resultado.stdout);
    if (!resumo) throw new Error("gerar.py não devolveu o resumo da rodada");
    if (resumo.sem_mudanca) {
      console.log(
        `[dados-drive] nada mudou no Drive (${((Date.now() - inicio) / 1000).toFixed(1)} s)`,
      );
      return null;
    }

    const novo: DadosDre = {
      dashboard: JSON.parse(
        fs.readFileSync(path.join(pastaSaida, "dashboard.json"), "utf8"),
      ) as Dashboard,
      dreDetails: JSON.parse(
        fs.readFileSync(path.join(pastaSaida, "dre-details.json"), "utf8"),
      ) as DreDetails,
    };
    if (!dashboardValido(novo.dashboard) || !listaValida(novo.dreDetails)) {
      throw new Error("conteúdo não passou na validação de forma (shape)");
    }
    console.log(
      `[dados-drive] gerado em ${((Date.now() - inicio) / 1000).toFixed(1)} s — ${resumo.periodo}, ${resumo.meses} meses`,
    );
    return novo;
  } finally {
    try {
      fs.rmSync(pastaSaida, { recursive: true, force: true });
    } catch {
      // Pasta temporária; o SO apaga.
    }
  }
}

/**
 * Dispara uma regeneração (sem repetir em paralelo) e troca o cache quando
 * dá certo. Falha → devolve null e o cache anterior continua valendo.
 */
function atualizar(forcar: boolean): Promise<DadosDre | null> {
  if (!estado.emAndamento) {
    estado.emAndamento = gerar(forcar || estado.emCache === null)
      .then((novo) => {
        if (novo) estado.emCache = novo;
        estado.proximaTentativaEm = Date.now() + TTL_MS;
        return estado.emCache;
      })
      .catch((erro) => {
        console.warn(
          "[dados-drive] falha ao gerar a partir do Drive; mantendo o que já tinha",
          erro,
        );
        estado.proximaTentativaEm = Date.now() + RETESTE_MS;
        return null;
      })
      .finally(() => {
        estado.emAndamento = null;
      });
  }
  return estado.emAndamento;
}

/** Espera a regeneração que estiver rolando e manda mais uma, esta forçada. */
async function atualizarAgora(): Promise<DadosDre | null> {
  if (estado.emAndamento) await estado.emAndamento;
  return atualizar(true);
}

/** Resolve com o valor da promessa, ou null se ela não terminar no prazo. */
function comEspera<T>(promessa: Promise<T>, ms: number): Promise<T | null> {
  return new Promise((resolver) => {
    const cronometro = setTimeout(() => resolver(null), ms);
    promessa.then(
      (valor) => {
        clearTimeout(cronometro);
        resolver(valor);
      },
      () => {
        clearTimeout(cronometro);
        resolver(null);
      },
    );
  });
}

/**
 * O DRE gerado a partir do Drive, ou null para seguir no caminho de fallback.
 * Com cache em mãos responde na hora (regenerando em segundo plano se estiver
 * vencido). Sem cache, só a primeira geração do processo é aguardada — com
 * teto de tempo; as demais rodam em segundo plano, para um Drive fora do ar
 * nunca segurar a página mais de uma vez.
 */
export async function lerDreDoDrive(): Promise<DadosDre | null> {
  if (!ligado()) return null;
  if (estado.emCache) {
    if (Date.now() >= estado.proximaTentativaEm) void atualizar(false);
    return estado.emCache;
  }
  if (!estado.emAndamento && !estado.primeiraGeracaoEsperada) {
    estado.primeiraGeracaoEsperada = true;
    return comEspera(atualizar(true), ESPERA_MAXIMA_MS);
  }
  // Falhou há pouco: nem tenta; senão, regenera em segundo plano.
  if (!estado.emAndamento && Date.now() >= estado.proximaTentativaEm) void atualizar(true);
  return null;
}

/** Baixa as planilhas de novo e recalcula — o botão "Atualizar dados" em produção. */
export const atualizarDadosDrive = createServerFn({ method: "POST" }).handler(
  async (): Promise<{ ok: boolean; mensagem: string }> => {
    if (!ligado()) {
      return { ok: false, mensagem: "Leitura do Google Drive desligada neste ambiente." };
    }
    const novo = await comEspera(atualizarAgora(), ESPERA_MAXIMA_MS * 2);
    return novo
      ? { ok: true, mensagem: "DRE recalculado a partir do Google Drive." }
      : {
          ok: false,
          mensagem:
            "Não foi possível ler o Google Drive agora; a página recarrega com o último dado disponível.",
        };
  },
);

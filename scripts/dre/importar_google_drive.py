#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Importa as planilhas do Google Drive para xlsx/ neste repo.

É o que a GitHub Action (.github/workflows/importar-drive.yml) executa de
hora em hora — e pode ser rodado à mão para teste:

    python scripts/importar_google_drive.py [--simular]

De onde vem: duas pastas públicas do Drive, espelho das pastas de saída dos
robôs Focco (FONTES abaixo). Cada fonte abre a pasta do link compartilhado e
desce até a subpasta pelo NOME — o id muda a cada pasta recriada, o nome não.

Regras:
  - As pastas precisam estar compartilhadas como "Qualquer pessoa com o
    link" (leitor). Assim nenhuma credencial é necessária; com a variável
    GDRIVE_API_KEY definida, passa a usar a Drive API oficial no lugar da
    página de listagem.
  - Espelho: a pasta do Drive é a verdade de xlsx/dre e xlsx/carteira_mensal.
    Arquivo que sumiu de lá é removido daqui — só quando a listagem deu
    certo, trouxe pelo menos um arquivo e não sumiram mais de 3 de uma
    vez (REMOVIDOS_POR_VEZ_MAX: isso parece listagem incompleta).
  - Só entra .xlsx com o nome esperado; o resto é ignorado e reportado.
  - Mesmo nome enviado duas vezes (upload por cima sem apagar o antigo):
    fica o de modificação mais recente, com aviso.
  - Tudo é baixado e conferido na memória antes de gravar: planilha que
    não abre como xlsx válido derruba a fonte inteira e nada dela é gravado.

Saída: exit 0 se todas as fontes foram importadas; exit 1 se alguma falhou
(as demais são importadas mesmo assim — o que dá para salvar, salva).
"""
from __future__ import annotations  # "datetime | None" exige Python 3.10; sem isto, não

import argparse
import hashlib
import html
import http.client
import io
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import warnings
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

import openpyxl

BASE_DIR = Path(__file__).resolve().parent.parent
INDICE = BASE_DIR / 'indice.json'

# Opcional: chave da Drive API (secret GDRIVE_API_KEY no workflow).
API_KEY = os.environ.get('GDRIVE_API_KEY', '').strip()

URL_LISTAGEM = 'https://drive.google.com/embeddedfolderview?id={id}'
URL_DOWNLOAD = 'https://drive.google.com/uc?export=download&id={id}'
URL_API = 'https://www.googleapis.com/drive/v3/files'
CABECALHOS = {
    'User-Agent': 'italinea-importador/1.0 (github.com/Basilio40/arquivos_ita)',
    # A data de modificação vem escrita por extenso ("Dec 17"): fixa o idioma.
    'Accept-Language': 'en-US,en;q=0.9',
}
# Um pedido normal ao Drive leva ~1 s; esperar 15 s por tentativa já é sinal de
# problema. Com 3 tentativas e as duas pastas fora do ar, o pior caso fica em
# ~100 s — abaixo do limite de quem roda o gerador a partir do app.
TIMEOUT_S = 15
TENTATIVAS = 3
# Cada download do Drive dá dois saltos (~1 s); em fila, as duas pastas levavam
# ~30 s. Meia dúzia de uma vez corta para poucos segundos sem stressar o Google.
DOWNLOADS_EM_PARALELO = 6
# Limite de arquivos apagados de uma vez por fonte (12 meses = 12 arquivos).
# Uma listagem parcial do Google se pareceria exatamente com "sumiram muitos
# arquivos do Drive": mais que isso é tratado como erro, não como remoção.
REMOVIDOS_POR_VEZ_MAX = 3

MIME_PASTA = 'application/vnd.google-apps.folder'
MESES_EN = {'Jan': 1, 'Feb': 2, 'Mar': 3, 'Apr': 4, 'May': 5, 'Jun': 6,
            'Jul': 7, 'Aug': 8, 'Sep': 9, 'Oct': 10, 'Nov': 11, 'Dec': 12}


# === FONTES ===================================================================

@dataclass(frozen=True)
class Fonte:
    nome: str        # rótulo nos logs
    pasta: str       # id da pasta que o link compartilhado abre
    subpasta: str    # nome da subpasta dentro dela (procurada pelo nome)
    destino: str     # pasta de xlsx/ que ela espelha
    padrao: str      # regex do nome dos .xlsx aceitos
    origem: str      # procedência gravada no indice.json


FONTES = (
    Fonte('DRE', '1U4KRViapitE_4AZAXFOmTwPjpL4rVhkT', 'relatorios_focco',
          'xlsx/dre', r'DRE_\d{2}_\d{4}\.xlsx',
          'Google Drive: loja_18314_MOEMA_FIN/relatorios_focco'),
    Fonte('CARTEIRA', '1WkkwjVxd2FRgFnHoEq9F28ndo4N-1d98', 'relatorios_carteira_mensal',
          'xlsx/carteira_mensal',
          r'(Jan|Fev|Mar|Abr|Mai|Jun|Jul|Ago|Set|Out|Nov|Dez)_\d{4}\.xlsx',
          'Google Drive: loja_18314_MOEMA/relatorios_carteira_mensal'),
)


@dataclass(frozen=True)
class Entrada:
    """Uma linha da listagem de uma pasta: arquivo ou subpasta."""
    id: str
    nome: str
    modificado: datetime | None
    e_pasta: bool
    resourcekey: str = ''


class ErroFonte(Exception):
    """Falha de UMA fonte: pasta inacessível, listagem vazia, planilha inválida."""


# === ACESSO AO DRIVE ==========================================================

def sem_chave(url):
    """URL para mensagens de erro, sem expor a chave da API."""
    return re.sub(r'([?&]key=)[^&]+', r'\1***', url)


def detalhe_http(erro):
    """Mensagem que veio no corpo do erro, se for JSON (a Drive API explica
    ali, ex.: "API key not valid"); vazio para a página HTML do Drive."""
    try:
        return json.loads(erro.read().decode('utf-8', 'replace'))['error']['message']
    except Exception:
        return ''


def obter(url):
    """GET com retries; devolve o corpo em bytes. Falha definitiva vira ErroFonte."""
    ultima = ''
    for tentativa in range(1, TENTATIVAS + 1):
        try:
            pedido = urllib.request.Request(url, headers=CABECALHOS)
            with urllib.request.urlopen(pedido, timeout=TIMEOUT_S) as resposta:
                return resposta.read()
        except urllib.error.HTTPError as erro:
            onde, detalhe = sem_chave(url), detalhe_http(erro)
            if erro.code == 429 or erro.code >= 500:  # instabilidade do lado de lá: tenta de novo
                ultima = f'HTTP {erro.code}' + (f' — {detalhe}' if detalhe else '')
            elif erro.code == 404:
                raise ErroFonte(f'HTTP 404 em {onde} — a pasta não está compartilhada '
                                'como "Qualquer pessoa com o link" (ou foi removida)') from None
            else:
                raise ErroFonte(f'HTTP {erro.code} em {onde}' + (
                    f' — {detalhe}' if detalhe else
                    ' — confira o compartilhamento da pasta e, se usar, a GDRIVE_API_KEY')) from None
        except OSError as erro:  # URLError, timeout e erros de rede são OSError
            ultima = f'{type(erro).__name__}: {erro}'
        except http.client.HTTPException as erro:  # conexão caída no meio da resposta
            ultima = f'{type(erro).__name__}: {erro}'
        if tentativa < TENTATIVAS:
            time.sleep(2 * tentativa)
    raise ErroFonte(f'{ultima} após {TENTATIVAS} tentativas em {sem_chave(url)}')


def baixar(arquivo):
    """Conteúdo bruto de um arquivo público do Drive."""
    if API_KEY:
        consulta = urllib.parse.urlencode({'alt': 'media', 'key': API_KEY})
        return obter(f'{URL_API}/{arquivo.id}?{consulta}')
    extra = f'&resourcekey={urllib.parse.quote(arquivo.resourcekey)}' if arquivo.resourcekey else ''
    return obter(URL_DOWNLOAD.format(id=arquivo.id) + extra)


# === LISTAGEM =================================================================

def interpretar_modificado(texto, hoje):
    """Data de modificação como a visão embutida a mostra, sem ano nem fuso:
    "4:06 am" → hoje; "Dec 17" → este ano (o anterior, se a data ainda não
    chegou); "Dec 20, 2025" → a própria data. Desconhecido → None."""
    texto = ' '.join(html.unescape(texto).split())
    achado = re.fullmatch(r'(\d{1,2}):(\d{2})\s*(am|pm)', texto, flags=re.IGNORECASE)
    if achado:
        hora = int(achado[1]) % 12 + (12 if achado[3].lower() == 'pm' else 0)
        return datetime(hoje.year, hoje.month, hoje.day, hora, int(achado[2]))
    achado = re.fullmatch(r'([A-Za-z]{3}) (\d{1,2})(?:, (\d{4}))?', texto)
    if achado and achado[1].title() in MESES_EN:
        try:
            data = datetime(int(achado[3] or hoje.year), MESES_EN[achado[1].title()],
                            int(achado[2]))
            if not achado[3] and data > hoje + timedelta(days=1):
                data = data.replace(year=data.year - 1)
        except ValueError:  # data impossível no ano assumido ("Feb 29" num ano não bissexto)
            return None
        return data
    return None


def analisar_pagina(pagina, hoje=None):
    """Entradas da visão embutida de uma pasta: arquivos e subpastas diretos.

    Qualquer entrada que não consiga interpretar derruba a listagem de
    propósito: uma entrada "pulada" seria tratada como arquivo removido.
    """
    if 'class="flip-entries"' not in pagina:
        raise ErroFonte('resposta inesperada do Google Drive: sem a lista de arquivos '
                        '(a página de listagem mudou, ou a pasta deixou de ser pública)')
    hoje = hoje or datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
    arquivos = []
    for bloco in pagina.split('<div class="flip-entry"')[1:]:
        link = re.search(r'<a href="([^"]+)"', bloco)
        titulo = re.search(r'class="flip-entry-title">(.*?)</div>', bloco, flags=re.DOTALL)
        if not link or not titulo:
            raise ErroFonte('resposta inesperada do Google Drive: entrada sem link '
                            'ou sem nome na lista de arquivos')
        href = html.unescape(link.group(1))
        achado = re.search(r'/(?:file/d|folders)/([A-Za-z0-9_-]+)', href)
        if not achado:
            raise ErroFonte(f'resposta inesperada do Google Drive: link sem id ({href})')
        modificado = re.search(r'class="flip-entry-last-modified"><div>(.*?)</div>',
                               bloco, flags=re.DOTALL)
        consulta = urllib.parse.parse_qs(urllib.parse.urlparse(href).query)
        arquivos.append(Entrada(
            id=achado.group(1),
            nome=' '.join(html.unescape(titulo.group(1)).split()),
            modificado=interpretar_modificado(modificado.group(1), hoje) if modificado else None,
            e_pasta='/folders/' in href,
            resourcekey=consulta.get('resourcekey', [''])[0],
        ))
    return arquivos


def listar_html(pasta_id):
    return analisar_pagina(
        obter(URL_LISTAGEM.format(id=pasta_id)).decode('utf-8', 'replace'))


def listar_api(pasta_id):
    """Drive API oficial (precisa de GDRIVE_API_KEY), seguindo a paginação."""
    arquivos, token = [], None
    while True:
        consulta = {
            'q': f"'{pasta_id}' in parents and trashed = false",
            'fields': 'nextPageToken,files(id,name,mimeType,modifiedTime)',
            'pageSize': '1000',
            'key': API_KEY,
        }
        if token:
            consulta['pageToken'] = token
        dados = json.loads(obter(f'{URL_API}?{urllib.parse.urlencode(consulta)}'))
        for item in dados.get('files', []):
            modificado = item.get('modifiedTime')
            arquivos.append(Entrada(
                id=item['id'],
                nome=item['name'],
                modificado=(datetime.fromisoformat(modificado.replace('Z', '+00:00'))
                            if modificado else None),
                e_pasta=item.get('mimeType') == MIME_PASTA,
            ))
        token = dados.get('nextPageToken')
        if not token:
            return arquivos


def listar(pasta_id):
    return listar_api(pasta_id) if API_KEY else listar_html(pasta_id)


def desempatar(arquivos, onde):
    """Mesmo nome mais de uma vez → fica o de modificação mais recente;
    sem data para decidir → erro (é alguém que tem que apagar o antigo)."""
    por_nome = {}
    for item in arquivos:
        atual = por_nome.get(item.nome)
        if atual is None:
            por_nome[item.nome] = item
        elif item.modificado is None or atual.modificado is None or item.modificado == atual.modificado:
            raise ErroFonte(f'"{item.nome}" aparece mais de uma vez em {onde} e não dá '
                            'para saber qual é o mais recente — apague o antigo no Drive')
        else:
            mais_novo = max((item, atual), key=lambda a: a.modificado)
            print(f'  aviso: "{item.nome}" em dobro em {onde}; fica o de '
                  f'{mais_novo.modificado:%d/%m/%Y %H:%M}')
            por_nome[item.nome] = mais_novo
    return list(por_nome.values())


# === ESPELHO ==================================================================

def eh_xlsx_valido(conteudo):
    """Assinatura de ZIP e o openpyxl consegue ler pelo menos uma aba."""
    if not conteudo.startswith(b'PK'):
        return False
    try:
        with warnings.catch_warnings():
            # Os relatórios do Focco vêm sem estilo padrão; o openpyxl reclama disso.
            warnings.simplefilter('ignore', UserWarning)
            return len(openpyxl.load_workbook(io.BytesIO(conteudo), read_only=True).sheetnames) > 0
    except Exception:
        return False


def espelhar(fonte, baixados, simular=False):
    """Grava em xlsx/<destino> o que mudou e apaga o que sumiu do Drive.
    Devolve (novos, removidos). Arquivo fora do padrão de nome não é tocado."""
    destino = BASE_DIR / fonte.destino
    atuais = {p.name: p.read_bytes() for p in destino.glob('*.xlsx')
              if re.fullmatch(fonte.padrao, p.name)}
    novos = sorted(nome for nome, conteudo in baixados.items()
                   if atuais.get(nome) != conteudo)
    removidos = sorted(set(atuais) - set(baixados))
    if len(removidos) > REMOVIDOS_POR_VEZ_MAX:
        raise ErroFonte(f'{len(removidos)} arquivos de {fonte.destino} não estão mais no '
                        f'Drive ({", ".join(removidos)}) — parece listagem incompleta; '
                        f'confira a pasta "{fonte.subpasta}" no Drive. Nada gravado para '
                        f'{fonte.nome}')
    if simular:
        return novos, removidos
    destino.mkdir(parents=True, exist_ok=True)
    for nome in novos:
        (destino / nome).write_bytes(baixados[nome])
    for nome in removidos:
        (destino / nome).unlink()
    return novos, removidos


def listar_aceitos(fonte):
    """Arquivos de uma fonte que entram (subpasta achada pelo nome, duplicatas
    resolvidas) e os nomes dos que ficam de fora. Só listagem: nada é baixado,
    e é esta lista que diz se a pasta mudou desde a rodada anterior."""
    topo = listar(fonte.pasta)
    subpastas = [item for item in topo if item.e_pasta and item.nome == fonte.subpasta]
    if len(subpastas) != 1:
        vistas = sorted(item.nome for item in topo if item.e_pasta) or ['nenhuma']
        raise ErroFonte(f'subpasta "{fonte.subpasta}" não encontrada na pasta {fonte.pasta} '
                        f'(subpastas vistas: {", ".join(vistas)})')
    listagem = listar(subpastas[0].id)
    # O padrão do nome é também o que impede um nome vindo do Drive de virar
    # caminho (só letras, dígitos, "_" e o ponto da extensão passam).
    aceitos = desempatar([item for item in listagem
                          if not item.e_pasta and re.fullmatch(fonte.padrao, item.nome)],
                         fonte.subpasta)
    ignorados = sorted(item.nome for item in listagem
                       if not item.e_pasta and not re.fullmatch(fonte.padrao, item.nome))
    if not aceitos:
        raise ErroFonte(f'nenhum .xlsx com o nome esperado ({fonte.padrao}) em "{fonte.subpasta}"')
    return aceitos, ignorados


def baixar_aceitos(fonte, aceitos):
    """Baixa e confere os arquivos de uma fonte, todos de uma vez e na memória.
    Erro em qualquer ponto → ErroFonte, e nada dessa fonte chega a ser gravado."""
    with ThreadPoolExecutor(max_workers=DOWNLOADS_EM_PARALELO) as pool:
        conteudos = list(pool.map(baixar, aceitos))
    baixados = {}
    for item, conteudo in zip(aceitos, conteudos):
        if not eh_xlsx_valido(conteudo):
            raise ErroFonte(f'"{item.nome}" veio do Drive e não abre como xlsx válido '
                            f'({len(conteudo)} bytes) — nada gravado para {fonte.nome}')
        baixados[item.nome] = conteudo
    return baixados


def importar_fonte(fonte):
    """Lista e baixa uma fonte inteira na memória."""
    aceitos, ignorados = listar_aceitos(fonte)
    return baixar_aceitos(fonte, aceitos), ignorados


# === INDICE E SAIDA ===========================================================

def gravar_indice(alteradas, agora=None):
    """Entradas xlsx/* do indice.json: apaga as de arquivos removidos e
    regrava as de arquivos novos; as demais ficam como estão."""
    entradas = {}
    if INDICE.exists():
        with open(INDICE, encoding='utf-8') as f:
            entradas = {e['caminho']: e for e in json.load(f)['arquivos']}
    agora = agora or datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M')
    for fonte, novos, removidos in alteradas:
        for nome in removidos:
            entradas.pop(f'{fonte.destino}/{nome}', None)
        for nome in novos:
            with open(BASE_DIR / fonte.destino / nome, 'rb') as f:
                conteudo = f.read()
            entradas[f'{fonte.destino}/{nome}'] = {
                'caminho': f'{fonte.destino}/{nome}',
                'origem': f'{fonte.origem}/{nome}',
                'bytes': len(conteudo),
                'modificado': agora,
                'sha256': hashlib.sha256(conteudo).hexdigest(),
            }
    ordenadas = sorted(entradas.values(), key=lambda e: e['caminho'])
    with open(INDICE, 'w', encoding='utf-8', newline='\n') as f:
        json.dump({'arquivos': ordenadas}, f, ensure_ascii=False, indent=2)
        f.write('\n')


def avisar_github(mudou, status):
    """Expõe o resultado para os próximos passos do workflow (ver importar-drive.yml)."""
    saida = os.environ.get('GITHUB_OUTPUT')
    if saida:
        with open(saida, 'a', encoding='utf-8') as f:
            f.write(f'mudou={"true" if mudou else "false"}\nstatus={status}\n')


def main():
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    analise = argparse.ArgumentParser(
        description='Importa as planilhas do Google Drive para xlsx/.')
    analise.add_argument('--simular', action='store_true',
                         help='só mostra o que mudaria; não grava nada')
    args = analise.parse_args()

    falhas, alteradas = [], []
    for fonte in FONTES:
        print(f'=== {fonte.nome}: {fonte.origem} ===')
        try:
            baixados, ignorados = importar_fonte(fonte)
            novos, removidos = espelhar(fonte, baixados, simular=args.simular)
        except ErroFonte as erro:
            print(f'  FALHA: {erro}')
            falhas.append(fonte.nome)
            continue
        acao = 'mudaria' if args.simular else 'grava'
        for nome in novos:
            print(f'  {acao}: {fonte.destino}/{nome} ({len(baixados[nome])} bytes)')
        for nome in removidos:
            print(f'  {"sumiria" if args.simular else "remove"}: {fonte.destino}/{nome} '
                  '(não está mais no Drive)')
        if ignorados:
            print(f'  ignorados ({len(ignorados)}): {", ".join(ignorados)}')
        if not novos and not removidos:
            print(f'  em dia: {len(baixados)} arquivo(s) iguais aos do Drive')
        if novos or removidos:
            alteradas.append((fonte, novos, removidos))

    if alteradas and not args.simular:
        gravar_indice(alteradas)

    status = 'ok' if not falhas else ('parcial' if len(falhas) < len(FONTES) else 'erro')
    avisar_github(bool(alteradas), status)
    total = sum(len(novos) + len(removidos) for _, novos, removidos in alteradas)
    print(f'=== {status}: {len(FONTES) - len(falhas)}/{len(FONTES)} fontes importadas; '
          f'{total} arquivo(s) {"a mudar" if args.simular else "alterado(s)"} ===')
    if falhas:
        print(f'fontes com falha: {", ".join(falhas)}')
    return 0 if status == 'ok' else 1


if __name__ == '__main__':
    sys.exit(main())

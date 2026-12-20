#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Gera dashboard.json + dre-details.json a partir das pastas do Google Drive,
para o app ler em runtime (quem chama é src/lib/dados-drive.ts, no servidor).

É a mesma conta que o CI do repo de dados faz em gerar_app_json.py, etapas
1 e 2 — mesmo transform_dre.py, mesmos argumentos —, só que as planilhas
vêm do Drive em vez de xlsx/ versionado:

    python scripts/dre/gerar.py --trabalho <pasta> --saida <pasta> [--forcar]

  --trabalho  onde as planilhas são espelhadas de uma rodada para a outra
              (xlsx/dre e xlsx/carteira_mensal). Se uma pasta do Drive
              falhar, fica nela o último espelho bom — igual no repo de dados.
  --saida     onde gravar dashboard.json e dre-details.json.
  --forcar    baixa e recalcula mesmo que a listagem do Drive não tenha
              mudado desde a última rodada. Sem a opção, confere primeiro a
              listagem (quatro pedidos leves) e, se nada mudou nas duas
              pastas, não baixa nem gera: RESUMO {"sem_mudanca": true}.

Saída: exit 0 se as duas pastas foram importadas (ou nada mudou); exit 3 se
alguma falhou (os JSON saem com o último espelho bom dela); exit 1 se não há
o que gerar. A última linha do stdout é um resumo em JSON: RESUMO {...}
"""
import argparse
import json
import re
import sys
from datetime import datetime
from pathlib import Path

AQUI = Path(__file__).resolve().parent
sys.path.insert(0, str(AQUI))

import importar_google_drive as drive  # noqa: E402
import transform_dre  # noqa: E402

EMPRESA = 'ITALINEA - DECORA INTERIORES LTDA'
# Item removido em definitivo das tabelas de detalhe (o valor continua
# subtraído dos totais pela UI — ver src/lib/despesas.ts).
ITENS_REMOVIDOS_DETALHE = {'4.03.01.01'}
MESES_EXTENSO = {
    'Jan': 'Janeiro', 'Fev': 'Fevereiro', 'Mar': 'Março', 'Abr': 'Abril',
    'Mai': 'Maio', 'Jun': 'Junho', 'Jul': 'Julho', 'Ago': 'Agosto',
    'Set': 'Setembro', 'Out': 'Outubro', 'Nov': 'Novembro', 'Dez': 'Dezembro',
}


def digital(aceitos):
    """O que diz se a pasta mudou: nome, id e data de modificação de cada arquivo.
    Arquivo trocado por upload novo muda de id; alterado no lugar muda a data."""
    return sorted(
        [item.nome, item.id, item.modificado.isoformat() if item.modificado else None]
        for item in aceitos
    )


def detectar_ano(dre_dir):
    """Ano do DRE mais recente em dre_dir (fallback: ano corrente)."""
    anos = []
    for nome in dre_dir.iterdir():
        achado = re.match(r'DRE_\d{2}_(\d{4})\.xlsx$', nome.name)
        if achado:
            anos.append(int(achado.group(1)))
    return max(anos) if anos else datetime.now().year


def validar(nome, valor):
    """Shape mínimo — o suficiente para barrar JSON vazio/corrompido."""
    if nome == 'dashboard.json':
        ok = (isinstance(valor, dict)
              and isinstance(valor.get('dreMonth'), list) and bool(valor['dreMonth'])
              and isinstance(valor.get('dreGroups'), list))
    else:
        ok = isinstance(valor, list) and bool(valor)
    if not ok:
        raise SystemExit(f'{nome}: forma inesperada após a geração')


def main():
    pedido = argparse.ArgumentParser(
        description='Gera dashboard.json e dre-details.json a partir do Google Drive.')
    pedido.add_argument('--trabalho', required=True,
                        help='pasta onde as planilhas são espelhadas entre rodadas')
    pedido.add_argument('--saida', required=True,
                        help='pasta onde gravar os JSON')
    pedido.add_argument('--forcar', action='store_true',
                        help='baixa e recalcula mesmo sem mudança na listagem do Drive')
    args = pedido.parse_args()
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    if hasattr(sys.stderr, 'reconfigure'):
        sys.stderr.reconfigure(encoding='utf-8', errors='replace')

    trabalho = Path(args.trabalho)
    saida = Path(args.saida)
    trabalho.mkdir(parents=True, exist_ok=True)
    saida.mkdir(parents=True, exist_ok=True)
    drive.BASE_DIR = trabalho  # o importador grava em <BASE_DIR>/xlsx/...
    arquivo_listagem = trabalho / 'listagem.json'
    listagem = {}
    if arquivo_listagem.exists():
        try:
            with open(arquivo_listagem, encoding='utf-8') as f:
                listagem = json.load(f)
        except (OSError, ValueError):
            # Arquivo corrompido: age como se não houvesse (baixa tudo de novo).
            print('listagem.json ilegível; ignorando o registro da rodada anterior', file=sys.stderr)
            listagem = {}

    falhas, sem_mudanca = [], 0
    for fonte in drive.FONTES:
        try:
            aceitos, _ignorados = drive.listar_aceitos(fonte)
            atual = digital(aceitos)
            if not args.forcar and listagem.get(fonte.nome) == atual:
                print(f'{fonte.nome}: sem mudança no Drive desde a última rodada')
                sem_mudanca += 1
                continue
            baixados = drive.baixar_aceitos(fonte, aceitos)
            novos, removidos = drive.espelhar(fonte, baixados)
            listagem[fonte.nome] = atual
            print(f'{fonte.nome}: {len(novos)} arquivo(s) novo(s), '
                  f'{len(removidos)} removido(s), {len(baixados)} no total')
        except drive.ErroFonte as erro:
            print(f'{fonte.nome}: FALHA ao importar do Drive: {erro}', file=sys.stderr)
            falhas.append(fonte.nome)

    # Fonte que falhou só pode ser "coberta" por um espelho anterior. Sem ele,
    # não há o que pôr no lugar (a carteira, por exemplo, cairia silenciosamente
    # na receita do DRE) — aí a rodada inteira é que falha.
    for fonte in drive.FONTES:
        pasta = trabalho / 'xlsx' / Path(fonte.destino).name
        if fonte.nome in falhas and not any(pasta.glob('*.xlsx')):
            print(f'{fonte.nome}: falhou no Drive e não há espelho anterior', file=sys.stderr)
            return 1

    if not falhas and sem_mudanca == len(drive.FONTES):
        print('RESUMO ' + json.dumps({'sem_mudanca': True}, ensure_ascii=False))
        return 0

    dre_dir = trabalho / 'xlsx' / 'dre'
    if not dre_dir.is_dir() or not any(dre_dir.glob('DRE_*.xlsx')):
        print('sem DRE algum: nem o Drive respondeu, nem há espelho anterior', file=sys.stderr)
        return 1

    ano = detectar_ano(dre_dir)
    transform_dre.ANO = ano
    meses = transform_dre.detect_months(str(dre_dir))
    if not meses:
        print(f'nenhum DRE_{{mm}}_{ano}.xlsx em {dre_dir}', file=sys.stderr)
        return 1
    periodo = f'Janeiro a {MESES_EXTENSO[meses[-1]]} / {ano}'

    transform_dre.main([
        '--source-dir', str(dre_dir),
        '--carteira-dir', str(trabalho / 'xlsx' / 'carteira_mensal'),
        '--output-dir', str(saida),
        '--ano', str(ano),
        '--empresa', EMPRESA,
        '--periodo', periodo,
    ])

    # Mesma regra do CI: o item some das tabelas de detalhe.
    detalhe = saida / 'dre-details.json'
    with open(detalhe, encoding='utf-8') as f:
        itens = json.load(f)
    filtrados = [it for it in itens if it.get('itemCod') not in ITENS_REMOVIDOS_DETALHE]
    if len(filtrados) != len(itens):
        with open(detalhe, 'w', encoding='utf-8', newline='\n') as f:
            json.dump(filtrados, f, ensure_ascii=False, indent=2)
            f.write('\n')

    for nome in ('dashboard.json', 'dre-details.json'):
        with open(saida / nome, encoding='utf-8') as f:
            validar(nome, json.load(f))

    # Só agora a listagem fica registrada: se a geração falhar acima, a
    # próxima rodada não pode achar que "nada mudou".
    with open(arquivo_listagem, 'w', encoding='utf-8', newline='\n') as f:
        json.dump(listagem, f, ensure_ascii=False, indent=2)
        f.write('\n')

    print('RESUMO ' + json.dumps({
        'periodo': periodo, 'meses': len(meses), 'falhas': falhas,
    }, ensure_ascii=False))
    # 3 (e não 2): o Python sai com 2 em erro de argumento, e o chamador
    # precisa distinguir "gerou, mas uma pasta falhou" de "nem rodou".
    return 3 if falhas else 0


if __name__ == '__main__':
    sys.exit(main())

"""
Conferência de Pedágios em PDF (OCR)
=====================================

O que este script faz
----------------------
Lê uma fatura de pedágio em PDF onde as páginas são só IMAGEM (não tem texto
real embutido — por isso não dá pra usar extração de texto normal do PyMuPDF).
O script:
  1. Renderiza cada página do PDF como imagem.
  2. Roda OCR (Tesseract) em cima da imagem pra "ler" o texto.
  3. Identifica, linha a linha, quais são linhas de PEDÁGIO (tem valor em R$
     e número de viagem).
  4. Cada trecho de pedágio no PDF tem DUAS linhas: uma o motorista pagou
     (linha "motorista"), outra que mostra o valor que a empresa vai
     reembolsar (linha "empresa"). O script pareia essas duas linhas e
     calcula a diferença entre elas.
  5. Gera um NOVO PDF (arquivo original + sufixo "_conferida") com:
     - destaque amarelo em cima das linhas processadas
     - texto colorido ao lado mostrando a diferença encontrada:
         azul    = empresa deve pro motorista (valor pago > valor reembolsado)
         vermelho = linha da empresa apareceu sem motorista correspondente
         laranja = "Verificar manualmente" (diferença suspeita ou linha
                    que o OCR não conseguiu classificar com confiança)

Pré-requisitos (ver README.md do repositório para os links de download)
--------------------------------------------------------------------------
- Python 3.9 ou mais recente
- Tesseract OCR instalado no sistema operacional (é um programa separado,
  não é só uma biblioteca Python — precisa instalar o executável)
- Pacote de idioma Português do Tesseract (senão o OCR não lê acentos/PT-BR)
- Bibliotecas Python listadas em requirements.txt (PyMuPDF, pytesseract,
  Pillow, numpy)

Como usar
---------
Basta rodar `python index.py`. Vai abrir uma janela pra você escolher o PDF.
O resultado é salvo automaticamente na mesma pasta do PDF original, com
"_conferida" no nome do arquivo.
"""

import fitz  # PyMuPDF - biblioteca que abre o PDF, renderiza páginas como imagem e escreve anotações de volta nele
import pytesseract  # motor de OCR - lê o texto a partir da imagem renderizada (o PDF não tem texto real)
from pytesseract import Output  # formato de retorno do OCR (dicionário com posição de cada palavra)
from PIL import Image  # manipulação de imagem (a página renderizada vira um objeto de imagem)
import numpy as np  # usado só pra filtrar pixels de cor viva (carimbos/selos) antes do OCR
import re  # expressões regulares, usadas pra achar valores em R$, números de viagem, datas etc no texto lido
import platform  # detecta se é Windows/Mac/Linux, pra abrir a pasta de resultado do jeito certo no final
import subprocess  # usado só pra abrir a pasta do arquivo gerado ao final, no explorador de arquivos do SO
from pathlib import Path  # manipulação de caminho de arquivo de forma independente de sistema operacional
import tkinter as tk  # interface gráfica simples, usada só pra abrir a janela de "escolher o PDF"
from tkinter import filedialog, messagebox  # caixa de seleção de arquivo e caixas de aviso/erro

# --- SE o Tesseract não estiver no PATH do Windows, ajuste o caminho abaixo ---
# (Em Windows, normalmente ele fica em "C:\Program Files\Tesseract-OCR\tesseract.exe"
#  depois de instalado. Em Mac/Linux, geralmente NÃO precisa dessa linha, porque o
#  comando "tesseract" já fica acessível globalmente depois da instalação.)
pytesseract.pytesseract.tesseract_cmd = r"C:\Program Files\Tesseract-OCR\tesseract.exe"

DEBUG = False  # True = imprime uma linha por passagem no terminal (útil só pra investigar problemas)

# --- Padrões (regex) usados para reconhecer o conteúdo de cada linha do PDF ---
VALOR_RE = re.compile(r'R\$\s*[\d\.]*\d,\d{2}')   # ex: "R$ 1.234,56" ou "R$ 8,70"
VIAGEM_RE = re.compile(r'\b\d{9,10}\b')            # número de 9-10 dígitos = presença = linha da tabela de pedágio
DATA_RE = re.compile(r'\b\d{2}/\d{2}/\d{2}\b')     # ex: "12/06/26" - usado só como sinal de "linha com conteúdo real"
                                                    # (ver linha_tem_padrao_minimo; NÃO é mais usado pra decidir
                                                    #  se a linha é do motorista ou da empresa, porque a coluna de
                                                    #  horário aparece nas duas linhas do par)
CONCESSIONARIA_RE = re.compile(r'[A-ZÀ-Ú]{4,}')    # sequência de 4+ letras maiúsculas = nome de concessionária,
                                                    # evidência de que a linha é do MOTORISTA (a linha da empresa
                                                    # nunca repete o nome, só continua com "|")

# Linhas com essas palavras nunca são passagem de pedágio, mesmo que por coincidência
# tenham um número de 9-10 dígitos e um valor em R$ na mesma linha (ex: cabeçalho
# repetido em toda página, tipo "Nº da Nota Fiscal: 700458123").
PALAVRAS_IGNORAR = [
    'nota fiscal', 'fatura', 'código do cliente', 'cpf', 'cep', 'agência',
    'total da nota', 'valores tributáveis',
]

ZOOM = 3  # fator de ampliação ao renderizar a página como imagem (maior = OCR mais preciso, porém mais lento)
FATOR_TETO_SUSPEITO = 1.5  # diferença > 1.5x o maior pedágio individual do PRÓPRIO pdf = tratada como suspeita
LIMIAR_MESMA_LINHA_PX = 10  # distância vertical (em pixels, na resolução do ZOOM) pra considerar 2 palavras na mesma linha
SATURACAO_MINIMA_CORTE = 60  # 0-255; pixel com saturação de cor acima disso é removido (é carimbo/selo, não texto)

# Cores usadas nas anotações escritas no PDF de saída (formato RGB de 0 a 1, padrão do PyMuPDF)
CORES = {
    'azul': (0, 0, 1),
    'vermelho': (1, 0, 0),
    'laranja': (1, 0.55, 0),
}
AMARELO = (1, 1, 0)  # cor do destaque (highlight) desenhado em cima das linhas processadas


def parse_valor(texto):
    """Converte um texto de valor no formato brasileiro em número.
    Exemplo: 'R$ 1.200,50' -> 1200.50 (float)
    """
    limpo = texto.replace('R$', '').strip()
    limpo = limpo.replace('.', '').replace(',', '.')  # remove separador de milhar, troca vírgula decimal por ponto
    return float(limpo)


def formatar_valor(valor):
    """Converte um número de volta pro formato brasileiro, com o sinal de '+' na frente.
    Exemplo: 1200.5 -> '+R$ 1200,50'
    """
    return f"+R$ {valor:.2f}".replace('.', ',')


def remover_cores_vivas(img):
    """Remove qualquer pixel de cor viva/saturada da imagem da página (ex: um
    carimbo, selo ou marca d'água colorida que já vem impressa no PDF original),
    pintando esses pixels de branco antes de mandar a imagem pro OCR.

    Isso é necessário porque o texto real da tabela é preto/cinza (cor de baixa
    saturação), então esse filtro só afeta o "ruído" colorido, sem apagar
    texto de verdade. Sem isso, o OCR tenta ler texto por baixo de um traço
    grosso colorido e erra (gera "letras soltas"/lixo de leitura).
    """
    arr = np.array(img).astype(np.int16)  # int16 pra evitar estouro de valor negativo no cálculo abaixo
    r, g, b = arr[..., 0], arr[..., 1], arr[..., 2]
    # "saturação" aqui = diferença entre o canal mais forte e o mais fraco de cada pixel.
    # Cinza/preto/branco têm os 3 canais parecidos (saturação baixa); uma cor viva
    # (verde, vermelho, azul de carimbo) tem um canal bem mais forte que os outros.
    saturacao = np.maximum(np.maximum(r, g), b) - np.minimum(np.minimum(r, g), b)
    mascara = saturacao > SATURACAO_MINIMA_CORTE
    arr[mascara] = [255, 255, 255]  # pinta de branco todo pixel de cor viva
    return Image.fromarray(arr.astype('uint8'), 'RGB')


def renderizar_pagina(page, zoom=ZOOM):
    """Transforma uma página do PDF (que é só imagem, sem texto real) numa
    imagem PIL em resolução ampliada (zoom), já com os carimbos/marcas
    coloridas removidos, pronta pro OCR rodar em cima."""
    matriz = fitz.Matrix(zoom, zoom)
    pix = page.get_pixmap(matrix=matriz)  # renderiza a página como imagem (pixmap)
    img = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
    return remover_cores_vivas(img)


def ocr_pagina(img):
    """Roda o Tesseract (OCR) na imagem da página e devolve cada palavra
    reconhecida junto com sua posição em pixels (x, y, largura, altura).
    O agrupamento das palavras em LINHAS é feito depois, por conta própria
    (ver agrupar_em_linhas), em vez de confiar no agrupamento automático de
    bloco/parágrafo do próprio Tesseract."""
    config = "--psm 6"  # "Page Segmentation Mode" 6 = assume um bloco de texto uniforme (bom pra tabela)
    dados = pytesseract.image_to_data(img, lang="por", config=config, output_type=Output.DICT)
    palavras = []
    for i in range(len(dados['text'])):
        texto = dados['text'][i].strip()
        if not texto:
            continue  # ignora entradas vazias (o Tesseract retorna várias "palavras" em branco)
        palavras.append({
            'texto': texto,
            'left': dados['left'][i],
            'top': dados['top'][i],
            'width': dados['width'][i],
            'height': dados['height'][i],
        })
    return palavras


def agrupar_em_linhas(palavras):
    """Agrupa as palavras em linhas usando a posição vertical (Y) real na
    imagem, calculada por conta própria, em vez de usar o agrupamento de
    bloco/parágrafo que o Tesseract decide sozinho (que às vezes cola a linha
    de cima com a de baixo quando o espaçamento entre elas é mais apertado,
    o que acontecia sobretudo logo abaixo do cabeçalho de cada tabela)."""
    if not palavras:
        return []

    def centro(p):
        # centro vertical da palavra (meio da altura do texto)
        return p['top'] + p['height'] / 2

    palavras_ordenadas = sorted(palavras, key=centro)

    linhas = []
    linha_atual = [palavras_ordenadas[0]]
    centro_atual = centro(palavras_ordenadas[0])  # centro médio "corrente" da linha sendo formada

    for p in palavras_ordenadas[1:]:
        if abs(centro(p) - centro_atual) <= LIMIAR_MESMA_LINHA_PX:
            # a palavra está perto o suficiente verticalmente: pertence à mesma linha
            linha_atual.append(p)
            centro_atual = sum(centro(q) for q in linha_atual) / len(linha_atual)  # recalcula a média
        else:
            # a palavra está muito mais abaixo: começa uma linha nova
            linha_atual.sort(key=lambda p: p['left'])  # ordena por posição horizontal (ordem de leitura)
            linhas.append(linha_atual)
            linha_atual = [p]
            centro_atual = centro(p)

    linha_atual.sort(key=lambda p: p['left'])
    linhas.append(linha_atual)  # não esquece de guardar a última linha em formação
    return linhas


def bbox_da_palavra(p):
    """Converte o dicionário de uma palavra (left/top/width/height) num
    retângulo (x0, y0, x1, y1) em pixels."""
    return (p['left'], p['top'], p['left'] + p['width'], p['top'] + p['height'])


def bbox_uniao(bboxes):
    """Calcula o menor retângulo que engloba todos os retângulos passados
    (usado pra obter o retângulo de uma LINHA inteira, a partir dos
    retângulos individuais de cada palavra dela)."""
    x0 = min(b[0] for b in bboxes)
    y0 = min(b[1] for b in bboxes)
    x1 = max(b[2] for b in bboxes)
    y1 = max(b[3] for b in bboxes)
    return (x0, y0, x1, y1)


def linha_deve_ser_ignorada(texto_linha):
    """Filtra ruído de cabeçalho/rodapé que por acaso tenha número de 9-10
    dígitos e valor em R$ na mesma linha (ex: 'Nº da Nota Fiscal: 700458123'
    que se repete em toda página, mas não é uma passagem de pedágio de verdade)."""
    texto_lower = texto_linha.lower()
    return any(palavra in texto_lower for palavra in PALAVRAS_IGNORAR)


def linha_tem_padrao_minimo(texto_linha):
    """Camada extra de proteção contra texto malformado pelo OCR: além de ter
    R$ e número de viagem, a linha precisa ter pelo menos UM destes dois
    sinais esperados — data (padrão de qualquer linha real da tabela) ou
    nome de concessionária (padrão da linha do motorista). Texto embaralhado
    pelo OCR (por exemplo, uma linha que um carimbo atravessou por cima)
    normalmente não bate em nenhum dos dois, e é descartado em vez de virar
    uma anotação errada no PDF final."""
    return bool(DATA_RE.search(texto_linha) or CONCESSIONARIA_RE.search(texto_linha))


def classificar_papel(texto_linha):
    """Decide se uma linha da tabela é a linha do MOTORISTA (o que ele pagou)
    ou da EMPRESA (o que será reembolsado), usando DUAS evidências que se
    excluem mutuamente:
      - pipe '|' logo no início da linha, sem nada relevante antes dele
        = linha da EMPRESA (ela não repete o nome da concessionária, só
          continua direto com "| BR116, KM...")
      - nome de concessionária (sequência de maiúsculas) ANTES do primeiro
        pipe = linha do MOTORISTA (ela sempre mostra o nome completo da
          concessionária antes dos detalhes da via)

    Não usa mais DATA como sinal (versão anterior usava): nas faturas reais
    a coluna de horário aparece nas DUAS linhas do par (motorista e empresa,
    só muda o segundo/minuto), então usar presença de data gerava falso
    conflito e fazia pares corretos caírem em 'incerta' à toa.

    Se não encontrar nenhum "|" na linha (o Tesseract às vezes falha em ler
    esse traço fino), a função não arrisca adivinhar pelo resto do texto —
    devolve 'incerta', que faz o restante do código tratar essa linha com
    cautela (fecha o que estiver pendente e marca pra revisão manual) em vez
    de simplesmente chutar um papel errado.
    """
    texto = texto_linha.strip()
    pos_pipe = texto.find('|')

    if pos_pipe == -1:
        return 'incerta'

    prefixo = texto[:pos_pipe]              # tudo que vem ANTES do primeiro "|"
    pipe_no_inicio = pos_pipe <= 3          # "|" bem no começo da linha (poucos caracteres antes dele)
    tem_nome_antes = bool(CONCESSIONARIA_RE.search(prefixo))

    if pipe_no_inicio and not tem_nome_antes:
        return 'empresa'
    if not pipe_no_inicio and tem_nome_antes:
        return 'motorista'
    return 'incerta'  # os dois sinais discordaram: mais seguro marcar como incerta do que chutar


def extrair_linhas_relevantes(doc):
    """Percorre o PDF inteiro, página por página, na ordem de leitura, e
    devolve só as linhas que realmente pertencem à tabela de pedágio: precisam
    ter VALOR em R$, NÚMERO DE VIAGEM, e um padrão mínimo reconhecível
    (data ou nome de concessionária) — o que já filtra automaticamente
    cabeçalho, rodapé e qualquer texto solto que não seja uma passagem."""
    linhas_relevantes = []

    for page_num, page in enumerate(doc):
        img = renderizar_pagina(page)
        palavras = ocr_pagina(img)
        linhas = agrupar_em_linhas(palavras)

        for palavras_linha in linhas:
            texto_linha = ' '.join(p['texto'] for p in palavras_linha)

            if linha_deve_ser_ignorada(texto_linha):
                continue

            m_valor = VALOR_RE.search(texto_linha)
            m_viagem = VIAGEM_RE.search(texto_linha)
            if not (m_valor and m_viagem):
                continue  # não tem valor OU não tem número de viagem: não é linha de pedágio

            if not linha_tem_padrao_minimo(texto_linha):
                continue  # texto malformado pelo OCR: descarta em vez de arriscar

            bbox_linha_px = bbox_uniao([bbox_da_palavra(p) for p in palavras_linha])
            linhas_relevantes.append({
                'page': page_num,
                'valor': parse_valor(m_valor.group()),
                'papel': classificar_papel(texto_linha),
                'bbox_px': bbox_linha_px,
                'texto_debug': texto_linha[:60],  # só os 60 primeiros caracteres, usado no modo DEBUG
            })

    if DEBUG:
        for l in linhas_relevantes:
            print(f"pág {l['page']+1} | {l['papel']:9s} | R$ {l['valor']:.2f} | {l['texto_debug']}")
        print(f"\nTotal de linhas relevantes: {len(linhas_relevantes)}")

    return linhas_relevantes


def calcular_teto_suspeito(linhas_relevantes):
    """Calcula dinamicamente, a partir do próprio PDF (não de um número fixo
    chumbado no código), um teto acima do qual uma diferença é tratada como
    suspeita em vez de aplicada direto no PDF de saída. Isso evita publicar
    um valor claramente errado (fruto de erro de OCR) como se fosse certeza."""
    if not linhas_relevantes:
        return None
    maior_valor = max(l['valor'] for l in linhas_relevantes)
    return maior_valor * FATOR_TETO_SUSPEITO


def nova_anotacao(pontos, texto, cor):
    """Monta o dicionário de uma anotação a ser desenhada no PDF final.
    'pontos' é uma lista de (página, bbox_px) — cada ponto guarda a SUA
    própria página, o que é essencial pra pares de linhas que atravessam
    uma quebra de página (senão o destaque seria desenhado na página errada)."""
    return {'pontos': pontos, 'texto': texto, 'cor': cor}


def registrar_orfa(linha, cor, anotacoes):
    """Registra uma linha que ficou sem par (motorista sem reembolso da
    empresa, ou empresa sem motorista correspondente). Função única usada
    nos dois casos, pra não duplicar a mesma lógica em lugares diferentes
    do código."""
    anotacoes.append(nova_anotacao(
        pontos=[(linha['page'], linha['bbox_px'])],
        texto=formatar_valor(linha['valor']),
        cor=cor,
    ))


def parear_motorista_empresa(linhas_relevantes, teto_suspeito):
    """Percorre as linhas relevantes NA ORDEM em que aparecem no PDF e forma
    os pares motorista/empresa, mantendo um único "pendente" (a linha do
    motorista que está esperando a linha da empresa correspondente):

    - MOTORISTA pendente + próxima linha EMPRESA
        -> fecha o par, calcula a diferença (pago - reembolsado)
    - MOTORISTA pendente + próxima linha MOTORISTA (sem a empresa ter vindo)
        -> a pendente anterior ficou órfã (azul)
    - linha EMPRESA aparece sem nenhuma pendente
        -> órfã (vermelho) — motorista não pagou essa, só existe o reembolso
    - linha 'incerta' (OCR não deu pra classificar com confiança)
        -> fecha o que estiver pendente como órfão e marca essa própria
           linha como "Verificar manualmente" (laranja)
    - diferença calculada além do teto suspeito
        -> marcada como "Verificar manualmente" (laranja) em vez de ser
           aplicada como se fosse certeza
    """
    anotacoes = []
    pendente = None  # guarda a linha do motorista aguardando a linha da empresa

    for linha in linhas_relevantes:
        papel = linha['papel']

        if papel == 'incerta':
            if pendente is not None:
                registrar_orfa(pendente, 'azul', anotacoes)
                pendente = None
            anotacoes.append(nova_anotacao(
                pontos=[(linha['page'], linha['bbox_px'])],
                texto='Verificar manualmente',
                cor='laranja',
            ))
            continue

        if papel == 'motorista':
            if pendente is not None:
                # já havia uma pendente e chegou OUTRO motorista sem a empresa ter vindo: órfã
                registrar_orfa(pendente, 'azul', anotacoes)
            pendente = linha
            continue

        # papel == 'empresa'
        if pendente is None:
            registrar_orfa(linha, 'vermelho', anotacoes)
            continue

        diff = round(pendente['valor'] - linha['valor'], 2)  # valor pago pelo motorista MENOS valor reembolsado
        if diff != 0:
            pontos = [(pendente['page'], pendente['bbox_px']), (linha['page'], linha['bbox_px'])]
            if teto_suspeito is not None and abs(diff) > teto_suspeito:
                anotacoes.append(nova_anotacao(pontos, 'Verificar manualmente', 'laranja'))
            else:
                anotacoes.append(nova_anotacao(pontos, formatar_valor(diff), 'azul'))
        # se diff == 0 (motorista pagou exatamente o que a empresa reembolsou),
        # não gera nenhuma anotação — não há nada de errado pra apontar.
        pendente = None

    if pendente is not None:
        # sobrou uma pendente até o fim do documento, sem par: também é órfã
        registrar_orfa(pendente, 'azul', anotacoes)

    return anotacoes


def escrever_pdf(doc, anotacoes, zoom=ZOOM):
    """Desenha, no PDF de saída, um destaque amarelo em cima de CADA ponto
    envolvido em cada anotação (cada um na SUA própria página) e escreve o
    texto da diferença/aviso, ancorado sempre no PRIMEIRO ponto do par
    (a linha do motorista, quando existir). Antes de posicionar o texto,
    mede a largura real dele (fitz.get_text_length) pra não estourar a
    margem direita da página, e evita sobrepor outro texto já colocado
    na mesma região da página."""
    ocupados_por_pagina = {}  # page_num -> lista de retângulos (fitz.Rect) já usados por texto

    for a in anotacoes:
        # 1) desenha o destaque amarelo em cada ponto (cada um na página certa)
        for page_num, bbox_px in a['pontos']:
            page = doc[page_num]
            bbox_pdf = tuple(v / zoom for v in bbox_px)  # converte pixel (imagem renderizada) -> coordenada do PDF
            rect = fitz.Rect(bbox_pdf)
            rect.x0 -= 2  # dá uma folguinha nas bordas do destaque, só estética
            rect.x1 += 2
            annot = page.add_highlight_annot(rect)
            annot.set_colors(stroke=AMARELO)
            annot.update()

        # 2) escreve o texto da anotação perto do primeiro ponto (a linha do motorista)
        page_num, bbox_px = a['pontos'][0]
        page = doc[page_num]
        largura_pagina = page.rect.width
        bbox_pdf = tuple(v / zoom for v in bbox_px)

        fontsize = 6.5
        cor = CORES[a['cor']]
        largura_texto = fitz.get_text_length(a['texto'], fontname='helv', fontsize=fontsize)

        x1 = bbox_pdf[2] + 6  # começa um pouco depois do fim da linha destacada
        if x1 + largura_texto > largura_pagina - 10:
            x1 = largura_pagina - 10 - largura_texto  # se ia estourar a margem, empurra pra esquerda

        y1 = bbox_pdf[3] - 2

        # verifica se colide com outro texto já colocado nessa página; se colidir,
        # desce um pouco e tenta de novo (até 5 vezes)
        candidato = fitz.Rect(x1, y1 - fontsize, x1 + largura_texto, y1 + 2)
        ocupados = ocupados_por_pagina.setdefault(page_num, [])
        tentativas = 0
        while any(candidato.intersects(r) for r in ocupados) and tentativas < 5:
            y1 += fontsize + 2
            candidato = fitz.Rect(x1, y1 - fontsize, x1 + largura_texto, y1 + 2)
            tentativas += 1
        ocupados.append(candidato)

        page.insert_text((x1, y1), a['texto'], fontsize=fontsize, color=cor, fontname='helv')


def main():
    """Fluxo principal do programa:
    1. Abre uma janela pra escolher o PDF de entrada.
    2. Processa o PDF inteiro (OCR + pareamento + cálculo de diferenças).
    3. Salva um novo PDF (mesmo nome + "_conferida") com as anotações.
    4. Mostra um resumo em pop-up e abre a pasta do arquivo gerado.
    """
    root = tk.Tk()
    root.withdraw()  # esconde a janela principal vazia do tkinter, só a caixa de diálogo aparece

    entrada_str = filedialog.askopenfilename(
        title="Selecione a fatura em PDF",
        filetypes=[("PDF", "*.pdf")]
    )
    if not entrada_str:
        return  # usuário cancelou a seleção

    entrada = Path(entrada_str)
    saida = entrada.with_name(entrada.stem + '_conferida.pdf')

    try:
        doc = fitz.open(entrada)
        linhas_relevantes = extrair_linhas_relevantes(doc)
        teto_suspeito = calcular_teto_suspeito(linhas_relevantes)
        anotacoes = parear_motorista_empresa(linhas_relevantes, teto_suspeito)
        escrever_pdf(doc, anotacoes)
        doc.save(saida)
        doc.close()
    except Exception as e:
        messagebox.showerror("Erro", f"Falha ao processar o PDF:\n{e}")
        return

    # monta o resumo final mostrado ao usuário
    azuis = sum(1 for a in anotacoes if a['cor'] == 'azul')
    vermelhas = sum(1 for a in anotacoes if a['cor'] == 'vermelho')
    suspeitas = sum(1 for a in anotacoes if a['cor'] == 'laranja')
    resumo = (
        f"{len(anotacoes)} anotação(ões) no total.\n"
        f"  Empresa deve (azul): {azuis}\n"
        f"  Motorista deve (vermelho): {vermelhas}\n"
        f"  Verificar manualmente (laranja): {suspeitas}\n\n"
        f"Salvo em:\n{saida}"
    )
    messagebox.showinfo("Conferência concluída", resumo)

    # abre a pasta do arquivo gerado, de um jeito diferente pra cada sistema operacional
    if platform.system() == "Windows":
        subprocess.run(["explorer", "/select,", str(saida)])
    elif platform.system() == "Darwin":  # macOS
        subprocess.run(["open", "-R", str(saida)])
    else:  # Linux
        subprocess.run(["xdg-open", str(saida.parent)])


if __name__ == '__main__':
    main()
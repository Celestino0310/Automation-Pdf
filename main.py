import fitz  # PyMuPDF - biblioteca que abre o PDF, renderiza páginas como imagem e escreve anotações de volta nele
import pytesseract  # motor de OCR - lê o texto a partir da imagem renderizada (o PDF não tem texto real)
from pytesseract import Output  # formato de retorno do OCR (dicionário com posição de cada palavra)
from PIL import Image  # manipulação de imagem (a página renderizada vira um objeto de imagem)
import numpy as np  # usado só pra filtrar pixels de cor viva (carimbos/selos) antes do OCR
import re  # expressões regulares, usadas pra achar valores em R$, números de viagem, datas etc no texto lido
from pathlib import Path  # manipulação de caminho de arquivo de forma independente de sistema operacional

# --- SE o Tesseract não estiver no PATH do Windows, ajuste o caminho abaixo ---
# (Em Windows, normalmente ele fica em "C:\Program Files\Tesseract-OCR\tesseract.exe"
#  depois de instalado. Em Mac/Linux, geralmente NÃO precisa dessa linha, porque o
#  comando "tesseract" já fica acessível globalmente depois da instalação.)
pytesseract.pytesseract.tesseract_cmd = r"C:\Program Files\Tesseract-OCR\tesseract.exe"

DEBUG = False  # True = imprime uma linha por passagem no terminal (útil só pra investigar problemas)

# --- Padrões (regex) usados para reconhecer o conteúdo de cada linha do PDF ---
VALOR_RE = re.compile(r'R\$\s*[\d\.]*\d,\d{2}')   # ex: "R$ 1.234,56" ou "R$ 8,70"
VALOR_NUMERO_RE = re.compile(r'[\d\.]+,\d{2}')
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

ZOOM = 9  #6 original a coluna de valores é pequena; resolução maior melhora o OCR
FATOR_TETO_SUSPEITO = 1.5  # diferença > 1.5x o maior pedágio individual do PRÓPRIO pdf = tratada como suspeita
LIMIAR_MESMA_LINHA_PX = 10  # distância vertical (em pixels, na resolução do ZOOM) pra considerar 2 palavras na mesma linha
SATURACAO_MINIMA_CORTE = 60  # 0-255; pixel com saturação de cor acima disso é removido do OCR (é carimbo/selo, não texto)
BRILHO_MAXIMO_TEXTO = 200  # pixels claros são fundo; pixels escuros pertencem ao texto
INICIO_COLUNA_VALORES = 0.82

# --- Parâmetros da etapa de limpeza dos dados extraídos pelo OCR (ver limpar_registros) ---
CONFIANCA_MINIMA_OCR = 40  # 0-100; abaixo disso o Tesseract está pouco confiante na leitura, descarta
VALOR_MAXIMO_PLAUSIVEL = 500.0  # pedágio individual não costuma passar disso; valor maior é sinal de erro de OCR
DISTANCIA_MINIMA_DUPLICATA_PX = 15  # duas leituras na mesma página, mais perto que isso e com o mesmo valor,
                                     # são a MESMA linha lida duas vezes pelo OCR, não duas linhas de verdade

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
    """Converte um número para valor brasileiro, mantendo o sinal correto."""
    sinal = '+' if valor >= 0 else '-'
    return f"{sinal}R$ {abs(valor):.2f}".replace('.', ',')


def remover_cores_vivas(img):
    """Remove qualquer pixel de cor viva/saturada da imagem da página (ex: um
    carimbo, selo ou marca d'água colorida que já vem impressa no PDF original),
    pintando esses pixels de branco antes de mandar a imagem pro OCR.

    O texto de reembolso da fatura é verde. Ele não pode ser removido antes
    do OCR, mesmo quando estiver mais saturado que o restante da tabela.
    """
    arr = np.array(img).astype(np.int16)  # int16 pra evitar estouro de valor negativo no cálculo abaixo
    r, g, b = arr[..., 0], arr[..., 1], arr[..., 2]
    # "saturação" aqui = diferença entre o canal mais forte e o mais fraco de cada pixel.
    # Cinza/preto/branco têm os 3 canais parecidos (saturação baixa); uma cor viva
    # Carimbos costumam ter cor viva; o verde dominante é preservado porque é
    # usado nos valores de reembolso.
    saturacao = np.maximum(np.maximum(r, g), b) - np.minimum(np.minimum(r, g), b)
    verde_dominante = (g > r + 10) & (g > b + 10)
    mascara = (saturacao > SATURACAO_MINIMA_CORTE) & (~verde_dominante)
    arr[mascara] = [255, 255, 255]
    return Image.fromarray(arr.astype('uint8'), 'RGB')


def renderizar_pagina(page, zoom=ZOOM):
    """Transforma uma página do PDF (que é só imagem, sem texto real) numa
    imagem PIL em resolução ampliada. Devolve a imagem original, usada para
    reconhecer a cor da linha, e a imagem filtrada, usada pelo OCR."""
    matriz = fitz.Matrix(zoom, zoom)
    pix = page.get_pixmap(matrix=matriz)  # renderiza a página como imagem (pixmap)
    img_original = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
    return img_original, remover_cores_vivas(img_original)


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


def bbox_do_valor(palavras_linha):
    """Obtém a área OCR do valor monetário, normalmente no lado direito."""
    palavras_valor = [
        palavra for palavra in palavras_linha
        if 'R$' in palavra['texto'] or re.fullmatch(r'[\d.]+,\d{2}', palavra['texto'])
    ]
    if not palavras_valor:
        palavras_valor = sorted(palavras_linha, key=lambda palavra: palavra['left'])[-2:]
    return bbox_uniao([bbox_da_palavra(palavra) for palavra in palavras_valor])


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


def classificar_papel_por_cor(img_original, bbox_px):
    """Classifica pagamento (preto) e reembolso (verde) pela cor da linha."""
    x0, y0, x1, y1 = [int(round(v)) for v in bbox_px]
    recorte = np.array(img_original.crop((x0, y0, x1, y1))).astype(np.int16)

    r, g, b = recorte[..., 0], recorte[..., 1], recorte[..., 2]
    mascara_texto = ((r + g + b) / 3) < BRILHO_MAXIMO_TEXTO
    if not mascara_texto.any():
        return 'incerta'

    r_m = r[mascara_texto].mean()
    g_m = g[mascara_texto].mean()
    b_m = b[mascara_texto].mean()

    if g_m > r_m + 15 and g_m > b_m + 15:
        return 'empresa'
    if r_m < 100 and g_m < 100 and b_m < 100:
        return 'motorista'
    return 'incerta'


def extrair_linhas_relevantes(doc):
    """Lê a coluna de valores da tabela em TODAS as páginas do documento, sem
    nenhum corte de altura por página - antes cortava os primeiros 15% de
    cada página assumindo que ali sempre era cabeçalho, o que também apagava
    o início de um registro que continuasse do fim de uma página pra o topo
    da seguinte. Cada leitura guarda também a confiança do OCR, usada depois
    na etapa de limpeza (ver limpar_registros)."""

    linhas_relevantes = []

    for page_num, page in enumerate(doc):
        img_original, _ = renderizar_pagina(page)
        x0 = int(img_original.width * INICIO_COLUNA_VALORES)
        coluna_valores = img_original.crop((x0, 0, img_original.width, img_original.height))
        dados = pytesseract.image_to_data(
            coluna_valores,
            lang="por",
            config="--psm 6",
            output_type=Output.DICT,
        )

        for i, texto in enumerate(dados['text']):
            texto = texto.strip()
            m_valor = VALOR_NUMERO_RE.search(texto)
            if not m_valor:
                continue

            bbox_valor_px = (
                dados['left'][i] + x0,
                dados['top'][i],
                dados['left'][i] + x0 + dados['width'][i],
                dados['top'][i] + dados['height'][i],
            )

            try:
                confianca = float(dados['conf'][i])
            except (ValueError, TypeError):
                confianca = -1.0  # o Tesseract usa -1 pra indicar "sem confiança calculada"

            linhas_relevantes.append({
                'page': page_num,
                'valor': parse_valor(f"R$ {m_valor.group()}"),
                'papel': classificar_papel_por_cor(img_original, bbox_valor_px),
                'bbox_px': bbox_valor_px,
                'confianca': confianca,
                'texto_debug': texto,
            })

    if DEBUG:
        for l in linhas_relevantes:
            print(f"pág {l['page']+1} | {l['papel']:9s} | conf {l['confianca']:.0f} | R$ {l['valor']:.2f} | {l['texto_debug']}")
        print(f"\nTotal de registros brutos: {len(linhas_relevantes)}")

    return linhas_relevantes


def limpar_registros(registros):
    """Etapa de limpeza dos dados brutos do OCR, antes de qualquer comparação
    (Problema 3): remove leituras de baixa confiança, valores fora de uma
    faixa plausível pra um pedágio individual, e leituras praticamente
    sobrepostas (o OCR às vezes lê o mesmo número duas vezes, gerando um
    PRETO ou VERDE "fantasma" que não existe de verdade no documento)."""

    validos = [
        r for r in registros
        if r['confianca'] >= CONFIANCA_MINIMA_OCR and 0 < r['valor'] <= VALOR_MAXIMO_PLAUSIVEL
    ]

    # entre leituras muito próximas (mesma página, quase na mesma posição vertical,
    # com o mesmo valor), mantém só a de maior confiança e descarta o resto
    validos.sort(key=lambda r: -r['confianca'])
    sem_duplicatas = []
    for r in validos:
        eh_duplicata = any(
            r['page'] == f['page']
            and abs(r['bbox_px'][1] - f['bbox_px'][1]) < DISTANCIA_MINIMA_DUPLICATA_PX
            and abs(r['valor'] - f['valor']) < 0.01
            for f in sem_duplicatas
        )
        if not eh_duplicata:
            sem_duplicatas.append(r)

    # devolve na ordem real do documento: página e depois posição vertical na página
    sem_duplicatas.sort(key=lambda r: (r['page'], r['bbox_px'][1]))

    if DEBUG:
        print(f"Total após limpeza: {len(sem_duplicatas)} (de {len(registros)} brutos)")

    return sem_duplicatas


def recortar_inicio_tabela(registros):
    """Detecta o início da tabela de pares PRETO/VERDE (Problema 1) olhando
    pra ESTRUTURA dos dados, não pra um texto de banner nem pra um número
    fixo de páginas a pular (isso quebraria em qualquer fatura com um layout
    de capa diferente). As páginas de resumo/capa da fatura só têm números
    em preto; o VERDE só existe dentro da tabela de pedágio. Então o primeiro
    registro verde do documento é o sinal mais confiável de que a tabela
    começou - e o registro logo antes dele já é o PRETO desse primeiro par."""

    indice_primeiro_verde = next(
        (i for i, r in enumerate(registros) if r['papel'] == 'empresa'), None
    )
    if indice_primeiro_verde is None:
        return []  # documento inteiro sem nenhum valor verde: não achou a tabela

    indice_inicio = max(0, indice_primeiro_verde - 1)
    return registros[indice_inicio:]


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
    # registro sem par: aplica a mesma fórmula PRETO - VERDE, só que com o lado que falta
    # sendo 0. PRETO órfão (cor='azul') = PRETO - 0, positivo. VERDE órfão (cor='vermelho')
    # = 0 - VERDE, negativo - antes essa função sempre escrevia o valor cru com sinal '+',
    # o que ficava errado pro caso do VERDE órfão (deveria sair negativo, em vermelho)
    diff = linha['valor'] if cor == 'azul' else -linha['valor']
    anotacoes.append(nova_anotacao(
        pontos=[(linha['page'], linha['bbox_px'])],
        texto=formatar_valor(diff),
        cor=cor,
    ))


def parear_motorista_empresa(linhas_relevantes, teto_suspeito):
    """Pareia a linha do motorista com a linha seguinte da empresa."""
    anotacoes = []
    pendente = None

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
                registrar_orfa(pendente, 'azul', anotacoes)
            pendente = linha
            continue

        if pendente is None:
            registrar_orfa(linha, 'vermelho', anotacoes)
            continue

        diff = round(pendente['valor'] - linha['valor'], 2)
        if diff != 0:
            pontos = [(pendente['page'], pendente['bbox_px']), (linha['page'], linha['bbox_px'])]
            if teto_suspeito is not None and abs(diff) > teto_suspeito:
                anotacoes.append(nova_anotacao(pontos, 'Verificar manualmente', 'laranja'))
            else:
                cor = 'azul' if diff > 0 else 'vermelho'
                anotacoes.append(nova_anotacao(pontos, formatar_valor(diff), cor))
        pendente = None

    if pendente is not None:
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

        fontsize = 7.5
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


def processar_pdf(entrada):
    """Função de entrada do backend, chamada pela interface gráfica.

    Pipeline: extrai TODOS os registros do documento inteiro -> limpa os
    dados (remove ruído de OCR) -> recorta a partir do início real da tabela
    -> pareia PRETO com VERDE -> desenha as anotações no PDF. Salva o
    resultado num novo arquivo (mesmo nome + "_conferida.pdf", na mesma
    pasta do original).

    Devolve (caminho_saida, anotacoes) pra quem chamou montar o resumo
    mostrado ao usuário.
    """
    entrada = Path(entrada)
    saida = entrada.with_name(entrada.stem + '_conferida.pdf')

    doc = fitz.open(entrada)
    registros_brutos = extrair_linhas_relevantes(doc)
    registros_limpos = limpar_registros(registros_brutos)
    linhas_relevantes = recortar_inicio_tabela(registros_limpos)

    teto_suspeito = calcular_teto_suspeito(linhas_relevantes)
    anotacoes = parear_motorista_empresa(linhas_relevantes, teto_suspeito)
    escrever_pdf(doc, anotacoes)
    doc.save(saida)
    doc.close()

    return saida, anotacoes
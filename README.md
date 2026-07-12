# Automation-Pdf — Conferência de Pedágios em PDF

Sisteminha em Python que confere automaticamente uma fatura de pedágio em
PDF (imagem escaneada, sem texto real) usando OCR. Ele pareia cada linha do
motorista (o que foi pago) com a linha correspondente da empresa (o que foi
reembolsado), calcula a diferença entre os dois valores, e gera um novo PDF
com tudo marcado.

## O que o script faz

1. Abre uma janela para você escolher o PDF da fatura.
2. Renderiza cada página como imagem e roda OCR (Tesseract) para "ler" o texto,
   já que o PDF original não tem camada de texto.
3. Identifica as linhas que são passagens de pedágio (valor em R$ + número de viagem).
4. Pareia a linha do motorista com a linha da empresa e calcula a diferença.
5. Gera um novo arquivo `NOMEDOARQUIVO_conferida.pdf` na mesma pasta do original, com:
   - **destaque amarelo** nas linhas processadas
   - **texto azul**: diferença que a empresa deve devolver ao motorista
   - **texto vermelho**: linha da empresa sem motorista correspondente
   - **texto laranja**: "Verificar manualmente" (diferença fora do padrão ou linha que o OCR não conseguiu classificar com segurança)

## Pré-requisitos

Antes de rodar o script, você precisa instalar (na ordem):

### 1. Python 3.9 ou mais recente
Baixe em: https://www.python.org/downloads/
> No instalador do Windows, marque a opção **"Add Python to PATH"**.

### 2. Tesseract OCR (motor de OCR — programa separado, não é uma lib do Python)

- **Windows**: baixe o instalador em https://github.com/UB-Mannheim/tesseract/wiki
  (procure o link `tesseract-ocr-w64-setup-*.exe` na página).
  Durante a instalação, na tela de "Additional language data", marque **Portuguese**
  para o OCR conseguir ler acentuação em português.
  Depois de instalado, confira se o caminho bate com o que está no `index.py`:
```python
  pytesseract.pytesseract.tesseract_cmd = r"C:\Program Files\Tesseract-OCR\tesseract.exe"
```
  Se você instalou em outro caminho, ajuste essa linha no arquivo.

- **macOS**:
```bash
  brew install tesseract tesseract-lang
```

- **Linux (Ubuntu/Debian)**:
```bash
  sudo apt-get install tesseract-ocr tesseract-ocr-por
```

### 3. Bibliotecas Python (dentro da pasta do projeto)

```bash
pip install -r requirements.txt
```

No Linux, se a janela de seleção de arquivo não abrir, instale o tkinter à parte:
```bash
sudo apt-get install python3-tk
```

## Como usar

Com tudo instalado, dentro da pasta do projeto:

```bash
python index.py
```

Uma janela vai abrir pedindo para você selecionar o PDF da fatura. O resultado
é salvo automaticamente na mesma pasta do arquivo original.

## Estrutura do projeto
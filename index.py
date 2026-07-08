
import pdfplumber
import re
'''se for um numero float ou seja um preço quero que vá para a variável valorPago '''
with pdfplumber.open("arquivo.pdf") as pdf:
    texto = ""
    valorPago=0
    valorDevido=0

    for pagina in pdf.pages:
            
        if pagina.extract_text() is not float :
         texto += pagina.extract_text()
        else:
            valorPago += float(pagina.extract_text())
           
# procura números no formato 1200.000
valores = re.findall(r"\d+\.\d{3}", texto)
valoresp = re.findall(r"\d+\,\d{2}", texto)

'''for i in range(len(valores)):
    resultado = valores[i] - valoresp[i+1]
    i+=2'''


print(f"{texto}")
print(f"{valores}")
print(f"{valoresp}")

import os
import platform
import subprocess
import threading
import tkinter as tk
from tkinter import ttk, filedialog, messagebox, scrolledtext

from main import processar_pdf

# Paleta de cores moderna
COLORS = {
    "bg": "#1e1e1e",
    "fg": "#ffffff",
    "accent": "#007acc",
    "btn_disabled": "#3e3e42",
    "input_bg": "#2d2d2d",
    "text_area": "#252526"
}

class App(tk.Tk):
    def __init__(self):
        super().__init__()

        self.title("Conferência de Pedágios (OCR)")
        self.geometry("720x550")
        self.configure(bg=COLORS["bg"])

        # Configuração de Estilo TTK
        self.style = ttk.Style()
        self.style.theme_use('clam')
        self.style.configure(".", background=COLORS["bg"], foreground=COLORS["fg"], fieldbackground=COLORS["input_bg"])
        self.style.configure("TButton", background=COLORS["accent"], foreground="white", borderwidth=0)
        self.style.map("TButton", background=[("active", "#005a9e"), ("disabled", COLORS["btn_disabled"])])
        
        self.caminho_pdf = tk.StringVar()

        # UI Layout
        container = tk.Frame(self, bg=COLORS["bg"], padx=20, pady=20)
        container.pack(fill="both", expand=True)

        tk.Label(container, text="Selecione o arquivo PDF:", bg=COLORS["bg"], fg="#cccccc", font=("Segoe UI", 9)).pack(anchor="w")

        frame_input = tk.Frame(container, bg=COLORS["bg"])
        frame_input.pack(fill="x", pady=(5, 20))

        self.entry = tk.Entry(
            frame_input, textvariable=self.caminho_pdf, width=60, 
            bg=COLORS["input_bg"], fg=COLORS["fg"], insertbackground="white",
            relief="flat", font=("Segoe UI", 11)
        )
        self.entry.pack(side="left", fill="x", expand=True, ipady=8, padx=(0, 10))

        tk.Button(
            frame_input, text="Procurar...", command=self.escolher_pdf,
            bg="#3e3e42", fg="white", relief="flat", padx=10
        ).pack(side="right")

        self.botao = tk.Button(
            container, text="Processar PDF", bg=COLORS["accent"], fg="white",
            font=("Segoe UI", 11, "bold"), relief="flat", pady=10, command=self.iniciar
        )
        self.botao.pack(fill="x", pady=5)

        self.progresso = ttk.Progressbar(container, mode="indeterminate")
        self.progresso.pack(fill="x", pady=10)

        self.log = scrolledtext.ScrolledText(
            container, width=85, height=15, bg=COLORS["text_area"], 
            fg="#a6e22e", insertbackground="white", relief="flat",
            font=("Consolas", 10), padx=10, pady=10
        )
        self.log.pack(fill="both", expand=True, pady=10)

    def escrever(self, txt):
        self.log.insert(tk.END, txt + "\n")
        self.log.see(tk.END)
        self.update_idletasks()

    def escolher_pdf(self):
        arquivo = filedialog.askopenfilename(title="Selecione a fatura", filetypes=[("PDF", "*.pdf")])
        if arquivo:
            self.caminho_pdf.set(arquivo)

    def iniciar(self):
        if not os.path.isfile(self.caminho_pdf.get()):
            messagebox.showerror("Erro", "Selecione um PDF válido.")
            return

        self.log.delete("1.0", tk.END)
        self.botao.config(state="disabled", bg=COLORS["btn_disabled"])
        self.progresso.start(10)
        threading.Thread(target=self.processar, daemon=True).start()

    def processar(self):
        try:
            entrada = self.caminho_pdf.get()
            self.escrever(">>> Iniciando leitura do PDF...")
            saida, anotacoes = processar_pdf(entrada)

            azuis = sum(a["cor"] == "azul" for a in anotacoes)
            vermelhos = sum(a["cor"] == "vermelho" for a in anotacoes)
            laranjas = sum(a["cor"] == "laranja" for a in anotacoes)

            self.escrever("\n=== RESUMO DO PROCESSAMENTO ===")
            self.escrever(f"Empresa deve ao motorista : {azuis}")
            self.escrever(f"Reembolso maior           : {vermelhos}")
            self.escrever(f"Verificar manualmente      : {laranjas}")
            self.escrever(f"\nArquivo gerado em: {saida}")

            messagebox.showinfo("Concluído", "Processamento finalizado com sucesso!")
            
            # Tentar abrir arquivo
            try:
                if platform.system() == "Windows": os.startfile(saida)
            except: pass

        except Exception as e:
            self.log.insert(tk.END, f"\nERRO: {str(e)}")
        finally:
            self.after(0, self.finalizar)

    def finalizar(self):
        self.progresso.stop()
        self.botao.config(state="normal", bg=COLORS["accent"])

if __name__ == "__main__":
    app = App()
    app.mainloop()
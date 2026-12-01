"""Assistente de instalação do AutoClip / AutoClip setup assistant.

  python configurar.py             pergunta o essencial e confere o computador / asks the basics and checks the machine
  python configurar.py --verificar só confere (não pergunta nada) / checks only
"""
import argparse
import getpass
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

BASE = Path(__file__).resolve().parent
ENV = BASE / ".env"
MARCA = BASE / "marca.json"
LING = "pt"


def T(pt, en):
    return en if LING == "en" else pt


def ler_json(arq, padrao):
    return json.loads(arq.read_text(encoding="utf-8-sig")) if arq.exists() else padrao


def ler_env():
    if not ENV.exists():
        return {}
    pares = (l.split("=", 1) for l in ENV.read_text(encoding="utf-8-sig").splitlines() if "=" in l and not l.lstrip().startswith("#"))
    return {k.strip(): v.strip().strip("'\"") for k, v in pares}


def gravar_env(novos):
    """Atualiza só as chaves informadas; mantém comentários e o resto do arquivo."""
    base = ENV if ENV.exists() else BASE / ".env.example"
    linhas = base.read_text(encoding="utf-8-sig").splitlines() if base.exists() else []
    falta = dict(novos)
    for i, l in enumerate(linhas):
        k = l.split("=", 1)[0].strip()
        if "=" in l and k in falta:
            linhas[i] = f"{k}={falta.pop(k)}"
    linhas += [f"{k}={v}" for k, v in falta.items()]
    ENV.write_text("\n".join(linhas) + "\n", encoding="utf-8", newline="\n")
    if os.name != "nt":
        ENV.chmod(0o600)


def testar_gemini(chave):
    """True = aceita, False = recusada, None = não deu para saber (sem internet, limite). A chave vai só no cabeçalho."""
    req = urllib.request.Request("https://generativelanguage.googleapis.com/v1beta/models?pageSize=1",
                                 headers={"x-goog-api-key": chave})
    try:
        with urllib.request.urlopen(req, timeout=20):
            return True
    except urllib.error.HTTPError as e:
        return False if e.code in (400, 401, 403) else None
    except (OSError, ValueError):
        return None


def saida_de(cmd):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, errors="replace", timeout=30).stdout
    except (OSError, subprocess.TimeoutExpired):
        return ""


def verificar(testar_chave=True):
    """Mostra o que está pronto e o que falta. Devolve True se o essencial está certo."""
    tudo_certo = [True]

    def item(ok, nome, conserto="", essencial=True):
        marca = "OK  " if ok else ("FALTA" if essencial else "aviso")
        if LING == "en":
            marca = "OK  " if ok else ("MISSING" if essencial else "warning")
        print(f"  [{marca}] {nome}" + ("" if ok or not conserto else f"\n          -> {conserto}"))
        if essencial and not ok:
            tudo_certo[0] = False

    win, mac = os.name == "nt", sys.platform == "darwin"
    inst = lambda w, m, l: w if win else (m if mac else l)

    print(T("\nVerificando o computador...\n", "\nChecking your machine...\n"))
    item(sys.version_info >= (3, 10), f"Python {sys.version.split()[0]}",
         T("instale o Python 3.10 ou mais novo", "install Python 3.10 or newer"))
    ff = inst("winget install Gyan.FFmpeg", "brew install ffmpeg", "sudo apt install ffmpeg")
    for exe in ("ffmpeg", "ffprobe"):
        item(shutil.which(exe) is not None, exe, f"{ff}  " + T("(depois abra um terminal novo)", "(then open a new terminal)"))
    if shutil.which("ffmpeg"):
        filtros = saida_de(["ffmpeg", "-hide_banner", "-filters"])
        for f in ("drawtext", "subtitles"):
            item(re.search(rf"\s{f}\s", filtros) is not None, T(f"FFmpeg com o filtro {f}", f"FFmpeg with the {f} filter"),
                 T(f"seu FFmpeg é uma versão reduzida; instale a completa: {ff}", f"your FFmpeg build is minimal; install the full one: {ff}"))
    for modulo, pacote in (("cv2", "opencv-python-headless"), ("numpy", "numpy"), ("PIL", "pillow"), ("yt_dlp", "yt-dlp")):
        item(importlib.util.find_spec(modulo) is not None, pacote,
             T("rode o instalador ou: ", "run the installer or: ") + "pip install -r requirements.txt")
    item(any(shutil.which(x) for x in ("deno", "node")), T("Deno ou Node (o YouTube exige)", "Deno or Node (YouTube needs it)"),
         inst("winget install DenoLand.Deno", "brew install deno", "curl -fsSL https://deno.land/install.sh | sh"), essencial=False)
    for nome in ("canais.json", "marca.json"):
        try:
            ler_json(BASE / nome, None)
            item(True, nome)
        except ValueError as e:
            item(False, nome, T("erro de sintaxe: ", "syntax error: ") + str(e))
    chave = os.environ.get("GEMINI_API_KEY") or ler_env().get("GEMINI_API_KEY", "")
    sem = T("sem ela não há legendas nem títulos por IA; rode: python configurar.py",
            "without it there are no AI captions or titles; run: python configurar.py")
    if not chave:
        item(False, T("Chave do Gemini", "Gemini API key"), sem, essencial=False)
    elif testar_chave:
        r = testar_gemini(chave)
        item(r is not False, T("Chave do Gemini", "Gemini API key") + ("" if r else T(" (não consegui testar agora)", " (could not test it now)") if r is None else ""),
             T("o Google recusou a chave; gere outra em https://aistudio.google.com/apikey",
               "Google rejected the key; create another at https://aistudio.google.com/apikey"), essencial=False)
    livre = shutil.disk_usage(BASE).free / 1e9
    item(livre >= 5, T(f"{livre:.0f} GB livres", f"{livre:.0f} GB free"), T("libere pelo menos 5 GB", "free up at least 5 GB"), essencial=False)
    print()
    if tudo_certo[0]:
        print(T("Tudo pronto. Teste sem gastar nada:  python demo.py", "All set. Try it for free:  python demo.py"))
    else:
        print(T("Resolva os itens marcados com FALTA e rode de novo.", "Fix the MISSING items and run this again."))
    return tudo_certo[0]


def perguntar(texto, atual=""):
    r = input(f"{texto}" + (f" [{atual}]" if atual else "") + ": ").strip()
    return r or atual


def assistente():
    global LING
    marca = ler_json(MARCA, {})
    print("\nAutoClip\n")
    r = perguntar("Idioma / Language (pt/en)", marca.get("idioma", "pt")).lower()
    LING = "en" if r.startswith("en") else "pt"
    marca["idioma"] = LING
    print(T("\nEnter mantém o valor entre colchetes. Para apagar um valor, digite -\n",
            "\nEnter keeps the value in brackets. To clear a value, type -\n"))
    for chave, pergunta in (("arroba", T("Seu @ nas redes (aparece no vídeo)", "Your social @handle (shown on the video)")),
                            ("site", T("Seu site (opcional)", "Your website (optional)"))):
        v = perguntar(pergunta, marca.get(chave) or "")
        marca[chave] = "" if v == "-" else v.lstrip("@") if chave == "arroba" else v
    MARCA.write_text(json.dumps(marca, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")

    atual = ler_env().get("GEMINI_API_KEY", "")
    print(T("\nChave gratuita do Gemini: https://aistudio.google.com/apikey", "\nFree Gemini key: https://aistudio.google.com/apikey"))
    print(T("O texto não aparece enquanto você cola. Enter pula.", "Nothing is shown while you paste. Enter skips."))
    while True:
        ler = getpass.getpass if sys.stdin.isatty() else input  # sem terminal (script), o getpass do Windows travaria
        chave = ler(T("Chave do Gemini", "Gemini key") + (T(" [já salva]", " [saved]") if atual else "") + ": ").strip()
        if not chave:
            break
        if not re.fullmatch(r"[A-Za-z0-9._-]{20,200}", chave):
            print(T("Isso não parece uma chave. Copie de novo.", "That does not look like a key. Copy it again."))
            continue
        r = testar_gemini(chave)
        if r is False:
            print(T("O Google recusou essa chave. Tente de novo.", "Google rejected that key. Try again."))
            continue
        gravar_env({"GEMINI_API_KEY": chave})
        print(T("Chave salva em .env (fica só neste computador).", "Key saved to .env (stays on this computer).")
              + ("" if r else T(" Não consegui testar agora.", " Could not test it now.")))
        break


def main():
    global LING
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass
    ap = argparse.ArgumentParser(description="AutoClip setup")
    ap.add_argument("--verificar", "--check", action="store_true", help="só confere o computador / check only")
    ap.add_argument("--sem-rede", "--offline", action="store_true", help="não testa a chave na internet / skip the key test")
    a = ap.parse_args()
    LING = "en" if str(ler_json(MARCA, {}).get("idioma", "pt")).startswith("en") else "pt"
    if not a.verificar:
        try:
            assistente()
        except (EOFError, KeyboardInterrupt):
            print(T("\nConfiguração interrompida.", "\nSetup cancelled."))
            return 1
    return 0 if verificar(testar_chave=not a.sem_rede) else 1


if __name__ == "__main__":
    raise SystemExit(main())

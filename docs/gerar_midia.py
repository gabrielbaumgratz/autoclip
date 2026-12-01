"""Gera as imagens e os vídeos do README (pt e en) a partir da demonstração do próprio AutoClip.
Builds the README images and videos (pt and en) from AutoClip's own demo.

  python docs/gerar_midia.py
"""
import os
import shutil
import subprocess
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

RAIZ = Path(__file__).resolve().parents[1]
IMG, VID, TMP = RAIZ / "docs" / "img", RAIZ / "docs" / "video", RAIZ / "work" / "midia"
FUNDO, PAINEL, LINHA = (11, 14, 20), (21, 26, 36), (44, 52, 68)
TEXTO, FRACO, LARANJA, VERDE = (240, 242, 246), (148, 158, 176), (255, 122, 0), (94, 214, 130)
FPS = 15


def fonte(nome, tam):
    return ImageFont.truetype(str(RAIZ / "template" / f"{nome}.ttf"), tam)


def mono(tam):
    for p in (r"C:\Windows\Fonts\consola.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf", "/System/Library/Fonts/Menlo.ttc"):
        if Path(p).exists():
            return ImageFont.truetype(p, tam)
    return fonte("Archivo-SemiBold", tam)


def ffmpeg(*args):
    subprocess.run(["ffmpeg", "-v", "error", "-y", *map(str, args)], check=True)


# ---------------------------------------------------------------- textos
TEXTOS = {
    "pt": {
        "slogan": "Vídeo longo entra.\nCorte vertical sai.",
        "sub": "Cortes 9:16 com legenda e a sua marca, no seu computador.",
        "formatos": ["Webcam + jogo", "Tela cheia", "Duas pessoas", "Vídeo inteiro"],
        "fluxo": [("Entrada", "Link do YouTube,\nTwitch, Kick ou\num arquivo seu"), ("Momento", "Mapa de replays,\npico de áudio\ne Gemini (opcional)"),
                  ("Enquadramento", "Acha a webcam,\nos rostos e a ação\ndo jogo"), ("Legenda", "Sincronizada,\ntraduzida e\neditável"),
                  ("Pronto", "final.mp4, capa,\ntítulo, descrição\ne hashtags")],
        "titulo": "Como instalar",
        "passos": ["Baixe o projeto", "Rode o instalador", "Cole a chave do Gemini", "Teste sem gastar nada", "Faça o seu primeiro corte"],
        "baixar": ["Na página do projeto no GitHub:", "botão verde  Code  >  Download ZIP", "Extraia a pasta onde quiser."],
        "rodar": "Dois cliques em instalar.bat  (Linux e macOS: sh instalar.sh)",
        "chave": ["1.  Abra  aistudio.google.com/apikey", "2.  Entre com uma conta Google", "3.  Clique em Criar chave de API",
                  "4.  Cole no instalador. Ela fica só no seu PC.", "Opcional: Enter pula este passo."],
        "demo": "Cria um vídeo de teste e corta com o motor de verdade",
        "corte": "Use um vídeo seu ou que você tem permissão para usar",
        "fim": "Seu corte fica na pasta  saida/",
        "term_inst": ["> instalar.bat", "AutoClip - instalacao / setup", "  OK  Python", "  OK  FFmpeg", "  OK  Deno",
                      "  Criando o ambiente (.venv) ...", "  Instalando bibliotecas ...", "Idioma (pt/en) [pt]: pt",
                      "Seu @ nas redes: seuperfil", "Chave do Gemini: ", "  [OK  ] ffmpeg", "  [OK  ] yt-dlp", "Tudo pronto."],
        "term_demo": ["> autoclip.bat demo", "[0:00] demo gameplay: criando o vídeo de teste", "[0:08]   montando o 9:16",
                      "[0:33]   vídeo final pronto com legendas", "Pronto:", "  saida\\demo\\final.mp4"],
        "term_corte": ["> autoclip.bat \"https://www.youtube.com/watch?v=SEU_VIDEO\"", "> autoclip.bat \"C:\\Videos\\minha-live.mp4\"",
                       "> autoclip.bat \"LINK\" --inicio 600 --duracao 90"],
    },
    "en": {
        "slogan": "Long video in.\nVertical clip out.",
        "sub": "Captioned 9:16 clips with your brand, on your own computer.",
        "formatos": ["Webcam + game", "Full screen", "Two people", "Whole frame"],
        "fluxo": [("Input", "A YouTube, Twitch\nor Kick link, or\nyour own file"), ("Moment", "Replay map,\naudio peaks and\nGemini (optional)"),
                  ("Framing", "Finds the webcam,\nfaces and the\ngame action"), ("Captions", "In sync,\ntranslated and\neditable"),
                  ("Done", "final.mp4, cover,\ntitle, description\nand hashtags")],
        "titulo": "How to install",
        "passos": ["Download the project", "Run the installer", "Paste your Gemini key", "Try it for free", "Make your first clip"],
        "baixar": ["On the project's GitHub page:", "green button  Code  >  Download ZIP", "Extract the folder anywhere."],
        "rodar": "Double-click instalar.bat  (Linux and macOS: sh instalar.sh)",
        "chave": ["1.  Open  aistudio.google.com/apikey", "2.  Sign in with a Google account", "3.  Click Create API key",
                  "4.  Paste it into the installer. It stays on your PC.", "Optional: press Enter to skip."],
        "demo": "Draws a test video and clips it with the real engine",
        "corte": "Use your own video or one you have permission to use",
        "fim": "Your clip is in the  saida/  folder",
        "term_inst": ["> instalar.bat", "AutoClip - instalacao / setup", "  OK  Python", "  OK  FFmpeg", "  OK  Deno",
                      "  Creating the environment (.venv) ...", "  Installing libraries ...", "Idioma / Language (pt/en) [pt]: en",
                      "Your social @handle: yourhandle", "Gemini key: ", "  [OK  ] ffmpeg", "  [OK  ] yt-dlp", "All set."],
        "term_demo": ["> autoclip.bat demo", "[0:00] demo gameplay: creating the test video", "[0:08]   building the 9:16 video",
                      "[0:33]   final captioned video ready", "Done:", "  saida\\demo\\final.mp4"],
        "term_corte": ["> autoclip.bat \"https://www.youtube.com/watch?v=YOUR_VIDEO\"", "> autoclip.bat \"C:\\Videos\\my-stream.mp4\"",
                       "> autoclip.bat \"LINK\" --inicio 600 --duracao 90"],
    },
}


# ---------------------------------------------------------------- imagens
def rodar_demo(ling):
    subprocess.run([sys.executable, str(RAIZ / "demo.py"), "--todos", "--idioma", ling], check=True, cwd=RAIZ,
                   env=dict(os.environ, PYTHONIOENCODING="utf-8"))
    pasta = TMP / ling
    pasta.mkdir(parents=True, exist_ok=True)
    clipes = []
    for i, nome in enumerate(("demo", "demo-preencher", "demo-dupla", "demo-noticia")):
        destino = pasta / f"f{i}.mp4"
        shutil.copyfile(RAIZ / "saida" / nome / "final.mp4", destino)
        clipes.append(destino)
    return clipes


def quadro_de(video, t, destino):
    ffmpeg("-ss", t, "-i", video, "-frames:v", 1, destino)
    return Image.open(destino).convert("RGB")


def arredondar(im, raio):
    mascara = Image.new("L", im.size, 0)
    ImageDraw.Draw(mascara).rounded_rectangle([0, 0, im.width - 1, im.height - 1], raio, fill=255)
    return mascara


def colar(base, im, x, y, w, h, raio=18):
    p = im.resize((w, h), Image.LANCZOS)
    base.paste(p, (x, y), arredondar(p, raio))
    ImageDraw.Draw(base).rounded_rectangle([x, y, x + w - 1, y + h - 1], raio, outline=LINHA, width=2)


def banner(ling, quadros):
    t = TEXTOS[ling]
    im = Image.new("RGB", (1280, 640), FUNDO)
    d = ImageDraw.Draw(im)
    d.rectangle([72, 150, 72 + 96, 160], fill=LARANJA)
    d.text((72, 188), "AutoClip", font=fonte("Outfit-ExtraBold", 34), fill=LARANJA)
    d.multiline_text((72, 244), t["slogan"], font=fonte("Outfit-ExtraBold", 62), fill=TEXTO, spacing=8)
    d.text((72, 430), t["sub"], font=fonte("Archivo-SemiBold", 21), fill=FRACO)
    for i, (q, y) in enumerate(zip(quadros[:3], (152, 104, 184))):
        colar(im, q, 676 + i * 196, y, 180, 320)
    im.save(IMG / f"banner-{ling}.png", optimize=True)


def formatos(ling, quadros):
    im = Image.new("RGB", (1600, 800), FUNDO)
    d = ImageDraw.Draw(im)
    for i, (q, nome) in enumerate(zip(quadros, TEXTOS[ling]["formatos"])):
        x = 40 + i * 390
        colar(im, q, x, 36, 350, 622)
        f = fonte("Outfit-Bold", 34)
        d.text((x + (350 - d.textlength(nome, font=f)) / 2, 692), nome, font=f, fill=TEXTO)
    im.save(IMG / f"formatos-{ling}.png", optimize=True)


def fluxo(ling):
    im = Image.new("RGB", (1600, 420), FUNDO)
    d = ImageDraw.Draw(im)
    for i, (nome, corpo) in enumerate(TEXTOS[ling]["fluxo"]):
        x = 40 + i * 308
        d.rounded_rectangle([x, 70, x + 272, 350], 20, fill=PAINEL, outline=LINHA, width=2)
        d.text((x + 26, 96), str(i + 1), font=fonte("Outfit-ExtraBold", 56), fill=LARANJA)
        d.text((x + 26, 180), nome, font=fonte("Outfit-Bold", 30), fill=TEXTO)
        d.multiline_text((x + 26, 232), corpo, font=fonte("Archivo-SemiBold", 21), fill=FRACO, spacing=10)
        if i < 4:
            d.polygon([(x + 281, 198), (x + 301, 210), (x + 281, 222)], fill=LARANJA)
    im.save(IMG / f"fluxo-{ling}.png", optimize=True)


# ---------------------------------------------------------------- vídeo de instalação
class Filme:
    def __init__(self, destino):
        self.p = subprocess.Popen(["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", "1920x1080", "-r", str(FPS),
                                   "-i", "-", "-c:v", "libx264", "-preset", "slow", "-crf", "23", "-pix_fmt", "yuv420p",
                                   "-movflags", "+faststart", str(destino)], stdin=subprocess.PIPE)

    def por(self, im, segundos=0.0):
        dados = im.tobytes()
        for _ in range(max(1, round(segundos * FPS))):
            self.p.stdin.write(dados)

    def fechar(self):
        self.p.stdin.close()
        if self.p.wait():
            raise SystemExit("ffmpeg falhou")


def base_passo(t, n, legenda=""):
    im = Image.new("RGB", (1920, 1080), FUNDO)
    d = ImageDraw.Draw(im)
    d.text((120, 70), "AutoClip", font=fonte("Outfit-ExtraBold", 34), fill=LARANJA)
    for i in range(5):  # progresso dos passos
        x = 1380 + i * 86
        d.rounded_rectangle([x, 86, x + 70, 96], 5, fill=LARANJA if i <= n else LINHA)
    d.text((120, 150), f"{n + 1}", font=fonte("Outfit-ExtraBold", 92), fill=LARANJA)
    d.text((220, 166), t["passos"][n], font=fonte("Outfit-ExtraBold", 66), fill=TEXTO)
    if legenda:
        d.text((120, 960), legenda, font=fonte("Archivo-SemiBold", 34), fill=FRACO)
    return im


def lista(filme, t, n, linhas, pausa=1.1):
    im = base_passo(t, n)
    d = ImageDraw.Draw(im)
    d.rounded_rectangle([120, 320, 1800, 880], 24, fill=PAINEL, outline=LINHA, width=2)
    for i, linha in enumerate(linhas):
        d.text((190, 380 + i * 96), linha, font=fonte("Outfit-Bold", 48), fill=TEXTO)
        filme.por(im, pausa)
    filme.por(im, 1.8)


def terminal(filme, t, n, linhas, legenda):
    f = mono(34)
    im = base_passo(t, n, legenda)
    d = ImageDraw.Draw(im)
    d.rounded_rectangle([120, 300, 1800, 920], 18, fill=(6, 8, 12), outline=LINHA, width=2)
    for i in range(3):
        d.ellipse([150 + i * 34, 324, 168 + i * 34, 342], fill=LINHA)
    y = 368
    filme.por(im, 0.6)
    for linha in linhas:
        comando = linha.startswith(">")
        if comando:  # o comando é "digitado"
            for k in range(2, len(linha) + 1, 2):
                q = im.copy()
                ImageDraw.Draw(q).text((165, y), linha[:k] + "_", font=f, fill=LARANJA)
                filme.por(q)
        cor = LARANJA if comando else VERDE if ("OK" in linha or linha.startswith(("Tudo", "All", "Pronto", "Done"))) else TEXTO
        d.text((165, y), linha, font=f, fill=cor)
        y += 41
        filme.por(im, 0.5 if comando else 0.35)
    filme.por(im, 2.5)


def video_instalacao(ling, clipe):
    t = TEXTOS[ling]
    nome = f"instalar-{ling}" if ling == "pt" else "install-en"
    destino = VID / f"{nome}.mp4"
    filme = Filme(destino)
    capa = Image.new("RGB", (1920, 1080), FUNDO)
    d = ImageDraw.Draw(capa)
    d.rectangle([120, 330, 270, 344], fill=LARANJA)
    d.text((120, 390), "AutoClip", font=fonte("Outfit-ExtraBold", 60), fill=LARANJA)
    d.text((120, 480), t["titulo"], font=fonte("Outfit-ExtraBold", 120), fill=TEXTO)
    d.text((120, 660), t["sub"], font=fonte("Archivo-SemiBold", 40), fill=FRACO)
    filme.por(capa, 3)
    lista(filme, t, 0, t["baixar"])
    terminal(filme, t, 1, t["term_inst"], t["rodar"])
    lista(filme, t, 2, t["chave"])
    terminal(filme, t, 3, t["term_demo"], t["demo"])
    terminal(filme, t, 4, t["term_corte"], t["corte"])
    quadros = TMP / ling / "quadros"
    quadros.mkdir(exist_ok=True)
    ffmpeg("-i", clipe, "-t", 9, "-vf", f"fps={FPS},scale=506:900", quadros / "q%04d.png")
    for arq in sorted(quadros.glob("q*.png")):  # o resultado tocando
        im = Image.new("RGB", (1920, 1080), FUNDO)
        d = ImageDraw.Draw(im)
        d.text((120, 420), t["fim"].replace("  saida/  ", " saida/ "), font=fonte("Outfit-ExtraBold", 50), fill=TEXTO)
        d.rectangle([120, 390, 270, 400], fill=LARANJA)
        colar(im, Image.open(arq).convert("RGB"), 1300, 90, 506, 900, 28)
        filme.por(im)
    filme.fechar()
    ffmpeg("-i", destino, "-vf", "fps=8,scale=960:-1:flags=lanczos,split[a][b];[a]palettegen=max_colors=96[p];[b][p]paletteuse=dither=none",
           VID / f"{nome}.gif")


def video_formatos(ling, clipes):
    nome = "demo-pt" if ling == "pt" else "demo-en"
    entradas = sum((["-i", c] for c in clipes), [])
    filtro = "".join(f"[{i}:v]scale=360:640,pad=380:660:10:10:color=0x0B0E14[v{i}];" for i in range(4))
    ffmpeg(*entradas, "-filter_complex", filtro + "[v0][v1][v2][v3]hstack=4[v]", "-map", "[v]", "-map", "0:a", "-t", 14,
           "-c:v", "libx264", "-preset", "slow", "-crf", 24, "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "96k",
           "-movflags", "+faststart", VID / f"{nome}.mp4")
    ffmpeg("-i", VID / f"{nome}.mp4", "-t", 8, "-vf",
           "fps=10,scale=960:-1:flags=lanczos,split[a][b];[a]palettegen=max_colors=96[p];[b][p]paletteuse=dither=bayer:bayer_scale=4",
           VID / f"{nome}.gif")


def main():
    for p in (IMG, VID, TMP):
        p.mkdir(parents=True, exist_ok=True)
    for ling in ("pt", "en"):
        clipes = rodar_demo(ling)
        # um quadro com título (2 s) e três com legenda
        q = [quadro_de(c, 2, TMP / ling / f"q{i}.png") for i, c in enumerate(clipes)]
        banner(ling, q)
        formatos(ling, q)
        fluxo(ling)
        video_formatos(ling, clipes)
        video_instalacao(ling, clipes[0])
    print("pronto:", IMG, VID)


if __name__ == "__main__":
    main()

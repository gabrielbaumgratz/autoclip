"""Demonstração sem internet e sem chave / Offline demo, no API key needed.

Cria um vídeo de teste (jogo e webcam desenhados por código), passa pelo motor de verdade e entrega o corte 9:16.
Draws a synthetic game + webcam video, runs it through the real engine and outputs a 9:16 clip.

  python demo.py              formato gameplay (webcam + jogo) / gameplay layout
  python demo.py --todos      os quatro formatos / all four layouts
  python demo.py --idioma en  textos em inglês / English texts
"""
import argparse
import json
import math
import os
import shutil
import subprocess
import sys

DUR_DEMO, FPS, SW, SH = 14, 30, 1280, 720


def quadro(cv2, np, t, webcam):
    """Um quadro 16:9 inventado: pista com um carro e, se webcam=True, um 'streamer' desenhado no canto."""
    img = np.zeros((SH, SW, 3), np.uint8)
    for y in range(SH):  # céu em degradê
        k = y / SH
        img[y, :] = (int(120 - 70 * k), int(60 - 30 * k), int(40 + 30 * k))
    horizonte = 330
    cv2.circle(img, (900, horizonte - 40), 90, (60, 140, 250), -1, cv2.LINE_AA)
    for i in range(14):
        x = int((i * 130 - t * 60) % (SW + 160)) - 160
        alt = 60 + (i * 47) % 130
        cv2.rectangle(img, (x, horizonte - alt), (x + 96, horizonte), (48, 28, 30), -1)
    cv2.rectangle(img, (0, horizonte), (SW, SH), (38, 34, 40), -1)
    centro = SW // 2 + int(250 * math.sin(t * 0.9))
    cv2.fillPoly(img, [np.array([[SW // 2 - 60, horizonte], [SW // 2 + 60, horizonte], [SW - 80, SH], [80, SH]])], (66, 62, 70), cv2.LINE_AA)
    for i in range(7):
        k = ((i / 7 + t * 0.9) % 1) ** 2
        y = int(horizonte + k * (SH - horizonte))
        cv2.rectangle(img, (SW // 2 - int(2 + 9 * k), y), (SW // 2 + int(2 + 9 * k), y + int(8 + 50 * k)), (230, 230, 240), -1)
    cy = 590
    cv2.rectangle(img, (centro - 120, cy - 40), (centro + 120, cy + 45), (40, 120, 255), -1, cv2.LINE_AA)
    cv2.rectangle(img, (centro - 72, cy - 90), (centro + 72, cy - 36), (60, 150, 255), -1, cv2.LINE_AA)
    cv2.rectangle(img, (centro - 55, cy - 80), (centro + 55, cy - 44), (60, 40, 30), -1)
    for dx in (-98, 98):
        cv2.circle(img, (centro + dx, cy + 48), 30, (14, 14, 16), -1, cv2.LINE_AA)
    cv2.putText(img, f"SCORE {int(t * 735):06d}", (930, 62), cv2.FONT_HERSHEY_DUPLEX, 1.1, (255, 255, 255), 2, cv2.LINE_AA)
    if webcam:
        x0, y0, l, a = 16, 16, 340, 240
        cam = img[y0:y0 + a, x0:x0 + l]
        cam[:] = (92, 60, 44)
        bx, by = l // 2 + int(8 * math.sin(t * 2.2)), 112 + int(4 * math.sin(t * 3.1))
        cv2.ellipse(cam, (bx, a + 20), (118, 82), 0, 180, 360, (40, 150, 90), -1, cv2.LINE_AA)
        cv2.circle(cam, (bx, by), 62, (150, 185, 235), -1, cv2.LINE_AA)
        cv2.ellipse(cam, (bx, by - 22), (66, 46), 0, 180, 360, (35, 40, 60), -1, cv2.LINE_AA)
        for dx in (-22, 22):
            cv2.circle(cam, (bx + dx, by), 7, (30, 30, 40), -1, cv2.LINE_AA)
        boca = 5 + int(12 * abs(math.sin(t * 9)))
        cv2.ellipse(cam, (bx, by + 30), (18, boca), 0, 0, 360, (50, 40, 120), -1, cv2.LINE_AA)
        cv2.rectangle(img, (x0, y0), (x0 + l, y0 + a), (255, 255, 255), 2)
    return img


def criar_fonte(cv2, np, destino, webcam):
    p = subprocess.Popen(
        ["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "bgr24", "-s", f"{SW}x{SH}", "-r", str(FPS), "-i", "-",
         "-f", "lavfi", "-i", f"sine=frequency=220:beep_factor=4:duration={DUR_DEMO}", "-filter:a", "volume=0.12",
         "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(destino)],
        stdin=subprocess.PIPE)
    for i in range(DUR_DEMO * FPS):
        p.stdin.write(quadro(cv2, np, i / FPS, webcam).tobytes())
    p.stdin.close()
    if p.wait() != 0:
        raise SystemExit("FFmpeg falhou ao criar o vídeo de teste / FFmpeg failed to create the test video")


def main():
    ap = argparse.ArgumentParser(description="AutoClip demo")
    ap.add_argument("--todos", "--all", action="store_true", help="renderiza os quatro formatos / render all layouts")
    ap.add_argument("--idioma", "--lang", choices=["pt", "en"], help="idioma dos textos / text language")
    a = ap.parse_args()
    if not (shutil.which("ffmpeg") and shutil.which("ffprobe")):
        raise SystemExit("FFmpeg não encontrado. Rode: python configurar.py --verificar\n"
                         "FFmpeg not found. Run: python configurar.py --check")
    if a.idioma:
        os.environ["AUTOCLIP_IDIOMA"] = a.idioma
    try:
        import clipper as c
        import cv2
        import numpy as np
    except ImportError as e:
        raise SystemExit(f"Falta uma biblioteca / missing library ({e.name}): pip install -r requirements.txt")
    c.sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    # só na demonstração: @ e site de exemplo quando o marca.json ainda está vazio
    marca = c.marca_config()
    exemplo = {"arroba": marca["arroba"] or c.T("seuperfil", "yourhandle"), "site": marca["site"] or c.T("seusite.com.br", "yoursite.com")}
    c.marca_config = lambda: {**marca, **exemplo}

    canal = {"nome": c.T("Seu Canal", "Your Channel"), "cor": "#ff7a00", "fundo": "#0B0E14", "camera_pos": "top-left"}
    titulo = c.T("Seu corte pronto em minutos", "Your clip ready in minutes")
    frases = c.T(["este é um vídeo", "de demonstração", "a legenda acompanha", "o tempo certo", "a webcam fica", "em cima",
                  "o jogo embaixo", "tudo em 9 por 16", "pronto para postar"],
                 ["this is a", "demo video", "captions follow", "the timing", "the webcam sits", "on top",
                  "the game below", "all in 9 by 16", "ready to post"])
    blocos = [{"ini": round(0.4 + i * 1.45, 2), "fim": round(0.4 + i * 1.45 + 1.3, 2), "texto": f} for i, f in enumerate(frases)]

    c.OUT.mkdir(exist_ok=True)
    work = c.BASE / "work"
    work.mkdir(exist_ok=True)
    webcam = [16 / SW, 16 / SH, 340 / SW, 240 / SH]
    formatos = ["gameplay"] + (["preencher", "dupla", "noticia"] if a.todos else [])
    prontos = []
    for nome in formatos:
        cid = "demo" if nome == "gameplay" else f"demo-{nome}"
        pasta = c.OUT / cid
        pasta.mkdir(parents=True, exist_ok=True)
        src = work / f"fonte-{cid}.mp4"
        c.log(f"demo {nome}: criando o vídeo de teste / creating the test video")
        criar_fonte(cv2, np, src, webcam=nome in ("gameplay", "dupla"))
        for velho in work.glob(f"rastro-*-fonte-{cid}*.json"):
            velho.unlink()
        if nome == "gameplay":
            layout = c._layout_webcam(webcam, None, SW, SH)
        elif nome == "dupla":
            layout = {"modo": "dupla", "fundo_tipo": "solido", "pessoas": [webcam, [0.25, 0.4, 0.5, 0.6]]}
        elif nome == "preencher":
            layout = {"modo": "preencher", "fundo_tipo": "preencher", "seguir_acao": True}
        else:
            layout = {"modo": "noticia", "fundo_tipo": "desfocado", "seguir_acao": False}
        layout["titulos"] = [c.titulo_gancho(titulo, layout)]
        (pasta / "legendas.json").write_text(json.dumps(blocos, ensure_ascii=False, indent=1), encoding="utf-8")
        meta = {"id": cid, "canal": canal["nome"], "cor": canal["cor"], "titulo": titulo, "layout": layout,
                "origem": "demo", "inicio_s": 0, "fonte_s": DUR_DEMO}
        (pasta / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
        c.log("  montando o 9:16 / building the 9:16 video")
        c.renderizar(src, canal, work, pasta / "base.mp4", modo=layout["modo"], layout=layout)
        c.queimar_legenda(pasta)
        c.gerar_capa(pasta, titulo, canal["cor"])
        prontos.append(pasta / "final.mp4")

    print("\nPronto / Done:")
    for p in prontos:
        print(f"  {p}")
    return 0


if __name__ == "__main__":
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    raise SystemExit(main())

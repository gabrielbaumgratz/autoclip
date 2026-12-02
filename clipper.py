"""AutoClip: transforma vídeos longos e lives em cortes verticais (9:16) prontos para postar.
Turns long videos and live streams into ready-to-post vertical (9:16) clips.

- Acha o melhor momento (mapa de replays, picos de áudio e, opcionalmente, Gemini).
- Enquadra sozinho: webcam + jogo, pessoa falando, duas pessoas ou tela inteira.
- Legendas sincronizadas e editáveis, título, descrição e hashtags.
- Sua marca no vídeo (marca.json): nome, @, site e logo.

Uso / Usage:
  python clipper.py URL [--canal "Nome"] [--modo gameplay|noticia] [--cam-pos top-left]
  python clipper.py --auto
  python clipper.py --live "Nome" --live-link URL
  python clipper.py --legenda saida/<id>
  python clipper.py --rerender saida/<id>
  python clipper.py --help
"""
import sys
import argparse
import base64
import json
import unicodedata
import os
import re
import subprocess
import random
import shutil
import time
import urllib.request
from pathlib import Path

import cv2
import numpy as np

BASE = Path(__file__).resolve().parent
OUT = BASE / "saida"
FILA = OUT / "fila.json"
W, H = 1080, 1920

# Proporções Modo Gameplay:
CAM_H = 460
BAR_H = 110
GAME_Y = CAM_H + BAR_H
GAME_H = H - GAME_Y

DUR, DUR_MIN = 75, 62  # TikTok e Shorts só pagam acima de 60 segundos
DUR_MAX_EVENTO = 480   # acontecimento automático até 8 min (acima de 4 min sai em Parte 1 e Parte 2); à mão vai até 30 min
DUR_SEM_DIVIDIR = 240  # até 4 min sai num vídeo só; acima de 4 min divide em partes
DUR_PARTE = 240        # tamanho-alvo de cada parte (entre 4 e 8 min sai em Parte 1/2 e Parte 2/2)
SOBRA_PARTE = 2.5      # a parte seguinte repete os últimos segundos da anterior (quem chega entende)
FPS_TRACK = 5

CANTOS_CAMERA = {
    "top-left": [0.01, 0.02, 0.27, 0.34],
    "top-right": [0.72, 0.02, 0.27, 0.34],
    "bottom-left": [0.01, 0.63, 0.27, 0.35],
    "bottom-right": [0.72, 0.63, 0.27, 0.35],
}


def env(nome):
    if nome in os.environ:
        return os.environ[nome]
    p = BASE / ".env"
    if p.exists():
        for linha in p.read_text(encoding="utf-8-sig", errors="ignore").splitlines():
            k, _, v = linha.partition("=")
            if k.strip() == nome:
                return v.strip().strip("'\"")
    return ""


MARCA_PADRAO = {"idioma": "pt", "arroba": "", "site": "", "chamada_criador": None, "chamada_seguir": None,
                "logo": "template/logo.png", "simbolo": "template/simbolo.png"}


def marca_config():
    """marca.json por cima do padrão. Arquivo ausente = vídeo sem marca própria; arquivo quebrado = erro claro."""
    arq = BASE / "marca.json"
    dados = {}
    if arq.exists():
        try:
            dados = json.loads(arq.read_text(encoding="utf-8-sig"))
        except ValueError as e:
            raise SystemExit(f"marca.json com erro de sintaxe / syntax error: {e}")
    return {**MARCA_PADRAO, **dados}


def idioma_saida():
    """Idioma dos textos e legendas gerados: "pt" (padrão) ou "en"."""
    v = str(os.environ.get("AUTOCLIP_IDIOMA") or marca_config().get("idioma") or "pt").lower()
    return "en" if v.startswith("en") else "pt"


def T(pt, en):
    return en if idioma_saida() == "en" else pt


def arquivo_marca(chave):
    """Caminho do logo/símbolo configurado, ou None se o arquivo não existe (o vídeo sai sem ele)."""
    valor = str(marca_config().get(chave) or "")
    p = BASE / valor
    return p if valor and p.is_file() else None


_gem_i = [0]


def chaves_gemini():
    return [k for k in (env("GEMINI_API_KEY"), env("GEMINI_API_KEY_2")) if k]


def gemini_open(req, timeout):
    """urlopen para o Gemini com até duas chaves: reveza entre elas e, se uma estourar o limite (429) ou o servidor
    estiver cheio (500/503), tenta a outra na hora."""
    chaves = chaves_gemini() or [""]
    ini = _gem_i[0] % len(chaves)
    _gem_i[0] += 1
    ultimo = None
    for j in range(len(chaves)):
        req.add_header("x-goog-api-key", chaves[(ini + j) % len(chaves)])
        try:
            return urllib.request.urlopen(req, timeout=timeout)
        except urllib.error.HTTPError as e:
            ultimo = e
            if e.code not in (429, 500, 503) or len(chaves) == 1:
                raise
    raise ultimo


def run(cmd, **kw):
    return subprocess.run(cmd, check=True, cwd=BASE, **kw)


def _comando_ytdlp():
    import importlib.util
    return [sys.executable, "-m", "yt_dlp"] if importlib.util.find_spec("yt_dlp") else ["yt-dlp"]


YTDLP = _comando_ytdlp()


def ytdlp(*args, timeout=None):
    env_ = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1")  # no Windows o yt-dlp responderia na codificação do console
    return run([*YTDLP, "--no-update", "--no-warnings", "--encoding", "utf-8", *args], capture_output=True, text=True, encoding="utf-8", errors="replace", env=env_, timeout=timeout).stdout


_INICIO = time.time()
RENDERS = max(1, int(os.environ.get("CLIPPER_RENDERS", "2")))  # renders ao mesmo tempo no PC (vários vigias dividem); a placa codifica, a CPU faz os filtros
_minhas_travas = __import__("threading").local()


def pid_vivo(pid):
    """O processo ainda existe? (no Windows, os.kill(pid, 0) MATA o processo; por isso a consulta é pela API)."""
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if os.name == "nt":
        import ctypes
        k = ctypes.windll.kernel32
        h = k.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return False
        codigo = ctypes.c_ulong()
        ok = k.GetExitCodeProcess(h, ctypes.byref(codigo))
        k.CloseHandle(h)
        return bool(ok) and codigo.value == 259  # STILL_ACTIVE
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


class trava:
    """Trava entre processos e threads: `with trava("render"):`. Uma pasta work/trava-<nome>-<k> por vaga, com o pid dentro;
    vaga de processo que morreu é liberada. Quem já segura a trava pode entrar de novo (render dentro de render)."""

    def __init__(self, nome, vagas=1):
        self.nome, self.vagas, self.pasta = nome, vagas, None

    def __enter__(self):
        donas = getattr(_minhas_travas, "nomes", None)
        if donas is None:
            donas = _minhas_travas.nomes = {}
        if donas.get(self.nome):
            donas[self.nome] += 1
            self.k = _minhas_travas.vaga.get(self.nome, 0)
            return self
        work = BASE / "work"
        work.mkdir(exist_ok=True)
        avisou = False
        while True:
            for k in range(self.vagas):
                d = work / f"trava-{self.nome}-{k}"
                try:
                    d.mkdir()
                except FileExistsError:
                    try:
                        if not pid_vivo((d / "pid").read_text().strip()):
                            shutil.rmtree(d, ignore_errors=True)
                    except OSError:
                        if time.time() - d.stat().st_mtime > 60:
                            shutil.rmtree(d, ignore_errors=True)
                    continue
                (d / "pid").write_text(str(os.getpid()))
                self.pasta, self.k = d, k
                donas[self.nome] = 1
                if not hasattr(_minhas_travas, "vaga"):
                    _minhas_travas.vaga = {}
                _minhas_travas.vaga[self.nome] = k
                return self
            if not avisou and self.nome == "render":
                log("  esperando a vez de renderizar (outro corte está usando o PC)")
                avisou = True
            time.sleep(2)

    def __exit__(self, *a):
        donas = _minhas_travas.nomes
        donas[self.nome] -= 1
        if donas[self.nome] == 0 and self.pasta is not None:
            shutil.rmtree(self.pasta, ignore_errors=True)
            self.pasta = None
        return False


def log(msg):
    """Mensagem com o tempo desde o início ([m:ss]): mostra onde a rodada gasta tempo."""
    t = int(time.time() - _INICIO)
    print(f"[{t // 60}:{t % 60:02d}] " + str(msg).encode(sys.stdout.encoding or "utf-8", "replace").decode(sys.stdout.encoding or "utf-8"), flush=True)


# ---------------------------------------------------------------- 1. achar o momento

def candidatos_audio(url, dur, n=5):
    """Sem heatmap: os n maiores picos de volume (reacoes), afastados entre si. O primeiro e o mais forte."""
    work = BASE / "work"
    work.mkdir(exist_ok=True)
    audio = work / "audio.m4a"

    def rms_de(arq):
        p = subprocess.Popen(["ffmpeg", "-v", "error", "-i", str(arq), "-ac", "1", "-ar", "4000", "-f", "s16le", "-"], stdout=subprocess.PIPE)
        r = []
        while chunk := p.stdout.read(8000):
            a = np.frombuffer(chunk, np.int16).astype(np.float32)
            r.append(float(np.sqrt((a * a).mean())) if a.size else 0.0)
        p.wait()
        return r

    if dur <= 5400:
        run([*YTDLP, "--no-update", "-q", "-N", "8", "-f", "ba/audio_only/worst", "-o", str(audio), "--force-overwrites", url])
        rms = rms_de(audio)
        audio.unlink(missing_ok=True)
    else:
        # live/maratona de horas: baixar o áudio todo pesaria GBs. Amostra 8 janelas de 10 min espalhadas pelo vídeo.
        rms = [0.0] * (int(dur) + 1)
        janela, k = 300, 6  # 6 janelas de 5 min espalhadas, 3 baixando ao mesmo tempo (antes: 8 de 10 min, uma por vez)

        def baixar(i):
            ini = int(300 + (dur - 300 - janela) * (i + 0.5) / k)
            arq = work / f"audio-{i}.m4a"
            arq.unlink(missing_ok=True)
            try:
                run([*YTDLP, "--no-update", "-q", "-N", "4", "-f", "ba/audio_only/worst", "--download-sections", f"*{ini}-{ini + janela}",
                     "-o", str(arq), "--force-overwrites", url], timeout=300)
                return ini, rms_de(arq)
            except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
                return ini, []
            finally:
                arq.unlink(missing_ok=True)

        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=3) as ex:
            for ini, valores in ex.map(baixar, range(k)):
                for j, v in enumerate(valores):
                    if ini + j < len(rms):
                        rms[ini + j] = v
        log(f"  vídeo de {int(dur) // 60} min: analisei {k} janelas de {janela // 60} min")
    rms = np.convolve(np.array(rms), np.ones(3) / 3, "same")
    rms[:60] = 0
    candidatos_audio.ultimo = rms.copy()  # para medir quanto o acontecimento dura (duracao_evento)
    quieto = rms.copy()
    saida = []
    for _ in range(n):
        pico = int(np.argmax(rms))
        if rms[pico] <= 0:
            break
        ini = max(0, min(pico - int(DUR * 0.6), int(dur) - DUR))
        # Comeca numa pausa de fala: o segundo mais quieto perto do inicio evita cortar no meio da frase.
        x, y = max(60, ini - 5), min(len(quieto) - 1, ini + 3)
        if x < y:
            ini = int(x + np.argmin(quieto[x:y + 1]))
        saida.append(max(0, min(ini, int(dur) - DUR)))
        rms[max(0, pico - DUR):pico + DUR] = 0
    return saida


def duracao_evento(ini, dur_video, heat=None, rms=None):
    """Quanto dura o acontecimento que começa em `ini` (segundos), de DUR até DUR_MAX_EVENTO.
    Com heatmap do YouTube: enquanto o trecho continua sendo mais repetido que o normal do vídeo.
    Sem heatmap (live): enquanto o áudio continua agitado (gritaria, risada, explosão), tolerando pausas curtas."""
    ini = int(ini)
    fim_max = int(min(dur_video, ini + DUR_MAX_EVENTO))
    if heat:
        arr = np.zeros(int(dur_video) + 1)
        for h in heat:
            arr[int(h["start_time"]):int(h["end_time"]) + 1] = h["value"]
        sinal, janela, folga = arr, 20, 0
    elif rms is not None and len(rms):
        sinal = np.convolve(np.asarray(rms, float), np.ones(20) / 20, "same")
        janela, folga = 20, 15
    else:
        return DUR
    if fim_max - ini <= DUR:
        return max(30, fim_max - ini)
    base = float(np.median(sinal[sinal > 0])) if (sinal > 0).any() else 0.0
    pico = float(np.mean(sinal[ini:ini + DUR])) if len(sinal) > ini + DUR else base
    if pico <= base:
        return DUR
    corte = base + 0.45 * (pico - base)                      # continua o acontecimento enquanto passa disto
    fim, quieto = ini + DUR, 0
    while fim + janela <= fim_max:
        nivel = float(np.mean(sinal[fim:fim + janela]))
        if nivel >= corte:
            quieto = 0
        else:
            quieto += janela
            if quieto > folga:
                break
        fim += janela
    fim -= quieto
    return int(max(DUR, min(fim - ini, DUR_MAX_EVENTO)))


def pontos_de_divisao(blocos, inicio, fim, src=None):
    """Onde dividir um trecho longo em partes de ~DUR_PARTE s: na maior pausa de fala (ou menor volume) perto do ponto ideal."""
    total = fim - inicio
    n = max(2, int(np.ceil(total / DUR_PARTE)))
    rms = rms_por_segundo(src) if (src and not blocos) else []
    pontos = [inicio]
    for k in range(1, n):
        alvo = inicio + total * k / n
        pausas = [((b2["ini"] + b1["fim"]) / 2, b2["ini"] - b1["fim"]) for b1, b2 in zip(blocos, blocos[1:])
                  if abs((b1["fim"] + b2["ini"]) / 2 - alvo) <= 12]
        if pausas:
            pontos.append(round(max(pausas, key=lambda x: x[1])[0], 2))
        elif rms:
            a_i, b_i = max(int(inicio) + 5, int(alvo) - 12), min(len(rms) - 1, int(fim) - 5, int(alvo) + 12)
            pontos.append(float(a_i + int(np.argmin(rms[a_i:b_i + 1]))) if a_i < b_i else round(alvo, 2))
        else:
            pontos.append(round(alvo, 2))
    pontos.append(fim)
    return pontos


def candidatos_heatmap(heat, dur, n=5):
    """Os n trechos de DUR segundos com mais repeticoes no YouTube, sem sobreposicao."""
    arr = np.zeros(int(dur) + 1)
    for h in heat:
        arr[int(h["start_time"]):int(h["end_time"]) + 1] = h["value"]
    soma = np.convolve(arr, np.ones(DUR), "valid")
    soma[:60] = 0
    saida = []
    for _ in range(n):
        i = int(np.argmax(soma))
        if soma[i] <= 0:
            break
        saida.append(i)
        soma[max(0, i - DUR):i + DUR] = 0
    return saida


def quadros_remotos(url, tempos):
    """Um quadro (JPEG pequeno) do vídeo online em cada tempo: baixa só 1 segundo em 480p de cada ponto."""
    work = BASE / "work"
    saida = []
    for i, t in enumerate(tempos):
        arq = work / f"quadro-{i}.mp4"
        arq.unlink(missing_ok=True)
        try:
            run([*YTDLP, "--no-update", "-q", "--no-warnings", "-f", "bv*[height<=480]/b[height<=480]/bv*/b",
                 "--download-sections", f"*{int(t)}-{int(t) + 1}", "-o", str(arq), url], timeout=90)
            r_ = subprocess.run(["ffmpeg", "-v", "error", "-i", str(arq), "-frames:v", "1", "-vf", "scale=480:-2",
                                 "-f", "image2pipe", "-vcodec", "mjpeg", "-q:v", "6", "-"], capture_output=True, timeout=30)
            saida.append(r_.stdout or None)
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired, OSError):
            saida.append(None)
        finally:
            arq.unlink(missing_ok=True)
    return saida


def escolher_com_gemini(url, candidatos, titulo, canal):
    """Pede ao Gemini para escolher o melhor trecho pelo conteudo da fala (so YouTube, onde a legenda e gratis).
    Devolve o novo inicio ou None (sem chave, sem legenda ou resposta ruim: o chamador usa o candidato 1)."""
    chave = env("GEMINI_API_KEY")
    if not chave or len(candidatos) < 2:
        return None
    work = BASE / "work"
    work.mkdir(exist_ok=True)
    palavras = extrair_legendas_youtube(url, 0, 10 ** 7, work) if "youtu" in url else []
    quadros = quadros_remotos(url, [c + DUR / 2 for c in candidatos])
    if not palavras and not any(quadros):
        return None
    blocos = []
    for i, c in enumerate(candidatos):
        txt = " ".join(p["word"] for p in palavras if c - 10 <= p["start"] <= c + DUR + 10)
        blocos.append(f"[{i}] comeca em {c}s ({'tem imagem anexada' if quadros[i] else 'sem imagem'}): {txt[:1800] or '(sem legenda disponível)'}")
    prompt = (
        f"Voce escolhe o melhor trecho para um corte vertical de {DUR}s (TikTok/Shorts) de {canal}.\n"
        f"Titulo do video: {titulo}\n\nCandidatos (fala de cada trecho):\n" + "\n\n".join(blocos) + "\n\n"
        "As imagens anexadas sao um quadro do meio de cada candidato, na mesma ordem dos que dizem 'tem imagem anexada'.\n"
        "Criterios: abre com gancho nos 3 primeiros segundos, tem um momento marcante (revelacao, humor, polemica, emocao, "
        "reacao forte ou expressao do streamer, acontecimento inesperado no jogo), faz sentido sem contexto, termina em ideia "
        "completa e a imagem e boa (streamer visivel, jogo em acao, nada de tela de carregamento, menu ou tela preta). "
        "Se nenhum for bom, escolha o menos ruim.\n"
        'Responda APENAS JSON: {"escolha": numero do candidato, "inicio": segundo exato onde a primeira frase comeca '
        '(entre o inicio do candidato menos 10 e mais 10), "motivo": "uma frase"}'
    )
    partes = [{"text": prompt}] + [{"inline_data": {"mime_type": "image/jpeg", "data": base64.b64encode(q).decode()}} for q in quadros if q]
    corpo = json.dumps({"contents": [{"parts": partes}],
                        "generationConfig": {"temperature": 0.2, "responseMimeType": "application/json"}}).encode()
    for modelo in ("gemini-3.5-flash-lite", "gemini-flash-lite-latest", "gemini-3.6-flash"):
        req = urllib.request.Request(
            f"https://generativelanguage.googleapis.com/v1beta/models/{modelo}:generateContent", data=corpo,
            headers={"Content-Type": "application/json", "x-goog-api-key": chave})
        try:
            with gemini_open(req, timeout=40) as r:
                res = json.loads(json.loads(r.read())["candidates"][0]["content"]["parts"][0]["text"])
            i = int(res["escolha"])
            ini = int(res["inicio"])
            if 0 <= i < len(candidatos) and abs(ini - candidatos[i]) <= 10:
                log(f"  Gemini escolheu o candidato {i}: {res.get('motivo', '')}")
                return max(0, ini)
        except Exception:
            continue
    return None


# ---------------------------------------------------------------- 2. detecção de câmera inteligente

def detectar_camera_canto(video_path, preferido=None):
    """Analisa os 4 cantos do vídeo por micro-movimento humano e tons de pele para achar a webcam."""
    cap = cv2.VideoCapture(str(video_path))
    ret, prev = cap.read()
    if not ret:
        cap.release()
        return preferido or "top-right"

    h, w = prev.shape[:2]
    scores = {}

    for nome, (cx, cy, cw, ch) in CANTOS_CAMERA.items():
        rx0, ry0 = int(cx * w), int(cy * h)
        rcw, rch = int(cw * w), int(ch * h)
        canto_prev = prev[ry0:ry0+rch, rx0:rx0+rcw]

        movimento = []
        pele_pixels = []

        # Amostra 15 quadros para performance instantânea
        for _ in range(15):
            ret, frame = cap.read()
            if not ret:
                break
            canto = frame[ry0:ry0+rch, rx0:rx0+rcw]
            diff = cv2.absdiff(canto, canto_prev).mean()
            movimento.append(diff)

            hsv = cv2.cvtColor(canto, cv2.COLOR_BGR2HSV)
            mask = cv2.inRange(hsv, np.array([0, 30, 60]), np.array([25, 200, 255]))
            pele_pixels.append((mask > 0).mean())
            canto_prev = canto

        mov = float(np.mean(movimento)) if movimento else 0.0
        pele = float(np.mean(pele_pixels)) if pele_pixels else 0.0
        peso_pref = 1.25 if preferido == nome else 1.0
        scores[nome] = (mov * 2.0 + pele * 10.0) * peso_pref
        cap.set(cv2.CAP_PROP_POS_FRAMES, 0)

    cap.release()
    melhor = max(scores.items(), key=lambda x: x[1])
    log(f"  detecção de webcam: {melhor[0]} (score: {melhor[1]:.2f})")
    return melhor[0]


def canto_mais_proximo(rect):
    cx, cy = rect[0] + rect[2] / 2, rect[1] + rect[3] / 2
    return min(CANTOS_CAMERA, key=lambda n: (CANTOS_CAMERA[n][0] + CANTOS_CAMERA[n][2] / 2 - cx) ** 2 + (CANTOS_CAMERA[n][1] + CANTOS_CAMERA[n][3] / 2 - cy) ** 2)


def detectar_webcam(src, preferido=None):
    """Acha a webcam em qualquer lugar do quadro. Primeiro pela análise local (rosto parado + bordas da janela);
    se ela não decidir, pede ao Gemini para olhar alguns quadros; sem resposta, cai na análise dos 4 cantos.
    Devolve (canto_mais_próximo, [x, y, l, a] em fração do quadro, achou: True/False/None)."""
    try:
        cena = analisar_cena(src)
        if cena.get("tipo") == "webcam" and cena.get("caixa"):
            return canto_mais_proximo(cena["caixa"]), cena["caixa"], True
        if cena.get("tipo") == "rosto":
            return preferido if preferido in CANTOS_CAMERA else "top-left", list(CANTOS_CAMERA.get(preferido, CANTOS_CAMERA["top-left"])), False
    except Exception as e:  # noqa: BLE001
        log(f"  análise local da cena falhou ({e}); perguntando ao Gemini")
    try:
        dur = sonda(src)[2]
        imgs = []
        for frac in (0.25, 0.6):
            r = run(["ffmpeg", "-v", "error", "-ss", f"{dur * frac:.1f}", "-i", str(src), "-frames:v", "1", "-vf", "scale=960:-1",
                     "-f", "image2pipe", "-vcodec", "mjpeg", "-q:v", "5", "-"], capture_output=True).stdout
            if r:
                imgs.append(r)
        res = gemini_json(
            "Nestas imagens de uma live de games, onde está a janela da webcam do streamer (a caixa pequena com a pessoa filmada, "
            "sem incluir o jogo) e onde está o rosto dele dentro dela? Responda APENAS JSON: "
            "{\"webcam\": [ymin, xmin, ymax, xmax], \"rosto\": [ymin, xmin, ymax, xmax]} com valores de 0 a 1000 na mesma posição "
            "nas imagens, ou {\"webcam\": null, \"rosto\": null} se não há webcam.", imagens=imgs) if imgs else None
        if isinstance(res, list):  # às vezes responde uma caixa por imagem: usa a primeira que achou
            res = next((r for r in res if isinstance(r, dict) and r.get("webcam")), None)
        box = res.get("webcam") if isinstance(res, dict) else None
        if isinstance(res, dict) and "webcam" in res and box is None:
            canto = detectar_camera_canto(src, preferido=preferido)
            return canto, list(CANTOS_CAMERA[canto]), False  # o Gemini viu o vídeo e não há webcam
        if isinstance(box, list) and len(box) == 4 and all(isinstance(v, (int, float)) for v in box):
            y0, x0, y1, x1 = (min(max(v, 0), 1000) / 1000 for v in box)
            if x1 - x0 > 0.06 and y1 - y0 > 0.06 and (x1 - x0) < 0.6 and (y1 - y0) < 0.6:
                rect = [round(x0, 4), round(y0, 4), round(x1 - x0, 4), round(y1 - y0, 4)]
                cx, cy = x0 + (x1 - x0) / 2, y0 + (y1 - y0) / 2
                rosto = res.get("rosto") if isinstance(res, dict) else None
                if isinstance(rosto, list) and len(rosto) == 4 and all(isinstance(v, (int, float)) for v in rosto):
                    # recorte na proporção do painel (1080x460) com a largura da webcam, centrado no rosto: a cabeça fica no meio
                    fy = (min(max(rosto[0], 0), 1000) + min(max(rosto[2], 0), 1000)) / 2000
                    fx = (min(max(rosto[1], 0), 1000) + min(max(rosto[3], 0), 1000)) / 2000
                    if y0 <= fy <= y1 and x0 <= fx <= x1:
                        sw_, sh_ = sonda(src)[:2]
                        hf = rect[2] * sw_ / sh_ * (460 / 1080)
                        if hf < rect[3]:
                            ny = min(max(fy - hf / 2, y0), y1 - hf)
                            rect = [rect[0], round(ny, 4), rect[2], round(hf, 4)]
                canto = min(CANTOS_CAMERA, key=lambda n: (CANTOS_CAMERA[n][0] + CANTOS_CAMERA[n][2] / 2 - cx) ** 2 + (CANTOS_CAMERA[n][1] + CANTOS_CAMERA[n][3] / 2 - cy) ** 2)
                log(f"  webcam achada pelo Gemini: x={rect[0]:.2f} y={rect[1]:.2f} l={rect[2]:.2f} a={rect[3]:.2f} (canto mais próximo: {canto})")
                return canto, rect, True
    except Exception as e:
        log(f"  Gemini não achou a webcam ({e}); usando os cantos")
    canto = detectar_camera_canto(src, preferido=preferido)
    return canto, list(CANTOS_CAMERA[canto]), None  # None = não deu para saber (sem resposta do Gemini)


def webcams_no_tempo(src):
    """Olha 4 momentos do trecho. Se a webcam muda de lugar (ou some), devolve [(tempo, retângulo ou None)];
    se fica sempre no mesmo lugar, devolve []."""
    try:
        dur = sonda(src)[2]
        tempos = [dur * f for f in (0.1, 0.37, 0.63, 0.9)]
        imgs = []
        for t in tempos:
            r_ = run(["ffmpeg", "-v", "error", "-ss", f"{t:.1f}", "-i", str(src), "-frames:v", "1", "-vf", "scale=768:-1",
                      "-f", "image2pipe", "-vcodec", "mjpeg", "-q:v", "5", "-"], capture_output=True).stdout
            imgs.append(r_)
        res = gemini_json(
            "São 4 quadros de uma live, em ordem. Para CADA quadro diga onde está a janela da webcam do streamer "
            "(sem o jogo). Responda APENAS JSON: {\"quadros\": [[ymin, xmin, ymax, xmax] ou null, ...]} com 4 itens, valores 0 a 1000.",
            imagens=imgs)
        lista = res.get("quadros") if isinstance(res, dict) else None
        if not isinstance(lista, list) or len(lista) != 4:
            return []
        rects = []
        for b in lista:
            if isinstance(b, list) and len(b) == 4 and all(isinstance(v, (int, float)) for v in b):
                y0, x0, y1, x1 = (min(max(v, 0), 1000) / 1000 for v in b)
                rects.append([round(x0, 4), round(y0, 4), round(x1 - x0, 4), round(y1 - y0, 4)] if x1 - x0 > 0.05 and y1 - y0 > 0.05 else None)
            else:
                rects.append(None)
        centro = lambda r_: (r_[0] + r_[2] / 2, r_[1] + r_[3] / 2) if r_ else None
        mudou = any((a is None) != (b is None) or (a and b and abs(centro(a)[0] - centro(b)[0]) + abs(centro(a)[1] - centro(b)[1]) > 0.15)
                    for a, b in zip(rects, rects[1:]))
        if not mudou:
            return []
        log("  a webcam muda de lugar durante o trecho: enquadramento acompanha")
        return [((tempos[i - 1] + tempos[i]) / 2 if i else 0.0, r_) for i, r_ in enumerate(rects)]
    except Exception as e:
        log(f"  não deu para ver a webcam ao longo do tempo ({e})")
        return []


def cam_do_corte(src, meta_id, preferido=None):
    """Webcam do corte (canto + retângulo), guardada em cache em work/cam-<id>.json."""
    arq = BASE / "work" / f"cam-{meta_id}.json"
    if arq.exists() and arq.stat().st_mtime > src.stat().st_mtime:
        try:
            d = json.loads(arq.read_text())
            if d.get("pos") in CANTOS_CAMERA and len(d.get("rect", [])) == 4:
                return d["pos"], d["rect"]
        except (OSError, ValueError):
            pass
    pos, rect, achou = detectar_webcam(src, preferido)
    arq.write_text(json.dumps({"pos": pos, "rect": rect, "achou": achou}))
    return pos, rect


def tem_webcam(src, meta_id):
    """True/False se o Gemini achou ou não uma webcam; None se não deu para saber."""
    arq = BASE / "work" / f"cam-{meta_id}.json"
    try:
        return json.loads(arq.read_text()).get("achou")
    except (OSError, ValueError):
        return None


# ---------------------------------------------------------------- 3. transcrição e legendas

def extrair_legendas_youtube(url, ini, dur, work, idioma="pt"):
    """Baixa legendas automáticas do YouTube com timestamps exatos de palavras."""
    if not url or "youtu" not in url:
        return []  # sem link do YouTube (Twitch, Kick, gravação da live): a fala é transcrita pelo áudio
    sub_base = work / "yt_sub"
    variantes = ("en", "en-US", "en-orig") if idioma == "en" else ("pt", "pt-BR", "pt-orig")
    extensoes = [f".{v}.json3" for v in variantes]
    for ext in extensoes:
        (work / f"yt_sub{ext}").unlink(missing_ok=True)
    try:
        run([
            *YTDLP, "--no-update", "--skip-download", "--write-auto-sub",
            "--sub-lang", ",".join(variantes), "--sub-format", "json3",
            "-o", str(sub_base), url
        ])
    except Exception:
        return []

    sub_file = None
    for ext in extensoes:
        p = work / f"yt_sub{ext}"
        if p.exists():
            sub_file = p
            break
    if not sub_file:
        return []

    try:
        data = json.loads(sub_file.read_text(encoding="utf-8"))
    except Exception:
        return []

    fim = ini + dur
    palavras = []
    for ev in data.get("events", []):
        t0 = ev.get("tStartMs", 0) / 1000.0
        for seg in ev.get("segs", []):
            txt = seg.get("utf8", "").strip()
            if not txt or txt == "\n":
                continue
            w_t0 = t0 + (seg.get("tOffsetMs", 0) / 1000.0)
            if ini <= w_t0 <= fim:
                palavras.append({
                    "word": txt,
                    "start": round(max(0.0, w_t0 - ini), 2),
                    "end": round(max(0.0, w_t0 - ini + 0.35), 2)
                })
    return palavras


def duracao_audio(audio):
    try:
        out = run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(audio)], capture_output=True, text=True).stdout
        return float(out.strip())
    except (ValueError, subprocess.CalledProcessError):
        return 0.0


def sincronizar_voz(palavras, audio):
    """Os tempos do Gemini costumam vir deslocados. Procura o deslocamento (-4 a +4 s) que mais encaixa as palavras
    onde há voz de verdade (energia do áudio) e aplica. Devolve (palavras, deslocamento)."""
    if len(palavras) < 4:
        return palavras, 0.0
    try:
        raw = run(["ffmpeg", "-v", "error", "-i", str(audio), "-ac", "1", "-ar", "8000", "-f", "s16le", "-"], capture_output=True).stdout
        x = np.frombuffer(raw, np.int16).astype(np.float32)
        passo = 400  # 50 ms
        n = len(x) // passo
        if n < 40:
            return palavras, 0.0
        e = np.sqrt((x[: n * passo].reshape(n, passo) ** 2).mean(axis=1))
        voz = (e > max(np.percentile(e, 55), 1.0)).astype(np.float32)
        ini = np.array([float(p["start"]) for p in palavras])
        fim = np.array([float(p["end"]) for p in palavras])
        def cobertura(d):
            ok = 0.0
            for a_, b_ in zip(ini + d, fim + d):
                i0, i1 = int(max(a_, 0) / 0.05), int(max(b_, 0) / 0.05) + 1
                if i1 <= n and i1 > i0:
                    ok += voz[i0:i1].mean()
            return ok / len(palavras)
        base = cobertura(0.0)
        melhor_d, melhor = 0.0, base
        for d in np.arange(-2.5, 2.51, 0.1):
            c = cobertura(float(d))
            if c > melhor + 1e-6:
                melhor_d, melhor = float(d), c
        if melhor_d != 0.0 and melhor - base >= 0.15:
            log(f"  sincronia da voz: deslocamento de {melhor_d:+.1f}s (encaixe {base:.0%} -> {melhor:.0%})")
            return [dict(p, start=max(0.0, float(p["start"]) + melhor_d), end=max(0.05, float(p["end"]) + melhor_d)) for p in palavras], melhor_d
    except Exception as ex:
        log(f"  sincronia da voz não rodou ({ex})")
    return palavras, 0.0


def _transcrever_trecho(audio, idioma="pt"):
    """Transcreve áudio com Gemini Flash retornando palavras e timestamps (validados e alinhados à voz)."""
    chave = env("GEMINI_API_KEY")
    if not chave or not audio.exists():
        return []
    import base64
    b64 = base64.b64encode(audio.read_bytes()).decode("utf-8")
    dur = duracao_audio(audio)
    lingua = "em português brasileiro" if idioma == "pt" else "exatamente no idioma original (não traduza)"
    pedidos = [
        (f"Transcreva toda a fala deste áudio {lingua}, em trechos curtos de 1 a 3 palavras, cada um com o início e o fim em segundos "
         f"contados a partir do começo do áudio (que dura {dur:.1f} segundos: nenhum tempo pode passar disso). "
         'Retorne APENAS um JSON válido no formato de lista: [{"word": "olha", "start": 0.0, "end": 0.5}, ...] sem texto extra.'),
        (f"Ouça o áudio ({dur:.1f} s) e escreva o que é dito {lingua}, em frases de até 6 palavras, com início e fim em segundos desde o "
         'começo. Se houver mais de uma pessoa ou barulho, transcreva só a voz principal. Responda APENAS JSON: [{"word": "frase", "start": 0.0, "end": 2.0}]'),
    ]
    for pedido in pedidos + pedidos:  # o Gemini oscila: até 4 tentativas
        corpo = json.dumps({
            "contents": [{"parts": [{"inlineData": {"mimeType": "audio/mp3", "data": b64}}, {"text": pedido}]}],
            "generationConfig": {"temperature": 0.1, "responseMimeType": "application/json"}
        }).encode()
        dados = None
        for modelo in ("gemini-3.5-flash-lite", "gemini-flash-lite-latest", "gemini-3.6-flash", "gemini-3.5-flash"):
            req = urllib.request.Request(
                f"https://generativelanguage.googleapis.com/v1beta/models/{modelo}:generateContent",
                data=corpo, headers={"Content-Type": "application/json", "x-goog-api-key": chave})
            for tentativa in range(3):
                try:
                    with gemini_open(req, timeout=60) as r:
                        txt = json.loads(r.read())["candidates"][0]["content"]["parts"][0]["text"]
                        d = json.loads(txt)
                        dados = d if isinstance(d, list) else (d.get("words") if isinstance(d, dict) else None)
                except urllib.error.HTTPError as e:
                    if e.code in (429, 503):
                        time.sleep(4)
                        continue
                except Exception:
                    pass
                break
            if dados:
                break
        limpo = []
        for p_ in dados or []:
            try:
                w_, a_, b_ = str(p_["word"]).strip(), float(p_["start"]), float(p_["end"])
            except (KeyError, TypeError, ValueError):
                continue
            if not w_ or a_ < 0 or b_ <= a_ or (dur and a_ > dur + 0.5):
                continue  # tempo impossível: o Gemini errou a conta
            limpo.append({"word": w_, "start": a_, "end": min(b_, dur) if dur else b_})
        if len(limpo) >= 3:
            return limpo
        log("  o Gemini devolveu pouca fala; tentando de outro jeito...")
    return []


def transcrever_gemini(audio, idioma="pt"):
    """Transcreve em pedaços de 25 s (em áudio longo o Gemini para no meio) e junta tudo, depois alinha à voz."""
    from concurrent.futures import ThreadPoolExecutor
    if not chaves_gemini() or not audio.exists():
        return []
    dur = duracao_audio(audio)
    passo = 25.0
    inicios = [0.0]
    while inicios[-1] + passo < dur - 6:  # sobra menor que 6 s fica no pedaço anterior
        inicios.append(inicios[-1] + passo)
    pastas = audio.parent

    def um(k):
        ini = inicios[k]
        fim = inicios[k + 1] if k + 1 < len(inicios) else dur
        arq = pastas / f"{audio.stem}-p{k}.mp3"
        run(["ffmpeg", "-v", "error", "-y", "-ss", f"{ini:.2f}", "-t", f"{fim - ini:.2f}", "-i", str(audio), "-ac", "1", "-b:a", "48k", str(arq)])
        try:
            pal = _transcrever_trecho(arq, idioma)
        finally:
            arq.unlink(missing_ok=True)
        return [dict(p, start=p["start"] + ini, end=p["end"] + ini) for p in pal]

    with ThreadPoolExecutor(max_workers=2) as ex:
        partes = list(ex.map(um, range(len(inicios))))
    todas = [p for parte in partes for p in parte]
    vazios = sum(1 for parte in partes if not parte)
    log(f"  transcrição em {len(inicios)} pedaços: {len(todas)} trechos ({vazios} pedaços sem fala)")
    return sincronizar_voz(todas, audio)[0] if len(todas) >= 4 else todas


def transcrever(audio, url, ini, dur, work, idioma="pt"):
    """Tenta obter legendas oficiais/automáticas com palavras exatas, fallback para Whisper/Gemini."""
    if idioma != idioma_saida():
        log(f"  fala em '{idioma}': transcrevendo com Gemini (a tradução vem depois)...")
        for _ in range(3):  # o Gemini falha de vez em quando: tenta de novo antes de desistir
            palavras = transcrever_gemini(audio, idioma)
            if palavras:
                return palavras
            time.sleep(5)
        return []
    log("  buscando legendas sincronizadas...")
    palavras = extrair_legendas_youtube(url, ini, dur, work, idioma)
    if palavras:
        log(f"  legendas nativas extraídas com sucesso ({len(palavras)} palavras)")
        return palavras

    chave_groq = env("GROQ_API_KEY")
    if chave_groq and audio.exists():
        limite = "----autoclip"
        campos = {
            "model": "whisper-large-v3-turbo",
            "language": idioma,
            "response_format": "verbose_json",
            "timestamp_granularities[]": "word"
        }
        corpo = b"".join(f'--{limite}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode()
                         for k, v in campos.items())
        corpo += (f'--{limite}\r\nContent-Disposition: form-data; name="file"; filename="a.mp3"\r\n'
                  f'Content-Type: audio/mpeg\r\n\r\n').encode() + audio.read_bytes() + f"\r\n--{limite}--\r\n".encode()
        req = urllib.request.Request("https://api.groq.com/openai/v1/audio/transcriptions", data=corpo, headers={
            "Authorization": f"Bearer {chave_groq}", "Content-Type": f"multipart/form-data; boundary={limite}",
            "User-Agent": "autoclip"})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                res = json.loads(r.read()).get("words", [])
                if res:
                    log(f"  transcrição Groq concluída ({len(res)} palavras)")
                    return res
        except Exception:
            pass

    log("  transcrevendo fala com Gemini Flash...")
    return transcrever_gemini(audio, idioma)


PALAVRAS_EN = set("the a an you your i me my we our he she they it is are was were be been am do does did don't dont not no yes yeah "
                  "oh okay ok what why how who when where this that these those and or but so to of in on at for with from up out "
                  "just like get got go going gonna wanna know see look come man bro dude holy shit fuck damn hell bruh nah "
                  "really right now here there can can't cant will won't wont let's lets one two three".split())


PALAVRAS_PT = set("o os as um uma de do da dos das em nos nas por para pra com sem que nao sim eu voce ele ela nos gente e sao foi era "
                  "ta esta estou vou vai cara mano meu minha isso isto aqui ali ai ja mais muito ou mas se como quando onde quem porque "
                  "entao tem tinha ser mesmo tudo todo nada coisa porra caramba".split())
AMBIGUAS = {"a", "no", "me", "come", "e", "o", "to", "so", "ok", "okay", "oh", "man", "nah", "one", "can", "will", "hell", "right", "out"}


def vazou_ingles(txt):
    """A frase tem cara de inglês: palavras do inglês (que não existem em português) superam as do português."""
    sem = unicodedata.normalize("NFD", txt.lower())
    sem = "".join(c for c in sem if unicodedata.category(c) != "Mn")
    ps = [p.replace("'", "") for p in re.findall(r"[a-z']+", sem)]
    if not ps:
        return False
    en = sum(p in PALAVRAS_EN and p not in AMBIGUAS for p in ps)
    pt = sum(p in PALAVRAS_PT for p in ps)
    if any(p in ("holy", "shit", "fuck", "bruh", "dude", "bro", "yeah", "gonna", "wanna") for p in ps):
        return True
    return en > 0 and (en > pt or en / len(ps) >= 0.3)


def gemini_json(prompt, timeout=60, imagens=None):
    chave = env("GEMINI_API_KEY")
    if not chave:
        return None
    partes = [{"text": prompt}] + [{"inline_data": {"mime_type": "image/jpeg", "data": base64.b64encode(i).decode()}} for i in (imagens or [])]
    corpo = json.dumps({"contents": [{"parts": partes}],
                        "generationConfig": {"temperature": 0.2, "responseMimeType": "application/json"}}).encode()
    for modelo in ("gemini-3.5-flash-lite", "gemini-flash-lite-latest", "gemini-3.6-flash", "gemini-3.5-flash"):
        req = urllib.request.Request(
            f"https://generativelanguage.googleapis.com/v1beta/models/{modelo}:generateContent", data=corpo,
            headers={"Content-Type": "application/json", "x-goog-api-key": chave})
        try:
            with gemini_open(req, timeout=timeout) as r:
                return json.loads(json.loads(r.read())["candidates"][0]["content"]["parts"][0]["text"])
        except Exception:
            continue
    return None


def traduzir_lote(textos, rigido=False):
    pedido = (
        f"Traduza cada item da lista JSON abaixo para {T('português brasileiro', 'inglês')} natural de legenda de vídeo: gírias de internet viram "
        "gírias equivalentes e palavrões ficam no mesmo nível. "
        "Nomes próprios, jogos e marcas ficam como estão. "
        + (f"ATENÇÃO: a resposta anterior deixou frases sem traduzir. TODAS as frases devem sair 100% em {T('português', 'inglês')}. " if rigido else "")
        + f"Responda APENAS um array JSON de strings com exatamente {len(textos)} itens, na mesma ordem.\n"
        + json.dumps(textos, ensure_ascii=False))
    res = gemini_json(pedido)
    if isinstance(res, list) and len(res) == len(textos) and all(isinstance(x, str) for x in res):
        return [x.strip() for x in res]
    return None


def traduzir_blocos(blocos):
    """Traduz o texto de cada bloco para o idioma de saída e (em português) confere se sobrou inglês (refaz só os blocos com sobra)."""
    textos = [b["texto"] for b in blocos]
    saida = list(textos)
    for i in range(0, len(textos), 40):
        lote = textos[i:i + 40]
        res = traduzir_lote(lote) or traduzir_lote(lote, True)
        if res:
            saida[i:i + 40] = res
    for _ in range(3):
        ruins = [i for i, t in enumerate(saida) if idioma_saida() == "pt" and vazou_ingles(t)]
        if not ruins:
            break
        res = traduzir_lote([textos[i] for i in ruins], True)
        if res:
            for i, t in zip(ruins, res):
                saida[i] = t
    sobra = sum(vazou_ingles(t) for t in saida) if idioma_saida() == "pt" else 0
    log(f"  legendas traduzidas ({len(saida)} blocos, {sobra} ainda suspeitos)")
    return [dict(b, texto=t) for b, t in zip(blocos, saida)]


def aparar_trechos(blocos, dur):
    """Começa na primeira frase e termina no fim de uma frase, sem perder mais de 13 s (precisa ficar acima de 62 s)."""
    if len(blocos) < 3:
        return None
    ini = max(0.0, min(6.0, blocos[0]["ini"] - 0.4))
    fim = dur
    limite = max(dur - 7.0, blocos[0]["ini"] + 20)
    for i in range(len(blocos) - 1, -1, -1):
        b = blocos[i]
        prox = blocos[i + 1]["ini"] if i + 1 < len(blocos) else dur + 9
        if b["fim"] < limite:
            break
        if b["texto"][-1:] in ".!?" or prox - b["fim"] > 0.8:
            fim = min(dur, b["fim"] + 0.6)
            break
    if dur - (fim - ini) > 13 or (ini < 0.5 and fim >= dur - 0.5):
        return None
    return [[round(ini, 2), round(fim, 2)]]


def para_seg(val):
    if isinstance(val, (int, float)):
        return float(val)
    if isinstance(val, str):
        v = re.sub(r"[^\d.]", "", val)
        return float(v) if v else 0.0
    return 0.0


def agrupar(palavras, maximo=3):
    """Legenda minimalista: 2 a 3 palavras por linha, quebra em pausas ou pontuações."""
    blocos, atual = [], []
    for i, p in enumerate(palavras):
        atual.append(p)
        t_prox = para_seg(palavras[i + 1].get("start", 0)) if i + 1 < len(palavras) else 0.0
        t_fim = para_seg(p.get("end", 0))
        pausa = i + 1 < len(palavras) and (t_prox - t_fim > 0.35)
        palavra = str(p.get("word", "")).strip()
        pontuacao = palavra[-1:] in ".!?,;:"
        if len(atual) >= maximo or pausa or pontuacao:
            texto = " ".join(str(w.get("word", "")).strip() for w in atual).strip(" ,.")
            if texto:
                ini = round(para_seg(atual[0].get("start", 0.0)), 2)
                fim = round(para_seg(atual[-1].get("end", ini + 0.5)), 2)
                blocos.append({"ini": ini, "fim": max(fim, ini + 0.3), "texto": texto})
            atual = []
    if atual:
        texto = " ".join(str(w.get("word", "")).strip() for w in atual).strip(" ,.")
        if texto:
            ini = round(para_seg(atual[0].get("start", 0.0)), 2)
            fim = round(para_seg(atual[-1].get("end", ini + 0.5)), 2)
            blocos.append({"ini": ini, "fim": max(fim, ini + 0.3), "texto": texto})
    return blocos


def _midia_trecho_ia(src, ini_s=0.0, fim_s=None):
    """Extrai até 4 quadros JPEG leves e até 110 s de áudio mono compacto do trecho real para a IA ver e ouvir a cena."""
    quadros, audio_b = [], None
    if not src or not Path(src).exists():
        return quadros, audio_b
    a = max(0.0, float(ini_s or 0.0))
    b = float(fim_s) if fim_s and fim_s > a + 1 else None
    try:
        cap = cv2.VideoCapture(str(src))
        fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
        dur = (cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0) / max(1.0, fps)
        if not b or b > dur:
            b = max(a + 1.0, dur)
        for frac in (0.15, 0.40, 0.65, 0.85):
            t = a + (b - a) * frac
            cap.set(cv2.CAP_PROP_POS_MSEC, t * 1000.0)
            ok, fr = cap.read()
            if not ok or fr is None:
                continue
            h_, w_ = fr.shape[:2]
            if w_ > 640:
                fr = cv2.resize(fr, (640, int(h_ * 640 / w_)))
            ok2, buf = cv2.imencode(".jpg", fr, [int(cv2.IMWRITE_JPEG_QUALITY), 76])
            if ok2:
                quadros.append(bytes(buf))
        cap.release()
    except Exception:  # noqa: BLE001
        pass
    tmp = BASE / "work" / f"ia-aud-{os.getpid()}-{int(time.time() * 1000)}.mp3"
    try:
        dur_a = min(110.0, max(5.0, (b or (a + 75.0)) - a))
        tmp.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(
            ["ffmpeg", "-v", "error", "-y", "-ss", f"{a:.2f}", "-t", f"{dur_a:.2f}", "-i", str(src),
             "-vn", "-ac", "1", "-ar", "16000", "-b:a", "24k", str(tmp)],
            check=True, timeout=30, capture_output=True)
        if tmp.exists() and tmp.stat().st_size > 500:
            audio_b = tmp.read_bytes()
    except Exception:  # noqa: BLE001
        pass
    finally:
        tmp.unlink(missing_ok=True)
    return quadros, audio_b


def textos_ia(titulo, canal, fala="", src=None, ini_s=0.0, fim_s=None):
    """Assiste aos quadros e ouve o áudio do trecho para gerar título e legenda de post fiéis ao que realmente acontece."""
    tag_canal = "#" + re.sub(r"\W", "", str(canal or "live").lower())
    limpo_orig = re.sub(r"\s+", " ", str(titulo or "")).strip()
    padrao = {
        "titulo": (limpo_orig[:52] if limpo_orig and not limpo_orig.lower().startswith(("live de ", "live by "))
                   else T(f"{canal} ao vivo", f"{canal} live")),
        "descricao": T(f"Momento da transmissão de {canal}.", f"A moment from {canal}'s stream."),
        "hashtags": [tag_canal] + T(["#cortes", "#live", "#viral", "#shorts"], ["#clips", "#live", "#viral", "#shorts"])
    }
    chave = env("GEMINI_API_KEY")
    if not chave:
        return padrao
    quadros, audio_b = _midia_trecho_ia(src, ini_s, fim_s)
    partes = []
    if audio_b:
        partes.append({"inlineData": {"mimeType": "audio/mp3", "data": base64.b64encode(audio_b).decode()}})
    for q in quadros:
        partes.append({"inlineData": {"mimeType": "image/jpeg", "data": base64.b64encode(q).decode()}})
    prompt = (
        f"Ouça o áudio e olhe os quadros deste corte real da transmissão de {canal} "
        f"(título geral da live/vídeo de origem: {limpo_orig or 'sem título'}).\n"
        + (f"Fala transcrita do trecho: {fala[:2500]}\n" if fala else "")
        + "Identifique PELO QUE APARECE NA TELA E PELO QUE É DITO NO ÁUDIO qual é o jogo/assunto real e o lance específico deste corte.\n"
        "REGRAS OBRIGATÓRIAS:\n"
        f"1. Escreva título, descrição e hashtags em {T('português brasileiro', 'inglês')}.\n"
        "2. Descreva o ACONTECIMENTO CONCRETO do trecho (o que aconteceu, a fala marcante, a jogada, a revelação), "
        "evitando frases genéricas como 'joga e se diverte' ou 'reage a'.\n"
        "3. Fale só do que aparece no vídeo e no áudio: NUNCA invente nomes, jogos ou assuntos.\n"
        "4. 'titulo': frase curta, humana e direta (máximo 52 caracteres, sem ponto final, sem emojis) sobre o lance exato.\n"
        "5. 'descricao': legenda pronta para o post (Instagram/TikTok) em 1 ou 2 frases naturais contando o que rolou.\n"
        "6. 'hashtags': 5 hashtags começando com '#' coerentes com o assunto real e com o criador.\n"
        'Responda APENAS um objeto JSON válido: {"titulo": "...", "descricao": "...", "hashtags": ["#...", "#..."]}'
    )
    partes.append({"text": prompt})
    corpo = json.dumps({"contents": [{"parts": partes}],
                        "generationConfig": {"temperature": 0.25, "responseMimeType": "application/json"}}).encode()
    for modelo in ("gemini-flash-lite-latest", "gemini-3.5-flash-lite", "gemini-3.6-flash"):
        req = urllib.request.Request(
            f"https://generativelanguage.googleapis.com/v1beta/models/{modelo}:generateContent", data=corpo,
            headers={"Content-Type": "application/json", "x-goog-api-key": chave}
        )
        try:
            with gemini_open(req, timeout=25) as r:
                dados = json.loads(json.loads(r.read())["candidates"][0]["content"]["parts"][0]["text"])
            if isinstance(dados, list) and dados:
                dados = dados[0]
            if not isinstance(dados, dict):
                continue
            tit = str(dados.get("titulo") or "").strip().rstrip(".")
            desc = str(dados.get("descricao") or "").strip()
            tags_raw = dados.get("hashtags") if isinstance(dados.get("hashtags"), list) else padrao["hashtags"]
            tags = [("#" + str(h).strip().lstrip("#")) for h in tags_raw if str(h).strip().lstrip("#")][:5]
            return {
                "titulo": tit[:65] or padrao["titulo"],
                "descricao": desc or padrao["descricao"],
                "hashtags": tags or padrao["hashtags"],
            }
        except Exception:
            continue
    return padrao


# ---------------------------------------------------------------- 4. edição e renderização

def rastrear_acao(src, cam):
    """Calcula o centro de movimento horizontal da gameplay para focar a ação."""
    w, h = 160, 90
    raw = run(["ffmpeg", "-v", "error", "-i", str(src), "-vf", f"fps={FPS_TRACK},scale={w}:{h},format=gray",
               "-f", "rawvideo", "-"], capture_output=True).stdout
    f = np.frombuffer(raw, np.uint8).reshape(-1, h, w).astype(np.int16)
    d = np.abs(np.diff(f, axis=0)).astype(np.float32)
    if cam:
        x, y, cw, ch = cam
        d[:, int(y * h):int((y + ch) * h), int(x * w):int((x + cw) * w)] = 0
    col = d.sum(axis=1)
    col = np.clip(col - np.median(col, axis=1, keepdims=True), 0, None)
    peso = col.sum(axis=1)
    cx = np.where(peso > peso.mean() * 0.3, (col * np.arange(w)).sum(axis=1) / np.maximum(peso, 1) / w, np.nan)
    for i in range(len(cx)):
        if np.isnan(cx[i]):
            cx[i] = cx[i - 1] if i else 0.5
    janela = FPS_TRACK * 2
    return np.convolve(np.pad(cx, janela, mode="edge"), np.ones(janela) / janela, "same")[janela:-janela]


def sonda(src):
    out = run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height",
               "-show_entries", "format=duration", "-of", "json", str(src)], capture_output=True, text=True).stdout
    j = json.loads(out)
    return j["streams"][0]["width"], j["streams"][0]["height"], float(j["format"]["duration"])


def limitar(v, lo, hi, padrao):
    try:
        n = float(v)
    except (TypeError, ValueError):
        return padrao
    if n != n:  # NaN
        return padrao
    return min(hi, max(lo, n))


def cor_hex(v, padrao=""):
    return v if isinstance(v, str) and re.fullmatch(r"#[0-9A-Fa-f]{6}", v) else padrao


def modo_do_layout(canal, modo, layout):
    """Devolve 'gameplay', 'noticia' (16:9 encaixado) ou 'preencher' (tela cheia)."""
    m = modo or layout.get("modo")
    if m == "gameplay":
        return "gameplay"
    if m == "preencher":
        return "preencher"
    if m == "noticia":
        return "preencher" if layout.get("fundo_tipo") == "preencher" else "noticia"
    if m == "dupla":
        return "dupla"
    tem_cam = canal.get("camera") or canal.get("camera_pos") not in (None, "", "auto")  # "auto" = não sabe, não é "tem webcam"
    return "gameplay" if tem_cam else "noticia"


def trechos_do_layout(layout, dur):
    """Clipes do vídeo final, NA ORDEM em que tocam: [(ini, fim)] em segundos do vídeo-fonte.
    A ordem é livre e o mesmo pedaço pode repetir (gancho no início). Sem lista = o vídeo inteiro."""
    ts = []
    for t in (layout.get("clipes") or layout.get("trechos") or [])[:40]:
        try:
            a, b = max(0.0, float(t[0])), min(dur, float(t[1]))
        except (TypeError, ValueError, IndexError):
            continue
        if b - a >= 0.3:
            ts.append((a, b))
    return ts or [(0.0, dur)]


def remapear_blocos(blocos, trechos):
    """Legendas (tempo do fonte) -> tempo do vídeo final, clipe por clipe, na ordem em que tocam."""
    saida, acc = [], 0.0
    for a, b in trechos:
        for bl in blocos:
            i, f = max(bl["ini"], a), min(bl["fim"], b)
            if f - i >= 0.15:
                saida.append({"ini": round(acc + i - a, 2), "fim": round(acc + f - a, 2), "texto": bl["texto"]})
        acc += b - a
    saida.sort(key=lambda b: b["ini"])
    return saida


def normalizar_kf(lista, padrao, zmax, zmin=1.0):
    """Pontos de enquadramento {t, z (zoom), x, y (posição 0 a 1)} no tempo do vídeo final; sem pontos = um fixo."""
    kfs = []
    for k in lista or []:
        try:
            kfs.append({"t": max(0.0, float(k["t"])), "z": limitar(k.get("z", 1), zmin, zmax, 1.0),
                        "x": limitar(k.get("x", 0.5), 0.0, 1.0, 0.5), "y": limitar(k.get("y", 0.5), 0.0, 1.0, 0.5),
                        "salto": bool(k.get("salto"))})
        except (KeyError, TypeError, ValueError):
            continue
    if not kfs:
        kfs = [dict(padrao, t=0.0)]
    kfs.sort(key=lambda k: k["t"])
    # "salto" = começo de outro corte com enquadramento próprio: o valor anterior fica parado até ali e troca de uma vez
    saida = []
    for k in kfs:
        if k.get("salto") and saida and k["t"] - saida[-1]["t"] > 0.002:
            ant = saida[-1]
            saida.append({"t": k["t"] - 0.001, "z": ant["z"], "x": ant["x"], "y": ant["y"]})
        saida.append({c: k[c] for c in ("t", "z", "x", "y")})
    return saida


def avaliar(kfs, campo, t):
    """Mesma curva do ffmpeg (suavizada entre pontos), para o rastreio calcular com o zoom certo."""
    if t <= kfs[0]["t"]:
        return kfs[0][campo]
    for a, b in zip(kfs, kfs[1:]):
        if t < b["t"]:
            u = min(1.0, max(0.0, (t - a["t"]) / max(b["t"] - a["t"], 0.001)))
            return a[campo] + (b[campo] - a[campo]) * u * u * (3 - 2 * u)
    return kfs[-1][campo]


def expr_pontos(pontos):
    """[(t, valor)] -> expressão do ffmpeg em função de t, suavizada entre um ponto e o próximo.
    Árvore balanceada de if(): o ffmpeg aceita no máximo ~100 níveis de aninhamento."""
    pontos = sorted(pontos)
    if len(pontos) == 1:
        return f"{pontos[0][1]:.5f}"

    def seg(i):  # vale para qualquer t: antes do primeiro ponto dá o primeiro valor, depois do último dá o último
        (t0, v0), (t1, v1) = pontos[i], pontos[i + 1]
        u = f"clip((t-{t0:.3f})/{max(t1 - t0, 0.001):.3f},0,1)"
        return f"{v0:.5f}+({v1 - v0:.5f})*{u}*{u}*(3-2*{u})"

    def arvore(lo, hi):  # segmentos lo .. hi-1
        if hi - lo == 1:
            return seg(lo)
        mid = (lo + hi) // 2
        return f"if(lt(t,{pontos[mid][0]:.3f}),{arvore(lo, mid)},{arvore(mid, hi)})"

    return arvore(0, len(pontos) - 1)


def base_painel(pw_, ph_, sw, sh):
    """Largura (em pixels do fonte) do recorte com zoom 1 para um painel pw_ x ph_."""
    a = pw_ / ph_
    return sw if sw / sh <= a else sh * a


def kf_retangulo(rect, sw, sh, pw_, ph_):
    """Ponto inicial de um painel pw_ x ph_ a partir de um retângulo do vídeo (fração 0 a 1: x, y, largura, altura)."""
    alvo = pw_ / ph_
    x, y, cw, ch = rect[0] * sw, rect[1] * sh, rect[2] * sw, rect[3] * sh
    if cw / ch > alvo:
        x, cw = x + (cw - ch * alvo) / 2, ch * alvo
    else:
        y, ch = y + (ch - cw / alvo) / 2, cw / alvo
    base_w = base_painel(pw_, ph_, sw, sh)
    return {"z": limitar(base_w / cw, 1.0, 5.0, 1.0),
            "x": limitar(x / (sw - cw), 0, 1, 0.5) if sw - cw > 1 else 0.5,
            "y": limitar(y / (sh - ch), 0, 1, 0.5) if sh - ch > 1 else 0.5}


def filtro_painel(entrada, saida, pw_, ph_, kfs, sw, sh, dur, px_pts=None, py_pts=None, fundo="black"):
    """Painel pw_ x ph_ com recorte (zoom e posição que mudam no tempo, pelos pontos do editor).
    O quadro ampliado muda de tamanho a cada frame, então a posição sai de um overlay sobre uma tela fixa
    (o filtro crop erra o deslocamento quando o tamanho do quadro muda no meio do caminho)."""
    f1 = pw_ / base_painel(pw_, ph_, sw, sh)
    pts = lambda c: [(k["t"], k[c]) for k in kfs]
    if len(kfs) == 1 and not px_pts and not py_pts and kfs[0]["z"] < 1 and f1 * kfs[0]["z"] * sw < pw_:
        z = kfs[0]["z"]  # menor que o painel: vídeo inteiro encaixado, com faixas da cor de fundo
        sw2, sh2 = max(2, round(sw * f1 * z / 2) * 2), max(2, round(sh * f1 * z / 2) * 2)
        return (f"[{entrada}]scale={min(sw2, pw_)}:{min(sh2, ph_)}:flags=lanczos,"
                f"pad={pw_}:{ph_}:(ow-iw)/2:(oh-ih)/2:color={fundo}[{saida}]")
    if len(kfs) == 1 and not px_pts and not py_pts:
        z, px, py = kfs[0]["z"], kfs[0]["x"], kfs[0]["y"]
        sw2, sh2 = max(round(sw * f1 * z / 2) * 2, pw_), max(round(sh * f1 * z / 2) * 2, ph_)
        nitido = ",unsharp=5:5:0.9:5:5:0.0" if saida in ("topo", "bolr") and f1 * z > 1.6 else ""  # a câmera é ampliada várias vezes: realça um pouco
        return (f"[{entrada}]scale={sw2}:{sh2}:flags=lanczos,"
                f"crop={pw_}:{ph_}:{(sw2 - pw_) * px:.0f}:{(sh2 - ph_) * py:.0f}{nitido}[{saida}]")
    z = expr_pontos(pts("z"))
    px = expr_pontos(px_pts or pts("x"))
    py = expr_pontos(py_pts or pts("y"))
    # zoom abaixo de 1 deixa o quadro menor que o painel: ele fica centrado (posição 0,5) sobre o fundo
    SW = f"max(2,trunc({sw * f1:.5f}*({z})/2)*2)"
    SH = f"max(2,trunc({sh * f1:.5f}*({z})/2)*2)"
    return (f"color=c={fundo}:s={pw_}x{ph_}:r=30:d={dur:.3f}[cv_{saida}];"
            f"[{entrada}]scale=w='{SW}':h='{SH}':eval=frame:flags=bilinear[sc_{saida}];"
            f"[cv_{saida}][sc_{saida}]overlay=x='-(({SW})-{pw_})*({px})':y='-(({SH})-{ph_})*({py})':eval=frame:eof_action=pass[{saida}]")


RAIZES_MIDIA = {"/media/": BASE / "media"}


def resolver_midia(src):
    """Caminho do layout (/media/x.jpg) -> arquivo no disco, só dentro das pastas conhecidas."""
    for pre, raiz in RAIZES_MIDIA.items():
        if str(src).startswith(pre):
            f = (raiz / str(src)[len(pre):]).resolve()
            if f.is_file() and raiz.resolve() in f.parents:
                return f
    return None


def ass_cor(hexcor):
    c = cor_hex(hexcor, "#FFFFFF").lstrip("#")
    return f"&H00{c[4:6]}{c[2:4]}{c[0:2]}".upper()


# ---------------------------------------------------------------- marca (template) personalizável

def proporcao_logo():
    arq = arquivo_marca("logo")
    img = cv2.imread(str(arq), cv2.IMREAD_UNCHANGED) if arq else None
    return img.shape[0] / img.shape[1] if img is not None and img.shape[1] else 0.35


def marca_do_layout(layout):
    """Opções do template: logo (mostrar, posição, tamanho), símbolo da barra, barra (altura, borda), moldura, altura da câmera."""
    m = layout.get("marca") or {}
    lg, br, mo = m.get("logo") or {}, m.get("barra") or {}, m.get("moldura") or {}
    larg = int(limitar(lg.get("largura", 300), 80, 900, 300))
    alt = larg * proporcao_logo()
    return {
        "logo": {"mostrar": lg.get("mostrar", True) is not False and arquivo_marca("logo") is not None, "largura": larg,
                 "x": limitar(lg.get("x", 0.5), 0, 1, 0.5), "y": limitar(lg.get("y", (32 + alt / 2) / H), 0, 1, 0.03)},
        "simbolo": bool(m.get("simbolo_barra", False)) and arquivo_marca("simbolo") is not None,
        "barra": {"mostrar": br.get("mostrar", True) is not False, "altura": int(limitar(br.get("altura", 110), 70, 220, 110)),
                  "borda": int(limitar(br.get("borda", 5), 0, 24, 5)), "textos": br.get("textos", True) is not False},
        "moldura": {"espessura": int(limitar(mo.get("espessura", 0), 0, 48, 0)), "cor": cor_hex(mo.get("cor", ""))},
        "topo_altura": int(limitar(m.get("topo_altura", 460), 260, 1000, 460)),
        "conteudo_altura": int(limitar(m.get("conteudo_altura", 608), 400, 1300, 608)) // 2 * 2,
    }


def geometria(modo_f, marca):
    bh = marca["barra"]["altura"] if marca["barra"]["mostrar"] else 0
    ch = marca["topo_altura"]
    if modo_f == "gameplay":
        return {"topo": (0, 0, W, ch), "tela": (0, ch + bh, W, H - ch - bh), "barra_y": ch, "bh": bh}
    if modo_f == "preencher":
        return {"tela": (0, 0, W, H), "barra_y": H - bh - 300, "bh": bh}
    if modo_f == "dupla":  # duas pessoas: uma em cima, outra embaixo, barra do criador no meio
        ph = (H - bh) // 4 * 2
        return {"cima": (0, 0, W, ph), "baixo": (0, ph + bh, W, H - ph - bh), "barra_y": ph, "bh": bh}
    ah = marca.get("conteudo_altura", 608)
    vy = 560 if ah == 608 else max(250, int(round((0.45 * H - ah / 2) / 2) * 2))  # conteúdo mais alto sobe um pouco
    return {"tela": (0, vy, W, ah), "barra_y": vy + ah, "bh": bh}


def circulo_png(caminho, d, cor=None):
    """PNG de círculo com borda suave: máscara cinza (cor=None) ou disco colorido RGBA (para a borda da bolha)."""
    r = d / 2
    yy, xx = np.mgrid[0:d, 0:d]
    alfa = np.clip(r - np.hypot(xx - r + 0.5, yy - r + 0.5) + 0.5, 0, 1)
    if cor is None:
        cv2.imwrite(str(caminho), (alfa * 255).astype(np.uint8))
    else:
        rgb = [int(cor[i:i + 2], 16) for i in (5, 3, 1)]  # BGR
        img = np.dstack([np.full((d, d), v, np.uint8) for v in rgb] + [(alfa * 255).astype(np.uint8)])
        cv2.imwrite(str(caminho), img)


# ---------------------------------------------------------------- rastreio de rosto (opcional)

MODELO_ROSTO = BASE / "template" / "yunet.onnx"  # detector de rosto YuNet (OpenCV Zoo, ~230 KB)


def rastrear_rosto(src):
    """Centro do rosto ao longo do tempo (5 por segundo), suavizado: [(cx, cy)] em fração do quadro."""
    if not (hasattr(cv2, "FaceDetectorYN") and MODELO_ROSTO.exists()):
        raise RuntimeError("falta o detector de rosto: coloque o modelo YuNet em cortes/template/yunet.onnx")
    w, h = 480, 270
    raw = run(["ffmpeg", "-v", "error", "-i", str(src), "-vf", f"fps={FPS_TRACK},scale={w}:{h}",
               "-f", "rawvideo", "-pix_fmt", "bgr24", "-"], capture_output=True).stdout
    quadros = np.frombuffer(raw, np.uint8).reshape(-1, h, w, 3)
    det = cv2.FaceDetectorYN.create(str(MODELO_ROSTO), "", (w, h), 0.6, 0.3, 5000)
    pts = []
    for q in quadros:
        _, fs = det.detect(q)
        if fs is not None and len(fs):
            f = max(fs, key=lambda r: r[2] * r[3])
            pts.append((float(f[0] + f[2] / 2) / w, float(f[1] + f[3] / 2) / h))
        else:
            pts.append(pts[-1] if pts else (0.5, 0.4))
    a = np.array(pts)
    k = FPS_TRACK * 2
    suave = np.stack([np.convolve(np.pad(a[:, i], k, mode="edge"), np.ones(k) / k, "same")[k:-k] for i in (0, 1)], axis=1)
    return [(float(x), float(y)) for x, y in suave]


# ---------------------------------------------------------------- análise de cena (local, sem IA)
# Olha o trecho inteiro (2 quadros por segundo) com o detector de rosto YuNet e decide o tipo de vídeo:
#   webcam    = live com a janela da câmera do streamer por cima do jogo (rosto pequeno e parado no mesmo lugar)
#   rosto     = pessoa falando em tela cheia (podcast, vlog, notícia com apresentador)
#   sem_rosto = só jogo ou conteúdo, sem ninguém para enquadrar
# Para webcam, acha a caixa inteira da câmera pelas bordas: dentro dela o quarto fica parado, fora dela o jogo mexe.

def _quadros_amostra(src, fps=2.0, w=640, h=360, maximo=200):
    dur = sonda(src)[2]
    fps = min(fps, maximo / max(dur, 1.0))
    raw = run(["ffmpeg", "-v", "error", "-i", str(src), "-vf", f"fps={fps:.4f},scale={w}:{h}",
               "-f", "rawvideo", "-pix_fmt", "bgr24", "-"], capture_output=True).stdout
    return np.frombuffer(raw, np.uint8).reshape(-1, h, w, 3), fps


def _rostos_por_quadro(quadros):
    """[(i, cx, cy, l, a, nota)] em fração do quadro, para cada rosto de cada quadro."""
    h, w = quadros.shape[1:3]
    det = cv2.FaceDetectorYN.create(str(MODELO_ROSTO), "", (w, h), 0.6, 0.3, 5000)
    out = []
    for i, q in enumerate(quadros):
        _, fs = det.detect(q)
        for f in (fs if fs is not None else []):
            out.append((i, float(f[0] + f[2] / 2) / w, float(f[1] + f[3] / 2) / h, float(f[2]) / w, float(f[3]) / h, float(f[14])))
    return out


def _agrupar_rostos(rostos):
    """Junta rostos que aparecem quase no mesmo lugar e tamanho em quadros diferentes."""
    grupos = []
    for r in sorted(rostos, key=lambda r: -r[5]):
        for g in grupos:
            if abs(r[1] - g["cx"]) < 0.035 and abs(r[2] - g["cy"]) < 0.05 and 0.6 < r[3] / g["l"] < 1.6:
                g["itens"].append(r)
                break
        else:
            grupos.append({"cx": r[1], "cy": r[2], "l": r[3], "a": r[4], "itens": [r]})
    for g in grupos:
        it = np.array([x[1:5] for x in g["itens"]])
        g["cx"], g["cy"], g["l"], g["a"] = (float(v) for v in np.median(it, axis=0))
        g["desvio"] = float(np.std(it[:, 0]) + np.std(it[:, 1]))
        g["quadros"] = sorted({x[0] for x in g["itens"]})
    return grupos


def _caixa_por_bordas(cinza, rosto, uniao=None):
    """Caixa da webcam ao redor do rosto (cx, cy, l, a em fração). Cada lado da caixa é a linha onde,
    de um lado, a imagem fica parada (o quarto) e, do outro, mexe (o jogo) ou existe uma borda reta que nunca some.
    Lado que encosta na borda do vídeo fica na borda. Devolve [x, y, l, a] em fração ou None."""
    n, h, w = cinza.shape
    f = cinza.astype(np.float32)
    desvio = cv2.GaussianBlur(f.std(axis=0), (0, 0), 2)           # quanto cada pixel muda ao longo do trecho
    passo = max(1, n // 40)
    bx = np.zeros((h, w), np.float32)
    by = np.zeros((h, w), np.float32)
    for g in cinza[::passo]:
        bx += np.abs(cv2.Sobel(g, cv2.CV_32F, 1, 0, ksize=3)) > 45
        by += np.abs(cv2.Sobel(g, cv2.CV_32F, 0, 1, ksize=3)) > 45
    k = len(range(0, n, passo))
    bx, by = bx / k, by / k                                          # 1 = borda que está em todos os quadros
    cx, cy, fl, fa = rosto[0] * w, rosto[1] * h, rosto[2] * w, rosto[3] * h
    fy, fx = max(2.0 * fa, 0.06 * h), max(2.0 * fl, 0.04 * w)    # faixa em volta do rosto (a borda da webcam é longa e reta)
    y0b, y1b = int(max(0, cy - fy)), int(min(h, cy + fy))
    x0b, x1b = int(max(0, cx - fx)), int(min(w, cx + fx))
    tira = 5

    def faixa(a, b, tam):
        a, b = int(round(a)), int(round(b))
        return slice(max(0, min(a, b)), max(1, min(tam, max(a, b))))

    def lado(eixo, sentido):
        """Procura a borda numa direção a partir do rosto: a primeira linha forte (com o pico dela)."""
        tam = w if eixo == "x" else h
        r = fl if eixo == "x" else fa
        c = cx if eixo == "x" else cy
        # até 5,5 rostos ou 28% do quadro (o que for maior): quem senta longe da câmera tem rosto pequeno numa janela grande
        alcance = max(r * (5.5 if eixo == "x" else 4.5), tam * (0.28 if eixo == "x" else 0.30))
        ini, fim = c + sentido * r * 0.9, c + sentido * alcance
        limite = tam if sentido > 0 else 0
        ate = min(fim, tam - 2) if sentido > 0 else max(fim, 1)
        melhor, nota_m, contr_m = None, 0.0, 0.0
        chega_na_borda = (sentido > 0 and fim >= tam - 2) or (sentido < 0 and fim <= 1)
        pos = int(ini)
        while (pos <= ate) if sentido > 0 else (pos >= ate):
            if eixo == "x":
                linha = float(bx[y0b:y1b, faixa(pos - 1, pos + 2, w)].max(axis=1).mean())
                dentro = desvio[y0b:y1b, faixa(pos - sentido * (tira + 2), pos - sentido * 2, w)]
                fora = desvio[y0b:y1b, faixa(pos + sentido * 2, pos + sentido * (tira + 2), w)]
            else:
                linha = float(by[faixa(pos - 1, pos + 2, h), x0b:x1b].max(axis=0).mean())
                dentro = desvio[faixa(pos - sentido * (tira + 2), pos - sentido * 2, h), x0b:x1b]
                fora = desvio[faixa(pos + sentido * 2, pos + sentido * (tira + 2), h), x0b:x1b]
            if not dentro.size or not fora.size:
                pos += sentido
                continue
            d_in, d_out = float(np.median(dentro)), float(np.median(fora))
            contraste = max(0.0, (d_out - d_in) / (d_out + d_in + 4.0))  # fora mexe mais que dentro
            nota = linha * 0.6 + contraste * 1.0                    # borda reta que nunca some, ou o jogo mexendo do lado de fora
            # perto da borda do vídeo, linha do quarto (cadeira, estante) não conta: precisa do jogo mexendo do lado de fora
            vale = nota >= 0.5 and (contraste >= 0.12 or not chega_na_borda)
            if vale and nota > nota_m:
                melhor, nota_m, contr_m = pos, nota, contraste
            elif melhor is not None and not vale:
                break                                                # passou do pico da primeira borda forte
            pos += sentido
        if melhor is not None:
            return melhor
        if chega_na_borda:
            return limite                                            # a webcam encosta na borda do vídeo
        return None

    dir_, esq, baixo, cima = lado("x", 1), lado("x", -1), lado("y", 1), lado("y", -1)
    if None in (dir_, esq, baixo, cima):
        return None
    x0, x1, y0, y1 = esq / w, dir_ / w, cima / h, baixo / h
    lw, lh = x1 - x0, y1 - y0
    # caixa plausível: 2,5 a 8 rostos de largura, proporção de 0,8 a 2,6, e o rosto dentro
    if not (2.4 * rosto[2] <= lw <= max(8.5 * rosto[2], 0.5) and lw <= 0.55 and 0.75 <= (lw * w) / max(lh * h, 1) <= 2.7):
        return None
    return [round(x0, 4), round(y0, 4), round(lw, 4), round(lh, 4)]


def _caixa_gemini(src, rosto, tempos):
    """Pede ao Gemini a caixa da janela da webcam (quando a borda não aparece na análise local). Só vale se tiver o rosto dentro."""
    try:
        imgs = []
        for t in tempos[:2]:
            r_ = run(["ffmpeg", "-v", "error", "-ss", f"{t:.1f}", "-i", str(src), "-frames:v", "1", "-vf", "scale=960:-1",
                      "-f", "image2pipe", "-vcodec", "mjpeg", "-q:v", "5", "-"], capture_output=True).stdout
            if r_:
                imgs.append(r_)
        if not imgs:
            return None
        res = gemini_json("Nestas imagens de uma live, onde está a janela INTEIRA da webcam do streamer (a caixa com a pessoa filmada e o "
                          "quarto atrás dela, sem o jogo, sem o chat e sem contadores)? Responda APENAS JSON: {\"webcam\": [ymin, xmin, ymax, xmax]} "
                          "com valores de 0 a 1000, ou {\"webcam\": null}.", imagens=imgs)
        if isinstance(res, list):
            res = next((r for r in res if isinstance(r, dict) and r.get("webcam")), None)
        b = res.get("webcam") if isinstance(res, dict) else None
        if not (isinstance(b, list) and len(b) == 4 and all(isinstance(v, (int, float)) for v in b)):
            return None
        y0, x0, y1, x1 = (min(max(v, 0), 1000) / 1000 for v in b)
        if not (x0 <= rosto[0] <= x1 and y0 <= rosto[1] <= y1) or not (2.4 * rosto[2] <= x1 - x0 <= 0.5):
            return None
        return [round(x0, 4), round(y0, 4), round(x1 - x0, 4), round(y1 - y0, 4)]
    except Exception:  # noqa: BLE001
        return None


def _caixa_proporcional(rosto, sw, sh):
    """Sem borda clara: caixa 16:9 com o rosto ocupando ~1/4 da largura, rosto um pouco acima do meio."""
    lw = min(0.45, max(rosto[2] * 4.2, 0.14))  # nunca uma caixa minúscula (zoom de 6x borrava tudo)
    lh = lw * sw / sh * 9 / 16
    x0 = min(max(rosto[0] - lw / 2, 0.0), 1 - lw)
    y0 = min(max(rosto[1] - lh * 0.45, 0.0), 1 - lh)
    return [round(x0, 4), round(y0, 4), round(lw, 4), round(lh, 4)]


def analisar_cena(src):
    """Tipo do vídeo e caixa da webcam, em cache (work/cena-<nome>.json). Veja o comentário do bloco."""
    cache = BASE / "work" / f"cena-{Path(src).stem}.json"
    if cache.exists() and cache.stat().st_mtime > Path(src).stat().st_mtime:
        try:
            return json.loads(cache.read_text())
        except ValueError:
            pass
    res = {"tipo": "sem_rosto", "caixa": None, "rosto_frac": 0.0, "cam_frac": 0.0, "mudancas": []}
    if not (hasattr(cv2, "FaceDetectorYN") and MODELO_ROSTO.exists()):
        res["tipo"] = "desconhecido"
        return res
    sw, sh, _ = sonda(src)
    quadros, fps = _quadros_amostra(src)
    n = len(quadros)
    if not n:
        return res
    rostos = _rostos_por_quadro(quadros)
    grupos = _agrupar_rostos(rostos)
    # webcam: rosto pequeno, quase parado, presente em boa parte do trecho
    cams = [g for g in grupos if g["l"] < 0.11 and g["desvio"] < 0.03 and len(g["quadros"]) >= 0.25 * n]
    cams.sort(key=lambda g: -len(g["quadros"]))
    cam_ids = set()
    if cams:
        principal = cams[0]
        cam_ids = {id(x) for x in principal["itens"]}
        res["cam_frac"] = round(len(principal["quadros"]) / n, 3)
    # rosto grande (fora da webcam): pessoa em tela cheia
    grande = {r[0] for r in rostos if r[3] >= 0.07 and id(r) not in cam_ids}
    res["rosto_frac"] = round(len(grande) / n, 3)
    if cams and res["cam_frac"] >= 0.35:
        res["tipo"] = "webcam"
        cinza = np.stack([cv2.cvtColor(q, cv2.COLOR_BGR2GRAY) for q in quadros])
        caixas = []
        for g in cams[:3]:
            if len(g["quadros"]) < 0.2 * n:
                continue
            rosto = (g["cx"], g["cy"], g["l"], g["a"])
            sub = cinza[g["quadros"]] if len(g["quadros"]) >= 8 else cinza
            cx_ = _caixa_por_bordas(sub, rosto)
            caixas.append({"caixa": cx_ or _caixa_proporcional(rosto, sw, sh), "por": "bordas" if cx_ else "proporcao",
                           "rosto": [round(v, 4) for v in rosto], "ini": g["quadros"][0] / fps, "fim": (g["quadros"][-1] + 1) / fps,
                           "quadros": len(g["quadros"])})
        res["caixa"], res["caixa_por"], res["rosto"] = caixas[0]["caixa"], caixas[0]["por"], caixas[0]["rosto"]
        # a webcam troca de lugar no meio (outra cena do streamer): cada lugar com seu tempo
        cx0 = caixas[0]["caixa"]
        dentro = lambda r: cx0[0] <= r[0] <= cx0[0] + cx0[2] and cx0[1] <= r[1] <= cx0[1] + cx0[3]
        outras = [c for c in caixas[1:] if not dentro(c["rosto"]) and (c["fim"] <= caixas[0]["ini"] + 1 or c["ini"] >= caixas[0]["fim"] - 1)]
        if outras:
            res["mudancas"] = sorted([caixas[0]] + outras, key=lambda c: c["ini"])
    elif res["rosto_frac"] >= 0.3:
        res["tipo"] = "rosto"
    # trechos sem ninguém em tela cheia (slide, gameplay, imagem de apoio): o enquadramento mostra o quadro inteiro
    if res["tipo"] == "rosto":
        tem = np.zeros(n, bool)
        tem[list(grande)] = True
        vazios, ini = [], None
        for i in range(n + 1):
            v = i < n and not tem[i]
            if v and ini is None:
                ini = i
            elif not v and ini is not None:
                if (i - ini) / fps >= 2.0:
                    vazios.append([round(ini / fps, 2), round(i / fps, 2)])
                ini = None
        res["sem_rosto"] = vazios
    cache.write_text(json.dumps(res))
    log(f"  cena: {res['tipo']} (webcam {res['cam_frac']:.0%} do tempo, rosto grande {res['rosto_frac']:.0%})"
        + (f", caixa por {res.get('caixa_por')}: {res['caixa']}" if res.get("caixa") else ""))
    return res


def area_util(src, ini, fim):
    """Parte da imagem com conteúdo (sem as faixas pretas de um jogo 4:3 ou de um vídeo menor no meio): [x, y, l, a] em fração."""
    try:
        sw, sh, _ = sonda(src)
        dur = max(0.5, fim - ini)
        out = run(["ffmpeg", "-v", "info", "-ss", f"{ini:.2f}", "-t", f"{dur:.2f}", "-i", str(src), "-vf", "fps=2,cropdetect=limit=0.09:round=2:reset=0",
                   "-an", "-f", "null", "-"], capture_output=True, text=True, encoding="utf-8", errors="replace").stderr
        achados = re.findall(r"crop=(\d+):(\d+):(\d+):(\d+)", out)
        caixa = [0.0, 0.0, 1.0, 1.0]
        if achados:
            w, h, x, y = map(int, achados[-1])
            if w * h >= 0.3 * sw * sh and w >= 0.3 * sw:
                caixa = [x / sw, y / sh, w / sw, h / sh]
        # faixas que não são pretas mas ficam paradas (moldura do emulador, fundo do programa): a área útil é onde a imagem mexe
        raw = run(["ffmpeg", "-v", "error", "-ss", f"{ini:.2f}", "-t", f"{dur:.2f}", "-i", str(src), "-vf", "fps=2,scale=320:180,format=gray",
                   "-f", "rawvideo", "-"], capture_output=True).stdout
        q = np.frombuffer(raw, np.uint8).reshape(-1, 180, 320).astype(np.float32)
        if len(q) >= 4:
            mexe = q.std(axis=0) > 10
            col, lin = mexe.mean(axis=0), mexe.mean(axis=1)
            cs, ls = np.where(col > 0.12)[0], np.where(lin > 0.12)[0]
            if len(cs) and len(ls):
                mx0, mx1, my0, my1 = cs[0] / 320, (cs[-1] + 1) / 320, ls[0] / 180, (ls[-1] + 1) / 180
                if (mx1 - mx0) * (my1 - my0) >= 0.3 and (mx1 - mx0) >= 0.4 and min(mx0, 1 - mx1) >= 0.06 and abs(mx0 - (1 - mx1)) < 0.06:  # só faixa dos dois lados, por igual (nunca corta texto)
                    caixa = [max(caixa[0], mx0), caixa[1], min(caixa[0] + caixa[2], mx1) - max(caixa[0], mx0), caixa[3]]
        if caixa == [0.0, 0.0, 1.0, 1.0]:
            return None
        return [round(v, 4) for v in caixa]
    except Exception:  # noqa: BLE001
        return None


def tarjas_pretas(src, ini, fim, ignorar=None):
    """Faixas pretas em cima/embaixo/dos lados (jogo de celular espelhado, filme em 21:9), sem contar a webcam
    que fica por cima delas. Devolve [x, y, l, a] da parte com imagem, ou None se não há tarja."""
    try:
        dur = max(0.5, fim - ini)
        raw = run(["ffmpeg", "-v", "error", "-ss", f"{ini:.2f}", "-t", f"{dur:.2f}", "-i", str(src), "-vf", "fps=1,scale=320:180,format=gray",
                   "-f", "rawvideo", "-"], capture_output=True).stdout
        q = np.frombuffer(raw, np.uint8).reshape(-1, 180, 320).astype(np.float32)
        if len(q) < 3:
            return None
        livre = np.ones((180, 320), bool)
        if ignorar:
            x0, y0, lw, lh = ignorar
            livre[max(0, int(y0 * 180) - 2):int((y0 + lh) * 180) + 3, max(0, int(x0 * 320) - 2):int((x0 + lw) * 320) + 3] = False
        escuro = (q < 22).mean(axis=0) > 0.9                    # pixel quase preto em 90% dos quadros
        linhas = np.array([escuro[i][livre[i]].mean() if livre[i].any() else 1.0 for i in range(180)])
        colunas = np.array([escuro[:, j][livre[:, j]].mean() if livre[:, j].any() else 1.0 for j in range(320)])
        ls, cs = np.where(linhas < 0.85)[0], np.where(colunas < 0.85)[0]
        if not len(ls) or not len(cs):
            return None
        y0, y1, x0, x1 = ls[0] / 180, (ls[-1] + 1) / 180, cs[0] / 320, (cs[-1] + 1) / 320
        if (y1 - y0) > 0.97 and (x1 - x0) > 0.97 or (y1 - y0) < 0.4 or (x1 - x0) < 0.4:
            return None
        return [round(x0, 4), round(y0, 4), round(x1 - x0, 4), round(y1 - y0, 4)]
    except Exception:  # noqa: BLE001
        return None


def cortes_de_camera(src, limiar=0.22):
    """Instantes (s) em que a imagem troca de câmera/cena (detecção de cena do ffmpeg, em baixa resolução)."""
    try:
        out = run(["ffmpeg", "-v", "error", "-i", str(src), "-vf", f"scale=320:-2,select='gt(scene,{limiar})',metadata=print:file=-",
                   "-an", "-f", "null", "-"], capture_output=True, text=True, encoding="utf-8", errors="replace").stdout
        return [float(m) for m in re.findall(r"pts_time:([0-9.]+)", out)]
    except Exception:  # noqa: BLE001
        return []


def analisar_cenas(src):
    """Divide o trecho em cenas (cada troca de câmera ou de conteúdo) e diz o tipo de cada uma:
    webcam   = janela da câmera do streamer por cima do jogo/tela  -> câmera em cima + jogo embaixo
    dupla    = duas pessoas no mesmo plano (podcast, entrevista)    -> uma em cima, outra embaixo (split)
    rosto    = uma pessoa em destaque (fala para a câmera, vlog)    -> tela cheia seguindo o rosto
    conteudo = sem ninguém (imagem, notícia, slide, jogo sem câmera) -> quadro inteiro, nada cortado
    Em cache: work/cenas-<nome>.json."""
    cache = BASE / "work" / f"cenas-{Path(src).stem}.json"
    if cache.exists() and cache.stat().st_mtime > Path(src).stat().st_mtime:
        try:
            return json.loads(cache.read_text())
        except ValueError:
            pass
    sw, sh, dur = sonda(src)
    if not (hasattr(cv2, "FaceDetectorYN") and MODELO_ROSTO.exists()):
        return {"cenas": [{"ini": 0.0, "fim": dur, "tipo": "desconhecido"}]}
    # 640x360: em resolução maior o detector passa a ver rosto de personagem de jogo como webcam (testado)
    quadros, fps = _quadros_amostra(src)
    n = len(quadros)
    if not n:
        return {"cenas": [{"ini": 0.0, "fim": dur, "tipo": "conteudo"}]}
    rostos = _rostos_por_quadro(quadros)
    grupos = _agrupar_rostos(rostos)
    cinza = np.stack([cv2.cvtColor(cv2.resize(q, (640, 360), interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2GRAY) for q in quadros])
    del quadros

    # 1) webcams: rosto pequeno e parado no mesmo lugar, dentro de uma janela com borda (fora dela o conteúdo mexe)
    webcams = []
    for g in sorted(grupos, key=lambda g: -len(g["quadros"])):
        frac = len(g["quadros"]) / n
        # quem fica no mesmo canto quase o tempo todo é a webcam mesmo se a pessoa se inclina muito; rosto do jogo não fica
        if g["l"] >= 0.085 or g["desvio"] >= (0.07 if frac >= 0.4 else 0.03) or len(g["quadros"]) < max(6, 0.08 * n):
            continue
        if any(abs(g["cx"] - w_["rosto"][0]) < 2 * g["l"] and abs(g["cy"] - w_["rosto"][1]) < 2 * g["a"] for w_ in webcams):
            for w_ in webcams:  # o mesmo streamer mexendo a cabeça: junta na webcam já achada
                if abs(g["cx"] - w_["rosto"][0]) < 2 * g["l"] and abs(g["cy"] - w_["rosto"][1]) < 2 * g["a"]:
                    w_["quadros"] |= set(g["quadros"])
            continue
        rosto = (g["cx"], g["cy"], g["l"], g["a"])
        fx0, fy0 = int((g["cx"] - g["l"] / 2) * 640), int((g["cy"] - g["a"] / 2) * 360)
        fx1, fy1 = max(fx0 + 3, int((g["cx"] + g["l"] / 2) * 640)), max(fy0 + 3, int((g["cy"] + g["a"] / 2) * 360))
        cara = cinza[g["quadros"], max(0, fy0):fy1, max(0, fx0):fx1].astype(np.float32)
        if len(cara) >= 3 and float(np.median(np.abs(np.diff(cara, axis=0)).mean(axis=(1, 2)))) < 1.2:
            continue                       # rosto que não mexe nem um pixel: personagem desenhado na tela do jogo, não é webcam
        sub = cinza[g["quadros"]] if len(g["quadros"]) >= 8 else cinza
        caixa = _caixa_por_bordas(sub, rosto)
        por = "bordas"
        if not caixa and frac >= 0.35:      # câmera presente o tempo todo sem borda clara: pergunta ao Gemini; sem resposta, tamanho padrão
            meio = sorted(g["quadros"])
            caixa, por = _caixa_gemini(src, rosto, [meio[len(meio) // 3] / fps, meio[2 * len(meio) // 3] / fps]), "gemini"
            if not caixa:
                caixa, por = _caixa_proporcional(rosto, sw, sh), "proporcao"
        if caixa:
            webcams.append({"rosto": [round(v, 4) for v in rosto], "caixa": caixa, "por": por, "quadros": set(g["quadros"])})

    # webcam presente em cada quadro: a área dela se parece com a aparência típica da webcam (rosto tapado continua webcam;
    # meme em tela cheia, zoom da edição ou câmera escondida não)
    for w_ in webcams:
        x0, y0, lw, lh = w_["caixa"]
        X0, Y0 = int(x0 * 640), int(y0 * 360)
        X1, Y1 = max(X0 + 6, int((x0 + lw) * 640)), max(Y0 + 6, int((y0 + lh) * 360))
        rec = cinza[:, Y0:Y1, X0:X1].astype(np.float32)
        hh, ww = rec.shape[1:]
        yy, xx = np.mgrid[0:hh, 0:ww]
        anel = (yy < 0.25 * hh) | (xx < 0.15 * ww) | (xx > 0.85 * ww)   # fundo do quarto (em cima e nos lados), longe da pessoa
        modelo = np.median(rec[sorted(w_["quadros"])], axis=0)
        parecido = (np.abs(rec - modelo) < 22)[:, anel].mean(axis=1)    # fração do fundo igual ao de sempre
        w_["presente"] = parecido > 0.45

    # 2) tipo de cada quadro amostrado
    def na_webcam(r):
        return next((k for k, w_ in enumerate(webcams) if w_["caixa"][0] <= r[1] <= w_["caixa"][0] + w_["caixa"][2]
                     and w_["caixa"][1] <= r[2] <= w_["caixa"][1] + w_["caixa"][3] and r[3] < 0.1), None)
    por_quadro = [[] for _ in range(n)]
    for r in rostos:
        por_quadro[r[0]].append(r)
    rotulos, extra = [], []
    for i in range(n):
        cams = {k for k, w_ in enumerate(webcams) if w_["presente"][i]}
        livres = sorted([r for r in por_quadro[i] if na_webcam(r) is None and r[3] >= 0.045], key=lambda r: -r[3])
        if cams:
            rotulos.append("webcam"); extra.append(min(cams))
        elif len(livres) >= 2 and abs(livres[0][1] - livres[1][1]) > 0.2 and livres[1][3] >= 0.6 * livres[0][3]:
            rotulos.append("dupla"); extra.append(sorted(livres[:2], key=lambda r: r[1]))
        elif livres and livres[0][3] >= 0.06:
            rotulos.append("rosto"); extra.append(livres[0])
        else:
            rotulos.append("conteudo"); extra.append(None)
    # suaviza: um quadro solto diferente dos vizinhos (rosto que piscou, detector que falhou) segue os vizinhos
    for _ in range(2):
        for i in range(1, n - 1):
            if rotulos[i - 1] == rotulos[i + 1] != rotulos[i]:
                rotulos[i] = rotulos[i - 1]
                extra[i] = extra[i - 1]

    # 3) cenas: blocos do mesmo tipo; bloco curto (< 2 s) entra no vizinho; bordas grudam no corte de câmera mais próximo
    blocos = []
    for i, t in enumerate(rotulos):
        if blocos and blocos[-1]["tipo"] == t:
            blocos[-1]["fim_i"] = i
        else:
            blocos.append({"tipo": t, "ini_i": i, "fim_i": i})
    mudou = True
    while mudou and len(blocos) > 1:
        mudou = False
        for k, b in enumerate(blocos):
            if (b["fim_i"] - b["ini_i"] + 1) / fps < 1.5:
                alvo = k - 1 if k > 0 else k + 1
                blocos[alvo]["ini_i"] = min(blocos[alvo]["ini_i"], b["ini_i"])
                blocos[alvo]["fim_i"] = max(blocos[alvo]["fim_i"], b["fim_i"])
                del blocos[k]
                for j in range(len(blocos) - 1, 0, -1):  # vizinhos do mesmo tipo viram um só
                    if blocos[j]["tipo"] == blocos[j - 1]["tipo"]:
                        blocos[j - 1]["fim_i"] = blocos[j]["fim_i"]
                        del blocos[j]
                mudou = True
                break
    # buraco curto (< 5 s) entre dois trechos da mesma webcam: o streamer tapou o rosto ou virou; a câmera continua lá
    k = 1
    while k < len(blocos) - 1:
        a_, b_, c_ = blocos[k - 1], blocos[k], blocos[k + 1]
        if a_["tipo"] == c_["tipo"] == "webcam" and b_["tipo"] != "webcam" and (b_["fim_i"] - b_["ini_i"] + 1) / fps < 1.6:
            for i in range(b_["ini_i"], b_["fim_i"] + 1):
                extra[i] = extra[a_["fim_i"]]
            a_["fim_i"] = c_["fim_i"]
            del blocos[k:k + 2]
        else:
            k += 1
    # câmera parada (estúdio, podcast) ou na mão (vlog, IRL)? Pelo quanto os rostos andam dentro de cada cena.
    dif_quadro = np.r_[0.0, np.median(np.abs(np.diff(cinza[:, ::4, ::4].astype(np.float32), axis=0)), axis=(1, 2))]
    cenario = [float(dif_quadro[i]) for b in blocos if b["tipo"] in ("rosto", "dupla") for i in range(b["ini_i"] + 1, b["fim_i"] + 1)]
    tempo_gente = sum(b["fim_i"] - b["ini_i"] + 1 for b in blocos if b["tipo"] in ("rosto", "dupla")) / fps
    movs = []
    for b in blocos:
        if b["tipo"] in ("rosto", "dupla"):
            pts = [((e[0] if isinstance(e, list) else e)[1], (e[0] if isinstance(e, list) else e)[2])
                   for e in (extra[i] for i in range(b["ini_i"], b["fim_i"] + 1)) if e and not isinstance(e, int)]
            if len(pts) >= 3:
                movs.append(float(np.std([p[0] for p in pts]) + np.std([p[1] for p in pts])))
    # tripé: a mediana da diferença entre quadros (o cenário) fica baixa; câmera na mão mexe tudo o tempo todo.
    # Precisa de gente em pelo menos 5 s (meio segundo de rosto num vídeo POV não faz dele um estúdio).
    estudio = tempo_gente >= 5.0 and bool(cenario) and float(np.median(cenario)) < 4.0
    if not estudio:  # câmera na mão: dividir a tela com crop parado erra; segue a pessoa em destaque
        for b in blocos:
            if b["tipo"] == "dupla":
                b["tipo"] = "rosto"
        for j in range(len(blocos) - 1, 0, -1):
            if blocos[j]["tipo"] == blocos[j - 1]["tipo"]:
                blocos[j - 1]["fim_i"] = blocos[j]["fim_i"]
                del blocos[j]
    cortes = cortes_de_camera(src)
    cenas = []
    for k, b in enumerate(blocos):
        ini = 0.0 if k == 0 else cenas[-1]["fim"]
        fim = dur if k == len(blocos) - 1 else (b["fim_i"] + 1) / fps
        if k < len(blocos) - 1:
            perto = [c for c in cortes if abs(c - fim) <= 1.25]
            if perto:
                fim = min(perto, key=lambda c: abs(c - fim))
        fim = round(max(fim, ini + 0.5), 3)
        idx = [i for i in range(b["ini_i"], b["fim_i"] + 1)]
        cena = {"ini": round(ini, 3), "fim": fim, "tipo": b["tipo"]}
        if b["tipo"] == "webcam":
            k_ = max(set(extra[i] for i in idx if extra[i] is not None), key=lambda v: sum(1 for i in idx if extra[i] == v))
            cena["caixa"], cena["rosto"], cena["caixa_por"] = webcams[k_]["caixa"], webcams[k_]["rosto"], webcams[k_]["por"]
        elif b["tipo"] == "dupla":
            pares = [extra[i] for i in idx if isinstance(extra[i], list)]
            if pares:
                cena["pessoas"] = [[round(float(np.median([p[j][c] for p in pares])), 4) for c in (1, 2, 3, 4)] for j in (0, 1)]
            else:
                cena["tipo"] = "conteudo"
        cenas.append(cena)
    res = {"cenas": cenas, "estudio": estudio, "cenario_mov": round(float(np.median(cenario)), 2) if cenario else None, "webcams": [{k: v for k, v in w_.items() if k not in ("quadros", "presente")} for w_ in webcams]}
    cache.write_text(json.dumps(res))
    log(f"  cenas{(' (câmera parada)' if estudio else ' (câmera na mão)') if movs else ''}: " + " | ".join(f"{c['ini']:.1f}-{c['fim']:.1f}s {c['tipo']}" for c in cenas))
    return res


def rastro_acao_cache(src, cam_nome, rect=None):
    """Rastreio da ação do jogo, guardado em cache (o mesmo da prévia do editor): não refaz a cada render."""
    sufixo = cam_nome if not rect else "r" + "-".join(f"{int(v * 100)}" for v in rect)
    if cam_nome == "nenhuma":
        sufixo = "nenhuma"
    cache = src.parent / f"rastro-acao-{src.stem}-{sufixo}.json"
    if cache.exists() and cache.stat().st_mtime > src.stat().st_mtime:
        return json.loads(cache.read_text())["x"]
    x = [round(float(v), 4) for v in rastrear_acao(src, rect or CANTOS_CAMERA.get(cam_nome))]
    cache.write_text(json.dumps({"x": x}))
    return x


def rastro_rosto_cache(src):
    cache = src.parent / f"rastro-rosto-{src.stem}.json"
    if cache.exists() and cache.stat().st_mtime > src.stat().st_mtime:
        return [tuple(p) for p in json.loads(cache.read_text())["pontos"]]
    pts = rastrear_rosto(src)
    cache.write_text(json.dumps({"pontos": [[round(x, 4), round(y, 4)] for x, y in pts]}))
    return pts


def evitar_webcam(px_pts, rastro_x, cam, kfs, pw_, ph_, sw, sh):
    """Painel do jogo: não deixa o recorte passar por cima da webcam (ela já aparece em cima; repetida embaixo fica feio).
    Fica do lado da webcam onde a ação acontece mais, se esse lado tiver largura para o recorte."""
    if not px_pts or not cam:
        return px_pts
    base_w = base_painel(pw_, ph_, sw, sh)
    c0, c1 = cam[0], cam[0] + cam[2]
    acao = float(np.median(rastro_x)) if rastro_x is not None and len(rastro_x) else 0.5
    saida = []
    for t, p in px_pts:
        cw = base_w / sw / avaliar(kfs, "z", t)
        if cw >= 1:
            saida.append((t, p))
            continue
        esq, dir_ = (0.0, c0 - cw), (c1, 1 - cw)                 # faixas de início do recorte que não pegam a webcam
        lados = [f for f in (esq, dir_) if f[1] >= f[0]]
        if not lados:
            saida.append((t, p))
            continue
        lado = min(lados, key=lambda f: 0 if f[0] <= acao - cw / 2 <= f[1] or f[0] <= acao <= f[1] + cw else abs((f[0] + f[1]) / 2 - acao))
        x0 = min(max(p * (1 - cw), lado[0]), lado[1])
        saida.append((t, x0 / (1 - cw)))
    return saida


def amostras_rastro(rastro_x, rastro_y, clipes, kfs, pw_, ph_, sw, sh, passo=0.75):
    """Para cada instante do vídeo final: posição (0 a 1) do painel que deixa o ponto rastreado no centro."""
    base_w = base_painel(pw_, ph_, sw, sh)
    base_h = base_w * ph_ / pw_
    px, py, acc = [], [], 0.0
    for a, b in clipes:
        t = a
        while t <= b + 1e-6:
            tout = acc + (t - a)
            i = int(t * FPS_TRACK)
            z = avaliar(kfs, "z", tout)
            if rastro_x is not None and len(rastro_x):
                cw = base_w / sw / z
                x0 = min(max(float(rastro_x[min(len(rastro_x) - 1, i)]) - cw / 2, 0.0), 1 - cw)
                px.append((tout, x0 / (1 - cw) if 1 - cw > 1e-6 else 0.5))
            if rastro_y is not None and len(rastro_y):
                chn = base_h / sh / z
                y0 = min(max(float(rastro_y[min(len(rastro_y) - 1, i)]) - chn / 2, 0.0), 1 - chn)
                py.append((tout, y0 / (1 - chn) if 1 - chn > 1e-6 else 0.5))
            t += passo
        acc += b - a
    return px or None, py or None


def codificador():
    """Usa o codificador de vídeo da placa (Intel Quick Sync, NVIDIA NVENC ou AMD AMF) se ele funcionar neste PC;
    senão, o x264 da CPU. Testa uma vez e guarda em work/codificador.json. CLIPPER_CODIFICADOR=x264 força a CPU."""
    forcado = os.environ.get("CLIPPER_CODIFICADOR", "").strip()
    if forcado:
        return forcado
    if getattr(codificador, "escolhido", None):
        return codificador.escolhido
    cache = BASE / "work" / "codificador.json"
    try:
        codificador.escolhido = json.loads(cache.read_text())["codificador"]
        return codificador.escolhido
    except (OSError, ValueError, KeyError):
        pass
    escolhido = "x264"
    for nome in ("h264_qsv", "h264_nvenc", "h264_amf"):
        teste = subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=c=black:s=1080x1920:d=1:r=30",
                                "-c:v", nome, "-pix_fmt", "nv12", "-f", "null", "-"], capture_output=True)
        if teste.returncode == 0:
            escolhido = nome
            break
    (BASE / "work").mkdir(exist_ok=True)
    cache.write_text(json.dumps({"codificador": escolhido}))
    codificador.escolhido = escolhido
    log(f"  codificador de vídeo: {escolhido}")
    return escolhido


def args_video(qualidade="normal"):
    """Parâmetros do codificador para o vídeo final (mesma qualidade visual nos dois: placa ou CPU)."""
    cod = codificador()
    q = {"rapido": 0, "normal": 1, "maximo": 2}.get(qualidade, 1)
    if cod == "h264_qsv":
        return ["-c:v", "h264_qsv", "-preset", ("veryfast", "faster", "medium")[q], "-global_quality", str((27, 22, 18)[q]), "-look_ahead", "0", "-pix_fmt", "nv12"]
    if cod == "h264_nvenc":
        return ["-c:v", "h264_nvenc", "-preset", ("p2", "p4", "p6")[q], "-rc", "vbr", "-cq", str((28, 22, 18)[q]), "-b:v", "0", "-pix_fmt", "yuv420p"]
    if cod == "h264_amf":
        return ["-c:v", "h264_amf", "-quality", ("speed", "balanced", "quality")[q], "-rc", "cqp", "-qp_i", str((26, 21, 18)[q]), "-qp_p", str((28, 23, 20)[q]), "-pix_fmt", "yuv420p"]
    preset, crf = QUALIDADE.get(qualidade, QUALIDADE["normal"])
    return ["-c:v", "libx264", "-preset", preset, "-crf", str(crf), "-pix_fmt", "yuv420p"]


def run_video(cmd, qualidade="normal"):
    """Roda o ffmpeg com o codificador escolhido; se a placa falhar no meio (driver, memória), refaz pela CPU."""
    try:
        return run(cmd, timeout=1200)  # render travado não segura a vez dos outros para sempre
    except subprocess.CalledProcessError:
        if "-c:v" in cmd and cmd[cmd.index("-c:v") + 1] != "libx264":
            log("  o codificador da placa falhou; refazendo pela CPU")
            i = cmd.index("-c:v")
            fim = i + 2
            while fim < len(cmd) and cmd[fim] in ("-preset", "-global_quality", "-look_ahead", "-pix_fmt", "-rc", "-cq", "-b:v", "-quality", "-qp_i", "-qp_p"):
                fim += 2
            preset, crf = QUALIDADE.get(qualidade, QUALIDADE["normal"])
            return run(cmd[:i] + ["-c:v", "libx264", "-preset", preset, "-crf", str(crf), "-pix_fmt", "yuv420p"] + cmd[fim:])
        raise


QUALIDADE = {  # preset, crf do x264
    "rapido": ("ultrafast", 27),
    "normal": ("veryfast", 20),
    "maximo": ("medium", 15),
}


def unir_clipes(src, clipes, work, audio):
    """Corta cada clipe e junta tudo na ordem do editor (vídeo intermediário, qualidade alta, só para o render)."""
    lista, partes = [], []
    for i, (a, b) in enumerate(clipes):
        f = work / f"clipe-{i}.mp4"
        cmd = ["ffmpeg", "-v", "error", "-y", "-ss", f"{a:.3f}", "-t", f"{b - a:.3f}", "-i", str(src),
               "-c:v", "libx264", "-preset", "ultrafast", "-crf", "12", "-pix_fmt", "yuv420p", "-r", "30"]
        cmd += ["-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2"] if audio else ["-an"]
        run(cmd + [str(f)])
        lista.append(f"file '{f.as_posix()}'")
        partes.append(f)
    (work / "clipes.txt").write_text(chr(10).join(lista), encoding="utf-8")
    junto = work / "clipes-juntos.mp4"
    run(["ffmpeg", "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", str(work / "clipes.txt"), "-c", "copy", str(junto)])
    for f in partes:
        f.unlink(missing_ok=True)
    return junto


def renderizar_cenas(src, canal, work, destino, layout, ass=None, qualidade="normal"):
    """Vídeo que troca de layout a cada cena (podcast que alterna com imagem, live que sai da webcam...):
    renderiza cada pedaço com o layout da sua cena, junta tudo e passa uma vez os textos, fotos e a legenda."""
    _, _, dur_src = sonda(src)
    clipes = trechos_do_layout(layout, dur_src)
    cenas = sorted(layout["cenas"], key=lambda c: c["ini"])
    pecas = []
    for a, b in clipes:
        for i, c in enumerate(cenas):
            ini = max(a, c["ini"] if i else 0.0)
            fim = min(b, c["fim"] if i < len(cenas) - 1 else dur_src)
            if fim - ini >= 0.08:
                if pecas and pecas[-1][2] == i and abs(pecas[-1][1] - ini) < 0.01:
                    pecas[-1] = (pecas[-1][0], fim, i)
                else:
                    pecas.append((ini, fim, i))
    comum = layout.get("marca") or {}
    arquivos = []
    for j, (ini, fim, i) in enumerate(pecas):
        sub = json.loads(json.dumps(cenas[i]["layout"]))
        marca = json.loads(json.dumps(comum))
        for k, v in (sub.get("marca") or {}).items():
            marca[k] = v
        sub["marca"] = marca
        for k in ("fundo_cor", "bolha"):
            if k in layout and k not in sub:
                sub[k] = layout[k]
        sub["clipes"] = [[round(ini, 3), round(fim, 3)]]
        f = work / f"cena-{j}.mp4"
        renderizar(src, canal, work, f, modo=sub.get("modo"), layout=sub, qualidade=qualidade)
        arquivos.append(f)
    lista = work / "cenas.txt"
    lista.write_text(chr(10).join(f"file '{f.as_posix()}'" for f in arquivos), encoding="utf-8", newline=chr(10))
    junto = work / "cenas-juntas.mp4"
    run(["ffmpeg", "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", str(lista), "-c", "copy", "-movflags", "+faststart", str(junto)])
    for f in arquivos:
        f.unlink(missing_ok=True)
    mol = (comum.get("moldura") or {}).get("espessura")
    if not (layout.get("titulos") or layout.get("imagens") or mol or ass is not None):
        Path(junto).replace(destino)
        return
    # passada final sobre o vídeo já montado (9:16): só textos, fotos, moldura e legenda, sem barra nem logo de novo
    final = {"modo": "preencher", "fundo_tipo": "preencher", "seguir_acao": False, "seguir_rosto": False,
             "titulos": layout.get("titulos") or [], "imagens": layout.get("imagens") or [],
             "marca": {"logo": {"mostrar": False}, "barra": {"mostrar": False}, "moldura": comum.get("moldura") or {}}}
    renderizar(junto, canal, work, destino, modo="preencher", layout=final, ass=ass, qualidade=qualidade)
    junto.unlink(missing_ok=True)


def renderizar(src, canal, work, destino, modo=None, layout=None, ass=None, qualidade="normal"):
    # vários vigias de live no mesmo PC: até RENDERS renders juntos, cada vaga com a própria pasta de trabalho
    with trava("render", RENDERS) as t:
        pasta_r = BASE / "work" / f"render-{t.k}"
        pasta_r.mkdir(parents=True, exist_ok=True)
        return _renderizar(src, canal, pasta_r, destino, modo, layout, ass, qualidade)


def _renderizar(src, canal, work, destino, modo=None, layout=None, ass=None, qualidade="normal"):
    layout = layout or {}
    if layout.get("cenas"):
        return renderizar_cenas(src, canal, work, destino, layout, ass, qualidade)
    sw, sh, dur_src = sonda(src)
    cor = canal.get("cor", "#FF7A00")
    fundo = layout.get("fundo_cor") or canal.get("fundo", "#0B0E14")
    fundo_tipo = layout.get("fundo_tipo", "solido")  # solido, preencher, desfocado
    modo_f = modo_do_layout(canal, modo, layout)
    bol = layout.get("bolha") or {}
    bolha_on = bool(bol.get("ativa"))
    # câmera redonda ligada: a câmera de cima some e o jogo ocupa a tela toda (só jogo + bolha)
    jogo_cheio = modo_f == "gameplay" and bolha_on
    if jogo_cheio:
        modo_f = "preencher"
    clipes = trechos_do_layout(layout, dur_src)
    dur = sum(b - a for a, b in clipes)
    marca = marca_do_layout(layout)
    G = geometria(modo_f, marca)
    bh, borda_b = G["bh"], marca["barra"]["borda"]
    esc = bh / 110 if bh else 1

    w_ = work.relative_to(BASE).as_posix()
    (work / "nome.txt").write_text(canal["nome"].upper(), encoding="utf-8")
    mc = marca_config()
    arroba = str(mc.get("arroba") or "").strip().lstrip("@")
    sub = mc.get("chamada_criador")
    sub = T("Siga nas redes sociais", "Follow on social media") if sub is None else str(sub)
    cta = mc.get("chamada_seguir")
    cta = (T(f"Siga @{arroba}", f"Follow @{arroba}") if arroba else "") if cta is None else str(cta)
    textos_barra = {"sub_esq": sub, "cta_dir": cta, "site_dir": str(mc.get("site") or "")}
    for nome_, valor in textos_barra.items():
        (work / f"{nome_}.txt").write_text(valor, encoding="utf-8")

    def fazer_barra(by):
        f = (f"drawbox=0:{by}:{W}:{bh}:{fundo}:t=fill,"
             f"drawbox=0:{by}:{W}:{borda_b}:{cor}:t=fill,drawbox=0:{by + bh - borda_b}:{W}:{borda_b}:{cor}:t=fill")
        if marca["barra"]["textos"]:
            def texto(arq, fonte, tam, cor_t, x, dy):
                return (f",drawtext=fontfile=template/{fonte}.ttf:textfile={w_}/{arq}.txt:expansion=none:"
                        f"fontsize={round(tam * esc)}:fontcolor={cor_t}:x={x}:y={by + round(dy * esc)}")
            # texto vazio fica de fora: o drawtext do FFmpeg não aceita arquivo vazio
            f += texto("nome", "Outfit-ExtraBold", 38, cor, "45", 18 if textos_barra["sub_esq"] else 36)
            if textos_barra["sub_esq"]:
                f += texto("sub_esq", "Archivo-SemiBold", 22, "white@0.75", "45", 66)
            if textos_barra["cta_dir"]:
                f += texto("cta_dir", "Outfit-Bold", 26, "white", "w-tw-45", 20 if textos_barra["site_dir"] else 40)
            if textos_barra["site_dir"]:
                f += texto("site_dir", "Archivo-SemiBold", 22, cor, "w-tw-45", 66 if textos_barra["cta_dir"] else 44)
        return f

    legado = {"z": limitar(layout.get("zoom", 1.0), 1.0, 4.0, 1.0),
              "x": limitar(layout.get("pan_x", 0.5), 0, 1, 0.5), "y": limitar(layout.get("pan_y", 0.5), 0, 1, 0.5)}
    kf_tela = normalizar_kf(layout.get("tela"), legado, 4.0, zmin=0.25)  # abaixo de 1 = vídeo inteiro encaixado
    partes, n = [], [0]

    def novo():
        n[0] += 1
        return f"o{n[0]}"

    # 1) clipes na ordem do editor (cortes, reordenação e repetição do mesmo trecho)
    audio = bool(subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a:0", "-show_entries", "stream=index",
                                 "-of", "csv=p=0", str(src)], capture_output=True, text=True).stdout.strip())
    # vários clipes (cortes, reordenação, repetição): monta antes um vídeo só na ordem do editor, em arquivo temporário.
    # Juntar clipes fora de ordem dentro do mesmo filtro enche a memória ou trava o ffmpeg.
    if len(clipes) == 1:
        entrada_fonte = ["-ss", f"{clipes[0][0]:.3f}", "-t", f"{clipes[0][1] - clipes[0][0]:.3f}", "-i", str(src)]
    else:
        entrada_fonte = ["-i", str(unir_clipes(src, clipes, work, audio))]
    partes.append("[0:v]setpts=PTS-STARTPTS[vsrc]")
    if audio:
        partes.append("[0:a]asetpts=PTS-STARTPTS[asrc]")
    i_logo, i_simb = 1, 2

    desf = modo_f == "noticia" and fundo_tipo == "desfocado"
    copias = (2 if modo_f in ("gameplay", "dupla") else 1) + (1 if desf else 0) + (1 if bolha_on else 0)
    partes.append(f"[vsrc]split={copias}" + "".join(f"[s{i}]" for i in range(copias)))
    livre = iter(range(copias))

    entradas = []  # entradas extras do ffmpeg depois dos clipes, do logo e do símbolo

    def entrada(args):
        entradas.append(args)
        return i_simb + len(entradas)

    if modo_f == "gameplay":
        cam_nome = layout.get("cam_pos") or canal.get("camera_pos")
        cam_rect = layout.get("cam_rect") if isinstance(layout.get("cam_rect"), list) and len(layout["cam_rect"]) == 4 else None
        if cam_rect and (not cam_nome or cam_nome == "auto"):
            cam_nome = canto_mais_proximo(cam_rect)               # a caixa achada/arrastada vale; não detecta de novo
        elif not cam_nome or cam_nome == "auto":
            cam_nome, cam_rect = cam_do_corte(src, src.stem.replace("fonte-", ""), canal.get("camera_pos"))
        cam = cam_rect or CANTOS_CAMERA.get(cam_nome, CANTOS_CAMERA["top-left"])
        _, _, tw, th = G["topo"]
        kf_topo = normalizar_kf(layout.get("topo"), kf_retangulo(cam, sw, sh, tw, th), 5.0)
        px_pts = None
        if layout.get("seguir_acao", True):
            cx = rastro_acao_cache(src, cam_nome if cam_nome in CANTOS_CAMERA else "top-left", cam_rect)
            px_pts, _ = amostras_rastro(cx, None, clipes, kf_tela, G["tela"][2], G["tela"][3], sw, sh)
            px_pts = evitar_webcam(px_pts, cx, cam, kf_tela, G["tela"][2], G["tela"][3], sw, sh)
        partes.append(filtro_painel(f"s{next(livre)}", "topo", tw, th, kf_topo, sw, sh, dur))
        partes.append(filtro_painel(f"s{next(livre)}", "jogo", G["tela"][2], G["tela"][3], kf_tela, sw, sh, dur, px_pts=px_pts))
        partes.append(f"color=c={fundo}:s={W}x{H}:d={dur:.3f}:r=30[bg]")
        cur = novo()
        partes.append(f"[bg][topo]overlay=0:0[{cur}]")
        nxt = novo()
        partes.append(f"[{cur}][jogo]overlay=0:{G['barra_y'] + bh}[{nxt}]")
        cur = nxt
    elif modo_f == "dupla":
        pessoas = layout.get("pessoas") if isinstance(layout.get("pessoas"), list) and len(layout["pessoas"]) == 2 else [[0, 0, 0.5, 1], [0.5, 0, 0.5, 1]]
        for k, nome in enumerate(("cima", "baixo")):
            _, _, pw2, ph2 = G[nome]
            kf = normalizar_kf(layout.get(nome), kf_retangulo(pessoas[k], sw, sh, pw2, ph2), 5.0)
            partes.append(filtro_painel(f"s{next(livre)}", nome, pw2, ph2, kf, sw, sh, dur))
        partes.append(f"color=c={fundo}:s={W}x{H}:d={dur:.3f}:r=30[bg]")
        cur = novo()
        partes.append(f"[bg][cima]overlay=0:0[{cur}]")
        nxt = novo()
        partes.append(f"[{cur}][baixo]overlay=0:{G['baixo'][1]}[{nxt}]")
        cur = nxt
    elif modo_f == "preencher":
        px_pts = py_pts = None
        if layout.get("seguir_rosto"):
            r = rastro_rosto_cache(src)
            px_pts, py_pts = amostras_rastro([p[0] for p in r], [p[1] for p in r], clipes, kf_tela, W, H, sw, sh)
        elif layout.get("seguir_acao", True):
            cam_nome, cam_rect = None, None
            if jogo_cheio:  # a webcam é tirada da conta, senão o movimento do rosto puxa o enquadramento
                cam_nome = layout.get("cam_pos") or canal.get("camera_pos")
                cam_rect = layout.get("cam_rect") if isinstance(layout.get("cam_rect"), list) and len(layout["cam_rect"]) == 4 else None
                if not cam_nome or cam_nome == "auto":
                    cam_nome, cam_rect = cam_do_corte(src, src.stem.replace("fonte-", ""), canal.get("camera_pos"))
            cx = rastro_acao_cache(src, cam_nome if cam_nome in CANTOS_CAMERA else "top-left", cam_rect) if cam_nome else rastro_acao_cache(src, "nenhuma", None)
            px_pts, _ = amostras_rastro(cx, None, clipes, kf_tela, W, H, sw, sh)
        partes.append(filtro_painel(f"s{next(livre)}", "tela", W, H, kf_tela, sw, sh, dur, px_pts=px_pts, py_pts=py_pts, fundo=fundo))
        cur = "tela"
    else:
        vy, vh = G["tela"][1], G["tela"][3]
        px_pts = py_pts = None
        cr = layout.get("conteudo_rect")
        if isinstance(cr, list) and len(cr) == 4 and not layout.get("tela"):
            kf_tela = normalizar_kf(None, kf_retangulo(cr, sw, sh, W, vh), 4.0)
        if layout.get("seguir_rosto"):
            r = rastro_rosto_cache(src)
            px_pts, py_pts = amostras_rastro([p[0] for p in r], [p[1] for p in r], clipes, kf_tela, W, vh, sw, sh)
        partes.append(filtro_painel(f"s{next(livre)}", "fg", W, vh, kf_tela, sw, sh, dur, px_pts=px_pts, py_pts=py_pts))
        partes.append(f"[fg]drawbox=0:0:{W}:4:{cor}:t=fill,drawbox=0:{vh - 4}:{W}:4:{cor}:t=fill[fgb]")
        if desf:
            partes.append(f"[s{next(livre)}]scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},boxblur=28:5,eq=brightness=-0.15[bg]")
        else:
            partes.append(f"color=c={fundo}:s={W}x{H}:d={dur:.3f}:r=30[bg]")
        cur = novo()
        partes.append(f"[bg][fgb]overlay=0:{vy}[{cur}]")

    # bolha redonda da câmera sobre o vídeo (qualquer formato)
    if bolha_on:
        d = int(limitar(bol.get("tam", 320), 120, 800, 320)) // 2 * 2
        bb = int(limitar(bol.get("borda", 8), 0, 40, 8))
        cb = cor_hex(bol.get("cor", ""), cor if cor_hex(cor) else "#FFFFFF")
        cam_nome = layout.get("cam_pos") or canal.get("camera_pos") or "top-left"
        padrao = kf_retangulo(layout.get("cam_rect") if isinstance(layout.get("cam_rect"), list) and len(layout["cam_rect"]) == 4 else CANTOS_CAMERA.get(cam_nome, CANTOS_CAMERA["top-left"]), sw, sh, d, d)
        kf_bol = normalizar_kf(bol.get("kf"), padrao, 5.0)
        bx, by_ = limitar(bol.get("x", 0.85), 0, 1, 0.85), limitar(bol.get("y", 0.12), 0, 1, 0.12)
        mascara, anel = work / f"mascara-{d}.png", work / f"anel-{d + 2 * bb}.png"
        circulo_png(mascara, d)
        bx_pts = by_pts = None
        if bol.get("seguir_rosto"):
            r = rastro_rosto_cache(src)
            bx_pts, by_pts = amostras_rastro([p[0] for p in r], [p[1] for p in r], clipes, kf_bol, d, d, sw, sh)
        partes.append(filtro_painel(f"s{next(livre)}", "bolr", d, d, kf_bol, sw, sh, dur, px_pts=bx_pts, py_pts=by_pts))
        im_m = entrada(["-loop", "1", "-framerate", "30", "-t", f"{dur:.2f}", "-i", str(mascara)])
        partes.append(f"[bolr]format=rgba[bolr2];[{im_m}:v]format=gray[mk];[bolr2][mk]alphamerge[bolha]")
        if bb:
            circulo_png(anel, d + 2 * bb, cb)
            im_a = entrada(["-loop", "1", "-framerate", "30", "-t", f"{dur:.2f}", "-i", str(anel)])
            nxt = novo()
            partes.append(f"[{cur}][{im_a}:v]overlay={W * bx:.0f}-w/2:{H * by_:.0f}-h/2[{nxt}]")
            cur = nxt
        nxt = novo()
        partes.append(f"[{cur}][bolha]overlay={W * bx:.0f}-w/2:{H * by_:.0f}-h/2[{nxt}]")
        cur = nxt

    # barra do criador
    if bh:
        nxt = novo()
        partes.append(f"[{cur}]{fazer_barra(G['barra_y'])}[{nxt}]")
        cur = nxt
        if marca["simbolo"]:
            sz = round(56 * esc) // 2 * 2
            partes.append(f"[{i_simb}:v]scale={sz}:{sz},format=rgba[simb]")
            nxt = novo()
            partes.append(f"[{cur}][simb]overlay=(W-w)/2:{G['barra_y'] + (bh - sz) // 2}[{nxt}]")
            cur = nxt
    if marca["logo"]["mostrar"]:
        partes.append(f"[{i_logo}:v]scale={marca['logo']['largura']}:-1,format=rgba,colorchannelmixer=aa=0.90[logo]")
        nxt = novo()
        partes.append(f"[{cur}][logo]overlay={W * marca['logo']['x']:.0f}-w/2:{H * marca['logo']['y']:.0f}-h/2[{nxt}]")
        cur = nxt

    # imagens extras sobre o vídeo (tempo do vídeo final)
    for im in (layout.get("imagens") or [])[:6]:
        arq = resolver_midia(im.get("src", ""))
        if not arq:
            continue
        ini, fim = limitar(im.get("ini", 0), 0, dur, 0), limitar(im.get("fim", dur), 0, dur, dur)
        if fim - ini < 0.4:
            continue
        k = entrada(["-loop", "1", "-framerate", "30", "-t", f"{fim - ini:.2f}", "-i", str(arq)])  # só a janela em que aparece
        fade = (f"fade=t=in:st=0:d=0.25:alpha=1,fade=t=out:st={max(0.0, fim - ini - 0.25):.2f}:d=0.25:alpha=1,"
                f"setpts=PTS+{ini:.3f}/TB")
        if im.get("tela"):
            partes.append(f"[{k}:v]scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},format=rgba,{fade}[im{k}]")
            pos = "0:0"
        else:
            iw = int(limitar(im.get("escala", 50), 5, 100, 50) / 100 * W) // 2 * 2
            cxp, cyp = limitar(im.get("x", 0.5), 0, 1, 0.5), limitar(im.get("y", 0.5), 0, 1, 0.5)
            partes.append(f"[{k}:v]scale={iw}:-2,format=rgba,{fade}[im{k}]")
            pos = f"{W * cxp:.0f}-w/2:{H * cyp:.0f}-h/2"
        nxt = novo()
        partes.append(f"[{cur}][im{k}]overlay={pos}:enable='between(t,{ini:.2f},{fim:.2f})':eof_action=pass[{nxt}]")
        cur = nxt

    # textos de destaque (ex.: título dos primeiros segundos)
    final = []
    for i, tt in enumerate((layout.get("titulos") or [])[:6]):
        texto = str(tt.get("texto", "")).strip()
        if not texto:
            continue
        arq = work / f"titulo-{i}.txt"
        arq.write_text(texto, encoding="utf-8", newline=chr(10))  # no Windows viraria CRLF e o drawtext pularia uma linha a mais
        ini, fim = limitar(tt.get("ini", 0), 0, dur, 0), limitar(tt.get("fim", 4), 0, dur, 4)
        tam = int(limitar(tt.get("tamanho", 64), 24, 160, 64))
        d_ = (f"drawtext=fontfile=template/Outfit-ExtraBold.ttf:textfile={w_}/titulo-{i}.txt:fontsize={tam}:"
              f"fontcolor={cor_hex(tt.get('cor'), '#FFFFFF')}:borderw=3:bordercolor=black@0.85:"
              f"text_align=C:line_spacing=8:x={W * limitar(tt.get('x', 0.5), 0, 1, 0.5):.0f}-tw/2:y={H * limitar(tt.get('y', 0.3), 0, 1, 0.3):.0f}-th/2:"
              f"enable='between(t,{ini:.2f},{fim:.2f})'")
        if tt.get("fundo"):
            d_ += f":box=1:boxcolor={cor_hex(tt.get('fundo_cor'), '#000000')}@0.7:boxborderw={max(10, tam // 4)}"
        final.append(d_)
    if marca["moldura"]["espessura"]:
        final.append(f"drawbox=0:0:{W}:{H}:{marca['moldura']['cor'] or cor}:t={marca['moldura']['espessura']}")
    if ass is not None:
        final.append(f"subtitles={Path(ass).resolve().relative_to(BASE).as_posix()}:fontsdir=template")
    partes.append(f"[{cur}]{','.join(final) if final else 'null'}[v]")

    cmd = ["ffmpeg", "-v", "error", "-y"] + entrada_fonte
    for chave in ("logo", "simbolo"):  # sem arquivo: entrada vazia só para manter a numeração das entradas
        arq_m = arquivo_marca(chave)
        cmd += ["-i", str(arq_m)] if arq_m else ["-f", "lavfi", "-i", "color=c=black:s=2x2:d=0.1"]
    for args in entradas:
        cmd += args
    cmd += ["-filter_complex", ";".join(partes), "-map", "[v]"]
    cmd += ["-map", "[asrc]"] if audio else []
    cmd += ["-t", f"{dur:.2f}"] + args_video(qualidade)
    cmd += ["-c:a", "aac", "-b:a", "192k" if qualidade == "maximo" else "160k"] if audio else []
    cmd += ["-movflags", "+faststart", "-f", "mp4", str(destino)]
    run_video(cmd, qualidade)


def ass_tempo(s):
    return f"{int(s // 3600)}:{int(s % 3600 // 60):02d}:{s % 60:05.2f}"


MARGEM_LEGENDA = {"gameplay": 380, "noticia": 430, "preencher": 380, "dupla": 380}


def limpar_blocos(blocos):
    """Tira o lixo típico da legenda automática: marcas ">>", linhas repetidas e blocos que se sobrepõem no tempo."""
    saida = []
    for b in sorted(blocos, key=lambda x: x["ini"]):
        texto = re.sub(r"^[>\-–—\s]+", "", str(b.get("texto", ""))).strip()
        texto = re.sub(r"\[[^\]]*\]", "", texto).strip()  # [Música], [Aplausos]
        if not texto:
            continue
        if saida and saida[-1]["texto"].lower() == texto.lower() and b["ini"] - saida[-1]["fim"] < 1.0:
            saida[-1]["fim"] = max(saida[-1]["fim"], b["fim"])
            continue
        if saida and b["ini"] < saida[-1]["fim"]:
            saida[-1]["fim"] = max(saida[-1]["ini"] + 0.2, b["ini"])
        saida.append({"ini": b["ini"], "fim": b["fim"], "texto": texto})
    return saida


MULETAS = {"ah", "ahn", "é", "eh", "o", "a", "hum", "hm", "aham", "uh", "oh", "ué", "hã", "uhum"}


def legivel(blocos, minimo=0.7, max_palavras=5):
    """Legenda que dá para ler: sem muleta solta ("ah", "é"), bloco longo em dois, bloco curtíssimo junto do próximo
    e cada um pelo menos `minimo` segundos na tela (sem invadir o próximo)."""
    bl = [b for b in blocos if re.sub(r"[^\w]", "", b["texto"].lower()) not in MULETAS]
    out = []
    for b in bl:
        p = b["texto"].split()
        if len(p) > max_palavras:
            meio = (len(p) + 1) // 2
            a, c = " ".join(p[:meio]), " ".join(p[meio:])
            t = b["ini"] + (b["fim"] - b["ini"]) * len(a) / (len(a) + len(c))
            out += [{"ini": b["ini"], "fim": round(t, 2), "texto": a}, {"ini": round(t, 2), "fim": b["fim"], "texto": c}]
        else:
            out.append(dict(b))
    juntos = []
    for b in out:
        u = juntos[-1] if juntos else None
        if u and u["fim"] - u["ini"] < 0.45 and b["ini"] - u["fim"] < 0.3 and len((u["texto"] + " " + b["texto"]).split()) <= max_palavras:
            u["fim"], u["texto"] = b["fim"], u["texto"] + " " + b["texto"]
        else:
            juntos.append(b)
    for i, b in enumerate(juntos):
        prox = juntos[i + 1]["ini"] - 0.04 if i + 1 < len(juntos) else b["fim"] + minimo
        if b["fim"] - b["ini"] < minimo:
            b["fim"] = round(max(b["fim"], min(b["ini"] + minimo, prox)), 2)
    return juntos


def gerar_ass(pasta):
    """legendas.json + opções do layout -> legenda.ass (no tempo do vídeo final, seguindo a ordem dos clipes)."""
    pasta = Path(pasta).resolve()
    blocos = json.loads((pasta / "legendas.json").read_text(encoding="utf-8"))
    try:
        meta = json.loads((pasta / "meta.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        meta = {}
    layout = meta.get("layout") or {}
    canais = {c["nome"].lower(): c for c in carregar_canais()}
    canal = canais.get(str(meta.get("canal", "")).lower()) or {}
    modo_f = modo_do_layout(canal, layout.get("modo"), layout)
    leg = layout.get("legenda") or {}
    tamanho = int(limitar(leg.get("tamanho", 64), 30, 140, 64))
    if modo_f == "gameplay" and (layout.get("bolha") or {}).get("ativa"):
        modo_f = "preencher"  # câmera redonda ligada: o jogo ocupa a tela toda
    padrao_m = MARGEM_LEGENDA[modo_f]
    if modo_f == "preencher":  # a barra do criador fica solta sobre o vídeo: a legenda sobe para ficar acima dela
        mb = marca_do_layout(layout)["barra"]
        padrao_m = (mb["altura"] if mb["mostrar"] else 0) + 345
    mk = marca_do_layout(layout)
    lg_ = mk["logo"]
    if lg_["mostrar"] and lg_["y"] > 0.7:  # logo levado para baixo: a legenda fica acima dele
        topo_logo = H * lg_["y"] - lg_["largura"] * proporcao_logo() / 2
        padrao_m = max(padrao_m, int(H - topo_logo + 24))
    if layout.get("cenas"):  # troca de layout no meio: altura que fica livre em todos (acima da barra solta da tela cheia)
        padrao_m = max(padrao_m, (marca_do_layout(layout)["barra"]["altura"]) + 345)
    margem = int(limitar(leg.get("margem_v", padrao_m), 40, 1000, padrao_m))
    cor_texto = ass_cor(leg.get("cor", "#FFFFFF"))
    atraso = limitar(leg.get("atraso", 0), -3, 3, 0)
    if leg.get("mostrar") is False:
        blocos = []  # legenda desligada pelo editor  # segundos: positivo atrasa a legenda, negativo adianta
    blocos = limpar_blocos(blocos)
    if layout.get("clipes") or layout.get("trechos"):
        blocos = remapear_blocos(blocos, trechos_do_layout(layout, 10 ** 6))
    blocos = legivel(blocos)
    linhas = [
        "[Script Info]\nScriptType: v4.00+\nPlayResX: 1080\nPlayResY: 1920\nScaledBorderAndShadow: yes\n\n"
        "[V4+ Styles]\nFormat: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, "
        "BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, "
        "Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
        f"Style: Min,Outfit,{tamanho},{cor_texto},{cor_texto},&H00141414,&H00000000,-1,0,0,0,100,100,0.5,0,1,2.6,1.0,2,"
        f"90,90,{margem},1\n\n[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
    ]
    for b in blocos:
        texto = sem_emoji(re.sub(r"[{}\\]", "", b.get("texto", "")))
        ini, fim = max(0.0, b["ini"] + atraso), max(0.05, b["fim"] + atraso)
        linhas.append(f"Dialogue: 0,{ass_tempo(ini)},{ass_tempo(fim)},Min,,0,0,0,,{texto}\n")
    ass = pasta / "legenda.ass"
    ass.write_text("".join(linhas), encoding="utf-8")
    return ass


def queimar_legenda(pasta):
    """base.mp4 + legendas.json -> final.mp4 (rodadas automáticas do bot e requeima rápida)."""
    pasta = Path(pasta).resolve()
    try:
        tem = bool(json.loads((pasta / "legendas.json").read_text(encoding="utf-8")))
    except (OSError, ValueError):
        tem = False
    if not tem:  # corte sem legenda (live no modo rápido): o final é o próprio base
        shutil.copyfile(pasta / "base.mp4", pasta / "final.mp4")
        log(f"  vídeo final pronto (sem legenda): {pasta / 'final.mp4'}")
        return
    ass = gerar_ass(pasta)
    rel = ass.relative_to(BASE).as_posix()
    with trava("render", RENDERS):
        _queimar(pasta, rel)
    log(T("  vídeo final pronto com legendas: ", "  final captioned video ready: ") + str(pasta / "final.mp4"))


def _queimar(pasta, rel):
    run_video([
        "ffmpeg", "-v", "error", "-y", "-i", str(pasta / "base.mp4"),
        "-vf", f"subtitles={rel}:fontsdir=template",
        *args_video("normal"),
        "-c:a", "copy", "-movflags", "+faststart",
        str(pasta / "final.mp4")
    ])


def garantir_fonte(meta):
    """Trecho de origem do corte em work/fonte-<id>.mp4 (baixa de novo se o arquivo sumiu)."""
    work = BASE / "work"
    work.mkdir(exist_ok=True)
    # A fonte fica em cache por corte (work/fonte-<id>.mp4): um corte nunca reaproveita o trecho de outro.
    src = work / f"fonte-{meta['id']}.mp4"
    if not src.exists():
        tam = meta.get("fonte_s") or DUR
        log(f"  re-baixando trecho de {meta['origem']} ({meta['inicio_s']}s a {meta['inicio_s'] + tam}s)...")
        if Path(meta["origem"]).is_file():
            extrair_trecho_local(meta["origem"], meta["inicio_s"], tam, src)
            return src
        run([
            *YTDLP, "--no-update", "-q", "-N", "8",
            "-f", "bv*[height<=1080][fps<=60]+ba/b[height<=1080]/b",
            "--download-sections", f"*{meta['inicio_s']}-{meta['inicio_s'] + tam}",
            "--merge-output-format", "mp4",
            "-o", str(src), meta["origem"]
        ])
    return src


def canal_do_corte(meta):
    canais = {c["nome"].lower(): c for c in carregar_canais()}
    return canais.get(meta.get("canal", "").lower()) or {
        "nome": meta.get("canal", "Corte"),
        "cor": meta.get("cor", "#FF007F"),
        "fundo": "#0B0E14"
    }


def tira_de_quadros(src, destino):
    """Uma imagem com 1 quadro por segundo do fonte (miniaturas da linha do tempo do editor)."""
    if destino.exists() and destino.stat().st_mtime > src.stat().st_mtime:
        return
    run(["ffmpeg", "-v", "error", "-y", "-i", str(src), "-vf", "fps=1,scale=160:90,tile=100x1", "-frames:v", "1",
         "-q:v", "4", str(destino)])


def preparar_edicao(pasta_corte):
    """Para o editor do painel: garante o trecho de origem e diz tamanho, duração e canto da webcam."""
    pasta = Path(pasta_corte).resolve()
    meta = json.loads((pasta / "meta.json").read_text(encoding="utf-8"))
    src = garantir_fonte(meta)
    sw, sh, dur = sonda(src)
    canal = canal_do_corte(meta)
    layout = meta.get("layout", {})
    cam = layout.get("cam_pos") or canal.get("camera_pos") or "auto"
    rect = layout.get("cam_rect") if isinstance(layout.get("cam_rect"), list) and len(layout["cam_rect"]) == 4 else None
    if cam == "auto":
        cam, rect = cam_do_corte(src, meta["id"], canal.get("camera_pos"))
    tira = f"tira-{meta['id']}.jpg"
    tira_de_quadros(src, BASE / "work" / tira)
    print(json.dumps({"fonte": src.name, "tira": tira, "w": sw, "h": sh, "dur": dur, "cam_pos": cam, "cam_rect": rect}))


def preparar_rastro(pasta_corte, tipo):
    """Rastreio para a prévia do editor (a conta é a mesma do render). Guarda em cache por corte."""
    pasta = Path(pasta_corte).resolve()
    meta = json.loads((pasta / "meta.json").read_text(encoding="utf-8"))
    src = garantir_fonte(meta)
    canal = canal_do_corte(meta)
    layout = meta.get("layout", {})
    cam = layout.get("cam_pos") or canal.get("camera_pos") or "top-left"
    rect = layout.get("cam_rect") if isinstance(layout.get("cam_rect"), list) and len(layout["cam_rect"]) == 4 else None
    if cam == "auto":
        cam, rect = cam_do_corte(src, meta["id"], canal.get("camera_pos"))
    cam = cam if cam in CANTOS_CAMERA else "top-left"
    if tipo == "rosto":
        dados = {"pontos": [[round(x, 4), round(y, 4)] for x, y in rastro_rosto_cache(src)]}
    else:
        dados = {"x": rastro_acao_cache(src, cam, rect)}
    print(json.dumps(dados))


def melhor_atraso(pasta_corte):
    """Mede quanto a legenda está adiantada ou atrasada em relação à voz (energia do áudio do trecho de origem)
    e imprime {"atraso": segundos} para o editor aplicar. 0 se a legenda já está no lugar."""
    pasta = Path(pasta_corte).resolve()
    meta = json.loads((pasta / "meta.json").read_text(encoding="utf-8"))
    blocos = limpar_blocos(json.loads((pasta / "legendas.json").read_text(encoding="utf-8")))
    src = garantir_fonte(meta)
    palavras = [{"start": b["ini"], "end": b["fim"]} for b in blocos]
    if len(palavras) < 4:
        return print(json.dumps({"atraso": 0.0}))
    _, d = sincronizar_voz(palavras, src)
    print(json.dumps({"atraso": round(d, 2)}))


def legendar_pasta(pasta_corte):
    """Refaz a legenda de um corte que já existe: transcreve de novo a fala do trecho de origem (em pedaços), traduz se o
    canal fala outro idioma e grava legendas.json. Imprime as legendas em JSON."""
    pasta = Path(pasta_corte).resolve()
    meta = json.loads((pasta / "meta.json").read_text(encoding="utf-8"))
    src = garantir_fonte(meta)
    idioma = canais_idioma(meta)
    work = BASE / "work"
    audio = work / f"fala-{meta['id']}.mp3"
    run(["ffmpeg", "-v", "error", "-y", "-i", str(src), "-vn", "-ac", "1", "-b:a", "48k", str(audio)])
    palavras = transcrever(audio, meta["origem"], meta["inicio_s"], meta.get("fonte_s") or DUR, work, idioma)
    blocos = limpar_blocos(agrupar(palavras))
    if blocos and idioma != idioma_saida():
        blocos = traduzir_blocos(blocos)
    audio.unlink(missing_ok=True)
    if blocos:
        (pasta / "legendas.json").write_text(json.dumps(blocos, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(blocos, ensure_ascii=False))


def canais_idioma(meta):
    canais = {c["nome"].lower(): c for c in carregar_canais()}
    return (canais.get(str(meta.get("canal", "")).lower()) or {}).get("idioma", idioma_saida())


def rerenderizar_pasta(pasta_corte, qualidade="normal"):
    """Renderiza o corte inteiro (vídeo, legendas, template) de uma vez, a partir do layout salvo em meta.json."""
    pasta = Path(pasta_corte).resolve()
    meta = json.loads((pasta / "meta.json").read_text(encoding="utf-8"))
    work = BASE / "work"
    src = garantir_fonte(meta)
    canal = canal_do_corte(meta)
    layout = meta.get("layout", {})
    log(f"  renderizando ({qualidade}) com layout: {layout}")
    ass = gerar_ass(pasta)
    nome = f"final-{int(time.time())}.mp4"  # arquivo novo a cada render: o Windows não troca um vídeo que o navegador mantém aberto
    parcial = pasta / (nome + ".parcial")
    try:
        renderizar(src, canal, work, parcial, modo=layout.get("modo"), layout=layout, ass=ass, qualidade=qualidade)
        parcial.replace(pasta / nome)
    finally:
        parcial.unlink(missing_ok=True)
    meta["arquivo"] = nome
    for velho in pasta.glob("final-*.mp4"):
        if velho.name != nome:
            try:
                velho.unlink()
            except OSError:
                pass
    duracao = sonda(pasta / nome)[2]
    meta["duracao_s"], meta["monetizavel"] = round(duracao, 1), duracao >= DUR_MIN
    (pasta / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
    fila = ler_fila()
    if any(m.get("id") == meta["id"] for m in fila):
        FILA.write_text(json.dumps([meta if m.get("id") == meta["id"] else m for m in fila], ensure_ascii=False, indent=1), encoding="utf-8")
    log(f"  renderização concluída: {pasta / nome}")


# ---------------------------------------------------------------- 5. orquestração

def carregar_canais():
    arq = BASE / "canais.json"
    if not arq.exists():
        return []
    try:
        return json.loads(arq.read_text(encoding="utf-8-sig"))
    except ValueError as e:
        raise SystemExit(f"canais.json com erro de sintaxe / syntax error: {e}")


def ler_fila():
    return json.loads(FILA.read_text(encoding="utf-8")) if FILA.exists() else []


def extrair_trecho_local(origem, ini, tam, destino):
    run(["ffmpeg", "-v", "error", "-y", "-ss", f"{ini}", "-t", f"{tam}", "-i", str(origem), "-map", "0:v:0", "-map", "0:a:0?",
         "-vf", "scale=-2:'min(1080,trunc(ih/2)*2)'", "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-pix_fmt", "yuv420p",
         "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", str(destino)])


def cortar_arquivo(arquivo, canal, inicio=None, modo=None, cam_pos=None, duracao=None, legenda=True):
    """Corte de um vídeo do próprio computador: sem --inicio, pega a janela mais agitada pelo áudio."""
    arquivo = Path(arquivo).resolve()
    dur = int(sonda(arquivo)[2])
    if dur < 10:
        raise ValueError(T("o vídeo precisa ter pelo menos 10 segundos", "the video must be at least 10 seconds long"))
    como = T("escolhido à mão", "picked by hand")
    ini = int(inicio or 0)
    if ini >= dur - 5:
        raise ValueError(T("--inicio passa do fim do vídeo", "--inicio is past the end of the video"))
    if inicio is None:
        como = T("vídeo inteiro", "whole video")
        if dur > DUR:
            rms = np.asarray(rms_por_segundo(arquivo), float)
            if len(rms) > DUR:
                ini = int(np.argmax(np.convolve(rms, np.ones(DUR), "valid")))
                como = T("trecho mais agitado pelo áudio", "loudest stretch of audio")
    tam = int(max(10, min(duracao or DUR, DUR_MAX_EVENTO, dur - ini)))
    nome = re.sub(r"[^a-z0-9]+", "-", arquivo.stem.lower()).strip("-")[:40] or "video"
    slug = re.sub(r"[^a-z0-9]+", "-", canal["nome"].lower()).strip("-") or "clip"
    cid = f"{slug}-{nome}-{ini}"
    pasta, work = OUT / cid, BASE / "work"
    pasta.mkdir(parents=True, exist_ok=True)
    work.mkdir(exist_ok=True)
    src = work / f"fonte-{cid}.mp4"
    log(f"  {arquivo.name} | {como}: {ini // 60}:{ini % 60:02d} ({tam}s)")
    extrair_trecho_local(arquivo, ini, tam, src)
    return processar_fonte(src, pasta, cid, canal, str(arquivo), nome, ini, tam, como, arquivo.stem, modo, cam_pos,
                           legenda_do_site=False, legenda=legenda)


def cortar(url, canal, inicio=None, modo=None, cam_pos=None, duracao=None, legenda=True):
    if Path(url).is_file():
        return cortar_arquivo(url, canal, inicio, modo, cam_pos, duracao, legenda)
    if "://" not in url:
        raise ValueError(T(f"arquivo não encontrado (e não é um link): {url}", f"file not found (and not a link): {url}"))
    info = json.loads(ytdlp("-J", url))
    vid, dur, titulo = info["id"], info.get("duration") or 0, info.get("title", "")
    if info.get("live_status") == "is_live" or dur < DUR + 60:
        raise ValueError("live ainda no ar ou vídeo curto demais")

    candidatos_audio.ultimo = None
    if inicio is not None:
        ini, como = inicio, "escolhido à mão"
    else:
        if info.get("heatmap"):
            cands, como = candidatos_heatmap(info["heatmap"], dur), "trecho mais repetido (heatmap)"
        else:
            cands, como = candidatos_audio(url, dur), "pico de volume"
        if not cands:
            raise ValueError("nenhum trecho forte encontrado")
        ini = cands[0]
        if True:  # YouTube: fala + imagem; Twitch/Kick: só pela imagem
            gi = escolher_com_gemini(url, cands, titulo, canal["nome"])
            if gi is not None:
                ini, como = gi, como + " + escolha do Gemini pela fala"
    # tamanho do acontecimento: até 3 min sai inteiro; mais que isso vira partes
    if duracao:
        tam = int(max(30, min(duracao, DUR_MAX_EVENTO, dur - ini)))
    elif inicio is not None:
        tam = DUR
    else:
        tam = duracao_evento(ini, dur, info.get("heatmap"), getattr(candidatos_audio, "ultimo", None))
    log(f"  {titulo[:70]} | {como}: {ini // 60}:{ini % 60:02d}" + (f" | acontecimento de {tam // 60}min{tam % 60:02d}s" if tam != DUR else ""))

    cid = f"{re.sub(r'[^a-z0-9]+', '-', canal['nome'].lower()).strip('-')}-{vid}-{ini}"
    pasta = OUT / cid
    work = BASE / "work"
    pasta.mkdir(parents=True, exist_ok=True)
    work.mkdir(exist_ok=True)
    # A fonte fica guardada por corte, para o editor de enquadramento re-renderizar sem baixar de novo.
    src = work / f"fonte-{cid}.mp4"
    src.unlink(missing_ok=True)

    log(f"  baixando trecho de {tam}s ({ini}s a {ini + tam}s)...")
    run([
        *YTDLP, "--no-update", "-q", "-N", "8",
        "-f", "bv*[height<=1080][fps<=60]+ba/b[height<=1080]/b",
        "--download-sections", f"*{ini}-{ini + tam}",
        "--merge-output-format", "mp4",
        "-o", str(src), url
    ])

    return processar_fonte(src, pasta, cid, canal, url, vid, ini, tam, como, titulo, modo, cam_pos, legenda=legenda)


def processar_fonte(src, pasta, cid, canal, url, vid, ini, tam, como, titulo, modo=None, cam_pos=None, legenda_do_site=True, legenda=False, recorte=None):
    """Do trecho já baixado (src) até o corte pronto na lista: legenda, layout por cena, render, capa, textos e partes.
    Usado pelo cortar (vídeo e live gravada) e pelo vigia de live ao vivo (legenda_do_site=False: o trecho é gravação nossa)."""
    work = BASE / "work"
    pasta.mkdir(parents=True, exist_ok=True)
    audio = work / f"fala-{cid}.mp3"
    if not legenda:  # modo rápido: sem transcrição (a parte mais lenta e a que gasta a cota do Gemini)
        blocos = []
        (pasta / "legendas.json").write_text("[]", encoding="utf-8")
        log("  sem legenda (modo rápido)")
    else:
        run(["ffmpeg", "-v", "error", "-y", "-i", str(src), "-vn", "-ac", "1", "-b:a", "48k", str(audio)])
        blocos = _legendas(audio, url if legenda_do_site else "", ini, tam, work, canal, pasta)
    return _processar_resto(src, pasta, cid, canal, url, vid, ini, tam, como, titulo, modo, cam_pos, blocos, audio, recorte)


def _legendas(audio, url, ini, tam, work, canal, pasta):
    palavras = transcrever(audio, url, ini, tam, work, canal.get("idioma", idioma_saida()))
    blocos = limpar_blocos(agrupar(palavras))
    if cobertura_fala(blocos, tam) < 0.12:  # quase nada de legenda: tenta de novo pelo Gemini antes de desistir
        log("  legenda muito curta; tentando de novo...")
        mais = transcrever_gemini(audio, canal.get("idioma", idioma_saida()))
        if cobertura_fala(agrupar(mais), tam) > cobertura_fala(blocos, tam):
            blocos = agrupar(mais)
    if blocos and canal.get("idioma", idioma_saida()) != idioma_saida():
        blocos = traduzir_blocos(blocos)
    (pasta / "legendas.json").write_text(json.dumps(blocos, ensure_ascii=False, indent=1), encoding="utf-8")
    return blocos


def _processar_resto(src, pasta, cid, canal, url, vid, ini, tam, como, titulo, modo, cam_pos, blocos, audio, recorte=None):
    work = BASE / "work"
    layout = layout_automatico(src, cid, canal, modo, cam_pos)
    trechos = aparar_trechos(blocos, sonda(src)[2])
    if recorte:  # o arquivo começa antes do momento (pedaços inteiros da live): só [a, b] vira vídeo
        a_, b_ = recorte
        trechos = [[round(max(a_, trechos[0][0]), 2), round(min(b_, trechos[0][1]), 2)]] if trechos else [[round(a_, 2), round(b_, 2)]]
    if trechos and (layout.get("topo") or layout.get("tela")):
        # pontos de enquadramento estão no tempo do fonte: passam para o tempo do vídeo final (que começa no início ajustado)
        t0 = trechos[0][0]
        for chave in ("topo", "tela"):
            if layout.get(chave):
                pts = [dict(k, t=round(max(0.0, k["t"] - t0), 2)) for k in layout[chave]]
                pts = [k for i, k in enumerate(pts) if i == len(pts) - 1 or pts[i + 1]["t"] > 0.0]  # descarta o que ficou antes do início
                pts[0] = dict(pts[0], t=0.0)
                pts[0].pop("salto", None)
                layout[chave] = pts
        layout["clipes"] = trechos
    if trechos:
        layout["trechos"] = trechos
        log(f"  início e fim ajustados às frases: {trechos[0][0]}s a {trechos[0][1]}s")

    fala_completa = " ".join(b["texto"] for b in blocos)
    t_ia_ini, t_ia_fim = (trechos[0][0], trechos[0][1]) if trechos else (0.0, None)
    ia = textos_ia(titulo, canal["nome"], fala_completa, src=src, ini_s=t_ia_ini, fim_s=t_ia_fim)
    if tam > DUR_SEM_DIVIDIR:
        return cortar_em_partes(src, pasta, cid, canal, url, vid, ini, tam, como, layout, blocos, ia, audio)
    gancho = titulo_gancho(ia.get("titulo"), layout)
    if gancho:
        layout["titulos"] = [gancho]
    log("  montando o 9:16 vertical com template...")
    renderizar(src, canal, work, pasta / "base.mp4", modo=layout["modo"], layout=layout)
    (pasta / "meta.json").write_text(json.dumps({"id": cid, "canal": canal["nome"], "layout": layout}, ensure_ascii=False), encoding="utf-8")
    queimar_legenda(pasta)  # lê o layout acima: a legenda acompanha o início ajustado do corte (igual ao render do editor)
    duracao = sonda(pasta / "final.mp4")[2]

    gerar_capa(pasta, ia.get("titulo") or titulo, canal.get("cor", "#ff2d95"))
    meta = {
        "id": cid,
        "canal": canal["nome"],
        "cor": canal.get("cor", "#FF7A00"),
        "origem": url,
        "video_id": vid,
        "inicio_s": ini,
        "fonte_s": tam,
        "duracao_s": round(duracao, 1),
        "monetizavel": duracao >= DUR_MIN,
        "criterio": como,
        "status": "pendente",
        "layout": layout,
        **ia
    }
    (pasta / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
    with trava("fila"):  # outro vigia pode estar gravando a lista ao mesmo tempo
        fila = [m for m in ler_fila() if m["id"] != cid]
        FILA.write_text(json.dumps([meta, *fila], ensure_ascii=False, indent=1), encoding="utf-8")
    audio.unlink(missing_ok=True)
    return meta


def gerar_capa(pasta, titulo, cor="#ff2d95"):
    """Capa 1080x1920 (capa.jpg): um quadro do vídeo já enquadrado, sem legenda, com a manchete sobre um degradê.
    Nunca derruba o corte: se algo falhar, o corte fica sem capa."""
    try:
        base = pasta / "base.mp4"
        dur = sonda(base)[2]
        quadro = pasta / "capa-quadro.jpg"
        # depois do título-gancho (que some aos 3,8 s), senão a capa sai com dois títulos
        run(["ffmpeg", "-v", "error", "-y", "-ss", f"{min(max(4.5, dur * 0.1), max(0.5, dur - 1)):.2f}", "-i", str(base),
             "-frames:v", "1", "-q:v", "2", str(quadro)])
        try:
            from PIL import Image, ImageDraw, ImageFont
        except ImportError:
            quadro.replace(pasta / "capa.jpg")
            return
        im = Image.open(quadro).convert("RGB").resize((W, H))
        rampa = np.clip((np.linspace(0, 1, H) - 0.50) / 0.42, 0, 1) ** 1.4 * 215  # escurece a parte de baixo para o texto ler
        sombra = Image.fromarray(np.tile(rampa.astype(np.uint8)[:, None], (1, W)), "L")
        im.paste(Image.new("RGB", (W, H), (8, 8, 12)), (0, 0), sombra)
        d = ImageDraw.Draw(im)
        fonte = ImageFont.truetype(str(BASE / "template" / "Outfit-ExtraBold.ttf"), 92)
        palavras, linhas, atual = sem_emoji(titulo).upper().split(), [], ""
        for pal in palavras:
            teste = (atual + " " + pal).strip()
            if d.textlength(teste, font=fonte) <= W - 150 or not atual:
                atual = teste
            else:
                linhas.append(atual)
                atual = pal
        if atual:
            linhas.append(atual)
        linhas = linhas[:4]
        alt = 106
        y = int(H * 0.80) - alt * len(linhas) // 2
        rgb = tuple(int(str(cor).lstrip("#")[i:i + 2], 16) for i in (0, 2, 4)) if re.fullmatch(r"#?[0-9a-fA-F]{6}", str(cor)) else (255, 45, 149)
        d.rectangle([75, y - 34, 75 + 150, y - 24], fill=rgb)
        for ln in linhas:
            d.text((75, y), ln, font=fonte, fill=(255, 255, 255), stroke_width=3, stroke_fill=(0, 0, 0))
            y += alt
        im.save(pasta / "capa.jpg", quality=92)
        quadro.unlink(missing_ok=True)
    except Exception as e:  # noqa: BLE001
        log(f"  capa não gerada: {e}")


def LOGO_CANTO_Y():
    """Centro vertical do logo pequeno (240 px) no canto: 26 px abaixo da borda, sem cortar o topo."""
    return round((26 + 240 * proporcao_logo() / 2) / H, 4)


def _layout_webcam(caixa, rosto, sw, sh):
    caixa = list(caixa)
    asp = caixa[2] * sw / max(caixa[3] * sh, 1)
    topo_h = int(round(min(640, max(380, W / asp)) / 2) * 2)      # painel de cima na proporção da webcam
    if W / asp > 640 + 2:
        # webcam mais alta que o painel: mantém a largura e corta em cima/embaixo, com o rosto no meio
        alt = caixa[2] * sw / (W / topo_h) / sh
        cy = rosto[1] if rosto else caixa[1] + caixa[3] / 2
        y0 = min(max(cy - alt * 0.5, caixa[1]), caixa[1] + caixa[3] - alt)
        caixa = [caixa[0], round(y0, 4), caixa[2], round(alt, 4)]
    marca = {"topo_altura": topo_h}
    if rosto:  # o logo vai para o canto do painel de cima longe do rosto (no meio ele cobria a cabeça)
        fx = (rosto[0] - caixa[0]) / caixa[2]
        marca["logo"] = {"x": 0.84 if fx < 0.5 else 0.16, "y": LOGO_CANTO_Y(), "largura": 240}
    return {"modo": "gameplay", "fundo_tipo": "solido", "cam_pos": "auto", "cam_rect": caixa, "seguir_acao": True, "marca": marca}


def _recorte_pessoa(r, sw, sh, pw, ph):
    """Retângulo do vídeo em volta de uma pessoa (rosto cx, cy, l, a) na proporção do painel: rosto no terço de cima."""
    larg = min(0.5, r[2] * 4.2)
    alt = larg * sw / sh * ph / pw
    if alt > 1:
        larg, alt = larg / alt, 1.0
    x0 = min(max(r[0] - larg / 2, 0.0), 1 - larg)
    y0 = min(max(r[1] - alt * 0.38, 0.0), 1 - alt)
    return [round(x0, 4), round(y0, 4), round(larg, 4), round(alt, 4)]


def _layout_da_cena(cena, sw, sh, estudio):
    t = cena["tipo"]
    if t == "webcam":
        return _layout_webcam(cena["caixa"], cena.get("rosto"), sw, sh)
    if t == "dupla":
        g = geometria("dupla", marca_do_layout({}))
        pessoas = [_recorte_pessoa(r, sw, sh, g[k][2], g[k][3]) for r, k in zip(cena["pessoas"], ("cima", "baixo"))]
        return {"modo": "dupla", "fundo_tipo": "solido", "pessoas": pessoas, "marca": {"logo": {"x": 0.16, "y": LOGO_CANTO_Y(), "largura": 240}}}
    if t == "rosto":
        return {"modo": "preencher", "fundo_tipo": "preencher", "seguir_rosto": True, "seguir_acao": False,
                "marca": {"logo": {"x": 0.16, "y": LOGO_CANTO_Y(), "largura": 240}}}  # no meio do topo cobriria a testa
    if estudio:  # imagem, notícia ou jogo mostrado no programa: inteiro, nada cortado, ocupando a largura toda
        lay = {"modo": "noticia", "fundo_tipo": "solido"}
        util = cena.get("util")
        if util:
            alt = int(round(min(1250, max(500, W / (util[2] * sw / (util[3] * sh)))) / 2) * 2)
            lay["conteudo_rect"] = util
            lay["marca"] = {"conteudo_altura": alt}
        return lay
    return {"modo": "preencher", "fundo_tipo": "preencher", "seguir_acao": True}  # jogo sem câmera / câmera na mão


def layout_automatico(src, cid, canal, modo=None, cam_pos=None):
    """Layout pelo conteúdo de cada cena (analisar_cenas). Uma cena só: layout simples.
    Várias: layout["cenas"] com o layout de cada uma (renderizar troca no corte de câmera).
    O layout de fora é o da cena mais longa (é o que o editor mostra)."""
    sw, sh, dur = sonda(src)
    if modo:  # forçado pela linha de comando
        if modo == "gameplay":
            pos, rect = cam_do_corte(src, cid, canal.get("camera_pos"))
            rect = list(CANTOS_CAMERA[cam_pos]) if cam_pos and cam_pos != "auto" else rect
            return _layout_webcam(rect, None, sw, sh)
        return {"modo": modo, "fundo_tipo": "preencher" if modo == "preencher" else "solido", "seguir_acao": True}
    res = analisar_cenas(src)
    cenas = res.get("cenas") or [{"ini": 0.0, "fim": dur, "tipo": "conteudo"}]
    if all(c["tipo"] in ("conteudo", "desconhecido") for c in cenas):
        # o detector de rosto não viu ninguém: pergunta ao Gemini se há webcam (streamer de máscara, de costas, no escuro)
        pos, rect = cam_do_corte(src, cid, canal.get("camera_pos"))
        if tem_webcam(src, cid):
            log("  layout: webcam achada pelo Gemini (o detector de rosto não viu)")
            return _layout_webcam(rect, None, sw, sh)
    estudio = bool(res.get("estudio"))
    memoria = BASE / "work" / f"caixa-canal-{re.sub(r'[^a-z0-9]+', '-', canal.get('nome', '').lower()).strip('-')}.json"
    for c in cenas:
        if c["tipo"] == "webcam" and c.get("caixa") and c.get("rosto"):
            try:
                lembrada = json.loads(memoria.read_text()) if memoria.exists() else None
            except ValueError:
                lembrada = None
            r_ = c["rosto"]
            dentro = lembrada and (lembrada["caixa"][0] <= r_[0] <= lembrada["caixa"][0] + lembrada["caixa"][2]
                                   and lembrada["caixa"][1] <= r_[1] <= lembrada["caixa"][1] + lembrada["caixa"][3])
            if c.get("caixa_por") == "proporcao" and dentro and time.time() - lembrada.get("t", 0) < 12 * 3600:
                c["caixa"], c["caixa_por"] = lembrada["caixa"], "memoria"  # mesma live/canal: usa a caixa achada antes
                log(f"  webcam: usei a caixa achada antes neste canal ({lembrada.get('por')})")
            elif c.get("caixa_por") in ("bordas", "gemini"):
                memoria.write_text(json.dumps({"caixa": c["caixa"], "rosto": r_, "por": c["caixa_por"], "t": time.time()}))
        if c["tipo"] == "conteudo" and estudio:
            c["util"] = area_util(src, c["ini"], c["fim"])
        c["layout"] = _layout_da_cena(c, sw, sh, estudio)
        if c["layout"].get("seguir_acao") and not estudio:
            # jogo gravado com tarja preta (em cima/embaixo): o painel do jogo usa só a parte com imagem
            util = tarjas_pretas(src, c["ini"], c["fim"], c.get("caixa") or c["layout"].get("cam_rect"))
            if util and util[3] < 0.97:
                z = round(min(1.6, 1 / util[3]), 4)
                c["layout"]["tela"] = [{"t": 0.0, "z": z, "x": 0.5, "y": round(min(1.0, max(0.0, util[1] / max(1e-6, 1 - util[3]))), 4)}]
    assina = lambda c: json.dumps(c["layout"], sort_keys=True)
    # cenas vizinhas com o mesmo layout viram uma só
    juntas = []
    for c in cenas:
        if juntas and assina(juntas[-1]) == assina(c):
            juntas[-1]["fim"] = c["fim"]
        else:
            juntas.append(dict(c))
    principal = max(juntas, key=lambda c: c["fim"] - c["ini"])
    layout = json.loads(json.dumps(principal["layout"]))
    if len(juntas) > 1:
        layout["cenas"] = [{"ini": round(c["ini"], 3), "fim": round(c["fim"], 3), "tipo": c["tipo"], "layout": c["layout"]} for c in juntas]
    log("  layout: " + " | ".join(f"{c['ini']:.1f}-{c['fim']:.1f}s {c['layout']['modo']}" for c in juntas))
    return layout


def sem_emoji(t):
    """Tira emoji e símbolos que a fonte do vídeo não tem (viravam um quadradinho)."""
    t = "".join(ch for ch in str(t or "") if ord(ch) < 0x10000 and unicodedata.category(ch) not in ("So", "Cs", "Co"))
    return re.sub(r"\s{2,}", " ", t.replace("\ufe0f", "")).strip()


def titulo_gancho(texto, layout):
    """Título dos primeiros segundos (prende quem está rolando o feed). Quebra em linhas curtas: o drawtext não quebra sozinho."""
    palavras, linhas, atual = sem_emoji(texto).split(), [], ""
    for p in palavras:
        if len(atual) + len(p) + 1 > 22 and atual:
            linhas.append(atual)
            atual = p
        else:
            atual = (atual + " " + p).strip()
    if atual:
        linhas.append(atual)
    if not linhas:
        return None
    linhas = linhas[:3]
    if layout.get("cenas"):  # troca de layout: o título acompanha a cena em que o vídeo começa
        t0 = float(((layout.get("clipes") or layout.get("trechos") or [[0.0]])[0] or [0.0])[0])
        cenas_ = sorted(layout["cenas"], key=lambda c: c["ini"])
        primeira = next((c for c in cenas_ if c["ini"] <= t0 + 0.05 < c["fim"]), cenas_[0])["layout"]
        layout = {**primeira, "marca": {**(layout.get("marca") or {}), **(primeira.get("marca") or {})}}
    marca = marca_do_layout(layout)
    if layout.get("modo") == "gameplay":
        y = (marca["topo_altura"] + marca["barra"]["altura"]) / H + 0.075
    elif layout.get("modo") == "dupla":
        y = (geometria("dupla", marca)["barra_y"] - 120) / H
    elif layout.get("modo") == "noticia":
        y = 0.22
    elif layout.get("seguir_rosto"):
        y = 0.64                                                     # pessoa falando: o rosto fica em cima, o título vai no peito
    else:
        y = 0.20
    return {"texto": "\n".join(linhas), "ini": 0.0, "fim": 3.8, "x": 0.5, "y": round(y, 4), "tamanho": 68,
            "cor": "#FFFFFF", "fundo": True, "fundo_cor": "#000000", "gancho": True}


def cortar_em_partes(src, pasta, cid, canal, url, vid, ini, tam, como, layout, blocos, ia, audio):
    """Acontecimento de mais de 4 min: partes de até ~4 min cortadas na pausa de fala/áudio, cada uma com "PARTE k/N" no título,
    a seguinte repetindo os últimos segundos da anterior. Cada parte vira um corte da lista (<id>-p1, -p2...)
    com vídeo e capa próprios; todas usam a mesma fonte."""
    work = BASE / "work"
    sw_, sh_, dur_src = sonda(src)
    a0, b0 = (layout.get("trechos") or [[0.0, dur_src]])[0]
    pontos = pontos_de_divisao(blocos, a0, b0, src=src)
    n = len(pontos) - 1
    log(f"  acontecimento longo: {n} partes ({', '.join(f'{(pontos[k + 1] - pontos[k]) / 60:.1f} min' for k in range(n))})")
    shutil.rmtree(pasta, ignore_errors=True)  # só as partes ficam na lista
    metas = []
    for k in range(n):
        pid = f"{cid}-p{k + 1}"
        pp = OUT / pid
        pp.mkdir(parents=True, exist_ok=True)
        a = max(0.0, pontos[k] - (SOBRA_PARTE if k else 0.0))
        b = pontos[k + 1]
        lay = json.loads(json.dumps(layout))
        lay.pop("trechos", None)
        lay["clipes"] = [[round(a, 2), round(b, 2)]]
        for chave in ("topo", "tela"):  # pontos de enquadramento no tempo do vídeo final da parte
            if lay.get(chave):
                pts = [dict(q, t=round(max(0.0, q["t"] - a), 2)) for q in lay[chave]]
                pts = [q for i, q in enumerate(pts) if i == len(pts) - 1 or pts[i + 1]["t"] > 0.0]
                pts[0] = dict(pts[0], t=0.0)
                pts[0].pop("salto", None)
                lay[chave] = pts
        g = titulo_gancho(ia.get("titulo"), lay)
        if g:
            g["texto"] = T("PARTE", "PART") + f" {k + 1}/{n}" + chr(10) + g["texto"]  # quem cai na parte 2 sabe que existe a 1
            lay["titulos"] = [g]
        (pp / "legendas.json").write_text(json.dumps(blocos, ensure_ascii=False, indent=1), encoding="utf-8")
        destino_fonte = work / f"fonte-{pid}.mp4"
        if not destino_fonte.exists():
            try:
                os.link(src, destino_fonte)  # mesmo arquivo, sem ocupar espaço de novo (o editor procura fonte-<id>)
            except OSError:
                shutil.copyfile(src, destino_fonte)
        log(f"  parte {k + 1}/{n}: {a:.1f}s a {b:.1f}s")
        renderizar(src, canal, work, pp / "base.mp4", modo=lay["modo"], layout=lay)
        meta = {"id": pid, "canal": canal["nome"], "layout": lay}
        (pp / "meta.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
        queimar_legenda(pp)
        d_ = sonda(pp / "final.mp4")[2]
        gerar_capa(pp, T("Parte", "Part") + f" {k + 1}/{n}: {ia.get('titulo') or ''}", canal.get("cor", "#ff2d95"))
        meta = {
            "id": pid, "canal": canal["nome"], "cor": canal.get("cor", "#FF7A00"), "origem": url, "video_id": vid,
            "inicio_s": ini, "fonte_s": tam, "duracao_s": round(d_, 1), "monetizavel": d_ >= DUR_MIN,
            "criterio": como, "status": "pendente", "layout": lay, "parte": {"n": k + 1, "de": n, "origem": cid},
            **ia,
            "titulo": f"{ia.get('titulo') or ''} (" + T("Parte", "Part") + f" {k + 1}/{n})",
            "descricao": f"{ia.get('descricao') or ''} " + T(f"Parte {k + 1} de {n}.", f"Part {k + 1} of {n}.")
                         + (T(" Siga para ver a próxima.", " Follow for the next one.") if k + 1 < n else ""),
        }
        (pp / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
        metas.append(meta)
    ids = {m["id"] for m in metas}
    with trava("fila"):
        fila = [m for m in ler_fila() if m["id"] not in ids and m["id"] != cid]
        FILA.write_text(json.dumps([*metas, *fila], ensure_ascii=False, indent=1), encoding="utf-8")
    audio.unlink(missing_ok=True)
    return metas


def rosto_grande(src):
    """True se, na maior parte do vídeo, há um rosto grande (mais de 14% da largura): conversa para a câmera, não webcam pequena."""
    if not (hasattr(cv2, "FaceDetectorYN") and MODELO_ROSTO.exists()):
        return False
    try:
        w, h = 480, 270
        raw = run(["ffmpeg", "-v", "error", "-i", str(src), "-vf", f"fps=0.3,scale={w}:{h}", "-f", "rawvideo", "-pix_fmt", "bgr24", "-"], capture_output=True).stdout
        quadros = np.frombuffer(raw, np.uint8).reshape(-1, h, w, 3)
        det = cv2.FaceDetectorYN.create(str(MODELO_ROSTO), "", (w, h), 0.7, 0.3, 5000)
        grandes = 0
        for q in quadros:
            _, fs = det.detect(q)
            if fs is not None and len(fs) and max(f[2] for f in fs) / w > 0.14:
                grandes += 1
        return len(quadros) >= 4 and grandes / len(quadros) >= 0.6
    except Exception:
        return False


def cobertura_fala(blocos, total=None):
    """Parte do trecho (0 a 1) que tem legenda."""
    total = total or DUR
    return sum(max(0.0, b["fim"] - b["ini"]) for b in blocos) / total if total else 0.0


def canal_padrao(nome):
    """Canal fora da lista: gameplay com a webcam achada por imagem."""
    return {"nome": nome[:40] or T("Corte", "Clip"), "cor": "#FF7A00", "fundo": "#0B0E14", "camera_pos": "auto"}


def candidatos_auto(topico=None, busca=None, aleatorio=False):
    """Gera (url, canal) de vídeos inéditos, um canal de cada vez em rodízio, para a rodada ter variedade.
    topico: só vídeos cujo título tenha uma dessas palavras (separe com |), como "final|campeonato".
    aleatorio: sem tópico, embaralha canais e vídeos em vez de seguir sempre a mesma ordem.
    busca: além dos canais da lista, procura no YouTube por esse texto (pega também criadores que você não cadastrou)."""
    canais = [c for c in carregar_canais() if c.get("ativo", True)]
    if not canais and not busca:
        return log("nenhum canal ativo")
    vistos = {m["video_id"] for m in ler_fila()}
    try:  # vídeos de cortes removidos no painel não voltam
        vistos |= set(json.loads((BASE / "vistos.json").read_text(encoding="utf-8")))
    except (OSError, ValueError):
        pass
    palavras = [k.strip().lower() for k in (topico or "").split("|") if k.strip()]
    combina = lambda titulo: not palavras or any(k in (titulo or "").lower() for k in palavras)
    n = 15 if palavras else 8  # olha mais fundo no histórico de cada canal quando há tópico; sem tópico, uma amostra para sortear
    giro = len(vistos) % max(len(canais), 1)
    ordem = canais[giro:] + canais[:giro]
    ja = {}
    for m in ler_fila():
        ja[m.get("canal", "")] = ja.get(m.get("canal", ""), 0) + 1
    ordem.sort(key=lambda c: ja.get(c["nome"], 0))  # canais que ainda não têm corte na lista vêm primeiro (variedade)
    if aleatorio or not palavras:
        random.shuffle(ordem)
    if busca and len(vistos) % 2 == 1:
        ordem = []  # em rodadas alternadas, começa pela busca no YouTube
    # Lista os vídeos de todas as fontes ao mesmo tempo (cada yt-dlp leva segundos; um por vez dava minutos).
    pares = [(canal, fonte) for canal in ordem for fonte in canal.get("fontes", [])]

    def _listar(par):
        try:
            return ytdlp("--flat-playlist", "-I", f"1:{n}", "--print", "%(url)s	%(title)s", par[1], timeout=60).splitlines()
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
            return None

    listas = []
    if pares:
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=8) as ex:
            listas = list(ex.map(_listar, pares))
    por_canal = {}  # nome -> vídeos que servem
    for (canal, fonte), linhas in zip(pares, listas):
        if linhas is None:
            log(f"  {canal['nome']}: fonte fora do ar ({fonte})")
            continue
        for linha in linhas:
            url, _, titulo = linha.partition("	")
            if url and not any(v in url for v in vistos) and combina(titulo):
                por_canal.setdefault(canal["nome"], (canal, []))[1].append(url)
    grupos = list(por_canal.values())
    if aleatorio or not palavras:
        for _, urls in grupos:
            random.shuffle(urls)
    while any(urls for _, urls in grupos):  # rodízio: 1º vídeo de cada canal, depois o 2º de cada um...
        for canal, urls in grupos:
            if urls:
                yield urls.pop(0), canal
    if busca:
        buscas = [q.strip() for q in busca.split("|") if q.strip()]
        g = len(vistos) % max(len(buscas), 1)
        buscas = buscas[g:] + buscas[:g]
        por_nome = {c["nome"].lower(): c for c in canais}
        for q in buscas:
            log(f"  procurando no YouTube: {q}")
            try:
                linhas = ytdlp("--flat-playlist", "--print", "%(url)s	%(title)s	%(channel)s", f"ytsearch25:{q}", timeout=90).splitlines()
            except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
                linhas = []
            for linha in linhas:
                url, _, resto = linha.partition("	")
                titulo, _, nome = resto.partition("	")
                if not url or any(v in url for v in vistos) or not combina(titulo):
                    continue
                yield url, por_nome.get((nome or "").lower()) or canal_padrao(nome)


def auto(topico=None, busca=None, quantidade=1, aleatorio=False, legenda=True):
    """Processa até `quantidade` cortes inéditos (um canal de cada vez, em rodízio). Devolve quantos saíram."""
    feitos = 0
    vistos_url = set()
    for url, canal in candidatos_auto(topico, busca, aleatorio) or []:
        if url in vistos_url:
            continue
        vistos_url.add(url)
        log(f"{canal['nome']}:")
        try:
            cortar(url, canal, legenda=legenda)
            feitos += 1
        except (ValueError, subprocess.CalledProcessError) as e:
            log(f"  pulei: {e}")
        if feitos >= max(1, quantidade):
            break
    if not feitos:
        if busca and not getattr(auto, "_segunda", False):
            auto._segunda = True  # a busca não achou nada: varre só a lista de canais
            return auto(topico, None, quantidade, aleatorio, legenda)
        log("nada inédito nesta rodada")
    return feitos


# ---------------------------------------------------------------- live ao vivo
# python clipper.py --live "Meu Canal": espera a live começar, grava em pedaços de 20 s e, a cada JANELA_LIVE,
# acha o momento mais agitado (pelo áudio, comparado com a própria live) e corta enquanto continua gravando.
# Estado em work/live-<canal>.json (o painel lê); para parar: criar work/live-<canal>.parar.

JANELA_LIVE = int(os.environ.get("CLIPPER_JANELA_LIVE", 600))  # analisa a cada 10 min de gravação (variável só para teste)
CAUDA_LIVE = 90          # não analisa os últimos 90 s (o acontecimento pode estar no meio)
SEG_LIVE = 20            # tamanho de cada pedaço gravado


def link_da_live(fonte):
    """Link da transmissão ao vivo a partir do link do canal (Twitch, Kick ou YouTube)."""
    f = str(fonte or "").strip()
    m = re.match(r"https?://(?:www\.)?twitch\.tv/([^/?#]+)", f)
    if m and m.group(1) not in ("videos", "directory"):
        return f"https://www.twitch.tv/{m.group(1)}"
    m = re.match(r"https?://(?:www\.)?kick\.com/([^/?#]+)", f)
    if m:
        return f"https://kick.com/{m.group(1)}"
    m = re.match(r"https?://(?:www\.)?youtube\.com/(@[^/?#]+|channel/[^/?#]+|c/[^/?#]+)", f)
    if m:
        return f"https://www.youtube.com/{m.group(1)}/live"
    return None


def live_no_ar(link):
    """Informações da live se ela estiver no ar agora; None se não estiver."""
    try:
        info = json.loads(ytdlp("-J", "--no-playlist", link, timeout=90))
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired, ValueError):
        return None
    return info if (info.get("live_status") == "is_live" or info.get("is_live")) else None


def rms_por_segundo(arq):
    """Volume de cada segundo de um pedaço gravado."""
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(arq), "-vn", "-ac", "1", "-ar", "4000", "-f", "s16le", "-"],
                         capture_output=True).stdout
    a = np.frombuffer(raw, np.int16).astype(np.float32)
    n = len(a) // 4000
    return [float(np.sqrt((a[i * 4000:(i + 1) * 4000] ** 2).mean())) for i in range(n)]


class GravadorLive:
    """Grava a live em pedaços .ts de SEG_LIVE s (ffmpeg, sem recodificar). Se a conexão cai e a live continua, retoma."""

    def __init__(self, link, pasta):
        self.link, self.pasta = link, pasta
        self.proc, self.rodada, self.pedacos = None, 0, []   # pedacos: {"arq", "ini", "dur"} no tempo da gravação
        self._vistos = set()
        pasta.mkdir(parents=True, exist_ok=True)

    def iniciar(self):
        url = ytdlp("-g", "-f", "best[height<=1080]/best", "--no-playlist", self.link, timeout=90).strip().splitlines()
        if not url:
            raise RuntimeError("não achei o vídeo da live")
        self.rodada += 1
        self.lista = self.pasta / f"lista-{self.rodada}.csv"
        self.proc = subprocess.Popen(
            ["ffmpeg", "-v", "error", "-y", "-i", url[0], "-map", "0:v:0", "-map", "0:a:0?", "-c", "copy",
             "-f", "segment", "-segment_time", str(SEG_LIVE), "-reset_timestamps", "1", "-segment_format", "mpegts",
             "-segment_list", str(self.lista), "-segment_list_type", "csv", "-segment_list_flags", "+live",
             str(self.pasta / f"seg-{self.rodada}-%05d.ts")],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def vivo(self):
        return self.proc is not None and self.proc.poll() is None

    def parar(self):
        if self.vivo():
            self.proc.terminate()
            try:
                self.proc.wait(timeout=15)
            except subprocess.TimeoutExpired:
                self.proc.kill()

    def novos(self):
        """Pedaços que terminaram de gravar desde a última chamada, já com o lugar deles na linha do tempo."""
        saida = []
        if not getattr(self, "lista", None) or not self.lista.exists():
            return saida
        for linha in self.lista.read_text(encoding="utf-8", errors="ignore").splitlines():
            partes = linha.strip().split(",")
            if len(partes) < 3 or partes[0] in self._vistos:
                continue
            try:
                dur = float(partes[2]) - float(partes[1])
            except ValueError:
                continue
            self._vistos.add(partes[0])
            ini = self.pedacos[-1]["ini"] + self.pedacos[-1]["dur"] if self.pedacos else 0.0
            p = {"arq": self.pasta / partes[0], "ini": round(ini, 3), "dur": round(dur, 3)}
            self.pedacos.append(p)
            saida.append(p)
        return saida

    def total(self):
        return self.pedacos[-1]["ini"] + self.pedacos[-1]["dur"] if self.pedacos else 0.0

    def trecho(self, ini, fim, destino):
        """Junta os pedaços que cobrem [ini, fim] num mp4 sem recodificar (segundos, não minutos).
        Começa no início do primeiro pedaço (sempre um quadro-chave: cortar no meio sem recodificar estragava os
        primeiros quadros). Devolve em que segundo do arquivo o momento começa; o render faz o corte exato."""
        usados = [p for p in self.pedacos if p["ini"] + p["dur"] > ini and p["ini"] < fim and p["arq"].exists()]
        if not usados:
            raise RuntimeError("os pedaços desse trecho não estão mais no disco")
        lista = self.pasta / "trecho.txt"
        lista.write_text(chr(10).join(f"file '{p['arq'].resolve().as_posix()}'" for p in usados), encoding="utf-8", newline=chr(10))
        inicio = usados[0]["ini"]
        try:
            run(["ffmpeg", "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", str(lista),
                 "-t", f"{fim - inicio:.2f}", "-c", "copy", "-bsf:a", "aac_adtstoasc", "-movflags", "+faststart", str(destino)])
        except subprocess.CalledProcessError:  # pedaço com áudio estranho: recodifica só o áudio
            run(["ffmpeg", "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", str(lista),
                 "-t", f"{fim - inicio:.2f}", "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", str(destino)])
        return round(ini - inicio, 3)

    def limpar_antes(self, t):
        """Apaga do disco os pedaços que já foram analisados (a live de horas não enche o HD)."""
        for p in self.pedacos:
            if p["ini"] + p["dur"] < t and p["arq"].exists():
                p["arq"].unlink(missing_ok=True)


def momento_da_janela(rms, a, b, ja_cortado_ate):
    """O momento mais agitado da janela [a, b) da gravação, se ele se destaca do resto da live. Devolve o início ou None."""
    r = np.asarray(rms, float)
    if b - a < DUR or len(r) < 120:
        return None
    suave = np.convolve(r, np.ones(10) / 10, "same")                  # agitação em blocos de 10 s
    # compara com o que já passou na live (sem a própria janela: o pico dela sempre passaria do percentil dela mesma)
    ref = suave[30:a] if a - 30 >= 300 else suave[30:b]
    limiar = max(float(np.percentile(ref, 95)), float(np.median(ref)) * 1.8)
    trecho = suave[a:b].copy()
    trecho[:max(0, int(ja_cortado_ate) - a)] = 0                       # não repete o que já virou corte
    if not len(trecho) or float(trecho.max()) < limiar:
        return None
    pico = a + int(np.argmax(trecho))
    ini = max(int(ja_cortado_ate), pico - int(DUR * 0.6), 0)
    x, y = max(0, ini - 5), min(len(r) - 1, ini + 3)                    # começa numa pausa de fala perto dali
    if x < y:
        ini = int(x + np.argmin(np.convolve(r, np.ones(3) / 3, "same")[x:y + 1]))
    return ini


def manter_acordado(ligar=True):
    """Pede ao Windows para não entrar em espera enquanto vigia a live (em espera ele congela gravação e render).
    Fechar a tampa ou apertar o botão de energia ainda põe para dormir."""
    try:
        import ctypes
        ES_CONTINUOUS, ES_SYSTEM_REQUIRED, ES_DISPLAY_REQUIRED = 0x80000000, 0x00000001, 0x00000002
        ctypes.windll.kernel32.SetThreadExecutionState(ES_CONTINUOUS | ((ES_SYSTEM_REQUIRED | ES_DISPLAY_REQUIRED) if ligar else 0))
    except Exception:  # noqa: BLE001  (fora do Windows não precisa)
        pass


RETER_LIVE = 1800  # guarda os últimos 30 min gravados (para "cortar agora os últimos X min")


def vigiar_live(nome_canal, link=None, horas_espera=14.0, legenda=False, apartir=None, assunto=None):
    canais = {c["nome"].lower(): c for c in carregar_canais()}
    canal = canais.get(nome_canal.lower()) or canal_padrao(nome_canal)
    if not link:
        link = next((l for l in (link_da_live(f) for f in canal.get("fontes", [])) if l), None)
    if not link:
        raise SystemExit(f"{canal['nome']}: nenhum link de canal da Twitch, Kick ou YouTube no canais.json")
    slug = re.sub(r"[^a-z0-9]+", "-", canal["nome"].lower()).strip("-")
    estado_arq, parar_arq = BASE / "work" / f"live-{slug}.json", BASE / "work" / f"live-{slug}.parar"
    pedido_arq = BASE / "work" / f"live-{slug}.cortar"  # o painel escreve aqui quantos segundos cortar agora
    parar_arq.unlink(missing_ok=True)
    estado = {"canal": canal["nome"], "link": link, "pid": os.getpid(), "estado": "esperando", "desde": time.time(),
              "gravado_s": 0, "cortes": [], "erro": "", "legenda": legenda,
              "apartir": str(apartir or "").strip(), "assunto": str(assunto or "").strip()}

    def salvar(**k):
        estado.update(k, atualizado=time.time())
        estado_arq.write_text(json.dumps(estado, ensure_ascii=False), encoding="utf-8")

    manter_acordado(True)
    salvar()
    m_hr = re.match(r"^(\d{1,2}):(\d{2})$", str(apartir or "").strip())
    if m_hr:
        import datetime
        agora_dt = datetime.datetime.now()
        alvo_dt = agora_dt.replace(hour=int(m_hr.group(1)), minute=int(m_hr.group(2)), second=0, microsecond=0)
        if (agora_dt - alvo_dt).total_seconds() > 4 * 3600:  # armado à noite para o dia seguinte
            alvo_dt += datetime.timedelta(days=1)
        alvo_ts = alvo_dt.timestamp()
        if time.time() < alvo_ts:
            log(f"aguardando horário {apartir} para começar a vigiar {link} (PC acordado)")
            while time.time() < alvo_ts:
                if parar_arq.exists():
                    manter_acordado(False)
                    salvar(estado="parado", apartir="")
                    return
                manter_acordado(True)
                salvar(estado="esperando", apartir=str(apartir).strip())
                time.sleep(min(15.0, max(1.0, alvo_ts - time.time())))
        salvar(estado="esperando", apartir="")
    log(f"vigiando {link} (espera até {horas_espera:g} h a live começar)")
    limite = time.time() + horas_espera * 3600
    info = None
    while not info:
        if parar_arq.exists():
            manter_acordado(False)
            salvar(estado="parado")
            return
        manter_acordado(True)
        info = live_no_ar(link)
        if info:
            break
        if time.time() > limite:
            manter_acordado(False)
            salvar(estado="sem live", erro=f"a live não começou em {horas_espera:g} h")
            return
        time.sleep(120)
    dia = time.strftime("%Y%m%d-%H%M")  # sessão: pasta e nomes próprios (não pega gravação nem corte de outra vez)
    titulo = info.get("title") or f"Live de {canal['nome']}"
    pasta = BASE / "work" / f"live-{slug}-{dia}"
    for velha in (BASE / "work").glob(f"live-{slug}-*"):  # gravação que sobrou de um vigia encerrado à força (um vigia por canal)
        if velha.is_dir():
            shutil.rmtree(velha, ignore_errors=True)
    grav = GravadorLive(link, pasta)
    grav.iniciar()
    salvar(estado="gravando", titulo=titulo, inicio_live=time.time())
    log(f"live no ar: {titulo[:80]} | gravando em {pasta.name}")
    rms, analisado, cortado_ate, falhas = [], 60.0, 0.0, 0
    terminou = False
    import queue
    import threading
    fila_cortes = queue.Queue()

    def trabalhador():
        """Corta os momentos escolhidos, um por vez, sem travar a gravação nem a escolha dos próximos."""
        while True:
            item = fila_cortes.get()
            if item is None:
                return
            ini, tam, manual = item
            cid = f"{slug}-live{dia}-{int(ini)}" + ("-m" if manual else "")
            src = BASE / "work" / f"fonte-{cid}.mp4"
            try:
                off = grav.trecho(ini, ini + tam, src)
                res = processar_fonte(src, OUT / cid, cid, canal, link, f"live{dia}", int(ini), tam,
                                      "pico de agitação na live ao vivo" if not manual else "cortado à mão na live", titulo,
                                      legenda_do_site=False, legenda=legenda, recorte=(off, off + tam))
                ids = [m["id"] for m in res] if isinstance(res, list) else [res["id"]]
                salvar(cortes=estado["cortes"] + ids, ultimo=time.time())
            except Exception as e:  # noqa: BLE001
                log(f"  não consegui cortar o momento de {int(ini)}s: {e}")
                salvar(erro=str(e)[:200])
            finally:
                estado["cortando"] = max(0, estado.get("cortando", 1) - 1)
                fila_cortes.task_done()

    threading.Thread(target=trabalhador, daemon=True).start()
    relogio = time.time()
    while True:
        agora = time.time()
        if agora - relogio > 180:  # o laço dorme 30 s: um salto grande no relógio = o PC entrou em espera
            log(f"  o PC ficou parado {int(agora - relogio) // 60} min (modo de espera?); a gravação pode ter buracos")
            salvar(erro=f"o PC entrou em espera por {int(agora - relogio) // 60} min: deixe na tomada e com a tampa aberta")
        relogio = agora
        if pedido_arq.exists():  # "cortar agora os últimos X min" (missão longa, final de partida): divide em quantas partes precisar
            try:
                pedido = int(float(pedido_arq.read_text().strip() or 600))
            except ValueError:
                pedido = 600
            pedido_arq.unlink(missing_ok=True)
            total_ = min(grav.total(), len(rms))
            pedido = int(max(30, min(pedido, RETER_LIVE, total_)))
            if total_ > 30:
                log(f"  pedido do painel: cortar os últimos {pedido // 60}min{pedido % 60:02d}s")
                estado["cortando"] = estado.get("cortando", 0) + 1
                fila_cortes.put((max(0.0, total_ - pedido), pedido, True))
                cortado_ate = max(cortado_ate, total_)
                analisado = max(analisado, total_)
        for p in grav.novos():
            # um valor por segundo, alinhado com a linha do tempo (sem isso o erro somava ~1 s por pedaço)
            alvo = int(round(p["ini"] + p["dur"]))
            vals = rms_por_segundo(p["arq"]) or [rms[-1] if rms else 0.0]
            while len(rms) + len(vals) < alvo:
                vals.append(vals[-1])
            rms.extend(vals[:max(0, alvo - len(rms))])
        total = min(grav.total(), len(rms))
        salvar(gravado_s=int(total))
        if terminou:
            pass
        elif parar_arq.exists():
            log("pediram para parar")
            grav.parar()
            terminou = True
            analisado = max(analisado, grav.total())  # parar = não escolhe mais nada; só termina o que já está na fila
        elif not grav.vivo():
            if live_no_ar(link):  # caiu a conexão, a live continua: grava de novo (o buraco fica fora dos cortes)
                falhas += 1
                log("  conexão com a live caiu; retomando")
                try:
                    grav.iniciar()
                except Exception as e:  # noqa: BLE001
                    salvar(erro=str(e)[:200])
                    time.sleep(30)
            else:
                log("a live terminou")
                terminou = True
        fim_janela = total if terminou else total - CAUDA_LIVE
        if fim_janela - analisado >= (DUR if terminou else JANELA_LIVE):
            ini = momento_da_janela(rms, int(analisado), int(fim_janela), cortado_ate)
            if ini is not None:
                tam = duracao_evento(ini, total, rms=rms)
                if not terminou and ini + tam > total - 15:
                    log("  momento forte ainda acontecendo; espero o fim dele")  # analisa de novo no próximo giro
                else:
                    tam = int(min(tam, total - ini))
                    log(f"  momento aos {int(ini) // 3600}h{int(ini) % 3600 // 60:02d}m{int(ini) % 60:02d}s, {tam}s de acontecimento (na fila para cortar)")
                    estado["cortando"] = estado.get("cortando", 0) + 1
                    fila_cortes.put((ini, tam, False))
                    cortado_ate = ini + tam
                    analisado = max(analisado, ini + tam)
                    continue
            if ini is None or terminou:
                analisado = fim_janela
                if fila_cortes.unfinished_tasks == 0:
                    grav.limpar_antes(min(analisado - 120, total - RETER_LIVE))
        if terminou and total - analisado < DUR:
            break
        time.sleep(30)
    if fila_cortes.unfinished_tasks:
        log("  terminando os cortes que ficaram na fila...")
    fila_cortes.join()
    fila_cortes.put(None)
    manter_acordado(False)
    salvar(estado="terminou", gravado_s=int(grav.total()))
    log(f"fim: {len(estado['cortes'])} corte(s) desta live")
    shutil.rmtree(pasta, ignore_errors=True)


def retexto_pasta(pasta_corte):
    """Reanalisa o vídeo e o áudio de um corte pronto para corrigir título, descrição (legenda do post) e hashtags."""
    pasta = Path(pasta_corte).resolve()
    meta = json.loads((pasta / "meta.json").read_text(encoding="utf-8"))
    arq_vid = pasta / (meta.get("arquivo") or "final.mp4")
    if not arq_vid.exists():
        arq_vid = pasta / "base.mp4"
    fala = ""
    leg_p = pasta / "legendas.json"
    if leg_p.exists():
        try:
            fala = " ".join(b.get("texto", "") for b in json.loads(leg_p.read_text(encoding="utf-8")))
        except Exception:  # noqa: BLE001
            pass
    ia = textos_ia("", meta.get("canal") or "Live", fala, src=arq_vid, ini_s=4.2)
    pt = meta.get("parte")
    if pt and pt.get("de", 1) > 1:
        ia["titulo"] = f"{ia['titulo']} (" + T("Parte", "Part") + f" {pt['n']}/{pt['de']})"
        ia["descricao"] = f"{ia['descricao']} " + T(f"Parte {pt['n']} de {pt['de']}. Siga para ver a próxima.", f"Part {pt['n']} of {pt['de']}. Follow for the next one.")
    meta.update(ia)
    (pasta / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
    with trava("fila"):
        fila = ler_fila()
        if any(m.get("id") == meta["id"] for m in fila):
            FILA.write_text(json.dumps([{**m, **ia} if m.get("id") == meta["id"] else m for m in fila], ensure_ascii=False, indent=1), encoding="utf-8")
    gerar_capa(pasta, ia["titulo"], meta.get("cor", "#ff2d95"))
    print(json.dumps(ia, ensure_ascii=False))


def main():
    try:  # no terminal do Windows (cp1252) um emoji no título derrubava o print do resultado no fim
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass
    ap = argparse.ArgumentParser()
    ap.add_argument("url", nargs="?", help="link (YouTube, Twitch, Kick...) ou arquivo de vídeo / link or video file")
    ap.add_argument("--canal", help="nome do canal em canais.json (ou o nome que aparece no vídeo)")
    ap.add_argument("--sem-legenda", "--no-captions", action="store_true", help="corte sem legenda (mais rápido)")
    ap.add_argument("--inicio", type=int, metavar="SEG", help="pula a detecção e corta a partir deste segundo")
    ap.add_argument("--duracao", type=int, metavar="SEG", help="tamanho do acontecimento (padrão: 75 s com --inicio; sem --inicio o bot mede). Acima de 240 s (4 min) sai em partes")
    ap.add_argument("--modo", choices=["auto", "gameplay", "noticia", "preencher"], default="auto", help="força o modo de enquadramento")
    ap.add_argument("--cam-pos", choices=["auto", "top-left", "top-right", "bottom-left", "bottom-right"], default="auto", help="canto da webcam")
    ap.add_argument("--auto", action="store_true")
    ap.add_argument("--live", metavar="CANAL", help="vigia a live ao vivo do canal (canais.json): espera começar, grava e corta os melhores momentos")
    ap.add_argument("--live-link", metavar="URL", help="link da live, se não for o do canais.json")
    ap.add_argument("--esperar", type=float, default=14.0, metavar="HORAS", help="no --live, quanto tempo espera a live começar")
    ap.add_argument("--com-legenda", action="store_true", help="no --live, transcreve e põe legenda (mais lento; padrão: sem legenda)")
    ap.add_argument("--apartir", metavar="HH:MM", help="no --live, espera até este horário (ex.: 07:59) mantendo o PC acordado antes de começar a capturar")
    ap.add_argument("--assunto", metavar="TEXTO", help="no --live, assunto em destaque para títulos e descrições (ex.: final do campeonato)")
    ap.add_argument("--topico", help="no --auto, só vídeos com estas palavras no título (separe com |)")
    ap.add_argument("--busca", help="no --auto, também procura no YouTube por este texto")
    ap.add_argument("--quantidade", type=int, default=1, help="no --auto, quantos cortes fazer na rodada (um canal de cada vez)")
    ap.add_argument("--aleatorio", action="store_true", help="no --auto, sorteia canais e vídeos em vez de seguir a ordem")
    ap.add_argument("--legenda", metavar="PASTA", help="requeima legenda após editar legendas.json")
    ap.add_argument("--rerender", metavar="PASTA", help="re-renderiza corte com layout atualizado em meta.json")
    ap.add_argument("--qualidade", choices=["rapido", "normal", "maximo"], default="normal", help="qualidade do --rerender")
    ap.add_argument("--rastro", metavar="PASTA", help="calcula o rastreio (acao ou rosto) para o editor; imprime JSON")
    ap.add_argument("--tipo", choices=["acao", "rosto"], default="acao")
    ap.add_argument("--sincronia", metavar="PASTA", help="mede o atraso da legenda em relação à voz (JSON)")
    ap.add_argument("--legendar", metavar="PASTA", help="refaz a legenda de um corte e imprime em JSON")
    ap.add_argument("--retexto", metavar="PASTA", help="reanalisa vídeo e áudio do corte para refazer título e descrição")
    ap.add_argument("--fonte", metavar="PASTA", help="prepara o trecho de origem para o editor do painel (imprime JSON)")
    a = ap.parse_args()

    if a.sincronia:
        return melhor_atraso(a.sincronia)
    if a.retexto:
        return retexto_pasta(a.retexto)
    if a.legendar:
        return legendar_pasta(a.legendar)
    if a.fonte:
        return preparar_edicao(a.fonte)
    if a.rastro:
        return preparar_rastro(a.rastro, a.tipo)
    if a.rerender:
        return rerenderizar_pasta(a.rerender, a.qualidade)
    if a.legenda:
        return queimar_legenda(a.legenda)
    if a.live:
        return vigiar_live(a.live, a.live_link, a.esperar, legenda=a.com_legenda, apartir=a.apartir, assunto=a.assunto)
    if a.auto:
        return auto(a.topico, a.busca, max(1, min(a.quantidade, 8)), a.aleatorio, not a.sem_legenda)
    if not a.url:
        ap.error("passe uma URL, --auto, --legenda ou --rerender")

    canais = {c["nome"].lower(): c for c in carregar_canais()}
    canal = canais.get((a.canal or "").lower()) or canal_padrao(a.canal or "")
    modo = None if a.modo == "auto" else a.modo
    res = cortar(a.url, canal, a.inicio, modo=modo, cam_pos=a.cam_pos, duracao=a.duracao, legenda=not a.sem_legenda)
    print(json.dumps(res, ensure_ascii=False, indent=1))


def _executar():
    faltam = [x for x in ("ffmpeg", "ffprobe") if not shutil.which(x)]
    if faltam and not {"-h", "--help"} & set(sys.argv):
        raise SystemExit(f"Falta / missing: {', '.join(faltam)}. Rode / run: python configurar.py --verificar")
    try:
        main()
    except subprocess.CalledProcessError as e:
        detalhe = (e.stderr or "").strip() if isinstance(e.stderr, str) else ""
        raise SystemExit(f"\nErro ao rodar / error running {Path(str(e.cmd[0])).name}.\n{detalhe[-800:]}\n"
                         "Diagnóstico / diagnostics: python configurar.py --verificar")
    except ValueError as e:
        raise SystemExit(f"\nNão deu para cortar / could not clip: {e}")
    except KeyboardInterrupt:
        raise SystemExit("\nInterrompido / stopped.")


if __name__ == "__main__":
    _executar()

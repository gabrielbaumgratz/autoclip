# AutoClip

**Português** · [English](README.en.md)

![AutoClip](docs/img/banner-pt.png)

## Sobre

O AutoClip transforma vídeos longos e lives em cortes verticais (9:16) com legenda, título, hashtags, capa e a sua marca. Roda no seu computador (Windows, Linux ou macOS) ou no GitHub Actions.

## Sumário

[Demonstração](#demonstração) · [Como funciona](#como-funciona) · [Instalar](#instalar) · [Usar](#usar) · [Sua marca](#sua-marca) · [Canais](#canais) · [GitHub Actions](#github-actions) · [Problemas comuns](#problemas-comuns) · [Privacidade](#privacidade) · [Uso responsável](#uso-responsável)

## Demonstração

![Os quatro formatos em movimento](docs/video/demo-pt.gif)

![Formatos](docs/img/formatos-pt.png)

As imagens usam um vídeo de teste desenhado por código (`demo.py`). [Ver em MP4](docs/video/demo-pt.mp4).

## Como funciona

![Etapas](docs/img/fluxo-pt.png)

## Instalar

![Animação da instalação](docs/video/instalar-pt.gif)

[Vídeo em MP4](docs/video/instalar-pt.mp4). O terminal do vídeo é uma animação ilustrativa, com a saída resumida.

### Windows 10 ou 11

1. Nesta página: **Code > Download ZIP** e extraia a pasta.
2. Dê dois cliques em `instalar.bat`. Ele instala o que faltar (Python, FFmpeg e Deno, pelo `winget`) e as bibliotecas.
3. Responda o assistente: idioma, seu @, site e a chave do Gemini.
4. Teste: abra o terminal na pasta e rode

```powershell
.\autoclip.bat demo
```

### Linux e macOS

Instale o Python 3.10+, o FFmpeg e o [Deno](https://docs.deno.com/runtime/). Depois:

```sh
sh instalar.sh
.venv/bin/python demo.py
```

### Chave do Gemini (gratuita)

1. Abra <https://aistudio.google.com/apikey> e entre com uma conta Google.
2. Clique em **Criar chave de API**.
3. Cole no assistente (`autoclip.bat configurar`).

Sem chave o AutoClip ainda corta e enquadra, e usa as legendas automáticas do YouTube quando existem. Com a chave ele também escolhe o momento pela fala, transcreve, traduz e escreve título, descrição e hashtags. O plano gratuito tem limite diário.

## Usar

No Linux e macOS, troque `.\autoclip.bat` por `.venv/bin/python clipper.py`.

```powershell
.\autoclip.bat "https://www.youtube.com/watch?v=SEU_VIDEO"
```

```powershell
.\autoclip.bat "C:\Videos\minha-live.mp4" --canal "Meu Canal"
```

Ou dê dois cliques em `autoclip.bat` e cole o link.

| Opção | O que faz |
|---|---|
| `--inicio 600` | começa no segundo 600 |
| `--duracao 90` | tamanho do corte em segundos (acima de 240 sai em partes) |
| `--modo gameplay`, `noticia` ou `preencher` | força o enquadramento (`preencher` ocupa a tela toda) |
| `--cam-pos top-left` | canto da webcam |
| `--sem-legenda` | mais rápido, sem legenda |
| `--auto` | corta um vídeo novo dos canais ativos |
| `--live "Nome" --live-link URL` | acompanha uma live e corta enquanto ela acontece |

Cada corte fica em `saida/<id>/`: `final.mp4`, `capa.jpg`, `legendas.json` e `meta.json` (título, descrição, hashtags).

Errou uma palavra? Edite `legendas.json` e rode:

```powershell
.\autoclip.bat --legenda saida/ID_DO_CORTE
```

Para mudar o enquadramento, edite `layout` no `meta.json` e use `--rerender saida/ID_DO_CORTE`.

## Sua marca

Edite `marca.json`:

| Campo | Para que serve |
|---|---|
| `idioma` | `pt` ou `en`: idioma das legendas, títulos e textos do vídeo |
| `arroba` | aparece como "Siga @voce" |
| `site` | seu endereço |
| `chamada_criador`, `chamada_seguir` | `null` usa o texto padrão, `""` esconde |
| `logo` | PNG transparente em `template/logo.png` (opcional) |

## Canais

`canais.json` guarda os canais do modo automático. Troque `SEU_CANAL`, ajuste a cor e mude `ativo` para `true`.

## GitHub Actions

1. Faça um fork.
2. Em **Settings > Secrets and variables > Actions**, crie `GEMINI_API_KEY`.
3. Na aba **Actions**, abra **cortes** e clique em **Run workflow**.

Os cortes ficam como artefato por 1 dia. Em repositório público, outras pessoas com conta no GitHub podem baixá-los; use um repositório privado se isso importar. O YouTube costuma bloquear os servidores do GitHub: rodar no seu computador é mais confiável.

## Problemas comuns

Comece por:

```powershell
.\autoclip.bat configurar --verificar
```

| Problema | Solução |
|---|---|
| "ffmpeg não encontrado" logo após instalar | feche o terminal e abra outro |
| YouTube pede para confirmar que não é robô | atualize rodando `instalar.bat` de novo; tente outra rede |
| Sem legendas | confira a chave do Gemini e o limite diário |
| Webcam no lugar errado | use `--cam-pos` |
| Render lento ou com erro na placa de vídeo | defina a variável `CLIPPER_CODIFICADOR=x264` |

As mensagens do motor no terminal são em português; o instalador e a verificação são bilíngues.

## Privacidade

O vídeo é processado no seu computador. Com chave configurada, trechos de áudio, quadros e textos são enviados ao Google (Gemini) e, se usar, o áudio vai à Groq. As chaves ficam no `.env`, que o Git ignora.

## Uso responsável

Corte apenas vídeos seus ou com autorização do dono, e respeite os termos de cada plataforma.

## Licença

[MIT](LICENSE). Fontes Outfit e Archivo: SIL Open Font License (`template/OFL-*.txt`). Detector de rosto YuNet: [OpenCV Zoo](https://github.com/opencv/opencv_zoo).

"""Testes rápidos, sem internet nem chave: python -m unittest discover tests"""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import clipper as c  # noqa: E402
import configurar  # noqa: E402


class Basico(unittest.TestCase):
    def test_agrupa_ate_tres_palavras(self):
        palavras = [{"word": w, "start": i * 0.4, "end": i * 0.4 + 0.3} for i, w in enumerate("a b c d e".split())]
        self.assertEqual([b["texto"] for b in c.agrupar(palavras)], ["a b c", "d e"])

    def test_idioma_muda_os_textos(self):
        with mock.patch.dict(os.environ, {"AUTOCLIP_IDIOMA": "en"}):
            self.assertEqual(c.T("sim", "yes"), "yes")
        with mock.patch.dict(os.environ, {"AUTOCLIP_IDIOMA": "pt"}):
            self.assertEqual(c.T("sim", "yes"), "sim")

    def test_sem_logo_o_video_sai_sem_logo(self):
        with mock.patch.object(c, "arquivo_marca", return_value=None):
            m = c.marca_do_layout({"marca": {"simbolo_barra": True}})
        self.assertFalse(m["logo"]["mostrar"])
        self.assertFalse(m["simbolo"])

    def test_sem_chave_usa_texto_padrao(self):
        with mock.patch.object(c, "env", return_value=""):
            r = c.textos_ia("Final do campeonato", "Meu Canal")
        self.assertEqual(r["titulo"], "Final do campeonato")
        self.assertIn("#MeuCanal".lower(), r["hashtags"][0].lower())

    def test_env_novo_preserva_comentarios(self):
        with tempfile.TemporaryDirectory() as d:
            env = Path(d) / ".env"
            env.write_text("# nota\nGEMINI_API_KEY=\nOUTRA=1\n", encoding="utf-8")
            with mock.patch.object(configurar, "ENV", env):
                configurar.gravar_env({"GEMINI_API_KEY": "abc"})
                self.assertEqual(configurar.ler_env(), {"GEMINI_API_KEY": "abc", "OUTRA": "1"})
            self.assertIn("# nota", env.read_text(encoding="utf-8"))

    def test_corta_arquivo_local(self):
        with tempfile.TemporaryDirectory() as d:
            video = Path(d) / "meu video.mp4"
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=s=640x360:r=30:d=12",
                            "-f", "lavfi", "-i", "sine=d=12", "-shortest", "-pix_fmt", "yuv420p", str(video)], check=True)
            saida = Path(d) / "saida"
            with mock.patch.object(c, "OUT", c.BASE / "work" / "teste-saida"), \
                    mock.patch.object(c, "FILA", c.BASE / "work" / "teste-saida" / "fila.json"), \
                    mock.patch.object(c, "env", return_value=""):
                meta = c.cortar(str(video), c.canal_padrao("Teste"), legenda=False)
                final = c.OUT / meta["id"] / "final.mp4"
                self.assertEqual(c.sonda(final)[:2], (1080, 1920))
            self.assertFalse(saida.exists())


if __name__ == "__main__":
    unittest.main()

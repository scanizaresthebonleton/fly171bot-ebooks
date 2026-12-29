import json
import unittest
from email import policy
from email.parser import BytesParser
from io import BytesIO
from unittest.mock import patch

from telegram_api import Telegram


class TesteTelegramApi(unittest.TestCase):
    def test_foto_pix_usa_multipart_com_png_e_botoes(self):
        telegram = Telegram("123:token-teste")
        png = b"\x89PNG\r\nimagem-teste"
        botoes = [[{"text": "Copiar Pix", "copy_text": {"text": "PIX-TESTE"}}]]
        with patch("telegram_api.urlopen", return_value=BytesIO(b'{"ok":true,"result":{}}')) as abrir:
            telegram.enviar_foto(10, png, "<b>Pix</b>", botoes)

        requisicao = abrir.call_args.args[0]
        self.assertTrue(requisicao.full_url.endswith("/sendPhoto"))
        tipo = requisicao.get_header("Content-type")
        dados = BytesParser(policy=policy.default).parsebytes(
            f"Content-Type: {tipo}\r\n\r\n".encode() + requisicao.data
        )
        campos = {
            parte.get_param("name", header="content-disposition"): parte.get_payload(decode=True)
            for parte in dados.iter_parts()
        }
        self.assertEqual(campos["photo"], png)
        self.assertEqual(campos["chat_id"], b"10")
        self.assertEqual(campos["caption"], b"<b>Pix</b>")
        self.assertEqual(json.loads(campos["reply_markup"]), {"inline_keyboard": botoes})

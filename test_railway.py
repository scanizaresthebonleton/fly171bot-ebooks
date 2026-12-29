import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from railway_start import configurar, pagina_de_configuracao


class TesteRailway(unittest.TestCase):
    def test_deploy_inicial_aguarda_configuracao(self):
        cliente = pagina_de_configuracao().test_client()
        self.assertEqual(cliente.get("/healthz").status_code, 200)
        self.assertIn(b"Loja em prepara", cliente.get("/").data)
        self.assertEqual(cliente.post("/comprar/pacote-exemplo").status_code, 404)

    def test_catalogo_real_requer_volume_no_railway(self):
        ambiente = {
            "RAILWAY_ENVIRONMENT_ID": "ambiente-teste",
            "TELEGRAM_BOT_TOKEN": "123:token-teste",
            "GLADEPAY_API_KEY": "gp_live_chave_teste",
            "BOT_CATALOGO_JSON": "[]",
        }
        with patch.dict(os.environ, ambiente, clear=True):
            with self.assertRaisesRegex(ValueError, "volume persistente"):
                configurar()

    def test_configuracao_aceita_canal_privado_e_usa_banco_no_volume(self):
        with tempfile.TemporaryDirectory() as pasta:
            ambiente = {
                "RAILWAY_ENVIRONMENT_ID": "ambiente-teste",
                "RAILWAY_VOLUME_MOUNT_PATH": pasta,
                "TELEGRAM_BOT_TOKEN": "123:token-teste",
                "GLADEPAY_API_KEY": "gp_live_chave_teste",
                "BOT_CATALOGO_JSON": json.dumps(
                    [{"id": "ebooks", "titulo": "Biblioteca", "valor": 2000, "grupo": -1001234}]
                ),
            }
            with patch.dict(os.environ, ambiente, clear=True), patch("railway_start.Telegram") as api:
                api.return_value.chamar.side_effect = [
                    {"id": 123, "username": "BibliotecaBot"},
                    {"status": "administrator", "can_invite_users": True},
                    {"type": "channel"},
                ]
                cliente = configurar().test_client()
                self.assertEqual(cliente.get("/").location, "https://t.me/BibliotecaBot")
                compra = cliente.post("/comprar/ebooks")
                self.assertEqual(compra.status_code, 303)
                self.assertEqual(compra.location, "https://t.me/BibliotecaBot")
                self.assertTrue(Path(pasta, "vendas.sqlite3").is_file())


if __name__ == "__main__":
    unittest.main()

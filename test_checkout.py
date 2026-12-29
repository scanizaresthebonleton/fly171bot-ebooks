import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from bot import Bot, Produto
from pagamentos import Cobranca, Confirmacao, ErroGateway
from pedidos import Pedidos
from vendas import Vendas
from web import PixDeDemonstracao, criar_app


class TesteCheckout(unittest.TestCase):
    def setUp(self):
        pasta = tempfile.TemporaryDirectory()
        self.addCleanup(pasta.cleanup)
        self.banco = Path(pasta.name) / "loja.sqlite3"
        self.pedidos = Pedidos(self.banco)
        self.addCleanup(self.pedidos.fechar)
        self.vendas = Vendas(self.pedidos)
        self.produto = Produto("ebooks", "Biblioteca", 1990, -1001234)
        self.produtos = {self.produto.id: self.produto}
        self.gateway = Mock()
        self.gateway.criar.return_value = Cobranca("GP0001", "000201-PIX-DE-TESTE")
        self.telegram = Mock()
        self.telegram.chamar.return_value = {"invite_link": "https://t.me/+convite-teste"}
        self.bot = Bot(self.telegram, self.pedidos, self.produtos, self.gateway, vendas=self.vendas)
        self.cliente = criar_app(
            produtos=self.produtos, banco=self.banco, gateway=self.gateway,
            usuario_bot="BibliotecaBot",
        ).test_client()

    def comprar(self):
        pagina = self.cliente.post("/comprar/ebooks", follow_redirects=True)
        self.assertEqual(pagina.status_code, 200)
        chave = re.search(r"start=pix_([A-Za-z0-9_-]+)", pagina.get_data(as_text=True))[1]
        return pagina.request.path, chave

    def conectar(self, chave, comprador):
        self.bot.receber(
            {"message": {"chat": {"id": comprador, "type": "private"}, "text": f"/start pix_{chave}"}}
        )

    def confirmacao(self, caminho, *, status="pago", valor=1990, referencia=None):
        venda = self.vendas.obter(caminho.split("/")[-1])
        self.gateway.consultar.return_value = Confirmacao(
            "GP0001", valor, "BRL", status, referencia or venda["id"]
        )
        with self.vendas.db:
            self.vendas.db.execute("UPDATE vendas SET consultado = 0 WHERE id = ?", (venda["id"],))
        self.bot.revisar()

    def test_checkout_mostra_qr_e_entrega_uma_vez_ao_comprador(self):
        caminho, chave = self.comprar()
        self.conectar(chave, comprador=10)
        self.conectar(chave, comprador=99)
        self.assertEqual(self.telegram.enviar.call_args.args, (99, "Esse link de compra está indisponível."))
        pagina = self.cliente.post(f"{caminho}/pix", follow_redirects=True)
        self.assertIn(b"000201-PIX-DE-TESTE", pagina.data)
        self.assertTrue(self.cliente.get(f"{caminho}/qr.png").data.startswith(b"\x89PNG"))
        self.cliente.post(f"{caminho}/pix")
        self.gateway.criar.assert_called_once()

        self.confirmacao(caminho)
        estado = self.cliente.get(f"{caminho}/status").json
        self.assertEqual(estado, {"estado": "pago", "conectado": True})
        convite = self.telegram.enviar.call_args.args
        self.assertEqual(convite[0], 10)
        self.assertEqual(convite[2][0][0]["url"], "https://t.me/+convite-teste")
        self.bot.revisar()
        self.telegram.chamar.assert_called_once_with(
            "createChatInviteLink", chat_id=self.produto.grupo, creates_join_request=True,
        )
        self.conectar(chave, comprador=10)
        self.telegram.chamar.assert_called_once()

    def test_pagamento_pode_ser_resgatado_depois_da_confirmacao(self):
        caminho, chave = self.comprar()
        self.cliente.post(f"{caminho}/pix")
        self.confirmacao(caminho)
        self.telegram.chamar.assert_not_called()
        self.conectar(chave, comprador=10)
        self.assertEqual(self.telegram.enviar.call_args.args[0], 10)
        self.assertIn("Pix confirmado", self.telegram.enviar.call_args.args[1])

    def test_transacao_divergente_nao_libera_convite(self):
        caminho, chave = self.comprar()
        self.cliente.post(f"{caminho}/pix")
        self.conectar(chave, comprador=10)
        self.confirmacao(caminho, valor=50)
        self.confirmacao(caminho, referencia="outro-pedido")
        self.telegram.chamar.assert_not_called()
        self.assertEqual(self.cliente.get(f"{caminho}/status").json["estado"], "pendente")

    def test_cobranca_retentada_preserva_referencia(self):
        caminho, _chave = self.comprar()
        self.gateway.criar.side_effect = [
            ErroGateway("Pix temporariamente indisponível"), Cobranca("GP0001", "PIX")
        ]
        self.cliente.post(f"{caminho}/pix")
        self.assertEqual(self.cliente.get(f"{caminho}/status").json["estado"], "criando")
        with self.vendas.db:
            self.vendas.db.execute("UPDATE vendas SET consultado = 0")
        self.cliente.post(f"{caminho}/pix")
        self.assertEqual(self.cliente.get(f"{caminho}/status").json["estado"], "pendente")
        primeira, segunda = self.gateway.criar.call_args_list
        self.assertEqual(primeira, segunda)

    def test_simulacao_nao_pode_confirmar_um_pagamento_real(self):
        caminho, _chave = self.comprar()
        self.assertEqual(self.cliente.post(f"{caminho}/pagar-teste").status_code, 404)
        demo = criar_app(
            produtos=self.produtos, banco=self.banco.with_name("demo.sqlite3"),
            gateway=PixDeDemonstracao(), simulacao=True,
        ).test_client()
        url = demo.post("/comprar/ebooks").location
        demo.post(f"{url}/conectar-teste")
        demo.post(f"{url}/pix")
        demo.post(f"{url}/pagar-teste")
        self.assertEqual(demo.get(f"{url}/status").json, {"estado": "pago", "conectado": True})

    def test_bot_mostra_qr_do_valor_certo_e_libera_convite_apos_liquidacao(self):
        bot = Bot(
            self.telegram, self.pedidos, self.produtos, self.gateway,
            vendas=self.vendas, venda_direta=True,
        )
        self.gateway.criar.return_value = Cobranca(
            "GP0001", "000201-PIX-DE-TESTE", expira_em="2026-12-28T22:35:00Z",
        )
        conversa = {"chat": {"id": 10, "type": "private"}}
        bot.receber({"message": {**conversa, "text": "/start"}})
        self.assertIn("R$ 19,90", self.telegram.enviar.call_args.args[2][0][0]["text"])
        bot.receber({"message": {**conversa, "text": "/pix 16"}})
        self.gateway.criar.assert_not_called()
        bot.receber({"message": {**conversa, "text": "/pix"}})
        pedido = self.pedidos.listar(10)[0]
        self.gateway.criar.assert_called_once_with(pedido["id"], 1990, "Biblioteca")
        comprador, png, legenda, botoes = self.telegram.enviar_foto.call_args.args
        self.assertEqual(comprador, 10)
        self.assertTrue(png.startswith(b"\x89PNG"))
        self.assertIn("R$ 19,90", legenda)
        self.assertIn("000201-PIX-DE-TESTE", legenda)
        self.assertEqual(botoes[0][0]["copy_text"]["text"], "000201-PIX-DE-TESTE")
        self.telegram.chamar.assert_not_called()

        self.gateway.consultar.return_value = Confirmacao(
            "GP0001", 1990, "BRL", "pago", pedido["id"]
        )
        bot.revisar()
        self.telegram.chamar.assert_called_once_with(
            "createChatInviteLink", chat_id=self.produto.grupo, creates_join_request=True,
        )
        self.assertIn("Pix confirmado", self.telegram.enviar.call_args.args[1])

    def test_bot_acompanha_pix_registrado_antes_do_codigo_estar_disponivel(self):
        bot = Bot(
            self.telegram, self.pedidos, self.produtos, self.gateway,
            vendas=self.vendas, venda_direta=True,
        )
        self.gateway.criar.return_value = Cobranca("GP0001", None)
        comando = {"message": {"chat": {"id": 10, "type": "private"}, "text": "/pix"}}
        bot.receber(comando)
        pedido = self.pedidos.listar(10)[0]
        self.assertEqual(pedido["cobranca"], "GP0001")
        self.assertIn("aguardando o provedor", self.telegram.enviar.call_args.args[1])
        self.telegram.enviar_foto.assert_not_called()

        self.gateway.consultar.return_value = Confirmacao(
            "GP0001", 1990, "BRL", "pendente", pedido["id"], "PIX-DA-MESMA-COBRANCA",
        )
        bot.revisar()
        self.assertIn("PIX-DA-MESMA-COBRANCA", self.telegram.enviar_foto.call_args.args[2])
        bot.receber(comando)
        self.gateway.criar.assert_called_once()
        self.telegram.chamar.assert_not_called()

    def test_bot_emite_novo_pix_uma_vez_e_concilia_as_duas_cobrancas(self):
        bot = Bot(
            self.telegram, self.pedidos, self.produtos, self.gateway,
            vendas=self.vendas, venda_direta=True,
        )
        self.gateway.criar.side_effect = [
            Cobranca("GP0001", None), Cobranca("GP0002", "PIX-NOVO"),
        ]
        chat = {"id": 10, "type": "private"}
        bot.receber({"message": {"chat": chat, "text": "/pix"}})
        antigo = self.pedidos.listar(10)[0]
        botao_novo = self.telegram.enviar.call_args.args[2][-1][0]
        self.assertEqual(botao_novo["text"], "Gerar novo Pix · R$ 19,90")
        clique = {
            "callback_query": {
                "id": "clique-1", "from": {"id": 10}, "message": {"chat": chat},
                "data": botao_novo["callback_data"],
            },
        }

        bot.receber(clique)
        novo = self.pedidos.listar(10)[0]
        self.assertEqual(novo["cobranca"], "GP0002")
        self.assertNotEqual(antigo["id"], novo["id"])
        self.assertEqual(self.pedidos.obter(antigo["id"])["estado"], "substituido")
        self.gateway.consultar.return_value = Confirmacao("GP0002", 1990, "BRL", "pendente", novo["id"])
        bot.receber(clique)
        self.assertEqual(self.gateway.criar.call_count, 2)

        self.gateway.consultar.return_value = Confirmacao("GP0001", 1990, "BRL", "pago", antigo["id"])
        bot.revisar()
        self.assertEqual(self.pedidos.obter(antigo["id"])["estado"], "pago")
        self.assertEqual(self.pedidos.obter(novo["id"])["estado"], "substituido")
        self.assertIn("Pix confirmado", self.telegram.enviar.call_args.args[1])

        self.gateway.consultar.return_value = Confirmacao("GP0002", 1990, "BRL", "pago", novo["id"])
        self.pedidos.atualizar(novo["id"], consultado=0)
        bot.revisar()
        self.assertEqual(self.pedidos.obter(novo["id"])["estado"], "pago_duplicado")
        convites = [c for c in self.telegram.chamar.call_args_list if c.args[0] == "createChatInviteLink"]
        self.assertEqual(len(convites), 1)


if __name__ == "__main__":
    unittest.main()

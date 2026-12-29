import io
import json
import unittest
from unittest.mock import Mock

from gladepay import API, GladePay
from pagamentos import ErroGateway


def resposta(dados):
    return io.BytesIO(json.dumps(dados).encode())


class TesteGladePay(unittest.TestCase):
    def test_pix_copia_e_cola_independe_da_url_do_checkout(self):
        gateway = GladePay("gp_live_chave_teste")
        gateway._requisitar = Mock(
            return_value={
                "ok": True,
                "publicId": "GP123",
                "qrCodeText": "000201-PIX-DE-TESTE",
                "amountCents": 1990,
            }
        )
        cobranca = gateway.criar("pedido-1", 1990, "Acesso VIP")
        self.assertEqual(cobranca.copia_e_cola, "000201-PIX-DE-TESTE")
        self.assertIsNone(cobranca.checkout_url)

    def setUp(self):
        self.gateway = GladePay("gp_live_chave_de_teste")
        self.gateway.cliente = Mock()
        self.deposito = {
            "id": "GP0001",
            "reference": "pedido-1",
            "type": "DEPOSIT",
            "amountCents": 1990,
            "refundedCents": 0,
            "status": "SETTLED",
            "cryptoCurrency": None,
        }

    def test_reutiliza_referencia_depois_de_resposta_ambigua(self):
        self.gateway.cliente.open.side_effect = [
            resposta({"error": "Cobrança ainda indisponível"}),
            resposta({"rows": []}),
            resposta(
                {
                    "ok": True,
                    "publicId": "GP0001",
                    "amountCents": 1990,
                    "qrCodeText": "pix-teste",
                    "checkoutUrl": "https://app.hubgladepay.com/checkout/token-de-teste",
                }
            ),
        ]
        with self.assertRaises(ErroGateway):
            self.gateway.criar("pedido-1", 1990, "Ebooks")
        cobranca = self.gateway.criar("pedido-1", 1990, "Ebooks")
        self.assertEqual(cobranca.id, "GP0001")
        self.assertEqual(cobranca.copia_e_cola, "pix-teste")
        primeira, _, segunda = [item.args[0] for item in self.gateway.cliente.open.call_args_list]
        self.assertEqual(primeira.full_url, f"{API}/deposito")
        self.assertEqual(primeira.get_method(), "POST")
        self.assertEqual(primeira.data, segunda.data)
        self.assertEqual(json.loads(primeira.data)["reference"], "pedido-1")

    def test_resposta_ambigua_preserva_a_cobranca_encontrada_pela_referencia(self):
        self.gateway.cliente.open.side_effect = [
            resposta({"error": "Cobrança ainda indisponível"}),
            resposta({
                "rows": [
                    {**self.deposito, "reference": "outro-pedido"},
                    {**self.deposito, "status": "CREATED"},
                ],
            }),
        ]
        cobranca = self.gateway.criar("pedido-1", 1990, "Ebooks")
        self.assertEqual(cobranca.id, "GP0001")
        self.assertIsNone(cobranca.copia_e_cola)

    def test_codigo_pix_pode_ficar_disponivel_so_depois_da_consulta(self):
        self.gateway.cliente.open.side_effect = [
            resposta({**self.deposito, "status": "CREATED"}),
            resposta({"status": "CREATED"}),
            resposta({**self.deposito, "status": "CREATED", "pixCode": "pix-recuperado"}),
        ]
        confirmacao = self.gateway.consultar("GP0001")
        self.assertEqual(confirmacao.status, "pendente")
        self.assertEqual(confirmacao.copia_e_cola, "pix-recuperado")

    def test_consulta_detalhe_apos_confirmacao_de_status(self):
        self.gateway.cliente.open.side_effect = [
            resposta({**self.deposito, "status": "CREATED"}),
            resposta({"status": "SETTLED"}),
            resposta(self.deposito),
        ]
        confirmacao = self.gateway.consultar("GP0001")
        self.assertEqual(confirmacao.status, "pago")
        self.assertEqual(confirmacao.valor_centavos, 1990)
        self.assertEqual(confirmacao.referencia, "pedido-1")
        destinos = [item.args[0].full_url for item in self.gateway.cliente.open.call_args_list]
        self.assertEqual(
            destinos,
            [f"{API}/transacoes/GP0001", f"{API}/deposito/status?txId=GP0001",
             f"{API}/transacoes/GP0001"],
        )

    def test_pix_recebido_sem_liquidacao_permanece_pendente(self):
        self.gateway.cliente.open.return_value = resposta({**self.deposito, "status": "PAID"})
        self.assertEqual(self.gateway.consultar("GP0001").status, "pendente")

    def test_estorno_parcial_cancela_a_confirmacao(self):
        self.gateway.cliente.open.return_value = resposta({**self.deposito, "refundedCents": 100})
        self.assertEqual(self.gateway.consultar("GP0001").status, "cancelado")

    def test_rejeita_transacao_de_outro_tipo_ou_identificador(self):
        for campos in ({"type": "WITHDRAWAL"}, {"id": "GP0002"}, {"cryptoCurrency": "BTC"}):
            with self.subTest(campos=campos):
                self.gateway.cliente.open.return_value = resposta({**self.deposito, **campos})
                with self.assertRaises(ErroGateway):
                    self.gateway.consultar("GP0001")


if __name__ == "__main__":
    unittest.main()

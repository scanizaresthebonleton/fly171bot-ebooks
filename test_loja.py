import json
import os
import re
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import Mock, patch

from bot import Bot, Produto
from carteira import Carteira
from pagamentos import Cobranca, Confirmacao
from pedidos import Pedidos


class TesteLoja(unittest.TestCase):
    def setUp(self):
        pasta = tempfile.TemporaryDirectory()
        self.addCleanup(pasta.cleanup)
        self.pedidos = Pedidos(Path(pasta.name) / "loja.sqlite3")
        self.addCleanup(self.pedidos.fechar)
        self.carteira = Carteira(self.pedidos)
        self.telegram = Mock()
        self.gateway = Mock()
        with patch.dict(os.environ, {"BOT_ADMIN_ID": "10"}):
            self.bot = Bot(self.telegram, self.pedidos, {}, self.gateway,
                           venda_direta=True, carteira=self.carteira)

    def mensagem(self, comprador, **campos):
        self.bot.receber({"message": {"chat": {"type": "private", "id": comprador}, **campos}})

    def clique(self, comprador, acao):
        self.bot.receber({"callback_query": {
            "id": "clique",
            "from": {"id": comprador},
            "message": {"chat": {"id": comprador, "type": "private"}},
            "data": acao,
        }})

    def test_admin_cadastra_ebook_uma_vez_pelo_telegram(self):
        self.clique(99, "adm-add")
        self.assertIn("reservado", self.telegram.enviar.call_args.args[1])
        self.clique(10, "adm-add")
        self.mensagem(10, document={"file_name": "leitura.epub", "file_id": "ID-DO-EBOOK"})
        self.mensagem(10, text="Leitura de teste")
        self.mensagem(10, text="19,90")
        self.assertIn("preço inteiro", self.telegram.enviar.call_args.args[1])
        self.mensagem(10, text="20")
        confirmar = self.telegram.enviar.call_args.args[2][0][0]["callback_data"]
        self.clique(10, confirmar)
        self.clique(10, confirmar)
        produtos = self.carteira.produtos()
        self.assertEqual(len(produtos), 1)
        self.assertEqual(produtos[0]["valor"], 2000)
        self.assertEqual(produtos[0]["arquivo"], "ID-DO-EBOOK")

    def test_admin_edita_ficha_entregue_em_texto_apenas_apos_a_compra(self):
        self.clique(10, "adm-ficha")
        _, texto, botoes = self.telegram.enviar.call_args.args
        self.assertEqual(botoes[0][0]["text"], "⚠️ Editar aviso")
        self.assertEqual(
            [linha[0]["text"] for linha in botoes[1:11]],
            ["💳", "🔢", "📅", "🔐", "🏳️", "🏦", "🏅", "👤", "👤", "🪪"],
        )
        self.assertNotIn("Título", texto)
        self.assertNotIn("Opcional", texto)
        codigo = self.bot.loja.sessoes[10]["codigo"]
        self.clique(10, f"adm-campo:{codigo}:idioma")
        self.mensagem(10, text="Banco | 1234")
        self.assertIn("campo Idioma", self.telegram.enviar.call_args.args[1])
        for campo, entrada in {
            "titulo": "Nome do livro | Atlas da leitura",
            "idioma": "Língua | Português",
            "edicao": "Versão | 2026",
            "acesso": "Link para ler | https://livros.example/atlas",
            "preco": "20",
        }.items():
            self.clique(10, f"adm-campo:{codigo}:{campo}")
            self.mensagem(10, text=entrada)
        self.clique(10, f"adm-salvar-ficha:{codigo}")
        produto = self.carteira.produtos()[0]
        self.assertEqual(produto["titulo"], "Atlas da leitura")

        self.clique(10, f'adm-item:{produto["id"]}')
        editar = self.telegram.enviar.call_args.args[2][0][0]
        self.assertEqual(editar["text"], "📝 Editar texto")
        self.clique(10, editar["callback_data"])
        codigo = self.bot.loja.sessoes[10]["codigo"]
        aviso = "A leitura funciona em celular & tablet."
        editar_aviso = self.telegram.enviar.call_args.args[2][0][0]["callback_data"]
        self.clique(10, editar_aviso)
        self.mensagem(10, text=aviso)
        self.assertIn(f"⚠️ {aviso}", self.telegram.enviar.call_args.args[1])
        self.clique(10, f"adm-campo:{codigo}:autor")
        self.mensagem(10, text="Autor | Ana & equipe")
        self.clique(10, f"adm-campo:{codigo}:autor")
        self.mensagem(10, text="Criador |")
        _, texto, botoes = self.telegram.enviar.call_args.args
        self.assertIn("👤 Criador: Ana & equipe", texto)
        self.assertEqual(botoes[8][0]["text"], "👤 Criador")
        self.assertEqual(botoes[9][0]["text"], "👤")
        self.clique(10, f"adm-salvar-ficha:{codigo}")

        self.clique(11, f'produto:{produto["id"]}')
        self.assertNotIn("https://livros.example/atlas", str(self.telegram.enviar.call_args))
        self.assertNotIn(aviso, str(self.telegram.enviar.call_args))
        self.carteira.conta(11)
        with self.pedidos.db:
            self.pedidos.db.execute("UPDATE contas SET saldo = 3000 WHERE id = 11")
        self.clique(11, f'saldo:{produto["id"]}:2000')
        _, entrega = self.telegram.enviar.call_args.args
        self.assertTrue(entrega.startswith("✅ <b>COMPRA EFETUADA</b>\n\n⚠️ <i>A leitura funciona em celular &amp; tablet.</i>"))
        self.assertEqual(self.telegram.enviar.call_args.kwargs["parse_mode"], "HTML")
        self.assertNotIn("<b>Nome do livro</b>", entrega)
        self.assertNotIn("<b>EBOOK</b>", entrega)
        self.assertNotIn("<b>AUTORIA</b>", entrega)
        self.assertNotIn("Atlas da leitura", entrega)
        self.assertIn("🔐 Link para ler: https://livros.example/atlas", entrega)
        self.assertIn("🏳️ Língua: Português\n\n🧾", entrega)
        self.assertNotIn("Criador: Ana &amp; equipe", entrega)
        self.assertNotIn("Opcional", entrega)
        self.assertTrue(entrega.endswith("🧾 <b>RESUMO</b>\n💵 Pago: R$ 20\n💼 Saldo atual: R$ 10"))
        self.assertNotIn("Abrir leitura", str(self.telegram.enviar.call_args))

        pedido = self.pedidos.listar(11)[0]
        self.clique(10, f'adm-ficha:{produto["id"]}')
        codigo = self.bot.loja.sessoes[10]["codigo"]
        self.clique(10, f"adm-campo:{codigo}:edicao")
        self.mensagem(10, text="Ano da edição | 2027")
        self.clique(10, f"adm-campo:{codigo}:autor")
        self.mensagem(10, text="-")
        self.clique(10, f"adm-campo:{codigo}:aviso")
        self.mensagem(10, text="-")
        self.clique(10, f"adm-salvar-ficha:{codigo}")
        ficha = self.carteira.produto(produto["id"])["ficha"]
        self.assertIn("2027", ficha)
        self.assertNotIn("Ana & equipe", ficha)
        self.assertNotIn(aviso, ficha)
        self.clique(11, f'arquivo:{pedido["id"]}')
        self.assertIn("🔢 Versão: 2026", self.telegram.enviar.call_args.args[1])
        self.assertNotIn("Criador: Ana &amp; equipe", self.telegram.enviar.call_args.args[1])
        self.assertNotIn("COMPRA EFETUADA", self.telegram.enviar.call_args.args[1])
        self.clique(12, f'arquivo:{pedido["id"]}')
        self.assertEqual(self.telegram.chamar.call_args.args[0], "answerCallbackQuery")

    def test_nome_padrao_aparece_nas_compras_sem_repetir_no_cadastro(self):
        self.mensagem(10, text="/admin")
        botoes = self.telegram.enviar.call_args.args[2]
        abrir_rotulos = next(
            item["callback_data"] for linha in botoes for item in linha if "Nomes padrão" in item["text"]
        )
        self.clique(10, abrir_rotulos)
        editar_autoria = self.telegram.enviar.call_args.args[2][7][0]["callback_data"]
        editar_titulo = self.telegram.enviar.call_args.args[2][0][0]["callback_data"]
        self.clique(11, editar_autoria)
        self.assertIn("reservado", self.telegram.enviar.call_args.args[1])
        self.clique(10, editar_autoria)
        self.mensagem(10, text="Qualquer nome do campo")
        self.clique(10, editar_titulo)
        self.mensagem(10, text="Leitura da semana")
        self.assertEqual(self.carteira.rotulos_ficha(), {"autor": "Qualquer nome do campo", "titulo": "Leitura da semana"})

        self.clique(10, "adm-ficha")
        codigo = self.bot.loja.sessoes[10]["codigo"]
        for campo, valor in {
            "titulo": "Atlas da leitura",
            "idioma": "Português",
            "edicao": "2026",
            "acesso": "https://livros.example/atlas",
            "autor": "Ana Santos",
            "preco": "20",
        }.items():
            self.clique(10, f"adm-campo:{codigo}:{campo}")
            self.mensagem(10, text=valor)
        self.assertIn("👤 Qualquer nome do campo: Ana Santos", self.telegram.enviar.call_args.args[1])
        self.clique(10, f"adm-salvar-ficha:{codigo}")
        produto = self.carteira.produtos()[0]

        for comprador, rotulo in ((11, "Criador"), (12, "Autora")):
            self.clique(10, editar_autoria)
            self.mensagem(10, text=rotulo)
            self.carteira.conta(comprador)
            with self.pedidos.db:
                self.pedidos.db.execute("UPDATE contas SET saldo = 3000 WHERE id = ?", (comprador,))
            self.clique(comprador, f'saldo:{produto["id"]}:2000')
            entrega = self.telegram.enviar.call_args.args[1]
            self.assertNotIn("Ana Santos", entrega)
            pedido = self.pedidos.listar(comprador)[0]
            self.assertEqual(json.loads(pedido["ficha"])["autor"]["rotulo"], rotulo)
            self.assertNotIn("Leitura da semana", entrega)
            self.assertNotIn("Atlas da leitura", entrega)

        pedido = self.pedidos.listar(11)[0]
        self.clique(11, f'arquivo:{pedido["id"]}')
        self.assertNotIn("Ana Santos", self.telegram.enviar.call_args.args[1])

    def test_admin_pode_receber_ebook_gratis_com_configuracoes_da_loja(self):
        self.carteira.definir_rotulo_ficha("titulo", "Leitura da semana")
        self.carteira.definir_aviso_padrao("Leia em qualquer aparelho.")
        self.mensagem(10, text="/admin")
        botoes = self.telegram.enviar.call_args.args[2]
        testar = next(
            item["callback_data"] for linha in botoes for item in linha if "Testar ebook grátis" in item["text"]
        )
        self.clique(11, testar)
        self.assertIn("reservado", self.telegram.enviar.call_args.args[1])
        self.clique(10, testar)
        comprador, mensagem = self.telegram.enviar.call_args.args
        self.assertEqual(comprador, 10)
        self.assertIn("✅ <b>COMPRA EFETUADA</b>", mensagem)
        self.assertIn("⚠️ <i>Leia em qualquer aparelho.</i>", mensagem)
        self.assertNotIn("Leitura da semana", mensagem)
        self.assertIn("https://www.gutenberg.org/ebooks/35", mensagem)
        self.assertNotIn("H. G. Wells", mensagem)
        self.assertIn("🏅 Categoria: Ficção científica\n\n👤 Tradução: Texto original em inglês", mensagem)
        self.assertIn("💵 Pago: R$ 0", mensagem)
        self.assertNotIn("Abrir leitura", mensagem)
        self.assertEqual(self.pedidos.listar(10), [])
        self.assertEqual(self.carteira.conta(10)["saldo"], 0)
        self.gateway.criar.assert_not_called()

    def test_admin_formata_txt_de_ebooks_com_rotulos_e_colunas_do_cabecalho(self):
        self.carteira.definir_rotulo_ficha("autor", "Criador")
        self.clique(11, "adm-formatar-txt")
        self.assertIn("reservado", self.telegram.enviar.call_args.args[1])
        self.clique(10, "adm-formatar-txt")
        documento = {"file_name": "ebooks.txt", "file_id": "TXT-DE-TESTE"}
        self.telegram.baixar_arquivo.return_value = b"titulo|publicacao|autor\nDiario de um Tanana|05/29"
        self.mensagem(10, document=documento)
        self.assertIn("Linha 2 · Falta a coluna Autoria", self.telegram.enviar.call_args.args[1])
        self.telegram.enviar_txt.assert_not_called()

        self.telegram.baixar_arquivo.return_value = (
            "titulo|publicacao|autor\nDiario de um Tanana|05/29|Harley Queen"
            "\n\nAtlas da leitura|2026|Ana Santos"
        ).encode("utf-8-sig")
        self.mensagem(10, document=documento)
        self.telegram.baixar_arquivo.assert_called_with("TXT-DE-TESTE", 5 * 1024 * 1024)
        self.telegram.enviar_txt.assert_called_once_with(
            10, "💳 Título: Diario de um Tanana\n📅 Publicação: 05/29\n👤 Criador: Harley Queen"
            "\n\n💳 Título: Atlas da leitura\n📅 Publicação: 2026\n👤 Criador: Ana Santos\n",
        )
        self.assertEqual(self.carteira.produtos(), [])

    def test_admin_confirma_importacao_de_ebooks_depois_da_previa(self):
        self.clique(10, "adm-formatar-txt")
        documento = {"file_name": "ebooks.txt", "file_id": "TXT-DE-TESTE"}
        self.telegram.baixar_arquivo.return_value = (
            "titulo|edicao|idioma|acesso|preco\n"
            "Diario de um Tanana|Edição digital|Português|https://example.com/diario|20\n"
            "Atlas da leitura|Segunda edição|Português|https://example.com/atlas|25"
        ).encode("utf-8")
        self.mensagem(10, document=documento)
        self.assertIn("Preço: R$ 20", self.telegram.enviar_txt.call_args.args[1])
        confirmar = self.telegram.enviar.call_args.args[2][0][0]["callback_data"]
        self.assertEqual(self.carteira.produtos(), [])
        self.clique(11, confirmar)
        self.assertEqual(self.carteira.produtos(), [])
        self.clique(10, confirmar)
        self.clique(10, confirmar)
        produtos = self.carteira.produtos()
        self.assertEqual(
            {produto["titulo"]: produto["valor"] for produto in produtos},
            {"Diario de um Tanana": 2000, "Atlas da leitura": 2500},
        )
        self.assertEqual(len(produtos), 2)

    def test_admin_importa_codigo_de_acesso_sem_url(self):
        self.clique(10, "adm-formatar-txt")
        self.telegram.baixar_arquivo.return_value = (
            "Codigo do ebook|Edição digital|2026|codigo-ebook-001|Português|"
            "Editora Exemplo|Ficção|EPUB|20"
        ).encode()
        self.mensagem(10, document={"file_name": "ebooks.txt", "file_id": "TXT-DE-TESTE"})
        confirmar = self.telegram.enviar.call_args.args[2][0][0]["callback_data"]
        self.clique(10, confirmar)
        ficha = json.loads(self.carteira.produtos()[0]["ficha"])
        self.assertEqual(ficha["acesso"]["valor"], "codigo-ebook-001")

    def test_admin_importa_cabecalho_com_acento_e_preco_com_rs(self):
        self.clique(10, "adm-formatar-txt")
        self.telegram.baixar_arquivo.return_value = (
            "Título|Edição|Publicação|Acesso|Idioma|Editora|Categoria|Formato|Preço\n"
            "Atlas da leitura|Digital|2024|codigo-atlas|Português|Editora Exemplo|Ficção|EPUB|R$ 30"
        ).encode()
        self.mensagem(10, document={"file_name": "ebooks.txt", "file_id": "TXT-DE-TESTE"})
        confirmar = self.telegram.enviar.call_args.args[2][0][0]["callback_data"]
        self.clique(10, confirmar)
        self.assertEqual(self.carteira.produtos()[0]["valor"], 3000)

    def test_admin_importa_nove_colunas_sem_cabecalho(self):
        self.clique(10, "adm-formatar-txt")
        self.telegram.baixar_arquivo.return_value = (
            "Atlas: histórias|2ª edição|2024|https://example.com/atlas|Português|"
            "Editora Exemplo|Ficção||20\n"
            "Mapas digitais|1ª edição|2025|https://example.com/mapas|Português|||EPUB|25"
        ).encode()
        self.mensagem(10, document={"file_name": "ebooks.txt", "file_id": "TXT-DE-TESTE"})
        confirmar = self.telegram.enviar.call_args.args[2][0][0]["callback_data"]
        self.clique(10, confirmar)
        self.assertEqual(
            {produto["titulo"]: produto["valor"] for produto in self.carteira.produtos()},
            {"Atlas: histórias": 2000, "Mapas digitais": 2500},
        )

    def test_txt_por_rotulo_importa_com_preco_fixo_da_categoria(self):
        self.carteira.definir_rotulo_ficha("titulo", "Tanana")
        self.clique(10, "adm-editar-cat")
        self.mensagem(10, text="EBOOKS BR")
        self.mensagem(10, text="20")
        categoria = self.carteira.categorias_catalogo()[0]
        identificador = categoria["id"]

        self.clique(10, f"adm-formatar-txt:{identificador}")
        self.telegram.baixar_arquivo.return_value = (
            "Tanana: O declínio de um homem\nEdição: Digital\nIdioma: Português\n"
            "Acesso: https://example.com/leitura"
        ).encode()
        self.mensagem(10, document={"file_name": "ebooks.txt", "file_id": "TXT-DE-TESTE"})
        self.assertIn("Preço da categoria: R$ 20", self.telegram.enviar_txt.call_args.args[1])
        confirmar = self.telegram.enviar.call_args.args[2][0][0]["callback_data"]
        self.clique(10, confirmar)

        self.clique(10, f"adm-editar-cat:{identificador}")
        self.mensagem(10, text="Leituras BR")
        self.mensagem(10, text="25")
        self.clique(11, "loja")
        botoes = self.telegram.enviar.call_args.args[2]
        self.assertEqual(botoes[0][0]["text"], "Unidades")
        self.clique(11, botoes[0][0]["callback_data"])
        botoes = self.telegram.enviar.call_args.args[2]
        self.assertEqual(botoes[0][0]["text"], "Leituras BR · R$ 25")
        abrir_categoria = botoes[0][0]["callback_data"]
        self.clique(11, abrir_categoria)
        self.assertIn("O declínio de um homem", self.telegram.enviar.call_args.args[1])
        comprar = self.telegram.enviar.call_args.args[2][0][0]
        self.assertEqual(comprar["text"], "Comprar com saldo · R$ 25")
        self.assertEqual(self.pedidos.listar(11), [])
        produto = self.carteira.produtos()[0]
        self.assertEqual((produto["categoria_id"], produto["valor"]), (identificador, 2500))
        with self.pedidos.db:
            self.pedidos.db.execute("UPDATE contas SET saldo = 2500 WHERE id = 11")
        self.clique(11, comprar["callback_data"])
        self.clique(11, abrir_categoria)
        self.assertIn("Nenhum ebook novo disponível", self.telegram.enviar.call_args.args[1])

    def test_admin_importa_txt_acima_do_limite_antigo(self):
        self.clique(10, "adm-formatar-txt")
        linhas = ["titulo|edicao|idioma|acesso|preco"]
        linhas.extend(
            f"Guia de leitura {numero}|Digital|Português|https://example.com/guias/{numero}|20"
            for numero in range(1000)
        )
        conteudo = "\n".join(linhas).encode()
        self.assertGreater(len(conteudo), 64 * 1024)
        self.telegram.baixar_arquivo.return_value = conteudo
        self.mensagem(10, document={
            "file_name": "ebooks.txt", "file_id": "TXT-GRANDE", "file_size": len(conteudo),
        })
        _, previa = self.telegram.enviar_txt.call_args.args
        self.assertIn("Título: Guia de leitura 999", previa)
        confirmar = self.telegram.enviar.call_args.args[2][0][0]["callback_data"]
        self.clique(10, confirmar)
        self.assertEqual(len(self.carteira.produtos()), 1000)

    def test_admin_retira_ebooks_individuais_e_estoque_em_lote(self):
        self.carteira.iniciar_catalogo({"vip": Produto("vip", "Canal VIP", 2000, -1234)})
        self.clique(11, "loja")
        botoes_compra = [botao for linha in self.telegram.enviar.call_args.args[2] for botao in linha]
        self.assertIn({"text": "Unidades", "callback_data": "livros"}, botoes_compra)
        self.assertNotIn("vip", [botao["callback_data"] for botao in botoes_compra])
        self.carteira.cadastrar("Guia A", 2000, "ARQUIVO-A")
        self.carteira.cadastrar("Guia B", 2000, "ARQUIVO-B")
        guia_b, guia_a, _ = self.carteira.produtos()
        self.clique(10, f'adm-item:{guia_b["id"]}')
        botoes = self.telegram.enviar.call_args.args[2]
        self.assertEqual(botoes[0][0]["text"], "Retirar de venda")
        self.clique(10, botoes[0][0]["callback_data"])
        self.assertIsNone(self.carteira.produto(guia_b["id"]))

        self.clique(10, "adm-retirar-estoque")
        confirmar = self.telegram.enviar.call_args.args[2][0][0]["callback_data"]
        self.clique(11, confirmar)
        self.assertIsNotNone(self.carteira.produto(guia_a["id"]))
        self.clique(10, confirmar)
        self.assertEqual([produto["id"] for produto in self.carteira.produtos()], ["vip"])
        self.assertEqual(len(self.carteira.produtos(incluir_ocultos=True)), 3)
        self.clique(10, f'adm-vis:{guia_a["id"]}:1')
        self.assertIsNotNone(self.carteira.produto(guia_a["id"]))

    def test_aviso_padrao_em_compras_de_ebooks_em_texto_e_arquivo(self):
        self.mensagem(10, text="/admin")
        botoes = self.telegram.enviar.call_args.args[2]
        editar_aviso = next(
            item["callback_data"] for linha in botoes for item in linha if "Aviso padrão" in item["text"]
        )
        self.clique(11, editar_aviso)
        self.assertIn("reservado", self.telegram.enviar.call_args.args[1])
        self.clique(10, editar_aviso)
        aviso = "Leia no celular & tablet."
        self.mensagem(10, text=aviso)
        self.assertEqual(self.carteira.aviso_padrao(), aviso)

        self.carteira.salvar_ficha({
            "titulo": {"rotulo": "Título", "valor": "Atlas da leitura"},
            "idioma": {"rotulo": "Idioma", "valor": "Português"},
            "edicao": {"rotulo": "Edição", "valor": "2026"},
            "acesso": {"rotulo": "Acesso", "valor": "https://livros.example/atlas"},
            "aviso": "Aviso específico do Atlas.",
        }, 2000)
        ebook_texto = self.carteira.produtos()[0]
        self.carteira.cadastrar("Guia em PDF", 2000, "ID-DO-EBOOK")
        ebook_arquivo = self.carteira.produtos()[0]

        self.carteira.conta(11)
        with self.pedidos.db:
            self.pedidos.db.execute("UPDATE contas SET saldo = 4000 WHERE id = 11")
        self.clique(11, f'saldo:{ebook_texto["id"]}:2000')
        mensagem = self.telegram.enviar.call_args.args[1]
        self.assertIn("⚠️ <i>Leia no celular &amp; tablet.</i>", mensagem)
        self.assertNotIn("Aviso específico do Atlas.", mensagem)
        self.clique(11, f'saldo:{ebook_arquivo["id"]}:2000')
        documento = next(c for c in reversed(self.telegram.chamar.call_args_list) if c.args[0] == "sendDocument")
        self.assertIn(f"⚠️ {aviso}", documento.kwargs["caption"])

        self.clique(10, editar_aviso)
        self.mensagem(10, text="-")
        self.assertIsNone(self.carteira.aviso_padrao())
        self.carteira.conta(12)
        with self.pedidos.db:
            self.pedidos.db.execute("UPDATE contas SET saldo = 2000 WHERE id = 12")
        self.clique(12, f'saldo:{ebook_texto["id"]}:2000')
        self.assertIn("⚠️ <i>Aviso específico do Atlas.</i>", self.telegram.enviar.call_args.args[1])
        self.assertEqual(self.pedidos.ativo(11, ebook_texto["id"])["aviso"], aviso)

    def test_atualizar_preco_do_vip_respeita_visibilidade_do_catalogo(self):
        self.carteira.iniciar_catalogo({"vip": Produto("vip", "Acesso VIP", 1990, -1001001)})
        self.carteira.alterar_visibilidade("vip", 0)
        self.carteira.iniciar_catalogo({"vip": Produto("vip", "Acesso VIP", 2000, -1001001)})
        self.assertEqual(self.carteira.produto("vip", incluir_oculto=True)["valor"], 2000)
        self.assertIsNone(self.carteira.produto("vip"))

    def test_recarga_confirmada_credita_uma_vez_e_compra_so_debita_saldo(self):
        self.carteira.cadastrar("Leitura de teste", 1900, "ID-DO-EBOOK")
        produto = self.carteira.produtos()[0]
        self.mensagem(10, text="/start")
        botoes = self.telegram.enviar.call_args.args[2]
        self.assertEqual([b["callback_data"] for linha in botoes for b in linha],
                         ["loja", "conta", "suporte", "referencias"])
        compra = f'saldo:{produto["id"]}:1900'
        self.clique(10, compra)
        self.gateway.criar.assert_not_called()
        self.assertIn("saldo é menor", self.telegram.enviar.call_args.args[1])

        self.gateway.criar.return_value = Cobranca("GP-RECARGA", "PIX-RECARGA")
        self.clique(10, "rec-valor:2000")
        recarga = self.carteira.recargas_do_cliente(10)[0]
        referencia = f'recarga-{recarga["id"]}'
        self.gateway.criar.assert_called_once_with(referencia, 2000, "Recarga Lume")
        self.assertEqual(self.carteira.conta(10)["saldo"], 0)
        confirmar = f'rec-ver:{recarga["id"]}'
        self.gateway.consultar.return_value = Confirmacao("GP-RECARGA", 2000, "BRL", "pago", "outro")
        self.clique(10, confirmar)
        self.assertEqual(self.carteira.conta(10)["saldo"], 0)
        self.gateway.consultar.return_value = Confirmacao("GP-RECARGA", 2000, "BRL", "pago", referencia)
        self.clique(10, confirmar)
        self.clique(10, confirmar)
        self.assertEqual(self.carteira.conta(10)["saldo"], 2000)

        self.clique(10, compra)
        self.clique(10, compra)
        self.assertEqual(self.carteira.conta(10)["saldo"], 100)
        self.gateway.criar.assert_called_once()
        pedido = self.pedidos.listar(10)[0]
        self.assertEqual(pedido["arquivo"], "ID-DO-EBOOK")
        enviados = [c for c in self.telegram.chamar.call_args_list if c.args[0] == "sendDocument"]
        self.assertEqual({c.kwargs["chat_id"] for c in enviados}, {10})
        self.assertIn("Resumo do pedido", enviados[0].kwargs["caption"])
        self.assertIn("Valor pago · R$ 19", enviados[0].kwargs["caption"])
        self.assertIn("Saldo disponível · R$ 1", enviados[0].kwargs["caption"])
        self.assertNotIn("Resumo do pedido", enviados[1].kwargs["caption"])
        self.clique(99, f'arquivo:{pedido["id"]}')
        self.assertEqual(self.telegram.chamar.call_args.args[0], "answerCallbackQuery")

    def test_pix_abre_o_menu_ou_gera_qr_apenas_com_valor_inteiro_valido(self):
        self.mensagem(10, text="/pix")
        self.assertIn("Escolha um valor", self.telegram.enviar.call_args.args[1])
        for comando in ("/pix 9", "/pix 10,50", "/pix 19.90", "/pix 501"):
            with self.subTest(comando=comando):
                self.mensagem(10, text=comando)
                self.assertIn("valor inteiro de R$ 10", self.telegram.enviar.call_args.args[1])
        self.clique(10, "rec-digitar")
        self.mensagem(10, text="9,99")
        self.clique(10, "rec-valor:1990")
        self.gateway.criar.assert_not_called()
        self.gateway.criar.return_value = Cobranca("GP-RECARGA", "PIX-RECARGA")
        self.mensagem(10, text="/pix 10")
        recarga = self.carteira.recargas_do_cliente(10)[0]
        self.gateway.criar.assert_called_once_with(f'recarga-{recarga["id"]}', 1000, "Recarga Lume")
        self.assertIn("R$ 10\n", self.telegram.enviar_foto.call_args.args[2])
        self.assertIn("PIX-RECARGA", self.telegram.enviar_foto.call_args.args[2])

    def test_gift_no_bot_respeita_pessoas_usos_e_reentrega_da_mensagem(self):
        self.clique(99, "adm-gift-novo")
        self.assertNotIn(99, self.bot.loja.sessoes)
        self.clique(10, "adm-gift-novo")
        for resposta in ("20", "2", "2"):
            self.mensagem(10, text=resposta)
        texto = self.telegram.enviar.call_args.args[1]
        self.assertIn("R$ 80", texto)
        confirmar = self.telegram.enviar.call_args.args[2][0][0]["callback_data"]
        self.clique(10, confirmar)
        _, mensagem, botoes = self.telegram.enviar.call_args.args
        comando = re.search(r"<code>(/resgatar FLY-[0-9A-F]{20})</code>", mensagem).group(1)
        self.assertEqual(self.telegram.enviar.call_args.kwargs["parse_mode"], "HTML")
        self.assertEqual(botoes, [[{"text": "Ver gifts", "callback_data": "adm-gifts"}]])
        self.clique(10, confirmar)
        self.assertEqual(len(self.carteira.gifts_recentes()), 1)
        self.clique(10, "adm-gifts")
        self.assertIn(f"<code>{comando}</code>", self.telegram.enviar.call_args.args[1])

        self.mensagem(11, text=comando.lower(), message_id=1)
        self.mensagem(11, text=comando, message_id=1)
        self.assertEqual(self.carteira.conta(11)["saldo"], 2000)
        self.assertIn("já processado", self.telegram.enviar.call_args.args[1])
        self.mensagem(11, text=comando, message_id=2)
        self.mensagem(11, text=comando, message_id=3)
        self.assertEqual(self.carteira.conta(11)["saldo"], 4000)
        self.assertIn("todos os resgates", self.telegram.enviar.call_args.args[1])
        self.mensagem(12, text=comando, message_id=1)
        self.mensagem(13, text=comando, message_id=1)
        self.assertIn("limite de pessoas", self.telegram.enviar.call_args.args[1])
        self.mensagem(12, text=comando, message_id=2)
        self.assertEqual(self.carteira.conta(12)["saldo"], 4000)
        self.assertEqual(self.carteira.conta(13)["saldo"], 0)

    def test_codigo_lume_anterior_continua_resgatavel_no_bot(self):
        codigo = "LUME-00000000000000000001"
        self.carteira.criar_gift(codigo, 1000, 1, 1)
        with self.pedidos.db:
            self.pedidos.db.execute("ALTER TABLE gifts DROP COLUMN desativado")
        Carteira(self.pedidos)
        self.mensagem(11, text=f"/resgatar {codigo}", message_id=1)
        self.assertEqual(self.carteira.conta(11)["saldo"], 1000)
        self.mensagem(12, text=f"/resgatar {codigo}", message_id=1)
        self.assertEqual(self.telegram.enviar.call_args.args[1], "❌ Esse gift está esgotado.")
        self.assertEqual(self.carteira.conta(12)["saldo"], 0)

    def test_apenas_admin_desativa_gift_e_bloqueia_novos_resgates(self):
        codigo = "FLY-00000000000000000001"
        comando = f"/resgatar {codigo}"
        self.carteira.criar_gift(codigo, 1000, 2, 2)
        self.mensagem(11, text=comando, message_id=1)

        self.clique(11, "adm-gift-desativar")
        self.assertIn("reservado", self.telegram.enviar.call_args.args[1])
        self.clique(10, "adm-gifts")
        desativar = self.telegram.enviar.call_args.args[2][0][1]["callback_data"]
        self.clique(10, desativar)
        self.mensagem(10, text=comando, message_id=1)
        confirmar = self.telegram.enviar.call_args.args[2][0][0]["callback_data"]
        self.assertEqual(self.carteira.conta(10)["saldo"], 0)
        self.clique(11, confirmar)
        self.assertFalse(self.carteira.gift(codigo)["desativado"])
        self.clique(10, confirmar)
        self.assertIn("✅ Gift desativado", self.telegram.enviar.call_args.args[1])
        self.clique(10, "adm-gifts")
        self.assertIn("❌ Desativado", self.telegram.enviar.call_args.args[1])

        for comprador in (11, 12):
            self.mensagem(comprador, text=comando, message_id=2)
            self.assertEqual(self.telegram.enviar.call_args.args[1], "❌ Esse gift foi desativado.")
        self.assertEqual(self.carteira.conta(11)["saldo"], 1000)
        self.assertEqual(self.carteira.conta(12)["saldo"], 0)

    def test_apenas_uma_pessoa_resgata_a_ultima_vaga_ao_mesmo_tempo(self):
        codigo = "LUME-00000000000000000001"
        self.carteira.criar_gift(codigo, 1000, 1, 1)
        banco = Path(self.pedidos.db.execute("PRAGMA database_list").fetchone()["file"])

        def resgatar(comprador):
            pedidos = Pedidos(banco)
            try:
                return Carteira(pedidos).resgatar_gift(comprador, codigo, 1)[0]
            finally:
                pedidos.fechar()

        with ThreadPoolExecutor(max_workers=2) as executor:
            resultados = list(executor.map(resgatar, (11, 12)))
        self.assertCountEqual(resultados, ["creditado", "esgotado"])
        self.assertEqual(self.carteira.conta(11)["saldo"] + self.carteira.conta(12)["saldo"], 1000)

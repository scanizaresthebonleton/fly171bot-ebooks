import json
import logging
import os
import re
import time
import unicodedata
from html import escape
from secrets import token_hex

from fichas import (
    CAMPOS, CAMPOS_OBRIGATORIOS, COLUNAS_TXT_RESUMIDAS, aplicar_rotulos, formatar_txt_ebooks,
    ler_aviso, ler_campo, mostrar_ficha, rotulos_txt_ebooks,
)
from menus import botao, formatar_valor
from pagamentos import ErroGateway
from telegram_api import ErroTelegram


def valor_em_centavos(texto):
    texto = texto.strip()
    return int(texto) * 100 if re.fullmatch(r"[0-9]{1,6}", texto) else 0


def valor_recarga_valido(centavos):
    return 1000 <= centavos <= 50000 and centavos % 100 == 0


def sem_acentos(texto):
    return "".join(
        letra for letra in unicodedata.normalize("NFKD", texto.casefold())
        if not unicodedata.combining(letra)
    )


def codigo_de_gift(texto):
    encontrado = re.fullmatch(
        r"(?:/RESGATAR(?:@[A-Z0-9_]+)?\s+)?((?:FLY|LUME)-[0-9A-F]{20})",
        texto.strip().upper(),
    )
    return encontrado[1] if encontrado else None


class Loja:
    def __init__(self, bot, carteira):
        self.bot = bot
        self.telegram = bot.telegram
        self.carteira = carteira
        self.sessoes = {}
        self.admin_id = os.environ.get("BOT_ADMIN_ID", "").strip()
        if self.admin_id:
            logging.info("Painel de catálogo restrito ao administrador configurado.")
        self.carteira.iniciar_catalogo(bot.produtos)

    def inicio(self, comprador):
        self.sessoes.pop(comprador, None)
        self.carteira.conta(comprador)
        self.telegram.enviar(
            comprador,
            "📚 Lume Ebooks\n\n"
            "Recarregue seu saldo via Pix e escolha uma leitura. Seus ebooks ficam na biblioteca aqui no Telegram.",
            [
                [botao("📚 Comprar", "loja"), botao("👤 Minha conta", "conta")],
                [botao("💬 Suporte", "suporte"), botao("⭐ Referências", "referencias")],
            ],
        )

    def conta(self, comprador, usuario):
        conta = self.carteira.conta(comprador)
        pedidos = self.bot.pedidos.listar(comprador)
        pagos = [pedido for pedido in pedidos if pedido["estado"] == "pago"]
        nome = f'@{usuario["username"]}' if usuario.get("username") else usuario.get("first_name", "Leitor")
        ano, mes, dia = conta["criada_em"].split("-")
        self.telegram.enviar(
            comprador,
            f"👤 Minha conta\n\n{nome}\nID do Telegram · {comprador}\n"
            f"Saldo · {formatar_valor(conta['saldo'])}\n"
            f"Compras confirmadas · {len(pagos)}\n"
            f"Total em compras · {formatar_valor(sum(p['valor'] for p in pagos))}\n"
            f"Conta na loja desde · {dia}/{mes}/{ano}",
            [
                [botao("➕ Recarregar por Pix", "recarga")],
                [botao("📖 Minha biblioteca", "biblioteca"), botao("🧾 Histórico", "historico")],
                [botao("💬 Suporte", "suporte"), botao("‹ Voltar", "inicio")],
            ],
        )

    def comprar(self, comprador):
        self.sessoes.pop(comprador, None)
        saldo = self.carteira.conta(comprador)["saldo"]
        botoes = [
            [botao("Unidades", "livros"), botao("🔎 Buscar", "buscar")],
            [botao("➕ Recarregar", "recarga"), botao("‹ Voltar", "inicio")],
        ]
        self.telegram.enviar(
            comprador, f"📚 Comprar\n\nSaldo disponível · {formatar_valor(saldo)}\nEscolha o que quer ver.",
            botoes,
        )

    def mostrar_unidades(self, comprador, pagina):
        categorias = [
            [botao(f'{c["nome"]} · {formatar_valor(c["preco"])}', f'cat:{c["id"]}')]
            for c in self.carteira.categorias_catalogo()
        ]
        if self.carteira.tem_ebooks_sem_categoria():
            categorias.append([botao("Sem categoria", "cat:avulso")])
        botoes = categorias[pagina * 12:(pagina + 1) * 12]
        self.paginacao(botoes, "livros", pagina, len(categorias))
        botoes.append([botao("‹ Voltar", "loja")])
        texto = "Escolha uma categoria para sortear um ebook." if categorias else "Nenhum ebook disponível no momento."
        self.telegram.enviar(comprador, texto, botoes)

    def mostrar_produtos(self, comprador, *, vip=False, busca=None, pagina=0):
        produtos = [
            p for p in self.carteira.produtos()
            if bool(p["grupo"]) == vip
            and (busca is None or sem_acentos(busca) in sem_acentos(p["titulo"]))
        ]
        botoes = [
            [botao(f'{p["titulo"]} · {formatar_valor(p["valor"])}', f'produto:{p["id"]}')]
            for p in produtos[pagina * 12:(pagina + 1) * 12]
        ]
        if busca is None:
            rota = "vip" if vip else "livros"
            self.paginacao(botoes, rota, pagina, len(produtos))
        botoes.append([botao("‹ Voltar ao catálogo", "loja")])
        texto = "Escolha um item para ver o preço e comprar."
        if not produtos:
            texto = "Nenhum ebook encontrado." if busca else "Os primeiros ebooks ainda serão cadastrados."
        self.telegram.enviar(comprador, texto, botoes)

    @staticmethod
    def paginacao(botoes, rota, pagina, total):
        linha = []
        if pagina > 0:
            linha.append(botao("‹ Anteriores", f"{rota}:{pagina - 1}"))
        if (pagina + 1) * 12 < total:
            linha.append(botao("Próximos ›", f"{rota}:{pagina + 1}"))
        if linha:
            botoes.append(linha)

    def detalhes(self, comprador, identificador, *, voltar="loja"):
        produto = self.carteira.produto(identificador)
        if produto is None:
            self.telegram.enviar(comprador, "Este item saiu do catálogo.", [[botao("Voltar", "loja")]])
            return
        saldo = self.carteira.conta(comprador)["saldo"]
        preco = formatar_valor(produto["valor"])
        if produto["ficha"]:
            entrega = "Link de leitura enviado nesta conversa"
        else:
            entrega = "Arquivo enviado nesta conversa" if produto["arquivo"] else "Convite para o canal privado"
        texto = f'{produto["titulo"]}\n{produto["descricao"]}\n\n{entrega}\nPreço · {preco}\nSaldo · {formatar_valor(saldo)}'
        destino = f'saldo:{identificador}:{produto["valor"]}'
        botoes = [[botao(f"Comprar com saldo · {preco}", destino)], [botao("‹ Voltar", voltar)]]
        if saldo < produto["valor"]:
            botoes.insert(1, [botao("➕ Recarregar por Pix", "recarga")])
        self.telegram.enviar(comprador, texto, botoes)

    def pagamento_com_saldo(self, comprador, chave):
        identificador, _, expectado = chave.partition(":")
        if not expectado.isascii() or not expectado.isdecimal():
            return
        estado, pedido = self.carteira.comprar(comprador, identificador, int(expectado))
        if pedido is not None:
            self.bot.entregar(pedido)
        elif estado == "sem_saldo":
            self.telegram.enviar(
                comprador, "Seu saldo é menor que o preço. Recarregue para concluir.",
                [[botao("➕ Recarregar por Pix", "recarga"), botao("‹ Voltar", "loja")]],
            )
        else:
            self.telegram.enviar(
                comprador, "O produto ou preço mudou. Confira o catálogo antes de confirmar.",
                [[botao("Ver catálogo", "loja")]],
            )

    def recibo(self, pedido):
        saldo = self.carteira.conta(pedido["comprador"])["saldo"]
        if pedido["ficha"]:
            return (
                "\n\n🧾 <b>RESUMO</b>"
                f'\n💵 Pago: {formatar_valor(pedido["valor"])}'
                f"\n💼 Saldo atual: {formatar_valor(saldo)}"
            )
        return (
            "\n\n🧾 Resumo do pedido"
            f'\n💰 Valor pago · {formatar_valor(pedido["valor"])}'
            f"\n👛 Saldo disponível · {formatar_valor(saldo)}"
        )

    def biblioteca(self, comprador):
        livros = [
            p for p in self.bot.pedidos.listar(comprador)
            if p["estado"] == "pago" and (p["arquivo"] or p["ficha"])
        ]
        botoes = [[botao(p["titulo"], f'arquivo:{p["id"]}')] for p in livros[:90]]
        botoes.append([botao("‹ Minha conta", "conta")])
        texto = "📖 Minha biblioteca\n\nToque em um ebook para abrir a entrega novamente."
        if not livros:
            texto = "📖 Minha biblioteca\n\nSeus ebooks aparecem aqui depois da compra."
        self.telegram.enviar(comprador, texto, botoes)

    def historico(self, comprador):
        botoes = []
        for pedido in self.bot.pedidos.listar(comprador)[:15]:
            rotulo = "Confirmado" if pedido["estado"] == "pago" else "Pendente"
            botoes.append([botao(f'{pedido["titulo"]} · {rotulo}', f'verificar:{pedido["id"]}')])
        for recarga in self.carteira.recargas_do_cliente(comprador):
            rotulo = "Creditada" if recarga["estado"] == "creditado" else "Pendente"
            botoes.append([botao(f'Recarga {formatar_valor(recarga["valor"])} · {rotulo}', f'rec-ver:{recarga["id"]}')])
        botoes.append([botao("‹ Minha conta", "conta")])
        self.telegram.enviar(comprador, "🧾 Histórico de compras e recargas", botoes)

    def contato(self, comprador, rota):
        rotulo, variavel = ("Suporte", "BOT_SUPORTE") if rota == "suporte" else ("Referências", "BOT_REFERENCIAS")
        endereco = os.environ.get(variavel, "").strip()
        botoes = []
        texto = f"{rotulo} ainda não está configurado."
        if re.fullmatch(r"https://t\.me/(?:[A-Za-z][A-Za-z0-9_]{3,31}|\+[A-Za-z0-9_-]+)", endereco):
            texto = f"Abra {rotulo.lower()} pelo botão abaixo."
            botoes.append([{"text": rotulo, "url": endereco}])
        botoes.append([botao("🧾 Histórico", "historico"), botao("‹ Voltar", "inicio")])
        self.telegram.enviar(comprador, texto, botoes)

    def recarregar(self, comprador):
        self.sessoes.pop(comprador, None)
        saldo = formatar_valor(self.carteira.conta(comprador)["saldo"])
        self.telegram.enviar(
            comprador, f"➕ Recarregar saldo\n\nSaldo atual · {saldo}\nEscolha um valor para gerar o Pix.",
            [
                [botao("R$ 10", "rec-valor:1000"), botao("R$ 20", "rec-valor:2000")],
                [botao("R$ 50", "rec-valor:5000"), botao("Outro valor", "rec-digitar")],
                [botao("‹ Minha conta", "conta")],
            ],
        )

    def abrir_recarga(self, comprador, valor, substituir=None):
        if not valor_recarga_valido(valor):
            self.telegram.enviar(
                comprador, "Use um valor inteiro de R$ 10 a R$ 500. Exemplo /pix 20."
            )
            return
        self.carteira.conta(comprador)
        self.processar_recarga(comprador, self.carteira.abrir_recarga(comprador, valor, substituir))

    def processar_recarga(self, comprador, recarga):
        if recarga is None or recarga["comprador"] != comprador:
            self.telegram.enviar(comprador, "Recarga indisponível.")
            return
        try:
            if recarga["estado"] == "criando":
                identidade = recarga["id"]
                cobranca = self.bot.gateway.criar(f"recarga-{identidade}", recarga["valor"], "Recarga Lume")
                recarga = self.carteira.atualizar(
                    identidade, estado="pendente", cobranca=cobranca.id,
                    pix=cobranca.copia_e_cola, pix_expira=cobranca.expira_em,
                )
                logging.info("Pix de recarga registrado na GladePay: %s.", cobranca.id)
            elif recarga["estado"] in {"pendente", "substituido"}:
                recarga = self.conferir_recarga(recarga)
        except ErroGateway as erro:
            logging.warning("Falha temporária na recarga. %s", erro)
        self.mostrar_recarga(recarga)

    def conferir_recarga(self, recarga):
        recarga = self.carteira.atualizar(recarga["id"], consultado=time.time())
        status = self.bot.gateway.consultar(recarga["cobranca"])
        if (
            status.id != recarga["cobranca"]
            or status.referencia != f'recarga-{recarga["id"]}'
            or status.valor_centavos != recarga["valor"] or status.moeda != "BRL"
        ):
            raise ErroGateway("A confirmação da GladePay diverge da recarga.")
        if status.status == "pago":
            return self.carteira.creditar(recarga)
        if status.status in {"expirado", "cancelado"}:
            return self.carteira.atualizar(recarga["id"], estado=status.status)
        if recarga["estado"] == "pendente" and not recarga["pix"] and status.copia_e_cola:
            return self.carteira.atualizar(
                recarga["id"], pix=status.copia_e_cola, pix_expira=status.expira_em,
            )
        return recarga

    def mostrar_recarga(self, recarga):
        comprador, estado, chave = recarga["comprador"], recarga["estado"], recarga["id"]
        if estado == "pendente" and recarga["pix"]:
            self.bot.enviar_pix(dict(recarga, titulo="Recarga de saldo"), recarga=True)
        elif estado == "creditado":
            saldo = self.carteira.conta(comprador)["saldo"]
            self.telegram.enviar(
                comprador,
                f"Saldo creditado · {formatar_valor(recarga['valor'])}\n"
                f"Saldo disponível · {formatar_valor(saldo)}",
                [[botao("📚 Comprar com saldo", "loja"), botao("Minha conta", "conta")]],
            )
            if not recarga["avisado"]:
                self.carteira.atualizar(chave, avisado=1)
        else:
            botoes = [[botao("‹ Minha conta", "conta")]]
            if estado == "pendente":
                texto = "A GladePay registrou a recarga. O código Pix ainda está em preparação."
                botoes.insert(0, [botao("Verificar", f"rec-ver:{chave}"), botao("Gerar novo Pix", f"rec-novo:{chave}")])
            elif estado == "criando":
                texto = "A recarga ainda está em preparação. Tente novamente para consultar a mesma cobrança."
                botoes.insert(0, [botao("Tentar novamente", f"rec-ver:{chave}")])
            else:
                texto = "Esta recarga foi encerrada ou substituída. Abra o histórico para ver a atual."
                botoes.insert(0, [botao("🧾 Histórico", "historico")])
            self.telegram.enviar(comprador, texto, botoes)

    def revisar(self):
        for recarga in self.carteira.a_conferir():
            try:
                novo = self.conferir_recarga(recarga) if recarga["estado"] != "creditado" else recarga
                if novo["estado"] == "creditado" or (not recarga["pix"] and novo["estado"] == "pendente" and novo["pix"]):
                    self.mostrar_recarga(novo)
            except (ErroGateway, ErroTelegram) as erro:
                logging.warning("Falha temporária ao acompanhar recarga. %s", erro)

    def admin(self, comprador):
        self.sessoes.pop(comprador, None)
        if str(comprador) != self.admin_id:
            self.telegram.enviar(comprador, "O cadastro do catálogo está reservado ao responsável pela loja.")
            return
        produtos = self.carteira.produtos(incluir_ocultos=True)
        ativos = sum(p["ativo"] for p in produtos)
        self.telegram.enviar(
            comprador, f"🗂 Catálogo da Lume\n{ativos} de {len(produtos)} itens publicados.",
            [
                [botao("📝 Ebook em texto", "adm-ficha"), botao("📎 Ebook em arquivo", "adm-add")],
                [botao("📚 Administrar estoque", "adm-list")],
                [botao("🏷️ Nomes padrão dos campos", "adm-rotulos")],
                [botao("📄 Formatar TXT de ebooks", "adm-formatar-txt")],
                [botao("📚 Categorias e preços", "adm-categorias")],
                [botao("⚠️ Aviso padrão", "adm-aviso")],
                [botao("🧪 Testar ebook grátis", "adm-teste-ebook")],
                [botao("🎁 Gifts de saldo", "adm-gifts")],
                [botao("‹ Voltar", "inicio")],
            ],
        )

    def mostrar_gifts(self, comprador):
        self.sessoes.pop(comprador, None)
        linhas = ["🎁 Gifts de saldo", "Toque no comando para copiar e compartilhar."]
        for gift in self.carteira.gifts_recentes():
            if gift["desativado"]:
                estado = "❌ Desativado"
            elif gift["total_resgates"] >= gift["limite_pessoas"] * gift["limite_por_pessoa"]:
                estado = "❌ Esgotado"
            else:
                estado = "Ativo"
            linhas.append(
                f'<code>/resgatar {escape(gift["codigo"])}</code>\n'
                f'{estado} · {formatar_valor(gift["valor"])} por resgate\n'
                f'{gift["pessoas_usaram"]}/{gift["limite_pessoas"]} pessoas · '
                f'{gift["limite_por_pessoa"]} por pessoa'
            )
        self.telegram.enviar(
            comprador, "\n\n".join(linhas),
            [
                [botao("Criar gift", "adm-gift-novo"), botao("Desativar gift", "adm-gift-desativar")],
                [botao("‹ Voltar", "adm")],
            ],
            parse_mode="HTML",
        )

    def selecionar_gift_para_desativar(self, comprador, texto):
        codigo = codigo_de_gift(texto)
        gift = self.carteira.gift(codigo) if codigo else None
        cancelar = [[botao("Cancelar", "adm-gifts")]]
        if gift is None:
            self.sessoes[comprador] = {"etapa": "gift-desativar"}
            self.telegram.enviar(comprador, "❌ Gift não encontrado. Envie o código completo.", cancelar)
        elif gift["desativado"]:
            self.sessoes.pop(comprador, None)
            self.telegram.enviar(comprador, "❌ Esse gift já está desativado.", [[botao("Ver gifts", "adm-gifts")]])
        else:
            self.sessoes[comprador] = {"etapa": "gift-desativar-confirmar", "codigo": codigo}
            self.telegram.enviar(
                comprador,
                f"Desativar {codigo}? Novos resgates serão bloqueados.",
                [[botao("Confirmar desativação", f"adm-gift-inativar:{codigo}")], *cancelar],
            )

    def editar_gift(self, comprador, texto, sessao):
        cancelar = [[botao("Cancelar", "adm-gifts")]]
        if sessao["etapa"] == "gift-valor":
            valor = valor_em_centavos(texto)
            if not valor:
                self.telegram.enviar(comprador, "Digite um valor inteiro em reais, maior que zero.", cancelar)
                return
            sessao.update(etapa="gift-pessoas", valor=valor)
            self.telegram.enviar(comprador, "Quantas pessoas diferentes podem resgatar este código?", cancelar)
            return

        if sessao["etapa"] not in {"gift-pessoas", "gift-usos"}:
            return
        if not re.fullmatch(r"[1-9][0-9]{0,5}", texto):
            self.telegram.enviar(comprador, "Digite uma quantidade inteira entre 1 e 999999.", cancelar)
            return
        quantidade = int(texto)
        if sessao["etapa"] == "gift-pessoas":
            sessao.update(etapa="gift-usos", pessoas=quantidade)
            self.telegram.enviar(
                comprador,
                "Quantas vezes cada pessoa pode resgatar? Digite 1 para liberar uma única vez.",
                cancelar,
            )
            return

        sessao.update(etapa="gift-confirmar", usos=quantidade)
        total = sessao["valor"] * sessao["pessoas"] * quantidade
        self.telegram.enviar(
            comprador,
            f'🎁 Conferir gift\n\nSaldo por resgate · {formatar_valor(sessao["valor"])}\n'
            f'Pessoas diferentes · {sessao["pessoas"]}\nResgates por pessoa · {quantidade}\n'
            f'Saldo total que o código pode liberar · {formatar_valor(total)}',
            [[botao("Gerar código", f'adm-gift-confirmar:{sessao["codigo"]}')], *cancelar],
        )

    def resgatar_gift(self, comprador, texto, mensagem_id):
        codigo = codigo_de_gift(texto)
        if codigo is None or type(mensagem_id) is not int:
            self.telegram.enviar(comprador, "❌ Use /resgatar seguido do código gift completo.")
            return
        estado, valor, saldo = self.carteira.resgatar_gift(comprador, codigo, mensagem_id)
        if estado in {"creditado", "processado"}:
            titulo = "🎁 Gift resgatado" if estado == "creditado" else "🎁 Resgate já processado"
            self.telegram.enviar(
                comprador, f"{titulo}\nSaldo creditado · {formatar_valor(valor)}\n"
                f"Saldo disponível · {formatar_valor(saldo)}",
                [[botao("📚 Comprar", "loja"), botao("👤 Minha conta", "conta")]],
            )
        else:
            respostas = {
                "invalido": "❌ Código gift inválido.",
                "desativado": "❌ Esse gift foi desativado.",
                "esgotado": "❌ Esse gift está esgotado.",
                "limite_pessoal": "❌ Você já usou todos os resgates permitidos desse código.",
                "sem_vagas": "❌ Esse código já atingiu o limite de pessoas.",
                "saldo_cheio": "❌ Seu saldo está no limite da carteira.",
            }
            self.telegram.enviar(comprador, respostas[estado])

    def mostrar_rotulos(self, comprador):
        self.sessoes.pop(comprador, None)
        rotulos = self.carteira.rotulos_ficha()
        botoes = [
            [botao(f"{emoji} {rotulos.get(chave, padrao)}", f"adm-rotulo:{chave}")]
            for chave, (emoji, padrao, _, _) in CAMPOS.items()
        ]
        botoes.append([botao("‹ Voltar", "adm")])
        self.telegram.enviar(
            comprador, "🏷️ Nomes padrão dos campos\nToque no campo para mudar o nome usado nas próximas compras.", botoes,
        )

    def formatar_arquivo_ebooks(self, comprador, mensagem):
        documento = mensagem.get("document") or {}
        if not documento.get("file_id") or not documento.get("file_name", "").lower().endswith(".txt"):
            self.telegram.enviar(comprador, "Envie um arquivo .txt com um ebook por linha.")
            return
        categoria_id = self.sessoes[comprador].get("categoria")
        categoria = self.carteira.categoria_catalogo(categoria_id) if categoria_id else None
        self.sessoes[comprador] = {"etapa": "formatar-txt", "categoria": categoria_id}
        limite_mb = 5
        limite = limite_mb * 1024 * 1024
        try:
            if documento.get("file_size", 0) > limite:
                raise ValueError(f"Envie um TXT de até {limite_mb} MB.")
            conteudo = self.telegram.baixar_arquivo(documento["file_id"], limite)
            if len(conteudo) > limite:
                raise ValueError(f"Envie um TXT de até {limite_mb} MB.")
            resultado, lote, pendencia = formatar_txt_ebooks(
                conteudo.decode("utf-8-sig"), self.carteira.rotulos_ficha(),
                preco_categoria=categoria["preco"] if categoria else None,
            )
        except UnicodeDecodeError:
            self.telegram.enviar(comprador, "Salve o TXT em UTF-8 e envie de novo.")
            return
        except ValueError as erro:
            self.telegram.enviar(comprador, str(erro))
            return
        except ErroTelegram:
            self.telegram.enviar(comprador, "Não consegui baixar o TXT. Tente enviar de novo.")
            return
        self.telegram.enviar_txt(comprador, resultado)
        if pendencia:
            self.telegram.enviar(comprador, pendencia)
            return
        codigo = token_hex(8)
        self.sessoes[comprador].update(codigo=codigo, lote=lote)
        self.telegram.enviar(
            comprador,
            f"Confira o TXT formatado. A confirmação publica {len(lote)} ebook(s) no catálogo."
            + (f'\n{categoria["nome"]} · {formatar_valor(categoria["preco"])} por ebook' if categoria else ""),
            [[botao("✅ Confirmar importação", f"adm-confirmar-txt:{codigo}")],
             [botao("Cancelar", "adm")]],
        )

    def testar_ebook(self, comprador):
        valores = {
            "titulo": "The Time Machine",
            "edicao": "Edição digital",
            "publicacao": "1895",
            "acesso": "https://www.gutenberg.org/ebooks/35",
            "idioma": "Inglês",
            "editora": "Project Gutenberg",
            "categoria": "Ficção científica",
            "autor": "H. G. Wells",
            "traducao": "Texto original em inglês",
            "formato": "HTML e EPUB",
        }
        ficha = {chave: {"rotulo": CAMPOS[chave][1], "valor": valor} for chave, valor in valores.items()}
        ficha = aplicar_rotulos(ficha, self.carteira.rotulos_ficha())
        recibo = self.recibo({"comprador": comprador, "valor": 0, "ficha": ficha})
        aviso = self.carteira.aviso_padrao() or "Ebook gratuito para testar a entrega."
        self.bot.enviar_ficha(comprador, ficha, recibo, aviso=aviso)

    def editor_ficha(self, comprador, sessao):
        rotulos = self.carteira.rotulos_ficha()
        ficha = aplicar_rotulos(sessao["ficha"], rotulos)
        codigo = sessao["codigo"]
        preco = formatar_valor(sessao["valor"]) if sessao["valor"] else "A preencher"
        botoes = [[botao("⚠️ Editar aviso", f"adm-campo:{codigo}:aviso")]]
        for chave, (emoji, _, _, _) in CAMPOS.items():
            rotulo = rotulos.get(chave) or ficha.get(chave, {}).get("rotulo")
            nome = f"{emoji} {rotulo}" if rotulo else emoji
            botoes.append([botao(nome, f"adm-campo:{codigo}:{chave}")])
        if not sessao.get("categoria"):
            botoes.append([botao("Editar preço", f"adm-campo:{codigo}:preco")])
        if CAMPOS_OBRIGATORIOS <= ficha.keys() and sessao["valor"]:
            acao = "Salvar ficha" if sessao["produto"] else "Publicar ebook"
            botoes.append([botao(acao, f"adm-salvar-ficha:{codigo}")])
        botoes.append([botao("‹ Cancelar", "adm")])
        texto = "📝 Editar texto\nToque em um campo e envie o valor deste ebook."
        aviso_padrao = self.carteira.aviso_padrao()
        if aviso_padrao:
            texto += f"\n\n⚠️ Aviso padrão\n{aviso_padrao}"
        elif ficha.get("aviso"):
            texto += f'\n\n⚠️ {ficha["aviso"]}'
        campos = mostrar_ficha(ficha, previa=True)
        if campos:
            texto += f"\n\n{campos}"
        self.telegram.enviar(comprador, f"{texto}\n\nPreço · {preco}", botoes)

    def editar_campo_ficha(self, comprador, texto, sessao):
        campo = sessao["campo"]
        try:
            if campo == "preco":
                valor = valor_em_centavos(texto)
                if not valor:
                    raise ValueError("Digite um preço em reais inteiros. Exemplo 20.")
                sessao["valor"] = valor
            elif texto == "-" and campo not in CAMPOS_OBRIGATORIOS:
                sessao["ficha"].pop(campo, None)
            elif campo == "aviso":
                sessao["ficha"][campo] = ler_aviso(texto)
            else:
                atual = sessao["ficha"].get(campo)
                rotulo_base = atual["rotulo"] if atual else CAMPOS[campo][1]
                rotulo, separador, valor = texto.partition("|")
                if campo in self.carteira.rotulos_ficha() or not separador:
                    texto = f"{rotulo_base} | {texto}"
                elif atual and not valor.strip():
                    texto = f'{rotulo} | {atual["valor"]}'
                sessao["ficha"][campo] = ler_campo(campo, texto)
        except ValueError as erro:
            self.telegram.enviar(comprador, str(erro))
            return
        sessao["etapa"] = "ficha"
        self.editor_ficha(comprador, sessao)

    def admin_callback(self, comprador, acao, chave):
        if str(comprador) != self.admin_id:
            self.admin(comprador)
            return
        if acao == "adm":
            self.admin(comprador)
        elif acao == "adm-formatar-txt":
            categorias = self.carteira.categorias_catalogo()
            if categorias and not chave:
                botoes = [[botao(f'{c["nome"]} · {formatar_valor(c["preco"])}', f'adm-formatar-txt:{c["id"]}')]
                          for c in categorias]
                botoes.append([botao("Preço informado no TXT", "adm-formatar-txt:avulso")])
                self.telegram.enviar(comprador, "Escolha a categoria do lote.", botoes)
                return
            categoria = self.carteira.categoria_catalogo(chave) if chave not in {"", "avulso"} else None
            if chave not in {"", "avulso"} and not categoria:
                return
            self.sessoes[comprador] = {"etapa": "formatar-txt", "categoria": categoria["id"] if categoria else None}
            rotulos = rotulos_txt_ebooks(self.carteira.rotulos_ficha())
            exemplo = "\n".join(
                f"{rotulos[campo]}: {valor}"
                for campo, valor in (("titulo", "O declínio de um homem"), ("edicao", "Edição digital"),
                                     ("idioma", "Português"), ("acesso", "https://exemplo.com/leitura"))
            )
            preco = (
                f'{categoria["nome"]} · {formatar_valor(categoria["preco"])} por ebook.'
                if categoria else "Inclua Preço em reais inteiros em cada ebook."
            )
            if not categoria:
                exemplo += "\nPreço: 20"
            exemplo_colunas = (
                "Atlas da leitura|2ª edição|2024|https://exemplo.com/atlas|Português|"
                "Editora Exemplo|Ficção|EPUB|20"
            )
            nota_preco = " O preço da categoria prevalece sobre a coluna preco." if categoria else ""
            self.telegram.enviar(
                comprador, "📄 Envie um TXT em UTF-8 com um rótulo por linha. Separe os ebooks com uma linha vazia."
                f"\n\n{preco}\n\n{exemplo}"
                "\n\n📋 Formato de 9 colunas com |. Coloque um ebook por linha. O cabeçalho é opcional."
                f"{nota_preco}\n\nOrdem das colunas:\n{'|'.join(COLUNAS_TXT_RESUMIDAS)}\n\n"
                f"Exemplo sem cabeçalho:\n{exemplo_colunas}",
                [[botao("‹ Voltar ao admin", "adm")]],
            )
        elif acao == "adm-confirmar-txt":
            sessao = self.sessoes.get(comprador)
            if not isinstance(sessao, dict) or sessao.get("etapa") != "formatar-txt" or sessao.get("codigo") != chave:
                self.telegram.enviar(comprador, "Esta prévia expirou ou já foi confirmada. Abra Formatar TXT para enviar outro lote.")
                return
            lote = sessao["lote"]
            try:
                self.carteira.importar_fichas(lote, sessao.get("categoria"))
            except ValueError as erro:
                self.telegram.enviar(comprador, str(erro))
                return
            self.sessoes.pop(comprador, None)
            self.telegram.enviar(
                comprador, f"✅ {len(lote)} ebook(s) publicado(s) no catálogo.",
                [[botao("Gerenciar itens", "adm-list")]],
            )
        elif acao == "adm-categorias":
            self.sessoes.pop(comprador, None)
            botoes = [[botao(f'{c["nome"]} · {formatar_valor(c["preco"])}', f'adm-editar-cat:{c["id"]}')]
                      for c in self.carteira.categorias_catalogo()]
            botoes.extend([[botao("➕ Nova categoria", "adm-editar-cat")], [botao("‹ Voltar", "adm")]])
            self.telegram.enviar(comprador, "📚 Categorias e preços", botoes)
        elif acao == "adm-editar-cat":
            categoria = self.carteira.categoria_catalogo(chave) if chave else None
            if chave and not categoria:
                return
            self.sessoes[comprador] = {"etapa": "categoria-nome", "categoria": categoria}
            texto = "Digite o nome da categoria."
            if categoria:
                texto += f'\nNome atual: {categoria["nome"]}\nEnvie - para manter.'
            self.telegram.enviar(comprador, texto, [[botao("Cancelar", "adm-categorias")]])
        elif acao == "adm-teste-ebook":
            self.testar_ebook(comprador)
        elif acao == "adm-aviso":
            self.sessoes[comprador] = {"etapa": "aviso-padrao"}
            aviso = self.carteira.aviso_padrao()
            texto = "⚠️ Aviso padrão\nEnvie o aviso para todas as próximas compras de ebooks. Envie - para desativar."
            if aviso:
                texto += f"\n\nAviso atual\n{aviso}"
            self.telegram.enviar(comprador, texto, [[botao("Cancelar", "adm")]])
        elif acao == "adm-rotulos":
            self.mostrar_rotulos(comprador)
        elif acao == "adm-rotulo" and chave in CAMPOS:
            emoji, padrao, _, _ = CAMPOS[chave]
            nome = self.carteira.rotulos_ficha().get(chave, padrao)
            self.sessoes[comprador] = {"etapa": "rotulo-ficha", "campo": chave}
            self.telegram.enviar(
                comprador, f"{emoji} {nome}\nEnvie o novo nome padrão ou envie - para remover a personalização.",
                [[botao("Cancelar", "adm-rotulos")]],
            )
        elif acao == "adm-gifts":
            self.mostrar_gifts(comprador)
        elif acao == "adm-gift-desativar":
            self.sessoes[comprador] = {"etapa": "gift-desativar"}
            self.telegram.enviar(
                comprador, "Envie o código do gift que quer desativar.",
                [[botao("Cancelar", "adm-gifts")]],
            )
        elif acao == "adm-gift-inativar":
            sessao = self.sessoes.get(comprador)
            if isinstance(sessao, dict) and sessao.get("etapa") == "gift-desativar-confirmar" and sessao["codigo"] == chave:
                desativado = self.carteira.desativar_gift(chave)
                self.sessoes.pop(comprador, None)
                texto = (
                    "✅ Gift desativado. Novos resgates serão bloqueados."
                    if desativado else "❌ Esse gift já está desativado."
                )
                self.telegram.enviar(comprador, texto, [[botao("Ver gifts", "adm-gifts")]])
        elif acao == "adm-gift-novo":
            self.sessoes[comprador] = {"etapa": "gift-valor", "codigo": f"FLY-{token_hex(10).upper()}"}
            self.telegram.enviar(
                comprador, "Quanto o gift deve adicionar por resgate? Digite o valor em reais inteiros.",
                [[botao("Cancelar", "adm-gifts")]],
            )
        elif acao == "adm-gift-confirmar":
            sessao = self.sessoes.get(comprador, {})
            if isinstance(sessao, dict) and sessao.get("etapa") == "gift-confirmar" and sessao["codigo"] == chave:
                self.carteira.criar_gift(chave, sessao["valor"], sessao["pessoas"], sessao["usos"])
                self.sessoes.pop(comprador, None)
                self.telegram.enviar(
                    comprador, f"🎁 Gift criado\n\n<code>/resgatar {escape(chave)}</code>",
                    [[botao("Ver gifts", "adm-gifts")]],
                    parse_mode="HTML",
                )
        elif acao == "adm-ficha":
            produto = self.carteira.produto(chave, incluir_oculto=True) if chave else None
            if chave and (produto is None or not produto["ficha"]):
                return
            sessao = {
                "etapa": "ficha", "codigo": token_hex(8),
                "produto": chave or None,
                "categoria": produto["categoria_id"] if produto is not None else None,
                "ficha": json.loads(produto["ficha"]) if produto is not None else {},
                "valor": produto["valor"] if produto is not None else 0,
            }
            self.sessoes[comprador] = sessao
            self.editor_ficha(comprador, sessao)
        elif acao == "adm-campo":
            sessao = self.sessoes.get(comprador)
            codigo, _, campo = chave.partition(":")
            if not isinstance(sessao, dict) or sessao.get("codigo") != codigo:
                return
            if campo not in {"preco", "aviso"} and campo not in CAMPOS:
                return
            if campo == "preco" and sessao.get("categoria"):
                return
            sessao.update(etapa="ficha-campo", campo=campo)
            if campo == "preco":
                texto = "Digite o preço em reais inteiros. Exemplo 20."
            elif campo == "aviso":
                texto = "⚠️ Envie o aviso deste ebook. O bot usa este texto quando o aviso padrão está desativado. Envie - para remover."
                aviso = sessao["ficha"].get("aviso")
                if aviso:
                    texto += f"\n\nAviso atual\n{aviso}"
            else:
                emoji, padrao, exemplo, _ = CAMPOS[campo]
                atual = sessao["ficha"].get(campo)
                rotulo = self.carteira.rotulos_ficha().get(campo)
                nome = rotulo or (atual["rotulo"] if atual else padrao)
                exemplo_valor = exemplo.partition("|")[2].strip()
                texto = f"{emoji} {nome}\nEnvie só o valor deste ebook.\n\nExemplo\n{exemplo_valor}"
                if atual:
                    texto += f'\n\nValor atual\n{atual["valor"]}'
                if rotulo is None:
                    texto += "\n\nPara usar um nome só neste ebook, envie nome | valor."
                if campo not in CAMPOS_OBRIGATORIOS:
                    texto += "\n\nEnvie - para remover este campo da entrega."
            self.telegram.enviar(comprador, texto, [[botao("Cancelar", "adm")]])
        elif acao == "adm-salvar-ficha":
            sessao = self.sessoes.get(comprador)
            if not isinstance(sessao, dict) or sessao.get("etapa") != "ficha" or sessao["codigo"] != chave:
                return
            try:
                self.carteira.salvar_ficha(sessao["ficha"], sessao["valor"], sessao["produto"])
            except ValueError as erro:
                self.telegram.enviar(comprador, str(erro))
                self.editor_ficha(comprador, sessao)
                return
            self.sessoes.pop(comprador, None)
            texto = "Ficha atualizada." if sessao["produto"] else "Ebook publicado no catálogo."
            self.telegram.enviar(comprador, texto, [[botao("‹ Gerenciar itens", "adm-list")]])
        elif acao == "adm-add":
            self.sessoes[comprador] = {"etapa": "arquivo", "codigo": token_hex(8)}
            self.telegram.enviar(
                comprador, "Envie o PDF ou EPUB como arquivo nesta conversa.",
                [[botao("Cancelar", "adm")]],
            )
        elif acao == "adm-list":
            self.sessoes.pop(comprador, None)
            pagina = int(chave) if chave.isascii() and chave.isdecimal() else 0
            produtos = self.carteira.produtos(incluir_ocultos=True)
            botoes = [
                [botao(f'{p["titulo"]} · {"Publicado" if p["ativo"] else "Oculto"}', f'adm-item:{p["id"]}')]
                for p in produtos[pagina * 12:(pagina + 1) * 12]
            ]
            self.paginacao(botoes, "adm-list", pagina, len(produtos))
            if any(p["ativo"] and not p["grupo"] for p in produtos):
                botoes.append([botao("Retirar todos os ebooks de venda", "adm-retirar-estoque")])
            botoes.append([botao("‹ Voltar", "adm")])
            self.telegram.enviar(comprador, "📚 Administrar estoque", botoes)
        elif acao == "adm-retirar-estoque":
            identificadores = [p["id"] for p in self.carteira.produtos() if not p["grupo"]]
            if not identificadores:
                self.telegram.enviar(comprador, "Nenhum ebook à venda.")
                return
            codigo = token_hex(8)
            self.sessoes[comprador] = {"etapa": "retirar-estoque", "codigo": codigo, "itens": identificadores}
            self.telegram.enviar(
                comprador,
                f"Retirar {len(identificadores)} ebook(s) de venda? Você pode republicar cada um pelo estoque.",
                [[botao("Confirmar retirada", f"adm-confirmar-estoque:{codigo}")],
                 [botao("Cancelar", "adm-list")]],
            )
        elif acao == "adm-confirmar-estoque":
            sessao = self.sessoes.get(comprador)
            if not isinstance(sessao, dict) or sessao.get("etapa") != "retirar-estoque" or sessao.get("codigo") != chave:
                self.telegram.enviar(comprador, "Esta confirmação expirou. Abra Administrar estoque.")
                return
            retirados = self.carteira.retirar_estoque(sessao["itens"])
            self.sessoes.pop(comprador, None)
            self.telegram.enviar(
                comprador, f"✅ {retirados} ebook(s) retirado(s) de venda.",
                [[botao("‹ Administrar estoque", "adm-list")]],
            )
        elif acao == "adm-item":
            produto = self.carteira.produto(chave, incluir_oculto=True)
            if produto is not None:
                visivel = produto["ativo"]
                ocultar = "Ocultar item" if produto["grupo"] else "Retirar de venda"
                botoes = [
                    [botao(ocultar if visivel else "Publicar item", f"adm-vis:{chave}:{int(not visivel)}")],
                    [botao("‹ Gerenciar itens", "adm-list")],
                ]
                if produto["ficha"]:
                    botoes.insert(0, [botao("📝 Editar texto", f"adm-ficha:{chave}")])
                if not produto["grupo"] and self.carteira.categorias_catalogo():
                    botoes.insert(1, [botao("📚 Mudar categoria", f"adm-ebook-cat:{chave}")])
                self.telegram.enviar(
                    comprador, f'{produto["titulo"]} · {formatar_valor(produto["valor"])}',
                    botoes,
                )
        elif acao == "adm-ebook-cat":
            botoes = [[botao(f'{c["nome"]} · {formatar_valor(c["preco"])}', f'adm-mover-cat:{chave}:{c["id"]}')]
                      for c in self.carteira.categorias_catalogo()]
            botoes.append([botao("Cancelar", f"adm-item:{chave}")])
            self.telegram.enviar(comprador, "Escolha a categoria. O ebook assume o preço dela.", botoes)
        elif acao == "adm-mover-cat":
            ebook, _, categoria = chave.partition(":")
            self.carteira.categorizar_ebook(ebook, categoria)
            self.admin_callback(comprador, "adm-item", ebook)
        elif acao == "adm-vis":
            identificador, _, visivel = chave.partition(":")
            if visivel in {"0", "1"}:
                self.carteira.alterar_visibilidade(identificador, int(visivel))
                self.admin_callback(comprador, "adm-list", "")
        elif acao == "adm-publicar":
            rascunho = self.sessoes.get(comprador, {})
            if rascunho.get("etapa") == "confirmar" and rascunho["codigo"] == chave:
                self.carteira.cadastrar(rascunho["titulo"], rascunho["valor"], rascunho["arquivo"])
                self.sessoes.pop(comprador, None)
                self.telegram.enviar(comprador, "Ebook publicado no catálogo.", [[botao("Ver catálogo", "loja")]])

    def admin_mensagem(self, comprador, mensagem, sessao):
        texto = mensagem.get("text", "").strip()
        if sessao["etapa"] == "categoria-nome":
            categoria = sessao["categoria"]
            nome = categoria["nome"] if texto == "-" and categoria else texto
            if not 1 <= len(nome) <= 50 or not nome.isprintable() or nome == "-":
                self.telegram.enviar(comprador, "Envie um nome de categoria de até 50 caracteres em uma linha.")
                return
            sessao.update(etapa="categoria-preco", nome=nome)
            mensagem_preco = "Digite o preço por ebook em reais inteiros. Exemplo 20."
            if categoria:
                mensagem_preco += f'\nPreço atual: {formatar_valor(categoria["preco"])}\nEnvie - para manter.'
            self.telegram.enviar(comprador, mensagem_preco)
        elif sessao["etapa"] == "categoria-preco":
            categoria = sessao["categoria"]
            preco = categoria["preco"] if texto == "-" and categoria else valor_em_centavos(texto)
            if not preco:
                self.telegram.enviar(comprador, "Digite um preço inteiro maior que zero.")
                return
            try:
                self.carteira.salvar_categoria_catalogo(sessao["nome"], preco, categoria["id"] if categoria else None)
            except ValueError as erro:
                self.telegram.enviar(comprador, str(erro))
                self.admin_callback(comprador, "adm-editar-cat", str(categoria["id"]) if categoria else "")
                return
            self.admin_callback(comprador, "adm-categorias", "")
        elif sessao["etapa"] == "formatar-txt":
            self.formatar_arquivo_ebooks(comprador, mensagem)
        elif sessao["etapa"].startswith("gift-"):
            self.editar_gift(comprador, texto, sessao)
        elif sessao["etapa"] == "aviso-padrao":
            try:
                self.carteira.definir_aviso_padrao(texto)
            except ValueError as erro:
                self.telegram.enviar(comprador, str(erro))
                return
            self.sessoes.pop(comprador, None)
            confirmacao = "Aviso padrão desativado." if texto == "-" else "✅ Aviso padrão salvo."
            self.telegram.enviar(comprador, confirmacao, [[botao("‹ Voltar ao admin", "adm")]])
        elif sessao["etapa"] == "rotulo-ficha":
            try:
                self.carteira.definir_rotulo_ficha(sessao["campo"], texto)
            except ValueError as erro:
                self.telegram.enviar(comprador, str(erro))
                return
            self.mostrar_rotulos(comprador)
        elif sessao["etapa"] == "ficha-campo":
            self.editar_campo_ficha(comprador, texto, sessao)
        elif sessao["etapa"] == "arquivo":
            documento = mensagem.get("document") or {}
            if not documento.get("file_id") or not documento.get("file_name", "").lower().endswith((".pdf", ".epub")):
                self.telegram.enviar(comprador, "Escolha um arquivo PDF ou EPUB para continuar.")
                return
            sessao.update(etapa="titulo", arquivo=documento["file_id"])
            self.telegram.enviar(comprador, "Agora digite o nome do ebook.")
        elif sessao["etapa"] == "titulo":
            if not 1 <= len(texto) <= 60:
                self.telegram.enviar(comprador, "O nome deve ter até 60 caracteres.")
                return
            sessao.update(etapa="preco", titulo=texto)
            self.telegram.enviar(comprador, "Digite o preço em reais inteiros. Exemplo 20.")
        elif sessao["etapa"] == "preco":
            valor = valor_em_centavos(texto)
            if not valor:
                self.telegram.enviar(comprador, "Digite um preço inteiro maior que zero. Exemplo 20.")
                return
            sessao.update(etapa="confirmar", valor=valor)
            self.telegram.enviar(
                comprador, f'Publicar {sessao["titulo"]} por {formatar_valor(valor)}?',
                [[botao("Publicar ebook", f'adm-publicar:{sessao["codigo"]}'), botao("Cancelar", "adm")]],
            )

    def callback(self, comprador, usuario, acao, chave):
        if acao == "inicio":
            self.inicio(comprador)
        elif acao == "loja":
            self.comprar(comprador)
        elif acao == "conta":
            self.conta(comprador, usuario)
        elif acao == "biblioteca":
            self.biblioteca(comprador)
        elif acao == "historico":
            self.historico(comprador)
        elif acao in {"suporte", "referencias"}:
            self.contato(comprador, acao)
        elif acao == "recarga":
            self.recarregar(comprador)
        elif acao == "livros":
            pagina = int(chave) if chave.isascii() and chave.isdecimal() else 0
            self.mostrar_unidades(comprador, pagina)
        elif acao == "vip":
            pagina = int(chave) if chave.isascii() and chave.isdecimal() else 0
            self.mostrar_produtos(comprador, vip=True, pagina=pagina)
        elif acao == "cat":
            identificador = chave.partition(":")[0]
            categoria = self.carteira.categoria_catalogo(identificador)
            if not categoria and identificador != "avulso":
                self.mostrar_unidades(comprador, 0)
                return True
            ebook = self.carteira.sortear_ebook(comprador, categoria["id"] if categoria else None)
            if ebook:
                self.detalhes(comprador, ebook["id"], voltar="livros")
            else:
                self.telegram.enviar(comprador, "Nenhum ebook novo disponível nesta categoria.", [[botao("‹ Voltar", "livros")]])
        elif acao == "buscar":
            self.sessoes[comprador] = "buscar"
            self.telegram.enviar(comprador, "Digite parte do título do ebook.", [[botao("‹ Voltar", "loja")]])
        elif acao == "produto":
            self.detalhes(comprador, chave)
        elif acao == "saldo":
            self.pagamento_com_saldo(comprador, chave)
        elif acao == "arquivo":
            pedido = self.bot.pedidos.obter(chave)
            if pedido is not None and pedido["comprador"] == comprador and pedido["estado"] == "pago":
                self.bot.entregar(pedido)
        elif acao == "rec-digitar":
            self.sessoes[comprador] = "recarga"
            self.telegram.enviar(comprador, "Digite um valor inteiro de R$ 10 a R$ 500.")
        elif acao == "rec-valor" and chave.isascii() and chave.isdecimal():
            self.abrir_recarga(comprador, int(chave))
        elif acao == "rec-ver":
            self.processar_recarga(comprador, self.carteira.recarga(chave))
        elif acao == "rec-novo":
            recarga = self.carteira.recarga(chave)
            if recarga is not None and recarga["comprador"] == comprador:
                self.abrir_recarga(comprador, recarga["valor"], substituir=chave)
        elif acao.startswith("adm"):
            self.admin_callback(comprador, acao, chave)
        else:
            return False
        return True

    def mensagem(self, comprador, mensagem):
        entrada = mensagem.get("text", "")
        texto = entrada.split(maxsplit=1)
        comando = texto[0].split("@", 1)[0] if texto else ""
        sessao = self.sessoes.get(comprador)
        if (
            str(comprador) == self.admin_id and isinstance(sessao, dict)
            and sessao["etapa"] in {"gift-desativar", "gift-desativar-confirmar"}
            and (comando.lower() == "/resgatar" or not comando.startswith("/"))
        ):
            self.selecionar_gift_para_desativar(comprador, entrada)
            return True
        if comando == "/start" and len(texto) > 1 and texto[1].startswith("pix_"):
            return False
        if comando == "/start":
            self.inicio(comprador)
        elif comando in {"/catalogo", "/comprar"}:
            self.comprar(comprador)
        elif comando == "/pix" and len(texto) == 2:
            self.sessoes.pop(comprador, None)
            self.abrir_recarga(comprador, valor_em_centavos(texto[1]))
        elif comando in {"/pix", "/recarregar"}:
            self.recarregar(comprador)
        elif comando == "/admin":
            self.admin(comprador)
        elif comando == "/resgatar":
            codigo = texto[1] if len(texto) > 1 else ""
            self.resgatar_gift(comprador, codigo, mensagem.get("message_id"))
        elif comando == "/id":
            self.telegram.enviar(comprador, f"Seu ID do Telegram · {comprador}")
        elif comando == "/help":
            self.telegram.enviar(
                comprador, "/start · Menu\n/catalogo · Comprar\n/pix · Tela de recarga"
                "\n/pix 20 · Gerar uma recarga de R$ 20"
                "\n/resgatar CÓDIGO · Usar um gift"
                "\n/pedidos · Pedidos e histórico\n/id · Seu ID do Telegram",
                [[botao("‹ Menu", "inicio")]],
            )
        elif comando == "/pedidos":
            self.historico(comprador)
        elif comando.startswith("/"):
            return False
        else:
            if isinstance(sessao, dict) and str(comprador) == self.admin_id:
                self.admin_mensagem(comprador, mensagem, sessao)
            elif sessao == "buscar" and texto:
                self.sessoes.pop(comprador, None)
                self.mostrar_produtos(comprador, busca=mensagem["text"].strip())
            elif sessao == "recarga" and texto:
                valor = valor_em_centavos(mensagem["text"])
                if valor_recarga_valido(valor):
                    self.sessoes.pop(comprador, None)
                self.abrir_recarga(comprador, valor)
            else:
                return False
        return True

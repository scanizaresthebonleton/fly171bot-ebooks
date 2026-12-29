import json
import logging
import os
import re
import time
from dataclasses import dataclass
from datetime import datetime
from html import escape
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from carteira import Carteira
from fichas import mostrar_ficha
from gladepay import GladePay
from loja import Loja
from menus import botao, formatar_valor
from pagamentos import ErroGateway, GatewayPix, GatewaySimulada, imagem_pix
from pedidos import Pedidos
from telegram_api import ErroTelegram, Telegram
from vendas import Vendas


@dataclass(frozen=True)
class Produto:
    id: str
    titulo: str
    valor: int
    grupo: int
    descricao: str = ""


def carregar_catalogo(caminho):
    return validar_catalogo(json.loads(caminho.read_text(encoding="utf-8")))


def catalogo_do_ambiente():
    catalogo_json = os.environ.get("BOT_CATALOGO_JSON", "").strip()
    produtos = (
        validar_catalogo(json.loads(catalogo_json)) if catalogo_json
        else carregar_catalogo(Path(os.environ["BOT_CATALOGO"].strip()))
    )
    if any(produto.valor % 100 for produto in produtos.values()):
        raise ValueError("Os preços do catálogo devem ser em reais inteiros.")
    return produtos


def validar_catalogo(dados):
    if not isinstance(dados, list) or not 1 <= len(dados) <= 100:
        raise ValueError("O catálogo deve conter de 1 a 100 produtos.")
    produtos = {}
    for item in dados:
        produto = Produto(**item)
        if (
            not isinstance(produto.id, str)
            or re.fullmatch(r"[a-z0-9-]{1,32}", produto.id) is None
            or produto.id in produtos
            or not isinstance(produto.titulo, str)
            or not 1 <= len(produto.titulo.strip()) <= 60
            or type(produto.valor) is not int
            or produto.valor <= 0
            or type(produto.grupo) is not int
            or produto.grupo >= 0
            or not isinstance(produto.descricao, str)
            or len(produto.descricao) > 220
        ):
            raise ValueError("Produto inválido no catálogo.")
        produtos[produto.id] = produto
    return produtos


class Bot:
    def __init__(
        self, telegram, pedidos, produtos, gateway: GatewayPix, *, simulacao=False,
        vendas=None, venda_direta=False, carteira=None,
    ):
        self.telegram = telegram
        self.pedidos = pedidos
        self.produtos = produtos
        self.gateway = gateway
        self.simulacao = simulacao
        self.vendas = vendas
        self.venda_direta = venda_direta
        self.loja = Loja(self, carteira) if carteira is not None else None

    def catalogo(self, comprador):
        botoes = [
            [botao(f"{produto.titulo} · {formatar_valor(produto.valor)}", f"comprar:{produto.id}")]
            for produto in self.produtos.values()
        ]
        botoes.append([botao("Meus pedidos", "pedidos")])
        mensagem = "Escolha um pacote de ebooks."
        if self.simulacao:
            mensagem += "\nModo de teste. Nenhum pagamento real será gerado."
        elif self.venda_direta:
            mensagem += "\nO convite para o VIP chega aqui depois que o Pix for confirmado."
        self.telegram.enviar(comprador, mensagem, botoes)

    def listar(self, comprador):
        pedidos = self.pedidos.listar(comprador)
        if not pedidos:
            self.telegram.enviar(comprador, "Você ainda não tem pedidos.")
        for pedido in pedidos:
            self.mostrar(pedido)

    def mostrar(self, pedido):
        comprador, estado = pedido["comprador"], pedido["estado"]
        if estado == "pago":
            self.entregar(pedido)
        elif estado == "pago_duplicado":
            acesso = self.pedidos.ativo(comprador, pedido["produto"])
            if acesso is not None and acesso["estado"] == "pago":
                self.entregar(acesso)
        elif estado == "substituido":
            self.telegram.enviar(comprador, "Este Pix foi substituído. Consulte o atual em /pedidos.")
        elif estado == "pendente" and not pedido["pix"]:
            botoes = [[botao("Verificar pagamento", f"verificar:{pedido['id']}")]]
            if self.venda_direta and self.loja is None:
                botoes.append([self.botao_novo_pix(pedido)])
            self.telegram.enviar(
                comprador,
                "A GladePay registrou sua cobrança e está aguardando o provedor liberar o código Pix. "
                "Eu aviso aqui quando ele estiver disponível.",
                botoes,
            )
        elif estado == "pendente" and self.venda_direta:
            self.enviar_pix(pedido)
        elif estado == "pendente":
            instrucao = (
                "Use /simular para confirmar este teste."
                if self.simulacao
                else f"Copie o código abaixo no app do seu banco.\n\n{pedido['pix']}"
            )
            self.telegram.enviar(
                comprador,
                f"{pedido['titulo']} · {formatar_valor(pedido['valor'])}\n\n{instrucao}",
                [[botao("Verificar pagamento", f"verificar:{pedido['id']}")]],
            )
        elif estado == "criando":
            self.telegram.enviar(
                comprador, f"Cobrança de {pedido['titulo']} em preparação.",
                [[botao("Tentar novamente", f"verificar:{pedido['id']}")]],
            )
        else:
            self.telegram.enviar(
                comprador, "A cobrança expirou ou foi cancelada. Abra /catalogo para pedir outra."
            )

    def enviar_pix(self, pedido, *, recarga=False):
        codigo = pedido["pix"]
        linhas = [
            f'<b>Pix de {escape(pedido["titulo"])}</b>',
            f'Valor · {formatar_valor(pedido["valor"])}',
            "Status · Aguardando pagamento",
        ]
        if pedido["pix_expira"]:
            try:
                expira = datetime.fromisoformat(pedido["pix_expira"]).astimezone(
                    ZoneInfo("America/Sao_Paulo")
                )
                linhas.append(f'Validade · {expira:%d/%m às %H:%M} (Brasília)')
            except (ValueError, ZoneInfoNotFoundError):
                pass
        botoes = []
        if len(codigo) <= 256:
            botoes.append([{"text": "Copiar Pix", "copy_text": {"text": codigo}}])
        consulta = "rec-ver" if recarga else "verificar"
        botoes.append([botao("Verificar pagamento", f'{consulta}:{pedido["id"]}')])
        if recarga:
            botoes.append([botao("Gerar novo Pix de recarga", f'rec-novo:{pedido["id"]}')])
        elif self.loja is None:
            botoes.append([self.botao_novo_pix(pedido)])
        legenda = "\n".join(linhas)
        if len(codigo) <= 650:
            legenda += f"\n\n<b>Pix copia e cola</b>\n<code>{escape(codigo)}</code>"
        self.telegram.enviar_foto(pedido["comprador"], imagem_pix(codigo).getvalue(), legenda, botoes)
        if len(codigo) > 650:
            self.telegram.enviar(pedido["comprador"], codigo)

    def botao_novo_pix(self, pedido):
        return botao(f'Gerar novo Pix · {formatar_valor(pedido["valor"])}', f'novo:{pedido["id"]}')

    def cobrar(self, pedido):
        cobranca = self.gateway.criar(pedido["id"], pedido["valor"], pedido["titulo"])
        if not cobranca.id:
            raise ErroGateway("A GladePay não devolveu o identificador da cobrança.")
        pedido = self.pedidos.atualizar(
            pedido["id"], estado="pendente", cobranca=cobranca.id, pix=cobranca.copia_e_cola,
            pix_expira=cobranca.expira_em,
        )
        if self.venda_direta:
            logging.info(
                "Pix registrado na GladePay: %s %s (%s).", cobranca.id,
                formatar_valor(pedido["valor"]), "QR disponível" if cobranca.copia_e_cola else "aguardando QR",
            )
        return pedido

    def consultar(self, pedido):
        pedido = self.pedidos.atualizar(pedido["id"], consultado=time.time())
        confirmacao = self.gateway.consultar(pedido["cobranca"])
        if (
            confirmacao.id != pedido["cobranca"]
            or confirmacao.valor_centavos != pedido["valor"]
            or confirmacao.moeda != "BRL"
            or (confirmacao.referencia is not None and confirmacao.referencia != pedido["id"])
        ):
            raise ErroGateway("A cobrança consultada diverge do pedido.")
        if confirmacao.status == "pago":
            pedido = self.pedidos.confirmar_pagamento(pedido)
            if pedido["estado"] == "pago_duplicado":
                logging.warning("Outro Pix foi liquidado para um acesso já pago.")
        elif confirmacao.status in {"expirado", "cancelado"}:
            pedido = self.pedidos.atualizar(pedido["id"], estado=confirmacao.status)
        elif pedido["estado"] == "pendente" and not pedido["pix"] and confirmacao.copia_e_cola:
            pedido = self.pedidos.atualizar(
                pedido["id"], pix=confirmacao.copia_e_cola, pix_expira=confirmacao.expira_em,
            )
        return pedido

    def acao_pedido(self, comprador, pedido):
        if pedido is None or pedido["comprador"] != comprador:
            self.telegram.enviar(comprador, "Pedido indisponível.")
            return
        try:
            if pedido["estado"] == "criando":
                if self.loja is not None:
                    self.loja.recarregar(comprador)
                    return
                pedido = self.cobrar(pedido)
            elif pedido["estado"] in {"pendente", "substituido"} and pedido["cobranca"] and not self.simulacao:
                pedido = self.consultar(pedido)
        except ErroGateway as erro:
            logging.warning("Falha ao processar cobrança Pix. %s", erro)
            if pedido["estado"] == "pendente":
                self.mostrar(pedido)
            else:
                self.telegram.enviar(
                    comprador, "O Pix está indisponível no momento. Você pode tentar de novo em /pedidos."
                )
            return
        self.mostrar(pedido)

    def enviar_ficha(self, comprador, ficha, recibo, *, aviso=None, reenviada=False):
        titulo = "📖 Seu ebook está disponível" if reenviada else "✅ <b>COMPRA EFETUADA</b>"
        aviso = aviso or ficha.get("aviso")
        bloco_aviso = f"\n\n⚠️ <i>{escape(aviso)}</i>" if aviso else ""
        self.telegram.enviar(
            comprador, f"{titulo}{bloco_aviso}\n\n{mostrar_ficha(ficha)}{recibo}",
            parse_mode="HTML",
        )

    def entregar(self, pedido):
        comprador = pedido["comprador"]
        recibo = self.loja.recibo(pedido) if self.loja is not None and not pedido["enviado"] else ""
        if self.simulacao:
            self.telegram.enviar(comprador, "Pagamento simulado confirmado. A entrega foi simulada.")
        elif pedido["ficha"]:
            self.enviar_ficha(
                comprador, json.loads(pedido["ficha"]), recibo,
                aviso=pedido["aviso"], reenviada=pedido["enviado"],
            )
        elif pedido["arquivo"]:
            aviso = f'\n\n⚠️ {pedido["aviso"]}' if pedido["aviso"] else ""
            self.telegram.chamar(
                "sendDocument", chat_id=comprador, document=pedido["arquivo"],
                caption=f'📖 {pedido["titulo"]}\nDisponível na sua biblioteca.{aviso}{recibo}',
            )
        elif pedido["ingressou"]:
            self.telegram.enviar(comprador, f"Seu acesso a {pedido['titulo']} já foi aprovado.{recibo}")
        else:
            convite = pedido["convite"]
            if not convite:
                convite = self.telegram.chamar(
                    "createChatInviteLink", chat_id=pedido["grupo"], creates_join_request=True,
                )["invite_link"]
                self.pedidos.atualizar(pedido["id"], convite=convite)
            confirmacao = "Acesso confirmado" if self.loja is not None else "Pix confirmado"
            self.telegram.enviar(
                comprador, f"{confirmacao}. Solicite a entrada em {pedido['titulo']}.{recibo}",
                [[{"text": "Entrar no VIP", "url": convite}]],
            )
        if not pedido["enviado"]:
            self.pedidos.atualizar(pedido["id"], enviado=1)
            if pedido["arquivo"] or pedido["ficha"]:
                logging.info("Ebook enviado após a confirmação de um pedido pago.")
            else:
                logging.info("Convite enviado após a confirmação de um pedido pago.")

    def entrada(self, pedido_entrada):
        url = (pedido_entrada.get("invite_link") or {}).get("invite_link")
        if self.simulacao or not url:
            return
        pedido = self.pedidos.pelo_convite(url)
        grupo, membro = pedido_entrada["chat"]["id"], pedido_entrada["from"]["id"]
        if pedido is None or pedido["grupo"] != grupo:
            return
        if pedido["comprador"] != membro:
            self.telegram.chamar("declineChatJoinRequest", chat_id=grupo, user_id=membro)
            return
        if pedido["estado"] != "pago" or pedido["ingressou"]:
            return
        try:
            self.telegram.chamar("approveChatJoinRequest", chat_id=grupo, user_id=membro)
        except ErroTelegram as erro:
            if erro.codigo != 400:
                raise
            membro_atual = self.telegram.chamar("getChatMember", chat_id=grupo, user_id=membro)
            if membro_atual["status"] not in {"member", "administrator", "creator"}:
                if membro_atual["status"] != "restricted" or not membro_atual.get("is_member"):
                    raise
        self.pedidos.atualizar(pedido["id"], ingressou=1)
        try:
            self.telegram.chamar("revokeChatInviteLink", chat_id=grupo, invite_link=url)
        except ErroTelegram as erro:
            logging.warning("%s", erro)

    def revisar(self):
        if self.loja is not None:
            self.loja.revisar()
        if self.vendas is not None:
            self.vendas.revisar(self.gateway)
            for venda in self.vendas.para_entregar():
                self.vendas.preparar_entrega(venda)
        for pedido in self.pedidos.para_revisar():
            try:
                sem_pix = not pedido["pix"]
                if pedido["estado"] in {"pendente", "substituido"} and not self.simulacao:
                    pedido = self.consultar(pedido)
                else:
                    self.pedidos.atualizar(pedido["id"], consultado=time.time())
                if pedido["estado"] == "pago":
                    self.entregar(pedido)
                elif pedido["estado"] == "pendente" and sem_pix and pedido["pix"] and self.venda_direta:
                    self.enviar_pix(pedido)
            except (ErroGateway, ErroTelegram) as erro:
                logging.warning("Falha temporária na conferência ou entrega de um pedido. %s", erro)

    def conectar_compra(self, comprador, chave):
        venda = self.vendas.vincular(chave, comprador)
        if venda is None:
            self.telegram.enviar(comprador, "Esse link de compra está indisponível.")
            return
        pedido = self.vendas.preparar_entrega(venda)
        if pedido is not None:
            self.entregar(pedido)
        else:
            self.telegram.enviar(
                comprador,
                "Telegram conectado ao pedido. Enviarei o convite assim que o Pix for confirmado.",
            )

    def receber(self, atualizacao):
        if "chat_join_request" in atualizacao:
            self.entrada(atualizacao["chat_join_request"])
            return
        if "callback_query" in atualizacao:
            consulta = atualizacao["callback_query"]
            self.telegram.chamar("answerCallbackQuery", callback_query_id=consulta["id"])
            comprador = consulta["from"]["id"]
            chat = consulta.get("message", {}).get("chat", {})
            if chat.get("type") != "private" or chat.get("id") != comprador:
                return
            acao, _, chave = consulta.get("data", "").partition(":")
            if self.loja is not None:
                if self.loja.callback(comprador, consulta["from"], acao, chave):
                    return
                if acao == "comprar":
                    self.loja.detalhes(comprador, chave)
                    return
                if acao == "novo":
                    self.loja.recarregar(comprador)
                    return
                if acao == "pedidos":
                    self.loja.historico(comprador)
                    return
            habilitado = self.simulacao or self.venda_direta
            if acao == "comprar" and habilitado and chave in self.produtos:
                self.acao_pedido(comprador, self.pedidos.abrir(comprador, self.produtos[chave]))
            elif acao == "verificar" and habilitado:
                self.acao_pedido(comprador, self.pedidos.obter(chave))
            elif acao == "novo" and self.venda_direta:
                self.acao_pedido(comprador, self.pedidos.substituir_pix(comprador, chave))
            elif acao == "pedidos":
                self.listar(comprador)
            return

        mensagem = atualizacao.get("message", {})
        chat = mensagem.get("chat", {})
        texto = mensagem.get("text", "").split(maxsplit=1)
        if chat.get("type") != "private":
            return
        comprador = chat["id"]
        if self.loja is not None and self.loja.mensagem(comprador, mensagem):
            return
        if not texto:
            return
        comando = texto[0].split("@", 1)[0]
        if comando in {"/start", "/catalogo"}:
            if (
                self.vendas is not None and comando == "/start" and len(texto) > 1
                and texto[1].startswith("pix_")
            ):
                self.conectar_compra(comprador, texto[1].removeprefix("pix_"))
            elif self.vendas is None or self.venda_direta:
                self.catalogo(comprador)
            else:
                self.telegram.enviar(
                    comprador, "Use o link do seu pedido para receber o convite. Consulte /pedidos.",
                )
        elif comando == "/pix" and self.venda_direta:
            if len(self.produtos) == 1 and len(texto) == 1:
                produto = next(iter(self.produtos.values()))
                self.acao_pedido(comprador, self.pedidos.abrir(comprador, produto))
            else:
                self.catalogo(comprador)
        elif comando == "/pedidos":
            self.listar(comprador)
        elif self.simulacao and comando == "/simular":
            for pedido in self.pedidos.listar(comprador):
                if pedido["estado"] == "pendente":
                    self.entregar(self.pedidos.atualizar(pedido["id"], estado="pago"))
                    break
            else:
                self.telegram.enviar(comprador, "Escolha primeiro um pacote em /catalogo.")

    def executar(self):
        offset = 0
        while True:
            self.revisar()
            try:
                eventos = self.telegram.chamar(
                    "getUpdates",
                    offset=offset,
                    timeout=5,
                    allowed_updates=["message", "callback_query", "chat_join_request"],
                )
            except ErroTelegram as erro:
                if erro.codigo in {401, 404, 409}:
                    raise SystemExit(f"{erro} Verifique o token e se o bot já está ativo.")
                logging.warning("%s", erro)
                time.sleep(3)
                continue
            for evento in eventos:
                try:
                    self.receber(evento)
                except ErroTelegram as erro:
                    logging.warning("%s", erro)
                    if "chat_join_request" in evento and (
                        erro.codigo is None or erro.codigo == 429 or erro.codigo >= 500
                    ):
                        time.sleep(3)
                        break
                offset = evento["update_id"] + 1


def recuperar_criacoes_em_aberto(pedidos, gateway):
    criacoes = pedidos.criacoes_em_aberto()
    if not criacoes:
        return
    transacoes = gateway.cobrancas_recentes()
    for pedido in criacoes:
        try:
            cobranca = gateway.recuperar_cobranca(pedido["id"], pedido["valor"], transacoes=transacoes)
        except ErroGateway:
            continue
        estado = "pendente" if pedido["estado"] == "criando" else pedido["estado"]
        pedidos.atualizar(pedido["id"], cobranca=cobranca.id, estado=estado)
        logging.info("Cobrança existente recuperada para acompanhamento.")


def main():
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    if re.fullmatch(r"[0-9]+:[A-Za-z0-9_-]+", token) is None:
        raise SystemExit("Configure TELEGRAM_BOT_TOKEN antes de iniciar.")
    simulacao = os.environ.get("BOT_SIMULACAO") == "1"
    caminho_padrao = "dados/pedidos-simulacao.sqlite3" if simulacao else "dados/vendas.sqlite3"
    banco = Path(os.environ.get("BOT_BANCO", caminho_padrao))
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    if simulacao:
        catalogo = Path(os.environ.get("BOT_CATALOGO", "catalogo.exemplo.json"))
        produtos = carregar_catalogo(catalogo)
        gateway = GatewaySimulada()
    else:
        try:
            gateway = GladePay(os.environ.get("GLADEPAY_API_KEY", "").strip())
            produtos = catalogo_do_ambiente()
        except (KeyError, OSError, TypeError, ValueError):
            raise SystemExit("Confira a chave da GladePay e o catálogo da loja.") from None
    pedidos = Pedidos(banco)
    vendas = None if simulacao else Vendas(pedidos)
    carteira = None if simulacao else Carteira(pedidos)
    telegram = Telegram(token)
    if not simulacao:
        try:
            gateway.verificar_conexao()
            logging.info("GladePay respondeu à consulta de conta autenticada.")
            recuperar_criacoes_em_aberto(pedidos, gateway)
        except ErroGateway as erro:
            logging.warning("Falha na consulta inicial à GladePay. %s", erro)
        try:
            telegram.chamar("setChatMenuButton", menu_button={"type": "commands"})
            telegram.chamar("setMyCommands", commands=[
                {"command": "start", "description": "Menu da Lume"},
                {"command": "catalogo", "description": "Comprar ebooks"},
                {"command": "pix", "description": "Recarregar saldo"},
                {"command": "resgatar", "description": "Usar um gift de saldo"},
                {"command": "pedidos", "description": "Ver histórico"},
                {"command": "help", "description": "Ajuda"},
                {"command": "id", "description": "Meu ID do Telegram"},
            ])
        except ErroTelegram as erro:
            logging.warning("Falha ao configurar o menu de comandos. %s", erro)
    logging.info("Bot iniciado com %d pacote(s) no catálogo do Telegram.", len(produtos))
    try:
        Bot(
            telegram, pedidos, produtos, gateway,
            simulacao=simulacao, vendas=vendas, venda_direta=not simulacao, carteira=carteira,
        ).executar()
    except KeyboardInterrupt:
        return
    finally:
        pedidos.fechar()


if __name__ == "__main__":
    main()
